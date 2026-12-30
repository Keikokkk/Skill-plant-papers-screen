"""OpenAlex Works API adapter (2026 API-key auth, cursor pagination, citation snowballing helpers)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from http_client import CachedAPIClient
from models import (
    PaperRecord,
    clean_title_text,
    normalize_doi,
    reconstruct_openalex_abstract,
)
from query_builder import QueryNode, evaluate_ast_on_text


OPENALEX_WORKS_URL = "https://api.openalex.org/works"
COMPACT_SELECT = (
    "id,doi,ids,title,authorships,publication_year,primary_location,locations,"
    "best_oa_location,referenced_works,cited_by_count,is_retracted,type,"
    "abstract_inverted_index,primary_topic"
)


def parse_openalex_work(
    work: Dict[str, Any],
    trace_file: str = "",
    discovery_round: str = "Round 0",
) -> Optional[PaperRecord]:
    title = clean_title_text(work.get("title"))
    if not title:
        return None

    doi = normalize_doi(work.get("doi"))
    ids = work.get("ids") or {}
    pmid_raw = str(ids.get("pmid") or "")
    pmid = pmid_raw.rstrip("/").split("/")[-1] if pmid_raw else ""
    pmcid_raw = str(ids.get("pmcid") or "")
    pmcid = pmcid_raw.rstrip("/").split("/")[-1].upper() if pmcid_raw else ""
    if pmcid and not pmcid.startswith("PMC"):
        pmcid = f"PMC{pmcid}"

    authors: List[str] = []
    for auth in work.get("authorships") or []:
        if isinstance(auth, dict):
            name = (auth.get("author") or {}).get("display_name") or auth.get("raw_author_name") or ""
            if name:
                authors.append(name.strip())

    prim = work.get("primary_location") or {}
    src = prim.get("source") or {}
    journal = str(src.get("display_name") or "").strip()

    oa_urls: List[str] = []
    best_oa = work.get("best_oa_location") or {}
    if best_oa.get("pdf_url"):
        oa_urls.append(str(best_oa["pdf_url"]))
    if pmcid:
        epmc_pdf = f"https://europepmc.org/backend/ptpmcrender.fcgi?accid={pmcid}&blobtype=pdf"
        if epmc_pdf not in oa_urls:
            oa_urls.insert(0, epmc_pdf)

    preprint_doi = doi if doi.startswith("10.1101/") else ""
    for loc in work.get("locations") or []:
        if not isinstance(loc, dict):
            continue
        p_url = loc.get("pdf_url")
        if p_url and p_url not in oa_urls:
            oa_urls.append(str(p_url))
        # Detect bioRxiv preprint URL on published works (for Mode B fallback!)
        l_url = str(loc.get("landing_page_url") or "")
        if not preprint_doi and "biorxiv.org/content/10.1101/" in l_url:
            tail = l_url.split("biorxiv.org/content/", 1)[1].split("v")[0].rstrip("/")
            cand = normalize_doi(tail)
            if cand.startswith("10.1101/"):
                preprint_doi = cand

    wtype = str(work.get("type") or "article").lower()
    if wtype == "preprint" or (journal.lower() == "biorxiv" and doi.startswith("10.1101/")):
        doc_type = "preprint"
    elif wtype == "review":
        doc_type = "review"
    else:
        doc_type = "article"

    is_retracted = bool(work.get("is_retracted", False))
    abstract = reconstruct_openalex_abstract(work.get("abstract_inverted_index"))
    ref_ids = [
        str(r).split("/")[-1]
        for r in (work.get("referenced_works") or [])
        if isinstance(r, str) and r
    ]

    oa_id = str(work.get("id") or "").split("/")[-1]
    sources = ["bioRxiv", "OpenAlex"] if journal.lower() == "biorxiv" else ["OpenAlex"]

    return PaperRecord(
        title=title,
        authors=authors,
        year=int(work["publication_year"]) if work.get("publication_year") else None,
        journal=journal,
        doi=doi,
        pmid=pmid,
        pmcid=pmcid,
        openalex_id=oa_id,
        preprint_doi=preprint_doi,
        abstract=abstract,
        doc_type=doc_type,
        sources=sources,
        discovery_round=discovery_round,
        cited_by_count=int(work.get("cited_by_count") or 0),
        referenced_works=ref_ids,
        oa_pdf_urls=oa_urls,
        landing_url=str(prim.get("landing_page_url") or ""),
        is_retracted=is_retracted,
        retraction_reason="OpenAlex is_retracted=true" if is_retracted else "",
        raw_trace_files=[trace_file] if trace_file else [],
    )


def _auth_headers_params(api_key: str, email: str) -> Tuple[Dict[str, str], Dict[str, Any]]:
    headers: Dict[str, str] = {}
    params: Dict[str, Any] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if email:
        params["mailto"] = email
    return headers, params


def search_openalex(
    client: CachedAPIClient,
    openalex_query: str,
    positive_terms: List[str],
    ast_node: QueryNode,
    year_from: int,
    year_to: int,
    limit: int = 500,
    page_size: int = 200,
    api_key: str = "",
    email: str = "",
    raw_dir: Optional[Path] = None,
    openalex_chunks: Optional[List[str]] = None,
) -> Tuple[List[PaperRecord], Dict[str, Any]]:
    """Search OpenAlex works across chunked Boolean subqueries with cursor pagination."""
    meta: Dict[str, Any] = {"status": "ok", "fetched": 0, "warnings": []}
    if raw_dir:
        raw_dir.mkdir(parents=True, exist_ok=True)

    service = "openalex_with_key" if api_key else "openalex_no_key"
    headers, base_params = _auth_headers_params(api_key, email)
    subqueries = [q for q in (openalex_chunks or [openalex_query]) if q]

    records: List[PaperRecord] = []
    seen_ids: set[str] = set()
    per_chunk_cap = max(80, (limit // max(1, len(subqueries))) + 60)

    for c_idx, sq in enumerate(subqueries, start=1):
        filter_str = (
            f"title_and_abstract.search:{sq},"
            f"publication_year:{year_from}-{year_to},"
            f"type:article|preprint|review"
        )
        cursor = "*"
        page = 1
        chunk_count = 0
        fallback_used = False

        while len(records) < limit and chunk_count < per_chunk_cap:
            params: Dict[str, Any] = {
                **base_params,
                "per-page": min(page_size, 200),
                "cursor": cursor,
                "select": COMPACT_SELECT,
                "sort": "relevance_score:desc",
            }
            if not fallback_used:
                params["filter"] = filter_str
            else:
                params["search"] = " ".join(positive_terms[:8])
                params["filter"] = f"publication_year:{year_from}-{year_to},type:article|preprint|review"

            data, status, _, cache_path = client.get_cached(
                service=service,
                url=OPENALEX_WORKS_URL,
                params=params,
                headers=headers,
                expect_json=True,
            )

            if status == 400 and page == 1 and not fallback_used:
                fallback_used = True
                meta["warnings"].append(f"OpenAlex 子查询 {c_idx} 布尔过滤返回 400，已切换全文检索 + 本地布尔过滤。")
                continue

            if status != 200 or not isinstance(data, dict):
                meta["warnings"].append(f"OpenAlex 子查询 {c_idx} 第 {page} 页返回异常 (HTTP {status})。")
                break

            trace_rel = str(cache_path) if cache_path else ""
            if raw_dir:
                out_f = raw_dir / f"openalex_c{c_idx:02d}_p{page:03d}.json"
                out_f.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                trace_rel = str(out_f)

            results = data.get("results") or []
            if not results:
                break

            for w in results:
                rec = parse_openalex_work(w, trace_file=trace_rel, discovery_round="Round 0")
                if not rec:
                    continue
                if fallback_used and not evaluate_ast_on_text(ast_node, f"{rec.title} {rec.abstract}"):
                    continue
                uid = rec.doi or rec.openalex_id or rec.title.lower()
                if uid in seen_ids:
                    continue
                seen_ids.add(uid)
                records.append(rec)
                chunk_count += 1
                if len(records) >= limit or chunk_count >= per_chunk_cap:
                    break

            next_cursor = (data.get("meta") or {}).get("next_cursor")
            if not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
            page += 1
            if not api_key and page > 2:
                meta["warnings"].append("未配置 OPENALEX_API_KEY，已限制游标翻页深度。")
                break

    meta["fetched"] = len(records)
    return records[:limit], meta


def fetch_works_by_ids(
    client: CachedAPIClient,
    openalex_ids: List[str],
    api_key: str = "",
    email: str = "",
    discovery_round: str = "Snowball-Backward",
) -> List[PaperRecord]:
    """Batch fetch up to 50 OpenAlex works per call (ideal for backward snowballing)."""
    clean_ids = [i.split("/")[-1] for i in dict.fromkeys(openalex_ids) if i and "W" in i]
    if not clean_ids:
        return []
    service = "openalex_with_key" if api_key else "openalex_no_key"
    headers, base_params = _auth_headers_params(api_key, email)
    out: List[PaperRecord] = []

    for idx in range(0, len(clean_ids), 50):
        chunk = clean_ids[idx : idx + 50]
        params = {
            **base_params,
            "filter": "openalex:" + "|".join(chunk),
            "per-page": 50,
            "select": COMPACT_SELECT,
        }
        data, status, _, cache_path = client.get_cached(
            service=service,
            url=OPENALEX_WORKS_URL,
            params=params,
            headers=headers,
            expect_json=True,
        )
        if status != 200 or not isinstance(data, dict):
            continue
        for w in data.get("results") or []:
            rec = parse_openalex_work(
                w, trace_file=str(cache_path) if cache_path else "", discovery_round=discovery_round
            )
            if rec:
                out.append(rec)
    return out


def fetch_citing_works(
    client: CachedAPIClient,
    seed_openalex_id: str,
    limit: int = 60,
    api_key: str = "",
    email: str = "",
) -> List[PaperRecord]:
    """Dual-track forward snowballing: high-cited citing works + newest citing works (captures 0-cite 2025/2026 breakthroughs)."""
    short_id = seed_openalex_id.split("/")[-1]
    if not short_id:
        return []
    service = "openalex_with_key" if api_key else "openalex_no_key"
    headers, base_params = _auth_headers_params(api_key, email)
    half = max(15, min(limit // 2, 100))

    out: List[PaperRecord] = []
    seen: set[str] = set()
    for sort_mode in ("cited_by_count:desc", "publication_year:desc"):
        params = {
            **base_params,
            "filter": f"cites:{short_id},type:article|preprint|review",
            "per-page": half,
            "sort": sort_mode,
            "select": COMPACT_SELECT,
        }
        data, status, _, cache_path = client.get_cached(
            service=service,
            url=OPENALEX_WORKS_URL,
            params=params,
            headers=headers,
            expect_json=True,
        )
        if status != 200 or not isinstance(data, dict):
            continue
        for w in data.get("results") or []:
            rec = parse_openalex_work(
                w, trace_file=str(cache_path) if cache_path else "", discovery_round="Snowball-Forward"
            )
            if not rec:
                continue
            uid = rec.doi or rec.openalex_id or rec.title.lower()
            if uid not in seen:
                seen.add(uid)
                out.append(rec)
    return out[:limit]


def fetch_work_by_doi(
    client: CachedAPIClient,
    doi: str,
    api_key: str = "",
    email: str = "",
) -> Optional[PaperRecord]:
    """Single-record DOI lookup on OpenAlex (free tier friendly, used for Stage 5 verification)."""
    clean = normalize_doi(doi)
    if not clean:
        return None
    service = "openalex_with_key" if api_key else "openalex_no_key"
    headers, base_params = _auth_headers_params(api_key, email)
    url = f"{OPENALEX_WORKS_URL}/https://doi.org/{clean}"
    data, status, _, cache_path = client.get_cached(
        service=service,
        url=url,
        params={**base_params, "select": COMPACT_SELECT},
        headers=headers,
        expect_json=True,
    )
    if status != 200 or not isinstance(data, dict):
        return None
    return parse_openalex_work(data, trace_file=str(cache_path) if cache_path else "")
