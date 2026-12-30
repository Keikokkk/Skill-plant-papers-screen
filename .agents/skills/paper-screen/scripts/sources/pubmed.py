"""PubMed (NCBI E-utilities) structured retrieval & verification adapter."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from http_client import CachedAPIClient
from models import PaperRecord, clean_title_text, normalize_doi


ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"


def _xml_text(elem: Optional[ET.Element]) -> str:
    if elem is None:
        return ""
    return "".join(elem.itertext()).strip()


def _parse_pubmed_article(article_el: ET.Element, trace_file: str) -> Optional[PaperRecord]:
    medline = article_el.find("MedlineCitation")
    if medline is None:
        return None
    pmid = _xml_text(medline.find("PMID"))
    art = medline.find("Article")
    if art is None:
        return None

    title = clean_title_text(_xml_text(art.find("ArticleTitle")))
    if not title:
        return None

    journal = _xml_text(art.find("Journal/Title")) or _xml_text(art.find("Journal/ISOAbbreviation"))

    year: Optional[int] = None
    for yp in (
        "Journal/JournalIssue/PubDate/Year",
        "Journal/JournalIssue/PubDate/MedlineDate",
        "ArticleDate/Year",
    ):
        raw_y = _xml_text(art.find(yp))
        if raw_y and len(raw_y) >= 4 and raw_y[:4].isdigit():
            year = int(raw_y[:4])
            break

    authors: List[str] = []
    for au in art.findall("AuthorList/Author"):
        last = _xml_text(au.find("LastName"))
        fore = _xml_text(au.find("ForeName")) or _xml_text(au.find("Initials"))
        coll = _xml_text(au.find("CollectiveName"))
        if last:
            authors.append(f"{last}, {fore}".strip(", "))
        elif coll:
            authors.append(coll)

    abstract_parts = [_xml_text(a) for a in art.findall("Abstract/AbstractText")]
    abstract = " ".join(p for p in abstract_parts if p)

    pub_types = [_xml_text(pt).lower() for pt in art.findall("PublicationTypeList/PublicationType")]
    is_retracted = any(
        "retracted publication" in pt or "retraction of publication" in pt or "withdrawn" in pt
        for pt in pub_types
    )
    is_erratum = any("published erratum" in pt or "corrigendum" in pt for pt in pub_types)
    doc_type = "review" if any("review" in pt for pt in pub_types) else "article"

    doi = ""
    pmcid = ""
    pub_data = article_el.find("PubmedData")
    if pub_data is not None:
        for aid in pub_data.findall("ArticleIdList/ArticleId"):
            id_type = (aid.attrib.get("IdType") or "").lower()
            val = _xml_text(aid)
            if id_type == "doi" and not doi:
                doi = normalize_doi(val)
            elif id_type == "pmc" and not pmcid:
                pmcid = val.upper()
                if pmcid and not pmcid.startswith("PMC"):
                    pmcid = f"PMC{pmcid}"

    if not doi:
        for eloc in art.findall("ELocationID"):
            if (eloc.attrib.get("EIdType") or "").lower() == "doi":
                doi = normalize_doi(_xml_text(eloc))
                if doi:
                    break

    oa_urls: List[str] = []
    if pmcid:
        oa_urls.append(f"https://europepmc.org/backend/ptpmcrender.fcgi?accid={pmcid}&blobtype=pdf")

    retraction_reason = ""
    if is_retracted:
        retraction_reason = "PubMed PublicationType flagged Retracted"
    elif is_erratum:
        is_retracted = True
        retraction_reason = "PubMed Published Erratum / Corrigendum (excluded)"

    return PaperRecord(
        title=title,
        authors=authors,
        year=year,
        journal=journal,
        doi=doi,
        pmid=pmid,
        pmcid=pmcid,
        abstract=abstract,
        doc_type=doc_type,
        sources=["PubMed"],
        discovery_round="Round 0",
        oa_pdf_urls=oa_urls,
        landing_url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else "",
        is_retracted=is_retracted,
        retraction_reason=retraction_reason,
        raw_trace_files=[trace_file] if trace_file else [],
    )


def search_pubmed(
    client: CachedAPIClient,
    pubmed_query: str,
    limit: int = 500,
    batch_size: int = 200,
    api_key: str = "",
    email: str = "",
    raw_dir: Optional[Path] = None,
) -> Tuple[List[PaperRecord], Dict[str, Any]]:
    """Run esearch -> batched efetch XML on PubMed."""
    meta: Dict[str, Any] = {"status": "ok", "fetched": 0, "warnings": []}
    if raw_dir:
        raw_dir.mkdir(parents=True, exist_ok=True)

    service = "pubmed_with_key" if api_key else "pubmed_no_key"
    base_params: Dict[str, Any] = {"db": "pubmed", "tool": "paper-screen"}
    if api_key:
        base_params["api_key"] = api_key
    if email:
        base_params["email"] = email

    esearch_params = {
        **base_params,
        "term": pubmed_query,
        "retmax": limit,
        "retmode": "json",
        "sort": "relevance",
    }
    data, status, _, _ = client.get_cached(
        service=service, url=ESEARCH_URL, params=esearch_params, expect_json=True
    )
    if status != 200 or not isinstance(data, dict):
        meta["status"] = "error"
        meta["warnings"].append(f"PubMed esearch 失败 (HTTP {status})。")
        return [], meta

    es_res = data.get("esearchresult") or {}
    pmids: List[str] = es_res.get("idlist") or []
    meta["total_available"] = int(es_res.get("count") or len(pmids))
    if not pmids:
        return [], meta

    records: List[PaperRecord] = []
    for idx in range(0, min(len(pmids), limit), batch_size):
        chunk = pmids[idx : idx + batch_size]
        efetch_params = {
            **base_params,
            "id": ",".join(chunk),
            "retmode": "xml",
        }
        xml_text, f_status, _, cache_path = client.get_cached(
            service=service, url=EFETCH_URL, params=efetch_params, expect_json=False
        )
        if f_status != 200 or not xml_text:
            meta["warnings"].append(f"PubMed efetch 批次 {idx // batch_size + 1} 失败 (HTTP {f_status})。")
            continue

        trace_rel = str(cache_path) if cache_path else ""
        if raw_dir:
            out_f = raw_dir / f"pubmed_batch_{idx // batch_size + 1:03d}.xml"
            out_f.write_text(xml_text, encoding="utf-8")
            trace_rel = str(out_f)

        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            meta["warnings"].append(f"PubMed XML 解析失败 (batch {idx // batch_size + 1})。")
            continue

        for art_el in root.findall(".//PubmedArticle"):
            rec = _parse_pubmed_article(art_el, trace_rel)
            if rec:
                records.append(rec)

    meta["fetched"] = len(records)
    return records, meta


def fetch_pubmed_records_by_pmids(
    client: CachedAPIClient,
    pmids: List[str],
    api_key: str = "",
    email: str = "",
) -> Dict[str, PaperRecord]:
    """Batch fetch PubMed XML records by PMID for Stage 5 cross-verification."""
    out: Dict[str, PaperRecord] = {}
    unique = [p.strip() for p in dict.fromkeys(pmids) if p and p.strip().isdigit()]
    if not unique:
        return out
    service = "pubmed_with_key" if api_key else "pubmed_no_key"
    base_params: Dict[str, Any] = {"db": "pubmed", "tool": "paper-screen", "retmode": "xml"}
    if api_key:
        base_params["api_key"] = api_key
    if email:
        base_params["email"] = email

    for idx in range(0, len(unique), 100):
        chunk = unique[idx : idx + 100]
        xml_text, status, _, cache_path = client.get_cached(
            service=service,
            url=EFETCH_URL,
            params={**base_params, "id": ",".join(chunk)},
            expect_json=False,
        )
        if status != 200 or not xml_text:
            continue
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            continue
        for art_el in root.findall(".//PubmedArticle"):
            rec = _parse_pubmed_article(art_el, str(cache_path) if cache_path else "")
            if rec and rec.pmid:
                out[rec.pmid] = rec
    return out
