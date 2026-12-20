"""
Frontier Literature Search Engine for Li-Scout (Tab 1 Backend).

Architecture:
- Primary engine: OpenAlex `/works` with `per-page=200` (standard `page=1, 2, ...`
  pagination up to 10,000 results in default zero-API-key mode, or `cursor=*` deep
  pagination when `OPENALEX_API_KEY` is configured), server-side `publication_year`
  range filtering, and server-side journal Source ID resolution via `/sources?search=...`
  (`primary_location.source.id:...`) with local venue fallback.
- Keyword-search resilience: automatic 2nd-tier Semantic Scholar `/paper/search`
  fallback (with bounded retries, `Retry-After` handling, and plain-English warnings)
  and 3rd-tier keyless Europe PMC `/search` backup when OpenAlex fails on Page 1.
- Metadata extraction: authors, last-author PI, deduplicated institutions & ISO-2
  countries, citation counts, venue/source IDs, normalized DOIs, and prioritized
  open-access PDF URLs.
- Abstract backfill fallback: Semantic Scholar batch endpoint (`/paper/batch`) with
  bounded retries on HTTP 429/5xx/timeouts and plain-English warning reporting, followed
  by capped & batched Europe PMC REST API (`/search`) for any remaining missing or short
  abstracts.
- Session deduplication: normalized DOI + normalized title key tracking across pages
  and repeated calls.
"""

from __future__ import annotations

import email.utils
import html
import logging
import math
import os
import re
import time
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple, Union

import requests
from pydantic import ValidationError

from models import PaperRecord, SearchQueryConfig, normalize_doi

logger = logging.getLogger(__name__)


# =============================================================================
# Constants & API Endpoints
# =============================================================================

OPENALEX_WORKS_URL = "https://api.openalex.org/works"
OPENALEX_SOURCES_URL = "https://api.openalex.org/sources"
SEMANTIC_SCHOLAR_BASE_URL = "https://api.semanticscholar.org/graph/v1"
EUROPEPMC_SEARCH_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"

OPENALEX_MAX_PER_PAGE = 200
OPENALEX_MAX_PAGE_OFFSET = 10_000
OPENALEX_MAX_RETRIES = 3
OPENALEX_RETRY_BACKOFF_SECONDS = 0.5
OPENALEX_MAX_RETRY_DELAY_SECONDS = 10.0
OPENALEX_RETRYABLE_STATUS_CODES: FrozenSet[int] = frozenset({429, 500, 502, 503, 504})
S2_BATCH_MAX_SIZE = 250
S2_MAX_RETRIES = 3
S2_RETRY_BACKOFF_SECONDS = 2.0
S2_MAX_RETRY_DELAY_SECONDS = 10.0
S2_RETRYABLE_STATUS_CODES: FrozenSet[int] = frozenset({429, 500, 502, 503, 504})
S2_SEARCH_FALLBACK_MAX_RETRIES = 2
S2_SEARCH_FALLBACK_RETRY_BACKOFF_SECONDS = 1.0
DEFAULT_MAX_EPMC_BACKFILL = 100
DEFAULT_EPMC_BATCH_SIZE = 20
EPMC_SEARCH_FALLBACK_MAX_RESULTS = 100
EPMC_SEARCH_FALLBACK_MAX_PAGES = 2
EPMC_SEARCH_FALLBACK_MAX_RETRIES = 1
EPMC_SEARCH_FALLBACK_RETRY_BACKOFF_SECONDS = 1.0
EPMC_SEARCH_FALLBACK_MAX_RETRY_DELAY_SECONDS = 5.0
DEFAULT_MIN_ABSTRACT_CHARS = 400
DEFAULT_TIMEOUT_SECONDS = 20

TOP_BATTERY_JOURNALS: List[str] = [
    "Nature Energy",
    "Joule",
    "Energy & Environmental Science",
    "Advanced Energy Materials",
    "ACS Energy Letters",
    "Energy Storage Materials",
    "Advanced Materials",
    "Journal of Power Sources",
    "Electrochimica Acta",
    "Journal of the Electrochemical Society",
]

_OPENALEX_SORT_MAP: Dict[str, str] = {
    "relevance": "relevance_score:desc",
    "date": "publication_date:desc",
    "citations": "cited_by_count:desc",
}

_EUROPEPMC_SORT_MAP: Dict[str, Optional[str]] = {
    "relevance": None,
    "date": "P_PDATE_D desc",
    "citations": "CITED desc",
}

_INLINE_TAG_RE = re.compile(
    r"</?(?:sub|sup|i|b|em|strong|italic|bold|span|inf|scp)\b[^>]*>",
    re.IGNORECASE,
)
_ANY_TAG_RE = re.compile(r"<[^>]+>")
_ABSTRACT_PREFIX_RE = re.compile(
    r"^\s*abstract\b\s*(?:[:.\-–—−]+|\s+)",
    re.IGNORECASE,
)
_WHITESPACE_RE = re.compile(r"\s+")
_OPENALEX_PREFIX_RE = re.compile(r"^https?://openalex\.org/", re.IGNORECASE)


# =============================================================================
# Result Containers
# =============================================================================


@dataclass
class JournalResolutionResult:
    """Outcome of resolving user-supplied journal names via OpenAlex `/sources`."""

    resolved: Dict[str, str] = field(default_factory=dict)
    resolved_names: Dict[str, str] = field(default_factory=dict)
    unresolved: List[str] = field(default_factory=list)

    @property
    def source_ids(self) -> List[str]:
        return list(dict.fromkeys(self.resolved.values()))


@dataclass
class SearchResult:
    """Structured search response supporting Tab 1 Radar & chunked Auto-Sweep."""

    papers: List[PaperRecord] = field(default_factory=list)
    next_cursor: Optional[str] = None
    total_available: int = 0
    resolved_sources: Dict[str, str] = field(default_factory=dict)
    unresolved_journals: List[str] = field(default_factory=list)
    backfilled_s2_count: int = 0
    backfilled_epmc_count: int = 0
    duplicates_skipped: int = 0
    source_api: str = "openalex"
    warnings: List[str] = field(default_factory=list)
    search_failed: bool = False
    next_page: Optional[int] = None
    pagination_per_page: Optional[int] = None
    pagination_mode: Optional[str] = None
    has_more_results: bool = False
    pagination_exhausted_reason: Optional[str] = None
    _raw_result_count: Optional[int] = field(default=None, repr=False, compare=False)


# =============================================================================
# Pure Parsing, Cleaning & Filter Helpers
# =============================================================================


def extract_openalex_short_id(raw_id: Optional[str]) -> Optional[str]:
    """Convert 'https://openalex.org/W12345' or 'S12345' into short OpenAlex ID."""
    if not raw_id or not isinstance(raw_id, str):
        return None
    short = _OPENALEX_PREFIX_RE.sub("", raw_id.strip()).strip("/")
    return short or None


def normalize_paper_id(paper_id: Optional[str]) -> Optional[str]:
    """Normalize a canonical paper ID (stripping OpenAlex/DOI URL wrappers and lowercasing)."""
    if not paper_id or not isinstance(paper_id, str):
        return None
    s = paper_id.strip()
    if not s:
        return None
    if _OPENALEX_PREFIX_RE.match(s):
        s = extract_openalex_short_id(s) or ""
    else:
        low_s = s.lower()
        if low_s.startswith(
            ("http://doi.org/", "https://doi.org/", "http://dx.doi.org/", "https://dx.doi.org/", "doi:")
        ):
            s = normalize_doi(s) or ""
    s = s.strip().lower()
    return s or None


def clean_title_text(text: Optional[str]) -> Optional[str]:
    """Strip HTML/JATS tags, decode entities, and normalize whitespace without stripping leading words."""
    if not text or not isinstance(text, str):
        return None
    cleaned = html.unescape(text)
    # Remove inline formatting tags (sub/sup/i/b) without splitting chemical formulas
    cleaned = _INLINE_TAG_RE.sub("", cleaned)
    # Replace remaining block/structural tags with a space
    cleaned = _ANY_TAG_RE.sub(" ", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    return cleaned or None


def clean_abstract_text(text: Optional[str]) -> Optional[str]:
    """Strip HTML/JATS tags, decode entities, remove leading 'Abstract:' prefix, and tidy whitespace."""
    cleaned = clean_title_text(text)
    if not cleaned:
        return None
    cleaned = _ABSTRACT_PREFIX_RE.sub("", cleaned).strip()
    return cleaned or None


def _format_openalex_request_warning(
    exc: Exception,
    *,
    has_api_key: bool = False,
) -> str:
    """Return a concise, plain-language warning for an OpenAlex `/works` request failure."""
    if isinstance(exc, requests.HTTPError):
        resp = getattr(exc, "response", None)
        status_code = getattr(resp, "status_code", None) if resp is not None else None
        if status_code == 401:
            if has_api_key:
                return (
                    "OpenAlex rejected the request as unauthorized (HTTP 401). "
                    "Please check that your OPENALEX_API_KEY is valid and active "
                    "(required for deep cursor paging or custom-key access)."
                )
            return (
                "OpenAlex rejected the request as unauthorized (HTTP 401). "
                "Set OPENALEX_API_KEY if you are using deep cursor paging or a custom key."
            )
        if status_code is not None:
            detail = ""
            if resp is not None:
                try:
                    payload = resp.json()
                    if isinstance(payload, dict):
                        raw_msg = payload.get("message") or payload.get("error")
                        if isinstance(raw_msg, str) and raw_msg.strip():
                            detail = f" {raw_msg.strip()[:300]}"
                except Exception:
                    pass
            if status_code == 503 and detail:
                return f"OpenAlex search is temporarily unavailable (HTTP 503).{detail}"
            return f"OpenAlex request failed (HTTP {status_code}).{detail}"
    return f"OpenAlex request failed: {exc}"


def _parse_retry_after(
    header_value: Any,
    *,
    max_delay: float = OPENALEX_MAX_RETRY_DELAY_SECONDS,
) -> Optional[float]:
    """Parse an HTTP Retry-After header (seconds or HTTP-date), bounded to `[0, max_delay]`."""
    if header_value is None or isinstance(header_value, bool):
        return None
    if isinstance(header_value, (int, float)):
        val = float(header_value)
        return min(max(0.0, val), max_delay) if math.isfinite(val) else None
    if not isinstance(header_value, str):
        return None
    raw = header_value.strip()
    if not raw:
        return None
    try:
        val = float(raw)
        if math.isfinite(val):
            return min(max(0.0, val), max_delay)
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            delta = (dt - datetime.now(timezone.utc)).total_seconds()
            return min(max(0.0, delta), max_delay)
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def reconstruct_abstract(inverted_index: Optional[Dict[str, List[int]]]) -> Optional[str]:
    """Reconstruct plain abstract text from OpenAlex `abstract_inverted_index`."""
    if not inverted_index or not isinstance(inverted_index, dict):
        return None

    positioned_words: List[Tuple[int, str]] = []
    for word, positions in inverted_index.items():
        if not isinstance(word, str) or not isinstance(positions, (list, tuple)):
            continue
        for pos in positions:
            if isinstance(pos, int) and pos >= 0:
                positioned_words.append((pos, word))

    if not positioned_words:
        return None

    positioned_words.sort(key=lambda pair: pair[0])
    raw_text = " ".join(word for _, word in positioned_words)
    return clean_abstract_text(raw_text)


def normalize_title_key(title: Optional[str]) -> str:
    """Normalize a paper title into an alphanumeric lowercase deduplication key."""
    if not title or not isinstance(title, str):
        return ""
    decomposed = unicodedata.normalize("NFKD", title)
    stripped_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    ascii_key = re.sub(r"[^a-z0-9]", "", stripped_accents.lower())
    if ascii_key:
        return ascii_key
    # Fallback for purely non-Latin scripts (e.g., CJK titles)
    return re.sub(r"\W+", "", title.lower())


def build_year_filter(year_from: Optional[int], year_to: Optional[int]) -> Optional[str]:
    """Build an OpenAlex `publication_year` filter clause."""
    if year_from is not None and year_to is not None:
        if year_from > year_to:
            raise ValueError("year_from must be less than or equal to year_to")
        if year_from == year_to:
            return f"publication_year:{year_from}"
        return f"publication_year:{year_from}-{year_to}"
    if year_from is not None:
        return f"publication_year:{year_from}-"
    if year_to is not None:
        return f"publication_year:-{year_to}"
    return None


def build_openalex_filter(
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    source_ids: Optional[Iterable[str]] = None,
    extra_filters: Optional[Iterable[str]] = None,
    *,
    has_abstract: bool = False,
) -> Optional[str]:
    """Compose an OpenAlex comma-separated AND filter string."""
    clauses: List[str] = []

    year_clause = build_year_filter(year_from, year_to)
    if year_clause:
        clauses.append(year_clause)

    if source_ids:
        clean_ids: List[str] = []
        seen_ids: Set[str] = set()
        for raw_sid in source_ids:
            sid = extract_openalex_short_id(raw_sid)
            if sid and sid not in seen_ids:
                seen_ids.add(sid)
                clean_ids.append(sid)
        if clean_ids:
            clauses.append(f"primary_location.source.id:{'|'.join(clean_ids)}")

    if has_abstract:
        clauses.append("has_abstract:true")

    if extra_filters:
        for clause in extra_filters:
            cleaned = str(clause).strip() if clause else ""
            if cleaned and cleaned not in clauses:
                clauses.append(cleaned)

    return ",".join(clauses) if clauses else None


def build_europepmc_query(
    keywords: str,
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
) -> str:
    """Build a Europe PMC `/search` query with an optional `PUB_YEAR:[from TO to]` filter."""
    clean_kw = keywords.strip()
    if not clean_kw:
        raise ValueError("Search keywords must not be empty")
    if year_from is not None and year_to is not None:
        if year_from > year_to:
            raise ValueError("year_from must be less than or equal to year_to")
        return f"({clean_kw}) AND PUB_YEAR:[{year_from} TO {year_to}]"
    if year_from is not None:
        return f"({clean_kw}) AND PUB_YEAR:[{year_from} TO 2100]"
    if year_to is not None:
        return f"({clean_kw}) AND PUB_YEAR:[1900 TO {year_to}]"
    return clean_kw


def _valid_http_url(candidate: Any) -> Optional[str]:
    if not candidate or not isinstance(candidate, str):
        return None
    s = candidate.strip()
    if s.startswith("http://") or s.startswith("https://"):
        return s
    return None


def extract_oa_pdf_url(work: Dict[str, Any]) -> Optional[str]:
    """
    Extract the highest-priority open-access PDF URL from an OpenAlex work record.

    Priority:
    1. `best_oa_location.pdf_url`
    2. `primary_location.pdf_url`
    3. `locations[*].pdf_url` (preferring `is_oa=True` first)
    4. `open_access.oa_url`
    """
    best_oa = work.get("best_oa_location") or {}
    if isinstance(best_oa, dict):
        url = _valid_http_url(best_oa.get("pdf_url"))
        if url:
            return url

    primary = work.get("primary_location") or {}
    if isinstance(primary, dict):
        url = _valid_http_url(primary.get("pdf_url"))
        if url:
            return url

    locations = work.get("locations") or []
    if isinstance(locations, list):
        for loc in locations:
            if isinstance(loc, dict) and loc.get("is_oa"):
                url = _valid_http_url(loc.get("pdf_url"))
                if url:
                    return url
        for loc in locations:
            if isinstance(loc, dict):
                url = _valid_http_url(loc.get("pdf_url"))
                if url:
                    return url

    oa_block = work.get("open_access") or {}
    if isinstance(oa_block, dict):
        url = _valid_http_url(oa_block.get("oa_url"))
        if url:
            return url

    return None


def parse_openalex_work(work: Dict[str, Any]) -> Optional[PaperRecord]:
    """Parse a raw OpenAlex `/works` JSON dictionary into a validated `PaperRecord`."""
    if not isinstance(work, dict):
        return None

    raw_title = work.get("display_name") or work.get("title")
    title = clean_title_text(raw_title) if isinstance(raw_title, str) else None
    if not title:
        return None

    doi = normalize_doi(work.get("doi"))
    paper_id = extract_openalex_short_id(work.get("id")) or doi
    if not paper_id:
        return None

    authors: List[str] = []
    last_author_pi: Optional[str] = None
    institutions: List[str] = []
    seen_insts: Set[str] = set()
    countries: List[str] = []
    seen_countries: Set[str] = set()

    for authorship in work.get("authorships") or []:
        if not isinstance(authorship, dict):
            continue
        author_obj = authorship.get("author") or {}
        author_name = (
            author_obj.get("display_name").strip()
            if isinstance(author_obj, dict) and isinstance(author_obj.get("display_name"), str)
            else ""
        )
        if author_name:
            authors.append(author_name)
            if authorship.get("author_position") == "last":
                last_author_pi = author_name

        for inst in authorship.get("institutions") or []:
            if not isinstance(inst, dict):
                continue
            inst_name = inst.get("display_name")
            if isinstance(inst_name, str) and inst_name.strip():
                clean_inst = inst_name.strip()
                if clean_inst not in seen_insts:
                    seen_insts.add(clean_inst)
                    institutions.append(clean_inst)
            inst_country = inst.get("country_code")
            if isinstance(inst_country, str) and inst_country.strip():
                cc = inst_country.strip().upper()
                if cc not in seen_countries:
                    seen_countries.add(cc)
                    countries.append(cc)

        for cc_raw in authorship.get("countries") or []:
            if isinstance(cc_raw, str) and cc_raw.strip():
                cc = cc_raw.strip().upper()
                if cc not in seen_countries:
                    seen_countries.add(cc)
                    countries.append(cc)

    if last_author_pi is None and authors:
        last_author_pi = authors[-1]

    primary_loc = work.get("primary_location") or {}
    best_oa_loc = work.get("best_oa_location") or {}
    primary_source = primary_loc.get("source") if isinstance(primary_loc, dict) else None
    best_source = best_oa_loc.get("source") if isinstance(best_oa_loc, dict) else None
    source_obj = primary_source if isinstance(primary_source, dict) else (best_source if isinstance(best_source, dict) else {})

    venue = source_obj.get("display_name") if isinstance(source_obj, dict) else None
    source_id = extract_openalex_short_id(source_obj.get("id")) if isinstance(source_obj, dict) else None

    landing_page_url = (
        (_valid_http_url(primary_loc.get("landing_page_url")) if isinstance(primary_loc, dict) else None)
        or (_valid_http_url(best_oa_loc.get("landing_page_url")) if isinstance(best_oa_loc, dict) else None)
        or (f"https://doi.org/{doi}" if doi else None)
        or _valid_http_url(work.get("id"))
    )

    try:
        return PaperRecord(
            paper_id=paper_id,
            title=title,
            authors=authors,
            last_author_pi=last_author_pi,
            institutions=institutions,
            countries=countries,
            year=work.get("publication_year"),
            venue=venue,
            source_id=source_id,
            doi=doi,
            abstract=reconstruct_abstract(work.get("abstract_inverted_index")),
            citation_count=work.get("cited_by_count") or 0,
            open_access_pdf_url=extract_oa_pdf_url(work),
            landing_page_url=landing_page_url,
            source_api="openalex",
        )
    except ValidationError as exc:
        logger.warning(
            "Skipping malformed OpenAlex work %r (title=%r): %s",
            paper_id,
            title[:80],
            exc,
        )
        return None


def parse_europepmc_work(item: Dict[str, Any]) -> Optional[PaperRecord]:
    """Parse a raw Europe PMC `/search` (`resultType=core`) JSON dictionary into a `PaperRecord`."""
    if not isinstance(item, dict):
        return None

    title = clean_title_text(item.get("title"))
    if not title:
        return None

    doi = normalize_doi(item.get("doi"))
    pmcid = item.get("pmcid").strip() if isinstance(item.get("pmcid"), str) and item.get("pmcid").strip() else None
    pmid = (
        str(item.get("pmid")).strip()
        if item.get("pmid") is not None and not isinstance(item.get("pmid"), bool) and str(item.get("pmid")).strip()
        else None
    )
    raw_id = (
        str(item.get("id")).strip()
        if item.get("id") is not None and not isinstance(item.get("id"), bool) and str(item.get("id")).strip()
        else None
    )
    raw_src = (
        item.get("source").strip().upper()
        if isinstance(item.get("source"), str) and item.get("source").strip()
        else None
    )

    if pmcid:
        paper_id = pmcid
    elif pmid:
        paper_id = f"PMID:{pmid}"
    elif raw_src and raw_id:
        paper_id = f"EPMC:{raw_src}:{raw_id}"
    elif raw_id:
        paper_id = f"EPMC:{raw_id}"
    else:
        paper_id = doi
    if not paper_id:
        return None

    authors: List[str] = []
    institutions: List[str] = []
    seen_insts_lower: Set[str] = set()

    def _add_institution(raw_aff: Any) -> None:
        if not isinstance(raw_aff, str):
            return
        cleaned_aff = clean_title_text(raw_aff)
        if not cleaned_aff:
            return
        cleaned_aff = cleaned_aff.strip(" .;")
        if not cleaned_aff:
            return
        key = cleaned_aff.lower()
        if key not in seen_insts_lower:
            seen_insts_lower.add(key)
            institutions.append(cleaned_aff)

    author_list_block = item.get("authorList")
    raw_authors = author_list_block.get("author") if isinstance(author_list_block, dict) else None
    if isinstance(raw_authors, dict):
        raw_authors = [raw_authors]
    if isinstance(raw_authors, list):
        for author_obj in raw_authors:
            if not isinstance(author_obj, dict):
                continue
            full_name = clean_title_text(author_obj.get("fullName"))
            if not full_name:
                first = clean_title_text(author_obj.get("firstName")) or ""
                last = clean_title_text(author_obj.get("lastName")) or ""
                initials = clean_title_text(author_obj.get("initials")) or ""
                if first and last:
                    full_name = f"{first} {last}"
                elif last and initials:
                    full_name = f"{last} {initials}"
                else:
                    full_name = last or first or clean_title_text(author_obj.get("collectiveName"))
            if full_name:
                authors.append(full_name)

            aff_details = author_obj.get("authorAffiliationDetailsList")
            if isinstance(aff_details, dict):
                aff_entries = aff_details.get("authorAffiliation")
                if isinstance(aff_entries, dict):
                    aff_entries = [aff_entries]
                if isinstance(aff_entries, list):
                    for aff_entry in aff_entries:
                        if isinstance(aff_entry, dict):
                            _add_institution(aff_entry.get("affiliation"))
                        elif isinstance(aff_entry, str):
                            _add_institution(aff_entry)
            _add_institution(author_obj.get("affiliation"))

    if not authors and isinstance(item.get("authorString"), str):
        raw_author_str = item["authorString"].strip().rstrip(".")
        for part in raw_author_str.split(","):
            cleaned_author = clean_title_text(part)
            if cleaned_author:
                authors.append(cleaned_author)

    _add_institution(item.get("affiliation"))

    journal_info = item.get("journalInfo") if isinstance(item.get("journalInfo"), dict) else {}
    journal_obj = journal_info.get("journal") if isinstance(journal_info.get("journal"), dict) else {}

    year_raw: Any = item.get("pubYear")
    if year_raw is None or (isinstance(year_raw, str) and not year_raw.strip()):
        year_raw = journal_info.get("yearOfPublication")
    if (year_raw is None or (isinstance(year_raw, str) and not year_raw.strip())) and isinstance(
        item.get("firstPublicationDate"), str
    ):
        m_year = re.match(r"^\s*(\d{4})\b", item["firstPublicationDate"])
        if m_year:
            year_raw = int(m_year.group(1))

    raw_venue = (
        journal_obj.get("title")
        or item.get("journalTitle")
        or journal_obj.get("isoabbreviation")
        or journal_obj.get("medlineAbbreviation")
        or item.get("publisher")
    )
    venue = clean_title_text(raw_venue) if isinstance(raw_venue, str) else None

    ft_block = item.get("fullTextUrlList")
    ft_entries = ft_block.get("fullTextUrl") if isinstance(ft_block, dict) else None
    if isinstance(ft_entries, dict):
        ft_entries = [ft_entries]

    oa_pdf_url: Optional[str] = None
    any_pdf_url: Optional[str] = None
    html_or_doi_url: Optional[str] = None
    is_oa_flag = str(item.get("isOpenAccess") or "").strip().upper() == "Y"
    has_pdf_flag = str(item.get("hasPDF") or "").strip().upper() == "Y"

    if isinstance(ft_entries, list):
        for entry in ft_entries:
            if not isinstance(entry, dict):
                continue
            url = _valid_http_url(entry.get("url"))
            if not url:
                continue
            doc_style = str(entry.get("documentStyle") or "").strip().lower()
            avail_code = str(entry.get("availabilityCode") or "").strip().upper()
            avail_text = str(entry.get("availability") or "").strip().lower()
            entry_is_subscription = avail_code == "S" or "subscription" in avail_text
            entry_is_oa = (
                avail_code in {"OA", "F"}
                or "open" in avail_text
                or "free" in avail_text
                or (is_oa_flag and not entry_is_subscription)
            )
            if doc_style == "pdf" and not entry_is_subscription:
                if entry_is_oa and oa_pdf_url is None:
                    oa_pdf_url = url
                elif any_pdf_url is None:
                    any_pdf_url = url
            elif doc_style in {"doi", "html"} and html_or_doi_url is None:
                html_or_doi_url = url

    pdf_url = oa_pdf_url or any_pdf_url
    if not pdf_url and pmcid and (is_oa_flag or has_pdf_flag):
        pdf_url = f"https://europepmc.org/articles/{pmcid}?pdf=render"

    landing_page_url = (
        (f"https://doi.org/{doi}" if doi else None)
        or html_or_doi_url
        or (f"https://europepmc.org/articles/{pmcid}" if pmcid else None)
        or (f"https://europepmc.org/article/{raw_src}/{raw_id}" if (raw_src and raw_id) else None)
    )

    try:
        return PaperRecord(
            paper_id=paper_id,
            title=title,
            authors=authors,
            last_author_pi=authors[-1] if authors else None,
            institutions=institutions,
            countries=[],
            year=year_raw,
            venue=venue,
            doi=doi,
            abstract=clean_abstract_text(item.get("abstractText")),
            citation_count=item.get("citedByCount") or 0,
            open_access_pdf_url=pdf_url,
            landing_page_url=landing_page_url,
            source_api="europe_pmc",
        )
    except ValidationError as exc:
        logger.warning(
            "Skipping malformed Europe PMC work %r (title=%r): %s",
            paper_id,
            title[:80],
            exc,
        )
        return None


def _normalize_journal_name(name: str) -> str:
    """Normalize a journal title for exact case/punctuation-insensitive matching."""
    s = name.strip().lower()
    # Strip trailing parenthetical publisher/city qualifiers (e.g., "Nature (London)")
    s = re.sub(r"\s*\([^)]*\)\s*$", "", s)
    # Normalize '&' to 'and' so "Energy & Environmental Science" == "Energy and Environmental Science"
    s = s.replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    # Ignore optional leading article "the " when additional words follow
    if s.startswith("the ") and len(s) > 4:
        s = s[4:].strip()
    return s


def _venue_matches_any_journal(venue: Optional[str], journal_names: Iterable[str]) -> bool:
    """Case-insensitive exact normalized local check matching a paper's venue to requested journals."""
    if not venue or not isinstance(venue, str):
        return False
    venue_norm = _normalize_journal_name(venue)
    if not venue_norm:
        return False
    for j in journal_names:
        if not isinstance(j, str):
            continue
        j_norm = _normalize_journal_name(j)
        if not j_norm:
            continue
        if j_norm == venue_norm:
            return True
    return False


# =============================================================================
# Session DOI & Title Deduplication
# =============================================================================


class SessionDeduplicator:
    """
    Tracks normalized paper IDs, normalized DOIs, and normalized titles across a
    search or sweep session to prevent cross-page, cross-batch, and cross-engine
    duplicates.
    """

    def __init__(
        self,
        exclude_dois: Optional[Iterable[str]] = None,
        exclude_titles: Optional[Iterable[str]] = None,
        existing_papers: Optional[Iterable[PaperRecord]] = None,
        exclude_paper_ids: Optional[Iterable[str]] = None,
    ) -> None:
        self.seen_paper_ids: Set[str] = set()
        self.seen_dois: Set[str] = set()
        self.seen_titles: Set[str] = set()
        self.seed(
            exclude_dois=exclude_dois,
            exclude_titles=exclude_titles,
            existing_papers=existing_papers,
            exclude_paper_ids=exclude_paper_ids,
        )

    def seed(
        self,
        exclude_dois: Optional[Iterable[str]] = None,
        exclude_titles: Optional[Iterable[str]] = None,
        existing_papers: Optional[Iterable[PaperRecord]] = None,
        exclude_paper_ids: Optional[Iterable[str]] = None,
    ) -> None:
        for paper_id in exclude_paper_ids or []:
            norm_id = normalize_paper_id(paper_id)
            if norm_id:
                self.seen_paper_ids.add(norm_id)
        for doi in exclude_dois or []:
            norm = normalize_doi(doi)
            if norm:
                self.seen_dois.add(norm)
        for title in exclude_titles or []:
            key = normalize_title_key(title)
            if key:
                self.seen_titles.add(key)
        for paper in existing_papers or []:
            self.register(paper)

    def is_duplicate(self, paper: PaperRecord) -> bool:
        paper_id = normalize_paper_id(paper.paper_id)
        if paper_id and paper_id in self.seen_paper_ids:
            return True
        doi = normalize_doi(paper.doi)
        if doi and doi in self.seen_dois:
            return True
        title_key = normalize_title_key(paper.title)
        if title_key and title_key in self.seen_titles:
            return True
        return False

    def register(self, paper: PaperRecord) -> None:
        paper_id = normalize_paper_id(paper.paper_id)
        if paper_id:
            self.seen_paper_ids.add(paper_id)
        doi = normalize_doi(paper.doi)
        if doi:
            self.seen_dois.add(doi)
        title_key = normalize_title_key(paper.title)
        if title_key:
            self.seen_titles.add(title_key)

    def filter_unique(self, papers: Iterable[PaperRecord]) -> Tuple[List[PaperRecord], int]:
        unique: List[PaperRecord] = []
        skipped = 0
        for paper in papers:
            if self.is_duplicate(paper):
                skipped += 1
                continue
            self.register(paper)
            unique.append(paper)
        return unique, skipped

    def reset(self) -> None:
        self.seen_paper_ids.clear()
        self.seen_dois.clear()
        self.seen_titles.clear()


# =============================================================================
# Primary Frontier Literature Search Client
# =============================================================================


class FrontierSearchClient:
    """
    OpenAlex-first academic search client with journal Source ID resolution,
    keyless page-number pagination (`page=1, 2, ...`, up to 10,000 results) and
    authenticated cursor pagination (`cursor=*` -> `next_cursor`), session DOI/title
    deduplication, and Semantic Scholar + Europe PMC abstract backfill fallback.
    """

    def __init__(
        self,
        mailto: Optional[str] = None,
        openalex_api_key: Optional[str] = None,
        s2_api_key: Optional[str] = None,
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
        session: Optional[requests.Session] = None,
        deduplicator: Optional[SessionDeduplicator] = None,
        min_abstract_chars: int = DEFAULT_MIN_ABSTRACT_CHARS,
        max_retries: int = OPENALEX_MAX_RETRIES,
        retry_backoff_seconds: float = OPENALEX_RETRY_BACKOFF_SECONDS,
        s2_max_retries: int = S2_MAX_RETRIES,
        s2_retry_backoff_seconds: float = S2_RETRY_BACKOFF_SECONDS,
        max_epmc_backfill: int = DEFAULT_MAX_EPMC_BACKFILL,
        epmc_batch_size: int = DEFAULT_EPMC_BATCH_SIZE,
    ) -> None:
        self.mailto = (mailto if mailto is not None else os.environ.get("OPENALEX_MAILTO", "")).strip() or None
        explicit_oa_key = openalex_api_key.strip() if isinstance(openalex_api_key, str) else ""
        self.openalex_api_key = (
            explicit_oa_key or os.environ.get("OPENALEX_API_KEY", "").strip() or None
        )
        self.s2_api_key = (
            s2_api_key if s2_api_key is not None else os.environ.get("SEMANTIC_SCHOLAR_API_KEY", "")
        ).strip() or None
        self.timeout = max(1, int(timeout_seconds))
        self.session = session or requests.Session()
        self.deduplicator = deduplicator or SessionDeduplicator()
        self.min_abstract_chars = max(0, int(min_abstract_chars))
        self.max_retries = max(0, int(max_retries))
        self.retry_backoff_seconds = max(0.0, float(retry_backoff_seconds))
        self.s2_max_retries = max(0, int(s2_max_retries))
        self.s2_retry_backoff_seconds = max(0.0, float(s2_retry_backoff_seconds))
        self.max_epmc_backfill = max(0, int(max_epmc_backfill))
        self.epmc_batch_size = max(1, int(epmc_batch_size))
        self._source_id_cache: Dict[str, Optional[Tuple[str, str]]] = {}

    def reset_session(self) -> None:
        """Clear session-level DOI and title deduplication state."""
        self.deduplicator.reset()

    def _openalex_headers(self) -> Dict[str, str]:
        ua = "Li-Scout/1.0 (https://github.com/li-ion-tech-scout"
        if self.mailto:
            ua += f"; mailto:{self.mailto}"
        ua += ")"
        return {"User-Agent": ua, "Accept": "application/json"}

    def _s2_headers(self) -> Dict[str, str]:
        headers = {
            "User-Agent": self._openalex_headers()["User-Agent"],
            "Accept": "application/json",
        }
        if self.s2_api_key:
            headers["x-api-key"] = self.s2_api_key
        return headers

    def _attach_openalex_auth_params(self, params: Dict[str, Any]) -> Dict[str, Any]:
        if self.mailto:
            params["mailto"] = self.mailto
        if self.openalex_api_key:
            params["api_key"] = self.openalex_api_key
        return params

    def _get_openalex_with_retry(
        self,
        url: str,
        *,
        params: Dict[str, Any],
        timeout: int,
    ) -> requests.Response:
        """
        Issue a GET request to OpenAlex with bounded exponential backoff and
        `Retry-After` handling on transient HTTP 429/5xx responses and timeouts.
        """
        headers = self._openalex_headers()
        total_attempts = self.max_retries + 1

        for attempt in range(total_attempts):
            try:
                resp = self.session.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=timeout,
                )
            except requests.Timeout as exc:
                if attempt < self.max_retries:
                    delay = min(
                        self.retry_backoff_seconds * (2**attempt),
                        OPENALEX_MAX_RETRY_DELAY_SECONDS,
                    )
                    logger.warning(
                        "OpenAlex %s timed out (attempt %d/%d): %s; retrying in %.2fs",
                        url,
                        attempt + 1,
                        total_attempts,
                        exc,
                        delay,
                    )
                    if delay > 0:
                        time.sleep(delay)
                    continue
                raise

            if resp.status_code in OPENALEX_RETRYABLE_STATUS_CODES:
                if attempt < self.max_retries:
                    retry_after_raw: Any = None
                    resp_headers = getattr(resp, "headers", None)
                    if isinstance(resp_headers, Mapping):
                        retry_after_raw = resp_headers.get("Retry-After")
                        if retry_after_raw is None:
                            retry_after_raw = resp_headers.get("retry-after")
                    retry_after = _parse_retry_after(
                        retry_after_raw,
                        max_delay=OPENALEX_MAX_RETRY_DELAY_SECONDS,
                    )
                    delay = (
                        retry_after
                        if retry_after is not None
                        else min(
                            self.retry_backoff_seconds * (2**attempt),
                            OPENALEX_MAX_RETRY_DELAY_SECONDS,
                        )
                    )
                    logger.warning(
                        "OpenAlex %s returned HTTP %d (attempt %d/%d); retrying in %.2fs",
                        url,
                        resp.status_code,
                        attempt + 1,
                        total_attempts,
                        delay,
                    )
                    if delay > 0:
                        time.sleep(delay)
                    continue
                resp.raise_for_status()

            resp.raise_for_status()
            return resp

        raise RuntimeError(f"OpenAlex request to {url} exhausted retry attempts")

    # -------------------------------------------------------------------------
    # Server-Side Journal Source ID Lookup (/sources?search=...)
    # -------------------------------------------------------------------------

    def resolve_journal_source_id(self, journal_name: str) -> Optional[Tuple[str, str]]:
        """
        Resolve a journal display name to `(short_source_id, canonical_name)` via
        OpenAlex `/sources?search=...` with in-memory caching.
        """
        cleaned = journal_name.strip()
        if not cleaned:
            return None

        cache_key = cleaned.lower()
        if cache_key in self._source_id_cache:
            return self._source_id_cache[cache_key]

        params = self._attach_openalex_auth_params({"search": cleaned, "per-page": 5})
        try:
            resp = self._get_openalex_with_retry(
                OPENALEX_SOURCES_URL,
                params=params,
                timeout=min(self.timeout, 12),
            )
            payload = resp.json()
        except Exception as exc:
            logger.warning("OpenAlex /sources lookup failed for %r: %s", cleaned, exc)
            return None

        candidates = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(candidates, list) or not candidates:
            self._source_id_cache[cache_key] = None
            return None

        match = self._select_best_source_candidate(cleaned, candidates)
        self._source_id_cache[cache_key] = match
        return match

    @staticmethod
    def _select_best_source_candidate(
        query_name: str, candidates: List[Dict[str, Any]]
    ) -> Optional[Tuple[str, str]]:
        target_norm = re.sub(r"[^a-z0-9]+", " ", query_name.lower()).strip()
        target_tokens = set(target_norm.split())

        # Pass 1: Exact normalized match on display_name, abbreviated_title, or alternate_titles
        for cand in candidates:
            if not isinstance(cand, dict):
                continue
            sid = extract_openalex_short_id(cand.get("id"))
            display = (cand.get("display_name") or "").strip()
            if not sid or not display:
                continue
            names = [display]
            if isinstance(cand.get("abbreviated_title"), str):
                names.append(cand["abbreviated_title"])
            if isinstance(cand.get("alternate_titles"), list):
                names.extend(str(a) for a in cand["alternate_titles"] if a)
            for candidate_name in names:
                cand_norm = re.sub(r"[^a-z0-9]+", " ", candidate_name.lower()).strip()
                if cand_norm == target_norm:
                    return (sid, display)

        # Pass 2: Best token-overlap / substring match
        best_score = 0.0
        best_pair: Optional[Tuple[str, str]] = None
        for cand in candidates:
            if not isinstance(cand, dict):
                continue
            sid = extract_openalex_short_id(cand.get("id"))
            display = (cand.get("display_name") or "").strip()
            if not sid or not display:
                continue
            cand_norm = re.sub(r"[^a-z0-9]+", " ", display.lower()).strip()
            cand_tokens = set(cand_norm.split())
            if not cand_tokens or not target_tokens:
                continue
            overlap = len(target_tokens & cand_tokens) / max(len(target_tokens), len(cand_tokens))
            if target_norm in cand_norm or cand_norm in target_norm:
                overlap = max(overlap, 0.6)
            if overlap > best_score:
                best_score = overlap
                best_pair = (sid, display)

        if best_pair is not None and best_score >= 0.4:
            return best_pair
        return None

    def resolve_journals(self, journal_names: Iterable[str]) -> JournalResolutionResult:
        """Resolve a collection of journal names into OpenAlex Source IDs."""
        result = JournalResolutionResult()
        for raw_name in journal_names:
            name = raw_name.strip()
            if not name:
                continue
            match = self.resolve_journal_source_id(name)
            if match is not None:
                sid, canonical_name = match
                result.resolved[name] = sid
                result.resolved_names[sid] = canonical_name
            else:
                result.unresolved.append(name)
        return result

    # -------------------------------------------------------------------------
    # OpenAlex Primary Search & Pagination (Page-Number Keyless / Cursor Keyed)
    # -------------------------------------------------------------------------

    def fetch_openalex_page(
        self,
        keywords: str,
        *,
        cursor: Optional[str] = None,
        page: Optional[int] = None,
        per_page: int = OPENALEX_MAX_PER_PAGE,
        year_from: Optional[int] = None,
        year_to: Optional[int] = None,
        source_ids: Optional[Iterable[str]] = None,
        local_journal_fallback: Optional[Iterable[str]] = None,
        sort: str = "relevance",
        deduplicate: bool = True,
        backfill_abstracts: bool = False,
        require_abstract: bool = False,
    ) -> SearchResult:
        """
        Fetch a single OpenAlex `/works` page (`per-page=200` max).

        Pagination mode:
        - Explicit `page` -> standard page-number pagination (`page=N`, no `cursor`).
        - Explicit `cursor` -> cursor pagination (`cursor=<token>`, no `page`).
        - Neither specified -> cursor pagination (`cursor=*`) when `openalex_api_key`
          is configured, or standard page-number pagination (`page=1`) in keyless mode.
        """
        if page is not None and cursor is not None and str(cursor).strip():
            raise ValueError("Specify either 'page' or 'cursor' for OpenAlex pagination, not both.")

        safe_per_page = max(1, min(int(per_page), OPENALEX_MAX_PER_PAGE))
        filter_expr = build_openalex_filter(
            year_from=year_from,
            year_to=year_to,
            source_ids=source_ids,
            has_abstract=require_abstract,
        )

        params: Dict[str, Any] = {
            "search": keywords.strip(),
            "per-page": safe_per_page,
            "sort": _OPENALEX_SORT_MAP.get(sort, "relevance_score:desc"),
        }

        cursor_token = cursor.strip() if isinstance(cursor, str) else ""
        if page is not None:
            safe_page = int(page)
            if safe_page < 1:
                raise ValueError("page must be >= 1")
            use_cursor = False
            params["page"] = safe_page
        elif cursor_token:
            use_cursor = True
            params["cursor"] = cursor_token
        elif self.openalex_api_key:
            use_cursor = True
            params["cursor"] = "*"
        else:
            use_cursor = False
            params["page"] = 1

        if filter_expr:
            params["filter"] = filter_expr
        self._attach_openalex_auth_params(params)

        resp = self._get_openalex_with_retry(
            OPENALEX_WORKS_URL,
            params=params,
            timeout=self.timeout,
        )
        payload = resp.json()

        meta = payload.get("meta") if isinstance(payload, dict) else {}
        if not isinstance(meta, dict):
            meta = {}
        total_available = int(meta.get("count") or 0)
        raw_next_cursor = meta.get("next_cursor") if use_cursor else None
        next_cursor = (
            raw_next_cursor.strip()
            if isinstance(raw_next_cursor, str) and raw_next_cursor.strip()
            else None
        )
        raw_results = payload.get("results") if isinstance(payload, dict) else []
        raw_result_count = len(raw_results) if isinstance(raw_results, list) else 0

        parsed: List[PaperRecord] = []
        if isinstance(raw_results, list):
            for item in raw_results:
                paper = parse_openalex_work(item)
                if paper is not None:
                    parsed.append(paper)

        local_journals = [j.strip() for j in (local_journal_fallback or []) if j and j.strip()]
        if local_journals:
            parsed = [p for p in parsed if _venue_matches_any_journal(p.venue, local_journals)]

        duplicates_skipped = 0
        if deduplicate:
            parsed, duplicates_skipped = self.deduplicator.filter_unique(parsed)

        warnings: List[str] = []
        s2_filled = 0
        epmc_filled = 0
        if backfill_abstracts and parsed:
            s2_filled, epmc_filled = self.backfill_missing_abstracts(parsed, warnings=warnings)

        if use_cursor:
            pagination_mode = "cursor"
            pagination_per_page_val: Optional[int] = None
            next_page_val: Optional[int] = None
            has_more = bool(next_cursor)
            exhausted_reason: Optional[str] = None if has_more else "exhausted"
        else:
            pagination_mode = "page"
            pagination_per_page_val = safe_per_page
            cur_page = int(params["page"])
            if (
                raw_result_count == 0
                or raw_result_count < safe_per_page
                or (total_available > 0 and cur_page * safe_per_page >= total_available)
            ):
                next_page_val = None
                has_more = False
                exhausted_reason = "exhausted"
            elif (cur_page + 1) * safe_per_page > OPENALEX_MAX_PAGE_OFFSET:
                next_page_val = None
                has_more = False
                exhausted_reason = "keyless_cap_10000"
            else:
                next_page_val = cur_page + 1
                has_more = True
                exhausted_reason = None

        return SearchResult(
            papers=parsed,
            next_cursor=next_cursor,
            total_available=total_available,
            backfilled_s2_count=s2_filled,
            backfilled_epmc_count=epmc_filled,
            duplicates_skipped=duplicates_skipped,
            source_api="openalex",
            warnings=warnings,
            next_page=next_page_val,
            pagination_per_page=pagination_per_page_val,
            pagination_mode=pagination_mode,
            has_more_results=has_more,
            pagination_exhausted_reason=exhausted_reason,
            _raw_result_count=raw_result_count,
        )

    def search_papers(
        self,
        query: Union[SearchQueryConfig, str],
        *,
        journal_filter: Optional[Iterable[str]] = None,
        year_from: Optional[int] = None,
        year_to: Optional[int] = None,
        max_papers: Optional[int] = None,
        per_page: int = OPENALEX_MAX_PER_PAGE,
        sort: Optional[str] = None,
        cursor: Optional[str] = None,
        start_page: Optional[int] = None,
        pagination_per_page: Optional[int] = None,
        backfill_abstracts: bool = True,
        require_abstract: Optional[bool] = None,
        deduplicate: bool = True,
        exclude_paper_ids: Optional[Iterable[str]] = None,
        exclude_dois: Optional[Iterable[str]] = None,
        exclude_titles: Optional[Iterable[str]] = None,
        allow_s2_search_fallback: bool = True,
        allow_epmc_search_fallback: bool = True,
        max_pages: int = 25,
    ) -> SearchResult:
        """
        Execute a multi-page OpenAlex search (primary) with server-side journal Source ID
        lookup, year range filtering, session paper_id/DOI/title deduplication, true
        continuation pagination, and Semantic Scholar + Europe PMC abstract backfill.

        Pagination mode:
        - Keyed cursor mode (`openalex_api_key` configured or explicit non-default `cursor`
          token without `start_page`): continues from `cursor` (`*` initially) and marks
          exhaustion when `next_cursor` becomes `None`.
        - Keyless page-number mode (explicit `start_page` or no API key): uses standard
          `page=N` paging with constant `per-page` up to OpenAlex's 10,000-result offset
          cap, preserves the current page on mid-page truncation, and safely realigns
          `per-page` when continuing into a larger `target_max` with `deduplicate=True`.
        """
        if isinstance(query, SearchQueryConfig):
            keywords = query.keywords
            journals = list(journal_filter) if journal_filter is not None else list(query.journal_filter)
            y_from = year_from if year_from is not None else query.year_from
            y_to = year_to if year_to is not None else query.year_to
            target_max = max_papers if max_papers is not None else query.max_papers
            eff_require_abstract = (
                bool(query.require_abstract) if require_abstract is None else bool(require_abstract)
            )
            eff_sort = (sort if sort is not None else query.sort) or "relevance"
        else:
            keywords = str(query).strip()
            if not keywords:
                raise ValueError("Search keywords must not be empty")
            journals = list(journal_filter) if journal_filter is not None else []
            y_from = year_from
            y_to = year_to
            target_max = max_papers if max_papers is not None else OPENALEX_MAX_PER_PAGE
            eff_require_abstract = bool(require_abstract) if require_abstract is not None else False
            eff_sort = (sort if sort is not None else "relevance") or "relevance"

        eff_sort = str(eff_sort).strip().lower() or "relevance"
        target_max = max(1, int(target_max))

        if start_page is not None:
            start_page = int(start_page)
            if start_page < 1:
                raise ValueError("start_page must be >= 1")
        if pagination_per_page is not None:
            pagination_per_page = int(pagination_per_page)
            if pagination_per_page < 1 or pagination_per_page > OPENALEX_MAX_PER_PAGE:
                raise ValueError(
                    f"pagination_per_page must be between 1 and {OPENALEX_MAX_PER_PAGE}"
                )

        cursor_token = cursor.strip() if isinstance(cursor, str) else ""
        explicit_non_default_cursor = bool(cursor_token and cursor_token != "*")
        if start_page is not None and explicit_non_default_cursor:
            raise ValueError("Specify either 'start_page' or 'cursor' for continuation, not both.")

        # Validate year bounds upfront before making network requests
        build_year_filter(y_from, y_to)

        if exclude_paper_ids or exclude_dois or exclude_titles:
            self.deduplicator.seed(
                exclude_paper_ids=exclude_paper_ids,
                exclude_dois=exclude_dois,
                exclude_titles=exclude_titles,
            )

        resolution = self.resolve_journals(journals) if journals else JournalResolutionResult()
        # Use local venue filtering fallback only when journal_filter was requested but none resolved server-side
        local_fallback_journals = resolution.unresolved if (journals and not resolution.source_ids) else []
        warnings: List[str] = []
        if resolution.unresolved and resolution.source_ids:
            warnings.append(
                f"Some journals could not be resolved to OpenAlex Source IDs: {', '.join(resolution.unresolved)}"
            )

        collected: List[PaperRecord] = []
        total_available = 0
        duplicates_skipped = 0
        pages_fetched = 0
        openalex_failed = False
        safe_per_page_cap = max(1, min(int(per_page), OPENALEX_MAX_PER_PAGE))
        max_page_budget = max(1, int(max_pages))

        if start_page is not None:
            use_cursor_pagination = False
        else:
            use_cursor_pagination = bool(self.openalex_api_key) or explicit_non_default_cursor

        is_continuation = bool(
            explicit_non_default_cursor
            or (start_page is not None and start_page > 1)
            or (start_page == 1 and pagination_per_page is not None)
        )

        current_cursor: Optional[str] = (
            (cursor_token if explicit_non_default_cursor else "*")
            if use_cursor_pagination
            else None
        )

        req_start_page = 1 if start_page is None else start_page
        if use_cursor_pagination:
            fixed_per_page = safe_per_page_cap
            current_page = 1
            initial_continuation_page: Optional[int] = None
            initial_continuation_per_page: Optional[int] = None
        else:
            if pagination_per_page is not None:
                prev_per_page = max(1, min(safe_per_page_cap, pagination_per_page))
                initial_continuation_page = req_start_page
                initial_continuation_per_page = prev_per_page
                # Safely realign upward to a larger per_page when deduplicating so
                # continuing e.g. 50 -> +500 uses per-page=200 without skipping papers.
                if deduplicate and target_max > prev_per_page and prev_per_page < safe_per_page_cap:
                    consumed_offset = (req_start_page - 1) * prev_per_page
                    fixed_per_page = min(safe_per_page_cap, max(prev_per_page, target_max))
                    current_page = (consumed_offset // fixed_per_page) + 1
                else:
                    fixed_per_page = prev_per_page
                    current_page = req_start_page
            else:
                # Keep `per-page` strictly constant across pages in keyless `page=` mode because
                # OpenAlex computes offsets as `(page - 1) * per_page`; shrinking `per-page` on
                # later pages would re-fetch earlier items instead of advancing.
                fixed_per_page = (
                    safe_per_page_cap
                    if local_fallback_journals
                    else max(1, min(safe_per_page_cap, target_max))
                )
                current_page = req_start_page
                initial_continuation_page = req_start_page
                initial_continuation_per_page = fixed_per_page

        exhausted_reason: Optional[str] = None
        next_page_out: Optional[int] = None if use_cursor_pagination else current_page
        pagination_per_page_out: Optional[int] = None if use_cursor_pagination else fixed_per_page

        while len(collected) < target_max and pages_fetched < max_page_budget:
            if use_cursor_pagination:
                if not current_cursor:
                    exhausted_reason = "exhausted"
                    break
                remaining = target_max - len(collected)
                # Clamp per_page in cursor mode when no local journal filter is active so cursor resume never skips overflow works
                page_per_page = (
                    safe_per_page_cap
                    if local_fallback_journals
                    else max(1, min(safe_per_page_cap, remaining))
                )
                fetch_kwargs: Dict[str, Any] = {"cursor": current_cursor}
            else:
                if current_page * fixed_per_page > OPENALEX_MAX_PAGE_OFFSET:
                    exhausted_reason = "keyless_cap_10000"
                    next_page_out = None
                    break
                page_per_page = fixed_per_page
                fetch_kwargs = {"page": current_page}

            try:
                page = self.fetch_openalex_page(
                    keywords=keywords,
                    per_page=page_per_page,
                    year_from=y_from,
                    year_to=y_to,
                    source_ids=resolution.source_ids or None,
                    local_journal_fallback=local_fallback_journals or None,
                    sort=eff_sort,
                    deduplicate=False,
                    backfill_abstracts=False,
                    require_abstract=eff_require_abstract,
                    **fetch_kwargs,
                )
            except Exception as exc:
                warn_msg = _format_openalex_request_warning(
                    exc,
                    has_api_key=bool(self.openalex_api_key),
                )
                logger.warning("OpenAlex search failed on page %d: %s", pages_fetched + 1, warn_msg)
                warnings.append(warn_msg)
                if pages_fetched == 0:
                    openalex_failed = True
                    if is_continuation and not use_cursor_pagination:
                        next_page_out = initial_continuation_page
                        pagination_per_page_out = initial_continuation_per_page
                break

            pages_fetched += 1
            total_available = max(total_available, page.total_available)
            duplicates_skipped += page.duplicates_skipped

            truncated_mid_page = False
            for idx, paper in enumerate(page.papers):
                if len(collected) >= target_max:
                    for rem_paper in page.papers[idx:]:
                        if not deduplicate or not self.deduplicator.is_duplicate(rem_paper):
                            truncated_mid_page = True
                            break
                    break
                if deduplicate:
                    if self.deduplicator.is_duplicate(paper):
                        duplicates_skipped += 1
                        continue
                    self.deduplicator.register(paper)
                collected.append(paper)

            if use_cursor_pagination:
                next_cur = (
                    page.next_cursor.strip()
                    if isinstance(page.next_cursor, str) and page.next_cursor.strip()
                    else None
                )
                current_cursor = next_cur
                if not current_cursor:
                    exhausted_reason = "exhausted"
                    break
            else:
                if truncated_mid_page:
                    # Keep next_page on the same page so the next append deduplicates
                    # consumed papers and captures the unconsumed tail with zero skips.
                    next_page_out = current_page
                    exhausted_reason = None
                    break
                raw_count = (
                    page._raw_result_count
                    if page._raw_result_count is not None
                    else len(page.papers)
                )
                if raw_count == 0 or raw_count < fixed_per_page:
                    exhausted_reason = "exhausted"
                    next_page_out = None
                    break
                if page.total_available > 0 and current_page * fixed_per_page >= page.total_available:
                    exhausted_reason = "exhausted"
                    next_page_out = None
                    break
                current_page += 1
                if current_page * fixed_per_page > OPENALEX_MAX_PAGE_OFFSET:
                    exhausted_reason = "keyless_cap_10000"
                    next_page_out = None
                    break
                next_page_out = current_page

        source_api = "openalex"
        if openalex_failed and not is_continuation:
            current_cursor = None
            next_page_out = None
            pagination_per_page_out = None

        if openalex_failed and not is_continuation and allow_s2_search_fallback:
            s2_papers, s2_total, s2_dups = self._search_semantic_scholar_fallback(
                keywords=keywords,
                limit=target_max,
                year_from=y_from,
                year_to=y_to,
                journals=journals,
                sort=eff_sort,
                deduplicate=deduplicate,
                require_abstract=eff_require_abstract,
                warnings=warnings,
            )
            duplicates_skipped += s2_dups
            if s2_papers:
                collected = s2_papers
                total_available = s2_total
                current_cursor = None
                next_page_out = None
                pagination_per_page_out = None
                source_api = "semantic_scholar"

        if openalex_failed and not is_continuation and not collected and allow_epmc_search_fallback:
            epmc_papers, epmc_total, epmc_dups = self._search_europepmc_fallback(
                keywords=keywords,
                limit=target_max,
                year_from=y_from,
                year_to=y_to,
                journals=journals,
                sort=eff_sort,
                deduplicate=deduplicate,
                require_abstract=eff_require_abstract,
                warnings=warnings,
            )
            duplicates_skipped += epmc_dups
            if epmc_papers:
                collected = epmc_papers
                total_available = epmc_total
                current_cursor = None
                next_page_out = None
                pagination_per_page_out = None
                source_api = "europe_pmc"
                epmc_notice = (
                    "Results were fetched via Europe PMC while OpenAlex was temporarily unavailable. "
                    "Country and institution coverage may be narrower than OpenAlex."
                )
                if epmc_notice not in warnings:
                    warnings.append(epmc_notice)

        final_papers = collected[:target_max]
        search_failed = bool(openalex_failed and not final_papers)

        if source_api != "openalex":
            pagination_mode_out: Optional[str] = None
            final_next_cursor: Optional[str] = None
            final_next_page: Optional[int] = None
            final_pagination_per_page: Optional[int] = None
            has_more_results = False
            final_exhausted_reason: Optional[str] = "fallback_limit"
        elif openalex_failed and not is_continuation:
            pagination_mode_out = None
            final_next_cursor = None
            final_next_page = None
            final_pagination_per_page = None
            has_more_results = False
            final_exhausted_reason = None
        elif use_cursor_pagination:
            pagination_mode_out = "cursor"
            final_next_cursor = current_cursor
            final_next_page = None
            final_pagination_per_page = None
            has_more_results = bool(final_next_cursor)
            final_exhausted_reason = None if has_more_results else (exhausted_reason or "exhausted")
        else:
            pagination_mode_out = "page"
            final_next_cursor = None
            final_next_page = next_page_out
            final_pagination_per_page = pagination_per_page_out
            has_more_results = final_next_page is not None
            final_exhausted_reason = None if has_more_results else exhausted_reason

        s2_filled = 0
        epmc_filled = 0
        if backfill_abstracts and final_papers:
            s2_filled, epmc_filled = self.backfill_missing_abstracts(
                final_papers,
                warnings=warnings,
            )

        return SearchResult(
            papers=final_papers,
            next_cursor=final_next_cursor,
            total_available=total_available,
            resolved_sources=dict(resolution.resolved),
            unresolved_journals=list(resolution.unresolved),
            backfilled_s2_count=s2_filled,
            backfilled_epmc_count=epmc_filled,
            duplicates_skipped=duplicates_skipped,
            source_api=source_api,
            warnings=warnings,
            search_failed=search_failed,
            next_page=final_next_page,
            pagination_per_page=final_pagination_per_page,
            pagination_mode=pagination_mode_out,
            has_more_results=has_more_results,
            pagination_exhausted_reason=final_exhausted_reason,
        )

    # -------------------------------------------------------------------------
    # Semantic Scholar & Europe PMC Abstract Backfill Fallback
    # -------------------------------------------------------------------------

    def _needs_abstract_backfill(self, paper: PaperRecord, min_chars: int) -> bool:
        if not paper.doi:
            return False
        curr = (paper.abstract or "").strip()
        return len(curr) < min_chars

    def backfill_missing_abstracts(
        self,
        papers: List[PaperRecord],
        min_abstract_chars: Optional[int] = None,
        *,
        max_epmc_lookups: Optional[int] = None,
        warnings: Optional[List[str]] = None,
    ) -> Tuple[int, int]:
        """
        Recover missing or short abstracts in-place using:
        1. Semantic Scholar batch endpoint (`/paper/batch`)
        2. Capped & batched Europe PMC REST API (`/search?query=DOI:... OR ...`) for remaining abstracts

        Returns `(semantic_scholar_filled_count, europepmc_filled_count)`.
        """
        threshold = self.min_abstract_chars if min_abstract_chars is None else max(0, int(min_abstract_chars))
        candidates = [p for p in papers if self._needs_abstract_backfill(p, threshold)]
        if not candidates:
            return (0, 0)

        s2_filled = 0
        epmc_filled = 0

        # Step 1: Semantic Scholar batch lookup by DOI
        unique_dois = list(dict.fromkeys(p.doi for p in candidates if p.doi))
        s2_lookup = self._fetch_semantic_scholar_abstracts_batch(unique_dois, warnings=warnings)

        still_missing: List[PaperRecord] = []
        for paper in candidates:
            assert paper.doi is not None
            curr_len = len((paper.abstract or "").strip())
            s2_info = s2_lookup.get(paper.doi)
            recovered = s2_info.get("abstract") if s2_info else None
            if recovered and len(recovered) > curr_len:
                paper.abstract = recovered
                s2_filled += 1
            if s2_info and not paper.open_access_pdf_url and s2_info.get("open_access_pdf_url"):
                paper.open_access_pdf_url = s2_info["open_access_pdf_url"]

            if len((paper.abstract or "").strip()) < threshold:
                still_missing.append(paper)

        # Step 2: Capped & batched Europe PMC REST fallback for remaining missing/short abstracts
        epmc_cap = self.max_epmc_backfill if max_epmc_lookups is None else max(0, int(max_epmc_lookups))
        if still_missing and epmc_cap > 0:
            unique_epmc_dois = list(dict.fromkeys(p.doi for p in still_missing if p.doi))
            if len(unique_epmc_dois) > epmc_cap:
                cap_msg = (
                    f"Europe PMC abstract backfill capped at {epmc_cap} of "
                    f"{len(unique_epmc_dois)} remaining DOIs."
                )
                logger.warning(cap_msg)
                if warnings is not None:
                    warnings.append(cap_msg)
                unique_epmc_dois = unique_epmc_dois[:epmc_cap]

            epmc_lookup = self._fetch_europepmc_abstracts_batch(unique_epmc_dois)
            for paper in still_missing:
                if not paper.doi:
                    continue
                curr_len = len((paper.abstract or "").strip())
                epmc_abs = epmc_lookup.get(paper.doi)
                if epmc_abs and len(epmc_abs) > curr_len:
                    paper.abstract = epmc_abs
                    epmc_filled += 1

        return (s2_filled, epmc_filled)

    def _post_s2_batch_with_retry(
        self,
        url: str,
        *,
        params: Dict[str, Any],
        payload: Dict[str, Any],
        timeout: int,
    ) -> Tuple[Optional[requests.Response], Optional[str]]:
        """
        Issue a POST request to Semantic Scholar `/paper/batch` with bounded retries
        and `Retry-After` handling on HTTP 429/5xx responses, timeouts, and connection errors.

        Returns `(response, warning_message)` where `response` is `None` if all attempts failed.
        """
        headers = self._s2_headers()
        total_attempts = self.s2_max_retries + 1
        attempt_word = "attempt" if total_attempts == 1 else "attempts"

        for attempt in range(total_attempts):
            try:
                resp = self.session.post(
                    url,
                    params=params,
                    json=payload,
                    headers=headers,
                    timeout=timeout,
                )
            except (requests.Timeout, requests.ConnectionError) as exc:
                if attempt < self.s2_max_retries:
                    delay = min(
                        self.s2_retry_backoff_seconds * (2**attempt),
                        S2_MAX_RETRY_DELAY_SECONDS,
                    )
                    logger.warning(
                        "Semantic Scholar batch backfill timed out/disconnected (attempt %d/%d): %s; retrying in %.2fs",
                        attempt + 1,
                        total_attempts,
                        exc,
                        delay,
                    )
                    if delay > 0:
                        time.sleep(delay)
                    continue
                return (
                    None,
                    f"Semantic Scholar abstract lookup timed out or could not connect after "
                    f"{total_attempts} {attempt_word}. Remaining missing abstracts fell back to Europe PMC.",
                )
            except Exception as exc:
                logger.warning("Semantic Scholar batch backfill error: %s", exc)
                return (
                    None,
                    "Semantic Scholar abstract lookup could not complete. "
                    "Remaining missing abstracts fell back to Europe PMC.",
                )

            if resp.status_code in S2_RETRYABLE_STATUS_CODES:
                if attempt < self.s2_max_retries:
                    retry_after_raw: Any = None
                    resp_headers = getattr(resp, "headers", None)
                    if isinstance(resp_headers, Mapping):
                        retry_after_raw = resp_headers.get("Retry-After")
                        if retry_after_raw is None:
                            retry_after_raw = resp_headers.get("retry-after")
                    retry_after = _parse_retry_after(
                        retry_after_raw,
                        max_delay=S2_MAX_RETRY_DELAY_SECONDS,
                    )
                    delay = (
                        retry_after
                        if retry_after is not None
                        else min(
                            self.s2_retry_backoff_seconds * (2**attempt),
                            S2_MAX_RETRY_DELAY_SECONDS,
                        )
                    )
                    logger.warning(
                        "Semantic Scholar batch backfill returned HTTP %d (attempt %d/%d); retrying in %.2fs",
                        resp.status_code,
                        attempt + 1,
                        total_attempts,
                        delay,
                    )
                    if delay > 0:
                        time.sleep(delay)
                    continue
                if resp.status_code == 429:
                    return (
                        None,
                        f"Semantic Scholar abstract lookup was temporarily rate-limited (HTTP 429) after "
                        f"{total_attempts} {attempt_word}. Remaining missing abstracts fell back to Europe PMC.",
                    )
                return (
                    None,
                    f"Semantic Scholar abstract lookup was temporarily unavailable (HTTP {resp.status_code}) after "
                    f"{total_attempts} {attempt_word}. Remaining missing abstracts fell back to Europe PMC.",
                )

            if resp.status_code >= 400:
                return (
                    None,
                    f"Semantic Scholar abstract lookup failed (HTTP {resp.status_code}). "
                    f"Remaining missing abstracts fell back to Europe PMC.",
                )

            return (resp, None)

        return (
            None,
            f"Semantic Scholar abstract lookup failed after {total_attempts} {attempt_word}. "
            f"Remaining missing abstracts fell back to Europe PMC.",
        )

    def _fetch_semantic_scholar_abstracts_batch(
        self,
        dois: List[str],
        *,
        warnings: Optional[List[str]] = None,
    ) -> Dict[str, Dict[str, Optional[str]]]:
        """Batch-query Semantic Scholar `/paper/batch` for abstracts and OA PDF URLs."""
        if not dois:
            return {}

        recovered: Dict[str, Dict[str, Optional[str]]] = {}
        url = f"{SEMANTIC_SCHOLAR_BASE_URL}/paper/batch"
        params = {"fields": "abstract,openAccessPdf,externalIds"}

        for start in range(0, len(dois), S2_BATCH_MAX_SIZE):
            chunk = dois[start : start + S2_BATCH_MAX_SIZE]
            payload = {"ids": [f"DOI:{doi}" for doi in chunk]}
            resp, warn_msg = self._post_s2_batch_with_retry(
                url,
                params=params,
                payload=payload,
                timeout=min(self.timeout, 15),
            )
            if resp is None:
                if warn_msg:
                    logger.warning(warn_msg)
                    if warnings is not None and warn_msg not in warnings:
                        warnings.append(warn_msg)
                break
            try:
                resp.raise_for_status()
                items = resp.json()
            except Exception as exc:
                logger.warning("Semantic Scholar batch backfill response error: %s", exc)
                err_msg = (
                    "Semantic Scholar abstract lookup returned an unreadable response. "
                    "Remaining missing abstracts fell back to Europe PMC."
                )
                if warnings is not None and err_msg not in warnings:
                    warnings.append(err_msg)
                break

            if not isinstance(items, list):
                continue

            for req_doi, item in zip(chunk, items):
                if not isinstance(item, dict):
                    continue
                ext_ids = item.get("externalIds") or {}
                item_doi = normalize_doi(ext_ids.get("DOI")) if isinstance(ext_ids, dict) else None
                req_key = normalize_doi(req_doi)
                if not req_key and not item_doi:
                    continue
                clean_abs = clean_abstract_text(item.get("abstract"))
                oa_pdf = item.get("openAccessPdf") or {}
                pdf_url = _valid_http_url(oa_pdf.get("url")) if isinstance(oa_pdf, dict) else None
                if clean_abs or pdf_url:
                    entry = {
                        "abstract": clean_abs,
                        "open_access_pdf_url": pdf_url,
                    }
                    if req_key:
                        recovered[req_key] = entry
                    if item_doi and item_doi != req_key:
                        recovered[item_doi] = entry

        return recovered

    def _fetch_europepmc_abstracts_batch(
        self,
        dois: List[str],
        *,
        batch_size: Optional[int] = None,
    ) -> Dict[str, str]:
        """Batch-query Europe PMC REST `/search` using OR-joined DOI clauses."""
        clean_dois = list(dict.fromkeys(d for raw in dois if (d := normalize_doi(raw))))
        if not clean_dois:
            return {}

        eff_batch = self.epmc_batch_size if batch_size is None else max(1, int(batch_size))
        headers = {
            "User-Agent": self._openalex_headers()["User-Agent"],
            "Accept": "application/json",
        }
        recovered: Dict[str, str] = {}

        for start in range(0, len(clean_dois), eff_batch):
            chunk = clean_dois[start : start + eff_batch]
            query = f'DOI:"{chunk[0]}"' if len(chunk) == 1 else " OR ".join(f'DOI:"{d}"' for d in chunk)
            params: Dict[str, Any] = {
                "query": query,
                "resultType": "core",
                "format": "json",
            }
            if len(chunk) > 1:
                params["pageSize"] = max(len(chunk) * 2, 25)

            try:
                resp = self.session.get(
                    EUROPEPMC_SEARCH_URL,
                    params=params,
                    headers=headers,
                    timeout=min(self.timeout, 10),
                )
                if resp.status_code == 429 or resp.status_code >= 500:
                    logger.warning(
                        "Europe PMC batch lookup stopped on HTTP %d; skipping remaining batches.",
                        resp.status_code,
                    )
                    break
                if resp.status_code != 200:
                    continue
                data = resp.json()
            except Exception as exc:
                logger.warning("Europe PMC batch lookup failed: %s; stopping remaining batches.", exc)
                break

            if not isinstance(data, dict):
                continue
            results = (data.get("resultList") or {}).get("result") or []
            if not isinstance(results, list):
                continue

            for item in results:
                if not isinstance(item, dict):
                    continue
                cleaned = clean_abstract_text(item.get("abstractText"))
                if not cleaned:
                    continue
                item_doi = normalize_doi(item.get("doi"))
                if item_doi:
                    prev = recovered.get(item_doi)
                    if prev is None or len(cleaned) > len(prev):
                        recovered[item_doi] = cleaned
                elif len(chunk) == 1 and chunk[0] not in recovered:
                    recovered[chunk[0]] = cleaned

        return recovered

    def _fetch_europepmc_abstract(self, doi: str) -> Optional[str]:
        """Recover an abstract for a single DOI via the Europe PMC REST API."""
        clean_doi = normalize_doi(doi)
        if not clean_doi:
            return None
        recovered = self._fetch_europepmc_abstracts_batch([clean_doi], batch_size=1)
        return recovered.get(clean_doi)

    # -------------------------------------------------------------------------
    # Backup Keyword Search Providers (Semantic Scholar 2nd-Tier & Europe PMC 3rd-Tier)
    # -------------------------------------------------------------------------

    def _get_s2_search_with_retry(
        self,
        url: str,
        *,
        params: Dict[str, Any],
        timeout: int,
    ) -> Tuple[Optional[requests.Response], Optional[str]]:
        """
        Issue a GET request to Semantic Scholar `/paper/search` with bounded short
        retries and `Retry-After` handling on HTTP 429/5xx, timeouts, and connection errors.
        """
        headers = self._s2_headers()
        max_retries = min(self.s2_max_retries, S2_SEARCH_FALLBACK_MAX_RETRIES)
        backoff_base = min(
            self.s2_retry_backoff_seconds,
            S2_SEARCH_FALLBACK_RETRY_BACKOFF_SECONDS,
        )
        total_attempts = max_retries + 1
        attempt_word = "attempt" if total_attempts == 1 else "attempts"

        for attempt in range(total_attempts):
            try:
                resp = self.session.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=timeout,
                )
            except (requests.Timeout, requests.ConnectionError) as exc:
                if attempt < max_retries:
                    delay = min(backoff_base * (2**attempt), S2_MAX_RETRY_DELAY_SECONDS)
                    logger.warning(
                        "Semantic Scholar fallback search timed out/disconnected (attempt %d/%d): %s; retrying in %.2fs",
                        attempt + 1,
                        total_attempts,
                        exc,
                        delay,
                    )
                    if delay > 0:
                        time.sleep(delay)
                    continue
                return (
                    None,
                    f"Semantic Scholar backup search timed out or could not connect after "
                    f"{total_attempts} {attempt_word}.",
                )
            except requests.HTTPError as exc:
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                logger.warning("Semantic Scholar fallback search HTTP error: %s", exc)
                if status_code is not None:
                    return (
                        None,
                        f"Semantic Scholar backup search failed (HTTP {status_code}).",
                    )
                return (
                    None,
                    "Semantic Scholar backup search could not complete due to an HTTP error.",
                )
            except Exception as exc:
                logger.warning("Semantic Scholar fallback search error: %s", exc)
                return (
                    None,
                    "Semantic Scholar backup search could not complete due to an unexpected error.",
                )

            if resp.status_code == 429 or 500 <= resp.status_code < 600:
                if attempt < max_retries:
                    retry_after_raw: Any = None
                    resp_headers = getattr(resp, "headers", None)
                    if isinstance(resp_headers, Mapping):
                        retry_after_raw = resp_headers.get("Retry-After")
                        if retry_after_raw is None:
                            retry_after_raw = resp_headers.get("retry-after")
                    retry_after = _parse_retry_after(
                        retry_after_raw,
                        max_delay=S2_MAX_RETRY_DELAY_SECONDS,
                    )
                    delay = (
                        retry_after
                        if retry_after is not None
                        else min(backoff_base * (2**attempt), S2_MAX_RETRY_DELAY_SECONDS)
                    )
                    logger.warning(
                        "Semantic Scholar fallback search returned HTTP %d (attempt %d/%d); retrying in %.2fs",
                        resp.status_code,
                        attempt + 1,
                        total_attempts,
                        delay,
                    )
                    if delay > 0:
                        time.sleep(delay)
                    continue
                if resp.status_code == 429:
                    return (
                        None,
                        f"Semantic Scholar backup search was temporarily rate-limited (HTTP 429) after "
                        f"{total_attempts} {attempt_word}.",
                    )
                return (
                    None,
                    f"Semantic Scholar backup search was temporarily unavailable (HTTP {resp.status_code}) after "
                    f"{total_attempts} {attempt_word}.",
                )

            if resp.status_code >= 400:
                return (
                    None,
                    f"Semantic Scholar backup search failed (HTTP {resp.status_code}).",
                )

            return (resp, None)

        return (
            None,
            f"Semantic Scholar backup search failed after {total_attempts} {attempt_word}.",
        )

    def _search_semantic_scholar_fallback(
        self,
        *,
        keywords: str,
        limit: int,
        year_from: Optional[int],
        year_to: Optional[int],
        journals: List[str],
        sort: str,
        deduplicate: bool,
        require_abstract: bool = False,
        warnings: Optional[List[str]] = None,
    ) -> Tuple[List[PaperRecord], int, int]:
        effective_limit = max(1, min(int(limit), 100))
        url = f"{SEMANTIC_SCHOLAR_BASE_URL}/paper/search"
        params: Dict[str, Any] = {
            "query": keywords,
            "limit": effective_limit,
            "fields": "paperId,title,abstract,authors,year,venue,externalIds,openAccessPdf,citationCount,url",
        }
        if year_from is not None and year_to is not None:
            params["year"] = f"{year_from}-{year_to}"
        elif year_from is not None:
            params["year"] = f"{year_from}-"
        elif year_to is not None:
            params["year"] = f"-{year_to}"

        if sort == "date":
            params["sort"] = "publicationDate:desc"
        elif sort == "citations":
            params["sort"] = "citationCount:desc"

        resp, warn_msg = self._get_s2_search_with_retry(
            url,
            params=params,
            timeout=min(self.timeout, 15),
        )
        if resp is None:
            if warn_msg:
                logger.warning(warn_msg)
                if warnings is not None and warn_msg not in warnings:
                    warnings.append(warn_msg)
            return ([], 0, 0)

        try:
            resp.raise_for_status()
            payload = resp.json()
        except Exception as exc:
            logger.warning("Semantic Scholar fallback search response error: %s", exc)
            err_msg = "Semantic Scholar backup search returned an unreadable response."
            if warnings is not None and err_msg not in warnings:
                warnings.append(err_msg)
            return ([], 0, 0)

        if not isinstance(payload, dict):
            err_msg = "Semantic Scholar backup search returned an unreadable response."
            if warnings is not None and err_msg not in warnings:
                warnings.append(err_msg)
            return ([], 0, 0)

        items = payload.get("data")
        try:
            total = int(payload.get("total") or 0)
        except (TypeError, ValueError):
            total = 0
        parsed: List[PaperRecord] = []

        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                paper_id = item.get("paperId")
                title = clean_title_text(item.get("title"))
                if not paper_id or not title:
                    continue
                authors = [
                    a["name"].strip()
                    for a in (item.get("authors") or [])
                    if isinstance(a, dict) and isinstance(a.get("name"), str) and a["name"].strip()
                ]
                ext_ids = item.get("externalIds") or {}
                doi = normalize_doi(ext_ids.get("DOI")) if isinstance(ext_ids, dict) else None
                oa_pdf = item.get("openAccessPdf") or {}
                pdf_url = _valid_http_url(oa_pdf.get("url")) if isinstance(oa_pdf, dict) else None

                try:
                    paper = PaperRecord(
                        paper_id=str(paper_id),
                        title=title,
                        authors=authors,
                        last_author_pi=authors[-1] if authors else None,
                        year=item.get("year"),
                        venue=item.get("venue"),
                        doi=doi,
                        abstract=clean_abstract_text(item.get("abstract")),
                        citation_count=item.get("citationCount") or 0,
                        open_access_pdf_url=pdf_url,
                        landing_page_url=_valid_http_url(item.get("url")) or (f"https://doi.org/{doi}" if doi else None),
                        source_api="semantic_scholar",
                    )
                except ValidationError as exc:
                    logger.warning(
                        "Skipping malformed Semantic Scholar work %r (title=%r): %s",
                        paper_id,
                        title[:80],
                        exc,
                    )
                    continue
                parsed.append(paper)

        if journals:
            parsed = [p for p in parsed if _venue_matches_any_journal(p.venue, journals)]

        if require_abstract:
            parsed = [p for p in parsed if bool((p.abstract or "").strip())]

        kept: List[PaperRecord] = []
        duplicates_skipped = 0
        for paper in parsed:
            if len(kept) >= effective_limit:
                break
            if deduplicate:
                if self.deduplicator.is_duplicate(paper):
                    duplicates_skipped += 1
                    continue
                self.deduplicator.register(paper)
            kept.append(paper)

        return (kept, total or len(kept), duplicates_skipped)

    def _get_epmc_search_with_retry(
        self,
        url: str,
        *,
        params: Dict[str, Any],
        timeout: int,
    ) -> Tuple[Optional[requests.Response], Optional[str]]:
        """
        Issue a GET request to Europe PMC `/search` with 1 bounded retry on
        timeouts, connection errors, and HTTP 429/5xx responses.
        """
        headers = {
            "User-Agent": self._openalex_headers()["User-Agent"],
            "Accept": "application/json",
        }
        max_retries = EPMC_SEARCH_FALLBACK_MAX_RETRIES
        total_attempts = max_retries + 1
        attempt_word = "attempt" if total_attempts == 1 else "attempts"

        for attempt in range(total_attempts):
            try:
                resp = self.session.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=timeout,
                )
            except (requests.Timeout, requests.ConnectionError) as exc:
                if attempt < max_retries:
                    delay = min(
                        EPMC_SEARCH_FALLBACK_RETRY_BACKOFF_SECONDS * (2**attempt),
                        EPMC_SEARCH_FALLBACK_MAX_RETRY_DELAY_SECONDS,
                    )
                    logger.warning(
                        "Europe PMC fallback search timed out/disconnected (attempt %d/%d): %s; retrying in %.2fs",
                        attempt + 1,
                        total_attempts,
                        exc,
                        delay,
                    )
                    if delay > 0:
                        time.sleep(delay)
                    continue
                return (
                    None,
                    f"Europe PMC backup search timed out or could not connect after "
                    f"{total_attempts} {attempt_word}.",
                )
            except requests.HTTPError as exc:
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                logger.warning("Europe PMC fallback search HTTP error: %s", exc)
                if status_code is not None:
                    return (None, f"Europe PMC backup search failed (HTTP {status_code}).")
                return (
                    None,
                    "Europe PMC backup search could not complete due to an HTTP error.",
                )
            except Exception as exc:
                logger.warning("Europe PMC fallback search error: %s", exc)
                return (
                    None,
                    "Europe PMC backup search could not complete due to an unexpected error.",
                )

            if resp.status_code == 429 or 500 <= resp.status_code < 600:
                if attempt < max_retries:
                    retry_after_raw: Any = None
                    resp_headers = getattr(resp, "headers", None)
                    if isinstance(resp_headers, Mapping):
                        retry_after_raw = resp_headers.get("Retry-After")
                        if retry_after_raw is None:
                            retry_after_raw = resp_headers.get("retry-after")
                    retry_after = _parse_retry_after(
                        retry_after_raw,
                        max_delay=EPMC_SEARCH_FALLBACK_MAX_RETRY_DELAY_SECONDS,
                    )
                    delay = (
                        retry_after
                        if retry_after is not None
                        else min(
                            EPMC_SEARCH_FALLBACK_RETRY_BACKOFF_SECONDS * (2**attempt),
                            EPMC_SEARCH_FALLBACK_MAX_RETRY_DELAY_SECONDS,
                        )
                    )
                    logger.warning(
                        "Europe PMC fallback search returned HTTP %d (attempt %d/%d); retrying in %.2fs",
                        resp.status_code,
                        attempt + 1,
                        total_attempts,
                        delay,
                    )
                    if delay > 0:
                        time.sleep(delay)
                    continue
                if resp.status_code == 429:
                    return (
                        None,
                        f"Europe PMC backup search was temporarily rate-limited (HTTP 429) after "
                        f"{total_attempts} {attempt_word}.",
                    )
                return (
                    None,
                    f"Europe PMC backup search was temporarily unavailable (HTTP {resp.status_code}) after "
                    f"{total_attempts} {attempt_word}.",
                )

            if resp.status_code >= 400:
                return (
                    None,
                    f"Europe PMC backup search failed (HTTP {resp.status_code}).",
                )

            return (resp, None)

        return (
            None,
            f"Europe PMC backup search failed after {total_attempts} {attempt_word}.",
        )

    def _search_europepmc_fallback(
        self,
        *,
        keywords: str,
        limit: int,
        year_from: Optional[int],
        year_to: Optional[int],
        journals: List[str],
        sort: str,
        deduplicate: bool,
        require_abstract: bool = False,
        warnings: Optional[List[str]] = None,
    ) -> Tuple[List[PaperRecord], int, int]:
        """
        Keyless 3rd-tier keyword-search backup via Europe PMC REST `/search`
        (bounded to 100 results / 2 pages max to keep UI wait times reasonable).
        """
        effective_limit = max(1, min(int(limit), EPMC_SEARCH_FALLBACK_MAX_RESULTS))
        query = build_europepmc_query(keywords, year_from=year_from, year_to=year_to)
        epmc_sort = _EUROPEPMC_SORT_MAP.get(sort)
        page_size = (
            EPMC_SEARCH_FALLBACK_MAX_RESULTS
            if (journals or require_abstract)
            else effective_limit
        )

        collected: List[PaperRecord] = []
        total_hits = 0
        duplicates_skipped = 0
        cursor_mark = "*"

        for _page_idx in range(EPMC_SEARCH_FALLBACK_MAX_PAGES):
            if len(collected) >= effective_limit:
                break

            params: Dict[str, Any] = {
                "query": query,
                "resultType": "core",
                "format": "json",
                "pageSize": page_size,
                "cursorMark": cursor_mark,
            }
            if epmc_sort:
                params["sort"] = epmc_sort

            resp, warn_msg = self._get_epmc_search_with_retry(
                EUROPEPMC_SEARCH_URL,
                params=params,
                timeout=min(self.timeout, 15),
            )
            if resp is None:
                if warn_msg:
                    logger.warning(warn_msg)
                    if not collected and warnings is not None and warn_msg not in warnings:
                        warnings.append(warn_msg)
                break

            try:
                resp.raise_for_status()
                payload = resp.json()
            except Exception as exc:
                logger.warning("Europe PMC fallback search response error: %s", exc)
                err_msg = "Europe PMC backup search returned an unreadable response."
                if not collected and warnings is not None and err_msg not in warnings:
                    warnings.append(err_msg)
                break

            if not isinstance(payload, dict):
                err_msg = "Europe PMC backup search returned an unreadable response."
                if not collected and warnings is not None and err_msg not in warnings:
                    warnings.append(err_msg)
                break

            try:
                hit_count = int(payload.get("hitCount") or 0)
            except (TypeError, ValueError):
                hit_count = 0
            total_hits = max(total_hits, hit_count)

            result_list = payload.get("resultList")
            raw_items = result_list.get("result") if isinstance(result_list, dict) else []
            if not isinstance(raw_items, list) or not raw_items:
                break

            parsed_page: List[PaperRecord] = []
            for item in raw_items:
                paper = parse_europepmc_work(item)
                if paper is not None:
                    parsed_page.append(paper)

            if journals:
                parsed_page = [p for p in parsed_page if _venue_matches_any_journal(p.venue, journals)]

            if require_abstract:
                parsed_page = [p for p in parsed_page if bool((p.abstract or "").strip())]

            for paper in parsed_page:
                if len(collected) >= effective_limit:
                    break
                if deduplicate:
                    if self.deduplicator.is_duplicate(paper):
                        duplicates_skipped += 1
                        continue
                    self.deduplicator.register(paper)
                collected.append(paper)

            next_cursor = payload.get("nextCursorMark")
            if (
                not isinstance(next_cursor, str)
                or not next_cursor.strip()
                or next_cursor == cursor_mark
                or len(raw_items) < page_size
            ):
                break
            cursor_mark = next_cursor

        return (collected, total_hits or len(collected), duplicates_skipped)


LiteratureSearchClient = FrontierSearchClient
