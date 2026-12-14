"""
Tab 3 UI: Patent Landscape & Paper-to-Patent Intelligence.

Provides:
- 100% standalone Lens.org & Google Patents CSV/JSON multi-file ingestion with auto-detection,
  plus one-click Demo QSE / Demo SSB / Google Patents loaders.
- Interactive IPC/CPC preset chips (`H01M 10/052`, `0562`, `0565`, `0567`, `0568`, `0569`)
  that scope Simple Family deduplication, assignee normalization, and white-space matrices.
- Theme-native Apache ECharts visualizations for Unique Patent Families per Year,
  Normalized Assignee Organization Categories, and the Assignee × CPC Sub-Technology
  White-Space Heatmap (with white-space opportunity rankings).
- Deduplicated Simple Families explorer table and Tab 1 PI/institution-to-patent crossover
  table with clickable Google Patents and Lens.org links.
- Interactive Claim 1 Breakdown & IP White-Space Review Card supporting pasted Claim 1 text,
  demo samples, and direct Google Patents PDF upload (`pdfplumber` + optional Gemini AI).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import hashlib
import json
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import pandas as pd
import streamlit as st

from chem_format import format_chem_text
from localization import SUPPORTED_LANGUAGES, get_text
from models import (
    AssigneeCategory,
    Claim1ReviewCard,
    LiteratureScoutEntry,
    PaperToPatentMatch,
    PatentFamilySummary,
    PatentLandscapeSummary,
    PatentRecord,
    TechTrack,
)
from patents.analyzer import (
    Claim1Analyzer,
    analyze_patent_landscape,
    get_fuzzy_backend,
    identify_whitespace_opportunities,
)
from patents.parser import (
    build_lens_patent_url,
    filter_patents_by_ipc_cpc,
    get_presets_for_track,
    normalize_lens_patent_url,
    normalize_publication_number,
    parse_patents,
)
from samples.demo_loader import (
    DEMO_QSE_ID,
    DEMO_SSB_ID,
    DemoClaim1Sample,
    load_demo_claim1_samples,
    load_demo_patents,
)
from scouting.domain_config import DEFAULT_TIER1_MODEL, IPC_CPC_PRESETS
from scouting.extractor import FatalAPIError, redact_api_keys
from ui.widgets import (
    escape_badge_text,
    escape_markdown_text,
    format_markdown_blockquote,
    lang_pills_multi,
    lang_segmented_control,
    lang_selectbox,
    persistent_expander,
    render_table_double_click_hint,
)

# =============================================================================
# Constants & Pure Formatting / Analytics Helpers (Unit-Testable Without Streamlit)
# =============================================================================

IPC_PRESET_CODES: Tuple[str, ...] = tuple(IPC_CPC_PRESETS.keys())

SOURCE_FORMAT_OPTIONS: Tuple[str, ...] = ("auto", "lens", "google_patents")

SOURCE_FORMAT_LABEL_KEYS: Dict[str, str] = {
    "auto": "tab3_source_auto",
    "lens": "tab3_source_lens",
    "google_patents": "tab3_source_gp",
}

CATEGORY_LABEL_KEYS: Dict[AssigneeCategory, str] = {
    AssigneeCategory.CELL_MAKER: "assignee_cell_maker",
    AssigneeCategory.AUTO_OEM: "assignee_auto_oem",
    AssigneeCategory.UNIVERSITY_INSTITUTE: "assignee_university",
    AssigneeCategory.MATERIAL_STARTUP: "assignee_material_startup",
    AssigneeCategory.OTHER: "assignee_other",
}

CATEGORY_FILTER_OPTIONS: Tuple[str, ...] = (
    "all",
    AssigneeCategory.CELL_MAKER.value,
    AssigneeCategory.AUTO_OEM.value,
    AssigneeCategory.UNIVERSITY_INSTITUTE.value,
    AssigneeCategory.MATERIAL_STARTUP.value,
    AssigneeCategory.OTHER.value,
)


_HEATMAP_ZERO_COLOR: str = "rgba(148, 163, 184, 0.14)"
_HEATMAP_RAMP_COLORS: Tuple[str, ...] = (
    "rgba(37, 99, 235, 0.22)",
    "rgba(37, 99, 235, 0.36)",
    "rgba(37, 99, 235, 0.50)",
    "rgba(37, 99, 235, 0.62)",
)


@dataclass(frozen=True)
class PatentPortfolioKPIs:
    """Aggregate KPI counts across the active Tab 3 patent landscape."""

    unique_families: int
    raw_records: int
    dedup_ratio: float
    normalized_assignees: int
    active_categories: int
    max_family_size: int
    jurisdiction_count: int
    crossover_count: int
    tab1_paper_count: int


def localize_assignee_display(assignee: Optional[str], lang: str = "en") -> str:
    """Return a localized display name for an assignee, translating unknown placeholders."""
    cleaned = (assignee or "").strip()
    if not cleaned or cleaned.lower() == "unknown":
        return get_text("tab3_unknown_assignee", lang)
    return cleaned


def format_truncated_chem_title(title: str, max_chars: int = 60) -> str:
    """Apply chemical typography formatting first, then truncate on a word boundary with '…'."""
    formatted = format_chem_text((title or "").strip())
    if len(formatted) <= max_chars:
        return formatted
    cutoff = formatted[:max_chars].rstrip()
    if " " in cutoff:
        word_safe = cutoff.rsplit(" ", 1)[0].rstrip(" ,;:-—–")
        if word_safe:
            cutoff = word_safe
    return f"{cutoff}…"


def build_patent_links(
    pub_number: Optional[str],
    patent_url: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """
    Build direct clickable `(google_patents_url, lens_org_url)` links for a patent publication.

    - Links directly to `https://patents.google.com/patent/<pub>/en` (or preserves a direct
      `patents.google.com/patent/...` URL when provided).
    - Builds a direct Lens.org publication-number URL
      (`https://www.lens.org/lens/patent/<JURIS>_<DOCNUM>_<KIND>`), automatically upgrading
      legacy 15-character Lens-ID URLs (`https://lens.org/<lens-id>` or
      `https://www.lens.org/lens/patent/<lens-id>`).
    - Never emits a Lens.org `?q=` or `/search/` search-query link.
    - Leaves a link blank (`None`) when no valid publication number or direct document URL exists.
    """
    clean_pub = normalize_publication_number(pub_number) if pub_number else None
    raw_url = (patent_url or "").strip()
    low_url = raw_url.lower()

    if raw_url and "patents.google.com/patent/" in low_url:
        gp_url: Optional[str] = raw_url
    elif clean_pub:
        gp_url = f"https://patents.google.com/patent/{clean_pub}/en"
    else:
        gp_url = None

    lens_url: Optional[str] = None
    if raw_url and "lens.org/" in low_url:
        lens_url = normalize_lens_patent_url(raw_url, pub_number=pub_number)
    if lens_url is None and pub_number:
        lens_url = build_lens_patent_url(pub_number)

    return gp_url, lens_url


def get_localized_category_label(
    category: AssigneeCategory | str,
    lang: str = "en",
) -> str:
    """Return localized display label for an `AssigneeCategory` enum or value string."""
    if isinstance(category, AssigneeCategory):
        enum_val = category
    else:
        try:
            enum_val = AssigneeCategory(str(category).strip().lower())
        except ValueError:
            enum_val = AssigneeCategory.OTHER
    return get_text(CATEGORY_LABEL_KEYS[enum_val], lang)


def format_ipc_preset_label(code: str, lang: str = "en") -> str:
    """Return concise localized label for an IPC/CPC preset chip."""
    preset = IPC_CPC_PRESETS.get(code)
    if preset is None:
        return code
    return f"{preset.code} · {preset.get_label(lang)}"


def format_risk_short_label(risk_level: str, lang: str = "en") -> str:
    """Return a concise localized risk badge label (`HIGH`/`高风险`, etc.) for selectors."""
    level = (risk_level or "medium").strip().lower()
    if level == "high":
        return get_text("tab3_claim1_risk_badge_high", lang)
    if level == "low":
        return get_text("tab3_claim1_risk_badge_low", lang)
    return get_text("tab3_claim1_risk_badge_medium", lang)


def format_claim1_card_option_label(card: Claim1ReviewCard, lang: str = "en") -> str:
    """Format a saved Claim 1 review card entry for the card selector dropdown."""
    pub = (card.patent_number or "").strip() or get_text("tab3_claim1_custom_title", lang)
    assignee = (card.assignee or "").strip() or get_text(
        "tab3_claim1_unspecified_assignee", lang
    )
    risk_tag = format_risk_short_label(card.risk_level, lang)
    return f"{pub} · {assignee} [{risk_tag}]"


def format_risk_badge(risk_level: str, lang: str = "en") -> str:
    """Return a native Streamlit badge pairing color, Material icon, and text for FTO risk."""
    level = (risk_level or "medium").strip().lower()
    if level == "high":
        label = escape_badge_text(get_text("tab3_claim1_risk_high", lang))
        return f":red-badge[:material/gpp_bad: {label}]"
    if level == "low":
        label = escape_badge_text(get_text("tab3_claim1_risk_low", lang))
        return f":green-badge[:material/verified_user: {label}]"
    label = escape_badge_text(get_text("tab3_claim1_risk_medium", lang))
    return f":orange-badge[:material/gpp_maybe: {label}]"


def format_fuzzy_backend_label(backend: str, lang: str = "en") -> str:
    """Return a plain-language localized label for the active fuzzy matching backend."""
    if (backend or "").strip().lower() == "rapidfuzz":
        return get_text("tab3_fuzzy_rapidfuzz", lang)
    return get_text("tab3_fuzzy_fallback", lang)


def format_claim_engine_label(
    method: str,
    model_name: str = "",
    lang: str = "en",
) -> str:
    """Return a plain-language localized label for the Claim 1 analyzer engine."""
    normalized = (method or "").strip().lower()
    if normalized == "gemini":
        return get_text(
            "tab3_claim_engine_gemini",
            lang,
            model=model_name or DEFAULT_TIER1_MODEL,
        )
    if normalized == "heuristic_fallback":
        return get_text("tab3_claim_engine_fallback", lang)
    return get_text("tab3_claim_engine_offline", lang)


def compute_patent_portfolio_kpis(
    summary: PatentLandscapeSummary,
    *,
    tab1_paper_count: int = 0,
) -> PatentPortfolioKPIs:
    """Compute top-line KPI metrics for the active `PatentLandscapeSummary`."""
    unique_fams = summary.unique_family_count
    raw_recs = summary.total_raw_records
    dedup_ratio = round(raw_recs / unique_fams, 2) if unique_fams > 0 else 1.0

    assignees = {
        fam.normalized_assignee.strip()
        for fam in summary.families
        if fam.normalized_assignee and fam.normalized_assignee.strip().lower() != "unknown"
    }
    active_cats = sum(1 for count in summary.assignee_category_counts.values() if count > 0)
    max_fam = max((fam.family_size for fam in summary.families), default=0)
    jurisdictions: Set[str] = set()
    for fam in summary.families:
        jurisdictions.update(fam.jurisdictions)

    return PatentPortfolioKPIs(
        unique_families=unique_fams,
        raw_records=raw_recs,
        dedup_ratio=dedup_ratio,
        normalized_assignees=len(assignees),
        active_categories=active_cats,
        max_family_size=max_fam,
        jurisdiction_count=len(jurisdictions),
        crossover_count=len(summary.paper_patent_crossovers),
        tab1_paper_count=tab1_paper_count,
    )


def merge_patent_records(
    existing: Sequence[PatentRecord],
    incoming: Sequence[PatentRecord],
) -> List[PatentRecord]:
    """Merge incoming patent records with existing records, deduplicating by publication_number."""
    by_pub: Dict[str, PatentRecord] = {}
    for rec in existing:
        by_pub[rec.publication_number] = rec
    for rec in incoming:
        by_pub[rec.publication_number] = rec
    return list(by_pub.values())


def parse_uploaded_patent_files(
    files: Sequence[Tuple[str, bytes]],
    *,
    source_format: str = "auto",
) -> Tuple[List[PatentRecord], List[Tuple[str, str]]]:
    """
    Parse one or more uploaded `(filename, raw_bytes)` CSV/JSON exports using `parse_patents`.

    Returns `(merged_records, [(filename, error_message), ...])`.
    """
    all_records: List[PatentRecord] = []
    errors: List[Tuple[str, str]] = []
    for filename, raw_bytes in files:
        try:
            parsed = parse_patents(
                raw_bytes,
                source_format=source_format,
                filename=filename,
            )
            all_records = merge_patent_records(all_records, parsed)
        except Exception as exc:
            errors.append((filename, str(exc)))
    return all_records, errors


def analyze_claim1_input(
    *,
    claim_text: str = "",
    pdf_bytes: Optional[bytes] = None,
    pdf_filename: Optional[str] = None,
    patent_number: str = "",
    assignee: str = "",
    gemini_api_key: str = "",
    gemini_model: str = DEFAULT_TIER1_MODEL,
) -> Tuple[Claim1ReviewCard, str, Optional[str]]:
    """
    Run Claim 1 breakdown on either an uploaded patent PDF or pasted claim text.

    Returns `(Claim1ReviewCard, analysis_method, fallback_reason)`.
    Raises `ValueError("EMPTY_CLAIM1_INPUT")` if neither PDF nor text is supplied.
    """
    cleaned_text = (claim_text or "").strip()
    if pdf_bytes is None and not cleaned_text:
        raise ValueError("EMPTY_CLAIM1_INPUT")

    resolved_key = (gemini_api_key or "").strip()
    resolved_model = (gemini_model or "").strip() or DEFAULT_TIER1_MODEL
    analyzer = Claim1Analyzer(
        use_llm=bool(resolved_key),
        api_key=resolved_key or None,
        model=resolved_model,
    )

    pub_arg = (patent_number or "").strip() or None
    assignee_arg = (assignee or "").strip() or None

    if pdf_bytes is not None:
        card = analyzer.analyze_pdf(
            pdf_bytes,
            patent_number=pub_arg,
            assignee=assignee_arg,
            filename=pdf_filename,
        )
    else:
        card = analyzer.analyze_text(
            cleaned_text,
            patent_number=pub_arg,
            assignee=assignee_arg,
        )

    return card, analyzer.last_analysis_method, analyzer.last_fallback_reason


# =============================================================================
# Cached Patent Landscape Analysis (Content-Signature Keyed)
# =============================================================================


def build_patent_analysis_signature(
    records: Sequence[PatentRecord],
    *,
    papers: Optional[Sequence[LiteratureScoutEntry]] = None,
    ipc_presets: Optional[Sequence[str]] = None,
    claim_reviews: Optional[Sequence[Claim1ReviewCard]] = None,
    top_n_assignees: int = 12,
) -> str:
    """Compute a deterministic SHA-256 content signature for caching `analyze_patent_landscape`."""
    payload = {
        "records": [
            [
                rec.publication_number,
                rec.simple_family_id or "",
                rec.simple_family_size,
                list(rec.member_pub_numbers),
                rec.title,
                list(rec.raw_assignees),
                rec.normalized_assignee or "",
                list(rec.secondary_assignees),
                rec.assignee_category.value,
                list(rec.inventors),
                list(rec.ipc_codes),
                list(rec.cpc_codes),
                rec.priority_year,
                rec.filing_year,
                rec.publication_year,
                rec.jurisdiction or "",
                rec.patent_url or "",
                rec.source_format,
            ]
            for rec in records
        ],
        "ipc_presets": sorted(set(ipc_presets)) if ipc_presets is not None else None,
        "papers": [
            [
                entry.paper.paper_id,
                entry.paper.title,
                entry.paper.last_author_pi or "",
                list(entry.paper.authors),
                list(entry.paper.institutions),
            ]
            for entry in (papers or ())
        ],
        "top_n_assignees": int(top_n_assignees),
        "claim_reviews": [
            [
                card.patent_number or "",
                card.assignee or "",
                card.risk_level,
                card.raw_claim_text,
                card.design_around_notes,
                list(card.core_composition_bounds),
                list(card.numerical_ranges_claimed),
                list(card.process_or_structural_limitations),
                list(card.whitespace_opportunities),
                list(card.unverified_performance_claims),
            ]
            for card in (claim_reviews or ())
        ],
    }
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@st.cache_data(ttl="15m", max_entries=24, show_spinner=False)
def _cached_analyze_patent_landscape(
    signature: str,
    _records: Sequence[PatentRecord],
    _papers: Optional[Sequence[LiteratureScoutEntry]],
    _ipc_presets: Optional[Sequence[str]],
    _claim_reviews: Sequence[Claim1ReviewCard],
    _top_n_assignees: int,
) -> PatentLandscapeSummary:
    """Execute and cache `analyze_patent_landscape` keyed strictly by its content signature."""
    _ = signature
    return analyze_patent_landscape(
        _records,
        papers=_papers if _papers else None,
        ipc_presets=_ipc_presets,
        claim_reviews=list(_claim_reviews),
        top_n_assignees=_top_n_assignees,
    )


def get_cached_patent_landscape(
    records: Sequence[PatentRecord],
    *,
    papers: Optional[Sequence[LiteratureScoutEntry]] = None,
    ipc_presets: Optional[Sequence[str]] = None,
    claim_reviews: Optional[Sequence[Claim1ReviewCard]] = None,
    top_n_assignees: int = 12,
) -> PatentLandscapeSummary:
    """Return a cached `PatentLandscapeSummary` for the given records, filters, and context."""
    reviews_list = list(claim_reviews or ())
    papers_arg = list(papers) if papers else None
    presets_arg = list(ipc_presets) if ipc_presets is not None else None
    sig = build_patent_analysis_signature(
        records,
        papers=papers_arg,
        ipc_presets=presets_arg,
        claim_reviews=reviews_list,
        top_n_assignees=top_n_assignees,
    )
    return _cached_analyze_patent_landscape(
        sig,
        list(records),
        papers_arg,
        presets_arg,
        reviews_list,
        int(top_n_assignees),
    )


# =============================================================================
# Apache ECharts Option Builders (Theme-Native, Unit-Testable Pure Functions)
# =============================================================================


def build_patent_chart_alts(
    summary: PatentLandscapeSummary,
    lang: str = "en",
) -> Dict[str, str]:
    """Build concise, takeaway-oriented dynamic `alt` descriptions for all 3 Tab 3 charts."""
    alts: Dict[str, str] = {
        "families_by_year": get_text("tab3_family_chart_alt", lang),
        "assignee_categories": get_text("tab3_assignee_chart_alt", lang),
        "whitespace_heatmap": get_text("tab3_whitespace_heatmap_alt", lang),
    }

    if summary.families_by_year:
        peak_year, peak_count = max(
            summary.families_by_year.items(),
            key=lambda kv: (int(kv[1]), int(kv[0])),
        )
        total_fams = sum(int(v) for v in summary.families_by_year.values())
        alts["families_by_year"] = get_text(
            "tab3_family_chart_alt_dynamic",
            lang,
            years=len(summary.families_by_year),
            families=total_fams,
            peak_count=int(peak_count),
            peak_year=str(peak_year),
        )

    positive_cats: List[Tuple[AssigneeCategory, int]] = [
        (cat, int(summary.assignee_category_counts.get(cat.value, 0)))
        for cat in AssigneeCategory
        if int(summary.assignee_category_counts.get(cat.value, 0)) > 0
    ]
    if positive_cats:
        top_cat, top_count = max(positive_cats, key=lambda item: item[1])
        total_cat_fams = sum(cnt for _, cnt in positive_cats)
        alts["assignee_categories"] = get_text(
            "tab3_assignee_chart_alt_dynamic",
            lang,
            families=total_cat_fams,
            top_category=get_localized_category_label(top_cat, lang),
            top_count=top_count,
        )

    matrix = summary.whitespace_matrix
    if matrix:
        cpc_codes: List[str] = []
        for row in matrix.values():
            for code in row.keys():
                if code not in cpc_codes:
                    cpc_codes.append(code)
        if cpc_codes:
            zero_cells = sum(
                1
                for row in matrix.values()
                for code in cpc_codes
                if int(row.get(code, 0)) == 0
            )
            alts["whitespace_heatmap"] = get_text(
                "tab3_whitespace_heatmap_alt_dynamic",
                lang,
                assignees=len(matrix),
                subclasses=len(cpc_codes),
                zero_cells=zero_cells,
            )

    return alts


def build_families_by_year_echarts_option(
    summary: PatentLandscapeSummary,
    lang: str = "en",
) -> Optional[Dict[str, Any]]:
    """Build a theme-native ECharts bar + cumulative line option of unique patent families/year."""
    if not summary.families_by_year:
        return None

    years = sorted(summary.families_by_year.keys())
    year_labels = [str(y) for y in years]
    counts = [int(summary.families_by_year[y]) for y in years]
    cumulative: List[int] = []
    running = 0
    for c in counts:
        running += c
        cumulative.append(running)

    bar_label = get_text("tab3_family_axis_count", lang)
    cum_label = get_text("tab3_family_axis_cum", lang)

    df = pd.DataFrame(
        {
            "year": year_labels,
            "families": counts,
            "cumulative": cumulative,
        },
        columns=["year", "families", "cumulative"],
    )

    return {
        "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}},
        "legend": {"top": 0},
        "grid": {"left": 12, "right": 16, "top": 40, "bottom": 24, "containLabel": True},
        "dataset": {"source": df},
        "xAxis": {"type": "category"},
        "yAxis": [
            {"type": "value", "name": bar_label, "minInterval": 1},
            {
                "type": "value",
                "name": cum_label,
                "minInterval": 1,
                "splitLine": {"show": False},
            },
        ],
        "series": [
            {
                "type": "bar",
                "name": bar_label,
                "yAxisIndex": 0,
                "encode": {"x": "year", "y": "families"},
                "label": {"show": True, "position": "top"},
            },
            {
                "type": "line",
                "name": cum_label,
                "yAxisIndex": 1,
                "smooth": True,
                "symbolSize": 6,
                "encode": {"x": "year", "y": "cumulative"},
            },
        ],
    }


def build_assignee_categories_echarts_option(
    summary: PatentLandscapeSummary,
    lang: str = "en",
) -> Optional[Dict[str, Any]]:
    """Build a theme-native ECharts horizontal bar option of unique families by org category."""
    if not summary.assignee_category_counts:
        return None

    items: List[Tuple[AssigneeCategory, str, int]] = []
    total = sum(int(v) for v in summary.assignee_category_counts.values() if int(v) > 0)
    if total <= 0:
        return None

    for cat in AssigneeCategory:
        count = int(summary.assignee_category_counts.get(cat.value, 0))
        if count > 0:
            items.append((cat, get_localized_category_label(cat, lang), count))
    if not items:
        return None

    # Sort ascending so largest category sits at the top of the horizontal bar chart
    items.sort(key=lambda tup: (tup[2], tup[1]))

    df = pd.DataFrame(
        [
            {
                "category": label,
                "families": count,
                "share_pct": round((count / total) * 100.0, 1),
                "count_label": f"{count} ({(count / total) * 100.0:.0f}%)",
            }
            for _, label, count in items
        ],
        columns=["category", "families", "share_pct", "count_label"],
    )

    x_title = get_text("tab3_assignee_axis_count", lang)

    return {
        "tooltip": {
            "trigger": "axis",
            "axisPointer": {"type": "shadow"},
            "formatter": f"<b>{{@category}}</b><br/>{x_title}: <b>{{@count_label}}</b>",
        },
        "grid": {"left": 12, "right": 76, "top": 16, "bottom": 32, "containLabel": True},
        "dataset": {"source": df},
        "xAxis": {
            "type": "value",
            "name": x_title,
            "nameLocation": "middle",
            "nameGap": 22,
            "minInterval": 1,
        },
        "yAxis": {
            "type": "category",
            "axisLabel": {"width": 165, "overflow": "truncate"},
        },
        "series": [
            {
                "type": "bar",
                "name": x_title,
                "colorBy": "data",
                "encode": {
                    "x": "families",
                    "y": "category",
                    "tooltip": ["families", "share_pct"],
                },
                "label": {
                    "show": True,
                    "position": "right",
                    "formatter": "{@count_label}",
                },
            }
        ],
    }


def _build_whitespace_visual_pieces(max_val: int) -> List[Dict[str, Any]]:
    """Build dynamic non-overlapping integer visualMap pieces safe in Light and Dark mode."""
    pieces: List[Dict[str, Any]] = [
        {"value": 0, "label": "0", "color": _HEATMAP_ZERO_COLOR},
    ]
    if max_val <= 0:
        return pieces

    num_bands = len(_HEATMAP_RAMP_COLORS)
    if max_val <= num_bands:
        for val in range(1, max_val + 1):
            color_idx = (
                round((val - 1) * (num_bands - 1) / (max_val - 1))
                if max_val > 1
                else num_bands - 1
            )
            pieces.append(
                {
                    "value": val,
                    "label": str(val),
                    "color": _HEATMAP_RAMP_COLORS[color_idx],
                }
            )
        return pieces

    prev_end = 0
    for idx in range(num_bands):
        start = prev_end + 1
        if idx == num_bands - 1:
            end = max_val
        else:
            remaining_vals = max_val - prev_end
            remaining_bands = num_bands - idx
            band_size = max(1, remaining_vals // remaining_bands)
            end = min(max_val - (remaining_bands - 1), start + band_size - 1)
        prev_end = end
        if start == end:
            pieces.append(
                {
                    "value": start,
                    "label": str(start),
                    "color": _HEATMAP_RAMP_COLORS[idx],
                }
            )
        else:
            pieces.append(
                {
                    "min": start,
                    "max": end,
                    "label": f"{start}–{end}",
                    "color": _HEATMAP_RAMP_COLORS[idx],
                }
            )
    return pieces


def compute_whitespace_heatmap_height(summary: PatentLandscapeSummary) -> int:
    """Compute responsive pixel height for the Assignee × CPC White-Space Heatmap."""
    row_count = len(summary.whitespace_matrix)
    return max(340, 115 + 34 * row_count)


def build_whitespace_heatmap_echarts_option(
    summary: PatentLandscapeSummary,
    lang: str = "en",
) -> Optional[Dict[str, Any]]:
    """Build a theme-native ECharts Assignee × CPC Sub-Technology White-Space Heatmap option."""
    matrix = summary.whitespace_matrix
    if not matrix:
        return None

    assignees = list(matrix.keys())
    cpc_codes: List[str] = []
    for row in matrix.values():
        for code in row.keys():
            if code not in cpc_codes:
                cpc_codes.append(code)
    if not assignees or not cpc_codes:
        return None

    # Reverse assignees so the highest-volume assignee appears at the top row
    y_assignees = list(reversed(assignees))
    cpc_descriptions: List[str] = []
    for code in cpc_codes:
        preset = IPC_CPC_PRESETS.get(code)
        desc = preset.get_label(lang) if preset is not None else code
        cpc_descriptions.append(desc)

    rows: List[Dict[str, Any]] = []
    max_val = 0
    for assignee in y_assignees:
        row_map = matrix.get(assignee, {})
        for code, desc in zip(cpc_codes, cpc_descriptions):
            val = int(row_map.get(code, 0))
            if val > max_val:
                max_val = val
            rows.append(
                {
                    "cpc_code": code,
                    "assignee": assignee,
                    "families": val,
                    "cpc_desc": desc,
                }
            )

    df = pd.DataFrame(rows, columns=["cpc_code", "assignee", "families", "cpc_desc"])
    colorbar_title = get_text("tab3_whitespace_colorbar", lang)
    pieces = _build_whitespace_visual_pieces(max_val)

    return {
        "tooltip": {
            "trigger": "item",
            "position": "top",
            "formatter": (
                "<b>{@assignee}</b><br/>"
                "{@cpc_code} ({@cpc_desc})<br/>"
                f"{colorbar_title}: <b>{{@families}}</b>"
            ),
        },
        "grid": {
            "left": 12,
            "right": 16,
            "top": 54,
            "bottom": 48,
            "containLabel": True,
        },
        "dataset": {"source": df},
        "xAxis": {
            "type": "category",
            "data": cpc_codes,
            "position": "top",
            "splitArea": {"show": False},
            "axisLabel": {"interval": 0, "rotate": 15},
        },
        "yAxis": {
            "type": "category",
            "data": y_assignees,
            "splitArea": {"show": False},
            "axisLabel": {"width": 170, "overflow": "truncate"},
        },
        "visualMap": {
            "type": "piecewise",
            "dimension": 2,
            "orient": "horizontal",
            "left": "center",
            "bottom": 0,
            "pieces": pieces,
        },
        "series": [
            {
                "type": "heatmap",
                "name": colorbar_title,
                "encode": {
                    "x": "cpc_code",
                    "y": "assignee",
                    "value": "families",
                    "tooltip": ["cpc_code", "cpc_desc", "families"],
                },
                "label": {
                    "show": True,
                    "formatter": "{@families}",
                    "fontSize": 12,
                    "fontWeight": 500,
                },
                "itemStyle": {
                    "borderWidth": 2,
                    "borderColor": "rgba(148, 163, 184, 0.25)",
                    "borderRadius": 3,
                },
                "emphasis": {
                    "itemStyle": {
                        "shadowBlur": 6,
                        "shadowColor": "rgba(0, 0, 0, 0.25)",
                    }
                },
            }
        ],
    }


# =============================================================================
# Tabular DataFrame Builders (Unit-Testable Pure Functions)
# =============================================================================


def build_top_assignees_dataframe(
    families: Sequence[PatentFamilySummary],
    lang: str = "en",
) -> pd.DataFrame:
    """Summarize top normalized assignees by unique patent family count and max family size."""
    col_assignee = get_text("tab3_col_assignee", lang)
    col_cat = get_text("tab3_col_category", lang)
    col_fams = get_text("tab3_family_axis_count", lang)
    col_max = get_text("tab3_col_family_size", lang)
    col_juris = get_text("tab3_col_jurisdictions", lang)

    grouped: Dict[str, List[PatentFamilySummary]] = {}
    for fam in families:
        name = localize_assignee_display(fam.normalized_assignee, lang)
        grouped.setdefault(name, []).append(fam)

    rows: List[Dict[str, Any]] = []
    for name, fam_list in grouped.items():
        cat = Counter(f.assignee_category for f in fam_list).most_common(1)[0][0]
        juris = sorted({j for f in fam_list for j in f.jurisdictions})
        rows.append(
            {
                col_assignee: name,
                col_cat: get_localized_category_label(cat, lang),
                col_fams: len(fam_list),
                col_max: max(f.family_size for f in fam_list),
                col_juris: ", ".join(juris) if juris else "—",
            }
        )
    rows.sort(key=lambda r: (-int(r[col_fams]), -int(r[col_max]), str(r[col_assignee])))
    return pd.DataFrame(rows, columns=[col_assignee, col_cat, col_fams, col_max, col_juris])


def build_whitespace_opportunities_dataframe(
    matrix: Dict[str, Dict[str, int]],
    lang: str = "en",
) -> pd.DataFrame:
    """Format `identify_whitespace_opportunities` output into a localized DataFrame."""
    col_code = get_text("tab3_col_cpc_code", lang)
    col_desc = get_text("tab3_col_cpc_desc", lang)
    col_fams = get_text("tab3_family_axis_count", lang)
    col_active = get_text("tab3_col_active_assignees", lang)
    col_cov = get_text("tab3_col_coverage", lang)
    col_top = get_text("tab3_col_top_holders", lang)
    col_absent = get_text("tab3_col_absent_holders", lang)

    opps = identify_whitespace_opportunities(matrix)
    norm_lang = (lang or "en").strip().lower().replace("_", "-")
    rows: List[Dict[str, Any]] = []
    for opp in opps:
        if norm_lang == "zh-hk":
            desc = opp.get("label_zh_hk") or opp.get("label_zh") or opp["label_en"]
        elif norm_lang.startswith("zh"):
            desc = opp.get("label_zh") or opp["label_en"]
        else:
            desc = opp["label_en"]
        absent_list: List[str] = opp.get("absent_assignees") or []
        absent_preview = ", ".join(absent_list[:4])
        if len(absent_list) > 4:
            absent_preview += f" (+{len(absent_list) - 4})"
        rows.append(
            {
                col_code: opp["cpc_code"],
                col_desc: desc,
                col_fams: int(opp["total_families"]),
                col_active: int(opp["active_assignee_count"]),
                col_cov: float(opp["coverage_pct"]),
                col_top: ", ".join(opp.get("top_assignees") or []) or "—",
                col_absent: absent_preview or "—",
            }
        )
    return pd.DataFrame(
        rows,
        columns=[col_code, col_desc, col_fams, col_active, col_cov, col_top, col_absent],
    )


def build_families_explorer_dataframe(
    families: Sequence[PatentFamilySummary],
    *,
    lang: str = "en",
    search_query: str = "",
    category_filter: str = "all",
) -> pd.DataFrame:
    """Build a filterable DataFrame of deduplicated Simple Families with clickable patent links."""
    col_pub = get_text("tab3_col_pub_num", lang)
    col_title = get_text("tab3_col_title", lang)
    col_assignee = get_text("tab3_col_assignee", lang)
    col_cat = get_text("tab3_col_category", lang)
    col_year = get_text("tab3_col_year", lang)
    col_size = get_text("tab3_col_family_size", lang)
    col_juris = get_text("tab3_col_jurisdictions", lang)
    col_cpc = get_text("tab3_col_cpc", lang)
    col_inv = get_text("tab3_col_inventors", lang)
    col_gp = get_text("tab3_col_gp_link", lang)
    col_lens = get_text("tab3_col_lens_link", lang)

    q_low = (search_query or "").strip().lower()
    rows: List[Dict[str, Any]] = []
    for fam in families:
        if category_filter != "all" and fam.assignee_category.value != category_filter:
            continue

        if q_low:
            haystack = " ".join(
                [
                    fam.representative_pub_number,
                    fam.title,
                    fam.normalized_assignee,
                    " ".join(fam.inventors),
                    " ".join(fam.cpc_subclasses),
                    " ".join(fam.jurisdictions),
                    " ".join(fam.member_pub_numbers),
                ]
            ).lower()
            if q_low not in haystack:
                continue

        gp_url, lens_url = build_patent_links(
            fam.representative_pub_number,
            fam.patent_url,
        )
        inv_preview = ", ".join(fam.inventors[:3])
        if len(fam.inventors) > 3:
            inv_preview += f" (+{len(fam.inventors) - 3})"

        rows.append(
            {
                col_pub: fam.representative_pub_number,
                col_title: format_chem_text(fam.title),
                col_assignee: localize_assignee_display(fam.normalized_assignee, lang),
                col_cat: get_localized_category_label(fam.assignee_category, lang),
                col_year: fam.earliest_year,
                col_size: int(fam.family_size),
                col_juris: ", ".join(fam.jurisdictions) if fam.jurisdictions else "—",
                col_cpc: ", ".join(fam.cpc_subclasses[:4]) if fam.cpc_subclasses else "—",
                col_inv: inv_preview or "—",
                col_gp: gp_url,
                col_lens: lens_url,
            }
        )

    return pd.DataFrame(
        rows,
        columns=[
            col_pub,
            col_title,
            col_assignee,
            col_cat,
            col_year,
            col_size,
            col_juris,
            col_cpc,
            col_inv,
            col_gp,
            col_lens,
        ],
    )


def build_crossover_dataframe(
    crossovers: Sequence[PaperToPatentMatch],
    families: Sequence[PatentFamilySummary],
    *,
    lang: str = "en",
) -> pd.DataFrame:
    """Build a localized Tab 1 PI/Institution-to-Patent crossover DataFrame with clickable links."""
    col_type = get_text("tab3_col_match_type", lang)
    col_entity = get_text("tab3_col_matched_entity", lang)
    col_paper = get_text("tab3_col_paper_title", lang)
    col_pub = get_text("tab3_col_pub_num", lang)
    col_assignee = get_text("tab3_col_assignee", lang)
    col_score = get_text("tab3_col_fuzzy_score", lang)
    col_gp = get_text("tab3_col_gp_link", lang)
    col_lens = get_text("tab3_col_lens_link", lang)

    fam_by_id: Dict[str, PatentFamilySummary] = {fam.family_id: fam for fam in families}
    fam_by_pub: Dict[str, PatentFamilySummary] = {
        fam.representative_pub_number: fam for fam in families
    }

    rows: List[Dict[str, Any]] = []
    for match in crossovers:
        type_label = (
            get_text("tab3_match_type_pi", lang)
            if match.match_type == "inventor_pi"
            else get_text("tab3_match_type_inst", lang)
        )
        matched_fam = fam_by_id.get(match.patent_family_id) or fam_by_pub.get(
            match.patent_pub_number
        )
        matched_url = (
            matched_fam.patent_url
            if (
                matched_fam is not None
                and normalize_publication_number(matched_fam.representative_pub_number)
                == normalize_publication_number(match.patent_pub_number)
            )
            else None
        )
        gp_url, lens_url = build_patent_links(
            match.patent_pub_number,
            matched_url,
        )
        rows.append(
            {
                col_type: type_label,
                col_entity: match.matched_pi_or_institution,
                col_paper: format_chem_text(match.paper_title),
                col_pub: match.patent_pub_number,
                col_assignee: localize_assignee_display(match.patent_assignee, lang),
                col_score: float(match.fuzzy_score),
                col_gp: gp_url,
                col_lens: lens_url,
            }
        )

    return pd.DataFrame(
        rows,
        columns=[
            col_type,
            col_entity,
            col_paper,
            col_pub,
            col_assignee,
            col_score,
            col_gp,
            col_lens,
        ],
    )


# =============================================================================
# Language-Safe Widget Helpers & Session State Callbacks
# =============================================================================


def _ensure_tab3_state_defaults() -> None:
    st.session_state.setdefault("patent_records", [])
    st.session_state.setdefault("patent_summary", None)
    st.session_state.setdefault("claim1_samples", [])
    st.session_state.setdefault("claim1_reviews", [])
    st.session_state.setdefault("t3_ipc_presets", [])
    st.session_state.setdefault("t3_source_format", "auto")
    st.session_state.setdefault("t3_append_upload", False)
    st.session_state.setdefault("t3_heatmap_top_n", 12)
    st.session_state.setdefault("t3_family_search", "")
    st.session_state.setdefault("t3_category_filter", "all")
    st.session_state.setdefault("t3_crossover_shortlist_only", False)
    st.session_state.setdefault("t3_claim1_selected_idx", 0)
    st.session_state.setdefault("t3_claim1_pub_input", "")
    st.session_state.setdefault("t3_claim1_assignee_input", "")
    st.session_state.setdefault("t3_claim1_text_input", "")
    st.session_state.setdefault("t3_claim1_last_method", None)
    st.session_state.setdefault("t3_claim1_last_fallback_reason", None)


def _sync_ipc_presets_across_langs(selected_codes: Sequence[str]) -> None:
    clean = [c for c in selected_codes if c in IPC_PRESET_CODES]
    st.session_state["t3_ipc_presets"] = clean
    for lang_code in SUPPORTED_LANGUAGES:
        st.session_state[f"t3_ipc_presets_{lang_code}"] = list(clean)


def _claim1_card_fingerprint(card: Claim1ReviewCard) -> Tuple[str, str, str]:
    """Return a normalized identity tuple for detecting demo-origin Claim 1 cards."""
    return (
        (card.patent_number or "").strip().upper(),
        (card.assignee or "").strip().lower(),
        (card.raw_claim_text or "").strip(),
    )


@st.cache_data(ttl="30m", max_entries=4, show_spinner=False)
def _get_bundled_demo_claim1_fingerprints() -> Set[Tuple[str, str, str]]:
    """Collect fingerprints for all bundled QSE & SSB demo Claim 1 sample cards."""
    fps: Set[Tuple[str, str, str]] = set()
    for bid in (DEMO_QSE_ID, DEMO_SSB_ID):
        try:
            for sample in load_demo_claim1_samples(bid):
                fps.add(_claim1_card_fingerprint(sample.review_card))
        except Exception:
            continue
    return fps


def _load_demo_patents_cb(bundle_id: str, source_format: str = "lens") -> None:
    """Load bundled QSE or SSB demo patent records and cleanly swap demo-origin Claim 1 cards."""
    records = load_demo_patents(bundle_id, source_format=source_format, filter_by_presets=False)
    samples = load_demo_claim1_samples(bundle_id)
    prev_samples: List[DemoClaim1Sample] = list(st.session_state.get("claim1_samples") or [])
    new_demo_cards: List[Claim1ReviewCard] = [s.review_card for s in samples]

    # Identify all demo-origin cards (previous demo samples, tracked set, and bundled QSE/SSB demos)
    # so switching Demo QSE <-> Demo SSB replaces demo cards cleanly while keeping custom user cards.
    demo_fps: Set[Tuple[str, str, str]] = set(_get_bundled_demo_claim1_fingerprints())
    demo_fps.update(st.session_state.get("_t3_demo_claim1_fingerprints") or set())
    for sample in prev_samples:
        demo_fps.add(_claim1_card_fingerprint(sample.review_card))
    for card in new_demo_cards:
        demo_fps.add(_claim1_card_fingerprint(card))

    existing_reviews: List[Claim1ReviewCard] = list(st.session_state.get("claim1_reviews") or [])
    custom_user_cards = [
        card for card in existing_reviews if _claim1_card_fingerprint(card) not in demo_fps
    ]

    st.session_state["patent_records"] = records
    st.session_state["patent_summary"] = None
    st.session_state["claim1_samples"] = samples
    st.session_state["claim1_reviews"] = [*new_demo_cards, *custom_user_cards]
    st.session_state["_t3_demo_claim1_fingerprints"] = {
        _claim1_card_fingerprint(card) for card in new_demo_cards
    }
    _sync_ipc_presets_across_langs([])
    st.session_state["t3_claim1_selected_idx"] = 0
    st.session_state["t3_claim1_sample_choice"] = "custom"
    for lang_code in SUPPORTED_LANGUAGES:
        st.session_state[f"t3_claim1_selected_idx_{lang_code}"] = 0
        st.session_state[f"t3_claim1_sample_choice_{lang_code}"] = "custom"


def _clear_patents_cb() -> None:
    st.session_state["patent_records"] = []
    st.session_state["patent_summary"] = None
    _sync_ipc_presets_across_langs([])


def _select_all_presets_cb() -> None:
    _sync_ipc_presets_across_langs(IPC_PRESET_CODES)


def _match_track_presets_cb(track_value: str) -> None:
    _sync_ipc_presets_across_langs(get_presets_for_track(track_value))


def _clear_presets_cb() -> None:
    _sync_ipc_presets_across_langs([])


def _remove_claim1_card_cb(idx: int) -> None:
    cards: List[Claim1ReviewCard] = list(st.session_state.get("claim1_reviews") or [])
    if 0 <= idx < len(cards):
        cards.pop(idx)
    st.session_state["claim1_reviews"] = cards
    cur_summary: Optional[PatentLandscapeSummary] = st.session_state.get("patent_summary")
    if cur_summary is not None:
        st.session_state["patent_summary"] = cur_summary.model_copy(
            update={"claim_reviews": list(cards)}
        )
    next_idx = 0
    st.session_state["t3_claim1_selected_idx"] = next_idx
    for lang_code in SUPPORTED_LANGUAGES:
        st.session_state[f"t3_claim1_selected_idx_{lang_code}"] = next_idx


def _clear_claim1_cards_cb() -> None:
    st.session_state["claim1_reviews"] = []
    st.session_state["_t3_demo_claim1_fingerprints"] = set()
    cur_summary: Optional[PatentLandscapeSummary] = st.session_state.get("patent_summary")
    if cur_summary is not None:
        st.session_state["patent_summary"] = cur_summary.model_copy(
            update={"claim_reviews": []}
        )
    st.session_state["t3_claim1_selected_idx"] = 0
    for lang_code in SUPPORTED_LANGUAGES:
        st.session_state[f"t3_claim1_selected_idx_{lang_code}"] = 0


def _get_tab1_papers_for_crossover(shortlist_only: bool) -> List[LiteratureScoutEntry]:
    entries: List[LiteratureScoutEntry] = list(st.session_state.get("lit_entries") or [])
    if not shortlist_only:
        return entries
    shortlist_ids: Set[str] = set(st.session_state.get("lit_shortlist_ids") or set())
    return [
        e
        for e in entries
        if e.paper.paper_id in shortlist_ids or e.shortlisted or e.paper.shortlisted
    ]


# =============================================================================
# Claim 1 Review Card Sub-Renderer
# =============================================================================


def _render_claim1_section(
    *,
    lang: str,
    active_track: TechTrack,
    gemini_api_key: str,
    gemini_model: str,
) -> None:
    """Render the interactive Claim 1 Breakdown & IP White-Space Review Card studio."""
    def t(key: str, **kwargs: object) -> str:
        return get_text(key, lang, **kwargs)

    # Apply any queued demo sample fill BEFORE instantiating text inputs
    pending_fill = st.session_state.pop("_t3_claim1_pending_fill", None)
    if pending_fill is None:
        pending_fill = st.session_state.pop("_t3_pending_claim1_fill", None)
    if isinstance(pending_fill, dict):
        st.session_state["t3_claim1_pub_input"] = pending_fill.get("patent_number", "")
        st.session_state["t3_claim1_assignee_input"] = pending_fill.get("assignee", "")
        st.session_state["t3_claim1_text_input"] = pending_fill.get("claim_text", "")

    st.markdown(f"### :material/gavel: {t('tab3_claim1_title')}")
    st.caption(t("tab3_claim1_desc"))

    # Available Claim 1 samples (active workspace or fallback QSE/SSB track samples)
    samples: List[DemoClaim1Sample] = list(st.session_state.get("claim1_samples") or [])
    if not samples:
        default_bundle = DEMO_SSB_ID if active_track == TechTrack.SSB else DEMO_QSE_ID
        try:
            samples = load_demo_claim1_samples(default_bundle)
        except Exception:
            samples = []

    with st.container(border=True):
        if samples:
            sample_options = ["custom", *[s.sample_id for s in samples]]
            sample_by_id = {s.sample_id: s for s in samples}
            sel_col, btn_col = st.columns([3.8, 1.4], vertical_alignment="bottom")
            with sel_col:
                chosen_sample_id = lang_selectbox(
                    t("tab3_claim1_sample_label"),
                    options=sample_options,
                    canonical_key="t3_claim1_sample_choice",
                    lang=lang,
                    format_func=lambda sid: (
                        t("tab3_claim1_sample_custom")
                        if sid == "custom"
                        else (
                            f"{sample_by_id[sid].patent_number} · {sample_by_id[sid].assignee} — "
                            f"{format_truncated_chem_title(sample_by_id[sid].title, max_chars=60)}"
                        )
                    ),
                    persist_state="session",
                )
            with btn_col:
                if st.button(
                    t("tab3_claim1_sample_btn"),
                    icon=":material/content_paste_go:",
                    key="t3_claim1_load_sample_btn",
                    disabled=(chosen_sample_id == "custom"),
                    width="stretch",
                ):
                    chosen = sample_by_id[chosen_sample_id]
                    st.session_state["_t3_claim1_pending_fill"] = {
                        "patent_number": chosen.patent_number,
                        "assignee": chosen.assignee,
                        "claim_text": chosen.claim_text,
                    }
                    st.rerun()

        meta_col1, meta_col2 = st.columns(2)
        with meta_col1:
            pub_input = st.text_input(
                t("tab3_claim1_pub_label"),
                placeholder=t("tab3_claim1_pub_placeholder"),
                key="t3_claim1_pub_input",
                persist_state="session",
            )
        with meta_col2:
            assignee_input = st.text_input(
                t("tab3_claim1_assignee_label"),
                placeholder=t("tab3_claim1_assignee_placeholder"),
                key="t3_claim1_assignee_input",
                persist_state="session",
            )

        claim_text_input = st.text_area(
            t("tab3_claim1_input"),
            placeholder=t("tab3_claim1_placeholder"),
            height=140,
            key="t3_claim1_text_input",
            persist_state="session",
        )

        uploaded_patent_pdf = st.file_uploader(
            t("tab3_claim1_pdf_label"),
            type=["pdf"],
            accept_multiple_files=False,
            key="t3_claim1_pdf_uploader",
        )

        if st.button(
            t("tab3_claim1_btn"),
            type="primary",
            icon=":material/policy:",
            key="t3_claim1_analyze_btn",
            width="content",
        ):
            pdf_bytes = uploaded_patent_pdf.getvalue() if uploaded_patent_pdf is not None else None
            pdf_name = uploaded_patent_pdf.name if uploaded_patent_pdf is not None else None
            if pdf_bytes is None and not (claim_text_input or "").strip():
                st.warning(t("tab3_claim1_empty_warn"), icon=":material/warning:")
            else:
                try:
                    with st.spinner(t("tab3_claim1_spinner")):
                        card, method, fallback_reason = analyze_claim1_input(
                            claim_text=claim_text_input,
                            pdf_bytes=pdf_bytes,
                            pdf_filename=pdf_name,
                            patent_number=pub_input,
                            assignee=assignee_input,
                            gemini_api_key=gemini_api_key,
                            gemini_model=gemini_model,
                        )
                    existing_cards: List[Claim1ReviewCard] = list(
                        st.session_state.get("claim1_reviews") or []
                    )
                    existing_cards.insert(0, card)
                    st.session_state["claim1_reviews"] = existing_cards
                    st.session_state["t3_claim1_selected_idx"] = 0
                    for lang_code in SUPPORTED_LANGUAGES:
                        st.session_state[f"t3_claim1_selected_idx_{lang_code}"] = 0
                    st.session_state["t3_claim1_last_method"] = method
                    st.session_state["t3_claim1_last_fallback_reason"] = fallback_reason

                    # Sync into patent_summary if present
                    cur_summary: Optional[PatentLandscapeSummary] = st.session_state.get("patent_summary")
                    if cur_summary is not None:
                        st.session_state["patent_summary"] = cur_summary.model_copy(
                            update={"claim_reviews": existing_cards}
                        )

                    engine_label = format_claim_engine_label(method, gemini_model, lang)
                    st.success(
                        t("tab3_claim1_success", engine=engine_label),
                        icon=":material/check_circle:",
                    )
                    if method == "heuristic_fallback" and fallback_reason:
                        safe_reason = escape_markdown_text(
                            redact_api_keys(fallback_reason, extra_secrets=(gemini_api_key,))
                        )
                        st.warning(
                            t(
                                "tab3_claim1_fallback_warn",
                                model=gemini_model or DEFAULT_TIER1_MODEL,
                                reason=safe_reason,
                            ),
                            icon=":material/warning:",
                        )
                except FatalAPIError as fatal_err:
                    safe_err = escape_markdown_text(
                        redact_api_keys(str(fatal_err), extra_secrets=(gemini_api_key,))
                    )
                    st.error(safe_err, icon=":material/error:")
                except Exception as exc:
                    safe_err = escape_markdown_text(
                        redact_api_keys(str(exc), extra_secrets=(gemini_api_key,))
                    )
                    st.error(t("tab3_claim1_error", error=safe_err), icon=":material/error:")

    # Display saved Claim 1 Review Cards
    cards: List[Claim1ReviewCard] = list(st.session_state.get("claim1_reviews") or [])
    if not cards:
        st.info(t("tab3_claim1_none_saved"), icon=":material/info:")
        return

    card_indices = list(range(len(cards)))
    sel_card_col, rem_col, clr_col = st.columns([3.8, 1.1, 1.1], vertical_alignment="bottom")
    with sel_card_col:
        selected_idx = lang_selectbox(
            t("tab3_claim1_select_card"),
            options=card_indices,
            canonical_key="t3_claim1_selected_idx",
            lang=lang,
            format_func=lambda i: format_claim1_card_option_label(cards[i], lang),
            persist_state="session",
        )
    with rem_col:
        st.button(
            t("tab3_claim1_remove_btn"),
            icon=":material/delete:",
            on_click=_remove_claim1_card_cb,
            args=(selected_idx,),
            key=f"t3_claim1_remove_btn_{selected_idx}",
            width="stretch",
        )
    with clr_col:
        st.button(
            t("tab3_claim1_clear_btn"),
            icon=":material/delete_sweep:",
            on_click=_clear_claim1_cards_cb,
            key="t3_claim1_clear_btn",
            width="stretch",
        )

    active_card = cards[selected_idx]

    with st.container(border=True):
        hdr_left, hdr_right = st.columns([3.4, 2.0], vertical_alignment="center")
        with hdr_left:
            pub_display = (active_card.patent_number or "").strip() or t(
                "tab3_claim1_review_fallback_title"
            )
            safe_pub = pub_display.replace("`", "'")
            assignee_display = (
                f" — {escape_markdown_text(active_card.assignee)}"
                if active_card.assignee
                else ""
            )
            st.markdown(f"#### `{safe_pub}`{assignee_display}")
        with hdr_right:
            st.markdown(format_risk_badge(active_card.risk_level, lang), text_alignment="right")

        if active_card.patent_number:
            matched_url: Optional[str] = None
            norm_card_pub = normalize_publication_number(active_card.patent_number)
            for rec in st.session_state.get("patent_records") or []:
                if rec.publication_number == norm_card_pub and rec.patent_url:
                    matched_url = rec.patent_url
                    break
            gp_url, lens_url = build_patent_links(active_card.patent_number, matched_url)
            if gp_url or lens_url:
                with st.container(horizontal=True):
                    if gp_url:
                        st.link_button(
                            t("tab3_link_open_gp"),
                            gp_url,
                            icon=":material/open_in_new:",
                        )
                    if lens_url:
                        st.link_button(
                            t("tab3_link_open_lens"),
                            lens_url,
                            icon=":material/travel_explore:",
                        )

        if active_card.design_around_notes:
            st.info(
                escape_markdown_text(format_chem_text(active_card.design_around_notes)),
                title=t("tab3_claim1_design_around"),
                icon=":material/lightbulb:",
            )

        left_col, right_col = st.columns(2)
        with left_col:
            st.markdown(f"**:material/science: {t('tab3_claim1_sec_composition')}**")
            if active_card.core_composition_bounds:
                for item in active_card.core_composition_bounds:
                    st.markdown(f"- {escape_markdown_text(format_chem_text(item))}")
            else:
                st.caption(t("tab3_claim1_none_detected"))

            st.markdown(f"**:material/straighten: {t('tab3_claim1_sec_ranges')}**")
            if active_card.numerical_ranges_claimed:
                st.markdown(
                    " ".join(
                        f"`{format_chem_text(rng).replace('`', chr(39))}`"
                        for rng in active_card.numerical_ranges_claimed
                    )
                )
            else:
                st.caption(t("tab3_claim1_none_detected"))

            st.markdown(f"**:material/precision_manufacturing: {t('tab3_claim1_sec_process')}**")
            if active_card.process_or_structural_limitations:
                for item in active_card.process_or_structural_limitations:
                    st.markdown(f"- {escape_markdown_text(format_chem_text(item))}")
            else:
                st.caption(t("tab3_claim1_none_detected"))

        with right_col:
            st.markdown(f"**:material/explore: {t('tab3_claim1_sec_whitespace')}**")
            if active_card.whitespace_opportunities:
                for item in active_card.whitespace_opportunities:
                    st.markdown(f"- {escape_markdown_text(format_chem_text(item))}")
            else:
                st.caption(t("tab3_claim1_none_detected"))

            st.markdown(f"**:material/fact_check: {t('tab3_claim1_sec_unverified')}**")
            if active_card.unverified_performance_claims:
                for item in active_card.unverified_performance_claims:
                    st.markdown(f"- {escape_markdown_text(format_chem_text(item))}")
            else:
                st.caption(t("tab3_claim1_none_detected"))

        raw_exp = persistent_expander(
            t("tab3_claim1_raw_expander"),
            key="t3_claim1_raw_expander",
            icon=":material/article:",
        )
        if raw_exp.open:
            with raw_exp:
                st.markdown(format_markdown_blockquote(active_card.raw_claim_text))


# =============================================================================
# Main Tab 3 Entrypoint
# =============================================================================


def render_patents_tab(
    *,
    lang: str = "en",
    active_track: TechTrack = TechTrack.QSE_LMB,
    gemini_api_key: str = "",
    gemini_model: str = DEFAULT_TIER1_MODEL,
) -> None:
    """Render Tab 3: Patent Landscape & Paper-to-Patent Intelligence."""
    _ensure_tab3_state_defaults()

    def t(key: str, **kwargs: object) -> str:
        return get_text(key, lang, **kwargs)

    st.subheader(t("tab3_header"))
    st.caption(t("tab3_desc"))

    fuzzy_label = format_fuzzy_backend_label(get_fuzzy_backend(), lang)
    claim_engine_label = format_claim_engine_label(
        "gemini" if (gemini_api_key or "").strip() else "heuristic",
        gemini_model,
        lang,
    )
    st.caption(
        f":material/hub: {t('tab3_engine_caption', fuzzy=fuzzy_label, claim_engine=claim_engine_label)}"
    )

    # -------------------------------------------------------------------------
    # Section 1: Standalone Uploader + Demo Loader + IPC/CPC Preset Chips
    # -------------------------------------------------------------------------
    with st.container(border=True):
        st.markdown(f"#### :material/upload_file: {t('tab3_ingest_section')}")

        uploaded_files = st.file_uploader(
            t("tab3_upload_label"),
            type=["csv", "json"],
            accept_multiple_files=True,
            help=t("tab3_upload_help"),
            key="t3_file_uploader",
        )

        opt_col1, opt_col2 = st.columns([2.2, 2.0], vertical_alignment="bottom")
        with opt_col1:
            source_format = lang_segmented_control(
                t("tab3_source_format_label"),
                options=list(SOURCE_FORMAT_OPTIONS),
                canonical_key="t3_source_format",
                lang=lang,
                format_func=lambda opt: t(SOURCE_FORMAT_LABEL_KEYS[opt]),
                persist_state="session",
            )
        with opt_col2:
            append_upload = st.toggle(
                t("tab3_append_toggle"),
                key="t3_append_upload",
                persist_state="session",
            )

        if uploaded_files:
            st.caption(f":material/description: {t('tab3_staged_files', count=len(uploaded_files))}")

        with st.container(horizontal=True):
            ingest_clicked = st.button(
                t("tab3_btn_ingest"),
                type="primary",
                icon=":material/analytics:",
                disabled=not bool(uploaded_files),
                key="t3_ingest_btn",
            )
            st.button(
                t("tab3_btn_demo_qse"),
                icon=":material/science:",
                on_click=_load_demo_patents_cb,
                args=(DEMO_QSE_ID, "lens"),
                key="t3_load_demo_qse_btn",
            )
            st.button(
                t("tab3_btn_demo_ssb"),
                icon=":material/layers:",
                on_click=_load_demo_patents_cb,
                args=(DEMO_SSB_ID, "lens"),
                key="t3_load_demo_ssb_btn",
            )
            st.button(
                t("tab3_btn_clear"),
                icon=":material/delete_sweep:",
                on_click=_clear_patents_cb,
                disabled=not bool(st.session_state.get("patent_records")),
                key="t3_clear_patents_btn",
            )

        ingest_feedback_slot = st.container()
        flash_ingest_records = st.session_state.pop("_t3_ingest_flash_records", None)
        flash_ingest_errors: List[Tuple[str, str]] = list(
            st.session_state.pop("_t3_ingest_flash_errors", None) or []
        )

        if ingest_clicked and uploaded_files:
            payloads = [(f.name, f.getvalue()) for f in uploaded_files]
            parsed_records, parse_errors = parse_uploaded_patent_files(
                payloads,
                source_format=source_format,
            )
            if parsed_records:
                if append_upload:
                    combined = merge_patent_records(
                        st.session_state.get("patent_records") or [],
                        parsed_records,
                    )
                else:
                    combined = parsed_records
                st.session_state["patent_records"] = combined
                st.session_state["_t3_ingest_flash_records"] = len(combined)
                st.session_state["_t3_ingest_flash_errors"] = parse_errors
                st.rerun()
            else:
                with ingest_feedback_slot:
                    for fname, err_msg in parse_errors:
                        st.error(
                            t("tab3_ingest_error", filename=fname, error=err_msg),
                            icon=":material/error:",
                        )
                    if not parse_errors:
                        st.warning(t("tab3_ingest_empty"), icon=":material/warning:")

        st.divider()

        # IPC / CPC Preset Chips
        st.markdown(f"**:material/sell: {t('tab3_ipc_presets')}**")
        st.caption(t("tab3_ipc_presets_help"))
        selected_presets = lang_pills_multi(
            t("tab3_ipc_presets"),
            options=list(IPC_PRESET_CODES),
            canonical_key="t3_ipc_presets",
            lang=lang,
            format_func=lambda code: format_ipc_preset_label(code, lang),
            label_visibility="collapsed",
            persist_state="session",
        )
        with st.container(horizontal=True):
            st.button(
                t("tab3_ipc_btn_all"),
                icon=":material/done_all:",
                on_click=_select_all_presets_cb,
                key="t3_ipc_all_btn",
            )
            st.button(
                t("tab3_ipc_btn_track"),
                icon=":material/filter_alt:",
                on_click=_match_track_presets_cb,
                args=(active_track.value,),
                key="t3_ipc_track_btn",
            )
            st.button(
                t("tab3_ipc_btn_clear"),
                icon=":material/clear_all:",
                on_click=_clear_presets_cb,
                key="t3_ipc_clear_btn",
            )

    # -------------------------------------------------------------------------
    # Analyze Active Patent Records (Cached + Live Sync to `patent_summary`)
    # -------------------------------------------------------------------------
    raw_records: List[PatentRecord] = list(st.session_state.get("patent_records") or [])
    claim_reviews: List[Claim1ReviewCard] = list(st.session_state.get("claim1_reviews") or [])

    if raw_records:
        active_presets_arg = selected_presets if selected_presets else None
        filtered_records = (
            filter_patents_by_ipc_cpc(raw_records, preset_codes=active_presets_arg)
            if active_presets_arg is not None
            else raw_records
        )
        if active_presets_arg is not None:
            st.caption(
                f":material/filter_list: {t('tab3_ipc_active_status', shown=len(filtered_records), total=len(raw_records), count=len(active_presets_arg))}"
            )
        else:
            st.caption(f":material/database: {t('tab3_ipc_unfiltered_status', total=len(raw_records))}")

        shortlist_only = bool(st.session_state.get("t3_crossover_shortlist_only", False))
        tab1_papers = _get_tab1_papers_for_crossover(shortlist_only)
        heatmap_top_n = int(st.session_state.get("t3_heatmap_top_n", 12))

        summary = get_cached_patent_landscape(
            raw_records,
            papers=tab1_papers if tab1_papers else None,
            ipc_presets=active_presets_arg,
            claim_reviews=claim_reviews,
            top_n_assignees=heatmap_top_n,
        )
        st.session_state["patent_summary"] = summary

        if flash_ingest_records is not None or flash_ingest_errors:
            with ingest_feedback_slot:
                for fname, err_msg in flash_ingest_errors:
                    st.error(
                        t("tab3_ingest_error", filename=fname, error=err_msg),
                        icon=":material/error:",
                    )
                if flash_ingest_records is not None:
                    st.success(
                        t(
                            "tab3_ingest_success",
                            records=flash_ingest_records,
                            families=summary.unique_family_count,
                        ),
                        icon=":material/check_circle:",
                    )

        # KPI Strip
        kpis = compute_patent_portfolio_kpis(summary, tab1_paper_count=len(tab1_papers))
        k1, k2, k3, k4 = st.columns(4)
        with k1:
            with st.container(border=True, height="stretch"):
                st.metric(t("tab3_kpi_families"), f"{kpis.unique_families}")
                st.caption(
                    t(
                        "tab3_kpi_families_sub",
                        raw=kpis.raw_records,
                        ratio=f"{kpis.dedup_ratio:.2f}",
                    )
                )
        with k2:
            with st.container(border=True, height="stretch"):
                st.metric(t("tab3_kpi_assignees"), f"{kpis.normalized_assignees}")
                st.caption(t("tab3_kpi_assignees_sub", categories=kpis.active_categories))
        with k3:
            with st.container(border=True, height="stretch"):
                st.metric(t("tab3_kpi_max_family"), f"{kpis.max_family_size}")
                st.caption(t("tab3_kpi_max_family_sub", juris=kpis.jurisdiction_count))
        with k4:
            with st.container(border=True, height="stretch"):
                st.metric(t("tab3_kpi_crossovers"), f"{kpis.crossover_count}")
                st.caption(t("tab3_kpi_crossovers_sub", papers=kpis.tab1_paper_count))

        # ---------------------------------------------------------------------
        # Section 2: Theme-Native Apache ECharts (Families/Year, Categories, Heatmap)
        # ---------------------------------------------------------------------
        st.markdown(f"### :material/bar_chart: {t('tab3_charts_section')}")
        chart_alts = build_patent_chart_alts(summary, lang=lang)

        ch_left, ch_right = st.columns(2)
        with ch_left:
            with st.container(border=True, height="stretch"):
                st.markdown(f"**{t('tab3_family_chart')}**")
                spec_year = build_families_by_year_echarts_option(summary, lang=lang)
                if spec_year is not None:
                    st.echarts_chart(
                        spec_year,
                        width="stretch",
                        height=340,
                        theme="streamlit",
                        key="t3_chart_families_by_year",
                        alt=chart_alts["families_by_year"],
                    )
                else:
                    st.info(t("tab3_chart_no_data"), icon=":material/info:")

        with ch_right:
            with st.container(border=True, height="stretch"):
                st.markdown(f"**{t('tab3_assignee_chart')}**")
                spec_cat = build_assignee_categories_echarts_option(summary, lang=lang)
                if spec_cat is not None:
                    st.echarts_chart(
                        spec_cat,
                        width="stretch",
                        height=340,
                        theme="streamlit",
                        key="t3_chart_assignee_categories",
                        alt=chart_alts["assignee_categories"],
                    )
                else:
                    st.info(t("tab3_chart_no_data"), icon=":material/info:")

        # Expandable Top Normalized Assignees Leaderboard (lazy on expand)
        if summary.families:
            top_assignee_count = len(
                {localize_assignee_display(fam.normalized_assignee, lang) for fam in summary.families}
            )
            top_exp = persistent_expander(
                t("tab3_top_assignees_expander", count=top_assignee_count),
                key="t3_top_assignees_expander",
                icon=":material/corporate_fare:",
            )
            if top_exp.open:
                with top_exp:
                    top_assignees_df = build_top_assignees_dataframe(summary.families, lang=lang)
                    render_table_double_click_hint(lang=lang)
                    st.dataframe(
                        top_assignees_df,
                        hide_index=True,
                        width="stretch",
                        key="t3_df_top_assignees",
                        alt=t("tab3_top_assignees_table_alt"),
                    )

        # Assignee x CPC White-Space Heatmap
        with st.container(border=True):
            hm_hdr_col, hm_ctrl_col = st.columns([3.5, 1.5], vertical_alignment="center")
            with hm_hdr_col:
                st.markdown(f"#### :material/grid_on: {t('tab3_whitespace_heatmap')}")
            with hm_ctrl_col:
                st.slider(
                    t("tab3_whitespace_top_n"),
                    min_value=5,
                    max_value=20,
                    step=1,
                    key="t3_heatmap_top_n",
                    persist_state="session",
                )

            spec_heat = build_whitespace_heatmap_echarts_option(summary, lang=lang)
            if spec_heat is not None:
                st.echarts_chart(
                    spec_heat,
                    width="stretch",
                    height=compute_whitespace_heatmap_height(summary),
                    theme="streamlit",
                    key="t3_chart_whitespace_heatmap",
                    alt=chart_alts["whitespace_heatmap"],
                )
                opps_exp = persistent_expander(
                    t("tab3_whitespace_opps_title"),
                    key="t3_whitespace_opps_expander",
                    default_expanded=True,
                    icon=":material/explore:",
                )
                if opps_exp.open:
                    opps_df = build_whitespace_opportunities_dataframe(
                        summary.whitespace_matrix, lang=lang
                    )
                    if not opps_df.empty:
                        with opps_exp:
                            col_cov = get_text("tab3_col_coverage", lang)
                            render_table_double_click_hint(lang=lang)
                            st.dataframe(
                                opps_df,
                                hide_index=True,
                                width="stretch",
                                key="t3_df_whitespace_opps",
                                column_config={
                                    col_cov: st.column_config.ProgressColumn(
                                        col_cov,
                                        min_value=0.0,
                                        max_value=100.0,
                                        format="%.0f%%",
                                    ),
                                },
                                alt=t("tab3_whitespace_opps_table_alt"),
                            )
            else:
                st.info(t("tab3_chart_no_data"), icon=":material/info:")

        # ---------------------------------------------------------------------
        # Section 3: Deduplicated Simple Families Explorer (Clickable GP + Lens Links)
        # ---------------------------------------------------------------------
        st.markdown(f"### :material/table_view: {t('tab3_families_section')}")
        flt_col1, flt_col2 = st.columns([2.6, 1.6], vertical_alignment="bottom")
        with flt_col1:
            search_query = st.text_input(
                t("tab3_filter_search_label"),
                placeholder=t("tab3_filter_search_placeholder"),
                key="t3_family_search",
                persist_state="session",
            )
        with flt_col2:
            cat_filter = lang_selectbox(
                t("tab3_filter_category_label"),
                options=list(CATEGORY_FILTER_OPTIONS),
                canonical_key="t3_category_filter",
                lang=lang,
                format_func=lambda opt: (
                    t("tab3_filter_category_all")
                    if opt == "all"
                    else get_localized_category_label(opt, lang)
                ),
                persist_state="session",
            )

        families_df = build_families_explorer_dataframe(
            summary.families,
            lang=lang,
            search_query=search_query,
            category_filter=cat_filter,
        )
        st.caption(
            t("tab3_families_showing", shown=len(families_df), total=len(summary.families))
        )
        col_gp = get_text("tab3_col_gp_link", lang)
        col_lens = get_text("tab3_col_lens_link", lang)
        col_size = get_text("tab3_col_family_size", lang)
        col_year = get_text("tab3_col_year", lang)
        render_table_double_click_hint(lang=lang)
        st.dataframe(
            families_df,
            hide_index=True,
            width="stretch",
            key="t3_df_families_explorer",
            column_config={
                col_year: st.column_config.NumberColumn(col_year, format="%d"),
                col_size: st.column_config.NumberColumn(col_size, format="%d"),
                col_gp: st.column_config.LinkColumn(
                    col_gp,
                    display_text=t("tab3_link_open_gp"),
                ),
                col_lens: st.column_config.LinkColumn(
                    col_lens,
                    display_text=t("tab3_link_open_lens"),
                ),
            },
            alt=t("tab3_families_table_alt"),
        )

        # ---------------------------------------------------------------------
        # Section 4: Tab 1 PI / Institution-to-Patent Crossover Table
        # ---------------------------------------------------------------------
        st.markdown(f"### :material/hub: {t('tab3_crossover_title')}")
        st.caption(t("tab3_crossover_desc"))

        all_tab1_entries = list(st.session_state.get("lit_entries") or [])
        if not all_tab1_entries:
            st.info(t("tab3_crossover_no_papers"), icon=":material/info:")
        else:
            st.toggle(
                t("tab3_crossover_shortlist_only"),
                key="t3_crossover_shortlist_only",
                persist_state="session",
            )
            if not summary.paper_patent_crossovers:
                st.info(t("tab3_crossover_no_matches"), icon=":material/info:")
            else:
                cross_df = build_crossover_dataframe(
                    summary.paper_patent_crossovers,
                    summary.families,
                    lang=lang,
                )
                col_score = get_text("tab3_col_fuzzy_score", lang)
                render_table_double_click_hint(lang=lang)
                st.dataframe(
                    cross_df,
                    hide_index=True,
                    width="stretch",
                    key="t3_df_crossovers",
                    column_config={
                        col_score: st.column_config.ProgressColumn(
                            col_score,
                            min_value=0.0,
                            max_value=100.0,
                            format="%.0f%%",
                        ),
                        col_gp: st.column_config.LinkColumn(
                            col_gp,
                            display_text=t("tab3_link_open_gp"),
                        ),
                        col_lens: st.column_config.LinkColumn(
                            col_lens,
                            display_text=t("tab3_link_open_lens"),
                        ),
                    },
                    alt=t("tab3_crossover_table_alt"),
                )
    else:
        st.session_state["patent_summary"] = None
        with st.container(border=True):
            st.info(
                t("tab3_empty_state_desc"),
                title=t("tab3_empty_state_title"),
                icon=":material/gavel:",
            )

    st.divider()

    # -------------------------------------------------------------------------
    # Section 5: Interactive Claim 1 Breakdown & White-Space Review Card
    # (Always available 100% standalone even before uploading a patent CSV!)
    # -------------------------------------------------------------------------
    _render_claim1_section(
        lang=lang,
        active_track=active_track,
        gemini_api_key=gemini_api_key,
        gemini_model=gemini_model,
    )
