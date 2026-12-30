"""bioRxiv dual-channel retrieval: official plant_biology sweep + Europe PMC boolean + single-DOI resolver."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from http_client import CachedAPIClient
from models import PaperRecord, clean_title_text, normalize_doi
from query_builder import QueryNode, evaluate_ast_on_text


BIORXIV_DETAILS_BASE = "https://api.biorxiv.org/details/biorxiv"
EUROPEPMC_SEARCH_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"


def _parse_biorxiv_api_item(item: Dict[str, Any], trace_file: str) -> Optional[PaperRecord]:
    doi = normalize_doi(item.get("doi"))
    title = clean_title_text(item.get("title"))
    if not title:
        return None
    raw_authors = str(item.get("authors") or "")
    authors = [a.strip() for a in raw_authors.split(";") if a.strip()]
    date_str = str(item.get("date") or "")
    year = int(date_str[:4]) if len(date_str) >= 4 and date_str[:4].isdigit() else None
    version = str(item.get("version") or "1").strip()
    published_raw = str(item.get("published") or "").strip()
    published_doi = normalize_doi(published_raw) if published_raw and published_raw.upper() != "NA" else ""

    pdf_url = f"https://www.biorxiv.org/content/{doi}v{version}.full.pdf" if doi else ""
    is_withdrawn = "withdrawn" in title.lower()

    rec = PaperRecord(
        title=title,
        authors=authors,
        year=year,
        journal="bioRxiv",
        doi=published_doi or doi,
        preprint_doi=doi,
        biorxiv_version=version,
        abstract=str(item.get("abstract") or "").strip(),
        doc_type="article" if published_doi else "preprint",
        sources=["bioRxiv"],
        discovery_round="Round 0",
        oa_pdf_urls=[pdf_url] if pdf_url else [],
        landing_url=f"https://www.biorxiv.org/content/{doi}v{version}" if doi else "",
        is_retracted=is_withdrawn,
        retraction_reason="bioRxiv preprint withdrawn" if is_withdrawn else "",
        raw_trace_files=[trace_file] if trace_file else [],
    )
    return rec


def _parse_europepmc_item(item: Dict[str, Any], trace_file: str) -> Optional[PaperRecord]:
    doi = normalize_doi(item.get("doi"))
    title = clean_title_text(item.get("title"))
    if not title:
        return None
    au_str = str(item.get("authorString") or "")
    authors = [a.strip().rstrip(".") for a in au_str.split(",") if a.strip()]
    py = str(item.get("pubYear") or "")
    year = int(py[:4]) if py[:4].isdigit() else None
    abstract = str(item.get("abstractText") or "").strip()
    pdf_url = f"https://www.biorxiv.org/content/{doi}v1.full.pdf" if doi.startswith("10.1101/") else ""

    return PaperRecord(
        title=title,
        authors=authors,
        year=year,
        journal="bioRxiv",
        doi=doi,
        preprint_doi=doi if doi.startswith("10.1101/") else "",
        abstract=abstract,
        doc_type="preprint",
        sources=["bioRxiv"],
        discovery_round="Round 0",
        oa_pdf_urls=[pdf_url] if pdf_url else [],
        landing_url=f"https://doi.org/{doi}" if doi else "",
        raw_trace_files=[trace_file] if trace_file else [],
    )


def search_biorxiv(
    client: CachedAPIClient,
    europepmc_query: str,
    ast_node: QueryNode,
    limit: int = 500,
    recent_days: int = 180,
    max_recent_pages: int = 15,
    raw_dir: Optional[Path] = None,
) -> Tuple[List[PaperRecord], Dict[str, Any]]:
    """Combine Europe PMC full-history bioRxiv boolean search + official recent plant_biology sweep."""
    meta: Dict[str, Any] = {
        "status": "ok",
        "fetched_europepmc": 0,
        "fetched_official_recent": 0,
        "fetched": 0,
        "warnings": [],
    }
    if raw_dir:
        raw_dir.mkdir(parents=True, exist_ok=True)

    seen_dois: Dict[str, PaperRecord] = {}
    records: List[PaperRecord] = []

    # Channel 1: Europe PMC full-history bioRxiv Boolean search
    cursor = "*"
    page = 1
    while len(records) < limit:
        params = {
            "query": europepmc_query,
            "format": "json",
            "resultType": "core",
            "pageSize": min(100, limit - len(records)),
            "cursorMark": cursor,
        }
        data, status, _, cache_path = client.get_cached(
            service="europepmc", url=EUROPEPMC_SEARCH_URL, params=params, expect_json=True
        )
        if status != 200 or not isinstance(data, dict):
            meta["warnings"].append(f"Europe PMC bioRxiv 检索第 {page} 页失败 (HTTP {status})。")
            break

        trace_rel = str(cache_path) if cache_path else ""
        if raw_dir:
            out_f = raw_dir / f"biorxiv_epmc_p{page:03d}.json"
            out_f.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            trace_rel = str(out_f)

        items = (data.get("resultList") or {}).get("result") or []
        if not items:
            break
        for it in items:
            rec = _parse_europepmc_item(it, trace_rel)
            if not rec:
                continue
            key = rec.preprint_doi or rec.doi or rec.title.lower()
            if key not in seen_dois:
                seen_dois[key] = rec
                records.append(rec)
        meta["fetched_europepmc"] = len(records)

        next_cursor = data.get("nextCursorMark")
        if not next_cursor or next_cursor == cursor or len(items) < 100:
            break
        cursor = next_cursor
        page += 1

    # Channel 2: Official bioRxiv API recent plant_biology category sweep (catches zero-day preprints)
    today = dt.date.today()
    start_date = (today - dt.timedelta(days=recent_days)).isoformat()
    end_date = today.isoformat()
    offset = 0
    recent_matched = 0
    for p_idx in range(1, max_recent_pages + 1):
        url = f"{BIORXIV_DETAILS_BASE}/{start_date}/{end_date}/{offset}"
        data, status, _, cache_path = client.get_cached(
            service="biorxiv",
            url=url,
            params={"category": "plant_biology"},
            expect_json=True,
        )
        if status != 200 or not isinstance(data, dict):
            if p_idx == 1:
                meta["warnings"].append(f"bioRxiv 官方近期 plant_biology 扫描失败 (HTTP {status})。")
            break

        collection = data.get("collection") or []
        if not collection:
            break

        trace_rel = str(cache_path) if cache_path else ""
        if raw_dir:
            out_f = raw_dir / f"biorxiv_official_recent_p{p_idx:03d}.json"
            out_f.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            trace_rel = str(out_f)

        for item in collection:
            blob = f"{item.get('title', '')} {item.get('abstract', '')}"
            if not evaluate_ast_on_text(ast_node, blob):
                continue
            rec = _parse_biorxiv_api_item(item, trace_rel)
            if not rec:
                continue
            key = rec.preprint_doi or rec.doi or rec.title.lower()
            if key in seen_dois:
                # Enrich existing Europe PMC record with exact official version & published DOI
                existing = seen_dois[key]
                existing.biorxiv_version = rec.biorxiv_version or existing.biorxiv_version
                if rec.doi and rec.doi != rec.preprint_doi:
                    existing.doi = rec.doi
                    existing.doc_type = "article"
                for u in rec.oa_pdf_urls:
                    if u not in existing.oa_pdf_urls:
                        existing.oa_pdf_urls.insert(0, u)
            else:
                seen_dois[key] = rec
                records.append(rec)
                recent_matched += 1

        if len(collection) < 100 or len(records) >= limit:
            break
        offset += len(collection)

    meta["fetched_official_recent"] = recent_matched
    meta["fetched"] = len(records[:limit])
    return records[:limit], meta


def lookup_biorxiv_doi(client: CachedAPIClient, doi: str) -> Optional[Dict[str, Any]]:
    """Query official bioRxiv single-DOI endpoint to verify latest version & published journal DOI."""
    clean = normalize_doi(doi)
    if not clean.startswith("10.1101/"):
        return None
    url = f"{BIORXIV_DETAILS_BASE}/{clean}/na/json"
    data, status, _, _ = client.get_cached(service="biorxiv", url=url, expect_json=True)
    if status != 200 or not isinstance(data, dict):
        return None
    coll = data.get("collection") or []
    if not coll:
        return None
    # Latest version is last entry in collection
    latest = coll[-1]
    pub = str(latest.get("published") or "").strip()
    pub_doi = normalize_doi(pub) if pub and pub.upper() != "NA" else ""
    version = str(latest.get("version") or "1").strip()
    return {
        "preprint_doi": clean,
        "version": version,
        "title": clean_title_text(latest.get("title")),
        "authors": [a.strip() for a in str(latest.get("authors") or "").split(";") if a.strip()],
        "date": str(latest.get("date") or ""),
        "category": str(latest.get("category") or ""),
        "published_doi": pub_doi,
        "pdf_url": f"https://www.biorxiv.org/content/{clean}v{version}.full.pdf",
    }
