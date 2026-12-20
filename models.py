"""
Pydantic v2 data contracts for Li-Scout (Tabs 1–4).

Covers:
- Shared coercion helpers and domain enums
- Tab 1: Frontier Literature Search, Tier 1 Abstract Triage & Auto-Sweep Checkpoints
- Tab 2: Full-Text Experimental Metrics, First-Principles Derived Math & Reality Audit Scorecard
- Tab 3: Patent Records, Simple Families, Paper-to-Patent Crossover & Claim 1 Review Cards
- Tab 4: Application Scenario Matching, 3-Stage Go/No-Go Roadmap & Executive Brief Payload
"""

from __future__ import annotations

import math
import re
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


# =============================================================================
# Shared Coercion & Normalization Helpers
# =============================================================================

_NULL_TOKENS = frozenset(
    {
        "",
        "-",
        "—",
        "–",
        "n/a",
        "na",
        "none",
        "null",
        "nil",
        "unknown",
        "unspecified",
        "not reported",
        "not mentioned",
        "not specified",
        "not stated",
        "not available",
        "nr",
        "nd",
    }
)

_NUMBER_PATTERN = re.compile(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")
_DOI_PREFIX_PATTERN = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.IGNORECASE)


def coerce_optional_str(v: Any) -> Optional[str]:
    """Strip whitespace and convert empty or 'Not Reported' sentinel strings to None."""
    if v is None or isinstance(v, bool):
        return None
    s = str(v).strip()
    if not s or s.lower() in _NULL_TOKENS:
        return None
    return s


def coerce_optional_float(v: Any) -> Optional[float]:
    """Safely coerce LLM/CSV outputs (including unit strings or 'Not Reported') to Optional[float]."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        f = float(v)
        return f if math.isfinite(f) else None
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        s_low = s.lower()
        if s_low in _NULL_TOKENS or any(
            tok in s_low
            for tok in ("not reported", "unspecified", "not mentioned", "not stated", "n/a", "unknown")
        ):
            return None
        # Remove thousands commas inside numeric strings (e.g., "1,250.5 mAh")
        cleaned = re.sub(r"(?<=\d),(?=\d{3}\b)", "", s)
        # Normalize unicode minus sign
        cleaned = cleaned.replace("−", "-").replace("–", "-")
        try:
            f = float(cleaned)
            return f if math.isfinite(f) else None
        except ValueError:
            m = _NUMBER_PATTERN.search(cleaned)
            if m:
                try:
                    f = float(m.group(0))
                    return f if math.isfinite(f) else None
                except ValueError:
                    return None
            return None
    return None


def coerce_optional_int(v: Any) -> Optional[int]:
    """Safely coerce LLM/CSV outputs to Optional[int]."""
    f = coerce_optional_float(v)
    if f is None:
        return None
    return int(round(f))


_CORPORATE_COMMA_SUFFIX_RE = re.compile(
    r"^\s*(?:ltd\.?|limited|inc\.?|incorporated|corp\.?|corporation|co\.?|company|"
    r"llc|l\.l\.c\.?|llp|l\.p\.?|gmbh|ag|k\.k\.?|s\.a\.?|s\.a\.s\.?|s\.p\.a\.?|s\.r\.l\.?|"
    r"b\.v\.?|n\.v\.?|plc|pte\.?|kabushiki\s+kaisha|aktiengesellschaft|"
    r"co\.?\s*,?\s*ltd\.?)\b",
    re.IGNORECASE,
)


def coerce_str_list(v: Any) -> List[str]:
    """Coerce a comma/semicolon-separated string or iterable into a clean deduplicated list."""
    if v is None or isinstance(v, bool):
        return []
    if isinstance(v, str):
        raw_items = re.split(r"[,;\n|]+", v)
    elif isinstance(v, (list, tuple, set)):
        raw_items = list(v)
    else:
        raw_items = [str(v)]

    result: List[str] = []
    seen: set[str] = set()
    for item in raw_items:
        cleaned = coerce_optional_str(item)
        if cleaned is not None and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def coerce_assignee_list(v: Any) -> List[str]:
    """
    Coerce a string or iterable of patent assignees into a clean deduplicated list
    while preserving commas before corporate legal suffixes (e.g., 'Toyota Motor Corp., Ltd.').
    """
    if v is None or isinstance(v, bool):
        return []
    if isinstance(v, (list, tuple, set)):
        raw_items: List[Any] = list(v)
    else:
        s = coerce_optional_str(v)
        if s is None:
            return []
        if any(sep in s for sep in (";;", ";", "|", "\n")):
            raw_items = re.split(r";;|;|\||\r?\n", s)
        elif "," not in s:
            raw_items = [s]
        else:
            raw_parts = [p.strip() for p in s.split(",") if p.strip()]
            merged: List[str] = []
            for part in raw_parts:
                if merged and _CORPORATE_COMMA_SUFFIX_RE.match(part):
                    merged[-1] = f"{merged[-1]}, {part}"
                else:
                    merged.append(part)
            raw_items = merged

    result: List[str] = []
    seen: set[str] = set()
    for item in raw_items:
        cleaned = coerce_optional_str(item)
        if cleaned is not None and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def normalize_doi(v: Any) -> Optional[str]:
    """Normalize DOI strings by stripping URL/prefix wrappers and lowercasing."""
    s = coerce_optional_str(v)
    if s is None:
        return None
    stripped = _DOI_PREFIX_PATTERN.sub("", s).strip().rstrip(".")
    return stripped.lower() if stripped else None


# =============================================================================
# Core Domain Enums
# =============================================================================


class TechTrack(str, Enum):
    """Active Li-ion frontier technology track determining applicable audit benchmarks."""

    QSE_LMB = "qse_lmb"
    SSB = "ssb"
    CONVENTIONAL_LI = "conventional_li"

    @classmethod
    def coerce(cls, v: Any) -> "TechTrack":
        if isinstance(v, cls):
            return v
        if isinstance(v, str):
            low = v.strip().lower()
            if low in ("qse_lmb", "qse", "lmb", "gel", "gel-polymer", "gel polymer", "quasi-solid", "semi-solid"):
                return cls.QSE_LMB
            if low in ("ssb", "assb", "solid-state", "all-solid-state", "sulfide", "halide", "oxide"):
                return cls.SSB
            if low in ("conventional_li", "conventional", "li-ion", "liquid", "liquid_li"):
                return cls.CONVENTIONAL_LI
            if any(k in low for k in ("qse", "gel", "quasi", "semi-solid", "polymer")):
                return cls.QSE_LMB
            if any(k in low for k in ("ssb", "solid-state", "sulfide", "halide", "argyrodite", "llzo")):
                return cls.SSB
            if any(k in low for k in ("liquid", "conventional", "carbonate")):
                return cls.CONVENTIONAL_LI
        raise ValueError(f"Unsupported technology track: {v!r}")


class CellFormat(str, Enum):
    """Experimental cell architecture classification for scale-up readiness."""

    MULTI_LAYER_POUCH = "multi_layer_pouch"
    SINGLE_LAYER_POUCH = "single_layer_pouch"
    CYLINDRICAL_PRISMATIC = "cylindrical_prismatic"
    COIN_FULL_CELL = "coin_full_cell"
    SYMMETRIC_OR_HALF_CELL = "symmetric_or_half_cell"
    UNKNOWN = "unknown"

    @classmethod
    def coerce(cls, v: Any) -> "CellFormat":
        if isinstance(v, cls):
            return v
        if v is None:
            return cls.UNKNOWN
        if isinstance(v, str):
            low = v.strip().lower()
            if not low or low in _NULL_TOKENS:
                return cls.UNKNOWN
            for member in cls:
                if low == member.value:
                    return member
            if "pouch" in low:
                if any(k in low for k in ("single-layer", "single layer", "mono-layer", "monolayer", "small")):
                    return cls.SINGLE_LAYER_POUCH
                if any(k in low for k in ("multi-layer", "multilayer", "multi layer", "stacked")):
                    return cls.MULTI_LAYER_POUCH
                if re.search(r"(?<![a-z])ah(?:\b|-level|-scale)", low):
                    return cls.MULTI_LAYER_POUCH
                return cls.SINGLE_LAYER_POUCH
            if any(k in low for k in ("multi-layer", "multilayer", "multi layer", "stacked pouch")):
                return cls.MULTI_LAYER_POUCH
            if any(k in low for k in ("cylindrical", "prismatic", "18650", "21700", "4680")):
                return cls.CYLINDRICAL_PRISMATIC
            if any(k in low for k in ("symmetric", "li||li", "li|li", "li-li", "half cell", "half-cell", "li||cu", "li|cu")):
                return cls.SYMMETRIC_OR_HALF_CELL
            if any(k in low for k in ("coin", "cr2032", "cr2025", "cr2016", "2032", "swagelok", "pressurized cell", "mold cell")):
                return cls.COIN_FULL_CELL
        return cls.UNKNOWN


class AuditStatus(str, Enum):
    """Deterministic practical-cell audit classification."""

    PRACTICAL = "practical"
    BORDERLINE = "borderline"
    OMITTED = "omitted"
    LAB_GAP = "lab_gap"
    NOT_APPLICABLE = "not_applicable"


class ValueProvenance(str, Enum):
    """Tracks whether an audited metric was directly reported or derived via first principles."""

    DIRECTLY_REPORTED = "directly_reported"
    DERIVED_FIRST_PRINCIPLES = "derived_first_principles"
    OMITTED = "omitted"


class AssigneeCategory(str, Enum):
    """Normalized patent applicant/assignee organization bucket."""

    CELL_MAKER = "cell_maker"
    AUTO_OEM = "auto_oem"
    UNIVERSITY_INSTITUTE = "university_institute"
    MATERIAL_STARTUP = "material_startup"
    OTHER = "other"


class ApplicationScenario(str, Enum):
    """Target industrial deployment scenario for Tab 4 feasibility matching."""

    HIGH_ENERGY_EV_EVTOL = "high_energy_ev_evtol"
    SUBZERO_EXTREME_COLD = "subzero_extreme_cold"
    HIGH_SAFETY_SEMI_SOLID = "high_safety_semi_solid"
    LONG_LIFE_ESS = "long_life_ess"


class SweepStatus(str, Enum):
    """Execution state of the Tab 1 chunked auto-sweep pipeline."""

    IDLE = "idle"
    RUNNING = "running"
    PAUSED = "paused"
    QUOTA_PAUSED = "quota_paused"
    COMPLETED = "completed"
    STOPPED = "stopped"


# =============================================================================
# Tab 1: Frontier Literature & Global Lab Radar
# =============================================================================


class SearchQueryConfig(BaseModel):
    """User search and auto-sweep configuration for Tab 1."""

    model_config = ConfigDict(str_strip_whitespace=True)

    keywords: str = Field(min_length=1, description="Search query keywords or technical topic")
    journal_filter: List[str] = Field(
        default_factory=list,
        description="Optional journal names resolved server-side via OpenAlex /sources",
    )
    year_from: Optional[int] = Field(default=None, ge=1990, le=2100)
    year_to: Optional[int] = Field(default=None, ge=1990, le=2100)
    max_papers: int = Field(default=200, ge=1, le=5000)
    batch_size: int = Field(default=10, ge=1, le=25)
    max_llm_requests: Optional[int] = Field(default=None, ge=1)
    require_abstract: bool = Field(
        default=False,
        description="When True, restrict retrieval to works that include an abstract",
    )
    sort: str = Field(
        default="relevance",
        description="Result sort order ('relevance', 'date', or 'citations')",
    )

    @field_validator("journal_filter", mode="before")
    @classmethod
    def _parse_journals(cls, v: Any) -> List[str]:
        return coerce_str_list(v)

    @field_validator("year_from", "year_to", "max_llm_requests", mode="before")
    @classmethod
    def _parse_optional_ints(cls, v: Any) -> Optional[int]:
        return coerce_optional_int(v)

    @field_validator("sort", mode="before")
    @classmethod
    def _normalize_sort(cls, v: Any) -> str:
        if v is None:
            return "relevance"
        if isinstance(v, bool) or not isinstance(v, str):
            raise ValueError(f"Unsupported sort {v!r}; expected 'relevance', 'date', or 'citations'")
        low = v.strip().lower()
        if not low:
            return "relevance"
        if low in ("relevance", "date", "citations"):
            return low
        raise ValueError(f"Unsupported sort {v!r}; expected 'relevance', 'date', or 'citations'")

    @model_validator(mode="after")
    def _validate_year_range(self) -> "SearchQueryConfig":
        if self.year_from is not None and self.year_to is not None and self.year_from > self.year_to:
            raise ValueError("year_from must be less than or equal to year_to")
        return self


class PaperRecord(BaseModel):
    """Normalized scholarly work metadata from OpenAlex / Semantic Scholar / Europe PMC."""

    model_config = ConfigDict(str_strip_whitespace=True)

    paper_id: str = Field(min_length=1, description="Canonical work identifier (OpenAlex ID, DOI, or hash)")
    title: str = Field(min_length=1)
    authors: List[str] = Field(default_factory=list)
    last_author_pi: Optional[str] = Field(
        default=None,
        description="Corresponding / last author PI used for global lab radar and patent crossover",
    )
    institutions: List[str] = Field(default_factory=list)
    countries: List[str] = Field(default_factory=list)
    year: Optional[int] = Field(default=None, ge=1900, le=2100)
    venue: Optional[str] = None
    source_id: Optional[str] = None
    doi: Optional[str] = None
    abstract: Optional[str] = None
    citation_count: int = Field(default=0, ge=0)
    open_access_pdf_url: Optional[str] = None
    landing_page_url: Optional[str] = None
    source_api: str = Field(default="openalex")
    shortlisted: bool = False

    @field_validator("authors", "institutions", "countries", mode="before")
    @classmethod
    def _parse_lists(cls, v: Any) -> List[str]:
        return coerce_str_list(v)

    @field_validator("last_author_pi", "venue", "source_id", "abstract", "open_access_pdf_url", "landing_page_url", mode="before")
    @classmethod
    def _parse_opt_strings(cls, v: Any) -> Optional[str]:
        return coerce_optional_str(v)

    @field_validator("doi", mode="before")
    @classmethod
    def _parse_doi(cls, v: Any) -> Optional[str]:
        return normalize_doi(v)

    @field_validator("year", mode="before")
    @classmethod
    def _parse_year(cls, v: Any) -> Optional[int]:
        return coerce_optional_int(v)

    @field_validator("citation_count", mode="before")
    @classmethod
    def _parse_citations(cls, v: Any) -> int:
        parsed = coerce_optional_int(v)
        return parsed if parsed is not None else 0

    @model_validator(mode="after")
    def _infer_last_author_pi(self) -> "PaperRecord":
        if self.last_author_pi is None and self.authors:
            self.last_author_pi = self.authors[-1]
        return self


class Tier1AbstractExtraction(BaseModel):
    """
    Compact Tier 1 abstract triage output.
    Omitted/unmentioned fields are stored as None rather than 'Not Reported' clutter.
    """

    model_config = ConfigDict(str_strip_whitespace=True)

    paper_id: str = Field(min_length=1)
    electrolyte_or_tech_class: Optional[str] = None
    cathode_material: Optional[str] = None
    anode_material: Optional[str] = None
    target_bottleneck: Optional[str] = None
    scale_signal: Optional[str] = None
    headline_claim: Optional[str] = None
    relevance_score: float = Field(default=0.0, ge=0.0, le=10.0)
    extraction_method: str = Field(default="gemini")
    fallback_reason: Optional[str] = None

    @field_validator(
        "electrolyte_or_tech_class",
        "cathode_material",
        "anode_material",
        "target_bottleneck",
        "scale_signal",
        "headline_claim",
        "fallback_reason",
        mode="before",
    )
    @classmethod
    def _clean_text_fields(cls, v: Any) -> Optional[str]:
        return coerce_optional_str(v)

    @field_validator("relevance_score", mode="before")
    @classmethod
    def _parse_score(cls, v: Any) -> float:
        if v is None or v == "":
            return 0.0
        if isinstance(v, bool):
            raise ValueError("relevance_score must be numeric, not bool")
        if isinstance(v, (int, float)):
            return float(v)
        parsed = coerce_optional_float(v)
        if parsed is None:
            raise ValueError(f"Invalid relevance_score: {v!r}")
        return parsed

    def reported_fields(self) -> Dict[str, Any]:
        """Return only non-empty extracted fields for zero-clutter UI rendering."""
        candidate_keys = (
            "electrolyte_or_tech_class",
            "cathode_material",
            "anode_material",
            "target_bottleneck",
            "scale_signal",
            "headline_claim",
        )
        return {
            k: getattr(self, k)
            for k in candidate_keys
            if getattr(self, k) is not None
        }


class LiteratureScoutEntry(BaseModel):
    """Combined paper metadata + optional Tier 1 triage record."""

    paper: PaperRecord
    extraction: Optional[Tier1AbstractExtraction] = None
    shortlisted: bool = False


class SweepCheckpoint(BaseModel):
    """Serializable checkpoint for Tab 1 chunked Auto-Sweep save/resume."""

    checkpoint_version: str = "1.0"
    query: SearchQueryConfig
    status: SweepStatus = SweepStatus.IDLE
    next_cursor: Optional[str] = None
    next_page: Optional[int] = Field(default=None, ge=1)
    pagination_per_page: Optional[int] = Field(default=None, ge=1, le=200)
    pagination_mode: Optional[str] = None
    has_more_results: Optional[bool] = None
    pagination_exhausted_reason: Optional[str] = None
    source_api: str = Field(default="openalex")
    total_available: int = Field(default=0, ge=0)
    total_fetched: int = Field(default=0, ge=0)
    total_with_abstract: int = Field(default=0, ge=0)
    processed_paper_ids: List[str] = Field(default_factory=list)
    llm_requests_used: int = Field(default=0, ge=0)
    entries: List[LiteratureScoutEntry] = Field(default_factory=list)
    last_error: Optional[str] = None
    fallback_reasons: List[str] = Field(default_factory=list)
    updated_at: Optional[str] = None

    @field_validator("pagination_mode", mode="before")
    @classmethod
    def _normalize_pagination_mode(cls, v: Any) -> Optional[str]:
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, str):
            raise ValueError(f"Unsupported pagination_mode {v!r}; expected 'cursor', 'page', or None")
        low = v.strip().lower()
        if not low:
            return None
        if low in ("cursor", "page"):
            return low
        raise ValueError(f"Unsupported pagination_mode {v!r}; expected 'cursor', 'page', or None")

    @field_validator("pagination_exhausted_reason", mode="before")
    @classmethod
    def _normalize_exhausted_reason(cls, v: Any) -> Optional[str]:
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, str):
            raise ValueError(
                f"Unsupported pagination_exhausted_reason {v!r}; "
                "expected 'exhausted', 'keyless_cap_10000', 'fallback_limit', or None"
            )
        low = v.strip().lower()
        if not low:
            return None
        if low in ("exhausted", "keyless_cap_10000", "fallback_limit"):
            return low
        raise ValueError(
            f"Unsupported pagination_exhausted_reason {v!r}; "
            "expected 'exhausted', 'keyless_cap_10000', 'fallback_limit', or None"
        )

    @field_validator("source_api", mode="before")
    @classmethod
    def _normalize_source_api(cls, v: Any) -> str:
        if v is None:
            return "openalex"
        if isinstance(v, bool) or not isinstance(v, str):
            raise ValueError(f"Unsupported source_api {v!r}")
        low = v.strip().lower()
        return low if low else "openalex"

    @field_validator("total_available", mode="before")
    @classmethod
    def _parse_total_available(cls, v: Any) -> Any:
        if v is None or (isinstance(v, str) and not v.strip()):
            return 0
        return v


# =============================================================================
# Tab 2: Full-Text Practical Reality Audit
# =============================================================================


class VerbatimEvidence(BaseModel):
    """Direct quote from manuscript full text grounding an extracted parameter."""

    model_config = ConfigDict(str_strip_whitespace=True)

    field_name: str = Field(min_length=1)
    quote: str = Field(min_length=1)
    page_number: Optional[int] = Field(default=None, ge=1)
    section: Optional[str] = None

    @field_validator("page_number", mode="before")
    @classmethod
    def _parse_page(cls, v: Any) -> Optional[int]:
        return coerce_optional_int(v)

    @field_validator("section", mode="before")
    @classmethod
    def _parse_section(cls, v: Any) -> Optional[str]:
        return coerce_optional_str(v)


class ExtractedExperimentalMetrics(BaseModel):
    """
    Raw verbatim-grounded cell assembly & testing metrics from Tier 2 full-text extraction.
    Fields omitted in the manuscript MUST remain None (Zero-Fabrication rule).
    """

    model_config = ConfigDict(str_strip_whitespace=True)

    paper_id: Optional[str] = None
    document_title: str = Field(min_length=1)
    source_filename: Optional[str] = None
    track: TechTrack = TechTrack.QSE_LMB

    electrolyte_system: Optional[str] = None
    cathode_material: Optional[str] = None
    anode_material: Optional[str] = None

    # Loading & Geometry
    areal_loading_mAh_cm2: Optional[float] = Field(default=None, ge=0.0)
    cathode_active_mass_loading_mg_cm2: Optional[float] = Field(default=None, ge=0.0)
    electrode_diameter_mm: Optional[float] = Field(default=None, gt=0.0)

    # Anode Excess / N/P Ratio
    reported_np_ratio: Optional[float] = Field(default=None, ge=0.0)
    li_foil_thickness_um: Optional[float] = Field(default=None, ge=0.0)
    anode_free: bool = False

    # Electrolyte Lean-ness & Formulation
    reported_ec_ratio_g_Ah: Optional[float] = Field(default=None, ge=0.0)
    reported_ec_ratio_uL_mAh: Optional[float] = Field(default=None, ge=0.0)
    electrolyte_volume_uL: Optional[float] = Field(default=None, ge=0.0)
    electrolyte_density_g_mL: Optional[float] = Field(default=None, gt=0.0, le=5.0)
    liquid_plasticizer_wt_pct: Optional[float] = Field(default=None, ge=0.0, le=100.0)

    # SSB / QSE Mechanics & Architecture
    stack_pressure_MPa: Optional[float] = Field(default=None, ge=0.0)
    electrolyte_separator_thickness_um: Optional[float] = Field(default=None, ge=0.0)
    operating_temp_C: Optional[float] = Field(default=None, ge=-100.0, le=300.0)
    cold_test_temp_C: Optional[float] = Field(default=None, ge=-100.0, le=50.0)
    cell_format: CellFormat = CellFormat.UNKNOWN
    cell_capacity_mAh: Optional[float] = Field(default=None, ge=0.0)

    # Performance Context
    cycle_life_count: Optional[int] = Field(default=None, ge=0)
    capacity_retention_pct: Optional[float] = Field(default=None, ge=0.0, le=120.0)
    coulombic_efficiency_pct: Optional[float] = Field(default=None, ge=0.0, le=105.0)
    ionic_conductivity_mS_cm: Optional[float] = Field(default=None, ge=0.0)

    evidence_quotes: List[VerbatimEvidence] = Field(default_factory=list)
    extraction_notes: Optional[str] = None

    @field_validator("track", mode="before")
    @classmethod
    def _coerce_track(cls, v: Any) -> TechTrack:
        return TechTrack.coerce(v)

    @field_validator("cell_format", mode="before")
    @classmethod
    def _coerce_cell_format(cls, v: Any) -> CellFormat:
        return CellFormat.coerce(v)

    @field_validator("anode_free", mode="before")
    @classmethod
    def _coerce_anode_free(cls, v: Any) -> Any:
        if v is None:
            return False
        if isinstance(v, bool):
            return v
        if isinstance(v, str):
            low = v.strip().lower()
            if not low or low in _NULL_TOKENS or low in ("false", "no", "n", "0", "f"):
                return False
            if low in (
                "true",
                "yes",
                "y",
                "1",
                "t",
                "anode-free",
                "anode free",
                "zero-excess",
                "zero excess",
            ):
                return True
        return v

    @field_validator(
        "paper_id",
        "source_filename",
        "electrolyte_system",
        "cathode_material",
        "anode_material",
        "extraction_notes",
        mode="before",
    )
    @classmethod
    def _clean_opt_strings(cls, v: Any) -> Optional[str]:
        return coerce_optional_str(v)

    @field_validator(
        "areal_loading_mAh_cm2",
        "cathode_active_mass_loading_mg_cm2",
        "electrode_diameter_mm",
        "reported_np_ratio",
        "li_foil_thickness_um",
        "reported_ec_ratio_g_Ah",
        "reported_ec_ratio_uL_mAh",
        "electrolyte_volume_uL",
        "electrolyte_density_g_mL",
        "liquid_plasticizer_wt_pct",
        "stack_pressure_MPa",
        "electrolyte_separator_thickness_um",
        "operating_temp_C",
        "cold_test_temp_C",
        "cell_capacity_mAh",
        "capacity_retention_pct",
        "coulombic_efficiency_pct",
        "ionic_conductivity_mS_cm",
        mode="before",
    )
    @classmethod
    def _parse_opt_floats(cls, v: Any) -> Optional[float]:
        return coerce_optional_float(v)

    @field_validator("cycle_life_count", mode="before")
    @classmethod
    def _parse_cycles(cls, v: Any) -> Optional[int]:
        return coerce_optional_int(v)


class DerivedCalculation(BaseModel):
    """First-principles back-calculated parameter (e.g., implied N/P or E/C ratio)."""

    metric_key: str = Field(min_length=1)
    value: float
    unit: str
    formula_display: str
    inputs_used: Dict[str, float] = Field(default_factory=dict)
    assumptions: Optional[str] = None
    provenance: ValueProvenance = ValueProvenance.DERIVED_FIRST_PRINCIPLES


class BenchmarkThresholdProfile(BaseModel):
    """
    Literature-cited, user-editable practical-cell benchmark thresholds.
    Defaults follow Battery500, Liu et al. (Nat. Energy 2019), Randau et al. (Nat. Energy 2020),
    and Janek & Zeier (Nat. Energy 2023).
    """

    track: TechTrack = TechTrack.QSE_LMB

    # Cathode areal loading (mAh/cm2): higher is more practical
    areal_loading_practical_min: float = Field(default=3.0, gt=0.0)
    areal_loading_borderline_min: float = Field(default=2.0, gt=0.0)

    # N/P ratio & Li foil thickness (um): lower is more practical
    np_ratio_practical_max: float = Field(default=2.5, gt=0.0)
    np_ratio_borderline_max: float = Field(default=5.0, gt=0.0)
    li_thickness_practical_max_um: float = Field(default=50.0, gt=0.0)
    li_thickness_borderline_max_um: float = Field(default=100.0, gt=0.0)

    # E/C ratio (g/Ah): lower is more practical
    ec_ratio_practical_max_g_Ah: float = Field(default=3.0, gt=0.0)
    ec_ratio_borderline_max_g_Ah: float = Field(default=5.0, gt=0.0)

    # QSE liquid plasticizer fraction (wt%): lower is closer to true semi-solid
    plasticizer_practical_max_wt_pct: float = Field(default=20.0, ge=0.0, le=100.0)
    plasticizer_borderline_max_wt_pct: float = Field(default=40.0, ge=0.0, le=100.0)

    # SSB stack pressure (MPa): lower is more scalable
    stack_pressure_practical_max_MPa: float = Field(default=2.0, ge=0.0)
    stack_pressure_borderline_max_MPa: float = Field(default=10.0, ge=0.0)

    # Electrolyte / separator thickness (um): thinner improves cell energy density
    separator_thickness_practical_max_um: float = Field(default=50.0, gt=0.0)
    separator_thickness_borderline_max_um: float = Field(default=100.0, gt=0.0)

    # Operating temperature (°C)
    operating_temp_practical_max_C: float = Field(default=30.0)
    operating_temp_borderline_max_C: float = Field(default=50.0)
    operating_temp_elevated_gap_min_C: float = Field(default=55.0)

    # Default electrolyte density for uL/mAh -> g/Ah conversion
    default_electrolyte_density_g_mL: float = Field(default=1.2, gt=0.0, le=5.0)

    @field_validator("track", mode="before")
    @classmethod
    def _coerce_track(cls, v: Any) -> TechTrack:
        return TechTrack.coerce(v)

    @model_validator(mode="after")
    def _validate_threshold_ordering(self) -> "BenchmarkThresholdProfile":
        if self.areal_loading_practical_min < self.areal_loading_borderline_min:
            raise ValueError("areal_loading_practical_min must be >= areal_loading_borderline_min")
        if self.np_ratio_practical_max > self.np_ratio_borderline_max:
            raise ValueError("np_ratio_practical_max must be <= np_ratio_borderline_max")
        if self.li_thickness_practical_max_um > self.li_thickness_borderline_max_um:
            raise ValueError("li_thickness_practical_max_um must be <= li_thickness_borderline_max_um")
        if self.ec_ratio_practical_max_g_Ah > self.ec_ratio_borderline_max_g_Ah:
            raise ValueError("ec_ratio_practical_max_g_Ah must be <= ec_ratio_borderline_max_g_Ah")
        if self.plasticizer_practical_max_wt_pct > self.plasticizer_borderline_max_wt_pct:
            raise ValueError("plasticizer_practical_max_wt_pct must be <= plasticizer_borderline_max_wt_pct")
        if self.stack_pressure_practical_max_MPa > self.stack_pressure_borderline_max_MPa:
            raise ValueError("stack_pressure_practical_max_MPa must be <= stack_pressure_borderline_max_MPa")
        if self.separator_thickness_practical_max_um > self.separator_thickness_borderline_max_um:
            raise ValueError("separator_thickness_practical_max_um must be <= separator_thickness_borderline_max_um")
        if not (
            self.operating_temp_practical_max_C
            <= self.operating_temp_borderline_max_C
            <= self.operating_temp_elevated_gap_min_C
        ):
            raise ValueError("operating temperature thresholds must be non-decreasing")
        return self


class MetricAuditItem(BaseModel):
    """Single audited metric row in the deterministic Reality Scorecard."""

    metric_key: str = Field(min_length=1)
    metric_label: str = Field(min_length=1)
    status: AuditStatus
    provenance: ValueProvenance = ValueProvenance.DIRECTLY_REPORTED
    value_numeric: Optional[float] = None
    value_display: str = "Omitted in Full Text"
    unit: Optional[str] = None
    target_benchmark: str = ""
    cited_source: str = ""
    rationale: str = ""
    verbatim_quote: Optional[str] = None
    derived_calculation: Optional[DerivedCalculation] = None


class RealityAuditReport(BaseModel):
    """Complete Tab 2 Practical Reality Audit output for one manuscript."""

    audit_id: str = Field(min_length=1)
    paper_id: Optional[str] = None
    document_title: str = Field(min_length=1)
    track: TechTrack = TechTrack.QSE_LMB
    metrics: ExtractedExperimentalMetrics
    derived_calculations: List[DerivedCalculation] = Field(default_factory=list)
    scorecard: List[MetricAuditItem] = Field(default_factory=list)
    overall_readiness_score: float = Field(default=0.0, ge=0.0, le=100.0)
    practical_count: int = Field(default=0, ge=0)
    borderline_count: int = Field(default=0, ge=0)
    omitted_count: int = Field(default=0, ge=0)
    lab_gap_count: int = Field(default=0, ge=0)
    key_gaps: List[str] = Field(default_factory=list)
    key_omissions: List[str] = Field(default_factory=list)
    benchmark_profile: BenchmarkThresholdProfile = Field(default_factory=BenchmarkThresholdProfile)

    @field_validator("track", mode="before")
    @classmethod
    def _coerce_track(cls, v: Any) -> TechTrack:
        return TechTrack.coerce(v)


# =============================================================================
# Tab 3: Patent Landscape & Paper-to-Patent Intelligence
# =============================================================================


class PatentRecord(BaseModel):
    """Normalized patent publication from Lens.org or Google Patents CSV/JSON."""

    model_config = ConfigDict(str_strip_whitespace=True)

    publication_number: str = Field(min_length=1)
    title: str = Field(min_length=1)
    abstract: Optional[str] = None
    jurisdiction: Optional[str] = None
    filing_year: Optional[int] = Field(default=None, ge=1970, le=2100)
    publication_year: Optional[int] = Field(default=None, ge=1970, le=2100)
    priority_year: Optional[int] = Field(default=None, ge=1970, le=2100)
    simple_family_id: Optional[str] = None
    simple_family_size: int = Field(default=1, ge=1)
    member_pub_numbers: List[str] = Field(default_factory=list)
    raw_assignees: List[str] = Field(default_factory=list)
    normalized_assignee: Optional[str] = None
    secondary_assignees: List[str] = Field(default_factory=list)
    assignee_category: AssigneeCategory = AssigneeCategory.OTHER
    inventors: List[str] = Field(default_factory=list)
    ipc_codes: List[str] = Field(default_factory=list)
    cpc_codes: List[str] = Field(default_factory=list)
    npl_citations_count: int = Field(default=0, ge=0)
    forward_citations_count: int = Field(default=0, ge=0)
    legal_status: Optional[str] = None
    patent_url: Optional[str] = None
    source_format: str = "lens"

    @field_validator("raw_assignees", "secondary_assignees", mode="before")
    @classmethod
    def _parse_assignees(cls, v: Any) -> List[str]:
        return coerce_assignee_list(v)

    @field_validator("inventors", "ipc_codes", "cpc_codes", "member_pub_numbers", mode="before")
    @classmethod
    def _parse_lists(cls, v: Any) -> List[str]:
        return coerce_str_list(v)

    @field_validator("abstract", "jurisdiction", "simple_family_id", "normalized_assignee", "legal_status", "patent_url", mode="before")
    @classmethod
    def _parse_opt_strings(cls, v: Any) -> Optional[str]:
        return coerce_optional_str(v)

    @field_validator("filing_year", "publication_year", "priority_year", mode="before")
    @classmethod
    def _parse_years(cls, v: Any) -> Optional[int]:
        return coerce_optional_int(v)

    @field_validator("simple_family_size", mode="before")
    @classmethod
    def _parse_family_size(cls, v: Any) -> int:
        parsed = coerce_optional_int(v)
        return max(1, parsed) if parsed is not None else 1

    @field_validator("npl_citations_count", "forward_citations_count", mode="before")
    @classmethod
    def _parse_counts(cls, v: Any) -> int:
        parsed = coerce_optional_int(v)
        return max(0, parsed) if parsed is not None else 0

    @model_validator(mode="after")
    def _normalize_jurisdiction_and_family(self) -> "PatentRecord":
        if self.jurisdiction:
            self.jurisdiction = self.jurisdiction.upper()
        elif len(self.publication_number) >= 2 and self.publication_number[:2].isalpha():
            self.jurisdiction = self.publication_number[:2].upper()
        if self.simple_family_id is None:
            self.simple_family_id = self.publication_number
        return self


class PatentFamilySummary(BaseModel):
    """Deduplicated patent invention grouped by Simple Family ID."""

    family_id: str = Field(min_length=1)
    representative_pub_number: str = Field(min_length=1)
    title: str = Field(min_length=1)
    earliest_year: Optional[int] = Field(default=None, ge=1970, le=2100)
    family_size: int = Field(default=1, ge=1)
    jurisdictions: List[str] = Field(default_factory=list)
    normalized_assignee: str = "Unknown"
    secondary_assignees: List[str] = Field(default_factory=list)
    assignee_category: AssigneeCategory = AssigneeCategory.OTHER
    cpc_subclasses: List[str] = Field(default_factory=list)
    member_pub_numbers: List[str] = Field(default_factory=list)
    inventors: List[str] = Field(default_factory=list)
    patent_url: Optional[str] = None


class PaperToPatentMatch(BaseModel):
    """Fuzzy crossover match between a Tab 1 PI/institution and a Tab 3 patent family."""

    paper_id: str = Field(min_length=1)
    paper_title: str = Field(min_length=1)
    matched_pi_or_institution: str = Field(min_length=1)
    patent_family_id: str = Field(min_length=1)
    patent_pub_number: str = Field(min_length=1)
    patent_assignee: str = Field(min_length=1)
    match_type: str = Field(default="inventor_pi")
    fuzzy_score: float = Field(ge=0.0, le=100.0)


class Claim1ReviewCard(BaseModel):
    """Structured independent Claim 1 breakdown & white-space review card."""

    model_config = ConfigDict(str_strip_whitespace=True)

    patent_number: Optional[str] = None
    assignee: Optional[str] = None
    raw_claim_text: str = Field(min_length=1)
    core_composition_bounds: List[str] = Field(default_factory=list)
    numerical_ranges_claimed: List[str] = Field(default_factory=list)
    process_or_structural_limitations: List[str] = Field(default_factory=list)
    whitespace_opportunities: List[str] = Field(default_factory=list)
    unverified_performance_claims: List[str] = Field(default_factory=list)
    design_around_notes: Optional[str] = None
    risk_level: str = Field(default="medium")

    @field_validator("risk_level", mode="before")
    @classmethod
    def _normalize_risk(cls, v: Any) -> str:
        s = coerce_optional_str(v)
        if s is None:
            return "medium"
        low = s.lower()
        if low in ("low", "medium", "high"):
            return low
        raise ValueError(f"risk_level must be 'low', 'medium', or 'high', got {v!r}")


class PatentLandscapeSummary(BaseModel):
    """Aggregated Tab 3 patent intelligence ready for UI charts and Tab 4 export."""

    total_raw_records: int = Field(default=0, ge=0)
    unique_family_count: int = Field(default=0, ge=0)
    families: List[PatentFamilySummary] = Field(default_factory=list)
    families_by_year: Dict[int, int] = Field(default_factory=dict)
    assignee_category_counts: Dict[str, int] = Field(default_factory=dict)
    whitespace_matrix: Dict[str, Dict[str, int]] = Field(default_factory=dict)
    paper_patent_crossovers: List[PaperToPatentMatch] = Field(default_factory=list)
    claim_reviews: List[Claim1ReviewCard] = Field(default_factory=list)


# =============================================================================
# Tab 4: Feasibility Matrix, Scenario Matching & Executive Scouting Brief
# =============================================================================


class ScenarioMatchScore(BaseModel):
    """Suitability score of a scouted technology for a specific industrial application."""

    scenario: ApplicationScenario
    scenario_label: str = Field(min_length=1)
    fit_score: float = Field(ge=0.0, le=100.0)
    fit_level: str = Field(default="moderate")
    strengths: List[str] = Field(default_factory=list)
    blockers: List[str] = Field(default_factory=list)
    recommended_next_action: Optional[str] = None

    @field_validator("fit_level", mode="before")
    @classmethod
    def _normalize_fit_level(cls, v: Any) -> str:
        s = coerce_optional_str(v)
        if s is None:
            return "moderate"
        low = s.lower().replace(" ", "_")
        if low in ("strong", "moderate", "weak", "not_recommended"):
            return low
        raise ValueError(f"Unsupported fit_level: {v!r}")


class ValidationGate(BaseModel):
    """Single Go/No-Go experimental verification gate in a 3-stage validation plan."""

    gate_id: str = Field(min_length=1)
    stage_number: int = Field(ge=1, le=3)
    stage_name: str = Field(min_length=1)
    test_objective: str = Field(min_length=1)
    target_metric: str = Field(min_length=1)
    go_criterion: str = Field(min_length=1)
    no_go_trigger: str = Field(min_length=1)
    linked_gap_or_omission: Optional[str] = None
    estimated_duration_weeks: Optional[int] = Field(default=None, ge=1)

    @field_validator("estimated_duration_weeks", mode="before")
    @classmethod
    def _parse_weeks(cls, v: Any) -> Optional[int]:
        return coerce_optional_int(v)


class ValidationRoadmap(BaseModel):
    """3-stage coin-to-pouch Go/No-Go roadmap auto-populated from Tabs 2 & 3 gaps."""

    technology_name: str = Field(min_length=1)
    track: TechTrack = TechTrack.QSE_LMB
    stage_1_gates: List[ValidationGate] = Field(default_factory=list)
    stage_2_gates: List[ValidationGate] = Field(default_factory=list)
    stage_3_gates: List[ValidationGate] = Field(default_factory=list)
    overall_recommendation: str = "Conditional Go — Validate Flagged Gaps"

    @field_validator("track", mode="before")
    @classmethod
    def _coerce_track(cls, v: Any) -> TechTrack:
        return TechTrack.coerce(v)

    def all_gates(self) -> List[ValidationGate]:
        """Return all validation gates ordered from Stage 1 through Stage 3."""
        return [*self.stage_1_gates, *self.stage_2_gates, *self.stage_3_gates]


class ScoutingBriefPayload(BaseModel):
    """
    Complete cross-tab payload consumed by Tab 4 UI and export_engine.py
    (.docx / .xlsx / .html Executive Scouting Brief).
    """

    brief_title: str = Field(min_length=1)
    technology_topic: str = Field(min_length=1)
    track: TechTrack = TechTrack.QSE_LMB
    language: str = Field(default="en")
    generated_at: Optional[str] = None
    executive_summary: str = ""
    shortlisted_papers: List[LiteratureScoutEntry] = Field(default_factory=list)
    reality_audits: List[RealityAuditReport] = Field(default_factory=list)
    patent_summary: Optional[PatentLandscapeSummary] = None
    scenario_matches: List[ScenarioMatchScore] = Field(default_factory=list)
    validation_roadmap: Optional[ValidationRoadmap] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("track", mode="before")
    @classmethod
    def _coerce_track(cls, v: Any) -> TechTrack:
        return TechTrack.coerce(v)

    @field_validator("language", mode="before")
    @classmethod
    def _normalize_language(cls, v: Any) -> str:
        s = coerce_optional_str(v)
        if s is None:
            return "en"
        low = s.strip().lower().replace("_", "-")
        if low in ("en", "zh"):
            return low
        if low in ("zh-hk", "zh-hant", "zh-hant-hk") or low.startswith("zh-hk-") or low.startswith("zh-hant-"):
            return "zh-HK"
        if low.startswith("zh"):
            return "zh"
        if low.startswith("en"):
            return "en"
        raise ValueError(f"Unsupported language {v!r}; expected 'en', 'zh', or 'zh-HK'")
