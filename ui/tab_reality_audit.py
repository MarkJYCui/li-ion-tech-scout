"""
Tab 2 UI: Full-Text Practical Reality Audit (Tier 2 Deep Manuscript Screening).

Provides:
- 100% standalone PDF drag-and-drop uploader (1 to N battery manuscript PDFs) using
  `scouting/pdf_reader.py` (`pdfplumber` primary + `pypdf` fallback) and
  `Tier2FullTextExtractor` (Gemini API when configured, deterministic offline heuristic fallback).
- Optional convenience strip surfacing papers shortlisted in Tab 1 with one-click
  Open-Access PDF / DOI links and live audited-status indicators.
- Deterministic Practical-Cell Reality Scorecard showing Practical / Borderline /
  Omitted in Full Text / Confirmed Lab-to-Commercial Gap badges, Derived (First-Principles)
  N/P & E/C formulas and assumptions, verbatim manuscript quotes with page numbers,
  and real-time synchronization with sidebar editable benchmark thresholds.
- Side-by-side multi-manuscript comparison table, ECharts status breakdown chart,
  and one-click `.xlsx` and `.csv` downloads.
"""

from __future__ import annotations

import difflib
import hashlib
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import pandas as pd
import streamlit as st

from chem_format import format_chem_text
from export_engine import generate_audit_comparison_csv, generate_audit_comparison_xlsx
from localization import SUPPORTED_LANGUAGES, get_text
from models import (
    AuditStatus,
    BenchmarkThresholdProfile,
    DerivedCalculation,
    LiteratureScoutEntry,
    MetricAuditItem,
    RealityAuditReport,
    TechTrack,
    ValueProvenance,
    normalize_doi,
)
from samples.demo_loader import (
    DEMO_QSE_ID,
    DEMO_SSB_ID,
    DemoFullTextExample,
    load_demo_fulltext_examples,
    load_demo_meta,
)
from scouting.domain_config import DEFAULT_TIER1_MODEL
from scouting.extractor import (
    FatalAPIError,
    HardQuotaError,
    Tier2FullTextExtractor,
    redact_api_keys,
)
from scouting.reality_audit import (
    _EVIDENCE_FIELD_MAP,
    audit_manuscript,
    get_applicable_metrics,
    get_benchmark_metadata,
    get_benchmark_profile,
)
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
# Constants & Pure Analytics / Formatting Helpers (Unit-Testable Without Streamlit)
# =============================================================================

TRACK_LABEL_KEYS: Dict[TechTrack, str] = {
    TechTrack.QSE_LMB: "track_qse_lmb",
    TechTrack.SSB: "track_ssb",
    TechTrack.CONVENTIONAL_LI: "track_conventional_li",
}

METRIC_LABEL_KEYS: Dict[str, str] = {
    "areal_loading": "metric_areal_loading",
    "np_ratio": "metric_np_ratio",
    "ec_ratio": "metric_ec_ratio",
    "ec_ratio_implied": "metric_ec_ratio",
    "liquid_plasticizer": "metric_liquid_plasticizer",
    "stack_pressure": "metric_stack_pressure",
    "separator_thickness": "metric_separator_thickness",
    "operating_temp": "metric_operating_temp",
    "cell_format": "metric_cell_format",
}

EVIDENCE_FIELD_LABEL_KEYS: Dict[str, str] = {
    "electrolyte_system": "tab2_field_electrolyte_system",
    "cathode_material": "tab2_field_cathode_material",
    "anode_material": "tab2_field_anode_material",
    "areal_loading_mah_cm2": "tab2_field_areal_loading_mah_cm2",
    "areal_loading": "metric_areal_loading",
    "cathode_active_mass_loading_mg_cm2": "tab2_field_cathode_active_mass_loading_mg_cm2",
    "electrode_diameter_mm": "tab2_field_electrode_diameter_mm",
    "reported_np_ratio": "tab2_field_reported_np_ratio",
    "np_ratio": "metric_np_ratio",
    "li_foil_thickness_um": "tab2_field_li_foil_thickness_um",
    "anode_free": "tab2_field_anode_free",
    "reported_ec_ratio_g_ah": "tab2_field_reported_ec_ratio_g_ah",
    "reported_ec_ratio_ul_mah": "tab2_field_reported_ec_ratio_ul_mah",
    "ec_ratio": "metric_ec_ratio",
    "ec_ratio_implied": "metric_ec_ratio",
    "electrolyte_volume_ul": "tab2_field_electrolyte_volume_ul",
    "electrolyte_density_g_ml": "tab2_field_electrolyte_density_g_ml",
    "liquid_plasticizer_wt_pct": "tab2_field_liquid_plasticizer_wt_pct",
    "liquid_plasticizer": "metric_liquid_plasticizer",
    "stack_pressure_mpa": "tab2_field_stack_pressure_mpa",
    "stack_pressure": "metric_stack_pressure",
    "electrolyte_separator_thickness_um": "tab2_field_electrolyte_separator_thickness_um",
    "separator_thickness": "metric_separator_thickness",
    "operating_temp_c": "tab2_field_operating_temp_c",
    "operating_temp": "metric_operating_temp",
    "cold_test_temp_c": "tab2_field_cold_test_temp_c",
    "cell_format": "tab2_field_cell_format",
    "cell_capacity_mah": "tab2_field_cell_capacity_mah",
    "cycle_life_count": "tab2_field_cycle_life_count",
    "capacity_retention_pct": "tab2_field_capacity_retention_pct",
    "coulombic_efficiency_pct": "tab2_field_coulombic_efficiency_pct",
    "ionic_conductivity_ms_cm": "tab2_field_ionic_conductivity_ms_cm",
}

LINK_SHORTLIST_AUTO: str = "__auto__"
LINK_SHORTLIST_NONE: str = "__none__"

_DOI_EXTRACT_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>\]\)]+)", re.IGNORECASE)
_DERIVED_FULL_PAREN_RE = re.compile(
    r"\s*\(\s*Derived(?:\s*\(First-Principles\))?\s*\)",
    re.IGNORECASE,
)
_DERIVED_SEMI_RE = re.compile(
    r";\s*Derived(?:\s*\(First-Principles\))?",
    re.IGNORECASE,
)
_NON_ALNUM_SPACE_RE = re.compile(r"[^\w]+", re.UNICODE)

_RAPIDFUZZ_UNSET = object()
_RAPIDFUZZ_MODULE_CACHE: Any = _RAPIDFUZZ_UNSET


def _import_rapidfuzz() -> Any:
    """Lazily import `rapidfuzz` (MIT primary fuzzy matcher) with cached lookup."""
    global _RAPIDFUZZ_MODULE_CACHE
    if _RAPIDFUZZ_MODULE_CACHE is _RAPIDFUZZ_UNSET:
        try:
            import rapidfuzz  # type: ignore[import-not-found]

            _RAPIDFUZZ_MODULE_CACHE = rapidfuzz
        except ImportError:
            _RAPIDFUZZ_MODULE_CACHE = None
    return _RAPIDFUZZ_MODULE_CACHE

STATUS_LABEL_KEYS: Dict[AuditStatus, str] = {
    AuditStatus.PRACTICAL: "status_practical",
    AuditStatus.BORDERLINE: "status_borderline",
    AuditStatus.OMITTED: "status_omitted",
    AuditStatus.LAB_GAP: "status_lab_gap",
    AuditStatus.NOT_APPLICABLE: "status_not_applicable",
}

STATUS_FILTER_OPTIONS: Tuple[str, ...] = (
    "all",
    AuditStatus.PRACTICAL.value,
    AuditStatus.BORDERLINE.value,
    AuditStatus.OMITTED.value,
    AuditStatus.LAB_GAP.value,
)

TAB2_STATUS_LEGEND_DESC_KEYS: Dict[AuditStatus, str] = {
    AuditStatus.PRACTICAL: "tab2_legend_practical",
    AuditStatus.BORDERLINE: "tab2_legend_borderline",
    AuditStatus.OMITTED: "tab2_legend_omitted",
    AuditStatus.LAB_GAP: "tab2_legend_lab_gap",
}

TAB2_STATUS_LEGEND_DESC_EN: Dict[AuditStatus, str] = {
    status: get_text(key, "en") for status, key in TAB2_STATUS_LEGEND_DESC_KEYS.items()
}

TAB2_BENCHMARKS_GUIDE_TITLE_EN: str = get_text("tab2_benchmarks_guide_title", "en")
TAB2_BENCHMARKS_GUIDE_EN: str = get_text("tab2_benchmarks_guide", "en")


@dataclass(frozen=True)
class AuditPortfolioKPIs:
    """Aggregate KPI counts across all audited manuscripts in Tab 2."""

    audited_count: int
    mean_readiness: float
    total_practical: int
    total_borderline: int
    total_omitted: int
    total_lab_gaps: int
    total_derived: int


def get_localized_metric_label(metric_key: str, lang: str = "en") -> str:
    """Return localized display name for an audited battery metric key."""
    loc_key = METRIC_LABEL_KEYS.get(metric_key)
    if loc_key:
        return get_text(loc_key, lang)
    return metric_key.replace("_", " ").title()


def get_localized_evidence_field_label(field_name: str, lang: str = "en") -> str:
    """Map an internal `ExtractedExperimentalMetrics` field name to a localized label."""
    norm = (field_name or "").strip().lower()
    loc_key = EVIDENCE_FIELD_LABEL_KEYS.get(norm)
    if loc_key:
        return get_text(loc_key, lang)
    if norm in METRIC_LABEL_KEYS:
        return get_text(METRIC_LABEL_KEYS[norm], lang)
    cleaned = norm.replace("_", " ").strip()
    return cleaned.title() if cleaned else get_text("tab2_status_na", lang)


def localize_metric_value_display(
    item: MetricAuditItem,
    lang: str = "en",
    *,
    compact: bool = False,
) -> str:
    """
    Format `item.value_display` with chemistry typography and localized Derived tags
    so English `(Derived (First-Principles))` never leaks into 简体中文 or 繁體中文（香港） mode.
    """
    raw = format_chem_text(item.value_display or "")
    if item.provenance != ValueProvenance.DERIVED_FIRST_PRINCIPLES:
        return raw

    tag = get_text("tab2_derived_short_tag" if compact else "tab2_derived_badge", lang)
    has_full_paren = bool(_DERIVED_FULL_PAREN_RE.search(raw))
    has_semi = bool(_DERIVED_SEMI_RE.search(raw))

    if has_full_paren:
        stripped = _DERIVED_FULL_PAREN_RE.sub("", raw).strip()
        if compact:
            return f"{stripped}{tag}" if tag.startswith("（") else f"{stripped} {tag}"
        return f"{stripped} ({tag})"

    if has_semi:
        if compact:
            # e.g. "14.40 g/Ah (12 µL/mAh; Derived (First-Principles))" -> "14.40 g/Ah (12 µL/mAh) (Derived)" / "…（反算）"
            cleaned = _DERIVED_SEMI_RE.sub("", raw).strip()
            return f"{cleaned}{tag}" if tag.startswith("（") else f"{cleaned} {tag}"
        return _DERIVED_SEMI_RE.sub(f"; {tag}", raw)

    # No English derived suffix present in value_display yet; append localized tag cleanly
    if tag not in raw:
        if compact:
            return f"{raw}{tag}" if tag.startswith("（") else f"{raw} {tag}"
        return f"{raw} ({tag})"
    return raw


def build_status_breakdown_chart_alt(kpis: AuditPortfolioKPIs, lang: str = "en") -> str:
    """Build a concise, takeaway-oriented dynamic `alt` text for the Tab 2 status chart."""
    if kpis.audited_count <= 0:
        return get_text("tab2_comparison_chart_alt", lang)
    return get_text(
        "tab2_comparison_chart_alt_dynamic",
        lang,
        count=kpis.audited_count,
        mean=kpis.mean_readiness,
        practical=kpis.total_practical,
        borderline=kpis.total_borderline,
        omitted=kpis.total_omitted,
        lab_gap=kpis.total_lab_gaps,
    )


def get_localized_status_label(status: AuditStatus, lang: str = "en") -> str:
    """Return localized display label for an `AuditStatus`."""
    return get_text(STATUS_LABEL_KEYS.get(status, "status_not_applicable"), lang)


def get_localized_provenance_label(provenance: ValueProvenance, lang: str = "en") -> str:
    """Return localized display label for a `ValueProvenance`."""
    if provenance == ValueProvenance.DERIVED_FIRST_PRINCIPLES:
        return get_text("tab2_derived_badge", lang)
    if provenance == ValueProvenance.DIRECTLY_REPORTED:
        return get_text("tab2_reported_badge", lang)
    return get_text("status_omitted", lang)


def format_status_badge(status: AuditStatus, lang: str = "en") -> str:
    """Return a native Streamlit Markdown badge pairing color, Material icon, and text."""
    label = escape_badge_text(get_localized_status_label(status, lang))
    if status == AuditStatus.PRACTICAL:
        return f":green-badge[:material/check_circle: {label}]"
    if status == AuditStatus.BORDERLINE:
        return f":orange-badge[:material/warning: {label}]"
    if status == AuditStatus.OMITTED:
        return f":yellow-badge[:material/visibility_off: {label}]"
    if status == AuditStatus.LAB_GAP:
        return f":red-badge[:material/error: {label}]"
    return f":gray-badge[:material/remove_circle_outline: {label}]"


def build_scorecard_status_legend(lang: str = "en") -> str:
    """Return a compact 1-line status key pairing the 4 scorecard badges with localized meanings."""
    is_zh = (lang or "en").strip().lower().startswith("zh")
    parts: List[str] = []
    for status in (
        AuditStatus.PRACTICAL,
        AuditStatus.BORDERLINE,
        AuditStatus.OMITTED,
        AuditStatus.LAB_GAP,
    ):
        badge = format_status_badge(status, lang)
        desc = get_text(TAB2_STATUS_LEGEND_DESC_KEYS[status], lang)
        parts.append(f"{badge}（{desc}）" if is_zh else f"{badge} ({desc})")
    return " · ".join(parts)


def format_provenance_badge(provenance: ValueProvenance, lang: str = "en") -> str:
    """Return a native Streamlit Markdown badge for Directly Reported vs Derived provenance."""
    label = escape_badge_text(get_localized_provenance_label(provenance, lang))
    if provenance == ValueProvenance.DERIVED_FIRST_PRINCIPLES:
        return f":violet-badge[:material/calculate: {label}]"
    if provenance == ValueProvenance.DIRECTLY_REPORTED:
        return f":blue-badge[:material/verified: {label}]"
    return f":yellow-badge[:material/help_outline: {label}]"


def format_parser_label(backend: str, lang: str = "en") -> str:
    """Return a plain-language localized label for the PDF parser backend."""
    normalized = (backend or "").strip().lower()
    if normalized == "pdfplumber":
        return get_text("tab2_parser_pdfplumber", lang)
    if normalized == "pypdf":
        return get_text("tab2_parser_pypdf", lang)
    return backend or get_text("tab2_parser_pdfplumber", lang)


def format_extractor_label(method: str, model_name: str = "", lang: str = "en") -> str:
    """Return a plain-language localized label for the Tier 2 extraction engine."""
    normalized = (method or "").strip().lower()
    if normalized == "gemini":
        return get_text("tab2_extractor_gemini", lang, model=model_name or DEFAULT_TIER1_MODEL)
    if normalized == "heuristic_fallback":
        return get_text("tab2_extractor_fallback", lang)
    return get_text("tab2_extractor_offline", lang)


def compute_audit_portfolio_kpis(
    reports: Sequence[RealityAuditReport],
) -> AuditPortfolioKPIs:
    """Compute summary portfolio KPIs across all audited manuscripts."""
    if not reports:
        return AuditPortfolioKPIs(
            audited_count=0,
            mean_readiness=0.0,
            total_practical=0,
            total_borderline=0,
            total_omitted=0,
            total_lab_gaps=0,
            total_derived=0,
        )
    count = len(reports)
    mean_score = round(sum(r.overall_readiness_score for r in reports) / count, 1)
    return AuditPortfolioKPIs(
        audited_count=count,
        mean_readiness=mean_score,
        total_practical=sum(r.practical_count for r in reports),
        total_borderline=sum(r.borderline_count for r in reports),
        total_omitted=sum(r.omitted_count for r in reports),
        total_lab_gaps=sum(r.lab_gap_count for r in reports),
        total_derived=sum(len(r.derived_calculations) for r in reports),
    )


def sync_audits_to_profile(
    reports: Sequence[RealityAuditReport],
    *,
    active_track: TechTrack,
    benchmark_profile: BenchmarkThresholdProfile,
) -> List[RealityAuditReport]:
    """
    Deterministically re-audit any report whose track or benchmark profile differs
    from the currently active sidebar settings, preserving `audit_id` and `metrics`.
    """
    resolved_profile = (
        benchmark_profile.model_copy(update={"track": active_track})
        if benchmark_profile.track != active_track
        else benchmark_profile
    )
    synced: List[RealityAuditReport] = []
    for report in reports:
        if report.track == active_track and report.benchmark_profile == resolved_profile:
            synced.append(report)
        else:
            synced.append(
                audit_manuscript(
                    report.metrics,
                    profile=resolved_profile,
                    track=active_track,
                    audit_id=report.audit_id,
                )
            )
    return synced


def merge_audit_reports(
    existing: Sequence[RealityAuditReport],
    incoming: Sequence[RealityAuditReport],
) -> List[RealityAuditReport]:
    """
    Prepend newly audited reports while deduplicating by `audit_id`
    (new results replace older entries with the same `audit_id`).
    """
    incoming_ids = {r.audit_id for r in incoming}
    deduped_incoming: List[RealityAuditReport] = []
    seen_new: Set[str] = set()
    for rep in incoming:
        if rep.audit_id not in seen_new:
            seen_new.add(rep.audit_id)
            deduped_incoming.append(rep)
    preserved_existing = [r for r in existing if r.audit_id not in incoming_ids]
    return deduped_incoming + preserved_existing


def merge_demo_fulltext_examples(
    existing: Sequence[DemoFullTextExample],
    incoming: Sequence[DemoFullTextExample],
) -> List[DemoFullTextExample]:
    """
    Prepend incoming demo full-text examples while merging by `example_id`
    so archetype labels for previously loaded examples are never overwritten.
    """
    incoming_ids = {ex.example_id for ex in incoming}
    deduped_incoming: List[DemoFullTextExample] = []
    seen_new: Set[str] = set()
    for ex in incoming:
        if ex.example_id not in seen_new:
            seen_new.add(ex.example_id)
            deduped_incoming.append(ex)
    preserved = [ex for ex in existing if ex.example_id not in incoming_ids]
    return deduped_incoming + preserved


def _extract_page1_slice(pdf_text: str, max_chars: int = 4500) -> str:
    """Return Page 1 text (avoiding References DOIs at the end of a manuscript)."""
    raw = pdf_text or ""
    p2_idx = raw.find("[Page 2]")
    head = raw[:p2_idx] if p2_idx > 0 else raw
    head = head.replace("[Page 1]", " ").strip()
    return head[:max_chars]


def _extract_candidate_dois(text: str) -> List[str]:
    """Extract normalized DOI strings from a snippet of PDF metadata or Page 1 text."""
    found: List[str] = []
    seen: Set[str] = set()
    for match in _DOI_EXTRACT_RE.finditer(text or ""):
        cleaned = match.group(1).rstrip(".,;:)]}")
        norm = normalize_doi(cleaned)
        if norm and norm not in seen:
            seen.add(norm)
            found.append(norm)
    return found


def _normalize_title_text(text: str) -> str:
    """Normalize a paper title or filename for robust cross-matching."""
    s = unicodedata.normalize("NFKC", text or "").lower()
    s = _NON_ALNUM_SPACE_RE.sub(" ", s).replace("_", " ")
    return " ".join(s.split())


def _title_similarity_score(norm_a: str, norm_b: str) -> float:
    """Return a 0–100 fuzzy title similarity score using rapidfuzz (with difflib fallback)."""
    if not norm_a or not norm_b:
        return 0.0
    if norm_a == norm_b:
        return 100.0
    rf = _import_rapidfuzz()
    if rf is not None:
        r_direct = float(rf.fuzz.ratio(norm_a, norm_b))
        r_sorted = float(rf.fuzz.token_sort_ratio(norm_a, norm_b))
        return 0.5 * r_direct + 0.5 * r_sorted
    r_direct = difflib.SequenceMatcher(None, norm_a, norm_b).ratio() * 100.0
    sorted_a = " ".join(sorted(norm_a.split()))
    sorted_b = " ".join(sorted(norm_b.split()))
    r_sorted = difflib.SequenceMatcher(None, sorted_a, sorted_b).ratio() * 100.0
    return 0.5 * r_direct + 0.5 * r_sorted


def match_pdf_to_shortlisted_paper(
    shortlisted_entries: Sequence[LiteratureScoutEntry],
    *,
    document_title: str = "",
    source_filename: str = "",
    pdf_text: str = "",
    pdf_metadata: Optional[Dict[str, Optional[str]]] = None,
    title_score_threshold: float = 82.0,
) -> Optional[str]:
    """
    Match an uploaded PDF to a Tab 1 shortlisted paper by:
      1. Exact normalized DOI match (from PDF metadata, Page 1 text, or filename)
      2. Exact/containment or fuzzy title match (`rapidfuzz` primary, `difflib` fallback)

    Returns the matched `paper.paper_id` or `None` when no confident match exists.
    """
    if not shortlisted_entries:
        return None

    page1_text = _extract_page1_slice(pdf_text)
    meta_values = [
        str(v).strip()
        for v in (pdf_metadata or {}).values()
        if v is not None and str(v).strip()
    ]
    filename_str = (source_filename or "").strip()

    # 1. Exact normalized DOI matching
    doi_to_paper_id: Dict[str, str] = {}
    for entry in shortlisted_entries:
        norm_doi = normalize_doi(entry.paper.doi)
        if norm_doi and norm_doi not in doi_to_paper_id:
            doi_to_paper_id[norm_doi] = entry.paper.paper_id

    if doi_to_paper_id:
        doi_sources = [*meta_values, page1_text, filename_str]
        for snippet in doi_sources:
            for cand_doi in _extract_candidate_dois(snippet):
                if cand_doi in doi_to_paper_id:
                    return doi_to_paper_id[cand_doi]

        # Literal fallback (catches DOIs with slashes replaced by '_' in filenames or unusual chars)
        haystack_lower = "\n".join(doi_sources).lower()
        haystack_slash = haystack_lower.replace("_", "/")
        for norm_doi, pid in doi_to_paper_id.items():
            if norm_doi in haystack_lower or norm_doi in haystack_slash:
                return pid

    # 2. Normalized & fuzzy title matching
    norm_page1 = _normalize_title_text(page1_text)
    candidate_titles: List[str] = []
    seen_cands: Set[str] = set()
    raw_candidates = [
        document_title,
        (pdf_metadata or {}).get("title") or "",
        Path(filename_str).stem if filename_str else "",
    ]
    for raw_c in raw_candidates:
        norm_c = _normalize_title_text(raw_c)
        if norm_c and norm_c not in seen_cands:
            seen_cands.add(norm_c)
            candidate_titles.append(norm_c)

    best_pid: Optional[str] = None
    best_score: float = 0.0

    for entry in shortlisted_entries:
        norm_paper_title = _normalize_title_text(entry.paper.title)
        if not norm_paper_title:
            continue

        paper_score = 0.0
        # Full paper title appears verbatim in normalized Page 1 text
        if len(norm_paper_title) >= 24 and norm_paper_title in norm_page1:
            paper_score = 100.0
        else:
            for norm_cand in candidate_titles:
                if norm_cand == norm_paper_title:
                    paper_score = 100.0
                    break
                # Handle truncated filenames/titles that are a long prefix of the full title
                if (
                    len(norm_cand) >= 28
                    and len(norm_cand.split()) >= 5
                    and norm_paper_title.startswith(norm_cand)
                ):
                    paper_score = max(paper_score, 95.0)
                    continue
                if (
                    len(norm_paper_title) >= 28
                    and len(norm_paper_title.split()) >= 5
                    and norm_cand.startswith(norm_paper_title)
                ):
                    paper_score = max(paper_score, 95.0)
                    continue
                if (
                    len(norm_cand) < 12
                    or len(norm_paper_title) < 12
                    or len(norm_cand.split()) < 3
                    or len(norm_paper_title.split()) < 3
                ):
                    continue
                len_ratio = min(len(norm_cand), len(norm_paper_title)) / max(
                    len(norm_cand), len(norm_paper_title)
                )
                if len_ratio < 0.60:
                    continue
                sim = _title_similarity_score(norm_cand, norm_paper_title)
                if sim > paper_score:
                    paper_score = sim

        if paper_score > best_score:
            best_score = paper_score
            best_pid = entry.paper.paper_id

    if best_pid is not None and best_score >= title_score_threshold:
        return best_pid
    return None


def audit_uploaded_pdf_bytes(
    pdf_bytes: bytes,
    *,
    filename: str,
    active_track: TechTrack,
    benchmark_profile: BenchmarkThresholdProfile,
    gemini_api_key: str = "",
    gemini_model: str = DEFAULT_TIER1_MODEL,
    strip_references: bool = True,
    strict_quote_grounding: bool = True,
    extractor: Optional[Tier2FullTextExtractor] = None,
    paper_id: Optional[str] = None,
    shortlisted_entries: Optional[Sequence[LiteratureScoutEntry]] = None,
    auto_match_shortlist: bool = True,
) -> Tuple[RealityAuditReport, Dict[str, Any]]:
    """
    Run the end-to-end Tab 2 backend pipeline on uploaded PDF bytes:
      1. `pdfplumber` (MIT primary) + `pypdf` (BSD fallback) parsing
      2. Tier 2 verbatim-grounded extraction (Gemini when key present, else heuristic)
      3. Optional Tab 1 shortlist linking (explicit `paper_id` or DOI/fuzzy-title auto-match)
      4. Deterministic practical-cell reality audit with first-principles N/P & E/C math

    Returns `(RealityAuditReport, parser_and_extraction_metadata)`.
    Raises `ValueError("EMPTY_PDF_TEXT")` if no text can be extracted from the PDF.
    """
    resolved_model = (gemini_model or "").strip() or DEFAULT_TIER1_MODEL
    explicit_pid = (paper_id or "").strip() or None
    active_extractor = extractor or Tier2FullTextExtractor(
        api_key=(gemini_api_key or "").strip() or None,
        model_name=resolved_model,
    )
    extraction_result = active_extractor.extract_from_pdf(
        pdf_bytes,
        track=active_track,
        paper_id=explicit_pid,
        source_filename=filename,
        strip_references=strip_references,
        strict_quote_grounding=strict_quote_grounding,
    )
    if not (extraction_result.document.text or "").strip():
        raise ValueError("EMPTY_PDF_TEXT")

    linked_paper_id: Optional[str] = explicit_pid or extraction_result.metrics.paper_id
    link_source: Optional[str] = "manual" if explicit_pid else None
    if linked_paper_id is None and auto_match_shortlist and shortlisted_entries:
        matched_pid = match_pdf_to_shortlisted_paper(
            shortlisted_entries,
            document_title=extraction_result.metrics.document_title,
            source_filename=extraction_result.document.source_filename or filename,
            pdf_text=extraction_result.document.text,
            pdf_metadata=extraction_result.document.metadata,
        )
        if matched_pid:
            linked_paper_id = matched_pid
            link_source = "auto"

    metrics = (
        extraction_result.metrics.model_copy(update={"paper_id": linked_paper_id})
        if linked_paper_id and extraction_result.metrics.paper_id != linked_paper_id
        else extraction_result.metrics
    )

    report = audit_manuscript(
        metrics,
        profile=benchmark_profile,
        track=active_track,
    )
    meta: Dict[str, Any] = {
        "source_filename": extraction_result.document.source_filename or filename,
        "parser_backend": extraction_result.document.parser_backend,
        "page_count": extraction_result.document.page_count,
        "tables_count": len(extraction_result.document.tables),
        "references_stripped": extraction_result.document.references_stripped,
        "extraction_method": extraction_result.extraction_method,
        "model_name": extraction_result.model_name or resolved_model,
        "fallback_reason": extraction_result.fallback_reason,
        "llm_requests_used": extraction_result.llm_requests_used,
        "warnings": list(extraction_result.warnings),
        "linked_paper_id": linked_paper_id,
        "link_source": link_source,
    }
    return report, meta


def find_metric_evidence_entries(
    report: RealityAuditReport,
    item: MetricAuditItem,
) -> List[Tuple[Optional[int], Optional[str], str]]:
    """
    Return `(page_number, section, quote)` tuples matching `item.metric_key` from
    `report.metrics.evidence_quotes`, falling back to `item.verbatim_quote` when needed.
    """
    target_fields = {f.lower() for f in _EVIDENCE_FIELD_MAP.get(item.metric_key, (item.metric_key,))}
    matched: List[Tuple[Optional[int], Optional[str], str]] = []
    seen_quotes: Set[str] = set()

    for ev in report.metrics.evidence_quotes:
        if ev.field_name.strip().lower() in target_fields:
            q_clean = ev.quote.strip()
            if q_clean and q_clean not in seen_quotes:
                seen_quotes.add(q_clean)
                matched.append((ev.page_number, ev.section, q_clean))

    if not matched and item.verbatim_quote:
        for part in item.verbatim_quote.split(" | "):
            q_clean = part.strip()
            if q_clean and q_clean not in seen_quotes:
                seen_quotes.add(q_clean)
                matched.append((None, None, q_clean))

    return matched


def _short_status_tag(status: AuditStatus, lang: str) -> str:
    if status == AuditStatus.PRACTICAL:
        return get_text("tab2_col_practical", lang)
    if status == AuditStatus.BORDERLINE:
        return get_text("tab2_col_borderline", lang)
    if status == AuditStatus.OMITTED:
        return get_text("tab2_col_omitted", lang)
    if status == AuditStatus.LAB_GAP:
        return get_text("tab2_col_lab_gap", lang)
    return get_text("tab2_status_na", lang)


def build_comparison_dataframe(
    reports: Sequence[RealityAuditReport],
    *,
    active_track: TechTrack,
    lang: str = "en",
) -> pd.DataFrame:
    """
    Build a localized side-by-side comparison DataFrame across audited manuscripts
    covering readiness scores, status counts, and every track-applicable metric.
    """
    metric_keys = get_applicable_metrics(active_track)
    col_title = get_text("tab2_col_title", lang)
    col_readiness = get_text("tab2_col_readiness", lang)
    col_practical = get_text("tab2_col_practical", lang)
    col_borderline = get_text("tab2_col_borderline", lang)
    col_omitted = get_text("tab2_col_omitted", lang)
    col_lab_gap = get_text("tab2_col_lab_gap", lang)
    col_gaps = get_text("tab2_col_gaps", lang)
    col_omissions = get_text("tab2_col_omissions", lang)

    rows: List[Dict[str, Any]] = []
    for report in reports:
        by_key = {item.metric_key: item for item in report.scorecard}
        row: Dict[str, Any] = {
            col_title: format_chem_text(report.document_title),
            col_readiness: float(report.overall_readiness_score),
            col_practical: int(report.practical_count),
            col_borderline: int(report.borderline_count),
            col_omitted: int(report.omitted_count),
            col_lab_gap: int(report.lab_gap_count),
        }
        for key in metric_keys:
            col_name = get_localized_metric_label(key, lang)
            item = by_key.get(key)
            if item is None:
                row[col_name] = "—"
            elif item.status == AuditStatus.OMITTED:
                row[col_name] = f"[{_short_status_tag(item.status, lang)}]"
            else:
                val_str = localize_metric_value_display(item, lang, compact=True)
                row[col_name] = f"{val_str} [{_short_status_tag(item.status, lang)}]"
        row[col_gaps] = "; ".join(format_chem_text(g) for g in report.key_gaps) if report.key_gaps else "—"
        row[col_omissions] = "; ".join(format_chem_text(o) for o in report.key_omissions) if report.key_omissions else "—"
        rows.append(row)

    return pd.DataFrame(rows)


def build_status_breakdown_chart_df(
    reports: Sequence[RealityAuditReport],
) -> pd.DataFrame:
    """Build a DataFrame for the horizontal stacked ECharts status breakdown."""
    rows: List[Dict[str, Any]] = []
    for report in reversed(list(reports)):
        fmt_title = format_chem_text(report.document_title)
        short_title = (
            fmt_title[:42] + "…"
            if len(fmt_title) > 43
            else fmt_title
        )
        rows.append(
            {
                "manuscript": short_title,
                "full_title": fmt_title,
                "readiness": float(report.overall_readiness_score),
                "practical": int(report.practical_count),
                "borderline": int(report.borderline_count),
                "omitted": int(report.omitted_count),
                "lab_gap": int(report.lab_gap_count),
            }
        )
    return pd.DataFrame(
        rows,
        columns=[
            "manuscript",
            "full_title",
            "readiness",
            "practical",
            "borderline",
            "omitted",
            "lab_gap",
        ],
    )


def _build_status_breakdown_echarts(df: pd.DataFrame, lang: str) -> Dict[str, Any]:
    """Return a theme-native ECharts stacked bar option reading from `dataset.source`."""
    return {
        "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}},
        "legend": {"top": 0},
        "grid": {"left": 8, "right": 24, "top": 36, "bottom": 12, "containLabel": True},
        "dataset": {"source": df},
        "xAxis": {"type": "value", "minInterval": 1},
        "yAxis": {
            "type": "category",
            "axisLabel": {"width": 200, "overflow": "truncate"},
        },
        "series": [
            {
                "type": "bar",
                "stack": "audit",
                "name": get_text("status_practical", lang),
                "itemStyle": {"color": "#10B981"},
                "encode": {"x": "practical", "y": "manuscript"},
            },
            {
                "type": "bar",
                "stack": "audit",
                "name": get_text("status_borderline", lang),
                "itemStyle": {"color": "#F97316"},
                "encode": {"x": "borderline", "y": "manuscript"},
            },
            {
                "type": "bar",
                "stack": "audit",
                "name": get_text("status_omitted", lang),
                "itemStyle": {"color": "#EAB308"},
                "encode": {"x": "omitted", "y": "manuscript"},
            },
            {
                "type": "bar",
                "stack": "audit",
                "name": get_text("status_lab_gap", lang),
                "itemStyle": {"color": "#EF4444"},
                "encode": {"x": "lab_gap", "y": "manuscript"},
            },
        ],
    }


def get_shortlisted_tab1_entries(
    entries: Sequence[LiteratureScoutEntry],
    shortlist_ids: Set[str],
) -> List[LiteratureScoutEntry]:
    """Return Tab 1 shortlisted entries preserving order."""
    selected: List[LiteratureScoutEntry] = []
    for entry in entries:
        if (
            entry.paper.paper_id in shortlist_ids
            or entry.shortlisted
            or entry.paper.shortlisted
        ):
            selected.append(entry)
    return selected


def _audit_reports_cache_key(reports: Sequence[RealityAuditReport]) -> str:
    """Deterministic SHA-256 signature over a sequence of `RealityAuditReport` objects."""
    digest = hashlib.sha256()
    for rep in reports:
        digest.update(rep.model_dump_json().encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()


@st.cache_data(ttl="15m", max_entries=16, show_spinner=False)
def _cached_audit_comparison_xlsx(
    cache_key: str,
    lang: str,
    _reports: Sequence[RealityAuditReport],
) -> bytes:
    """Build and cache Tab 2 `.xlsx` comparison bytes so reruns never rebuild OpenXML."""
    del cache_key
    return generate_audit_comparison_xlsx(_reports, lang=lang)


@st.cache_data(ttl="15m", max_entries=16, show_spinner=False)
def _cached_audit_comparison_csv(
    cache_key: str,
    _reports: Sequence[RealityAuditReport],
) -> bytes:
    """Build and cache Tab 2 `.csv` comparison bytes across reruns."""
    del cache_key
    return generate_audit_comparison_csv(_reports).encode("utf-8-sig")


# =============================================================================
# Session State Defaults & Callbacks
# =============================================================================


def _ensure_tab2_state_defaults() -> None:
    st.session_state.setdefault("reality_audits", [])
    st.session_state.setdefault("reality_audit_meta", {})
    st.session_state.setdefault("demo_fulltext_examples", [])
    st.session_state.setdefault("t2_strip_refs", True)
    st.session_state.setdefault("t2_strict_grounding", True)
    st.session_state.setdefault("t2_selected_audit_id", None)
    st.session_state.setdefault("t2_status_filter", "all")
    st.session_state.setdefault("t2_link_shortlist_paper_id", LINK_SHORTLIST_AUTO)


def _clear_audits_cb() -> None:
    st.session_state["reality_audits"] = []
    st.session_state["reality_audit_meta"] = {}
    st.session_state["demo_fulltext_examples"] = []
    st.session_state["t2_selected_audit_id"] = None
    for lang_code in SUPPORTED_LANGUAGES:
        st.session_state.pop(f"t2_selected_audit_id_{lang_code}", None)


def _remove_single_audit_cb(audit_id: str) -> None:
    remaining = [
        r for r in (st.session_state.get("reality_audits") or []) if r.audit_id != audit_id
    ]
    st.session_state["reality_audits"] = remaining
    demo_examples = st.session_state.get("demo_fulltext_examples") or []
    if demo_examples:
        st.session_state["demo_fulltext_examples"] = [
            ex for ex in demo_examples if ex.audit_report.audit_id != audit_id
        ]
    meta: Dict[str, Any] = dict(st.session_state.get("reality_audit_meta") or {})
    meta.pop(audit_id, None)
    st.session_state["reality_audit_meta"] = meta
    next_id = remaining[0].audit_id if remaining else None
    st.session_state["t2_selected_audit_id"] = next_id
    for lang_code in SUPPORTED_LANGUAGES:
        if next_id is None:
            st.session_state.pop(f"t2_selected_audit_id_{lang_code}", None)
        else:
            st.session_state[f"t2_selected_audit_id_{lang_code}"] = next_id


def _load_demo_examples_cb(
    bundle_id: str,
    benchmark_profile: Optional[BenchmarkThresholdProfile] = None,
) -> None:
    """
    Load demo full-text examples under the bundle's native technology track,
    switch `active_track` & sidebar track selectors to that track, resolve its
    active benchmark profile from `st.session_state["benchmark_profiles"]`, and
    merge `demo_fulltext_examples` by `example_id` without discarding prior labels.
    """
    meta = load_demo_meta(bundle_id)
    native_track = meta.track

    st.session_state["active_track"] = native_track.value
    for lang_code in SUPPORTED_LANGUAGES:
        st.session_state[f"sidebar_active_track_{lang_code}"] = native_track

    profiles = st.session_state.get("benchmark_profiles")
    resolved_profile: Optional[BenchmarkThresholdProfile] = None
    if isinstance(profiles, dict):
        candidate = profiles.get(native_track.value) or profiles.get(native_track)
        if isinstance(candidate, BenchmarkThresholdProfile):
            resolved_profile = candidate
    if resolved_profile is None:
        if benchmark_profile is not None and benchmark_profile.track == native_track:
            resolved_profile = benchmark_profile
        else:
            resolved_profile = get_benchmark_profile(native_track)

    examples = load_demo_fulltext_examples(bundle_id, benchmark_profile=resolved_profile)
    existing_examples = st.session_state.get("demo_fulltext_examples") or []
    st.session_state["demo_fulltext_examples"] = merge_demo_fulltext_examples(
        existing_examples, examples
    )

    reports = [ex.audit_report for ex in examples]
    existing = st.session_state.get("reality_audits") or []
    merged = merge_audit_reports(existing, reports)
    st.session_state["reality_audits"] = merged
    if merged:
        st.session_state["t2_selected_audit_id"] = merged[0].audit_id
        for lang_code in SUPPORTED_LANGUAGES:
            st.session_state[f"t2_selected_audit_id_{lang_code}"] = merged[0].audit_id


# =============================================================================
# Sub-Section Renderers
# =============================================================================


def _render_shortlist_helper_strip(
    *,
    lang: str,
    audited_paper_ids: Set[str],
    shortlisted: Optional[Sequence[LiteratureScoutEntry]] = None,
) -> None:
    """Render optional convenience strip for papers shortlisted in Tab 1."""
    def t(key: str, **kwargs: object) -> str:
        return get_text(key, lang, **kwargs)

    if shortlisted is None:
        lit_entries: List[LiteratureScoutEntry] = st.session_state.get("lit_entries") or []
        shortlist_ids: Set[str] = set(st.session_state.get("lit_shortlist_ids") or set())
        shortlisted_list = get_shortlisted_tab1_entries(lit_entries, shortlist_ids)
    else:
        shortlisted_list = list(shortlisted)

    if not shortlisted_list:
        st.caption(f":material/info: {t('tab2_shortlist_empty_note')}")
        return

    with persistent_expander(
        f"{t('tab2_shortlist_strip')} ({len(shortlisted_list)})",
        key="t2_shortlist_strip_expander",
        default_expanded=len(shortlisted_list) <= 4,
        icon=":material/bookmark_added:",
    ):
        st.caption(t("tab2_shortlist_strip_help"))
        pi_label = t("tab1_pi_label")
        for entry in shortlisted_list:
            paper = entry.paper
            is_audited = paper.paper_id in audited_paper_ids
            status_badge = (
                f":green-badge[:material/fact_check: {escape_badge_text(t('tab2_shortlist_status_audited'))}]"
                if is_audited
                else f":gray-badge[:material/upload_file: {escape_badge_text(t('tab2_shortlist_status_pending'))}]"
            )
            with st.container(border=True):
                info_col, link_col = st.columns([4.2, 1.8], vertical_alignment="center")
                with info_col:
                    meta_bits: List[str] = []
                    if paper.year:
                        meta_bits.append(str(paper.year))
                    if paper.venue:
                        meta_bits.append(paper.venue)
                    if paper.last_author_pi:
                        meta_bits.append(f"{pi_label}: {paper.last_author_pi}")
                    if paper.institutions:
                        meta_bits.append(paper.institutions[0])
                    st.markdown(
                        f"**{escape_markdown_text(format_chem_text(paper.title))}** &nbsp; {status_badge}"
                    )
                    if meta_bits:
                        st.caption(" · ".join(meta_bits))
                with link_col:
                    with st.container(horizontal=True, horizontal_alignment="right"):
                        if paper.open_access_pdf_url:
                            st.link_button(
                                t("tab2_open_pdf_btn"),
                                paper.open_access_pdf_url,
                                icon=":material/picture_as_pdf:",
                            )
                        doi_url = (
                            f"https://doi.org/{paper.doi}"
                            if paper.doi
                            else paper.landing_page_url
                        )
                        if doi_url:
                            st.link_button(
                                t("tab2_open_doi_btn"),
                                doi_url,
                                icon=":material/open_in_new:",
                            )


def _render_derived_calculations_panel(
    calculations: Sequence[DerivedCalculation],
    lang: str,
) -> None:
    """Highlight pure-Python first-principles N/P and E/C derivations with formulas."""
    if not calculations:
        return

    def t(key: str, **kwargs: object) -> str:
        return get_text(key, lang, **kwargs)

    with st.container(border=True):
        st.markdown(
            f"**:material/calculate: {t('tab2_derived_panel_title')}** &nbsp; "
            f"{format_provenance_badge(ValueProvenance.DERIVED_FIRST_PRINCIPLES, lang)}"
        )
        st.caption(t("tab2_derived_panel_desc"))

        for calc in calculations:
            metric_name = get_localized_metric_label(calc.metric_key, lang)
            unit_suffix = "" if calc.unit == "ratio" else f" {calc.unit}"
            st.markdown(
                f"**{metric_name}:** `{calc.value:.2f}{unit_suffix}`"
            )
            st.code(format_chem_text(calc.formula_display), language=None)
            if calc.assumptions:
                st.caption(f"{t('tab2_assumptions_label')}: {format_chem_text(calc.assumptions)}")


def _render_scorecard_item(
    report: RealityAuditReport,
    item: MetricAuditItem,
    lang: str,
) -> None:
    """Render one deterministic metric audit row with badges, formula, and verbatim quotes."""
    def t(key: str, **kwargs: object) -> str:
        return get_text(key, lang, **kwargs)

    metric_title = get_localized_metric_label(item.metric_key, lang)
    status_badge = format_status_badge(item.status, lang)
    is_omitted = item.status == AuditStatus.OMITTED or item.provenance == ValueProvenance.OMITTED

    with st.container(border=True):
        top_left, top_right = st.columns([2.8, 2.2], vertical_alignment="center")
        with top_left:
            if is_omitted:
                st.markdown(f"**{metric_title}**")
            else:
                display_val = localize_metric_value_display(item, lang, compact=False)
                st.markdown(f"**{metric_title}** — `{display_val}`")
        with top_right:
            if is_omitted:
                st.markdown(status_badge, text_alignment="right")
            else:
                prov_badge = format_provenance_badge(item.provenance, lang)
                st.markdown(
                    f"{status_badge} &nbsp; {prov_badge}",
                    text_alignment="right",
                )

        if item.rationale:
            st.markdown(escape_markdown_text(format_chem_text(item.rationale)))

        meta_parts: List[str] = []
        if item.target_benchmark:
            meta_parts.append(f"{t('tab2_target_label')}: {format_chem_text(item.target_benchmark)}")
        if item.cited_source:
            meta_parts.append(f"{t('tab2_source_label')}: {item.cited_source}")
        if meta_parts:
            st.caption(" · ".join(meta_parts))

        if item.derived_calculation is not None:
            calc = item.derived_calculation
            st.markdown(
                f":violet-badge[:material/functions: {escape_badge_text(t('tab2_formula_label'))}] "
                f"`{format_chem_text(calc.formula_display)}`"
            )
            if calc.assumptions:
                st.caption(f"{t('tab2_assumptions_label')}: {format_chem_text(calc.assumptions)}")

        evidence_entries = find_metric_evidence_entries(report, item)
        if evidence_entries:
            for page_num, section, quote in evidence_entries:
                loc_bits: List[str] = [t("tab2_verbatim_label")]
                if page_num is not None:
                    loc_bits.append(t("tab2_page_tag", page=page_num))
                if section:
                    loc_bits.append(escape_markdown_text(section))
                lead_md = f'**{" · ".join(loc_bits)}:** '
                formatted_quote = format_chem_text(quote)
                st.markdown(
                    format_markdown_blockquote(f'"{formatted_quote}"', lead_markdown=lead_md)
                )


def _render_chemistry_context_strip(
    report: RealityAuditReport,
    lang: str,
) -> None:
    """Render non-empty extracted cell chemistry & performance context chips (zero clutter)."""
    def t(key: str, **kwargs: object) -> str:
        return get_text(key, lang, **kwargs)

    m = report.metrics
    chips: List[str] = []
    if m.electrolyte_system:
        chips.append(
            f"**{t('tab2_ctx_electrolyte')}:** {escape_markdown_text(format_chem_text(m.electrolyte_system))}"
        )
    if m.cathode_material:
        chips.append(
            f"**{t('tab2_ctx_cathode')}:** {escape_markdown_text(format_chem_text(m.cathode_material))}"
        )
    if m.anode_material:
        chips.append(
            f"**{t('tab2_ctx_anode')}:** {escape_markdown_text(format_chem_text(m.anode_material))}"
        )
    if m.cycle_life_count is not None:
        chips.append(f"**{t('tab2_ctx_cycles')}:** {m.cycle_life_count}")
    if m.capacity_retention_pct is not None:
        chips.append(f"**{t('tab2_ctx_retention')}:** {m.capacity_retention_pct:g}%")
    if m.coulombic_efficiency_pct is not None:
        chips.append(f"**{t('tab2_ctx_ce')}:** {m.coulombic_efficiency_pct:g}%")
    if m.ionic_conductivity_mS_cm is not None:
        chips.append(f"**{t('tab2_ctx_cond')}:** {m.ionic_conductivity_mS_cm:g} mS/cm")

    if chips:
        st.caption(f":material/science: {t('tab2_context_chemistry')}")
        st.markdown(" &nbsp;|&nbsp; ".join(chips))


# =============================================================================
# Main Tab 2 Renderer
# =============================================================================


def render_reality_audit_tab(
    *,
    lang: str,
    active_track: TechTrack,
    benchmark_profile: BenchmarkThresholdProfile,
    gemini_api_key: str = "",
    gemini_model: str = DEFAULT_TIER1_MODEL,
) -> None:
    """Render Tab 2: Standalone PDF Practical Reality Audit, Scorecard & Comparison Export."""
    _ensure_tab2_state_defaults()
    active_model = (gemini_model or "").strip() or DEFAULT_TIER1_MODEL

    def t(key: str, **kwargs: object) -> str:
        return get_text(key, lang, **kwargs)

    # Keep all loaded audits deterministically synchronized with sidebar track & threshold edits
    existing_reports: List[RealityAuditReport] = list(st.session_state.get("reality_audits") or [])
    if existing_reports:
        synced_reports = sync_audits_to_profile(
            existing_reports,
            active_track=active_track,
            benchmark_profile=benchmark_profile,
        )
        st.session_state["reality_audits"] = synced_reports
        demo_examples_sync = st.session_state.get("demo_fulltext_examples") or []
        if demo_examples_sync:
            synced_by_id = {r.audit_id: r for r in synced_reports}
            for ex in demo_examples_sync:
                if ex.audit_report.audit_id in synced_by_id:
                    ex.audit_report = synced_by_id[ex.audit_report.audit_id]
    else:
        synced_reports = []

    lit_entries: List[LiteratureScoutEntry] = st.session_state.get("lit_entries") or []
    shortlist_ids: Set[str] = set(st.session_state.get("lit_shortlist_ids") or set())
    shortlisted = get_shortlisted_tab1_entries(lit_entries, shortlist_ids)

    st.subheader(t("tab2_header"))
    st.caption(t("tab2_desc"))

    # -------------------------------------------------------------------------
    # 1. Standalone PDF Drag-and-Drop Uploader (1 to N PDFs)
    # -------------------------------------------------------------------------
    selected_link_opt: str = LINK_SHORTLIST_AUTO
    with st.container(border=True):
        st.markdown(f"**:material/upload_file: {t('tab2_upload_section')}**")
        st.caption(t("tab2_upload_help"))

        uploaded_files = st.file_uploader(
            t("tab2_upload_label"),
            type=["pdf"],
            accept_multiple_files=True,
            key="t2_pdf_uploader",
        )

        if shortlisted:
            shortlist_by_id = {e.paper.paper_id: e.paper for e in shortlisted}
            link_options: List[str] = [
                LINK_SHORTLIST_AUTO,
                LINK_SHORTLIST_NONE,
                *list(shortlist_by_id.keys()),
            ]

            def _format_link_option(opt: str) -> str:
                if opt == LINK_SHORTLIST_AUTO:
                    return t("tab2_link_shortlist_auto")
                if opt == LINK_SHORTLIST_NONE:
                    return t("tab2_link_shortlist_none")
                p = shortlist_by_id[opt]
                fmt_t = format_chem_text(p.title)
                short_t = fmt_t[:72] + "…" if len(fmt_t) > 73 else fmt_t
                meta_suffix = f" ({p.year})" if p.year else ""
                return f"{short_t}{meta_suffix}"

            selected_link_opt = lang_selectbox(
                t("tab2_link_shortlist_label"),
                options=link_options,
                canonical_key="t2_link_shortlist_paper_id",
                lang=lang,
                format_func=_format_link_option,
                default=LINK_SHORTLIST_AUTO,
                help=t("tab2_link_shortlist_help"),
            )

        opt_col1, opt_col2, action_col = st.columns([2.0, 2.0, 1.8], vertical_alignment="bottom")
        with opt_col1:
            strip_refs = st.checkbox(
                t("tab2_strip_refs_toggle"),
                key="t2_strip_refs",
            )
        with opt_col2:
            strict_grounding = st.checkbox(
                t("tab2_strict_grounding_toggle"),
                key="t2_strict_grounding",
            )
        with action_col:
            staged_count = len(uploaded_files) if uploaded_files else 0
            run_audit_clicked = st.button(
                t("tab2_btn_audit"),
                type="primary",
                icon=":material/fact_check:",
                key="t2_run_audit_btn",
                disabled=staged_count == 0,
                width="stretch",
            )

        api_key_clean = (gemini_api_key or "").strip()
        if api_key_clean:
            st.caption(f":material/key: {t('tab2_mode_live_note', model=active_model)}")
        else:
            st.caption(f":material/offline_bolt: {t('tab2_mode_offline_note')}")

        if staged_count > 0:
            st.caption(f":material/attach_file: {t('tab2_staged_files_count', count=staged_count)}")

        # Quick utility actions (load demo examples or clear current audit list)
        with st.container(horizontal=True):
            st.button(
                t("tab2_btn_load_demo_qse"),
                icon=":material/science:",
                on_click=_load_demo_examples_cb,
                args=(DEMO_QSE_ID, benchmark_profile),
                key="t2_load_demo_qse_btn",
            )
            st.button(
                t("tab2_btn_load_demo_ssb"),
                icon=":material/layers:",
                on_click=_load_demo_examples_cb,
                args=(DEMO_SSB_ID, benchmark_profile),
                key="t2_load_demo_ssb_btn",
            )
            st.button(
                t("tab2_btn_clear_audits"),
                icon=":material/delete_sweep:",
                on_click=_clear_audits_cb,
                key="t2_clear_audits_btn",
                disabled=len(synced_reports) == 0,
            )

    # Display any flashed messages from an upload rerun
    flashed_msgs: List[Tuple[str, str]] = st.session_state.pop("_t2_flash_messages", None) or []
    for level, msg in flashed_msgs:
        if level == "success":
            st.success(msg, icon=":material/check_circle:")
        elif level == "warning":
            st.warning(msg, icon=":material/warning:")
        elif level == "error":
            st.error(msg, icon=":material/error:")

    # Execute PDF ingestion & deterministic auditing when triggered
    if run_audit_clicked and uploaded_files:
        newly_audited: List[RealityAuditReport] = []
        audit_meta: Dict[str, Any] = dict(st.session_state.get("reality_audit_meta") or {})
        batch_messages: List[Tuple[str, str]] = []
        use_live_key = api_key_clean
        total_files = len(uploaded_files)

        if selected_link_opt == LINK_SHORTLIST_NONE:
            explicit_pid: Optional[str] = None
            auto_match_flag = False
        elif selected_link_opt == LINK_SHORTLIST_AUTO:
            explicit_pid = None
            auto_match_flag = bool(shortlisted)
        elif total_files == 1:
            explicit_pid = selected_link_opt
            auto_match_flag = False
        else:
            # Multi-file batch upload: auto-match each file individually so reports never collide
            explicit_pid = None
            auto_match_flag = bool(shortlisted)

        for idx, uploaded in enumerate(uploaded_files, start=1):
            fname = getattr(uploaded, "name", f"manuscript_{idx}.pdf")
            with st.spinner(t("tab2_audit_spinner", filename=fname, idx=idx, total=total_files)):
                try:
                    pdf_bytes = uploaded.getvalue()
                    report, meta = audit_uploaded_pdf_bytes(
                        pdf_bytes,
                        filename=fname,
                        active_track=active_track,
                        benchmark_profile=benchmark_profile,
                        gemini_api_key=use_live_key,
                        gemini_model=active_model,
                        strip_references=strip_refs,
                        strict_quote_grounding=strict_grounding,
                        paper_id=explicit_pid,
                        shortlisted_entries=shortlisted if auto_match_flag else None,
                        auto_match_shortlist=auto_match_flag,
                    )
                    newly_audited.append(report)
                    audit_meta[report.audit_id] = meta
                except FatalAPIError as fatal_err:
                    safe_err = escape_markdown_text(
                        redact_api_keys(str(fatal_err), extra_secrets=(gemini_api_key,))
                    )
                    batch_messages.append(("error", safe_err))
                    break
                except HardQuotaError:
                    batch_messages.append(
                        ("warning", t("tab2_audit_quota_warning", filename=fname))
                    )
                    use_live_key = ""
                    try:
                        pdf_bytes = uploaded.getvalue()
                        report, meta = audit_uploaded_pdf_bytes(
                            pdf_bytes,
                            filename=fname,
                            active_track=active_track,
                            benchmark_profile=benchmark_profile,
                            gemini_api_key="",
                            gemini_model=active_model,
                            strip_references=strip_refs,
                            strict_quote_grounding=strict_grounding,
                            paper_id=explicit_pid,
                            shortlisted_entries=shortlisted if auto_match_flag else None,
                            auto_match_shortlist=auto_match_flag,
                        )
                        newly_audited.append(report)
                        audit_meta[report.audit_id] = meta
                    except Exception as fb_err:
                        safe_fb_err = escape_markdown_text(
                            redact_api_keys(str(fb_err), extra_secrets=(gemini_api_key,))
                        )
                        batch_messages.append(
                            (
                                "error",
                                t("tab2_audit_file_error", filename=fname, error=safe_fb_err),
                            )
                        )
                except ValueError as val_err:
                    if str(val_err) == "EMPTY_PDF_TEXT":
                        batch_messages.append(
                            ("warning", t("tab2_audit_empty_text", filename=fname))
                        )
                    else:
                        safe_val_err = escape_markdown_text(
                            redact_api_keys(str(val_err), extra_secrets=(gemini_api_key,))
                        )
                        batch_messages.append(
                            (
                                "error",
                                t("tab2_audit_file_error", filename=fname, error=safe_val_err),
                            )
                        )
                except Exception as exc:
                    safe_exc = escape_markdown_text(
                        redact_api_keys(str(exc), extra_secrets=(gemini_api_key,))
                    )
                    batch_messages.append(
                        ("error", t("tab2_audit_file_error", filename=fname, error=safe_exc))
                    )

        if newly_audited:
            merged = merge_audit_reports(synced_reports, newly_audited)
            st.session_state["reality_audits"] = merged
            st.session_state["reality_audit_meta"] = audit_meta
            st.session_state["t2_selected_audit_id"] = newly_audited[0].audit_id
            for lang_code in SUPPORTED_LANGUAGES:
                st.session_state[f"t2_selected_audit_id_{lang_code}"] = newly_audited[0].audit_id
            batch_messages.append(
                (
                    "success",
                    t(
                        "tab2_audit_success",
                        count=len(newly_audited),
                        track=t(TRACK_LABEL_KEYS[active_track]),
                    ),
                )
            )
            st.session_state["_t2_flash_messages"] = batch_messages
            st.rerun()
        else:
            for level, msg in batch_messages:
                if level == "warning":
                    st.warning(msg, icon=":material/warning:")
                elif level == "error":
                    st.error(msg, icon=":material/error:")

    # -------------------------------------------------------------------------
    # 2. Optional Tab 1 Shortlist Helper Strip
    # -------------------------------------------------------------------------
    audited_paper_ids = {r.paper_id for r in synced_reports if r.paper_id}
    _render_shortlist_helper_strip(
        lang=lang,
        audited_paper_ids=audited_paper_ids,
        shortlisted=shortlisted,
    )

    # -------------------------------------------------------------------------
    # 3. Active Track Cited Benchmarks Reference (Always Accessible, Lazy Body)
    # -------------------------------------------------------------------------
    track_label = t(TRACK_LABEL_KEYS[active_track])
    bench_exp = persistent_expander(
        t("tab2_benchmarks_expander", track=track_label),
        key="t2_benchmarks_expander",
        icon=":material/menu_book:",
    )
    if bench_exp.open:
        with bench_exp:
            st.caption(t("tab2_benchmarks_edit_hint"))
            st.info(
                t("tab2_benchmarks_guide"),
                title=t("tab2_benchmarks_guide_title"),
                icon=":material/info:",
            )
            bench_rows = get_benchmark_metadata(active_track, profile=benchmark_profile)
            bench_df = pd.DataFrame(
                [
                    {
                        t("tab2_bench_col_metric"): get_localized_metric_label(r["metric_key"], lang),
                        t("tab2_bench_col_target"): format_chem_text(r["target_benchmark"]),
                        t("tab2_bench_col_source"): r["cited_source"],
                    }
                    for r in bench_rows
                ]
            )
            render_table_double_click_hint(lang=lang)
            st.dataframe(
                bench_df,
                hide_index=True,
                key="t2_benchmarks_df",
                alt=t("tab2_bench_table_alt"),
            )

    # Empty state when no reports exist yet
    if not synced_reports:
        with st.container(border=True):
            st.info(
                t("tab2_empty_state_desc"),
                title=t("tab2_empty_state_title"),
                icon=":material/upload_file:",
            )
        return

    # -------------------------------------------------------------------------
    # 4. Portfolio KPI Overview Strip
    # -------------------------------------------------------------------------
    kpis = compute_audit_portfolio_kpis(synced_reports)
    k1, k2, k3, k4 = st.columns(4)
    k1.metric(
        t("tab2_kpi_audited"),
        f"{kpis.audited_count}",
        delta=t("tab2_kpi_derived_sub", derived=kpis.total_derived),
        delta_color="off",
        delta_arrow="off",
        border=True,
        height="stretch",
    )
    k2.metric(
        t("tab2_kpi_readiness"),
        f"{kpis.mean_readiness:.1f} / 100",
        delta=f"{kpis.total_practical} {t('tab2_col_practical')}",
        delta_color="off",
        delta_arrow="off",
        border=True,
        height="stretch",
    )
    k3.metric(
        t("tab2_kpi_lab_gaps"),
        f"{kpis.total_lab_gaps}",
        delta=f"{kpis.total_borderline} {t('tab2_col_borderline')}",
        delta_color="off",
        delta_arrow="off",
        border=True,
        height="stretch",
    )
    k4.metric(
        t("tab2_kpi_omissions"),
        f"{kpis.total_omitted}",
        delta=track_label,
        delta_color="off",
        delta_arrow="off",
        border=True,
        height="stretch",
    )

    # -------------------------------------------------------------------------
    # 5. Interactive Reality Scorecard (Per-Manuscript Deep Audit View)
    # -------------------------------------------------------------------------
    st.markdown(f"### :material/fact_check: {t('tab2_scorecard_title')}")
    st.caption(build_scorecard_status_legend(lang))

    demo_examples: List[DemoFullTextExample] = st.session_state.get("demo_fulltext_examples") or []
    demo_label_by_audit_id: Dict[str, str] = {
        ex.audit_report.audit_id: ex.get_label(lang) for ex in demo_examples
    }
    report_by_id: Dict[str, RealityAuditReport] = {r.audit_id: r for r in synced_reports}
    audit_ids = [r.audit_id for r in synced_reports]

    def _format_audit_option(aid: str) -> str:
        rep = report_by_id[aid]
        archetype = demo_label_by_audit_id.get(aid)
        prefix = f"[{archetype}] " if archetype else ""
        return (
            f"{prefix}{format_chem_text(rep.document_title)} "
            f"({rep.overall_readiness_score:.1f}/100 · "
            f"{rep.lab_gap_count} {t('tab2_col_lab_gap')}, "
            f"{rep.omitted_count} {t('tab2_col_omitted')})"
        )

    sel_col, rm_col = st.columns([4.8, 1.2], vertical_alignment="bottom")
    with sel_col:
        selected_audit_id = lang_selectbox(
            t("tab2_select_manuscript"),
            options=audit_ids,
            canonical_key="t2_selected_audit_id",
            lang=lang,
            format_func=_format_audit_option,
        )
    with rm_col:
        st.button(
            t("tab2_btn_remove_audit"),
            icon=":material/delete:",
            on_click=_remove_single_audit_cb,
            args=(selected_audit_id,),
            key=f"t2_remove_audit_btn_{selected_audit_id}",
            width="stretch",
        )

    selected_report = report_by_id[selected_audit_id]
    audit_meta_map: Dict[str, Any] = st.session_state.get("reality_audit_meta") or {}
    meta_info: Optional[Dict[str, Any]] = audit_meta_map.get(selected_report.audit_id)

    # Manuscript Summary Header Card
    with st.container(border=True):
        archetype_label = demo_label_by_audit_id.get(selected_report.audit_id)
        header_badges: List[str] = [
            f":blue-badge[:material/track_changes: {escape_badge_text(track_label)}]"
        ]
        if archetype_label:
            header_badges.append(
                f":violet-badge[:material/auto_awesome: {escape_badge_text(archetype_label)}]"
            )
        if selected_report.metrics.source_filename:
            header_badges.append(
                f":gray-badge[:material/description: {escape_badge_text(selected_report.metrics.source_filename)}]"
            )

        st.markdown(f"#### {escape_markdown_text(format_chem_text(selected_report.document_title))}")
        st.markdown(" &nbsp; ".join(header_badges))

        if meta_info:
            parser_display = format_parser_label(
                str(meta_info.get("parser_backend", "pdfplumber")), lang
            )
            extractor_display = format_extractor_label(
                str(meta_info.get("extraction_method", "heuristic")),
                str(meta_info.get("model_name", active_model)),
                lang,
            )
            meta_line = t(
                "tab2_parser_meta_line",
                backend=parser_display,
                pages=meta_info.get("page_count", 0),
                tables=meta_info.get("tables_count", 0),
                method=extractor_display,
            )
            if meta_info.get("references_stripped"):
                meta_line += f" · {t('tab2_refs_stripped_tag')}"
            st.caption(f":material/memory: {meta_line}")
            if meta_info.get("extraction_method") == "heuristic_fallback":
                reason = (
                    meta_info.get("fallback_reason")
                    or selected_report.metrics.extraction_notes
                    or t("tab2_api_error_fallback")
                )
                st.warning(
                    t(
                        "tab2_fallback_notice",
                        model=meta_info.get("model_name", active_model),
                        reason=escape_markdown_text(str(reason)),
                    ),
                    icon=":material/warning:",
                )
            for warn_msg in meta_info.get("warnings") or []:
                st.caption(f":material/info: {escape_markdown_text(warn_msg)}")

        score_int = max(0, min(100, int(round(selected_report.overall_readiness_score))))
        st.progress(
            score_int,
            text=(
                f"{t('tab2_readiness_label')}: "
                f"**{selected_report.overall_readiness_score:.1f} / 100**"
            ),
        )

        count_badges = [
            f":green-badge[:material/check_circle: {selected_report.practical_count} {escape_badge_text(t('status_practical'))}]",
            f":orange-badge[:material/warning: {selected_report.borderline_count} {escape_badge_text(t('status_borderline'))}]",
            f":yellow-badge[:material/visibility_off: {selected_report.omitted_count} {escape_badge_text(t('status_omitted'))}]",
            f":red-badge[:material/error: {selected_report.lab_gap_count} {escape_badge_text(t('status_lab_gap'))}]",
        ]
        st.markdown(" &nbsp; ".join(count_badges))

        _render_chemistry_context_strip(selected_report, lang)

    # First-Principles Back-Calculations Highlight Panel
    _render_derived_calculations_panel(selected_report.derived_calculations, lang)

    # Status Filter Segmented Control for Scorecard Items
    filter_labels = {
        "all": t("tab2_filter_all"),
        AuditStatus.PRACTICAL.value: f"{t('tab2_col_practical')} ({selected_report.practical_count})",
        AuditStatus.BORDERLINE.value: f"{t('tab2_col_borderline')} ({selected_report.borderline_count})",
        AuditStatus.OMITTED.value: f"{t('tab2_col_omitted')} ({selected_report.omitted_count})",
        AuditStatus.LAB_GAP.value: f"{t('tab2_col_lab_gap')} ({selected_report.lab_gap_count})",
    }
    active_status_filter = lang_segmented_control(
        t("tab2_status_filter_label"),
        options=list(STATUS_FILTER_OPTIONS),
        canonical_key="t2_status_filter",
        lang=lang,
        format_func=lambda k: filter_labels[k],
    )

    displayed_items = [
        item
        for item in selected_report.scorecard
        if active_status_filter == "all" or item.status.value == active_status_filter
    ]

    if not displayed_items:
        st.info(t("tab2_no_filtered_metrics"), icon=":material/filter_list_off:")
    else:
        for item in displayed_items:
            _render_scorecard_item(selected_report, item, lang)

    # Collapsible Full Verbatim Evidence Log & Extraction Notes (Lazy Body)
    quotes_list = selected_report.metrics.evidence_quotes
    ev_exp = persistent_expander(
        t("tab2_evidence_expander", count=len(quotes_list)),
        key="t2_evidence_expander",
        icon=":material/format_quote:",
    )
    if ev_exp.open:
        with ev_exp:
            if quotes_list:
                ev_df = pd.DataFrame(
                    [
                        {
                            t("tab2_ev_col_field"): get_localized_evidence_field_label(
                                ev.field_name, lang
                            ),
                            t("tab2_ev_col_page"): ev.page_number
                            if ev.page_number is not None
                            else "—",
                            t("tab2_ev_col_section"): ev.section or "—",
                            t("tab2_ev_col_quote"): format_chem_text(ev.quote),
                        }
                        for ev in quotes_list
                    ]
                )
                render_table_double_click_hint(lang=lang)
                st.dataframe(
                    ev_df,
                    hide_index=True,
                    key="t2_evidence_quotes_df",
                    alt=t("tab2_ev_table_alt"),
                )
            else:
                st.caption(t("tab2_ev_empty"))

            if selected_report.metrics.extraction_notes:
                st.caption(
                    f"**{t('tab2_extraction_notes_label')}:** "
                    f"{escape_markdown_text(selected_report.metrics.extraction_notes)}"
                )

    # -------------------------------------------------------------------------
    # 6. Side-by-Side Comparison Chart, Matrix & Cached .xlsx / .csv Download
    # -------------------------------------------------------------------------
    st.divider()
    st.markdown(f"### :material/table_view: {t('tab2_comparison_title')}")

    # Horizontal Stacked Status Breakdown Chart (Theme-Native ECharts)
    chart_df = build_status_breakdown_chart_df(synced_reports)
    if not chart_df.empty:
        with st.container(border=True):
            st.markdown(f"**:material/bar_chart: {t('tab2_comparison_chart_title')}**")
            chart_height = max(210, min(420, 80 + 48 * len(chart_df)))
            st.echarts_chart(
                _build_status_breakdown_echarts(chart_df, lang),
                height=chart_height,
                key="t2_status_breakdown_chart",
                alt=build_status_breakdown_chart_alt(kpis, lang),
            )

    # Side-by-Side Comparison DataFrame
    comp_df = build_comparison_dataframe(
        synced_reports,
        active_track=active_track,
        lang=lang,
    )
    col_title = get_text("tab2_col_title", lang)
    col_readiness = get_text("tab2_col_readiness", lang)
    render_table_double_click_hint(lang=lang)
    st.dataframe(
        comp_df,
        hide_index=True,
        key="t2_comparison_df",
        column_config={
            col_title: st.column_config.TextColumn(col_title, pinned=True, width="large"),
            col_readiness: st.column_config.ProgressColumn(
                col_readiness,
                min_value=0.0,
                max_value=100.0,
                format="%.1f",
            ),
        },
        alt=t("tab2_comparison_table_alt"),
    )

    # Cached .xlsx and .csv Export Controls
    st.markdown(f"**:material/download: {t('tab2_export_table')}**")
    export_cache_key = _audit_reports_cache_key(synced_reports)
    xlsx_bytes = _cached_audit_comparison_xlsx(export_cache_key, lang, synced_reports)
    csv_bytes = _cached_audit_comparison_csv(export_cache_key, synced_reports)
    track_slug = active_track.value

    with st.container(horizontal=True):
        st.download_button(
            t("tab2_export_xlsx_btn"),
            data=xlsx_bytes,
            file_name=f"li_scout_reality_audit_{track_slug}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            icon=":material/table_chart:",
            key="t2_export_xlsx_btn",
        )
        st.download_button(
            t("tab2_export_csv_btn"),
            data=csv_bytes,
            file_name=f"li_scout_reality_audit_{track_slug}.csv",
            mime="text/csv",
            icon=":material/csv:",
            key="t2_export_csv_btn",
        )
