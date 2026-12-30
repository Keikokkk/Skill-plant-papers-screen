"""Core normalized paper record models and canonical normalization helpers."""
from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional


DOI_PREFIX_RE = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.IGNORECASE)
TAG_RE = re.compile(r"<[^>]+>")
NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")
WS_RE = re.compile(r"\s+")
INVALID_WIN_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def normalize_doi(raw: Optional[str]) -> str:
    """Normalize a DOI to lowercase bare `10.xxxx/...` form."""
    if not raw:
        return ""
    s = raw.strip()
    s = DOI_PREFIX_RE.sub("", s).strip()
    s = s.rstrip(".,;)")
    if not s.lower().startswith("10."):
        return ""
    return s.lower()


def clean_title_text(raw: Optional[str]) -> str:
    """Remove HTML/XML markup and normalize whitespace for display."""
    if not raw:
        return ""
    s = html.unescape(raw)
    s = TAG_RE.sub("", s)
    s = WS_RE.sub(" ", s).strip()
    return s.rstrip(".")


def normalize_title_key(raw: Optional[str]) -> str:
    """Canonical lowercase ASCII title key for deduplication and matching."""
    s = clean_title_text(raw)
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    s = s.lower()
    s = NON_ALNUM_RE.sub(" ", s)
    return WS_RE.sub(" ", s).strip()


def extract_surname(author_name: Optional[str]) -> str:
    """Extract normalized lowercase ASCII surname from `Last, First` or `First Last`."""
    if not author_name:
        return ""
    s = unicodedata.normalize("NFKD", author_name).encode("ascii", "ignore").decode("ascii").strip()
    if not s:
        return ""
    if "," in s:
        surname = s.split(",", 1)[0].strip()
    else:
        parts = s.split()
        surname = parts[-1] if parts else ""
    surname = re.sub(r"[^a-zA-Z]", "", surname).lower()
    return surname


def sanitize_filename_component(text: str, max_len: int = 40) -> str:
    s = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    s = INVALID_WIN_CHARS_RE.sub("_", s)
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", s)
    s = re.sub(r"_+", "_", s).strip("._-")
    if not s:
        return "untitled"
    return s[:max_len].rstrip("._-")


def reconstruct_openalex_abstract(inverted_index: Optional[Dict[str, List[int]]]) -> str:
    if not inverted_index or not isinstance(inverted_index, dict):
        return ""
    positions: List[tuple[int, str]] = []
    for word, idxs in inverted_index.items():
        if not isinstance(idxs, list):
            continue
        for pos in idxs:
            positions.append((pos, word))
    if not positions:
        return ""
    positions.sort(key=lambda x: x[0])
    return " ".join(word for _, word in positions)


@dataclass
class PaperRecord:
    title: str = ""
    authors: List[str] = field(default_factory=list)
    year: Optional[int] = None
    journal: str = ""
    doi: str = ""
    pmid: str = ""
    pmcid: str = ""
    openalex_id: str = ""
    wos_uid: str = ""
    preprint_doi: str = ""
    biorxiv_version: str = ""
    abstract: str = ""
    doc_type: str = "article"  # article | review | preprint
    sources: List[str] = field(default_factory=list)
    discovery_round: str = "Round 0"  # Round 0 | Snowball-Backward | Snowball-Forward
    cited_by_count: int = 0
    referenced_works: List[str] = field(default_factory=list)
    oa_pdf_urls: List[str] = field(default_factory=list)
    landing_url: str = ""
    is_retracted: bool = False
    retraction_reason: str = ""
    relevance_score: float = 0.0
    cocitation_count: int = 0
    verification_status: str = "UNVERIFIED"  # VERIFIED | PREPRINT_ONLY | REJECTED
    verification_notes: str = ""
    download_status: str = "PENDING"  # DOWNLOADED | PREPRINT_FALLBACK | UNDOWNLOADED
    download_source: str = ""
    local_pdf_path: str = ""
    download_note: str = ""
    raw_trace_files: List[str] = field(default_factory=list)

    def canonical_link(self) -> str:
        if self.doi:
            return f"https://doi.org/{self.doi}"
        if self.pmid:
            return f"https://pubmed.ncbi.nlm.nih.gov/{self.pmid}/"
        if self.landing_url:
            return self.landing_url
        if self.openalex_id:
            return f"https://openalex.org/{self.openalex_id.split('/')[-1]}"
        return ""

    def first_author_surname(self) -> str:
        return extract_surname(self.authors[0]) if self.authors else "Unknown"

    def last_author_surname(self) -> str:
        return extract_surname(self.authors[-1]) if self.authors else ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PaperRecord":
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**valid)


REVIEW_TITLE_RE = re.compile(
    r"(?:\b(?:a\s+review|mini[- ]?review|systematic\s+review|scoping\s+review|"
    r"narrative\s+review|critical\s+review|literature\s+review|comprehensive\s+review|"
    r"review\s+article|progress\s+of\s+studies|recent\s+advances|current\s+understanding|"
    r"state\s+of\s+the\s+art|an\s+overview|overview\s+of)\b|:\s*a\s+review\b|\(review\))",
    re.IGNORECASE,
)

REVIEW_JOURNALS = (
    "annual review of",
    "trends in plant science",
    "trends in ",
    "current opinion in",
    "medicinal research reviews",
    "phytochemistry reviews",
    "critical reviews in",
    "natural product reports",
    "biotechnology advances",
    "the arabidopsis book",
    "pharmacological reviews",
    "nature reviews",
    "botanical review",
    "international review of",
)


def classify_paper_category(rec: "PaperRecord") -> str:
    """Classify a paper cleanly into 'review' or 'research'."""
    if (rec.doc_type or "").lower() == "review":
        return "review"
    journal_l = (rec.journal or "").lower()
    if any(rj in journal_l for rj in REVIEW_JOURNALS):
        return "review"
    title_l = (rec.title or "").lower()
    if REVIEW_TITLE_RE.search(title_l):
        return "review"
    return "research"


def merge_records(primary: PaperRecord, incoming: PaperRecord) -> PaperRecord:
    """Merge two records representing the same work, preserving richest provenance."""
    if not primary.title and incoming.title:
        primary.title = incoming.title
    elif len(incoming.title) > len(primary.title) and not primary.title:
        primary.title = incoming.title

    if len(incoming.authors) > len(primary.authors):
        primary.authors = list(incoming.authors)
    if not primary.year and incoming.year:
        primary.year = incoming.year
    if (not primary.journal or primary.journal.lower() == "biorxiv") and incoming.journal:
        if incoming.journal.lower() != "biorxiv" or not primary.journal:
            primary.journal = incoming.journal

    if not primary.doi and incoming.doi:
        primary.doi = incoming.doi
    if not primary.pmid and incoming.pmid:
        primary.pmid = incoming.pmid
    if not primary.pmcid and incoming.pmcid:
        primary.pmcid = incoming.pmcid
    if not primary.openalex_id and incoming.openalex_id:
        primary.openalex_id = incoming.openalex_id
    if not primary.wos_uid and incoming.wos_uid:
        primary.wos_uid = incoming.wos_uid
    if not primary.preprint_doi and incoming.preprint_doi:
        primary.preprint_doi = incoming.preprint_doi
    if not primary.biorxiv_version and incoming.biorxiv_version:
        primary.biorxiv_version = incoming.biorxiv_version

    if len(incoming.abstract) > len(primary.abstract):
        primary.abstract = incoming.abstract
    if primary.doc_type == "preprint" and incoming.doc_type in ("article", "review"):
        primary.doc_type = incoming.doc_type
    elif primary.doc_type == "article" and incoming.doc_type == "review":
        primary.doc_type = "review"

    for src in incoming.sources:
        if src not in primary.sources:
            primary.sources.append(src)
    if primary.discovery_round != "Round 0" and incoming.discovery_round == "Round 0":
        primary.discovery_round = "Round 0"

    primary.cited_by_count = max(primary.cited_by_count, incoming.cited_by_count)
    if len(incoming.referenced_works) > len(primary.referenced_works):
        primary.referenced_works = list(incoming.referenced_works)
    for url in incoming.oa_pdf_urls:
        if url and url not in primary.oa_pdf_urls:
            primary.oa_pdf_urls.append(url)
    if not primary.landing_url and incoming.landing_url:
        primary.landing_url = incoming.landing_url
    if incoming.is_retracted:
        primary.is_retracted = True
        if incoming.retraction_reason:
            primary.retraction_reason = incoming.retraction_reason
    for tr in incoming.raw_trace_files:
        if tr and tr not in primary.raw_trace_files:
            primary.raw_trace_files.append(tr)
    primary.cocitation_count = max(primary.cocitation_count, incoming.cocitation_count)
    return primary
