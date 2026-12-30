"""Deduplication, plant-biology relevance scoring, seed selection, and citation snowballing."""
from __future__ import annotations

import datetime as dt
import math
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

from rapidfuzz import fuzz

from http_client import CachedAPIClient
from models import PaperRecord, classify_paper_category, merge_records, normalize_doi, normalize_title_key
from query_builder import (
    DEFAULT_MEDICINAL_PLANT_SPECIES,
    QueryNode,
    evaluate_ast_on_text,
    term_matches_text,
)
from sources.biorxiv import lookup_biorxiv_doi
from sources.openalex import fetch_citing_works, fetch_work_by_doi, fetch_works_by_ids
from sources.pubmed import fetch_pubmed_records_by_pmids


def deduplicate_records(records: List[PaperRecord], title_threshold: float = 92.0) -> List[PaperRecord]:
    """DOI-first deduplication followed by normalized-title fuzzy deduplication."""
    by_doi: Dict[str, PaperRecord] = {}
    no_doi: List[PaperRecord] = []

    for rec in records:
        if rec.doi:
            if rec.doi in by_doi:
                merge_records(by_doi[rec.doi], rec)
            else:
                by_doi[rec.doi] = rec
        else:
            no_doi.append(rec)

    deduped = list(by_doi.values())
    title_index: List[Tuple[str, PaperRecord]] = [
        (normalize_title_key(r.title), r) for r in deduped if r.title
    ]

    for rec in no_doi:
        tkey = normalize_title_key(rec.title)
        if not tkey:
            continue
        matched: Optional[PaperRecord] = None
        for existing_key, existing_rec in title_index:
            if abs(len(tkey) - len(existing_key)) > max(15, int(len(tkey) * 0.25)):
                continue
            if fuzz.ratio(tkey, existing_key) >= title_threshold:
                year_ok = (
                    not rec.year
                    or not existing_rec.year
                    or abs(rec.year - existing_rec.year) <= 1
                )
                author_ok = (
                    not rec.authors
                    or not existing_rec.authors
                    or rec.first_author_surname() == existing_rec.first_author_surname()
                )
                if year_ok and author_ok:
                    matched = existing_rec
                    break
        if matched is not None:
            merge_records(matched, rec)
        else:
            deduped.append(rec)
            title_index.append((tkey, rec))

    # Also merge preprint records whose preprint_doi matches another record's preprint_doi
    by_preprint: Dict[str, PaperRecord] = {}
    final: List[PaperRecord] = []
    for rec in deduped:
        if rec.preprint_doi and rec.preprint_doi in by_preprint:
            existing = by_preprint[rec.preprint_doi]
            # Prefer journal-published record as primary
            if existing.doc_type == "preprint" and rec.doc_type != "preprint":
                merge_records(rec, existing)
                idx = final.index(existing)
                final[idx] = rec
                by_preprint[rec.preprint_doi] = rec
            else:
                merge_records(existing, rec)
        else:
            if rec.preprint_doi:
                by_preprint[rec.preprint_doi] = rec
            final.append(rec)

    return final


JOURNAL_CANONICAL_ALIASES: Dict[str, List[str]] = {
    "pnas": [
        "proceedings of the national academy of sciences",
        "proceedings of the national academy of sciences of the united states of america",
        "proc natl acad sci u s a",
        "proc natl acad sci usa",
        "proc natl acad sci",
    ],
    "nature communications": ["nat commun", "nat comm"],
    "science advances": ["sci adv"],
    "advanced science": ["adv sci"],
    "nature plants": ["nat plants"],
    "molecular plant": ["mol plant"],
    "plant cell": ["the plant cell", "plant cell"],
    "annual review of plant biology": ["annu rev plant biol", "ann rev plant biol"],
    "trends in plant science": ["trends plant sci"],
    "plant physiology": ["plant physiol"],
    "plant journal": ["the plant journal", "plant j"],
    "new phytologist": ["new phytol"],
    "plant biotechnology journal": ["plant biotechnol j", "pbj"],
    "journal of integrative plant biology": ["jipb", "j integr plant biol"],
    "plant communications": ["plant commun"],
    "current opinion in plant biology": ["curr opin plant biol"],
    "horticulture research": ["hortic res"],
    "horticulture advances": ["hortic adv"],
    "molecular horticulture": ["mol hortic"],
    "horticultural plant journal": ["hortic plant j"],
    "advanced biotechnology": ["adv biotechnol"],
    "abiotech": ["a biotech"],
    "plant phenomics": ["plant phenom"],
    "medicinal plant biology": ["med plant biol"],
    "plant diversity": ["plant divers"],
    "vegetable research": ["veg res"],
    "fruit research": ["fruit res"],
    "phytochemistry": ["phytochem"],
    "phytomedicine": ["phytomed"],
    "journal of ethnopharmacology": ["j ethnopharmacol"],
    "industrial crops and products": ["ind crops prod"],
    "bmc plant biology": ["bmc plant biol"],
    "frontiers in plant science": ["front plant sci"],
    "journal of experimental botany": ["j exp bot"],
    "plant science": ["plant sci"],
    "physiologia plantarum": ["physiol plant"],
    "plant and cell physiology": ["plant cell physiol"],
    "plant molecular biology": ["plant mol biol"],
    "theoretical and applied genetics": ["theor appl genet", "tag"],
    "plant genome": ["the plant genome", "plant genom"],
    "international journal of molecular sciences": ["int j mol sci", "ijms"],
    "scientific reports": ["sci rep"],
    "plos one": ["plo s one"],
}


def normalize_journal_name(raw: Optional[str]) -> str:
    """Normalize journal title (strip parenthetical location, subtitle after ':', leading 'the ')."""
    if not raw:
        return ""
    s = raw.strip().lower()
    # Strip subtitle after ':' or '=' (e.g., "Plant science : an international journal...")
    s = re.split(r"\s*[:=]\s*", s, maxsplit=1)[0]
    # Strip parenthetical suffixes like "(Basel, Switzerland)"
    s = re.sub(r"\s*\([^)]*\)\s*", " ", s)
    # Normalize & -> and, collapse punctuation/spaces
    s = s.replace("&", " and ")
    s = re.sub(r"[^a-z0-9\s]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s.startswith("the "):
        s = s[4:].strip()
    return s


def build_preferred_journal_set(journals: Optional[List[str]]) -> set[str]:
    """Build exact-match normalized set including canonical abbreviations/full names."""
    out: set[str] = set()
    for j in journals or []:
        norm = normalize_journal_name(j)
        if not norm:
            continue
        out.add(norm)
        for alias in JOURNAL_CANONICAL_ALIASES.get(norm, []):
            out.add(normalize_journal_name(alias))
    return out


def is_preferred_journal(journal: str, preferred_journal_set: Optional[set[str]]) -> bool:
    if not journal or not preferred_journal_set:
        return False
    return normalize_journal_name(journal) in preferred_journal_set


def score_plant_relevance(
    rec: PaperRecord,
    ast_node: QueryNode,
    positive_terms: List[str],
    negative_terms: List[str],
    plant_positive_vocab: List[str],
    clinical_negative_vocab: List[str],
    current_year: Optional[int] = None,
    preferred_journals: Optional[List[str]] = None,
) -> float:
    """Compute 0-100 plant-biology relevance score with anti-medical disambiguation."""
    now_year = current_year or dt.date.today().year
    title_l = (rec.title or "").lower()
    abs_l = (rec.abstract or "").lower()
    journal_l = (rec.journal or "").lower()
    full_blob = f"{title_l} {abs_l} {journal_l}"

    score = 0.0

    # 1. Exact Boolean AST & Title-focus satisfaction (up to 45 pts)
    # Uses term_matches_text so plant gene names like SmABCG24 / LeABCG1 / OsABCB14 match ABCG/ABCB!
    title_term_hits = sum(1 for t in positive_terms if term_matches_text(t, title_l))
    if evaluate_ast_on_text(ast_node, title_l):
        score += 45.0
    elif evaluate_ast_on_text(ast_node, f"{title_l} {abs_l}"):
        score += 22.0 + min(18.0, title_term_hits * 10.0)
    else:
        hits_abs = sum(1 for t in positive_terms if term_matches_text(t, abs_l))
        denom = max(1, min(len(positive_terms), 4))
        score += min(24.0, (title_term_hits * 12.0 + hits_abs * 3.0) / denom * 2.0)

    # Extra precision bonus when a paper's title hits the primary molecular mechanism concept
    generic_plant_words = {
        "medicinal plant",
        "medicinal plants",
        "medicinal herb",
        "medicinal properties",
        "secondary metabolite",
        "specialized metabolite",
        "plant",
        "plants",
    } | {s.lower() for s in DEFAULT_MEDICINAL_PLANT_SPECIES}
    core_mech_terms = [t for t in positive_terms if t.lower() not in generic_plant_words]
    if core_mech_terms:
        mech_in_title = any(term_matches_text(t, title_l) for t in core_mech_terms)
        mech_in_abs = any(term_matches_text(t, abs_l) for t in core_mech_terms)
        if mech_in_title:
            score += 14.0
        elif not mech_in_abs:
            # Penalize papers that don't mention the core molecular mechanism at all (prevents snowball drift)
            score -= 22.0

    # 2. Plant biology domain anchor boost (up to 25 pts)
    plant_hits = sum(1 for kw in plant_positive_vocab if re.search(rf"\b{re.escape(kw.lower())}", full_blob))
    if plant_hits >= 4:
        score += 25.0
    elif plant_hits == 3:
        score += 20.0
    elif plant_hits == 2:
        score += 15.0
    elif plant_hits == 1:
        score += 9.0

    if preferred_journals is not None:
        pref_set = build_preferred_journal_set(preferred_journals)
        if is_preferred_journal(rec.journal, pref_set):
            score += 6.0
    elif any(
        p in journal_l
        for p in ("plant", "phytolog", "phytochem", "botan", "hortic", "agron", "crop", "ethnopharmacol", "natural products", "herb")
    ):
        score += 6.0

    # 3. Citation impact & recency balance (up to 20 pts)
    if rec.cited_by_count > 0:
        score += min(12.0, math.log10(rec.cited_by_count + 1) * 4.5)
    if rec.year:
        age = max(0, now_year - rec.year)
        if age <= 2:
            score += 8.0
        elif age <= 5:
            score += 5.5
        elif age <= 10:
            score += 3.0

    # 4. Multi-database consensus & co-citation bonus (up to 20 pts)
    if len(rec.sources) >= 3:
        score += 10.0
    elif len(rec.sources) == 2:
        score += 5.0
    if rec.cocitation_count >= 2:
        score += min(16.0, rec.cocitation_count * 6.0)

    # 5. Negative / clinical oncology / psychiatry disambiguation penalty
    user_pos_blob = " ".join(positive_terms).lower()
    for neg in negative_terms:
        if neg.lower() in full_blob:
            score -= 45.0
    clinical_hits = 0
    clinical_title_hits = 0
    for c_term in clinical_negative_vocab:
        ct = c_term.lower()
        if ct in user_pos_blob:
            continue
        if ct in full_blob:
            clinical_hits += 1
            if ct in title_l:
                clinical_title_hits += 1
    if clinical_hits > 0:
        # Heavy penalty if clinical/microbial noise appears, especially right in the title
        penalty = clinical_hits * (18.0 if plant_hits < 2 else 8.0) + clinical_title_hits * 12.0
        score -= penalty

    return round(max(0.0, min(100.0, score)), 2)


def _has_clinical_noise(
    rec: PaperRecord,
    positive_terms: List[str],
    clinical_negative_vocab: List[str],
) -> bool:
    blob = f"{rec.title or ''} {rec.abstract or ''} {rec.journal or ''}".lower()
    user_pos = " ".join(positive_terms).lower()
    for term in clinical_negative_vocab:
        t = term.lower()
        if t and t not in user_pos and t in blob:
            return True
    return False


def select_balanced_seeds(
    candidates: List[PaperRecord],
    min_seeds: int = 5,
    max_seeds: int = 8,
    current_year: Optional[int] = None,
    manual_seed_dois: Optional[List[str]] = None,
    client: Optional[CachedAPIClient] = None,
    openalex_api_key: str = "",
    email: str = "",
    positive_terms: Optional[List[str]] = None,
    clinical_negative_vocab: Optional[List[str]] = None,
    min_seed_relevance: float = 65.0,
) -> List[PaperRecord]:
    """Select balanced plant-biology seeds (manual DOIs first, then high-relevance classics/reviews/recent)."""
    now_year = current_year or dt.date.today().year
    pos_terms = positive_terms or []
    clin_vocab = clinical_negative_vocab or []

    eligible = [r for r in candidates if not r.is_retracted and (r.openalex_id or r.doi)]
    by_doi: Dict[str, PaperRecord] = {r.doi: r for r in eligible if r.doi}

    selected: List[PaperRecord] = []
    used_keys: set[str] = set()

    def _key(r: PaperRecord) -> str:
        return r.doi or r.openalex_id or normalize_title_key(r.title)

    # 0) Priority inclusion of user-supplied --seed-dois
    for raw_doi in manual_seed_dois or []:
        norm = normalize_doi(raw_doi)
        if not norm:
            continue
        rec = by_doi.get(norm)
        if rec is None and client is not None:
            rec = fetch_work_by_doi(client, norm, api_key=openalex_api_key, email=email)
            if rec is not None:
                rec.discovery_round = "Manual-Seed"
                if "ManualSeed" not in rec.sources:
                    rec.sources.append("ManualSeed")
        if rec is not None:
            k = _key(rec)
            if k not in used_keys:
                selected.append(rec)
                used_keys.add(k)

    target_max = max(max_seeds, len(selected))

    def _add(pool: List[PaperRecord], quota: int) -> None:
        added = 0
        for r in pool:
            if len(selected) >= target_max or added >= quota:
                break
            k = _key(r)
            if k in used_keys:
                continue
            selected.append(r)
            used_keys.add(k)
            added += 1

    if not eligible:
        return selected

    top_pool = sorted(eligible, key=lambda r: r.relevance_score, reverse=True)
    # Strict plant-clean seed pool: high relevance (>= 65) AND free of clinical/animal pharmacology noise
    clean_strong = [
        r
        for r in top_pool
        if r.relevance_score >= min_seed_relevance
        and not _has_clinical_noise(r, pos_terms, clin_vocab)
    ]
    if len(clean_strong) < min_seeds:
        # Relax gracefully if narrow query has fewer than min_seeds papers >= 65
        clean_strong = [
            r for r in top_pool if not _has_clinical_noise(r, pos_terms, clin_vocab)
        ][: max(25, min_seeds * 3)]
    strong_pool = clean_strong or top_pool[:30]

    # 1) Foundational high-cited (weighted by relevance + log citations so off-topic high-cited papers cannot hijack)
    by_cited = sorted(
        strong_pool,
        key=lambda r: (r.relevance_score * 0.65 + math.log10(r.cited_by_count + 1) * 18.0),
        reverse=True,
    )
    _add(by_cited, 3)

    # 2) Key reviews (1-2)
    reviews = [r for r in strong_pool if classify_paper_category(r) == "review"]
    reviews.sort(
        key=lambda r: (r.relevance_score * 0.7 + math.log10(r.cited_by_count + 1) * 15.0),
        reverse=True,
    )
    _add(reviews, 2)

    # 3) Recent frontier (last 3 years, 2-3)
    recent = [r for r in strong_pool if r.year and r.year >= now_year - 3]
    recent.sort(key=lambda r: (r.relevance_score, r.cited_by_count), reverse=True)
    _add(recent, 3)

    # Fill up to min_seeds if needed
    if len(selected) < min_seeds:
        _add(strong_pool, min_seeds - len(selected))

    return selected[:target_max]


def run_snowballing(
    client: CachedAPIClient,
    round0_records: List[PaperRecord],
    seeds: List[PaperRecord],
    ast_node: QueryNode,
    positive_terms: List[str],
    negative_terms: List[str],
    plant_positive_vocab: List[str],
    clinical_negative_vocab: List[str],
    api_key: str = "",
    ncbi_api_key: str = "",
    email: str = "",
    backward_max_refs: int = 600,
    forward_per_seed_limit: int = 60,
    min_relevance_score: float = 30.0,
    min_cocited_relevance_score: float = 20.0,
    preferred_journals: Optional[List[str]] = None,
) -> Tuple[List[PaperRecord], Dict[str, Any]]:
    """Backward (unbiased round-robin, no year floor) + Dual-track Forward snowballing + PubMed abstract enrichment."""
    stats: Dict[str, Any] = {
        "seeds_used": 0,
        "backward_ids_collected": 0,
        "backward_fetched": 0,
        "forward_fetched": 0,
        "abstracts_enriched_via_pubmed": 0,
        "snowball_kept": 0,
        "preprints_resolved_to_journal": 0,
    }

    # Ensure seeds have OpenAlex IDs & referenced_works populated
    resolved_seeds: List[PaperRecord] = []
    for seed in seeds:
        if (not seed.openalex_id or not seed.referenced_works) and seed.doi:
            oa_rec = fetch_work_by_doi(client, seed.doi, api_key=api_key, email=email)
            if oa_rec:
                merge_records(seed, oa_rec)
        if seed.openalex_id:
            resolved_seeds.append(seed)
    stats["seeds_used"] = len(resolved_seeds)

    # 1. Backward snowballing (ALL co-cited >=2 first, then Round-Robin across seeds newest-first up to backward_max_refs)
    ref_counter: Counter[str] = Counter()
    seed_ref_lists: List[List[str]] = []
    # Sort seeds newest-first for round-robin so 2024-2026 citations from newest seeds are NEVER starved
    for seed in sorted(resolved_seeds, key=lambda s: (s.year or 0, s.relevance_score), reverse=True):
        s_refs: List[str] = []
        for ref_id in seed.referenced_works:
            short = ref_id.split("/")[-1]
            if short.startswith("W"):
                ref_counter[short] += 1
                s_refs.append(short)
        if s_refs:
            # Reverse seed's ref list so highest-ID (newest!) refs come earlier in round-robin
            seed_ref_lists.append(list(reversed(s_refs)))

    ranked_ref_ids: List[str] = []
    picked: set[str] = set()
    # Pass A: ALL co-cited references (count >= 2)
    for rid, cnt in ref_counter.most_common():
        if cnt < 2:
            break
        if rid not in picked:
            ranked_ref_ids.append(rid)
            picked.add(rid)
        if len(ranked_ref_ids) >= backward_max_refs:
            break
    # Pass B: Round-Robin across all seeds for remaining count == 1 references
    pos_idx = 0
    while len(ranked_ref_ids) < backward_max_refs and seed_ref_lists:
        progressed = False
        for s_refs in seed_ref_lists:
            if pos_idx < len(s_refs):
                progressed = True
                rid = s_refs[pos_idx]
                if rid not in picked:
                    ranked_ref_ids.append(rid)
                    picked.add(rid)
                    if len(ranked_ref_ids) >= backward_max_refs:
                        break
        if not progressed:
            break
        pos_idx += 1

    stats["backward_ids_collected"] = len(ranked_ref_ids)
    backward_recs = fetch_works_by_ids(
        client, ranked_ref_ids, api_key=api_key, email=email, discovery_round="Snowball-Backward"
    )
    for r in backward_recs:
        r.cocitation_count = ref_counter.get(r.openalex_id, 1)
    stats["backward_fetched"] = len(backward_recs)

    # 2. Dual-track Forward snowballing (high-cited + newest)
    forward_recs: List[PaperRecord] = []
    for seed in resolved_seeds:
        cites = fetch_citing_works(
            client,
            seed.openalex_id,
            limit=forward_per_seed_limit,
            api_key=api_key,
            email=email,
        )
        forward_recs.extend(cites)
    stats["forward_fetched"] = len(forward_recs)

    # 2.5 Enrich missing abstracts (e.g., Elsevier works on OpenAlex) from PubMed XML before scoring!
    sb_raw = backward_recs + forward_recs
    missing_abs_pmids = [r.pmid for r in sb_raw if not r.abstract and r.pmid]
    if missing_abs_pmids:
        pm_enriched = fetch_pubmed_records_by_pmids(
            client, missing_abs_pmids, api_key=ncbi_api_key, email=email
        )
        for rec in sb_raw:
            if not rec.abstract and rec.pmid and rec.pmid in pm_enriched:
                merge_records(rec, pm_enriched[rec.pmid])
                if rec.abstract:
                    stats["abstracts_enriched_via_pubmed"] += 1

    # 3. Filter snowballed hits for plant relevance to prevent cross-domain drift
    kept_snowball: List[PaperRecord] = []
    for rec in sb_raw:
        if rec.is_retracted:
            continue
        rec.relevance_score = score_plant_relevance(
            rec,
            ast_node=ast_node,
            positive_terms=positive_terms,
            negative_terms=negative_terms,
            plant_positive_vocab=plant_positive_vocab,
            clinical_negative_vocab=clinical_negative_vocab,
            preferred_journals=preferred_journals,
        )
        threshold = min_cocited_relevance_score if rec.cocitation_count >= 2 else min_relevance_score
        if rec.relevance_score >= threshold:
            kept_snowball.append(rec)
    stats["snowball_kept"] = len(kept_snowball)

    # 4. Merge Round 0 + snowballed & deduplicate
    merged = deduplicate_records(list(round0_records) + kept_snowball)

    # 5. Preprint-to-journal resolution for bioRxiv records
    for rec in merged:
        if rec.doc_type == "preprint" and (rec.preprint_doi or rec.doi.startswith("10.1101/")):
            pdoi = rec.preprint_doi or rec.doi
            info = lookup_biorxiv_doi(client, pdoi)
            if info:
                rec.preprint_doi = pdoi
                rec.biorxiv_version = info.get("version") or rec.biorxiv_version
                if info.get("pdf_url") and info["pdf_url"] not in rec.oa_pdf_urls:
                    rec.oa_pdf_urls.insert(0, info["pdf_url"])
                pub_doi = info.get("published_doi")
                if pub_doi and pub_doi != pdoi:
                    rec.doi = pub_doi
                    rec.doc_type = "article"
                    # Enrich with OpenAlex published metadata if available
                    oa_pub = fetch_work_by_doi(client, pub_doi, api_key=api_key, email=email)
                    if oa_pub:
                        merge_records(rec, oa_pub)
                    stats["preprints_resolved_to_journal"] += 1

    # Re-deduplicate after preprint-to-journal resolution and re-score everything consistently
    final_merged = deduplicate_records(merged)
    for rec in final_merged:
        rec.relevance_score = score_plant_relevance(
            rec,
            ast_node=ast_node,
            positive_terms=positive_terms,
            negative_terms=negative_terms,
            plant_positive_vocab=plant_positive_vocab,
            clinical_negative_vocab=clinical_negative_vocab,
            preferred_journals=preferred_journals,
        )

    final_merged.sort(key=lambda r: (r.relevance_score, r.cited_by_count), reverse=True)
    return final_merged, stats
