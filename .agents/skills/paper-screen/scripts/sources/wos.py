"""Web of Science adapter: Clarivate WoS Starter API + local export file (.txt/.bib/.ris/.tsv) parser."""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from http_client import CachedAPIClient
from models import PaperRecord, clean_title_text, normalize_doi


WOS_STARTER_BASE = "https://api.clarivate.com/apis/wos-starter/v1/documents"


def _parse_wos_starter_hit(hit: Dict[str, Any], trace_file: str) -> PaperRecord:
    title = clean_title_text(hit.get("title", ""))
    names = hit.get("names") or {}
    raw_authors = names.get("authors") or []
    authors = [
        a.get("displayName") or a.get("wosStandard") or ""
        for a in raw_authors
        if isinstance(a, dict)
    ]
    authors = [a for a in authors if a]

    source = hit.get("source") or {}
    journal = str(source.get("sourceTitle") or "").strip()
    year_val = source.get("publishYear")
    year = int(year_val) if year_val and str(year_val).isdigit() else None

    identifiers = hit.get("identifiers") or {}
    doi = normalize_doi(identifiers.get("doi"))
    pmid = str(identifiers.get("pmid") or "").strip()

    citations = hit.get("citations") or []
    cited_by = 0
    if isinstance(citations, list) and citations:
        for c in citations:
            if isinstance(c, dict) and str(c.get("db", "")).upper() == "WOS":
                cited_by = int(c.get("count") or 0)
                break
        if not cited_by and isinstance(citations[0], dict):
            cited_by = int(citations[0].get("count") or 0)

    types = [str(t).lower() for t in (hit.get("types") or [])]
    doc_type = "review" if any("review" in t for t in types) else "article"
    is_retracted = any("retract" in t for t in types)

    links = hit.get("links") or {}
    landing = str(links.get("record") or "").strip()

    return PaperRecord(
        title=title,
        authors=authors,
        year=year,
        journal=journal,
        doi=doi,
        pmid=pmid,
        wos_uid=str(hit.get("uid") or "").strip(),
        doc_type=doc_type,
        sources=["WoS"],
        discovery_round="Round 0",
        cited_by_count=cited_by,
        landing_url=landing,
        is_retracted=is_retracted,
        retraction_reason="WoS document type retracted" if is_retracted else "",
        raw_trace_files=[trace_file] if trace_file else [],
    )


def search_wos_starter(
    client: CachedAPIClient,
    wos_query: str,
    api_key: str,
    limit: int = 500,
    page_size: int = 50,
    raw_dir: Optional[Path] = None,
) -> Tuple[List[PaperRecord], Dict[str, Any]]:
    """Query Clarivate Web of Science Starter API with pagination and daily-quota protection."""
    meta: Dict[str, Any] = {"mode": "starter_api", "status": "ok", "fetched": 0, "warnings": []}
    if not api_key:
        meta["status"] = "skipped"
        meta["warnings"].append("未配置 WOS_API_KEY 且未提供 --wos-export 文件，已跳过 Web of Science。")
        return [], meta

    records: List[PaperRecord] = []
    if raw_dir:
        raw_dir.mkdir(parents=True, exist_ok=True)

    page = 1
    per_page = min(max(page_size, 1), 50)
    headers = {"X-ApiKey": api_key, "Accept": "application/json"}

    while len(records) < limit:
        params = {
            "db": "WOS",
            "q": wos_query,
            "limit": min(per_page, limit - len(records)),
            "page": page,
            "sortField": "RS+D",
        }
        data, status, resp_headers, cache_path = client.get_cached(
            service="wos",
            url=WOS_STARTER_BASE,
            params=params,
            headers=headers,
            expect_json=True,
        )
        if status == 401 or status == 403:
            meta["status"] = "auth_error"
            meta["warnings"].append(f"WoS Starter API 认证失败 (HTTP {status})，请检查 WOS_API_KEY。")
            break
        if status == 429:
            meta["warnings"].append("WoS Starter API 达到日配额/限速上限，已保留已抓取结果。")
            break
        if status != 200 or not isinstance(data, dict):
            meta["warnings"].append(f"WoS Starter API 第 {page} 页返回异常 (HTTP {status})。")
            break

        trace_rel = str(cache_path) if cache_path else ""
        if raw_dir:
            out_f = raw_dir / f"wos_page_{page:03d}.json"
            out_f.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            trace_rel = str(out_f)

        hits = data.get("hits") or []
        if not hits:
            break
        for hit in hits:
            records.append(_parse_wos_starter_hit(hit, trace_rel))

        total_avail = int((data.get("metadata") or {}).get("total") or 0)
        meta["total_available"] = total_avail

        remaining_day = resp_headers.get("X-RateLimit-Remaining-Day") or resp_headers.get(
            "x-ratelimit-remaining-day"
        )
        if remaining_day is not None and str(remaining_day).isdigit() and int(remaining_day) <= 1:
            meta["warnings"].append("WoS Starter API 今日剩余配额将尽，已安全停止翻页。")
            break

        if len(hits) < per_page or len(records) >= total_avail:
            break
        page += 1

    meta["fetched"] = len(records)
    return records[:limit], meta


# --- Zero-Key Local Web of Science Export Parsers (.txt / .tsv / .ris / .bib) ---
def _parse_wos_plaintext(text: str, trace_file: str) -> List[PaperRecord]:
    """Parse Clarivate Web of Science Plain Text export (savedrecs.txt)."""
    records: List[PaperRecord] = []
    cur: Dict[str, List[str]] = {}
    last_tag = ""

    def _flush() -> None:
        if not cur:
            return
        title = clean_title_text(" ".join(cur.get("TI", [])))
        if not title:
            return
        authors = [a.strip() for a in cur.get("AF", []) or cur.get("AU", []) if a.strip()]
        journal = " ".join(cur.get("SO", [])).strip()
        py_raw = " ".join(cur.get("PY", [])).strip()
        year = int(py_raw[:4]) if py_raw[:4].isdigit() else None
        doi = normalize_doi(" ".join(cur.get("DI", [])))
        pmid = " ".join(cur.get("PM", [])).strip()
        abstract = " ".join(cur.get("AB", [])).strip()
        uid = " ".join(cur.get("UT", [])).strip()
        tc_raw = " ".join(cur.get("TC", [])).strip()
        cited = int(tc_raw) if tc_raw.isdigit() else 0
        dt = " ".join(cur.get("DT", [])).lower()
        doc_type = "review" if "review" in dt else "article"
        is_ret = "retract" in dt
        records.append(
            PaperRecord(
                title=title,
                authors=authors,
                year=year,
                journal=journal,
                doi=doi,
                pmid=pmid,
                wos_uid=uid,
                abstract=abstract,
                doc_type=doc_type,
                sources=["WoS"],
                discovery_round="Round 0",
                cited_by_count=cited,
                is_retracted=is_ret,
                retraction_reason="WoS export marked retracted" if is_ret else "",
                raw_trace_files=[trace_file],
            )
        )

    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r\n")
        if line.startswith("ER"):
            _flush()
            cur = {}
            last_tag = ""
            continue
        if len(line) >= 3 and line[:2].isupper() and line[2] == " ":
            tag = line[:2]
            val = line[3:].strip()
            if tag in ("FN", "VR", "EF"):
                continue
            cur.setdefault(tag, []).append(val)
            last_tag = tag
        elif line.startswith("   ") and last_tag:
            cur.setdefault(last_tag, []).append(line.strip())
    _flush()
    return records


def _parse_wos_tsv(path: Path, trace_file: str) -> List[PaperRecord]:
    records: List[PaperRecord] = []
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.DictReader(fh, delimiter="\t")
        for row in reader:
            title = clean_title_text(row.get("TI") or row.get("Article Title") or "")
            if not title:
                continue
            au_raw = row.get("AF") or row.get("AU") or row.get("Authors") or ""
            authors = [a.strip() for a in au_raw.split(";") if a.strip()]
            py_raw = (row.get("PY") or row.get("Publication Year") or "").strip()
            year = int(py_raw[:4]) if py_raw[:4].isdigit() else None
            tc_raw = (row.get("TC") or row.get("Times Cited, WoS Core") or "0").strip()
            cited = int(tc_raw) if tc_raw.isdigit() else 0
            dt = (row.get("DT") or row.get("Document Type") or "").lower()
            records.append(
                PaperRecord(
                    title=title,
                    authors=authors,
                    year=year,
                    journal=(row.get("SO") or row.get("Source Title") or "").strip(),
                    doi=normalize_doi(row.get("DI") or row.get("DOI") or ""),
                    pmid=(row.get("PM") or row.get("Pubmed Id") or "").strip(),
                    wos_uid=(row.get("UT") or row.get("UT (Unique WOS ID)") or "").strip(),
                    abstract=(row.get("AB") or row.get("Abstract") or "").strip(),
                    doc_type="review" if "review" in dt else "article",
                    sources=["WoS"],
                    discovery_round="Round 0",
                    cited_by_count=cited,
                    is_retracted="retract" in dt,
                    raw_trace_files=[trace_file],
                )
            )
    return records


def _parse_ris(text: str, trace_file: str) -> List[PaperRecord]:
    records: List[PaperRecord] = []
    cur: Dict[str, List[str]] = {}

    def _flush() -> None:
        if not cur:
            return
        title = clean_title_text(" ".join(cur.get("TI", []) or cur.get("T1", [])))
        if not title:
            return
        py = " ".join(cur.get("PY", []) or cur.get("Y1", []))
        m = re.search(r"(19|20)\d{2}", py)
        year = int(m.group(0)) if m else None
        records.append(
            PaperRecord(
                title=title,
                authors=cur.get("AU", []) or cur.get("A1", []),
                year=year,
                journal=" ".join(cur.get("JO", []) or cur.get("T2", []) or cur.get("JF", [])).strip(),
                doi=normalize_doi(" ".join(cur.get("DO", []))),
                abstract=" ".join(cur.get("AB", [])).strip(),
                sources=["WoS"],
                discovery_round="Round 0",
                raw_trace_files=[trace_file],
            )
        )

    for line in text.splitlines():
        if line.startswith("ER  -"):
            _flush()
            cur = {}
            continue
        m = re.match(r"^([A-Z0-9]{2})\s{2}-\s*(.*)$", line)
        if m:
            cur.setdefault(m.group(1), []).append(m.group(2).strip())
    _flush()
    return records


def _parse_bib(text: str, trace_file: str) -> List[PaperRecord]:
    records: List[PaperRecord] = []
    entries = re.split(r"\n(?=@\w+\s*\{)", text)
    field_re = re.compile(r"(\w+)\s*=\s*(?:\{((?:[^{}]|\{[^{}]*\})*)\}|\"([^\"]*)\"|(\d+))", re.DOTALL)
    for ent in entries:
        if not ent.strip().startswith("@"):
            continue
        fields: Dict[str, str] = {}
        for m in field_re.finditer(ent):
            k = m.group(1).lower()
            v = m.group(2) if m.group(2) is not None else (m.group(3) if m.group(3) is not None else m.group(4))
            fields[k] = re.sub(r"\s+", " ", (v or "").replace("{", "").replace("}", "")).strip()
        title = clean_title_text(fields.get("title", ""))
        if not title:
            continue
        authors = [a.strip() for a in re.split(r"\s+and\s+", fields.get("author", "")) if a.strip()]
        yr = fields.get("year", "")
        year = int(yr[:4]) if yr[:4].isdigit() else None
        records.append(
            PaperRecord(
                title=title,
                authors=authors,
                year=year,
                journal=fields.get("journal", ""),
                doi=normalize_doi(fields.get("doi", "")),
                abstract=fields.get("abstract", ""),
                wos_uid=fields.get("unique-id", ""),
                sources=["WoS"],
                discovery_round="Round 0",
                raw_trace_files=[trace_file],
            )
        )
    return records


def load_wos_export_file(export_path: Path, limit: int = 500) -> Tuple[List[PaperRecord], Dict[str, Any]]:
    """Load local Web of Science web export (.txt, .tsv, .ris, .bib)."""
    path = Path(export_path)
    meta: Dict[str, Any] = {"mode": "local_export", "status": "ok", "file": str(path), "warnings": []}
    if not path.exists():
        meta["status"] = "missing_file"
        meta["warnings"].append(f"指定的 WoS 导出文件不存在: {path}")
        return [], meta

    text = path.read_text(encoding="utf-8-sig", errors="replace")
    suffix = path.suffix.lower()
    if suffix == ".ris":
        recs = _parse_ris(text, str(path))
    elif suffix == ".bib":
        recs = _parse_bib(text, str(path))
    elif suffix == ".tsv" or ("\t" in text.splitlines()[0] if text.splitlines() else False):
        recs = _parse_wos_tsv(path, str(path))
    else:
        recs = _parse_wos_plaintext(text, str(path))

    meta["fetched"] = len(recs[:limit])
    return recs[:limit], meta
