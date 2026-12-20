"""
Tab 1 UI: Frontier Literature & Global Lab Radar (Tier 1 High-Throughput Abstract Triage).

Provides:
- Phase A: OpenAlex primary search (Keywords + optional Journal Filter w/ Top-Journal helper +
  optional Year Range + sort order + S2/Europe PMC abstract backfill) rendering the Global
  University/PI/Country/Velocity Radar immediately at 0 LLM cost.
- Phase B: Controlled chunked `st.rerun()` Auto-Sweep engine with configurable batch size
  (5 / 10 / 15), optional Max LLM Request budget, Pause / Stop controls, and JSON Checkpoint
  Save & Resume.
- Zero-clutter compact triaged literature cards & interactive table editor with synchronized
  Shortlist toggles passed forward to Tabs 2–4.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Literal, Optional, Sequence, Set, Tuple, Union

import pandas as pd
import streamlit as st

from chem_format import format_chem_text
from localization import SUPPORTED_LANGUAGES, get_text
from models import (
    LiteratureScoutEntry,
    PaperRecord,
    SearchQueryConfig,
    SweepCheckpoint,
    SweepStatus,
    TechTrack,
    coerce_str_list,
    normalize_doi,
)
from scouting.domain_config import (
    ALLOWED_BATCH_SIZES,
    DEFAULT_BATCH_SIZE,
    DEFAULT_MIN_ABSTRACT_CHARS,
    DEFAULT_TIER1_MODEL,
)
from scouting.extractor import (
    Tier1AbstractExtractor,
    get_pending_papers,
    init_sweep_checkpoint,
    load_checkpoint_json,
    redact_api_keys,
    reset_fallback_papers_for_retry,
    resume_checkpoint,
    save_checkpoint_json,
    score_remaining_with_offline_rules,
)
from scouting.search import TOP_BATTERY_JOURNALS, FrontierSearchClient
from ui.widgets import (
    escape_badge_text,
    escape_markdown_text,
    format_markdown_blockquote,
    lang_segmented_control,
    lang_selectbox,
    persistent_expander,
    render_table_double_click_hint,
)

# =============================================================================
# Constants & Pure Analytics / State Helpers (Unit-Testable Without Streamlit)
# =============================================================================

SWEEP_LIMIT_PRESETS: Tuple[Tuple[str, Optional[int]], ...] = (
    ("50", 50),
    ("200", 200),
    ("500", 500),
    ("1000", 1000),
    ("custom", None),
    ("until_quota", 2000),
)

CARDS_PER_PAGE: int = 10
DEFAULT_UI_CHUNK_BATCHES: int = 2
SHORTLIST_TOAST_FLASH_KEY: str = "_t1_shortlist_toast_msg"
SEARCH_FLASH_KEY: str = "_t1_search_flash"
APPEND_FLASH_KEY: str = "_t1_append_flash"
SHORTLIST_TOAST_ICON: str = ":material/bookmark_added:"
SHORTLIST_TOP5_DONE_ICON: str = ":material/check_circle:"
GOOGLE_AI_STUDIO_KEY_URL: str = "https://aistudio.google.com/apikey"

SEARCH_SOURCE_DISPLAY_NAMES: Dict[str, str] = {
    "openalex": "OpenAlex",
    "semantic_scholar": "Semantic Scholar",
    "europe_pmc": "Europe PMC",
}

AppendAvailabilityStatus = Literal[
    "ready",
    "query_mismatch",
    "exhausted",
    "keyless_cap_10000",
    "fallback_limit",
    "legacy_no_pagination",
]

APPEND_MISMATCH_FIELD_LABEL_KEYS: Dict[str, str] = {
    "keywords": "tab1_keywords_label",
    "journal_filter": "tab1_append_field_journals",
    "year_range": "tab1_append_field_years",
    "sort": "tab1_sort_label",
    "require_abstract": "tab1_require_abstract_toggle",
}

RSC_DOI_PREFIX: str = "10.1039/"
RSC_PARTIAL_ABSTRACT_MIN_CHARS: int = 400
DEFAULT_PARTIAL_ABSTRACT_MIN_CHARS: int = 250

RSC_JOURNAL_NAMES: FrozenSet[str] = frozenset(
    {
        "energy and environmental science",
        "energy environ sci",
        "journal of materials chemistry",
        "journal of materials chemistry a",
        "journal of materials chemistry b",
        "journal of materials chemistry c",
        "j mater chem",
        "j mater chem a",
        "j mater chem b",
        "j mater chem c",
        "chemical science",
        "chem sci",
        "chemical communications",
        "chem commun",
        "chemical society reviews",
        "chem soc rev",
        "ees batteries",
        "energy advances",
        "energy adv",
        "ees catalysis",
        "ees solar",
        "materials horizons",
        "mater horiz",
        "materials advances",
        "mater adv",
        "materials chemistry frontiers",
        "mater chem front",
        "inorganic chemistry frontiers",
        "inorg chem front",
        "organic chemistry frontiers",
        "org chem front",
        "nanoscale",
        "nanoscale advances",
        "nanoscale adv",
        "nanoscale horizons",
        "nanoscale horiz",
        "physical chemistry chemical physics",
        "phys chem chem phys",
        "pccp",
        "rsc advances",
        "rsc adv",
        "dalton transactions",
        "dalton trans",
        "sustainable energy and fuels",
        "sustainable energy fuels",
        "green chemistry",
        "green chem",
        "faraday discussions",
        "faraday discuss",
        "catalysis science and technology",
        "catal sci technol",
        "new journal of chemistry",
        "new j chem",
        "polymer chemistry",
        "polym chem",
        "soft matter",
        "industrial chemistry and materials",
        "ind chem mater",
        "digital discovery",
        "environmental science nano",
        "environ sci nano",
        "journal of analytical atomic spectrometry",
        "j anal at spectrom",
    }
)

_RSC_JOURNAL_PREFIXES: Tuple[str, ...] = (
    "rsc ",
    "ees ",
    "journal of materials chemistry",
    "j mater chem",
    "physical chemistry chemical physics",
    "energy and environmental science",
    "sustainable energy and fuels",
)

_VENUE_PUNCT_RE = re.compile(r"[^a-z0-9\s]+")
_PARTIAL_TRAILING_ELLIPSIS_RE = re.compile(
    r"(?:\[\s*(?:\.{3}|…)\s*\]|\.{3}|…)[\s\"'”’»›\)\]\}\.]*$"
)
_PARTIAL_TRAILING_CTA_RE = re.compile(
    r"\b(?:read\s+more|view\s+full\s+abstract)[\s\.\!\?,;:\-\u2013\u2014\u2026\)\]\}\"'»›>→]*$",
    re.IGNORECASE,
)
_TRAILING_GRAPHICAL_ABSTRACT_RE = re.compile(
    r"(?:(?<=[.!?\"'\)\]\n])\s*(?:[\(\[\-–—:]\s*)?graphical\s+abstract[\s\.\:\)\]]*"
    r"|\s+[\(\[]\s*graphical\s+abstract\s*[\)\]][\s\.\:]*$"
    r"|\s+graphical\s+abstract[\s\:\)\]]*)$",
    re.IGNORECASE,
)
_SENTENCE_END_RE = re.compile(r"[.!?。！？][\"'”’»›\)\]\}]*$")

AbstractStatus = Literal["ok", "missing", "partial"]


@dataclass(frozen=True)
class AbstractQualityInfo:
    """Classification of a paper's abstract completeness and publisher context."""

    status: AbstractStatus
    is_rsc: bool
    char_count: int
    reason: Optional[str] = None


@dataclass(frozen=True)
class RadarMetrics:
    """Zero-LLM-cost global research intelligence tables derived from OpenAlex metadata."""

    institutions_df: pd.DataFrame
    pis_df: pd.DataFrame
    countries_df: pd.DataFrame
    velocity_df: pd.DataFrame
    unique_institutions: int
    unique_pis: int
    unique_countries: int
    with_abstract_count: int
    triaged_count: int
    shortlisted_count: int
    shortlisted_oa_count: int


@dataclass(frozen=True)
class AppendBarState:
    """Computed Step 1 continuation / append eligibility and status context."""

    status: AppendAvailabilityStatus
    can_append: bool
    loaded_count: int
    total_available: int
    source_api: str
    mismatched_fields: Tuple[str, ...] = ()
    next_cursor: Optional[str] = None
    next_page: Optional[int] = None
    pagination_per_page: Optional[int] = None


def _normalize_journal_filter_set(
    journals: Union[str, Sequence[str], None],
) -> FrozenSet[str]:
    """Normalize a journal filter string or sequence into a case- and whitespace-insensitive set."""
    if journals is None:
        return frozenset()
    items = coerce_str_list(journals)
    return frozenset(" ".join(item.strip().lower().split()) for item in items if item.strip())


def get_append_query_mismatches(
    active_query: Optional[SearchQueryConfig],
    *,
    keywords: str,
    journal_filter: Union[str, Sequence[str], None] = (),
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    all_years: bool = False,
    sort: str = "relevance",
    require_abstract: bool = False,
) -> List[str]:
    """
    Return the ordered list of search filter field keys that differ between
    `active_query` and the current Step 1 UI inputs.

    Compares `keywords` (trimmed/case-insensitive), `journal_filter` (normalized set),
    `year_from`/`year_to` (respecting `all_years`), `sort`, and `require_abstract`.
    Changing batch size (`max_papers`) or abstract backfill remains compatible.
    """
    if active_query is None:
        return ["keywords"]

    mismatches: List[str] = []

    active_kw = " ".join((active_query.keywords or "").strip().lower().split())
    curr_kw = " ".join((keywords or "").strip().lower().split())
    if active_kw != curr_kw:
        mismatches.append("keywords")

    if _normalize_journal_filter_set(active_query.journal_filter) != _normalize_journal_filter_set(
        journal_filter
    ):
        mismatches.append("journal_filter")

    eff_year_from = None if all_years else (int(year_from) if year_from is not None else None)
    eff_year_to = None if all_years else (int(year_to) if year_to is not None else None)
    if (active_query.year_from, active_query.year_to) != (eff_year_from, eff_year_to):
        mismatches.append("year_range")

    active_sort = (active_query.sort or "relevance").strip().lower()
    curr_sort = (sort or "relevance").strip().lower()
    if active_sort != curr_sort:
        mismatches.append("sort")

    if bool(active_query.require_abstract) != bool(require_abstract):
        mismatches.append("require_abstract")

    return mismatches


def queries_match_for_append(
    active_query: Optional[SearchQueryConfig],
    *,
    keywords: str,
    journal_filter: Union[str, Sequence[str], None] = (),
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    all_years: bool = False,
    sort: str = "relevance",
    require_abstract: bool = False,
) -> bool:
    """Return True when Step 1 search inputs match `active_query` for Load More & Append."""
    if active_query is None:
        return False
    return not get_append_query_mismatches(
        active_query,
        keywords=keywords,
        journal_filter=journal_filter,
        year_from=year_from,
        year_to=year_to,
        all_years=all_years,
        sort=sort,
        require_abstract=require_abstract,
    )


def format_append_mismatch_fields(fields: Sequence[str], lang: str = "en") -> str:
    """Format changed Step 1 query field keys into a localized comma/enumeration list."""
    labels = [
        get_text(APPEND_MISMATCH_FIELD_LABEL_KEYS[f], lang)
        for f in fields
        if f in APPEND_MISMATCH_FIELD_LABEL_KEYS
    ]
    return get_text("tab1_append_field_sep", lang).join(labels)


def evaluate_append_state(
    checkpoint: SweepCheckpoint,
    entries: Sequence[LiteratureScoutEntry],
    *,
    keywords: str,
    journal_filter: Union[str, Sequence[str], None] = (),
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    all_years: bool = False,
    sort: str = "relevance",
    require_abstract: bool = False,
    search_meta: Optional[Dict[str, Any]] = None,
) -> AppendBarState:
    """Evaluate continuation eligibility and status messaging for an active search checkpoint."""
    loaded_count = len(entries)
    source_api = (checkpoint.source_api or "openalex").strip().lower() or "openalex"
    meta_total = int((search_meta or {}).get("total_available") or 0)
    total_available = max(int(checkpoint.total_available or 0), meta_total)

    next_cursor = (checkpoint.next_cursor or "").strip() or None
    next_page = checkpoint.next_page
    pagination_per_page = checkpoint.pagination_per_page
    exhausted_reason = (checkpoint.pagination_exhausted_reason or "").strip().lower() or None

    mismatched = tuple(
        get_append_query_mismatches(
            checkpoint.query,
            keywords=keywords,
            journal_filter=journal_filter,
            year_from=year_from,
            year_to=year_to,
            all_years=all_years,
            sort=sort,
            require_abstract=require_abstract,
        )
    )

    if source_api != "openalex" or exhausted_reason == "fallback_limit":
        return AppendBarState(
            status="fallback_limit",
            can_append=False,
            loaded_count=loaded_count,
            total_available=total_available,
            source_api=source_api,
            mismatched_fields=mismatched,
            next_cursor=None,
            next_page=None,
            pagination_per_page=None,
        )

    if exhausted_reason == "keyless_cap_10000":
        return AppendBarState(
            status="keyless_cap_10000",
            can_append=False,
            loaded_count=loaded_count,
            total_available=total_available,
            source_api=source_api,
            mismatched_fields=mismatched,
            next_cursor=None,
            next_page=None,
            pagination_per_page=pagination_per_page,
        )

    if exhausted_reason == "exhausted" or (
        checkpoint.has_more_results is False and next_cursor is None and next_page is None
    ):
        return AppendBarState(
            status="exhausted",
            can_append=False,
            loaded_count=loaded_count,
            total_available=total_available,
            source_api=source_api,
            mismatched_fields=mismatched,
            next_cursor=None,
            next_page=None,
            pagination_per_page=pagination_per_page,
        )

    if next_cursor is None and next_page is None:
        return AppendBarState(
            status="legacy_no_pagination",
            can_append=False,
            loaded_count=loaded_count,
            total_available=total_available,
            source_api=source_api,
            mismatched_fields=mismatched,
            next_cursor=None,
            next_page=None,
            pagination_per_page=pagination_per_page,
        )

    if mismatched:
        return AppendBarState(
            status="query_mismatch",
            can_append=False,
            loaded_count=loaded_count,
            total_available=total_available,
            source_api=source_api,
            mismatched_fields=mismatched,
            next_cursor=next_cursor,
            next_page=next_page,
            pagination_per_page=pagination_per_page,
        )

    return AppendBarState(
        status="ready",
        can_append=True,
        loaded_count=loaded_count,
        total_available=total_available,
        source_api=source_api,
        mismatched_fields=(),
        next_cursor=next_cursor,
        next_page=next_page,
        pagination_per_page=pagination_per_page,
    )


def has_usable_abstract(text: Optional[str], min_chars: int = DEFAULT_MIN_ABSTRACT_CHARS) -> bool:
    """Return True when an abstract has enough text for Tier 1 triage."""
    return bool(text and len(text.strip()) >= min_chars)


def _normalize_venue_name(venue: Optional[str]) -> str:
    """Normalize a journal name for case- and punctuation-insensitive publisher checks."""
    if not venue:
        return ""
    text = str(venue).strip().lower()
    text = text.replace("&amp;", " and ").replace("&", " and ")
    text = _VENUE_PUNCT_RE.sub(" ", text)
    return " ".join(text.split())


def is_rsc_journal(*, doi: Optional[str] = None, venue: Optional[str] = None) -> bool:
    """Return True when a paper belongs to a Royal Society of Chemistry (RSC) journal."""
    doi_norm = normalize_doi(doi)
    if doi_norm and doi_norm.startswith(RSC_DOI_PREFIX):
        return True
    venue_norm = _normalize_venue_name(venue)
    if not venue_norm:
        return False
    if venue_norm in RSC_JOURNAL_NAMES:
        return True
    if "royal society of chemistry" in venue_norm:
        return True
    return any(venue_norm.startswith(prefix) for prefix in _RSC_JOURNAL_PREFIXES)


def _strip_trailing_graphical_abstract(text: str) -> str:
    """Remove trailing standalone 'Graphical abstract' labels while preserving normal prose."""
    return _TRAILING_GRAPHICAL_ABSTRACT_RE.sub("", text).rstrip()


def classify_abstract_quality(
    abstract: Optional[str],
    *,
    doi: Optional[str] = None,
    venue: Optional[str] = None,
    min_chars: int = DEFAULT_MIN_ABSTRACT_CHARS,
) -> AbstractQualityInfo:
    """
    Classify an abstract as `"ok"`, `"missing"`, or `"partial"` and flag RSC journals.

    Rules:
    - Missing: blank or under `min_chars` (default 20).
    - Partial (for non-missing abstracts matching any rule):
      1. Ends with `...`, `…`, `[...]`, or `"Read more"` / `"View full abstract"`.
      2. Mid-sentence cutoff missing sentence-ending punctuation (ignoring trailing
         `"Graphical abstract"` labels).
      3. Under 400 characters for Royal Society of Chemistry journals.
      4. Under 250 characters for other publishers.
    """
    is_rsc = is_rsc_journal(doi=doi, venue=venue)
    cleaned = (abstract or "").strip()
    char_count = len(cleaned)

    if char_count < min_chars:
        return AbstractQualityInfo(
            status="missing",
            is_rsc=is_rsc,
            char_count=char_count,
            reason="missing",
        )

    body = _strip_trailing_graphical_abstract(cleaned)

    if (
        _PARTIAL_TRAILING_ELLIPSIS_RE.search(cleaned)
        or _PARTIAL_TRAILING_CTA_RE.search(cleaned)
        or (body and _PARTIAL_TRAILING_ELLIPSIS_RE.search(body))
        or (body and _PARTIAL_TRAILING_CTA_RE.search(body))
    ):
        return AbstractQualityInfo(
            status="partial",
            is_rsc=is_rsc,
            char_count=char_count,
            reason="truncation_marker",
        )

    if not body or not _SENTENCE_END_RE.search(body):
        return AbstractQualityInfo(
            status="partial",
            is_rsc=is_rsc,
            char_count=char_count,
            reason="mid_sentence_cutoff",
        )

    content_len = len(body)
    if is_rsc and content_len < RSC_PARTIAL_ABSTRACT_MIN_CHARS:
        return AbstractQualityInfo(
            status="partial",
            is_rsc=True,
            char_count=char_count,
            reason="short_rsc",
        )

    if not is_rsc and content_len < DEFAULT_PARTIAL_ABSTRACT_MIN_CHARS:
        return AbstractQualityInfo(
            status="partial",
            is_rsc=False,
            char_count=char_count,
            reason="short_abstract",
        )

    return AbstractQualityInfo(
        status="ok",
        is_rsc=is_rsc,
        char_count=char_count,
        reason=None,
    )


def classify_paper_abstract(
    paper: PaperRecord,
    *,
    min_chars: int = DEFAULT_MIN_ABSTRACT_CHARS,
) -> AbstractQualityInfo:
    """Classify a `PaperRecord`'s abstract completeness and RSC journal status."""
    return classify_abstract_quality(
        paper.abstract,
        doi=paper.doi,
        venue=paper.venue,
        min_chars=min_chars,
    )


def has_publisher_doi_link(paper: PaperRecord) -> bool:
    """Return True when the paper has a Publisher landing URL or DOI link."""
    return bool(
        (paper.landing_page_url and paper.landing_page_url.strip())
        or (paper.doi and paper.doi.strip())
    )


def summarize_abstract_quality(
    entries: Sequence[LiteratureScoutEntry],
) -> Tuple[int, int]:
    """Count `(missing_count, partial_count)` across loaded Tab 1 literature entries."""
    missing_count = 0
    partial_count = 0
    for entry in entries:
        info = classify_paper_abstract(entry.paper)
        if info.status == "missing":
            missing_count += 1
        elif info.status == "partial":
            partial_count += 1
    return missing_count, partial_count


def format_abstract_quality_summary_warning(
    missing_count: int,
    partial_count: int,
    lang: str = "en",
) -> Optional[str]:
    """Format the compact localized summary warning banner above the Tab 1 paper list, or `None`."""
    missing = max(0, int(missing_count))
    partial = max(0, int(partial_count))
    if missing == 0 and partial == 0:
        return None
    if missing > 0 and partial == 0:
        if missing == 1:
            return get_text("tab1_abstract_summary_missing_single", lang)
        return get_text("tab1_abstract_summary_missing_plural", lang, missing=missing)
    if missing == 0 and partial > 0:
        if partial == 1:
            return get_text("tab1_abstract_summary_partial_single", lang)
        return get_text("tab1_abstract_summary_partial_plural", lang, partial=partial)
    missing_clause = (
        get_text("tab1_abstract_summary_missing_single_clause", lang)
        if missing == 1
        else get_text("tab1_abstract_summary_missing_plural_clause", lang, missing=missing)
    )
    partial_clause = (
        get_text("tab1_abstract_summary_partial_single_clause", lang)
        if partial == 1
        else get_text("tab1_abstract_summary_partial_plural_clause", lang, partial=partial)
    )
    return get_text(
        "tab1_abstract_summary_both",
        lang,
        missing_clause=missing_clause,
        partial_clause=partial_clause,
    )


def format_missing_abstract_card_warning(
    *,
    has_publisher_link: bool,
    lang: str = "en",
) -> str:
    """Return the localized warning banner text for a missing-abstract Tab 1 card."""
    key = (
        "tab1_missing_abstract_card_warn_link"
        if has_publisher_link
        else "tab1_missing_abstract_card_warn_no_link"
    )
    return get_text(key, lang)


def format_partial_abstract_expander_warning(
    *,
    is_rsc: bool,
    has_publisher_link: bool,
    lang: str = "en",
) -> str:
    """Return the localized warning banner text shown at the top of a partial-abstract 'View abstract' panel."""
    if is_rsc:
        key = (
            "tab1_partial_abstract_rsc_link_warn"
            if has_publisher_link
            else "tab1_partial_abstract_rsc_no_link_warn"
        )
    else:
        key = (
            "tab1_partial_abstract_general_link_warn"
            if has_publisher_link
            else "tab1_partial_abstract_general_no_link_warn"
        )
    return get_text(key, lang)


def compute_radar_metrics(
    entries: Sequence[LiteratureScoutEntry],
    *,
    top_n: int = 10,
) -> RadarMetrics:
    """
    Aggregate Top Universities/Institutions, Top Last-Author PIs, Country Output,
    and Annual Publication Velocity directly from `LiteratureScoutEntry` metadata
    at 0 LLM cost.
    """
    inst_papers: Counter[str] = Counter()
    inst_citations: Counter[str] = Counter()
    inst_shortlisted: Counter[str] = Counter()

    pi_papers: Counter[str] = Counter()
    pi_citations: Counter[str] = Counter()
    pi_institutions: Dict[str, Counter[str]] = defaultdict(Counter)

    country_papers: Counter[str] = Counter()
    country_citations: Counter[str] = Counter()

    year_papers: Counter[int] = Counter()
    year_citations: Counter[int] = Counter()

    with_abs = 0
    triaged = 0
    shortlisted = 0
    shortlisted_oa = 0

    for entry in entries:
        paper = entry.paper
        is_shortlisted = bool(entry.shortlisted or paper.shortlisted)
        cites = max(0, int(paper.citation_count or 0))

        if has_usable_abstract(paper.abstract):
            with_abs += 1
        if entry.extraction is not None:
            triaged += 1
        if is_shortlisted:
            shortlisted += 1
            if paper.open_access_pdf_url:
                shortlisted_oa += 1

        for inst in dict.fromkeys(paper.institutions):
            inst_papers[inst] += 1
            inst_citations[inst] += cites
            if is_shortlisted:
                inst_shortlisted[inst] += 1

        pi = paper.last_author_pi or (paper.authors[-1] if paper.authors else None)
        if pi:
            pi_papers[pi] += 1
            pi_citations[pi] += cites
            if paper.institutions:
                pi_institutions[pi][paper.institutions[0]] += 1

        for cc in dict.fromkeys(paper.countries):
            cc_clean = cc.strip().upper()
            if cc_clean:
                country_papers[cc_clean] += 1
                country_citations[cc_clean] += cites

        if paper.year is not None:
            year_papers[int(paper.year)] += 1
            year_citations[int(paper.year)] += cites

    # Institutions DataFrame (sorted ascending for horizontal bar readability: top item at top)
    top_insts = sorted(
        inst_papers.keys(),
        key=lambda name: (-inst_papers[name], -inst_citations[name], name.lower()),
    )[:top_n]
    institutions_df = pd.DataFrame(
        [
            {
                "institution": name,
                "papers": inst_papers[name],
                "citations": inst_citations[name],
                "shortlisted": inst_shortlisted[name],
            }
            for name in reversed(top_insts)
        ],
        columns=["institution", "papers", "citations", "shortlisted"],
    )

    # PIs DataFrame (sorted ascending for horizontal bar chart)
    top_pis = sorted(
        pi_papers.keys(),
        key=lambda name: (-pi_papers[name], -pi_citations[name], name.lower()),
    )[:top_n]
    pis_df = pd.DataFrame(
        [
            {
                "pi": name,
                "papers": pi_papers[name],
                "citations": pi_citations[name],
                "primary_institution": (
                    pi_institutions[name].most_common(1)[0][0]
                    if pi_institutions[name]
                    else ""
                ),
            }
            for name in reversed(top_pis)
        ],
        columns=["pi", "papers", "citations", "primary_institution"],
    )

    # Countries DataFrame (sorted descending for vertical bar chart)
    top_countries = sorted(
        country_papers.keys(),
        key=lambda cc: (-country_papers[cc], -country_citations[cc], cc),
    )[:top_n]
    countries_df = pd.DataFrame(
        [
            {
                "country": cc,
                "papers": country_papers[cc],
                "citations": country_citations[cc],
            }
            for cc in top_countries
        ],
        columns=["country", "papers", "citations"],
    )

    # Annual Velocity DataFrame (chronological, string years for category axis)
    sorted_years = sorted(year_papers.keys())
    velocity_rows: List[Dict[str, Any]] = []
    cumulative = 0
    for yr in sorted_years:
        cnt = year_papers[yr]
        cumulative += cnt
        velocity_rows.append(
            {
                "year": str(yr),
                "papers": cnt,
                "cumulative": cumulative,
                "citations": year_citations[yr],
            }
        )
    velocity_df = pd.DataFrame(
        velocity_rows,
        columns=["year", "papers", "cumulative", "citations"],
    )

    return RadarMetrics(
        institutions_df=institutions_df,
        pis_df=pis_df,
        countries_df=countries_df,
        velocity_df=velocity_df,
        unique_institutions=len(inst_papers),
        unique_pis=len(pi_papers),
        unique_countries=len(country_papers),
        with_abstract_count=with_abs,
        triaged_count=triaged,
        shortlisted_count=shortlisted,
        shortlisted_oa_count=shortlisted_oa,
    )


def filter_and_sort_entries(
    entries: Sequence[LiteratureScoutEntry],
    *,
    text_query: str = "",
    min_score: float = 0.0,
    shortlisted_only: bool = False,
    sort_by: str = "relevance",
) -> List[LiteratureScoutEntry]:
    """Filter and sort literature entries for Tab 1 card and table views."""
    needle = (text_query or "").strip().lower()
    filtered: List[LiteratureScoutEntry] = []

    for entry in entries:
        is_sl = bool(entry.shortlisted or entry.paper.shortlisted)
        if shortlisted_only and not is_sl:
            continue

        score = entry.extraction.relevance_score if entry.extraction is not None else 0.0
        if min_score > 0.0 and score < min_score:
            continue

        if needle:
            haystack_parts: List[str] = [
                entry.paper.title,
                entry.paper.last_author_pi or "",
                " ".join(entry.paper.institutions),
                " ".join(entry.paper.countries),
                entry.paper.venue or "",
                entry.paper.doi or "",
            ]
            if entry.extraction is not None:
                haystack_parts.extend(str(v) for v in entry.extraction.reported_fields().values())
            haystack = " ".join(haystack_parts).lower()
            if needle not in haystack:
                continue

        filtered.append(entry)

    if sort_by == "citations":
        filtered.sort(
            key=lambda e: (
                -(e.paper.citation_count or 0),
                -(e.extraction.relevance_score if e.extraction else -1.0),
                -(e.paper.year or 0),
            )
        )
    elif sort_by == "year":
        filtered.sort(
            key=lambda e: (
                -(e.paper.year or 0),
                -(e.extraction.relevance_score if e.extraction else -1.0),
                -(e.paper.citation_count or 0),
            )
        )
    else:
        filtered.sort(
            key=lambda e: (
                -(e.extraction.relevance_score if e.extraction else -1.0),
                -(e.paper.citation_count or 0),
                -(e.paper.year or 0),
            )
        )

    return filtered


def sync_shortlist_flags(
    entries: Sequence[LiteratureScoutEntry],
    shortlist_ids: Set[str],
    checkpoint: Optional[SweepCheckpoint] = None,
) -> List[LiteratureScoutEntry]:
    """Keep `entry.shortlisted`, `entry.paper.shortlisted`, and checkpoint entries in sync."""
    for entry in entries:
        flag = entry.paper.paper_id in shortlist_ids
        entry.shortlisted = flag
        entry.paper.shortlisted = flag
    if checkpoint is not None:
        for entry in checkpoint.entries:
            flag = entry.paper.paper_id in shortlist_ids
            entry.shortlisted = flag
            entry.paper.shortlisted = flag
    return list(entries)


def are_top_papers_shortlisted(
    entries: Sequence[LiteratureScoutEntry],
    shortlist_ids: Iterable[str],
    top_n: int = 5,
) -> bool:
    """Return True when every paper in the top-N relevance-ranked slice is shortlisted."""
    if not entries or top_n <= 0:
        return False
    ranked = filter_and_sort_entries(entries, sort_by="relevance")
    top_k_ids = {entry.paper.paper_id for entry in ranked[:top_n]}
    if not top_k_ids:
        return False
    return top_k_ids.issubset(set(shortlist_ids))


def format_shortlist_toast_message(added_count: int, lang: str = "en") -> str:
    """Format the localized Tab 2 reminder toast for newly shortlisted papers."""
    count = int(added_count)
    if count <= 0:
        return ""
    if count == 1:
        return get_text("tab1_shortlist_toast_single", lang)
    return get_text("tab1_shortlist_toast_plural", lang, count=count)


def build_checkpoint_from_entries(
    entries: Sequence[LiteratureScoutEntry],
    *,
    keywords: str,
    journal_filter: Sequence[str] = (),
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_llm_requests: Optional[int] = None,
    require_abstract: bool = False,
    sort: str = "relevance",
    next_cursor: Optional[str] = None,
) -> SweepCheckpoint:
    """Create a valid `SweepCheckpoint` from any in-memory list of `LiteratureScoutEntry`."""
    safe_keywords = (keywords or "").strip() or "lithium-ion battery"
    safe_max = max(1, min(5000, len(entries) or 200))
    query = SearchQueryConfig(
        keywords=safe_keywords,
        journal_filter=list(journal_filter),
        year_from=year_from,
        year_to=year_to,
        max_papers=safe_max,
        batch_size=batch_size if batch_size in ALLOWED_BATCH_SIZES else DEFAULT_BATCH_SIZE,
        max_llm_requests=max_llm_requests,
        require_abstract=bool(require_abstract),
        sort=sort,
    )
    processed_ids = [e.paper.paper_id for e in entries if e.extraction is not None]
    with_abs = sum(1 for e in entries if has_usable_abstract(e.paper.abstract))
    pending = sum(
        1
        for e in entries
        if e.extraction is None and has_usable_abstract(e.paper.abstract)
    )
    fallback_reasons = collect_fallback_reasons(entries)
    status = SweepStatus.COMPLETED if (entries and pending == 0) else SweepStatus.IDLE
    return SweepCheckpoint(
        query=query,
        status=status,
        next_cursor=next_cursor,
        total_fetched=len(entries),
        total_with_abstract=with_abs,
        processed_paper_ids=processed_ids,
        llm_requests_used=0,
        entries=list(entries),
        fallback_reasons=fallback_reasons,
    )


def collect_fallback_reasons(
    entries: Sequence[LiteratureScoutEntry],
    checkpoint: Optional[SweepCheckpoint] = None,
    *,
    extra_secrets: Sequence[Optional[str]] = (),
) -> List[str]:
    """Gather deduplicated, redacted fallback reason summaries from checkpoint and entries."""
    reasons: List[str] = []
    if checkpoint is not None:
        for raw_reason in checkpoint.fallback_reasons:
            cleaned = redact_api_keys(raw_reason, extra_secrets=extra_secrets).strip()
            if cleaned and cleaned not in reasons:
                reasons.append(cleaned)
    for entry in entries:
        ext = entry.extraction
        if (
            ext is not None
            and ext.extraction_method == "heuristic_fallback"
            and ext.fallback_reason
        ):
            cleaned = redact_api_keys(ext.fallback_reason, extra_secrets=extra_secrets).strip()
            if cleaned and cleaned not in reasons:
                reasons.append(cleaned)
    return reasons


def format_extraction_method_label(
    extraction: Optional[Any],
    lang: str,
    *,
    has_abstract: bool = True,
) -> str:
    """Return a concise localized label showing how a paper was scored."""
    if extraction is None:
        if not has_abstract:
            return get_text("tab1_method_no_abstract", lang)
        return get_text("tab1_method_pending", lang)
    method = getattr(extraction, "extraction_method", "") or ""
    if method == "gemini":
        return get_text("tab1_method_gemini", lang)
    if method == "heuristic_fallback":
        return get_text("tab1_method_fallback", lang)
    return get_text("tab1_method_offline", lang)


def build_table_editor_key(
    ordered_ids: Sequence[str],
    *,
    rev: int,
    lang: str = "en",
) -> str:
    """
    Build a revision- and ordered-ID-scoped key for Tab 1's `st.data_editor`.

    Scoping by both a mutation revision counter and the ordered paper-ID fingerprint
    prevents Streamlit from re-applying stale positional `edited_rows` after Clear,
    Shortlist top 5, Sort, Filter, Search, Checkpoint load, or Workspace switches.
    """
    digest = hashlib.sha1("\x1f".join(ordered_ids).encode("utf-8")).hexdigest()[:12]
    return f"t1_lit_editor_{lang}_r{int(rev)}_{digest}"


def resolve_paper_link_url(paper: PaperRecord) -> Optional[str]:
    """Return the best available paper URL (OA PDF -> landing page -> DOI), or `None`."""
    if paper.open_access_pdf_url and paper.open_access_pdf_url.strip():
        return paper.open_access_pdf_url.strip()
    if paper.landing_page_url and paper.landing_page_url.strip():
        return paper.landing_page_url.strip()
    if paper.doi and paper.doi.strip():
        doi_clean = paper.doi.strip()
        if doi_clean.startswith(("http://", "https://")):
            return doi_clean
        return f"https://doi.org/{doi_clean}"
    return None


def build_radar_chart_alts(radar: RadarMetrics, lang: str) -> Dict[str, str]:
    """Generate concise, takeaway-oriented dynamic `alt` strings for Tab 1 radar charts."""
    alts: Dict[str, str] = {
        "institutions": get_text("tab1_chart_alt_institutions", lang),
        "pis": get_text("tab1_chart_alt_pis", lang),
        "countries": get_text("tab1_chart_alt_countries", lang),
        "velocity": get_text("tab1_chart_alt_velocity", lang),
    }
    if not radar.institutions_df.empty:
        top_inst = radar.institutions_df.iloc[-1]
        alts["institutions"] = get_text(
            "tab1_chart_alt_institutions_dynamic",
            lang,
            top_name=str(top_inst["institution"]),
            total=radar.unique_institutions,
            papers=int(top_inst["papers"]),
        )
    if not radar.pis_df.empty:
        top_pi = radar.pis_df.iloc[-1]
        alts["pis"] = get_text(
            "tab1_chart_alt_pis_dynamic",
            lang,
            top_pi=str(top_pi["pi"]),
            total=radar.unique_pis,
            papers=int(top_pi["papers"]),
        )
    if not radar.countries_df.empty:
        top_cc = radar.countries_df.iloc[0]
        alts["countries"] = get_text(
            "tab1_chart_alt_countries_dynamic",
            lang,
            top_country=str(top_cc["country"]),
            total=radar.unique_countries,
            papers=int(top_cc["papers"]),
        )
    if not radar.velocity_df.empty:
        peak_idx = radar.velocity_df["papers"].idxmax()
        peak_row = radar.velocity_df.loc[peak_idx]
        alts["velocity"] = get_text(
            "tab1_chart_alt_velocity_dynamic",
            lang,
            start_year=str(radar.velocity_df.iloc[0]["year"]),
            end_year=str(radar.velocity_df.iloc[-1]["year"]),
            total=int(radar.velocity_df.iloc[-1]["cumulative"]),
            peak_year=str(peak_row["year"]),
            peak_papers=int(peak_row["papers"]),
        )
    return alts


def _make_checkpoint_download_callable(checkpoint: SweepCheckpoint) -> Callable[[], bytes]:
    """Return a lazy zero-arg serializer so checkpoint JSON is built only on click."""
    snapshot = checkpoint

    def _serialize() -> bytes:
        return save_checkpoint_json(snapshot.model_copy(deep=False)).encode("utf-8")

    return _serialize


# =============================================================================
# ECharts Option Builders (Streamlit 1.68 Theme-Native, DataFrame Dataset)
# =============================================================================


def _build_horizontal_bar_spec(
    df: pd.DataFrame,
    *,
    category_col: str,
    value_col: str,
    series_name: str,
    tooltip_cols: List[str],
) -> Dict[str, Any]:
    return {
        "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}},
        "grid": {"left": 8, "right": 28, "top": 12, "bottom": 12, "containLabel": True},
        "dataset": {"source": df},
        "xAxis": {"type": "value", "minInterval": 1},
        "yAxis": {
            "type": "category",
            "axisLabel": {"width": 175, "overflow": "truncate"},
        },
        "series": [
            {
                "type": "bar",
                "name": series_name,
                "encode": {
                    "x": value_col,
                    "y": category_col,
                    "tooltip": tooltip_cols,
                },
                "label": {"show": True, "position": "right"},
            }
        ],
    }


def _build_country_bar_spec(df: pd.DataFrame, *, series_name: str) -> Dict[str, Any]:
    return {
        "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}},
        "grid": {"left": 12, "right": 16, "top": 16, "bottom": 24, "containLabel": True},
        "dataset": {"source": df},
        "xAxis": {"type": "category"},
        "yAxis": {"type": "value", "minInterval": 1},
        "series": [
            {
                "type": "bar",
                "name": series_name,
                "encode": {
                    "x": "country",
                    "y": "papers",
                    "tooltip": ["papers", "citations"],
                },
                "label": {"show": True, "position": "top"},
            }
        ],
    }


def _build_velocity_combo_spec(
    df: pd.DataFrame,
    *,
    papers_label: str,
    cumulative_label: str,
) -> Dict[str, Any]:
    return {
        "tooltip": {"trigger": "axis"},
        "legend": {"top": 0},
        "grid": {"left": 12, "right": 16, "top": 36, "bottom": 24, "containLabel": True},
        "dataset": {"source": df},
        "xAxis": {"type": "category"},
        "yAxis": [
            {"type": "value", "name": papers_label, "minInterval": 1},
            {"type": "value", "name": cumulative_label, "minInterval": 1},
        ],
        "series": [
            {
                "type": "bar",
                "name": papers_label,
                "yAxisIndex": 0,
                "encode": {"x": "year", "y": "papers", "tooltip": ["papers", "citations"]},
            },
            {
                "type": "line",
                "name": cumulative_label,
                "yAxisIndex": 1,
                "smooth": True,
                "encode": {"x": "year", "y": "cumulative"},
            },
        ],
    }


# =============================================================================
# Session State Sync & Widget Callbacks
# =============================================================================


def _ensure_tab1_widget_defaults() -> None:
    """Initialize Tab 1 widget state safely before widgets are instantiated."""
    pending_sync = st.session_state.pop("_t1_pending_query_sync", None)
    if isinstance(pending_sync, dict):
        for k, v in pending_sync.items():
            st.session_state[k] = v
            if k in ("t1_sort", "t1_sweep_preset", "t1_batch_size", "t1_filter_sort", "t1_view_mode"):
                for lang_code in SUPPORTED_LANGUAGES:
                    st.session_state[f"{k}_{lang_code}"] = v

    st.session_state.setdefault("t1_keywords", "")
    st.session_state.setdefault("t1_journals", "")
    st.session_state.setdefault("t1_all_years", False)
    st.session_state.setdefault("t1_year_from", 2020)
    st.session_state.setdefault("t1_year_to", 2026)
    st.session_state.setdefault("t1_sort", "relevance")
    st.session_state.setdefault("t1_sweep_preset", "200")
    st.session_state.setdefault("t1_custom_max_papers", 300)
    st.session_state.setdefault("t1_backfill_abstracts", True)
    st.session_state.setdefault("t1_require_abstract", False)
    st.session_state.setdefault("t1_batch_size", DEFAULT_BATCH_SIZE)
    st.session_state.setdefault("t1_max_llm_requests", 0)
    st.session_state.setdefault("t1_chunk_batches", DEFAULT_UI_CHUNK_BATCHES)
    st.session_state.setdefault("t1_filter_text", "")
    st.session_state.setdefault("t1_filter_min_score", 0.0)
    st.session_state.setdefault("t1_filter_shortlist_only", False)
    st.session_state.setdefault("t1_filter_sort", "relevance")
    st.session_state.setdefault("t1_view_mode", "cards")
    st.session_state.setdefault("t1_table_editor_rev", 0)
    st.session_state.setdefault("lit_entries", [])
    st.session_state.setdefault("lit_checkpoint", None)
    st.session_state.setdefault("lit_search_meta", {})
    st.session_state.setdefault("lit_sweep_active", False)
    st.session_state.setdefault("lit_stop_requested", False)
    st.session_state.setdefault("lit_shortlist_ids", set())
    st.session_state.setdefault("lit_pacer_last_request_ts", None)


def _clear_tab1_card_toggle_keys() -> None:
    """Drop per-paper card shortlist toggle keys so rebuilt cards reflect canonical state."""
    for key in list(st.session_state.keys()):
        if isinstance(key, str) and key.startswith("t1_sl_"):
            st.session_state.pop(key, None)


def _reset_tab1_deck_filters() -> None:
    """Reset Tab 1 deck filters & pagination (safe before deck widgets mount on this run)."""
    st.session_state["t1_filter_text"] = ""
    st.session_state["t1_filter_min_score"] = 0.0
    st.session_state["t1_filter_shortlist_only"] = False
    st.session_state.pop("t1_cards_pagination", None)


def bump_tab1_table_editor_rev() -> int:
    """Increment Tab 1 `st.data_editor` revision counter to discard stale positional edits."""
    rev = int(st.session_state.get("t1_table_editor_rev", 0)) + 1
    st.session_state["t1_table_editor_rev"] = rev
    return rev


def pause_active_sweep() -> None:
    """Safely pause an active Tab 1 Auto-Sweep (used by Pause button and tab-leave guard)."""
    st.session_state["lit_sweep_active"] = False
    ckpt: Optional[SweepCheckpoint] = st.session_state.get("lit_checkpoint")
    if ckpt is not None and ckpt.status == SweepStatus.RUNNING:
        ckpt.status = SweepStatus.PAUSED


def _fill_top_journals_cb() -> None:
    st.session_state["t1_journals"] = ", ".join(TOP_BATTERY_JOURNALS)


def _pause_sweep_cb() -> None:
    pause_active_sweep()


def _stop_sweep_cb() -> None:
    st.session_state["lit_sweep_active"] = False
    st.session_state["lit_stop_requested"] = True
    ckpt: Optional[SweepCheckpoint] = st.session_state.get("lit_checkpoint")
    if ckpt is not None and ckpt.status in (SweepStatus.RUNNING, SweepStatus.PAUSED, SweepStatus.IDLE):
        ckpt.status = SweepStatus.STOPPED


def _queue_shortlist_toast(added_count: int, lang: Optional[str] = None) -> None:
    """Store a one-shot localized shortlist reminder toast in session state when new papers were added."""
    resolved_lang = lang if lang is not None else st.session_state.get("lang", "en")
    msg = format_shortlist_toast_message(added_count, lang=resolved_lang)
    if msg:
        st.session_state[SHORTLIST_TOAST_FLASH_KEY] = msg


def _toggle_shortlist_cb(paper_id: str, widget_key: str) -> None:
    new_val = bool(st.session_state.get(widget_key, False))
    shortlist_ids: Set[str] = set(st.session_state.get("lit_shortlist_ids", set()))
    was_shortlisted = paper_id in shortlist_ids
    if new_val:
        shortlist_ids.add(paper_id)
    else:
        shortlist_ids.discard(paper_id)
    st.session_state["lit_shortlist_ids"] = shortlist_ids
    sync_shortlist_flags(
        st.session_state.get("lit_entries", []),
        shortlist_ids,
        st.session_state.get("lit_checkpoint"),
    )
    bump_tab1_table_editor_rev()
    if new_val and not was_shortlisted:
        _queue_shortlist_toast(1)


def _shortlist_top5_cb() -> None:
    entries: List[LiteratureScoutEntry] = st.session_state.get("lit_entries", [])
    ranked = filter_and_sort_entries(entries, sort_by="relevance")
    shortlist_ids: Set[str] = set(st.session_state.get("lit_shortlist_ids", set()))
    before_count = len(shortlist_ids)
    for entry in ranked[:5]:
        shortlist_ids.add(entry.paper.paper_id)
    added_count = len(shortlist_ids) - before_count
    st.session_state["lit_shortlist_ids"] = shortlist_ids
    sync_shortlist_flags(entries, shortlist_ids, st.session_state.get("lit_checkpoint"))
    _clear_tab1_card_toggle_keys()
    bump_tab1_table_editor_rev()
    if added_count > 0:
        _queue_shortlist_toast(added_count)


def _clear_shortlist_cb() -> None:
    entries: List[LiteratureScoutEntry] = st.session_state.get("lit_entries", [])
    _clear_tab1_card_toggle_keys()
    st.session_state.pop(SHORTLIST_TOAST_FLASH_KEY, None)
    st.session_state["lit_shortlist_ids"] = set()
    sync_shortlist_flags(entries, set(), st.session_state.get("lit_checkpoint"))
    bump_tab1_table_editor_rev()


def _resolve_sweep_max_papers() -> int:
    preset = st.session_state.get("t1_sweep_preset", "200")
    if preset == "custom":
        return max(1, min(5000, int(st.session_state.get("t1_custom_max_papers", 300))))
    for key, val in SWEEP_LIMIT_PRESETS:
        if key == preset and val is not None:
            return val
    return 200


def _sweep_status_label(status: SweepStatus, lang: str) -> str:
    mapping = {
        SweepStatus.IDLE: "tab1_sweep_status_idle",
        SweepStatus.RUNNING: "tab1_sweep_status_running",
        SweepStatus.PAUSED: "tab1_sweep_status_paused",
        SweepStatus.QUOTA_PAUSED: "tab1_sweep_status_quota_paused",
        SweepStatus.COMPLETED: "tab1_sweep_status_completed",
        SweepStatus.STOPPED: "tab1_sweep_status_stopped",
    }
    return get_text(mapping.get(status, "tab1_sweep_status_idle"), lang)


# =============================================================================
# Main Tab 1 Renderer
# =============================================================================


def render_literature_tab(
    *,
    lang: str,
    active_track: TechTrack,
    gemini_api_key: str,
    tier1_model: str = DEFAULT_TIER1_MODEL,
    openalex_api_key: str = "",
) -> None:
    """Render Tab 1: Frontier Literature Search, Chunked Auto-Sweep, Global Radar & Shortlist."""
    _ensure_tab1_widget_defaults()

    shortlist_toast_msg = st.session_state.pop(SHORTLIST_TOAST_FLASH_KEY, None)
    if shortlist_toast_msg:
        st.toast(shortlist_toast_msg, icon=SHORTLIST_TOAST_ICON)

    def t(key: str, **kwargs: object) -> str:
        return get_text(key, lang, **kwargs)

    st.subheader(t("tab1_header"))
    st.caption(t("tab1_desc"))

    # -------------------------------------------------------------------------
    # Phase A: OpenAlex Search & Filter Controls
    # -------------------------------------------------------------------------
    with st.container(border=True):
        st.markdown(f"**:material/travel_explore: {t('tab1_search_section')}**")
        st.caption(t("tab1_search_workflow_hint"))

        kw_col, journal_col, helper_col = st.columns([3, 3, 1.5], vertical_alignment="bottom")
        with kw_col:
            keywords = st.text_input(
                t("tab1_keywords_label"),
                placeholder=t("tab1_keywords_placeholder"),
                key="t1_keywords",
                persist_state="session",
            )
        with journal_col:
            journals_raw = st.text_input(
                t("tab1_journal_label"),
                placeholder=t("tab1_journal_placeholder"),
                key="t1_journals",
                persist_state="session",
            )
        with helper_col:
            st.button(
                t("tab1_journal_top_btn"),
                icon=":material/auto_awesome:",
                on_click=_fill_top_journals_cb,
                key="t1_fill_top_journals_btn",
                width="stretch",
            )

        yr_all_col, yr_from_col, yr_to_col, sort_col, limit_col = st.columns(
            [1.1, 1.0, 1.0, 1.4, 1.8],
            vertical_alignment="bottom",
        )
        with yr_all_col:
            all_years = st.checkbox(
                t("tab1_all_years"),
                key="t1_all_years",
                persist_state="session",
            )
        with yr_from_col:
            year_from_val = st.number_input(
                t("tab1_year_from"),
                min_value=1990,
                max_value=2030,
                step=1,
                disabled=all_years,
                key="t1_year_from",
                persist_state="session",
            )
        with yr_to_col:
            year_to_val = st.number_input(
                t("tab1_year_to"),
                min_value=1990,
                max_value=2030,
                step=1,
                disabled=all_years,
                key="t1_year_to",
                persist_state="session",
            )
        with sort_col:
            sort_labels = {
                "relevance": t("tab1_sort_relevance"),
                "date": t("tab1_sort_date"),
                "citations": t("tab1_sort_citations"),
            }
            sort_choice = lang_selectbox(
                t("tab1_sort_label"),
                options=list(sort_labels.keys()),
                canonical_key="t1_sort",
                lang=lang,
                format_func=lambda k: sort_labels[k],
                persist_state="session",
            )
        with limit_col:
            preset_labels = {
                "50": t("tab1_sweep_preset_50"),
                "200": t("tab1_sweep_preset_200"),
                "500": t("tab1_sweep_preset_500"),
                "1000": t("tab1_sweep_preset_1000"),
                "custom": t("tab1_sweep_preset_custom"),
                "until_quota": t("tab1_sweep_preset_until_quota"),
            }
            sweep_preset = lang_selectbox(
                t("tab1_sweep_limit"),
                options=list(preset_labels.keys()),
                canonical_key="t1_sweep_preset",
                lang=lang,
                format_func=lambda k: preset_labels[k],
                persist_state="session",
            )

        if sweep_preset == "custom":
            action_cols = st.columns([1.4, 2.8, 1.8], vertical_alignment="bottom")
            with action_cols[0]:
                st.number_input(
                    t("tab1_sweep_custom_count"),
                    min_value=1,
                    max_value=5000,
                    step=50,
                    key="t1_custom_max_papers",
                    persist_state="session",
                )
            with action_cols[1]:
                with st.container(gap="small"):
                    backfill_checked = st.checkbox(
                        t("tab1_backfill_toggle"),
                        key="t1_backfill_abstracts",
                        persist_state="session",
                    )
                    require_abstract_checked = st.checkbox(
                        t("tab1_require_abstract_toggle"),
                        help=t("tab1_require_abstract_help"),
                        key="t1_require_abstract",
                        persist_state="session",
                    )
        else:
            action_cols = st.columns([2.1, 2.1, 1.8], vertical_alignment="bottom")
            with action_cols[0]:
                backfill_checked = st.checkbox(
                    t("tab1_backfill_toggle"),
                    key="t1_backfill_abstracts",
                    persist_state="session",
                )
            with action_cols[1]:
                require_abstract_checked = st.checkbox(
                    t("tab1_require_abstract_toggle"),
                    help=t("tab1_require_abstract_help"),
                    key="t1_require_abstract",
                    persist_state="session",
                )

        is_sweep_running = bool(st.session_state.get("lit_sweep_active", False))
        live_ckpt_now: Optional[SweepCheckpoint] = st.session_state.get("lit_checkpoint")
        live_entries_now: List[LiteratureScoutEntry] = st.session_state.get("lit_entries") or []
        live_meta_now: Dict[str, Any] = st.session_state.get("lit_search_meta") or {}
        append_state: Optional[AppendBarState] = (
            evaluate_append_state(
                live_ckpt_now,
                live_entries_now,
                keywords=keywords,
                journal_filter=journals_raw,
                year_from=int(year_from_val),
                year_to=int(year_to_val),
                all_years=all_years,
                sort=sort_choice,
                require_abstract=bool(require_abstract_checked),
                search_meta=live_meta_now,
            )
            if (live_ckpt_now is not None and live_entries_now)
            else None
        )
        fetch_btn_type: Literal["primary", "secondary"] = (
            "secondary"
            if (append_state is not None and append_state.can_append)
            else "primary"
        )

        with action_cols[2]:
            fetch_clicked = st.button(
                t("tab1_btn_search"),
                type=fetch_btn_type,
                icon=":material/search:",
                help=t("tab1_btn_search_help"),
                key="t1_fetch_btn",
                width="stretch",
                disabled=is_sweep_running,
            )

        if fetch_clicked:
            clean_kw = (keywords or "").strip()
            eff_year_from = None if all_years else int(year_from_val)
            eff_year_to = None if all_years else int(year_to_val)
            if not clean_kw:
                st.error(t("tab1_err_keywords_empty"))
            elif eff_year_from is not None and eff_year_to is not None and eff_year_from > eff_year_to:
                st.error(t("tab1_err_year_range"))
            else:
                journal_list = coerce_str_list(journals_raw)
                target_max = _resolve_sweep_max_papers()
                batch_sz = int(st.session_state.get("t1_batch_size", DEFAULT_BATCH_SIZE))
                max_reqs_raw = int(st.session_state.get("t1_max_llm_requests", 0))
                max_reqs = max_reqs_raw if max_reqs_raw > 0 else None
                backfill_enabled = bool(backfill_checked)
                require_abstract = bool(require_abstract_checked)

                query_cfg = SearchQueryConfig(
                    keywords=clean_kw,
                    journal_filter=journal_list,
                    year_from=eff_year_from,
                    year_to=eff_year_to,
                    max_papers=target_max,
                    batch_size=batch_sz,
                    max_llm_requests=max_reqs,
                    require_abstract=require_abstract,
                    sort=sort_choice,
                )
                clean_openalex_key = (openalex_api_key or "").strip()
                with st.spinner(t("tab1_search_spinner")):
                    try:
                        client = FrontierSearchClient(openalex_api_key=clean_openalex_key)
                        result = client.search_papers(
                            query_cfg,
                            sort=sort_choice,
                            backfill_abstracts=backfill_enabled,
                        )
                        result_source_api = (result.source_api or "openalex").strip().lower() or "openalex"
                        has_more_val = bool(
                            result.has_more_results
                            or (result.next_cursor and result_source_api == "openalex")
                            or (result.next_page is not None and result_source_api == "openalex")
                        )
                        pagination_mode_val = result.pagination_mode
                        if pagination_mode_val is None and result_source_api == "openalex":
                            if result.next_cursor:
                                pagination_mode_val = "cursor"
                            elif result.next_page is not None:
                                pagination_mode_val = "page"
                        exhausted_reason_val = result.pagination_exhausted_reason
                        if exhausted_reason_val is None and result_source_api != "openalex":
                            exhausted_reason_val = "fallback_limit"

                        ckpt = init_sweep_checkpoint(
                            query_cfg,
                            result.papers,
                            next_cursor=result.next_cursor,
                            next_page=result.next_page,
                            pagination_per_page=result.pagination_per_page,
                            pagination_mode=pagination_mode_val,
                            has_more_results=has_more_val,
                            pagination_exhausted_reason=exhausted_reason_val,
                            source_api=result_source_api,
                            total_available=result.total_available,
                        )
                        _clear_tab1_card_toggle_keys()
                        _reset_tab1_deck_filters()
                        bump_tab1_table_editor_rev()
                        st.session_state.pop(APPEND_FLASH_KEY, None)
                        st.session_state.pop(SEARCH_FLASH_KEY, None)
                        st.session_state["lit_checkpoint"] = ckpt
                        st.session_state["lit_entries"] = list(ckpt.entries)
                        st.session_state["lit_shortlist_ids"] = set()
                        st.session_state["lit_sweep_active"] = False
                        st.session_state["lit_stop_requested"] = False
                        st.session_state["lit_search_meta"] = {
                            "total_available": result.total_available,
                            "resolved_sources": result.resolved_sources,
                            "unresolved_journals": result.unresolved_journals,
                            "backfill_enabled": backfill_enabled,
                            "backfilled_s2_count": result.backfilled_s2_count,
                            "backfilled_epmc_count": result.backfilled_epmc_count,
                            "duplicates_skipped": result.duplicates_skipped,
                            "source_api": result_source_api,
                            "warnings": list(result.warnings or []),
                            "search_failed": bool(result.search_failed),
                        }
                        if not result.papers:
                            if not result.search_failed:
                                st.session_state[SEARCH_FLASH_KEY] = (
                                    "warning",
                                    t("tab1_search_empty"),
                                )
                        elif result_source_api != "openalex":
                            source_label = SEARCH_SOURCE_DISPLAY_NAMES.get(
                                result_source_api, result_source_api
                            )
                            st.session_state[SEARCH_FLASH_KEY] = (
                                "success",
                                t(
                                    "tab1_search_success_backup",
                                    count=len(result.papers),
                                    source=source_label,
                                    with_abs=ckpt.total_with_abstract,
                                    total_avail=result.total_available or len(result.papers),
                                ),
                            )
                        else:
                            st.session_state[SEARCH_FLASH_KEY] = (
                                "success",
                                t(
                                    "tab1_search_success",
                                    count=len(result.papers),
                                    with_abs=ckpt.total_with_abstract,
                                    total_avail=result.total_available or len(result.papers),
                                ),
                            )
                        st.rerun()
                    except Exception as exc:
                        st.error(
                            t(
                                "tab1_search_error",
                                error=escape_markdown_text(
                                    redact_api_keys(
                                        str(exc),
                                        extra_secrets=(gemini_api_key, openalex_api_key),
                                    )
                                ),
                            )
                        )

        # One-shot flash messages from fresh search or Load More & Append
        for flash_key in (SEARCH_FLASH_KEY, APPEND_FLASH_KEY):
            flash_payload = st.session_state.pop(flash_key, None)
            if isinstance(flash_payload, tuple) and len(flash_payload) == 2:
                flash_level, flash_text = flash_payload
                if flash_level == "success":
                    st.success(flash_text)
                elif flash_level == "warning":
                    st.warning(flash_text, icon=":material/warning:")
                elif flash_level == "info":
                    st.info(flash_text, icon=":material/info:")

        # Continuation / Append bar (shown whenever a live search checkpoint with entries exists)
        if live_ckpt_now is not None and live_entries_now and append_state is not None:
            st.divider()
            selected_batch_count = _resolve_sweep_max_papers()
            source_label = SEARCH_SOURCE_DISPLAY_NAMES.get(
                append_state.source_api, append_state.source_api
            )
            with st.container(key="t1_append_bar"):
                bar_left, bar_right = st.columns([3.2, 1.8], vertical_alignment="center")
                with bar_left:
                    if append_state.total_available > 0:
                        st.markdown(
                            t(
                                "tab1_append_status_with_total",
                                loaded=append_state.loaded_count,
                                total=max(append_state.total_available, append_state.loaded_count),
                                source=source_label,
                            )
                        )
                    else:
                        st.markdown(
                            t(
                                "tab1_append_status_loaded_only",
                                loaded=append_state.loaded_count,
                                source=source_label,
                            )
                        )

                    if append_state.status == "query_mismatch":
                        changed_fields = format_append_mismatch_fields(
                            append_state.mismatched_fields,
                            lang=lang,
                        )
                        st.warning(
                            t("tab1_append_mismatch_warn", fields=changed_fields),
                            icon=":material/warning:",
                        )
                    elif append_state.status == "keyless_cap_10000":
                        st.warning(
                            t("tab1_append_keyless_cap_warn"),
                            icon=":material/key:",
                        )
                    elif append_state.status == "exhausted":
                        st.info(
                            t("tab1_append_exhausted_notice"),
                            icon=":material/check_circle:",
                        )
                    elif append_state.status == "fallback_limit":
                        st.info(
                            t("tab1_append_fallback_limit_notice", source=source_label),
                            icon=":material/info:",
                        )
                    elif append_state.status == "legacy_no_pagination":
                        st.info(
                            t("tab1_append_legacy_notice"),
                            icon=":material/history:",
                        )

                with bar_right:
                    append_btn_type: Literal["primary", "secondary"] = (
                        "primary"
                        if (append_state.can_append and not is_sweep_running)
                        else "secondary"
                    )
                    append_clicked = st.button(
                        t("tab1_btn_append", count=selected_batch_count),
                        type=append_btn_type,
                        icon=":material/playlist_add:",
                        help=t("tab1_btn_append_help"),
                        key="t1_append_btn",
                        width="stretch",
                        disabled=is_sweep_running or (not append_state.can_append),
                    )

                if append_clicked:
                    # Server-side re-validation before issuing continuation fetch
                    rechecked_state = evaluate_append_state(
                        live_ckpt_now,
                        live_entries_now,
                        keywords=keywords,
                        journal_filter=journals_raw,
                        year_from=int(year_from_val),
                        year_to=int(year_to_val),
                        all_years=all_years,
                        sort=sort_choice,
                        require_abstract=bool(require_abstract_checked),
                        search_meta=live_meta_now,
                    )
                    if is_sweep_running or not rechecked_state.can_append:
                        st.warning(
                            t("tab1_append_invalid_state_warn"),
                            icon=":material/warning:",
                        )
                    else:
                        append_max = _resolve_sweep_max_papers()
                        append_backfill = bool(backfill_checked)
                        append_query_cfg = live_ckpt_now.query.model_copy(
                            update={"max_papers": append_max}
                        )
                        existing_paper_ids = [
                            e.paper.paper_id for e in live_ckpt_now.entries if e.paper.paper_id
                        ]
                        existing_dois = [
                            e.paper.doi for e in live_ckpt_now.entries if e.paper.doi
                        ]
                        existing_titles = [
                            e.paper.title for e in live_ckpt_now.entries if e.paper.title
                        ]
                        search_kwargs: Dict[str, Any] = {
                            "sort": append_query_cfg.sort,
                            "backfill_abstracts": append_backfill,
                            "exclude_paper_ids": existing_paper_ids,
                            "exclude_dois": existing_dois,
                            "exclude_titles": existing_titles,
                            "allow_s2_search_fallback": False,
                            "allow_epmc_search_fallback": False,
                        }
                        if rechecked_state.next_cursor:
                            search_kwargs["cursor"] = rechecked_state.next_cursor
                        elif rechecked_state.next_page is not None:
                            search_kwargs["start_page"] = rechecked_state.next_page
                            if rechecked_state.pagination_per_page is not None:
                                search_kwargs["pagination_per_page"] = (
                                    rechecked_state.pagination_per_page
                                )

                        clean_openalex_key = (openalex_api_key or "").strip()
                        with st.spinner(t("tab1_append_spinner", count=append_max)):
                            try:
                                client = FrontierSearchClient(openalex_api_key=clean_openalex_key)
                                append_res = client.search_papers(
                                    append_query_cfg,
                                    **search_kwargs,
                                )
                            except Exception as exc:
                                st.error(
                                    t(
                                        "tab1_append_error",
                                        error=escape_markdown_text(
                                            redact_api_keys(
                                                str(exc),
                                                extra_secrets=(gemini_api_key, openalex_api_key),
                                            )
                                        ),
                                    )
                                )
                            else:
                                if append_res.search_failed:
                                    # Preserve checkpoint, entries, shortlist, and pagination untouched
                                    detail_lines = [
                                        redact_api_keys(
                                            str(w),
                                            extra_secrets=(gemini_api_key, openalex_api_key),
                                        ).strip()
                                        for w in (append_res.warnings or [])
                                        if str(w).strip()
                                    ]
                                    warn_body = t(
                                        "tab1_append_failed_body",
                                        total=len(live_ckpt_now.entries),
                                    )
                                    if detail_lines:
                                        details_md = "\n".join(
                                            f"- {escape_markdown_text(line)}"
                                            for line in detail_lines
                                        )
                                        warn_body = f"{warn_body}\n\n{details_md}"
                                    st.warning(
                                        warn_body,
                                        title=t("tab1_append_failed_title"),
                                        icon=":material/cloud_off:",
                                    )
                                else:
                                    before_count = len(live_ckpt_now.entries)
                                    before_with_abs = live_ckpt_now.total_with_abstract
                                    res_source_api = (
                                        (append_res.source_api or live_ckpt_now.source_api or "openalex")
                                        .strip()
                                        .lower()
                                        or "openalex"
                                    )
                                    merged_has_more = bool(
                                        append_res.has_more_results
                                        or (append_res.next_cursor and res_source_api == "openalex")
                                        or (
                                            append_res.next_page is not None
                                            and res_source_api == "openalex"
                                        )
                                    )
                                    merged_mode = append_res.pagination_mode
                                    if merged_mode is None and res_source_api == "openalex":
                                        if append_res.next_cursor:
                                            merged_mode = "cursor"
                                        elif append_res.next_page is not None:
                                            merged_mode = "page"
                                    merged_total_available = max(
                                        int(live_ckpt_now.total_available or 0),
                                        int(append_res.total_available or 0),
                                    )

                                    merged_ckpt = resume_checkpoint(
                                        live_ckpt_now,
                                        new_papers=append_res.papers,
                                        next_cursor=append_res.next_cursor,
                                        next_page=append_res.next_page,
                                        pagination_per_page=append_res.pagination_per_page,
                                        pagination_mode=merged_mode,
                                        has_more_results=merged_has_more,
                                        pagination_exhausted_reason=append_res.pagination_exhausted_reason,
                                        source_api=res_source_api,
                                        total_available=merged_total_available,
                                        auto_start=False,
                                    )
                                    preserved_sl: Set[str] = set(
                                        st.session_state.get("lit_shortlist_ids", set())
                                    )
                                    sync_shortlist_flags(
                                        merged_ckpt.entries,
                                        preserved_sl,
                                        merged_ckpt,
                                    )
                                    st.session_state["lit_checkpoint"] = merged_ckpt
                                    st.session_state["lit_entries"] = list(merged_ckpt.entries)
                                    st.session_state["lit_shortlist_ids"] = preserved_sl

                                    prev_meta = dict(st.session_state.get("lit_search_meta") or {})
                                    prev_s2 = max(0, int(prev_meta.get("backfilled_s2_count") or 0))
                                    prev_epmc = max(
                                        0, int(prev_meta.get("backfilled_epmc_count") or 0)
                                    )
                                    prev_dups = max(
                                        0, int(prev_meta.get("duplicates_skipped") or 0)
                                    )
                                    merged_resolved = dict(prev_meta.get("resolved_sources") or {})
                                    merged_resolved.update(append_res.resolved_sources or {})
                                    merged_unresolved = list(
                                        dict.fromkeys(
                                            list(prev_meta.get("unresolved_journals") or [])
                                            + list(append_res.unresolved_journals or [])
                                        )
                                    )
                                    st.session_state["lit_search_meta"] = {
                                        "total_available": merged_total_available,
                                        "resolved_sources": merged_resolved,
                                        "unresolved_journals": merged_unresolved,
                                        "backfill_enabled": bool(
                                            prev_meta.get("backfill_enabled", False)
                                            or append_backfill
                                        ),
                                        "backfilled_s2_count": prev_s2
                                        + max(0, int(append_res.backfilled_s2_count or 0)),
                                        "backfilled_epmc_count": prev_epmc
                                        + max(0, int(append_res.backfilled_epmc_count or 0)),
                                        "duplicates_skipped": prev_dups
                                        + max(0, int(append_res.duplicates_skipped or 0)),
                                        "source_api": res_source_api,
                                        "warnings": list(append_res.warnings or []),
                                        "search_failed": False,
                                    }

                                    bump_tab1_table_editor_rev()
                                    added_count = len(merged_ckpt.entries) - before_count
                                    added_with_abs = max(
                                        0, merged_ckpt.total_with_abstract - before_with_abs
                                    )
                                    if added_count > 0:
                                        st.session_state[APPEND_FLASH_KEY] = (
                                            "success",
                                            t(
                                                "tab1_append_success",
                                                added=added_count,
                                                added_with_abs=added_with_abs,
                                                total=len(merged_ckpt.entries),
                                                total_avail=max(
                                                    merged_total_available,
                                                    len(merged_ckpt.entries),
                                                ),
                                            ),
                                        )
                                    else:
                                        st.session_state[APPEND_FLASH_KEY] = (
                                            "info",
                                            t(
                                                "tab1_append_no_new",
                                                total=len(merged_ckpt.entries),
                                            ),
                                        )
                                    st.rerun()

        # Display Phase A metadata diagnostics and warnings when available
        search_meta: Dict[str, Any] = st.session_state.get("lit_search_meta") or {}
        search_failed_meta = bool(search_meta.get("search_failed"))
        resolved_sources = search_meta.get("resolved_sources") or {}
        unresolved_journals = search_meta.get("unresolved_journals") or []
        search_warnings = [
            redact_api_keys(
                str(w), extra_secrets=(gemini_api_key, openalex_api_key)
            ).strip()
            for w in (search_meta.get("warnings") or [])
            if str(w).strip()
        ]
        if search_failed_meta and not (st.session_state.get("lit_entries") or []):
            st.warning(
                t("tab1_search_unavailable_body"),
                title=t("tab1_search_unavailable_title"),
                icon=":material/cloud_off:",
            )
        if resolved_sources:
            resolved_str = ", ".join(f"{name} ({sid})" for name, sid in resolved_sources.items())
            st.caption(t("tab1_search_resolved_journals", journals=resolved_str))
        if unresolved_journals:
            st.caption(t("tab1_search_unresolved_journals", journals=", ".join(unresolved_journals)))
        has_backfill_meta = (
            "backfilled_s2_count" in search_meta or "backfilled_epmc_count" in search_meta
        )
        backfill_enabled_meta = search_meta.get("backfill_enabled", True)
        s2_recovered = max(0, int(search_meta.get("backfilled_s2_count") or 0))
        epmc_recovered = max(0, int(search_meta.get("backfilled_epmc_count") or 0))
        total_recovered = s2_recovered + epmc_recovered
        if not search_failed_meta and has_backfill_meta and (backfill_enabled_meta or total_recovered > 0):
            st.caption(
                t(
                    "tab1_search_backfill_summary",
                    total=total_recovered,
                    s2=s2_recovered,
                    epmc=epmc_recovered,
                )
            )
        if search_warnings:
            if len(search_warnings) == 1:
                warn_body = escape_markdown_text(search_warnings[0])
            else:
                warn_body = "\n".join(f"- {escape_markdown_text(w)}" for w in search_warnings)
            st.warning(
                warn_body,
                title=t("tab1_search_warnings_title", count=len(search_warnings)),
                icon=":material/warning:",
            )

    # -------------------------------------------------------------------------
    # Sync Entries & Checkpoint Snapshot
    # -------------------------------------------------------------------------
    entries: List[LiteratureScoutEntry] = st.session_state.get("lit_entries") or []
    checkpoint: Optional[SweepCheckpoint] = st.session_state.get("lit_checkpoint")
    shortlist_ids: Set[str] = set(st.session_state.get("lit_shortlist_ids", set()))

    # Keep shortlist flags consistent across entries & checkpoint
    if entries:
        sync_shortlist_flags(entries, shortlist_ids, checkpoint)

    # -------------------------------------------------------------------------
    # Step 2: Abstract Screening Controls & Saved Progress (.json)
    # -------------------------------------------------------------------------
    has_api_key = bool((gemini_api_key or "").strip())

    with st.container(border=True):
        st.markdown(f"**:material/bolt: {t('tab1_sweep_section')}**")

        if not has_api_key:
            with st.container(key="t1_step2_api_callout"):
                callout_msg_col, callout_btn_col = st.columns(
                    [3.6, 1.4], vertical_alignment="center"
                )
                with callout_msg_col:
                    st.info(
                        t("tab1_step2_api_callout_body"),
                        title=t("tab1_step2_api_callout_title"),
                        icon=":material/key:",
                    )
                with callout_btn_col:
                    st.link_button(
                        t("tab1_step2_api_callout_btn"),
                        GOOGLE_AI_STUDIO_KEY_URL,
                        key="t1_step2_get_free_key_btn",
                        icon=":material/open_in_new:",
                        type="primary",
                        width="stretch",
                    )

        cfg_c1, cfg_c2, cfg_c3 = st.columns([1.4, 1.4, 1.0], vertical_alignment="bottom")
        with cfg_c1:
            batch_labels = {
                5: t("tab1_batch_5"),
                10: t("tab1_batch_10"),
                15: t("tab1_batch_15"),
            }
            batch_size = lang_selectbox(
                t("tab1_batch_size"),
                options=list(ALLOWED_BATCH_SIZES),
                canonical_key="t1_batch_size",
                lang=lang,
                format_func=lambda b: batch_labels.get(b, str(b)),
                disabled=bool(st.session_state.get("lit_sweep_active", False)),
                persist_state="session",
            )
        with cfg_c2:
            max_llm_reqs_input = st.number_input(
                t("tab1_max_requests"),
                min_value=0,
                max_value=10000,
                step=10,
                help=t("tab1_max_requests_help"),
                key="t1_max_llm_requests",
                disabled=bool(st.session_state.get("lit_sweep_active", False)),
                persist_state="session",
            )
        with cfg_c3:
            chunk_batches = st.number_input(
                t("tab1_chunk_batches"),
                min_value=1,
                max_value=20,
                step=1,
                key="t1_chunk_batches",
                disabled=bool(st.session_state.get("lit_sweep_active", False)),
                persist_state="session",
            )

        st.caption(t("tab1_sweep_help", chunk=int(chunk_batches)))
        st.caption(t("tab1_sweep_resume_hint"))
        if has_api_key:
            st.caption(f":material/key: {t('tab1_sweep_live_note', model=tier1_model)}")
        else:
            st.caption(f":material/offline_bolt: {t('tab1_sweep_offline_note')}")

        # Ensure an exportable checkpoint snapshot exists whenever papers are loaded
        export_ckpt: Optional[SweepCheckpoint] = checkpoint
        if export_ckpt is None and entries:
            export_ckpt = build_checkpoint_from_entries(
                entries,
                keywords=st.session_state.get("t1_keywords", ""),
                journal_filter=coerce_str_list(st.session_state.get("t1_journals", "")),
                year_from=None if all_years else int(year_from_val),
                year_to=None if all_years else int(year_to_val),
                batch_size=int(batch_size),
                max_llm_requests=int(max_llm_reqs_input) if int(max_llm_reqs_input) > 0 else None,
                require_abstract=bool(st.session_state.get("t1_require_abstract", False)),
                sort=sort_choice,
            )

        pending_papers = get_pending_papers(export_ckpt) if export_ckpt is not None else []
        is_running = bool(st.session_state.get("lit_sweep_active", False))

        with st.container(horizontal=True, vertical_alignment="center"):
            start_clicked = st.button(
                t("tab1_btn_extract"),
                type="primary",
                icon=":material/play_arrow:",
                key="t1_start_sweep_btn",
                disabled=(not entries) or is_running or (len(pending_papers) == 0),
            )
            st.button(
                t("tab1_btn_pause"),
                icon=":material/pause:",
                key="t1_pause_sweep_btn",
                on_click=_pause_sweep_cb,
                disabled=not is_running,
            )
            st.button(
                t("tab1_btn_stop"),
                icon=":material/stop:",
                key="t1_stop_sweep_btn",
                on_click=_stop_sweep_cb,
                disabled=not is_running,
            )

            if export_ckpt is not None:
                st.download_button(
                    t("tab1_btn_save_ckpt"),
                    data=_make_checkpoint_download_callable(export_ckpt),
                    file_name="li_scout_sweep_checkpoint.json",
                    mime="application/json",
                    icon=":material/download:",
                    key="t1_save_ckpt_btn",
                )
            else:
                st.button(
                    t("tab1_btn_save_ckpt"),
                    icon=":material/download:",
                    key="t1_save_ckpt_disabled_btn",
                    disabled=True,
                )

            with st.popover(t("tab1_btn_load_ckpt"), icon=":material/upload_file:"):
                uploaded_ckpt = st.file_uploader(
                    t("tab1_ckpt_upload_label"),
                    type=["json"],
                    key="t1_ckpt_uploader",
                )
                if st.button(
                    t("tab1_ckpt_apply_btn"),
                    type="primary",
                    icon=":material/restore:",
                    key="t1_ckpt_apply_btn",
                    disabled=uploaded_ckpt is None,
                    width="stretch",
                ):
                    if uploaded_ckpt is not None:
                        try:
                            loaded_ckpt = load_checkpoint_json(uploaded_ckpt.getvalue())
                            _clear_tab1_card_toggle_keys()
                            st.session_state.pop("t1_cards_pagination", None)
                            st.session_state.pop(APPEND_FLASH_KEY, None)
                            st.session_state.pop(SEARCH_FLASH_KEY, None)
                            bump_tab1_table_editor_rev()
                            st.session_state["lit_checkpoint"] = loaded_ckpt
                            st.session_state["lit_entries"] = list(loaded_ckpt.entries)
                            st.session_state["lit_search_meta"] = (
                                {
                                    "total_available": loaded_ckpt.total_available,
                                    "source_api": loaded_ckpt.source_api,
                                    "search_failed": False,
                                }
                                if (
                                    loaded_ckpt.total_available > 0
                                    or loaded_ckpt.source_api != "openalex"
                                )
                                else {}
                            )
                            restored_sl = {
                                e.paper.paper_id
                                for e in loaded_ckpt.entries
                                if e.shortlisted or e.paper.shortlisted
                            }
                            st.session_state["lit_shortlist_ids"] = restored_sl
                            st.session_state["lit_sweep_active"] = False
                            st.session_state["lit_stop_requested"] = False
                            restored_sort = (
                                loaded_ckpt.query.sort
                                if loaded_ckpt.query.sort in ("relevance", "date", "citations")
                                else "relevance"
                            )
                            sync_fields: Dict[str, Any] = {
                                "t1_keywords": loaded_ckpt.query.keywords,
                                "t1_journals": ", ".join(loaded_ckpt.query.journal_filter),
                                "t1_all_years": (
                                    loaded_ckpt.query.year_from is None
                                    and loaded_ckpt.query.year_to is None
                                ),
                                "t1_sort": restored_sort,
                                "t1_batch_size": (
                                    loaded_ckpt.query.batch_size
                                    if loaded_ckpt.query.batch_size in ALLOWED_BATCH_SIZES
                                    else DEFAULT_BATCH_SIZE
                                ),
                                "t1_max_llm_requests": loaded_ckpt.query.max_llm_requests or 0,
                                "t1_require_abstract": bool(loaded_ckpt.query.require_abstract),
                                "t1_filter_text": "",
                                "t1_filter_min_score": 0.0,
                                "t1_filter_shortlist_only": False,
                            }
                            if loaded_ckpt.query.year_from is not None:
                                sync_fields["t1_year_from"] = loaded_ckpt.query.year_from
                            if loaded_ckpt.query.year_to is not None:
                                sync_fields["t1_year_to"] = loaded_ckpt.query.year_to
                            st.session_state["_t1_pending_query_sync"] = sync_fields
                            st.session_state["_t1_ckpt_flash_msg"] = t(
                                "tab1_ckpt_loaded_msg",
                                total=len(loaded_ckpt.entries),
                                done=len(loaded_ckpt.processed_paper_ids),
                                shortlisted=len(restored_sl),
                            )
                            st.rerun()
                        except Exception as exc:
                            st.error(
                                t(
                                    "tab1_ckpt_error_msg",
                                    error=escape_markdown_text(
                                        redact_api_keys(str(exc), extra_secrets=(gemini_api_key,))
                                    ),
                                )
                            )

        flash_msg = st.session_state.pop("_t1_ckpt_flash_msg", None)
        if flash_msg:
            st.success(flash_msg)

        if start_clicked and export_ckpt is not None:
            # Update query batch size & budget and resume checkpoint
            active_ckpt = resume_checkpoint(export_ckpt)
            active_ckpt.query.batch_size = int(batch_size)
            active_ckpt.query.max_llm_requests = (
                int(max_llm_reqs_input) if int(max_llm_reqs_input) > 0 else None
            )
            st.session_state["lit_checkpoint"] = active_ckpt
            st.session_state["lit_entries"] = list(active_ckpt.entries)
            st.session_state["lit_sweep_active"] = True
            st.session_state["lit_stop_requested"] = False
            st.rerun()

        # Live Progress & Status Banner
        if export_ckpt is not None and entries:
            eligible = max(export_ckpt.total_with_abstract, 0)
            done = sum(1 for e in entries if e.extraction is not None)
            skipped_empty = max(0, len(entries) - eligible)
            progress_ratio = min(1.0, done / eligible) if eligible > 0 else 1.0
            status_label = _sweep_status_label(export_ckpt.status, lang)
            st.progress(
                progress_ratio,
                text=(
                    f"[{status_label}] "
                    + t(
                        "tab1_sweep_progress_label",
                        done=done,
                        eligible=eligible,
                        skipped=skipped_empty,
                        reqs=export_ckpt.llm_requests_used,
                    )
                ),
            )
            fallback_count = sum(
                1
                for e in entries
                if e.extraction is not None
                and e.extraction.extraction_method == "heuristic_fallback"
            )
            fallback_reasons = collect_fallback_reasons(
                entries,
                export_ckpt,
                extra_secrets=(gemini_api_key,),
            )
            last_error_text = redact_api_keys(
                export_ckpt.last_error or "",
                extra_secrets=(gemini_api_key,),
            ).strip()

            if is_running:
                st.info(
                    t("tab1_sweep_running_banner", done=done, eligible=eligible),
                    icon=":material/autorenew:",
                )
            elif export_ckpt.status == SweepStatus.QUOTA_PAUSED:
                st.warning(
                    t("tab1_sweep_quota_banner", done=done),
                    icon=":material/warning:",
                )
            elif export_ckpt.status == SweepStatus.PAUSED:
                st.info(
                    t("tab1_sweep_paused_banner", done=done, eligible=eligible),
                    icon=":material/pause_circle:",
                )
            elif export_ckpt.status == SweepStatus.STOPPED:
                if last_error_text:
                    st.error(
                        f"{escape_markdown_text(last_error_text)}\n\n"
                        f"{t('tab1_sweep_stopped_banner', done=done, eligible=eligible)}",
                        icon=":material/error:",
                    )
                else:
                    st.info(
                        t("tab1_sweep_stopped_banner", done=done, eligible=eligible),
                        icon=":material/stop_circle:",
                    )
            elif export_ckpt.status == SweepStatus.COMPLETED and eligible > 0:
                if fallback_count > 0 or last_error_text:
                    st.info(
                        t("tab1_sweep_done_banner", done=done, eligible=eligible),
                        icon=":material/info:",
                    )
                else:
                    st.success(
                        t("tab1_sweep_done_banner", done=done, eligible=eligible),
                        icon=":material/check_circle:",
                    )

            # Surface heuristic-fallback warnings (with real plain-English reasons) and `last_error`
            if not is_running:
                if fallback_count > 0:
                    fb_banner = t("tab1_sweep_fallback_banner", fallback=fallback_count, done=done)
                    if fallback_reasons:
                        reasons_escaped = escape_markdown_text("; ".join(fallback_reasons))
                        fb_banner = (
                            f"{fb_banner}\n\n"
                            f"**{t('tab1_sweep_fallback_reasons_label')}:** {reasons_escaped}"
                        )
                    st.warning(fb_banner, icon=":material/warning:")
                if last_error_text and export_ckpt.status in (
                    SweepStatus.PAUSED,
                    SweepStatus.QUOTA_PAUSED,
                    SweepStatus.COMPLETED,
                ):
                    err_msg = t(
                        "tab1_sweep_last_error_banner",
                        error=escape_markdown_text(last_error_text),
                    )
                    if export_ckpt.status == SweepStatus.QUOTA_PAUSED:
                        st.error(err_msg, icon=":material/error:")
                    else:
                        st.warning(err_msg, icon=":material/warning:")

            # Contextual recovery actions: Retry fallback papers with Gemini & optional offline scoring
            show_retry_fallback = has_api_key and fallback_count > 0
            show_score_offline = (
                not is_running
                and has_api_key
                and len(pending_papers) > 0
                and export_ckpt.status in (SweepStatus.PAUSED, SweepStatus.QUOTA_PAUSED)
            )
            if show_retry_fallback or show_score_offline:
                retry_fallback_clicked = False
                score_offline_clicked = False
                with st.container(horizontal=True, vertical_alignment="center"):
                    if show_retry_fallback:
                        retry_fallback_clicked = st.button(
                            t("tab1_btn_retry_fallback", count=fallback_count),
                            icon=":material/refresh:",
                            key="t1_retry_fallback_btn",
                            disabled=is_running,
                        )
                    if show_score_offline:
                        score_offline_clicked = st.button(
                            t("tab1_btn_score_remaining_offline", count=len(pending_papers)),
                            icon=":material/rule:",
                            key="t1_score_remaining_offline_btn",
                        )

                if retry_fallback_clicked:
                    retry_ckpt, reset_count = reset_fallback_papers_for_retry(export_ckpt)
                    if reset_count > 0:
                        retry_ckpt.query.batch_size = int(batch_size)
                        retry_ckpt.query.max_llm_requests = (
                            int(max_llm_reqs_input) if int(max_llm_reqs_input) > 0 else None
                        )
                        _clear_tab1_card_toggle_keys()
                        bump_tab1_table_editor_rev()
                        st.session_state["lit_checkpoint"] = retry_ckpt
                        st.session_state["lit_entries"] = list(retry_ckpt.entries)
                        sync_shortlist_flags(
                            st.session_state["lit_entries"],
                            set(st.session_state.get("lit_shortlist_ids", set())),
                            retry_ckpt,
                        )
                        st.session_state["lit_sweep_active"] = True
                        st.session_state["lit_stop_requested"] = False
                        st.rerun()

                if score_offline_clicked:
                    offline_ckpt, scored_count = score_remaining_with_offline_rules(export_ckpt)
                    if scored_count > 0:
                        bump_tab1_table_editor_rev()
                        st.session_state["lit_checkpoint"] = offline_ckpt
                        st.session_state["lit_entries"] = list(offline_ckpt.entries)
                        sync_shortlist_flags(
                            st.session_state["lit_entries"],
                            set(st.session_state.get("lit_shortlist_ids", set())),
                            offline_ckpt,
                        )
                        st.session_state["lit_sweep_active"] = False
                        st.session_state["lit_stop_requested"] = False
                        st.session_state["_t1_ckpt_flash_msg"] = t(
                            "tab1_offline_scored_toast",
                            count=scored_count,
                        )
                        st.rerun()

    # -------------------------------------------------------------------------
    # Empty State Guard
    # -------------------------------------------------------------------------
    if not entries:
        st.info(t("common_no_data"))
        return

    # -------------------------------------------------------------------------
    # Global Lab, PI, Country & Publication Velocity Radar (0 LLM Cost)
    # -------------------------------------------------------------------------
    radar = compute_radar_metrics(entries, top_n=10)
    triaged_pct = (
        int(round(100.0 * radar.triaged_count / radar.with_abstract_count))
        if radar.with_abstract_count > 0
        else 0
    )

    st.markdown(f"### :material/radar: {t('tab1_radar_title')}")
    st.caption(t("tab1_radar_zero_cost"))

    kpi_cols = st.columns(4)
    kpi_cols[0].metric(
        t("tab1_kpi_fetched"),
        f"{len(entries):,}",
        delta=t("tab1_kpi_fetched_sub", with_abs=radar.with_abstract_count),
        delta_color="off",
        border=True,
        height="stretch",
    )
    kpi_cols[1].metric(
        t("tab1_kpi_triaged"),
        f"{radar.triaged_count:,}",
        delta=t("tab1_kpi_triaged_sub", pct=triaged_pct),
        delta_color="off",
        border=True,
        height="stretch",
    )
    kpi_cols[2].metric(
        t("tab1_kpi_labs"),
        f"{radar.unique_institutions:,}",
        delta=t(
            "tab1_kpi_labs_sub",
            insts=radar.unique_institutions,
            countries=radar.unique_countries,
        ),
        delta_color="off",
        border=True,
        height="stretch",
    )
    kpi_cols[3].metric(
        t("tab1_kpi_shortlisted"),
        f"{radar.shortlisted_count:,}",
        delta=t("tab1_kpi_shortlisted_sub", oa=radar.shortlisted_oa_count),
        delta_color="off",
        border=True,
        height="stretch",
    )

    chart_height = 320
    chart_alts = build_radar_chart_alts(radar, lang)
    row1_c1, row1_c2 = st.columns(2)
    with row1_c1:
        with st.container(border=True):
            st.markdown(f"**{t('tab1_chart_institutions')}**")
            if radar.institutions_df.empty:
                st.caption(t("tab1_chart_no_data"))
            else:
                st.echarts_chart(
                    _build_horizontal_bar_spec(
                        radar.institutions_df,
                        category_col="institution",
                        value_col="papers",
                        series_name=t("tab1_chart_col_papers"),
                        tooltip_cols=["papers", "citations", "shortlisted"],
                    ),
                    height=chart_height,
                    key="t1_chart_institutions",
                    alt=chart_alts["institutions"],
                )

    with row1_c2:
        with st.container(border=True):
            st.markdown(f"**{t('tab1_chart_pis')}**")
            if radar.pis_df.empty:
                st.caption(t("tab1_chart_no_data"))
            else:
                st.echarts_chart(
                    _build_horizontal_bar_spec(
                        radar.pis_df,
                        category_col="pi",
                        value_col="papers",
                        series_name=t("tab1_chart_col_papers"),
                        tooltip_cols=["papers", "citations", "primary_institution"],
                    ),
                    height=chart_height,
                    key="t1_chart_pis",
                    alt=chart_alts["pis"],
                )

    row2_c1, row2_c2 = st.columns(2)
    with row2_c1:
        with st.container(border=True):
            st.markdown(f"**{t('tab1_chart_countries')}**")
            if radar.countries_df.empty:
                st.caption(t("tab1_chart_no_data"))
            else:
                st.echarts_chart(
                    _build_country_bar_spec(
                        radar.countries_df,
                        series_name=t("tab1_chart_col_papers"),
                    ),
                    height=chart_height,
                    key="t1_chart_countries",
                    alt=chart_alts["countries"],
                )

    with row2_c2:
        with st.container(border=True):
            st.markdown(f"**{t('tab1_chart_velocity')}**")
            if radar.velocity_df.empty:
                st.caption(t("tab1_chart_no_data"))
            else:
                st.echarts_chart(
                    _build_velocity_combo_spec(
                        radar.velocity_df,
                        papers_label=t("tab1_chart_col_papers"),
                        cumulative_label=t("tab1_chart_col_cumulative"),
                    ),
                    height=chart_height,
                    key="t1_chart_velocity",
                    alt=chart_alts["velocity"],
                )

    # -------------------------------------------------------------------------
    # Screened Papers & Shortlist
    # -------------------------------------------------------------------------
    st.markdown(f"### :material/library_books: {t('tab1_deck_title')}")
    st.caption(t("tab1_score_legend"))

    flt_c1, flt_c2, flt_c3, flt_c4 = st.columns([2.4, 1.3, 1.3, 1.2], vertical_alignment="bottom")
    with flt_c1:
        filter_text = st.text_input(
            t("tab1_filter_text_label"),
            placeholder=t("tab1_filter_text_placeholder"),
            key="t1_filter_text",
            persist_state="session",
        )
    with flt_c2:
        min_score = st.slider(
            t("tab1_filter_min_score"),
            min_value=0.0,
            max_value=10.0,
            step=0.5,
            help=t("tab1_filter_min_score_help"),
            key="t1_filter_min_score",
            persist_state="session",
        )
    with flt_c3:
        deck_sort_labels = {
            "relevance": t("tab1_sort_opt_relevance"),
            "citations": t("tab1_sort_opt_citations"),
            "year": t("tab1_sort_opt_year"),
        }
        deck_sort = lang_selectbox(
            t("tab1_filter_sort_label"),
            options=list(deck_sort_labels.keys()),
            canonical_key="t1_filter_sort",
            lang=lang,
            format_func=lambda k: deck_sort_labels[k],
            persist_state="session",
        )
    with flt_c4:
        shortlist_only = st.toggle(
            t("tab1_filter_shortlist_only"),
            key="t1_filter_shortlist_only",
            persist_state="session",
        )

    top5_done = are_top_papers_shortlisted(entries, shortlist_ids)
    bar_left, bar_right = st.columns([2.2, 1.8], vertical_alignment="center")
    with bar_left:
        with st.container(horizontal=True, vertical_alignment="center"):
            st.button(
                t("tab1_shortlist_top5_done_label") if top5_done else t("tab1_shortlist_top5_btn"),
                icon=SHORTLIST_TOP5_DONE_ICON if top5_done else ":material/star:",
                help=t("tab1_shortlist_top5_done_help") if top5_done else None,
                on_click=_shortlist_top5_cb,
                key="t1_shortlist_top5_btn",
                disabled=top5_done,
            )
            st.button(
                t("tab1_shortlist_clear_btn"),
                icon=":material/deselect:",
                on_click=_clear_shortlist_cb,
                key="t1_shortlist_clear_btn",
                disabled=radar.shortlisted_count == 0,
            )
    with bar_right:
        view_labels = {
            "cards": t("tab1_view_cards"),
            "table": t("tab1_view_table"),
        }
        view_mode = lang_segmented_control(
            t("tab1_view_mode_label"),
            options=list(view_labels.keys()),
            canonical_key="t1_view_mode",
            lang=lang,
            format_func=lambda k: view_labels[k],
            label_visibility="collapsed",
            persist_state="session",
        )

    filtered_entries = filter_and_sort_entries(
        entries,
        text_query=filter_text,
        min_score=float(min_score),
        shortlisted_only=bool(shortlist_only),
        sort_by=deck_sort,
    )

    st.caption(
        t(
            "tab1_showing_count",
            shown=len(filtered_entries),
            total=len(entries),
            shortlisted=radar.shortlisted_count,
        )
    )

    missing_abs_count, partial_abs_count = summarize_abstract_quality(entries)
    abstract_summary_warn = format_abstract_quality_summary_warning(
        missing_abs_count,
        partial_abs_count,
        lang=lang,
    )
    if abstract_summary_warn:
        st.warning(abstract_summary_warn, icon=":material/warning:")

    if not filtered_entries:
        st.info(t("tab1_no_filter_matches"))
    elif view_mode == "table":
        _render_literature_table_editor(filtered_entries, entries, checkpoint, lang)
    else:
        _render_literature_cards(filtered_entries, lang)

    # -------------------------------------------------------------------------
    # Chunked st.rerun() Auto-Sweep Stepper (Runs AFTER rendering live UI)
    # -------------------------------------------------------------------------
    if st.session_state.get("lit_sweep_active", False):
        live_ckpt: Optional[SweepCheckpoint] = st.session_state.get("lit_checkpoint")
        if live_ckpt is None or not get_pending_papers(live_ckpt):
            st.session_state["lit_sweep_active"] = False
            st.rerun()
        else:
            effective_batches = max(1, int(chunk_batches))
            done_before = sum(1 for e in live_ckpt.entries if e.extraction is not None)
            eligible_total = max(live_ckpt.total_with_abstract, 0)
            extractor = Tier1AbstractExtractor(
                api_key=(gemini_api_key or "").strip() or None,
                model_name=tier1_model,
                batch_size=int(batch_size),
                initial_last_request_ts=st.session_state.get("lit_pacer_last_request_ts"),
            )
            max_reqs_limit = int(max_llm_reqs_input) if int(max_llm_reqs_input) > 0 else None

            with st.status(
                t(
                    "tab1_sweep_chunk_status",
                    done=done_before,
                    eligible=eligible_total,
                    batches=effective_batches,
                ),
                state="running",
                expanded=False,
            ) as sweep_status:
                def _on_batch_progress(
                    done_count: int,
                    total_count: int,
                    ckpt_snapshot: SweepCheckpoint,
                ) -> None:
                    # Commit each finished batch & pacer timestamp immediately so mid-chunk stops preserve state
                    if extractor.last_request_ts is not None:
                        st.session_state["lit_pacer_last_request_ts"] = extractor.last_request_ts
                    st.session_state["lit_checkpoint"] = ckpt_snapshot
                    st.session_state["lit_entries"] = list(ckpt_snapshot.entries)
                    sync_shortlist_flags(
                        st.session_state["lit_entries"],
                        set(st.session_state.get("lit_shortlist_ids", set())),
                        ckpt_snapshot,
                    )
                    st.caption(
                        t(
                            "tab1_sweep_chunk_progress_step",
                            done=done_count,
                            eligible=total_count,
                            reqs=ckpt_snapshot.llm_requests_used,
                        )
                    )

                try:
                    updated_ckpt = extractor.run_sweep_chunk(
                        live_ckpt,
                        max_batches=effective_batches,
                        track=active_track,
                        max_llm_requests=max_reqs_limit,
                        stop_check=lambda: bool(st.session_state.get("lit_stop_requested", False)),
                        progress_callback=_on_batch_progress,
                    )
                finally:
                    if extractor.last_request_ts is not None:
                        st.session_state["lit_pacer_last_request_ts"] = extractor.last_request_ts
                sweep_status.update(
                    state="error" if updated_ckpt.last_error else "complete",
                )

            st.session_state["lit_checkpoint"] = updated_ckpt
            st.session_state["lit_entries"] = list(updated_ckpt.entries)
            sync_shortlist_flags(
                st.session_state["lit_entries"],
                set(st.session_state.get("lit_shortlist_ids", set())),
                updated_ckpt,
            )
            still_running = (
                updated_ckpt.status == SweepStatus.RUNNING
                and bool(get_pending_papers(updated_ckpt))
                and not bool(st.session_state.get("lit_stop_requested", False))
            )
            st.session_state["lit_sweep_active"] = still_running
            st.rerun()


def _render_literature_cards(
    filtered_entries: Sequence[LiteratureScoutEntry],
    lang: str,
) -> None:
    """Render paginated zero-clutter compact cards with per-paper Shortlist toggles."""
    def t(key: str, **kwargs: object) -> str:
        return get_text(key, lang, **kwargs)

    num_pages = max(1, (len(filtered_entries) + CARDS_PER_PAGE - 1) // CARDS_PER_PAGE)
    current_page = 1
    if num_pages > 1:
        if "t1_cards_pagination" in st.session_state:
            try:
                saved_page = int(st.session_state["t1_cards_pagination"])
                if saved_page < 1 or saved_page > num_pages:
                    st.session_state["t1_cards_pagination"] = 1
            except (TypeError, ValueError):
                st.session_state["t1_cards_pagination"] = 1
        with st.container(horizontal_alignment="right"):
            current_page = st.pagination(
                num_pages,
                key="t1_cards_pagination",
                persist_state="session",
            )
    start_idx = (current_page - 1) * CARDS_PER_PAGE
    page_slice = filtered_entries[start_idx : start_idx + CARDS_PER_PAGE]

    field_label_map: Tuple[Tuple[str, str], ...] = (
        ("electrolyte_or_tech_class", t("tab1_field_tech_class")),
        ("cathode_material", t("tab1_field_cathode")),
        ("anode_material", t("tab1_field_anode")),
        ("target_bottleneck", t("tab1_field_bottleneck")),
        ("scale_signal", t("tab1_field_scale")),
    )

    for entry in page_slice:
        paper = entry.paper
        ext = entry.extraction
        is_sl = bool(entry.shortlisted or paper.shortlisted)
        toggle_key = f"t1_sl_{paper.paper_id}"
        if toggle_key not in st.session_state:
            st.session_state[toggle_key] = is_sl

        with st.container(border=True, key=f"t1_card_{paper.paper_id}"):
            hdr_left, hdr_right = st.columns([4.2, 1.4], vertical_alignment="top")
            with hdr_left:
                st.markdown(f"**{escape_markdown_text(format_chem_text(paper.title))}**")
                meta_parts: List[str] = []
                if paper.year:
                    meta_parts.append(str(paper.year))
                if paper.venue:
                    meta_parts.append(paper.venue)
                if paper.last_author_pi:
                    meta_parts.append(f"{t('tab1_pi_label')}: {paper.last_author_pi}")
                if paper.institutions:
                    meta_parts.append(f"{t('tab1_inst_label')}: {paper.institutions[0]}")
                if paper.countries:
                    meta_parts.append("/".join(paper.countries[:2]))
                meta_parts.append(f"{t('tab1_citations_label')}: {paper.citation_count}")
                st.caption(escape_markdown_text(" · ".join(meta_parts)))
            with hdr_right:
                st.toggle(
                    t("tab1_shortlist_toggle"),
                    key=toggle_key,
                    on_change=_toggle_shortlist_cb,
                    args=(paper.paper_id, toggle_key),
                )

            abstract_info = classify_paper_abstract(paper)
            has_pub_link = has_publisher_doi_link(paper)

            # Zero-clutter Tier 1 triage summary (only non-null reported fields rendered)
            if ext is not None:
                reported = ext.reported_fields()
                score_val = ext.relevance_score
                score_color = "green" if score_val >= 8.5 else ("blue" if score_val >= 6.5 else "orange")
                badge_label = escape_badge_text(f"{t('tab1_relevance_label')} {score_val:.1f}/10")
                badges: List[str] = [f":{score_color}-badge[{badge_label}]"]
                if ext.extraction_method == "heuristic_fallback":
                    fb_badge_label = escape_badge_text(t("tab1_card_fallback_badge"))
                    badges.append(f":orange-badge[:material/rule: {fb_badge_label}]")
                if abstract_info.status == "partial":
                    partial_badge_label = escape_badge_text(t("tab1_partial_abstract_badge"))
                    badges.append(f":orange-badge[:material/warning: {partial_badge_label}]")
                for field_key, field_label in field_label_map:
                    val = reported.get(field_key)
                    if val:
                        safe_val = escape_markdown_text(format_chem_text(val))
                        badges.append(f"**{field_label}:** {safe_val}")
                st.markdown(" &nbsp;|&nbsp; ".join(badges))
                headline = reported.get("headline_claim")
                if headline:
                    st.markdown(
                        format_markdown_blockquote(
                            format_chem_text(headline),
                            lead_markdown=f"**{t('tab1_field_claim')}:** ",
                        )
                    )
                if ext.extraction_method == "heuristic_fallback" and ext.fallback_reason:
                    safe_reason = escape_markdown_text(redact_api_keys(ext.fallback_reason))
                    st.caption(t("tab1_card_fallback_reason", reason=safe_reason))
            elif abstract_info.status == "missing":
                st.caption(f":material/block: {t('tab1_no_abstract_status')}")
                st.warning(
                    format_missing_abstract_card_warning(
                        has_publisher_link=has_pub_link,
                        lang=lang,
                    ),
                    icon=":material/warning:",
                )
            else:
                if abstract_info.status == "partial":
                    partial_badge_label = escape_badge_text(t("tab1_partial_abstract_badge"))
                    st.markdown(f":orange-badge[:material/warning: {partial_badge_label}]")
                st.caption(f":material/hourglass_empty: {t('tab1_not_triaged_badge')}")

            # Links & Collapsible Abstract
            link_items: List[Tuple[str, str]] = []
            if paper.open_access_pdf_url and paper.open_access_pdf_url.strip():
                link_items.append((t("tab1_oa_pdf_link"), paper.open_access_pdf_url.strip()))
            if paper.landing_page_url and paper.landing_page_url.strip():
                link_items.append((t("tab1_doi_link"), paper.landing_page_url.strip()))
            elif paper.doi and paper.doi.strip():
                doi_clean = paper.doi.strip()
                doi_url = (
                    doi_clean
                    if doi_clean.startswith(("http://", "https://"))
                    else f"https://doi.org/{doi_clean}"
                )
                link_items.append((t("tab1_doi_link"), doi_url))

            if link_items:
                with st.container(horizontal=True):
                    for lbl, url in link_items:
                        st.link_button(lbl, url, icon=":material/open_in_new:")

            if abstract_info.status != "missing":
                with persistent_expander(
                    t("tab1_abstract_expander"),
                    key=f"t1_abstract_exp_{paper.paper_id}",
                ):
                    if abstract_info.status == "partial":
                        st.warning(
                            format_partial_abstract_expander_warning(
                                is_rsc=abstract_info.is_rsc,
                                has_publisher_link=has_pub_link,
                                lang=lang,
                            ),
                            icon=":material/warning:",
                        )
                    st.text(format_chem_text(paper.abstract), width="stretch")


def _render_literature_table_editor(
    filtered_entries: Sequence[LiteratureScoutEntry],
    all_entries: List[LiteratureScoutEntry],
    checkpoint: Optional[SweepCheckpoint],
    lang: str,
) -> None:
    """Render an interactive compact table allowing rapid multi-row Shortlist toggling."""
    def t(key: str, **kwargs: object) -> str:
        return get_text(key, lang, **kwargs)

    rows: List[Dict[str, Any]] = []
    ordered_ids: List[str] = []
    shown_shortlisted = 0
    for entry in filtered_entries:
        paper = entry.paper
        ext = entry.extraction
        is_sl = bool(entry.shortlisted or paper.shortlisted)
        if is_sl:
            shown_shortlisted += 1
        ordered_ids.append(paper.paper_id)
        rows.append(
            {
                "shortlist": is_sl,
                "score": round(ext.relevance_score, 1) if ext is not None else None,
                "scoring": format_extraction_method_label(
                    ext,
                    lang,
                    has_abstract=has_usable_abstract(paper.abstract),
                ),
                "year": paper.year,
                "title": format_chem_text(paper.title),
                "pi": paper.last_author_pi or "",
                "institution": paper.institutions[0] if paper.institutions else "",
                "venue": paper.venue or "",
                "tech_class": format_chem_text(ext.electrolyte_or_tech_class or "") if ext is not None else "",
                "scale_signal": format_chem_text(ext.scale_signal or "") if ext is not None else "",
                "citations": paper.citation_count,
                "pdf_url": resolve_paper_link_url(paper),
            }
        )

    df = pd.DataFrame(rows)
    if "pdf_url" in df.columns:
        df["pdf_url"] = df["pdf_url"].astype("object")

    editor_rev = int(st.session_state.get("t1_table_editor_rev", 0))
    editor_key = build_table_editor_key(ordered_ids, rev=editor_rev, lang=lang)
    render_table_double_click_hint(lang=lang)
    edited_df = st.data_editor(
        df,
        key=editor_key,
        hide_index=True,
        width="stretch",
        alt=t(
            "tab1_table_alt_dynamic",
            shown=len(filtered_entries),
            shortlisted=shown_shortlisted,
        ),
        disabled=[
            "score",
            "scoring",
            "year",
            "title",
            "pi",
            "institution",
            "venue",
            "tech_class",
            "scale_signal",
            "citations",
            "pdf_url",
        ],
        column_config={
            "shortlist": st.column_config.CheckboxColumn(t("tab1_col_shortlist"), default=False),
            "score": st.column_config.NumberColumn(
                t("tab1_col_score"),
                help=t("tab1_col_score_help"),
                format="%.1f",
            ),
            "scoring": st.column_config.TextColumn(t("tab1_col_scoring"), width="small"),
            "year": st.column_config.NumberColumn(t("tab1_col_year"), format="%d"),
            "title": st.column_config.TextColumn(t("tab1_col_title"), width="large"),
            "pi": st.column_config.TextColumn(t("tab1_col_pi")),
            "institution": st.column_config.TextColumn(t("tab1_col_institution")),
            "venue": st.column_config.TextColumn(t("tab1_col_venue")),
            "tech_class": st.column_config.TextColumn(t("tab1_col_tech")),
            "scale_signal": st.column_config.TextColumn(t("tab1_col_scale")),
            "citations": st.column_config.NumberColumn(t("tab1_col_citations"), format="%d"),
            "pdf_url": st.column_config.LinkColumn(
                t("tab1_col_pdf_or_doi"),
                display_text=t("tab1_link_pdf_or_doi"),
            ),
        },
    )

    # Sync any table edits back into canonical shortlist state
    current_sl: Set[str] = set(st.session_state.get("lit_shortlist_ids", set()))
    changed = False
    added_count = 0
    for pid, checked in zip(ordered_ids, edited_df["shortlist"].tolist()):
        flag = bool(checked)
        if flag and pid not in current_sl:
            current_sl.add(pid)
            st.session_state.pop(f"t1_sl_{pid}", None)
            added_count += 1
            changed = True
        elif not flag and pid in current_sl:
            current_sl.remove(pid)
            st.session_state.pop(f"t1_sl_{pid}", None)
            changed = True

    if changed:
        st.session_state["lit_shortlist_ids"] = current_sl
        sync_shortlist_flags(all_entries, current_sl, checkpoint)
        if added_count > 0:
            _queue_shortlist_toast(added_count, lang=lang)
        st.rerun()
