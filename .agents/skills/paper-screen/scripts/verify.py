"""Mandatory 3-way metadata verification gate (Crossref + OpenAlex + PubMed + bioRxiv)."""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from rapidfuzz import fuzz

from http_client import CachedAPIClient
from models import (
    PaperRecord,
    clean_title_text,
    extract_surname,
    merge_records,
    normalize_doi,
    normalize_title_key,
)
from sources.biorxiv import lookup_biorxiv_doi
from sources.openalex import fetch_work_by_doi
from sources.pubmed import fetch_pubmed_records_by_pmids


CROSSREF_BASE = "https://api.crossref.org/works"


def _fetch_crossref_by_doi(
    client: CachedAPIClient, doi: str, email: str = ""
) -> Optional[Dict[str, Any]]:
    clean = normalize_doi(doi)
    if not clean:
        return None
    url = f"{CROSSREF_BASE}/{quote(clean, safe='/')}"
    params = {"mailto": email} if email else None
    data, status, _, _ = client.get_cached(
        service="crossref", url=url, params=params, expect_json=True
    )
    if status != 200 or not isinstance(data, dict):
        return None
    return data.get("message")


def _crossref_extract(msg: Dict[str, Any]) -> Dict[str, Any]:
    titles = msg.get("title") or []
    title = clean_title_text(titles[0]) if titles else ""

    year: Optional[int] = None
    for key in ("published-print", "published-online", "issued", "created"):
        parts = (msg.get(key) or {}).get("date-parts") or []
        if parts and parts[0] and isinstance(parts[0][0], int):
            year = int(parts[0][0])
            break

    authors: List[str] = []
    for a in msg.get("author") or []:
        if not isinstance(a, dict):
            continue
        fam = (a.get("family") or "").strip()
        giv = (a.get("given") or "").strip()
        name = f"{fam}, {giv}".strip(", ") if fam else (a.get("name") or "").strip()
        if name:
            authors.append(name)

    containers = msg.get("container-title") or []
    journal = clean_title_text(containers[0]) if containers else ""

    # Check retraction and corrigendum/erratum signals in Crossref
    is_retracted = False
    ret_reason = ""
    tl = title.lower()
    if "retract" in tl:
        is_retracted = True
        ret_reason = "Crossref title indicates retraction"
    elif tl.startswith(("corrigendum to", "erratum to", "erratum:", "corrigendum:", "author correction:", "publisher correction:")):
        is_retracted = True
        ret_reason = "Corrigendum / Erratum notice (excluded)"
    for upd in msg.get("update-to") or []:
        if isinstance(upd, dict) and "retract" in str(upd.get("type", "")).lower():
            is_retracted = True
            ret_reason = "Crossref update-to retraction"
    relation = msg.get("relation") or {}
    if isinstance(relation, dict):
        for rel_k in relation.keys():
            if "retract" in rel_k.lower():
                is_retracted = True
                ret_reason = f"Crossref relation {rel_k}"

    pdf_links: List[str] = []
    for lk in msg.get("link") or []:
        if isinstance(lk, dict) and "pdf" in str(lk.get("content-type", "")).lower():
            u = lk.get("URL")
            if u:
                pdf_links.append(str(u))

    cr_type = str(msg.get("type") or "").lower()
    if cr_type == "posted-content" and str(msg.get("institution", [{}])[0].get("name", "") if isinstance(msg.get("institution"), list) and msg.get("institution") else "").lower() == "biorxiv":
        journal = journal or "bioRxiv"

    return {
        "title": title,
        "year": year,
        "authors": authors,
        "journal": journal,
        "is_retracted": is_retracted,
        "retraction_reason": ret_reason,
        "pdf_links": pdf_links,
        "type": cr_type,
    }


def _authors_compatible(cand_authors: List[str], ref_authors: List[str]) -> bool:
    if not cand_authors or not ref_authors:
        return True
    cand_surnames = {extract_surname(a) for a in (cand_authors[0], cand_authors[-1]) if a}
    ref_surnames = {extract_surname(a) for a in ref_authors if a}
    cand_surnames.discard("")
    ref_surnames.discard("")
    if not cand_surnames or not ref_surnames:
        return True
    if cand_surnames & ref_surnames:
        return True
    # Allow minor transliteration fuzziness (e.g., Mueller vs Muller)
    for cs in cand_surnames:
        for rs in ref_surnames:
            if fuzz.ratio(cs, rs) >= 85.0:
                return True
    return False


def verify_candidates(
    client: CachedAPIClient,
    candidates: List[PaperRecord],
    max_papers: int = 500,
    min_relevance_score: float = 60.0,
    title_threshold: float = 88.0,
    year_tolerance: int = 1,
    require_author_match: bool = True,
    openalex_api_key: str = "",
    ncbi_api_key: str = "",
    email: str = "",
) -> Tuple[List[PaperRecord], List[Tuple[PaperRecord, str]]]:
    """Verify candidates meeting `min_relevance_score` (up to `max_papers`); return (verified, rejected)."""
    verified: List[PaperRecord] = []
    rejected: List[Tuple[PaperRecord, str]] = []

    if min_relevance_score > 0:
        eligible = [
            r
            for r in candidates
            if r.relevance_score >= min_relevance_score or r.discovery_round == "Manual-Seed"
        ]
    else:
        eligible = list(candidates)

    # Pre-fetch PubMed batch for eligible candidates (up to max_papers + buffer for rejections)
    inspect_slice = eligible[: max(max_papers + 40, int(max_papers * 1.2))]
    pmids = [r.pmid for r in inspect_slice if r.pmid]
    pubmed_map = fetch_pubmed_records_by_pmids(
        client, pmids, api_key=ncbi_api_key, email=email
    )

    for rec in inspect_slice:
        if len(verified) >= max_papers:
            break

        # Gate A: Zero-hallucination provenance check
        if not rec.raw_trace_files and not rec.sources:
            rec.verification_status = "REJECTED"
            rejected.append((rec, "Zero-hallucination gate failed: missing API provenance"))
            continue

        # Gate B: Already marked retracted
        if rec.is_retracted:
            rec.verification_status = "REJECTED"
            rejected.append((rec, f"Retracted/Erratum: {rec.retraction_reason or 'source flag'}"))
            continue

        # Cross-enrich from PubMed if PMID present
        pm_rec = pubmed_map.get(rec.pmid) if rec.pmid else None
        if pm_rec:
            if pm_rec.is_retracted:
                rec.is_retracted = True
                rec.verification_status = "REJECTED"
                rejected.append((rec, f"PubMed retraction gate: {pm_rec.retraction_reason}"))
                continue
            merge_records(rec, pm_rec)

        # Case 1: bioRxiv preprint verification
        is_biorxiv_only = (
            (rec.doi.startswith("10.1101/") and rec.doc_type == "preprint")
            or (not rec.doi and rec.preprint_doi.startswith("10.1101/"))
        )
        if is_biorxiv_only:
            pdoi = rec.preprint_doi or rec.doi
            bx = lookup_biorxiv_doi(client, pdoi)
            if not bx:
                rec.verification_status = "REJECTED"
                rejected.append((rec, f"bioRxiv API could not verify preprint DOI {pdoi}"))
                continue
            if "withdrawn" in bx.get("title", "").lower():
                rec.is_retracted = True
                rec.verification_status = "REJECTED"
                rejected.append((rec, "bioRxiv preprint withdrawn"))
                continue
            sim = fuzz.ratio(normalize_title_key(rec.title), normalize_title_key(bx["title"]))
            if sim < title_threshold:
                rec.verification_status = "REJECTED"
                rejected.append((rec, f"bioRxiv title mismatch (sim={sim:.1f}%)"))
                continue
            rec.title = bx["title"] or rec.title
            rec.biorxiv_version = bx["version"]
            if bx.get("pdf_url") and bx["pdf_url"] not in rec.oa_pdf_urls:
                rec.oa_pdf_urls.insert(0, bx["pdf_url"])
            if bx.get("published_doi") and bx["published_doi"] != pdoi:
                # Re-route to journal DOI verification below!
                rec.preprint_doi = pdoi
                rec.doi = bx["published_doi"]
                rec.doc_type = "article"
            else:
                rec.doi = pdoi
                rec.preprint_doi = pdoi
                rec.journal = "bioRxiv (Preprint)"
                rec.verification_status = "PREPRINT_ONLY"
                rec.verification_notes = f"bioRxiv API verified (v{bx['version']}, title sim={sim:.1f}%)"
                verified.append(rec)
                continue

        # Case 2: Standard DOI verification via Crossref (+ OpenAlex cross-check)
        if rec.doi:
            cr_msg = _fetch_crossref_by_doi(client, rec.doi, email=email)
            oa_rec = None
            if not rec.openalex_id or not cr_msg:
                oa_rec = fetch_work_by_doi(client, rec.doi, api_key=openalex_api_key, email=email)
                if oa_rec:
                    if oa_rec.is_retracted:
                        rec.is_retracted = True
                        rec.verification_status = "REJECTED"
                        rejected.append((rec, "OpenAlex retraction flag during verification"))
                        continue
                    merge_records(rec, oa_rec)

            if cr_msg:
                cr = _crossref_extract(cr_msg)
                if cr["is_retracted"]:
                    rec.is_retracted = True
                    rec.verification_status = "REJECTED"
                    rejected.append((rec, f"Crossref retraction gate: {cr['retraction_reason']}"))
                    continue
                sim = fuzz.ratio(normalize_title_key(rec.title), normalize_title_key(cr["title"]))
                if sim < title_threshold:
                    rec.verification_status = "REJECTED"
                    rejected.append((rec, f"Crossref title mismatch (sim={sim:.1f}% vs '{cr['title'][:60]}')"))
                    continue
                if rec.year and cr["year"] and abs(rec.year - cr["year"]) > max(year_tolerance, 2):
                    rec.verification_status = "REJECTED"
                    rejected.append((rec, f"Year conflict: candidate={rec.year}, Crossref={cr['year']}"))
                    continue
                if require_author_match and not _authors_compatible(rec.authors, cr["authors"]):
                    rec.verification_status = "REJECTED"
                    rejected.append((rec, "Author surname mismatch against Crossref"))
                    continue

                # Harmonize authoritative metadata from Crossref
                if cr["title"]:
                    rec.title = cr["title"]
                if cr["year"]:
                    rec.year = cr["year"]
                if cr["journal"] and (not rec.journal or rec.journal.lower() == "biorxiv"):
                    rec.journal = cr["journal"]
                if not rec.authors and cr["authors"]:
                    rec.authors = cr["authors"]
                for lk in cr["pdf_links"]:
                    if lk not in rec.oa_pdf_urls:
                        rec.oa_pdf_urls.append(lk)

                rec.verification_status = (
                    "PREPRINT_ONLY" if rec.doi.startswith("10.1101/") else "VERIFIED"
                )
                rec.verification_notes = f"Crossref verified (title sim={sim:.1f}%)"
                verified.append(rec)
                continue

            # Fallback if Crossref transiently failed but BOTH PubMed and OpenAlex confirm
            if pm_rec and (oa_rec or rec.openalex_id):
                rec.verification_status = "VERIFIED"
                rec.verification_notes = "Verified via PubMed + OpenAlex consensus"
                verified.append(rec)
                continue

            rec.verification_status = "REJECTED"
            rejected.append((rec, f"DOI {rec.doi} could not be resolved on Crossref"))
            continue

        # Case 3: No DOI — accept ONLY if verified in PubMed XML with valid PMID
        if pm_rec and rec.pmid:
            sim = fuzz.ratio(normalize_title_key(rec.title), normalize_title_key(pm_rec.title))
            if sim >= title_threshold:
                rec.verification_status = "VERIFIED"
                rec.verification_notes = f"PubMed PMID:{rec.pmid} verified (no DOI)"
                verified.append(rec)
                continue

        rec.verification_status = "REJECTED"
        rejected.append((rec, "Missing both resolvable DOI and verified PMID"))

    return verified, rejected
