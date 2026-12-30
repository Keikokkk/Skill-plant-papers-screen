"""5-tier legal full-text PDF waterfall downloader with physical %PDF- & pypdf integrity checks."""
from __future__ import annotations

import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import httpx
from pypdf import PdfReader

logging.getLogger("pypdf").setLevel(logging.ERROR)

from http_client import CachedAPIClient, RateLimiter
from models import PaperRecord, classify_paper_category, sanitize_filename_component


UNPAYWALL_BASE = "https://api.unpaywall.org/v2"
EUROPEPMC_SEARCH_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"


def _journal_abbrev(journal: str) -> str:
    if not journal:
        return "Journal"
    words = [w for w in re.split(r"[^A-Za-z0-9]+", journal) if w and w.lower() not in ("the", "of", "and", "in", "for")]
    if not words:
        return "Journal"
    if len(words) == 1:
        return words[0][:16]
    return "".join(w[:5].capitalize() for w in words[:3])[:18]


def build_safe_pdf_filename(
    index: int,
    rec: PaperRecord,
    dest_dir: Path,
    max_path_length: int = 180,
) -> Path:
    year = str(rec.year or "XXXX")
    author = sanitize_filename_component(rec.first_author_surname().capitalize(), max_len=16)
    journal = sanitize_filename_component(_journal_abbrev(rec.journal), max_len=18)
    doi_tail = sanitize_filename_component(
        (rec.doi.split("/")[-1] if rec.doi else rec.pmid or f"id{index}"), max_len=16
    )

    fixed_prefix = f"{index:03d}_{year}_{author}_{journal}_"
    fixed_suffix = f"_{doi_tail}.pdf"
    base_len = len(str(dest_dir)) + 1 + len(fixed_prefix) + len(fixed_suffix)
    title_budget = max(12, min(42, max_path_length - base_len))
    title_slug = sanitize_filename_component(rec.title, max_len=title_budget)
    filename = f"{fixed_prefix}{title_slug}{fixed_suffix}"
    return dest_dir / filename


def validate_pdf_file(path: Path, min_bytes: int = 15360) -> Tuple[bool, str]:
    """4-step physical verification: exists, >=15KB, %PDF- magic header, pypdf >=1 page."""
    if not path.exists():
        return False, "File missing"
    size = path.stat().st_size
    if size < min_bytes:
        return False, f"File too small ({size} bytes < {min_bytes})"
    with path.open("rb") as fh:
        head = fh.read(16)
    if not head.startswith(b"%PDF-"):
        return False, "Invalid header (not %PDF-, likely HTML paywall/challenge page)"
    try:
        reader = PdfReader(str(path))
        if len(reader.pages) < 1:
            return False, "PDF has 0 pages"
    except Exception as exc:
        return False, f"pypdf parse error: {exc}"
    return True, "OK"


def _resolve_pmcid_via_europepmc(client: CachedAPIClient, doi: str) -> str:
    """Resolve PMCID from Europe PMC by DOI when missing (dramatically boosts legal OA PDF recovery)."""
    if not doi:
        return ""
    data, status, _, _ = client.get_cached(
        service="europepmc",
        url=EUROPEPMC_SEARCH_URL,
        params={"query": f'DOI:"{doi}"', "format": "json", "pageSize": 1},
        expect_json=True,
    )
    if status != 200 or not isinstance(data, dict):
        return ""
    results = (data.get("resultList") or {}).get("result") or []
    if not results:
        return ""
    pmcid = str(results[0].get("pmcid") or "").strip().upper()
    if pmcid and not pmcid.startswith("PMC"):
        pmcid = f"PMC{pmcid}"
    return pmcid


def _fetch_unpaywall_pdf_urls(
    client: CachedAPIClient, doi: str, email: str
) -> List[Tuple[str, str]]:
    """Return ordered list of (tier_label, pdf_url) from Unpaywall legal OA locations."""
    if not doi or not email or "@" not in email:
        return []
    url = f"{UNPAYWALL_BASE}/{quote(doi, safe='/')}"
    data, status, _, _ = client.get_cached(
        service="unpaywall", url=url, params={"email": email}, expect_json=True
    )
    if status != 200 or not isinstance(data, dict) or not data.get("is_oa"):
        return []

    urls: List[Tuple[str, str]] = []
    seen: set[str] = set()
    best = data.get("best_oa_location") or {}
    if best.get("url_for_pdf"):
        u = str(best["url_for_pdf"])
        seen.add(u)
        urls.append(("Unpaywall-BestOA", u))
    for loc in data.get("oa_locations") or []:
        if not isinstance(loc, dict):
            continue
        u = loc.get("url_for_pdf")
        if u and str(u) not in seen:
            seen.add(str(u))
            host = loc.get("host_type") or "oa"
            urls.append((f"Unpaywall-{host}", str(u)))
    return urls


def _attempt_stream_download(
    http_client: httpx.Client,
    limiter: RateLimiter,
    url: str,
    dest_path: Path,
    min_bytes: int,
) -> Tuple[bool, str]:
    """Attempt a single respectful legal PDF download; never bypass 401/403/CAPTCHA."""
    limiter.wait()
    tmp_path = dest_path.with_suffix(".pdf.tmp")
    try:
        with http_client.stream(
            "GET",
            url,
            headers={"Accept": "application/pdf,application/octet-stream;q=0.9,*/*;q=0.1"},
        ) as resp:
            if resp.status_code in (401, 402, 403, 451):
                return False, f"HTTP {resp.status_code} (需订阅权限或出版商访问受限)"
            if resp.status_code != 200:
                return False, f"HTTP {resp.status_code}"
            ctype = (resp.headers.get("content-type") or "").lower()
            if "text/html" in ctype:
                return False, "返回 HTML 页面（付费墙/登录跳转或防爬保护）"

            with tmp_path.open("wb") as out:
                for chunk in resp.iter_bytes(chunk_size=65536):
                    if chunk:
                        out.write(chunk)
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        return False, f"网络/超时错误: {type(exc).__name__}"

    ok, reason = validate_pdf_file(tmp_path, min_bytes=min_bytes)
    if not ok:
        tmp_path.unlink(missing_ok=True)
        return False, reason

    os.replace(tmp_path, dest_path)
    return True, "OK"


def download_verified_papers(
    api_client: CachedAPIClient,
    records: List[PaperRecord],
    output_dir: Path,
    email: str = "",
    preprint_fallback_mode: str = "B",
    concurrency: int = 3,
    timeout_seconds: float = 35.0,
    min_pdf_bytes: int = 15360,
    max_path_length: int = 180,
    user_agent: str = "paper-screen/2.0",
    pdf_rps: float = 2.0,
) -> Dict[str, int]:
    """Download all verified PDFs via 5-tier legal waterfall; return summary counts."""
    pdfs_dir = output_dir / "pdfs"
    review_dir = pdfs_dir / "review"
    research_dir = pdfs_dir / "research"
    fallback_dir = pdfs_dir / "preprint_fallbacks"
    review_dir.mkdir(parents=True, exist_ok=True)
    research_dir.mkdir(parents=True, exist_ok=True)
    if preprint_fallback_mode.upper() == "B":
        fallback_dir.mkdir(parents=True, exist_ok=True)

    # Pre-resolve missing PMCIDs (Europe PMC) and Unpaywall legal OA URLs sequentially through cached client
    unpaywall_map: Dict[int, List[Tuple[str, str]]] = {}
    for idx, rec in enumerate(records, start=1):
        if rec.doi and rec.verification_status == "VERIFIED":
            if not rec.pmcid:
                resolved_pmc = _resolve_pmcid_via_europepmc(api_client, rec.doi)
                if resolved_pmc:
                    rec.pmcid = resolved_pmc
            unpaywall_map[idx] = _fetch_unpaywall_pdf_urls(api_client, rec.doi, email)
        else:
            unpaywall_map[idx] = []

    limiter = RateLimiter(pdf_rps)

    def _download_one(idx: int, rec: PaperRecord) -> None:
        category = classify_paper_category(rec)
        if category == "review" and rec.doc_type != "preprint":
            rec.doc_type = "review"
        target_dir = review_dir if category == "review" else research_dir
        dest_path = build_safe_pdf_filename(idx, rec, target_dir, max_path_length=max_path_length)
        # Resume support: reuse already-valid local PDF
        if dest_path.exists():
            ok, _ = validate_pdf_file(dest_path, min_bytes=min_pdf_bytes)
            if ok:
                rec.download_status = "DOWNLOADED"
                rec.download_source = "CachedLocal"
                rec.local_pdf_path = str(dest_path.relative_to(output_dir)).replace("\\", "/")
                rec.download_note = "已存在并通过物理校验"
                return

        candidates: List[Tuple[str, str]] = []
        seen_urls: set[str] = set()

        def _add_cand(label: str, u: str) -> None:
            if u and u.startswith("http") and u not in seen_urls:
                seen_urls.add(u)
                candidates.append((label, u))

        # Tier 1: PMC / Europe PMC OA
        if rec.pmcid:
            _add_cand(
                "EuropePMC-OA",
                f"https://europepmc.org/backend/ptpmcrender.fcgi?accid={rec.pmcid}&blobtype=pdf",
            )
            _add_cand(
                "NCBI-PMC-OA",
                f"https://pmc.ncbi.nlm.nih.gov/articles/{rec.pmcid}/pdf/",
            )

        # Tier 2: Official bioRxiv PDF (ONLY for PREPRINT_ONLY works here; Mode B handles journal fallback separately!)
        if rec.verification_status == "PREPRINT_ONLY" and (rec.preprint_doi or rec.doi.startswith("10.1101/")):
            pdoi = rec.preprint_doi or rec.doi
            ver = rec.biorxiv_version or "1"
            _add_cand("bioRxiv-Official", f"https://www.biorxiv.org/content/{pdoi}v{ver}.full.pdf")

        # Tier 3: Unpaywall legal OA locations
        for label, u in unpaywall_map.get(idx, []):
            _add_cand(label, u)

        # Tier 4: OpenAlex / Crossref OA PDF URLs (exclude bioRxiv preprint URL for journal articles so Mode B stays distinct)
        for u in rec.oa_pdf_urls:
            if rec.verification_status == "VERIFIED" and "biorxiv.org/content/10.1101/" in u:
                continue
            _add_cand("OpenAlex/Crossref-OA", u)

        last_err = "无合法开放获取 PDF 链接（需订阅权限）"
        with httpx.Client(
            timeout=httpx.Timeout(timeout_seconds, connect=15.0),
            follow_redirects=True,
            headers={"User-Agent": user_agent},
        ) as dl_client:
            for label, u in candidates:
                ok, reason = _attempt_stream_download(
                    dl_client, limiter, u, dest_path, min_bytes=min_pdf_bytes
                )
                if ok:
                    rec.download_status = "DOWNLOADED"
                    rec.download_source = label
                    rec.local_pdf_path = str(dest_path.relative_to(output_dir)).replace("\\", "/")
                    rec.download_note = f"Downloaded via {label}"
                    return
                last_err = f"{label}: {reason}"

            # Tier 5 (Mode B): Legal bioRxiv preprint fallback for paywalled published articles
            if (
                preprint_fallback_mode.upper() == "B"
                and rec.verification_status == "VERIFIED"
                and rec.preprint_doi
                and rec.preprint_doi.startswith("10.1101/")
            ):
                ver = rec.biorxiv_version or "1"
                preprint_url = f"https://www.biorxiv.org/content/{rec.preprint_doi}v{ver}.full.pdf"
                fb_path = build_safe_pdf_filename(
                    idx, rec, fallback_dir, max_path_length=max_path_length
                )
                if fb_path.exists() and validate_pdf_file(fb_path, min_bytes=min_pdf_bytes)[0]:
                    ok = True
                else:
                    ok, _ = _attempt_stream_download(
                        dl_client, limiter, preprint_url, fb_path, min_bytes=min_pdf_bytes
                    )
                if ok:
                    rec.download_status = "PREPRINT_FALLBACK"
                    rec.download_source = "bioRxiv-PreprintFallback"
                    rec.local_pdf_path = str(fb_path.relative_to(output_dir)).replace("\\", "/")
                    rec.download_note = f"正式版受限（{last_err}）；已下载合法 bioRxiv 预印本 ({rec.preprint_doi})"
                    return

        rec.download_status = "UNDOWNLOADED"
        rec.download_source = ""
        rec.local_pdf_path = ""
        rec.download_note = last_err

    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        futures = [pool.submit(_download_one, idx, rec) for idx, rec in enumerate(records, start=1)]
        for fut in as_completed(futures):
            fut.result()

    counts = {
        "downloaded": sum(1 for r in records if r.download_status == "DOWNLOADED"),
        "downloaded_review": sum(
            1 for r in records if r.download_status == "DOWNLOADED" and classify_paper_category(r) == "review"
        ),
        "downloaded_research": sum(
            1 for r in records if r.download_status == "DOWNLOADED" and classify_paper_category(r) != "review"
        ),
        "preprint_fallback": sum(1 for r in records if r.download_status == "PREPRINT_FALLBACK"),
        "undownloaded": sum(1 for r in records if r.download_status == "UNDOWNLOADED"),
    }
    return counts
