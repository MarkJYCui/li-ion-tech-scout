"""
Deterministic Practical-Cell Reality Auditor & First-Principles Electrochemistry Engine
for Li-Scout (Tab 2 Backend).

Provides:
- Literature-cited, user-editable benchmark profiles for QSE/LMB, All-Solid-State SSB,
  and Conventional Li-Ion tracks (Battery500; Liu et al. Nat. Energy 2019;
  Randau et al. Nat. Energy 2020; Janek & Zeier Nat. Energy 2023)
- Pure-Python first-principles back-calculations tagged `Derived (First-Principles)`:
  * Implied N/P ratio from Li foil thickness (µm) and cathode areal loading (mAh/cm²)
  * Implied E/C ratio from electrolyte volume (µL), electrode diameter (mm), and areal
    loading (mAh/cm²) with carbonate (~1.2 g/mL) vs. fluorinated (~1.4 g/mL) density factors
  * E/C unit conversion (µL/mAh -> g/Ah) and capacity-based fallback (µL / mAh × density)
- Deterministic classification separating:
  * Practical / Target Met
  * Borderline / Caution
  * Omitted in Full Text (amber transparency flag)
  * Confirmed Lab-to-Commercial Gap
  auditing strictly track-relevant metrics only
- Side-by-side comparison table rows and human-readable CLI scorecard formatting
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from chem_format import format_chem_text
from models import (
    AuditStatus,
    BenchmarkThresholdProfile,
    CellFormat,
    DerivedCalculation,
    ExtractedExperimentalMetrics,
    MetricAuditItem,
    RealityAuditReport,
    TechTrack,
    ValueProvenance,
)
from scouting.domain_config import (
    BENCHMARK_CITATIONS,
    TRACK_APPLICABLE_METRICS,
    get_default_benchmark_profile,
)

# =============================================================================
# First-Principles Physical Constants & Display Metadata
# =============================================================================

# Li metal theoretical volumetric capacity: 3861 mAh/g * 0.534 g/cm³ ≈ 2061.8 mAh/cm³
# = 0.206 mAh / (cm² · µm) (Battery500 / Liu et al., Nat. Energy 2019)
LI_AREAL_CAPACITY_MAH_PER_CM2_PER_UM: float = 0.206

# Track electrolyte density defaults for µL/mAh -> g/Ah conversion
CARBONATE_ELECTROLYTE_DENSITY_G_ML: float = 1.2
FLUORINATED_ELECTROLYTE_DENSITY_G_ML: float = 1.4

# Relative discrepancy threshold (20%) to flag mismatch between claimed and derived N/P or E/C
CROSS_CHECK_DISCREPANCY_REL_TOL: float = 0.20

_BULK_FLUORINATED_ELECTROLYTE_RE = re.compile(
    r"(?:\b(?:fluorinat\w*|all[- ]?fluorinat\w*|perfluor\w*|trifluor\w*|"
    r"dfec|tte|btfe|hfe|tfep|femc|feme|pfpe|lhce|hfme|ftfe|tfmb)\b|"
    r"\blocalized\s+high[- ]?concentration\b)",
    re.IGNORECASE,
)
_FEC_SOLVENT_RE = re.compile(r"\b(?:fec|fluoroethylene\s+carbonate)\b", re.IGNORECASE)
_CARBONATE_BASE_SOLVENT_RE = re.compile(
    r"\b(?:ec\s*[/:\-]\s*(?:dmc|emc|dec)|(?:dmc|emc|dec)\s*[/:\-]\s*ec|"
    r"ec\s*/\s*emc\s*/\s*dmc|ec\s*/\s*dmc\s*/\s*dec)\b",
    re.IGNORECASE,
)
_MINOR_FEC_ADDITIVE_RE = re.compile(
    r"(?:\b(?:0?\.\d+|[1-9]|1[0-5])(?:\.\d+)?\s*(?:wt|vol|mol)?\s*%\s*(?:of\s+)?(?:fec|fluoroethylene\s+carbonate)\b|"
    r"\b(?:fec|fluoroethylene\s+carbonate)\s+(?:as\s+(?:an?\s+)?)?additive\b|"
    r"\badditive[s]?\s*(?:of|:|\()?\s*(?:fec|fluoroethylene\s+carbonate)\b|"
    r"(?:with|\+|containing)\s+(?:minor\s+|trace\s+|small\s+(?:amount\s+of\s+)?)?(?:fec|fluoroethylene\s+carbonate)\b)",
    re.IGNORECASE,
)
_FLUORINATED_ELECTROLYTE_RE = _BULK_FLUORINATED_ELECTROLYTE_RE

_NON_COIN_CELL_FORMATS = frozenset(
    {
        CellFormat.SINGLE_LAYER_POUCH,
        CellFormat.MULTI_LAYER_POUCH,
        CellFormat.CYLINDRICAL_PRISMATIC,
    }
)

METRIC_LABELS: Dict[str, str] = {
    "areal_loading": "Cathode Areal Loading",
    "np_ratio": "N/P Ratio / Li Thickness",
    "ec_ratio": "E/C Ratio (Liquid)",
    "ec_ratio_implied": "E/C Ratio (Implied Cross-Check)",
    "liquid_plasticizer": "Liquid Plasticizer Content",
    "stack_pressure": "Stack Pressure",
    "separator_thickness": "Electrolyte / Separator Thickness",
    "operating_temp": "Operating Temperature",
    "cell_format": "Cell Format",
}

STATUS_LABELS: Dict[AuditStatus, str] = {
    AuditStatus.PRACTICAL: "Practical / Target Met",
    AuditStatus.BORDERLINE: "Borderline / Caution",
    AuditStatus.OMITTED: "Omitted in Full Text",
    AuditStatus.LAB_GAP: "Confirmed Lab-to-Commercial Gap",
    AuditStatus.NOT_APPLICABLE: "Not Applicable to Track",
}

STATUS_ICONS: Dict[AuditStatus, str] = {
    AuditStatus.PRACTICAL: "[PASS]",
    AuditStatus.BORDERLINE: "[CAUTION]",
    AuditStatus.OMITTED: "[OMITTED]",
    AuditStatus.LAB_GAP: "[LAB-GAP]",
    AuditStatus.NOT_APPLICABLE: "[N/A]",
}

PROVENANCE_LABELS: Dict[ValueProvenance, str] = {
    ValueProvenance.DIRECTLY_REPORTED: "Directly Reported",
    ValueProvenance.DERIVED_FIRST_PRINCIPLES: "Derived (First-Principles)",
    ValueProvenance.OMITTED: "Omitted in Full Text",
}

# Monotonic readiness scoring points per audited track metric:
# Practical (1.0) > Borderline (0.6) > Omitted (0.25 transparency penalty) > Confirmed Lab-Gap (0.0)
STATUS_SCORE_WEIGHTS: Dict[AuditStatus, float] = {
    AuditStatus.PRACTICAL: 1.0,
    AuditStatus.BORDERLINE: 0.6,
    AuditStatus.OMITTED: 0.25,
    AuditStatus.LAB_GAP: 0.0,
}

# Mapping from scorecard metric_key -> ExtractedExperimentalMetrics evidence_quotes field names
_EVIDENCE_FIELD_MAP: Dict[str, Tuple[str, ...]] = {
    "areal_loading": ("areal_loading_mAh_cm2", "areal_loading", "cathode_active_mass_loading_mg_cm2"),
    "np_ratio": ("reported_np_ratio", "np_ratio", "li_foil_thickness_um", "anode_free"),
    "ec_ratio": (
        "reported_ec_ratio_g_Ah",
        "reported_ec_ratio_uL_mAh",
        "ec_ratio",
        "electrolyte_volume_uL",
        "electrode_diameter_mm",
        "cell_capacity_mAh",
    ),
    "liquid_plasticizer": ("liquid_plasticizer_wt_pct", "liquid_plasticizer"),
    "stack_pressure": ("stack_pressure_MPa", "stack_pressure"),
    "separator_thickness": ("electrolyte_separator_thickness_um", "separator_thickness"),
    "operating_temp": ("operating_temp_C", "cold_test_temp_C", "operating_temp"),
    "cell_format": ("cell_format", "cell_capacity_mAh"),
}


# =============================================================================
# Editable Benchmark Profile Helpers
# =============================================================================


def get_applicable_metrics(track: TechTrack | str) -> Tuple[str, ...]:
    """Return the ordered tuple of audit metric keys applicable to `track`."""
    resolved = TechTrack.coerce(track)
    return TRACK_APPLICABLE_METRICS[resolved]


def get_benchmark_profile(
    track: TechTrack | str = TechTrack.QSE_LMB,
    overrides: Optional[Dict[str, Any]] = None,
) -> BenchmarkThresholdProfile:
    """
    Build a literature-cited BenchmarkThresholdProfile for `track`, optionally
    applying user-edited threshold `overrides` validated through Pydantic v2.
    """
    resolved = TechTrack.coerce(track)
    base = get_default_benchmark_profile(resolved)
    if not overrides:
        return base

    valid_fields = set(BenchmarkThresholdProfile.model_fields.keys())
    unknown = sorted(k for k in overrides if k not in valid_fields)
    if unknown:
        raise ValueError(
            f"Unknown benchmark threshold field(s): {', '.join(unknown)}. "
            f"Valid fields: {', '.join(sorted(valid_fields))}."
        )

    merged = base.model_dump()
    merged.update(overrides)
    if "track" not in overrides:
        merged["track"] = resolved
    return BenchmarkThresholdProfile.model_validate(merged)


def _format_target_benchmark(metric_key: str, profile: BenchmarkThresholdProfile) -> str:
    """Return a concise human-readable benchmark target string for a metric."""
    if metric_key == "areal_loading":
        return (
            f"≥ {profile.areal_loading_practical_min:g} mAh/cm² "
            f"(borderline {profile.areal_loading_borderline_min:g}–{profile.areal_loading_practical_min:g})"
        )
    if metric_key == "np_ratio":
        return (
            f"N/P ≤ {profile.np_ratio_practical_max:g} "
            f"(or Li ≤ {profile.li_thickness_practical_max_um:g} µm / anode-free)"
        )
    if metric_key == "ec_ratio":
        return (
            f"≤ {profile.ec_ratio_practical_max_g_Ah:g} g/Ah "
            f"(borderline {profile.ec_ratio_practical_max_g_Ah:g}–{profile.ec_ratio_borderline_max_g_Ah:g})"
        )
    if metric_key == "liquid_plasticizer":
        return (
            f"≤ {profile.plasticizer_practical_max_wt_pct:g} wt% "
            f"(borderline {profile.plasticizer_practical_max_wt_pct:g}–{profile.plasticizer_borderline_max_wt_pct:g})"
        )
    if metric_key == "stack_pressure":
        return (
            f"≤ {profile.stack_pressure_practical_max_MPa:g} MPa "
            f"(borderline {profile.stack_pressure_practical_max_MPa:g}–{profile.stack_pressure_borderline_max_MPa:g})"
        )
    if metric_key == "separator_thickness":
        return (
            f"≤ {profile.separator_thickness_practical_max_um:g} µm "
            f"(borderline {profile.separator_thickness_practical_max_um:g}–{profile.separator_thickness_borderline_max_um:g})"
        )
    if metric_key == "operating_temp":
        return (
            f"≤ {profile.operating_temp_practical_max_C:g} °C (RT / ≤ −20 °C cold demo; "
            f"borderline ≤ {profile.operating_temp_borderline_max_C:g} °C; "
            f"elevated-only gap ≥ {profile.operating_temp_elevated_gap_min_C:g} °C)"
        )
    if metric_key == "cell_format":
        return "Multi-layer / Ah pouch or cylindrical/prismatic"
    return ""


def get_benchmark_metadata(
    track: TechTrack | str,
    profile: Optional[BenchmarkThresholdProfile] = None,
) -> List[Dict[str, Any]]:
    """
    Return literature-cited benchmark metadata rows for all metrics applicable to `track`.
    Useful for Tab 2 sidebar/table rendering and audit documentation.
    """
    resolved = TechTrack.coerce(track)
    active_profile = (
        profile.model_copy(update={"track": resolved})
        if profile is not None
        else get_default_benchmark_profile(resolved)
    )
    rows: List[Dict[str, Any]] = []
    for key in get_applicable_metrics(resolved):
        rows.append(
            {
                "metric_key": key,
                "metric_label": METRIC_LABELS.get(key, key),
                "target_benchmark": _format_target_benchmark(key, active_profile),
                "cited_source": BENCHMARK_CITATIONS.get(key, ""),
            }
        )
    return rows


# =============================================================================
# Pure-Python First-Principles Electrochemistry Back-Calculations
# =============================================================================


def _is_valid_number(value: Optional[float]) -> bool:
    return value is not None and not isinstance(value, bool) and math.isfinite(float(value))


def is_fluorinated_electrolyte(electrolyte_system: Optional[str]) -> bool:
    """
    Detect whether an electrolyte description indicates a bulk fluorinated solvent
    or LHCE system (~1.4 g/mL), excluding routine carbonate base solvents (EC/DMC,
    EC/EMC, EC/DEC) containing minor FEC additive (~1.2 g/mL).
    """
    if not electrolyte_system:
        return False
    text = electrolyte_system.strip()
    if not text:
        return False
    if _BULK_FLUORINATED_ELECTROLYTE_RE.search(text):
        return True
    if _FEC_SOLVENT_RE.search(text):
        if _CARBONATE_BASE_SOLVENT_RE.search(text):
            return False
        if _MINOR_FEC_ADDITIVE_RE.search(text):
            return False
        return True
    return False


def resolve_electrolyte_density(
    metrics: ExtractedExperimentalMetrics,
    profile: BenchmarkThresholdProfile,
) -> Tuple[float, str]:
    """
    Resolve electrolyte density (g/mL) for µL/mAh -> g/Ah conversion with explicit provenance note.

    Priority:
    1. Explicitly reported `metrics.electrolyte_density_g_mL`
    2. User-edited `profile.default_electrolyte_density_g_mL` (when modified from 1.2 g/mL default)
    3. Fluorinated solvent/LHCE heuristic default (1.4 g/mL)
    4. Standard carbonate default (1.2 g/mL)
    """
    if _is_valid_number(metrics.electrolyte_density_g_mL) and float(metrics.electrolyte_density_g_mL) > 0.0:
        rho = float(metrics.electrolyte_density_g_mL)
        return rho, f"reported electrolyte density ({rho:g} g/mL)"

    if not math.isclose(
        profile.default_electrolyte_density_g_mL,
        CARBONATE_ELECTROLYTE_DENSITY_G_ML,
        rel_tol=1e-9,
        abs_tol=1e-9,
    ):
        rho = float(profile.default_electrolyte_density_g_mL)
        return rho, f"custom profile density ({rho:g} g/mL)"

    if is_fluorinated_electrolyte(metrics.electrolyte_system):
        return (
            FLUORINATED_ELECTROLYTE_DENSITY_G_ML,
            f"fluorinated electrolyte default ({FLUORINATED_ELECTROLYTE_DENSITY_G_ML:g} g/mL)",
        )

    return (
        CARBONATE_ELECTROLYTE_DENSITY_G_ML,
        f"carbonate electrolyte default ({CARBONATE_ELECTROLYTE_DENSITY_G_ML:g} g/mL)",
    )


def calculate_implied_np_ratio(
    li_foil_thickness_um: Optional[float],
    areal_loading_mAh_cm2: Optional[float],
    *,
    anode_free: bool = False,
) -> Optional[DerivedCalculation]:
    """
    First-principles implied N/P ratio back-calculation:

        N/P = (Li thickness [µm] × 0.206 mAh/cm²·µm) / cathode areal loading [mAh/cm²]

    Requires `li_foil_thickness_um > 0` unless `anode_free=True` (0 µm excess Li).
    Returns None if inputs are missing or physically invalid.
    """
    if not (_is_valid_number(li_foil_thickness_um) and _is_valid_number(areal_loading_mAh_cm2)):
        return None

    li_um = float(li_foil_thickness_um)
    loading = float(areal_loading_mAh_cm2)
    if li_um < 0.0 or (li_um == 0.0 and not anode_free) or loading <= 0.0:
        return None

    li_areal_cap = li_um * LI_AREAL_CAPACITY_MAH_PER_CM2_PER_UM
    np_ratio = li_areal_cap / loading
    value_rounded = round(np_ratio, 4)

    return DerivedCalculation(
        metric_key="np_ratio",
        value=value_rounded,
        unit="ratio",
        formula_display=(
            f"N/P = ({li_um:g} µm × {LI_AREAL_CAPACITY_MAH_PER_CM2_PER_UM:g} mAh/cm²·µm) / "
            f"{loading:g} mAh/cm² = {np_ratio:.2f}"
        ),
        inputs_used={
            "li_foil_thickness_um": li_um,
            "areal_loading_mAh_cm2": loading,
            "li_areal_capacity_mAh_cm2": round(li_areal_cap, 4),
            "li_areal_capacity_factor_mAh_cm2_um": LI_AREAL_CAPACITY_MAH_PER_CM2_PER_UM,
        },
        assumptions=(
            "Assumes dense Li metal foil (3861 mAh/g × 0.534 g/cm³ ≈ 0.206 mAh cm⁻² µm⁻¹)."
        ),
        provenance=ValueProvenance.DERIVED_FIRST_PRINCIPLES,
    )


def calculate_implied_ec_ratio(
    electrolyte_volume_uL: Optional[float],
    electrode_diameter_mm: Optional[float],
    areal_loading_mAh_cm2: Optional[float],
    *,
    density_g_mL: float = CARBONATE_ELECTROLYTE_DENSITY_G_ML,
    density_note: Optional[str] = None,
) -> Optional[DerivedCalculation]:
    """
    First-principles implied E/C ratio back-calculation from coin/lab cell geometry:

        A_cm2 = π × (d_mm / 20)²
        E/C [µL/mAh] = V_µL / (A_cm2 × Q_areal [mAh/cm²])
        E/C [g/Ah]   = E/C [µL/mAh] × ρ [g/mL]

    Returns None if inputs are missing or physically invalid.
    """
    if not (
        _is_valid_number(electrolyte_volume_uL)
        and _is_valid_number(electrode_diameter_mm)
        and _is_valid_number(areal_loading_mAh_cm2)
        and _is_valid_number(density_g_mL)
    ):
        return None

    vol_uL = float(electrolyte_volume_uL)
    diam_mm = float(electrode_diameter_mm)
    loading = float(areal_loading_mAh_cm2)
    rho = float(density_g_mL)
    if vol_uL <= 0.0 or diam_mm <= 0.0 or loading <= 0.0 or rho <= 0.0:
        return None

    radius_cm = diam_mm / 20.0
    area_cm2 = math.pi * (radius_cm ** 2)
    cathode_cap_mAh = area_cm2 * loading
    ec_uL_mAh = vol_uL / cathode_cap_mAh
    ec_g_Ah = ec_uL_mAh * rho
    note = density_note or f"electrolyte density {rho:g} g/mL"

    return DerivedCalculation(
        metric_key="ec_ratio",
        value=round(ec_g_Ah, 4),
        unit="g/Ah",
        formula_display=(
            f"E/C = [{vol_uL:g} µL / (π × ({diam_mm:g}/20)² × {loading:g} mAh/cm²)] × "
            f"{rho:g} g/mL = {ec_uL_mAh:.2f} µL/mAh → {ec_g_Ah:.2f} g/Ah"
        ),
        inputs_used={
            "electrolyte_volume_uL": vol_uL,
            "electrode_diameter_mm": diam_mm,
            "electrode_area_cm2": round(area_cm2, 4),
            "areal_loading_mAh_cm2": loading,
            "cell_capacity_mAh_derived": round(cathode_cap_mAh, 4),
            "ec_ratio_uL_mAh": round(ec_uL_mAh, 4),
            "electrolyte_density_g_mL": rho,
        },
        assumptions=f"Circular single-sided cathode disc; converted using {note}.",
        provenance=ValueProvenance.DERIVED_FIRST_PRINCIPLES,
    )


def calculate_implied_ec_ratio_from_capacity(
    electrolyte_volume_uL: Optional[float],
    cell_capacity_mAh: Optional[float],
    *,
    density_g_mL: float = CARBONATE_ELECTROLYTE_DENSITY_G_ML,
    density_note: Optional[str] = None,
) -> Optional[DerivedCalculation]:
    """
    Secondary first-principles E/C back-calculation when total cell capacity (mAh)
    and injected electrolyte volume (µL) are reported without circular disc diameter:

        E/C [µL/mAh] = V_µL / C_mAh
        E/C [g/Ah]   = E/C [µL/mAh] × ρ [g/mL]
    """
    if not (
        _is_valid_number(electrolyte_volume_uL)
        and _is_valid_number(cell_capacity_mAh)
        and _is_valid_number(density_g_mL)
    ):
        return None

    vol_uL = float(electrolyte_volume_uL)
    cap_mAh = float(cell_capacity_mAh)
    rho = float(density_g_mL)
    if vol_uL <= 0.0 or cap_mAh <= 0.0 or rho <= 0.0:
        return None

    ec_uL_mAh = vol_uL / cap_mAh
    ec_g_Ah = ec_uL_mAh * rho
    note = density_note or f"electrolyte density {rho:g} g/mL"

    return DerivedCalculation(
        metric_key="ec_ratio",
        value=round(ec_g_Ah, 4),
        unit="g/Ah",
        formula_display=(
            f"E/C = ({vol_uL:g} µL / {cap_mAh:g} mAh) × {rho:g} g/mL = "
            f"{ec_uL_mAh:.2f} µL/mAh → {ec_g_Ah:.2f} g/Ah"
        ),
        inputs_used={
            "electrolyte_volume_uL": vol_uL,
            "cell_capacity_mAh": cap_mAh,
            "ec_ratio_uL_mAh": round(ec_uL_mAh, 4),
            "electrolyte_density_g_mL": rho,
        },
        assumptions=f"Derived from total cell capacity; converted using {note}.",
        provenance=ValueProvenance.DERIVED_FIRST_PRINCIPLES,
    )


def convert_ec_uL_mAh_to_g_Ah(
    ec_ratio_uL_mAh: Optional[float],
    *,
    density_g_mL: float = CARBONATE_ELECTROLYTE_DENSITY_G_ML,
    density_note: Optional[str] = None,
) -> Optional[DerivedCalculation]:
    """Convert reported volumetric E/C (µL/mAh = mL/Ah) to gravimetric E/C (g/Ah)."""
    if not (_is_valid_number(ec_ratio_uL_mAh) and _is_valid_number(density_g_mL)):
        return None

    ec_uL = float(ec_ratio_uL_mAh)
    rho = float(density_g_mL)
    if ec_uL < 0.0 or rho <= 0.0:
        return None

    ec_g_Ah = ec_uL * rho
    note = density_note or f"electrolyte density {rho:g} g/mL"

    return DerivedCalculation(
        metric_key="ec_ratio",
        value=round(ec_g_Ah, 4),
        unit="g/Ah",
        formula_display=f"E/C = {ec_uL:g} µL/mAh × {rho:g} g/mL = {ec_g_Ah:.2f} g/Ah",
        inputs_used={
            "reported_ec_ratio_uL_mAh": ec_uL,
            "electrolyte_density_g_mL": rho,
        },
        assumptions=f"Volumetric-to-gravimetric E/C conversion using {note}.",
        provenance=ValueProvenance.DERIVED_FIRST_PRINCIPLES,
    )


# =============================================================================
# Verbatim Quote Lookup & Per-Metric Deterministic Evaluators
# =============================================================================


def _find_evidence_quote(
    metrics: ExtractedExperimentalMetrics,
    field_names: Sequence[str],
) -> Optional[str]:
    """Return verbatim quote(s) matching the prioritized `field_names`, if present."""
    if not metrics.evidence_quotes:
        return None

    by_field: Dict[str, List[str]] = {}
    for ev in metrics.evidence_quotes:
        key = ev.field_name.strip().lower()
        by_field.setdefault(key, []).append(ev.quote)

    collected: List[str] = []
    seen: set[str] = set()
    for fname in field_names:
        for quote in by_field.get(fname.lower(), ()):
            if quote not in seen:
                seen.add(quote)
                collected.append(quote)
    return " | ".join(collected) if collected else None


def _classify_lower_is_better(
    value: float,
    practical_max: float,
    borderline_max: float,
) -> AuditStatus:
    if value <= practical_max:
        return AuditStatus.PRACTICAL
    if value <= borderline_max:
        return AuditStatus.BORDERLINE
    return AuditStatus.LAB_GAP


def _classify_higher_is_better(
    value: float,
    practical_min: float,
    borderline_min: float,
) -> AuditStatus:
    if value >= practical_min:
        return AuditStatus.PRACTICAL
    if value >= borderline_min:
        return AuditStatus.BORDERLINE
    return AuditStatus.LAB_GAP


def _audit_areal_loading(
    metrics: ExtractedExperimentalMetrics,
    profile: BenchmarkThresholdProfile,
) -> MetricAuditItem:
    key = "areal_loading"
    target = _format_target_benchmark(key, profile)
    citation = BENCHMARK_CITATIONS[key]
    quote = _find_evidence_quote(metrics, _EVIDENCE_FIELD_MAP[key])

    if metrics.areal_loading_mAh_cm2 is None:
        rationale = "Cathode areal capacity loading (mAh/cm²) was not reported in the full text."
        if metrics.cathode_active_mass_loading_mg_cm2 is not None:
            rationale += (
                f" Active mass loading ({metrics.cathode_active_mass_loading_mg_cm2:g} mg/cm²) "
                "was reported, but areal capacity (mAh/cm²) was omitted and is not fabricated."
            )
        return MetricAuditItem(
            metric_key=key,
            metric_label=METRIC_LABELS[key],
            status=AuditStatus.OMITTED,
            provenance=ValueProvenance.OMITTED,
            value_numeric=None,
            value_display="Omitted in Full Text",
            unit="mAh/cm²",
            target_benchmark=target,
            cited_source=citation,
            rationale=rationale,
            verbatim_quote=quote,
        )

    val = float(metrics.areal_loading_mAh_cm2)
    status = _classify_higher_is_better(
        val,
        profile.areal_loading_practical_min,
        profile.areal_loading_borderline_min,
    )
    if status == AuditStatus.PRACTICAL:
        rationale = f"Meets practical areal loading benchmark (≥ {profile.areal_loading_practical_min:g} mAh/cm²)."
    elif status == AuditStatus.BORDERLINE:
        rationale = (
            f"Borderline areal loading ({val:.2f} mAh/cm²): below {profile.areal_loading_practical_min:g} mAh/cm² "
            "commercial target but above lab-gap cutoff."
        )
    else:
        rationale = (
            f"Confirmed lab-to-commercial gap: ultra-thin cathode ({val:.2f} mAh/cm² < "
            f"{profile.areal_loading_borderline_min:g} mAh/cm²) masks polarization and Li plating stress."
        )

    return MetricAuditItem(
        metric_key=key,
        metric_label=METRIC_LABELS[key],
        status=status,
        provenance=ValueProvenance.DIRECTLY_REPORTED,
        value_numeric=round(val, 4),
        value_display=f"{val:.2f} mAh/cm²",
        unit="mAh/cm²",
        target_benchmark=target,
        cited_source=citation,
        rationale=rationale,
        verbatim_quote=quote,
    )


def _audit_np_ratio(
    metrics: ExtractedExperimentalMetrics,
    profile: BenchmarkThresholdProfile,
    implied_np: Optional[DerivedCalculation],
) -> MetricAuditItem:
    key = "np_ratio"
    target = _format_target_benchmark(key, profile)
    citation = BENCHMARK_CITATIONS[key]
    quote = _find_evidence_quote(metrics, _EVIDENCE_FIELD_MAP[key])

    # Priority 1: Directly reported N/P ratio
    if metrics.reported_np_ratio is not None:
        val = float(metrics.reported_np_ratio)
        status = _classify_lower_is_better(
            val,
            profile.np_ratio_practical_max,
            profile.np_ratio_borderline_max,
        )
        if status == AuditStatus.PRACTICAL:
            rationale = f"Directly reported N/P = {val:.2f} meets practical Li-excess target (≤ {profile.np_ratio_practical_max:g})."
        elif status == AuditStatus.BORDERLINE:
            rationale = (
                f"Directly reported N/P = {val:.2f} is borderline "
                f"({profile.np_ratio_practical_max:g}–{profile.np_ratio_borderline_max:g})."
            )
        else:
            rationale = (
                f"Confirmed lab-to-commercial gap: excessive Li reservoir (N/P = {val:.2f} > "
                f"{profile.np_ratio_borderline_max:g}) inflates apparent cycle life."
            )

        # Cross-check against first-principles Li-foil derivation if both exist
        if implied_np is not None and val > 0.0:
            rel_diff = abs(implied_np.value - val) / max(val, 1e-6)
            if rel_diff > CROSS_CHECK_DISCREPANCY_REL_TOL:
                rationale += (
                    f" Cross-check discrepancy: reported Li foil thickness & areal loading imply "
                    f"N/P ≈ {implied_np.value:.2f} ({implied_np.formula_display})."
                )

        return MetricAuditItem(
            metric_key=key,
            metric_label=METRIC_LABELS[key],
            status=status,
            provenance=ValueProvenance.DIRECTLY_REPORTED,
            value_numeric=round(val, 4),
            value_display=f"{val:.2f}",
            unit="ratio",
            target_benchmark=target,
            cited_source=citation,
            rationale=rationale,
            verbatim_quote=quote,
            derived_calculation=implied_np,
        )

    # Priority 2: Explicitly anode-free architecture (0x Li excess)
    if metrics.anode_free:
        rationale = "Anode-free cell architecture eliminates excess Li metal inventory (meets practical target)."
        cross_check_calc: Optional[DerivedCalculation] = None
        if metrics.li_foil_thickness_um is not None and float(metrics.li_foil_thickness_um) > 0.0:
            li_um = float(metrics.li_foil_thickness_um)
            note = (
                f" Cross-check note: a {li_um:g} µm Li foil thickness was also extracted "
                "(likely from a control, half, or symmetric cell)"
            )
            if implied_np is not None:
                note += f", which would imply N/P ≈ {implied_np.value:.2f} if paired with the full-cell cathode."
                cross_check_calc = implied_np
            else:
                note += "; verify that the primary full cell is truly anode-free."
            rationale += note
        return MetricAuditItem(
            metric_key=key,
            metric_label=METRIC_LABELS[key],
            status=AuditStatus.PRACTICAL,
            provenance=ValueProvenance.DIRECTLY_REPORTED,
            value_numeric=0.0,
            value_display="Anode-free (N/P = 0)",
            unit="ratio",
            target_benchmark=target,
            cited_source=citation,
            rationale=rationale,
            verbatim_quote=quote,
            derived_calculation=cross_check_calc,
        )

    # Priority 3: First-principles back-calculated N/P from Li foil thickness + areal loading
    if implied_np is not None:
        val = implied_np.value
        status = _classify_lower_is_better(
            val,
            profile.np_ratio_practical_max,
            profile.np_ratio_borderline_max,
        )
        if status == AuditStatus.PRACTICAL:
            rationale = (
                f"Implied N/P = {val:.2f} derived from Li thickness & areal loading meets practical target "
                f"(≤ {profile.np_ratio_practical_max:g})."
            )
        elif status == AuditStatus.BORDERLINE:
            rationale = (
                f"Implied N/P = {val:.2f} derived from Li thickness & areal loading is borderline "
                f"({profile.np_ratio_practical_max:g}–{profile.np_ratio_borderline_max:g})."
            )
        else:
            rationale = (
                f"Confirmed lab-to-commercial gap: implied N/P = {val:.2f} (> {profile.np_ratio_borderline_max:g}) "
                "derived from thick Li foil vs. cathode areal loading masks active Li depletion."
            )
        return MetricAuditItem(
            metric_key=key,
            metric_label=METRIC_LABELS[key],
            status=status,
            provenance=ValueProvenance.DERIVED_FIRST_PRINCIPLES,
            value_numeric=val,
            value_display=f"{val:.2f} (Derived (First-Principles))",
            unit="ratio",
            target_benchmark=target,
            cited_source=citation,
            rationale=rationale,
            verbatim_quote=quote,
            derived_calculation=implied_np,
        )

    # Priority 4: Directly reported Li foil thickness when cathode areal loading is omitted
    if metrics.li_foil_thickness_um is not None and float(metrics.li_foil_thickness_um) > 0.0:
        li_um = float(metrics.li_foil_thickness_um)
        status = _classify_lower_is_better(
            li_um,
            profile.li_thickness_practical_max_um,
            profile.li_thickness_borderline_max_um,
        )
        if status == AuditStatus.PRACTICAL:
            rationale = (
                f"Li foil thickness ({li_um:g} µm ≤ {profile.li_thickness_practical_max_um:g} µm) "
                "meets thin-Li benchmark (cathode areal loading omitted, so exact N/P could not be derived)."
            )
        elif status == AuditStatus.BORDERLINE:
            rationale = (
                f"Li foil thickness ({li_um:g} µm) is borderline "
                f"({profile.li_thickness_practical_max_um:g}–{profile.li_thickness_borderline_max_um:g} µm)."
            )
        else:
            rationale = (
                f"Confirmed lab-to-commercial gap: thick Li foil ({li_um:g} µm > "
                f"{profile.li_thickness_borderline_max_um:g} µm) provides excessive Li reservoir."
            )
        return MetricAuditItem(
            metric_key=key,
            metric_label=METRIC_LABELS[key],
            status=status,
            provenance=ValueProvenance.DIRECTLY_REPORTED,
            value_numeric=round(li_um, 4),
            value_display=f"Li {li_um:g} µm",
            unit="µm",
            target_benchmark=target,
            cited_source=citation,
            rationale=rationale,
            verbatim_quote=quote,
        )

    # Priority 5: Omitted
    return MetricAuditItem(
        metric_key=key,
        metric_label=METRIC_LABELS[key],
        status=AuditStatus.OMITTED,
        provenance=ValueProvenance.OMITTED,
        value_numeric=None,
        value_display="Omitted in Full Text",
        unit="ratio",
        target_benchmark=target,
        cited_source=citation,
        rationale="Neither N/P ratio nor Li foil thickness was reported in the full text.",
        verbatim_quote=quote,
    )


def _audit_ec_ratio(
    metrics: ExtractedExperimentalMetrics,
    profile: BenchmarkThresholdProfile,
    converted_ec: Optional[DerivedCalculation],
    implied_ec: Optional[DerivedCalculation],
) -> MetricAuditItem:
    key = "ec_ratio"
    target = _format_target_benchmark(key, profile)
    citation = BENCHMARK_CITATIONS[key]
    quote = _find_evidence_quote(metrics, _EVIDENCE_FIELD_MAP[key])

    # Priority 1: Directly reported gravimetric E/C (g/Ah)
    if metrics.reported_ec_ratio_g_Ah is not None:
        val = float(metrics.reported_ec_ratio_g_Ah)
        status = _classify_lower_is_better(
            val,
            profile.ec_ratio_practical_max_g_Ah,
            profile.ec_ratio_borderline_max_g_Ah,
        )
        if status == AuditStatus.PRACTICAL:
            rationale = f"Directly reported E/C = {val:.2f} g/Ah meets lean-electrolyte target (≤ {profile.ec_ratio_practical_max_g_Ah:g} g/Ah)."
        elif status == AuditStatus.BORDERLINE:
            rationale = (
                f"Directly reported E/C = {val:.2f} g/Ah is borderline "
                f"({profile.ec_ratio_practical_max_g_Ah:g}–{profile.ec_ratio_borderline_max_g_Ah:g} g/Ah)."
            )
        else:
            rationale = (
                f"Confirmed lab-to-commercial gap: flooded electrolyte (E/C = {val:.2f} g/Ah > "
                f"{profile.ec_ratio_borderline_max_g_Ah:g} g/Ah) masks electrolyte dry-out."
            )
        if implied_ec is not None and val > 0.0:
            rel_diff = abs(implied_ec.value - val) / max(val, 1e-6)
            if rel_diff > CROSS_CHECK_DISCREPANCY_REL_TOL:
                rationale += (
                    f" Cross-check discrepancy: reported electrolyte volume & cell geometry imply "
                    f"E/C ≈ {implied_ec.value:.2f} g/Ah."
                )
        return MetricAuditItem(
            metric_key=key,
            metric_label=METRIC_LABELS[key],
            status=status,
            provenance=ValueProvenance.DIRECTLY_REPORTED,
            value_numeric=round(val, 4),
            value_display=f"{val:.2f} g/Ah",
            unit="g/Ah",
            target_benchmark=target,
            cited_source=citation,
            rationale=rationale,
            verbatim_quote=quote,
            derived_calculation=implied_ec,
        )

    # Priority 2: Directly reported volumetric E/C (µL/mAh) converted to g/Ah via density
    if converted_ec is not None:
        val = converted_ec.value
        status = _classify_lower_is_better(
            val,
            profile.ec_ratio_practical_max_g_Ah,
            profile.ec_ratio_borderline_max_g_Ah,
        )
        raw_ul = float(metrics.reported_ec_ratio_uL_mAh)  # type: ignore[arg-type]
        if status == AuditStatus.PRACTICAL:
            rationale = (
                f"Converted from {raw_ul:g} µL/mAh to {val:.2f} g/Ah; meets lean-electrolyte target "
                f"(≤ {profile.ec_ratio_practical_max_g_Ah:g} g/Ah)."
            )
        elif status == AuditStatus.BORDERLINE:
            rationale = (
                f"Converted from {raw_ul:g} µL/mAh to {val:.2f} g/Ah; borderline lean-electrolyte regime "
                f"({profile.ec_ratio_practical_max_g_Ah:g}–{profile.ec_ratio_borderline_max_g_Ah:g} g/Ah)."
            )
        else:
            rationale = (
                f"Confirmed lab-to-commercial gap: {raw_ul:g} µL/mAh converts to {val:.2f} g/Ah "
                f"(> {profile.ec_ratio_borderline_max_g_Ah:g} g/Ah flooded regime)."
            )
        if implied_ec is not None and (
            (val > 0.0 and abs(implied_ec.value - val) / max(val, 1e-6) > CROSS_CHECK_DISCREPANCY_REL_TOL)
            or (val == 0.0 and implied_ec.value > 0.0)
        ):
            rationale += (
                f" Cross-check discrepancy: reported electrolyte volume & cell geometry/capacity imply "
                f"E/C ≈ {implied_ec.value:.2f} g/Ah ({implied_ec.formula_display})."
            )
        return MetricAuditItem(
            metric_key=key,
            metric_label=METRIC_LABELS[key],
            status=status,
            provenance=ValueProvenance.DERIVED_FIRST_PRINCIPLES,
            value_numeric=val,
            value_display=f"{val:.2f} g/Ah ({raw_ul:g} µL/mAh; Derived (First-Principles))",
            unit="g/Ah",
            target_benchmark=target,
            cited_source=citation,
            rationale=rationale,
            verbatim_quote=quote,
            derived_calculation=converted_ec,
        )

    # Priority 3: First-principles implied E/C from electrolyte volume + geometry/capacity
    if implied_ec is not None:
        val = implied_ec.value
        status = _classify_lower_is_better(
            val,
            profile.ec_ratio_practical_max_g_Ah,
            profile.ec_ratio_borderline_max_g_Ah,
        )
        if status == AuditStatus.PRACTICAL:
            rationale = (
                f"Implied E/C = {val:.2f} g/Ah derived from electrolyte volume & cell capacity meets "
                f"lean-electrolyte target (≤ {profile.ec_ratio_practical_max_g_Ah:g} g/Ah)."
            )
        elif status == AuditStatus.BORDERLINE:
            rationale = (
                f"Implied E/C = {val:.2f} g/Ah derived from electrolyte volume & cell capacity is borderline "
                f"({profile.ec_ratio_practical_max_g_Ah:g}–{profile.ec_ratio_borderline_max_g_Ah:g} g/Ah)."
            )
        else:
            rationale = (
                f"Confirmed lab-to-commercial gap: implied flooded electrolyte E/C = {val:.2f} g/Ah "
                f"(> {profile.ec_ratio_borderline_max_g_Ah:g} g/Ah) masks solvent depletion in practical cells."
            )
        return MetricAuditItem(
            metric_key=key,
            metric_label=METRIC_LABELS[key],
            status=status,
            provenance=ValueProvenance.DERIVED_FIRST_PRINCIPLES,
            value_numeric=val,
            value_display=f"{val:.2f} g/Ah (Derived (First-Principles))",
            unit="g/Ah",
            target_benchmark=target,
            cited_source=citation,
            rationale=rationale,
            verbatim_quote=quote,
            derived_calculation=implied_ec,
        )

    # Priority 4: Omitted
    rationale = "E/C ratio was omitted in the full text and insufficient volume/geometry inputs exist to derive it."
    if metrics.electrolyte_volume_uL is not None:
        rationale = (
            f"Electrolyte volume ({metrics.electrolyte_volume_uL:g} µL) was reported, but electrode "
            "diameter + areal loading (or total cell capacity) were omitted, preventing E/C derivation."
        )
    return MetricAuditItem(
        metric_key=key,
        metric_label=METRIC_LABELS[key],
        status=AuditStatus.OMITTED,
        provenance=ValueProvenance.OMITTED,
        value_numeric=None,
        value_display="Omitted in Full Text",
        unit="g/Ah",
        target_benchmark=target,
        cited_source=citation,
        rationale=rationale,
        verbatim_quote=quote,
    )


def _audit_liquid_plasticizer(
    metrics: ExtractedExperimentalMetrics,
    profile: BenchmarkThresholdProfile,
) -> MetricAuditItem:
    key = "liquid_plasticizer"
    target = _format_target_benchmark(key, profile)
    citation = BENCHMARK_CITATIONS[key]
    quote = _find_evidence_quote(metrics, _EVIDENCE_FIELD_MAP[key])

    if metrics.liquid_plasticizer_wt_pct is None:
        return MetricAuditItem(
            metric_key=key,
            metric_label=METRIC_LABELS[key],
            status=AuditStatus.OMITTED,
            provenance=ValueProvenance.OMITTED,
            value_numeric=None,
            value_display="Omitted in Full Text",
            unit="wt%",
            target_benchmark=target,
            cited_source=citation,
            rationale="Liquid plasticizer fraction (wt%) was not reported in the full text.",
            verbatim_quote=quote,
        )

    val = float(metrics.liquid_plasticizer_wt_pct)
    status = _classify_lower_is_better(
        val,
        profile.plasticizer_practical_max_wt_pct,
        profile.plasticizer_borderline_max_wt_pct,
    )
    if status == AuditStatus.PRACTICAL:
        rationale = f"Low liquid plasticizer content ({val:g} wt% ≤ {profile.plasticizer_practical_max_wt_pct:g} wt%) aligns with true semi-solid/gel-polymer QSE benchmarks."
    elif status == AuditStatus.BORDERLINE:
        rationale = (
            f"Moderate liquid plasticizer fraction ({val:g} wt%): verify thermal leakage and "
            "nail-penetration safety margin."
        )
    else:
        rationale = (
            f"Confirmed lab-to-commercial gap: high liquid plasticizer content ({val:g} wt% > "
            f"{profile.plasticizer_borderline_max_wt_pct:g} wt%) behaves closer to a swollen liquid electrolyte."
        )

    return MetricAuditItem(
        metric_key=key,
        metric_label=METRIC_LABELS[key],
        status=status,
        provenance=ValueProvenance.DIRECTLY_REPORTED,
        value_numeric=round(val, 4),
        value_display=f"{val:g} wt%",
        unit="wt%",
        target_benchmark=target,
        cited_source=citation,
        rationale=rationale,
        verbatim_quote=quote,
    )


def _audit_stack_pressure(
    metrics: ExtractedExperimentalMetrics,
    profile: BenchmarkThresholdProfile,
) -> MetricAuditItem:
    key = "stack_pressure"
    target = _format_target_benchmark(key, profile)
    citation = BENCHMARK_CITATIONS[key]
    quote = _find_evidence_quote(metrics, _EVIDENCE_FIELD_MAP[key])

    if metrics.stack_pressure_MPa is None:
        return MetricAuditItem(
            metric_key=key,
            metric_label=METRIC_LABELS[key],
            status=AuditStatus.OMITTED,
            provenance=ValueProvenance.OMITTED,
            value_numeric=None,
            value_display="Omitted in Full Text",
            unit="MPa",
            target_benchmark=target,
            cited_source=citation,
            rationale="External stack pressure (MPa) during SSB cycling was not reported in the full text.",
            verbatim_quote=quote,
        )

    val = float(metrics.stack_pressure_MPa)
    status = _classify_lower_is_better(
        val,
        profile.stack_pressure_practical_max_MPa,
        profile.stack_pressure_borderline_max_MPa,
    )
    if status == AuditStatus.PRACTICAL:
        rationale = f"Low stack pressure ({val:g} MPa ≤ {profile.stack_pressure_practical_max_MPa:g} MPa) is compatible with practical EV pack fixtures."
    elif status == AuditStatus.BORDERLINE:
        rationale = (
            f"Intermediate stack pressure ({val:g} MPa): requires heavy module clamping hardware "
            f"(target ≤ {profile.stack_pressure_practical_max_MPa:g} MPa)."
        )
    else:
        rationale = (
            f"Confirmed lab-to-commercial gap: high external stack pressure ({val:g} MPa > "
            f"{profile.stack_pressure_borderline_max_MPa:g} MPa) is impractical for commercial pouch packs."
        )

    return MetricAuditItem(
        metric_key=key,
        metric_label=METRIC_LABELS[key],
        status=status,
        provenance=ValueProvenance.DIRECTLY_REPORTED,
        value_numeric=round(val, 4),
        value_display=f"{val:g} MPa",
        unit="MPa",
        target_benchmark=target,
        cited_source=citation,
        rationale=rationale,
        verbatim_quote=quote,
    )


def _audit_separator_thickness(
    metrics: ExtractedExperimentalMetrics,
    profile: BenchmarkThresholdProfile,
) -> MetricAuditItem:
    key = "separator_thickness"
    target = _format_target_benchmark(key, profile)
    citation = BENCHMARK_CITATIONS[key]
    quote = _find_evidence_quote(metrics, _EVIDENCE_FIELD_MAP[key])

    if metrics.electrolyte_separator_thickness_um is None:
        return MetricAuditItem(
            metric_key=key,
            metric_label=METRIC_LABELS[key],
            status=AuditStatus.OMITTED,
            provenance=ValueProvenance.OMITTED,
            value_numeric=None,
            value_display="Omitted in Full Text",
            unit="µm",
            target_benchmark=target,
            cited_source=citation,
            rationale="Electrolyte / separator layer thickness (µm) was not reported in the full text.",
            verbatim_quote=quote,
        )

    val = float(metrics.electrolyte_separator_thickness_um)
    status = _classify_lower_is_better(
        val,
        profile.separator_thickness_practical_max_um,
        profile.separator_thickness_borderline_max_um,
    )
    if status == AuditStatus.PRACTICAL:
        rationale = f"Thin electrolyte/separator layer ({val:g} µm ≤ {profile.separator_thickness_practical_max_um:g} µm) supports high cell-level energy density."
    elif status == AuditStatus.BORDERLINE:
        rationale = (
            f"Borderline electrolyte thickness ({val:g} µm): adds inactive mass/volume penalty "
            f"(target ≤ {profile.separator_thickness_practical_max_um:g} µm)."
        )
    else:
        rationale = (
            f"Confirmed lab-to-commercial gap: thick lab pellet/membrane ({val:g} µm > "
            f"{profile.separator_thickness_borderline_max_um:g} µm) severely penalizes cell Wh/kg and Wh/L."
        )

    return MetricAuditItem(
        metric_key=key,
        metric_label=METRIC_LABELS[key],
        status=status,
        provenance=ValueProvenance.DIRECTLY_REPORTED,
        value_numeric=round(val, 4),
        value_display=f"{val:g} µm",
        unit="µm",
        target_benchmark=target,
        cited_source=citation,
        rationale=rationale,
        verbatim_quote=quote,
    )


def _audit_operating_temp(
    metrics: ExtractedExperimentalMetrics,
    profile: BenchmarkThresholdProfile,
) -> MetricAuditItem:
    key = "operating_temp"
    target = _format_target_benchmark(key, profile)
    citation = BENCHMARK_CITATIONS[key]
    quote = _find_evidence_quote(metrics, _EVIDENCE_FIELD_MAP[key])

    op_temp = metrics.operating_temp_C
    cold_temp = metrics.cold_test_temp_C

    if op_temp is None and cold_temp is None:
        return MetricAuditItem(
            metric_key=key,
            metric_label=METRIC_LABELS[key],
            status=AuditStatus.OMITTED,
            provenance=ValueProvenance.OMITTED,
            value_numeric=None,
            value_display="Omitted in Full Text",
            unit="°C",
            target_benchmark=target,
            cited_source=citation,
            rationale="Electrochemical operating temperature (°C) was not reported in the full text.",
            verbatim_quote=quote,
        )

    if op_temp is None and cold_temp is not None:
        val = float(cold_temp)
        if val <= profile.operating_temp_practical_max_C:
            status = AuditStatus.PRACTICAL
        elif (
            val >= profile.operating_temp_elevated_gap_min_C
            or val > profile.operating_temp_borderline_max_C
        ):
            status = AuditStatus.LAB_GAP
        else:
            status = AuditStatus.BORDERLINE
        if val <= 0.0:
            rationale = (
                f"Demonstrates sub-zero cold operation at {val:g} °C "
                f"(meets practical target ≤ {profile.operating_temp_practical_max_C:g} °C)."
            )
        else:
            rationale = f"Tested at {val:g} °C."
        return MetricAuditItem(
            metric_key=key,
            metric_label=METRIC_LABELS[key],
            status=status,
            provenance=ValueProvenance.DIRECTLY_REPORTED,
            value_numeric=round(val, 4),
            value_display=f"{val:g} °C (cold demo)" if val <= -20.0 else f"{val:g} °C",
            unit="°C",
            target_benchmark=target,
            cited_source=citation,
            rationale=rationale,
            verbatim_quote=quote,
        )

    val = float(op_temp)  # type: ignore[arg-type]
    has_subzero_demo = cold_temp is not None and float(cold_temp) <= -20.0

    if val <= profile.operating_temp_practical_max_C:
        status = AuditStatus.PRACTICAL
        if val <= 0.0:
            if cold_temp is not None and float(cold_temp) < val:
                display = f"{val:g} °C (cold demo: {float(cold_temp):g} °C)"
                rationale = (
                    f"Demonstrates sub-zero cold operation at {val:g} °C "
                    f"(tested down to {float(cold_temp):g} °C; meets practical target "
                    f"≤ {profile.operating_temp_practical_max_C:g} °C)."
                )
            else:
                display = f"{val:g} °C (sub-zero)"
                rationale = (
                    f"Demonstrates sub-zero cold operation at {val:g} °C "
                    f"(meets practical target ≤ {profile.operating_temp_practical_max_C:g} °C)."
                )
        elif has_subzero_demo:
            display = f"{val:g} °C (cold demo: {float(cold_temp):g} °C)"
            rationale = (
                f"Operates at ambient temperature ({val:g} °C) with demonstrated sub-zero capability "
                f"down to {float(cold_temp):g} °C."
            )
        else:
            display = f"{val:g} °C"
            rationale = (
                f"Operates at room/ambient temperature ({val:g} °C ≤ {profile.operating_temp_practical_max_C:g} °C)."
            )
    elif has_subzero_demo:
        # Monotonic wide-temperature rule across all val > operating_temp_practical_max_C
        status = AuditStatus.PRACTICAL
        display = f"{float(cold_temp):g} to {val:g} °C (wide-temp)"
        rationale = (
            f"Wide-temperature demonstration spanning {float(cold_temp):g} °C to {val:g} °C "
            "(not restricted to elevated-temperature-only operation)."
        )
    elif (
        val >= profile.operating_temp_elevated_gap_min_C
        or val > profile.operating_temp_borderline_max_C
    ):
        status = AuditStatus.LAB_GAP
        display = f"{val:g} °C"
        if val >= profile.operating_temp_elevated_gap_min_C:
            rationale = (
                f"Confirmed lab-to-commercial gap: elevated-temperature-only operation ({val:g} °C ≥ "
                f"{profile.operating_temp_elevated_gap_min_C:g} °C) without room-temperature validation."
            )
        else:
            rationale = (
                f"Confirmed lab-to-commercial gap: elevated-temperature-only operation ({val:g} °C > "
                f"{profile.operating_temp_borderline_max_C:g} °C borderline max) without room-temperature validation."
            )
    else:
        status = AuditStatus.BORDERLINE
        display = f"{val:g} °C"
        rationale = (
            f"Borderline mildly heated operation ({val:g} °C ≤ {profile.operating_temp_borderline_max_C:g} °C): "
            "verify kinetics and impedance at 25 °C."
        )

    return MetricAuditItem(
        metric_key=key,
        metric_label=METRIC_LABELS[key],
        status=status,
        provenance=ValueProvenance.DIRECTLY_REPORTED,
        value_numeric=round(val, 4),
        value_display=display,
        unit="°C",
        target_benchmark=target,
        cited_source=citation,
        rationale=rationale,
        verbatim_quote=quote,
    )


def _audit_cell_format(
    metrics: ExtractedExperimentalMetrics,
    profile: BenchmarkThresholdProfile,
) -> MetricAuditItem:
    key = "cell_format"
    target = _format_target_benchmark(key, profile)
    citation = BENCHMARK_CITATIONS[key]
    quote = _find_evidence_quote(metrics, _EVIDENCE_FIELD_MAP[key])

    fmt = metrics.cell_format
    cap_suffix = ""
    if metrics.cell_capacity_mAh is not None and metrics.cell_capacity_mAh > 0:
        if metrics.cell_capacity_mAh >= 1000.0:
            cap_suffix = f" ({metrics.cell_capacity_mAh / 1000.0:.2f} Ah)"
        else:
            cap_suffix = f" ({metrics.cell_capacity_mAh:g} mAh)"

    if fmt == CellFormat.UNKNOWN:
        return MetricAuditItem(
            metric_key=key,
            metric_label=METRIC_LABELS[key],
            status=AuditStatus.OMITTED,
            provenance=ValueProvenance.OMITTED,
            value_numeric=metrics.cell_capacity_mAh,
            value_display="Omitted in Full Text",
            unit=None,
            target_benchmark=target,
            cited_source=citation,
            rationale="Cell format (coin / pouch / cylindrical) was not clearly specified in the full text.",
            verbatim_quote=quote,
        )

    if fmt == CellFormat.MULTI_LAYER_POUCH:
        status = AuditStatus.PRACTICAL
        display = f"Multi-layer / Ah Pouch{cap_suffix}"
        rationale = "Validated in multi-layer / Ah-class pouch format (high commercial scale-up readiness)."
    elif fmt == CellFormat.CYLINDRICAL_PRISMATIC:
        status = AuditStatus.PRACTICAL
        display = f"Cylindrical / Prismatic{cap_suffix}"
        rationale = "Validated in commercial cylindrical or prismatic cell format."
    elif fmt == CellFormat.SINGLE_LAYER_POUCH:
        status = AuditStatus.BORDERLINE
        display = f"Single-layer Pouch{cap_suffix}"
        rationale = "Validated in single-layer pouch cell; multi-layer stacked pouch scale-up still required."
    elif fmt == CellFormat.COIN_FULL_CELL:
        status = AuditStatus.LAB_GAP
        display = f"Coin Full Cell{cap_suffix}"
        rationale = (
            "Confirmed lab-to-commercial gap: demonstrated in coin/lab cell only; pouch-level "
            "gassing, lean-electrolyte, and thermal validation remain unproven."
        )
    else:  # SYMMETRIC_OR_HALF_CELL
        status = AuditStatus.LAB_GAP
        display = f"Symmetric / Half Cell{cap_suffix}"
        rationale = (
            "Confirmed lab-to-commercial gap: symmetric or half-cell test only without full-cell validation."
        )

    return MetricAuditItem(
        metric_key=key,
        metric_label=METRIC_LABELS[key],
        status=status,
        provenance=ValueProvenance.DIRECTLY_REPORTED,
        value_numeric=metrics.cell_capacity_mAh,
        value_display=display,
        unit="mAh" if metrics.cell_capacity_mAh is not None else None,
        target_benchmark=target,
        cited_source=citation,
        rationale=rationale,
        verbatim_quote=quote,
    )


# =============================================================================
# Core Deterministic Audit Engine
# =============================================================================


def _generate_audit_id(metrics: ExtractedExperimentalMetrics, track: TechTrack) -> str:
    if metrics.paper_id:
        safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", metrics.paper_id.strip())
        return f"audit_{safe_id}"
    digest = hashlib.sha1(f"{metrics.document_title}|{track.value}".encode("utf-8")).hexdigest()[:10]
    return f"audit_{digest}"


def _compute_readiness_score(scorecard: Sequence[MetricAuditItem]) -> float:
    applicable = [item for item in scorecard if item.status != AuditStatus.NOT_APPLICABLE]
    if not applicable:
        return 0.0
    total_points = sum(STATUS_SCORE_WEIGHTS.get(item.status, 0.0) for item in applicable)
    return round((total_points / len(applicable)) * 100.0, 1)


def audit_manuscript(
    metrics: ExtractedExperimentalMetrics,
    *,
    profile: Optional[BenchmarkThresholdProfile] = None,
    track: Optional[TechTrack | str] = None,
    audit_id: Optional[str] = None,
) -> RealityAuditReport:
    """
    Run the deterministic Practical Reality Audit on a single manuscript's extracted
    experimental metrics.

    - Audits strictly the metrics applicable to the active technology track.
    - Performs pure-Python first-principles N/P and E/C back-calculations whenever
      the required raw inputs exist, tagging them `Derived (First-Principles)`.
    - Cleanly separates `Practical / Target Met`, `Borderline / Caution`,
      `Omitted in Full Text`, and `Confirmed Lab-to-Commercial Gap`.
    """
    active_track = TechTrack.coerce(track) if track is not None else metrics.track
    if profile is None:
        active_profile = get_default_benchmark_profile(active_track)
    elif profile.track != active_track:
        active_profile = profile.model_copy(update={"track": active_track})
    else:
        active_profile = profile

    applicable_keys = get_applicable_metrics(active_track)
    derived_calculations: List[DerivedCalculation] = []

    # First-principles derivations (computed only when track uses that metric)
    implied_np: Optional[DerivedCalculation] = None
    if "np_ratio" in applicable_keys:
        implied_np = calculate_implied_np_ratio(
            metrics.li_foil_thickness_um,
            metrics.areal_loading_mAh_cm2,
            anode_free=metrics.anode_free,
        )
        if implied_np is not None:
            derived_calculations.append(implied_np)

    converted_ec: Optional[DerivedCalculation] = None
    implied_ec: Optional[DerivedCalculation] = None
    if "ec_ratio" in applicable_keys:
        density_g_mL, density_note = resolve_electrolyte_density(metrics, active_profile)
        if metrics.reported_ec_ratio_uL_mAh is not None and metrics.reported_ec_ratio_g_Ah is None:
            converted_ec = convert_ec_uL_mAh_to_g_Ah(
                metrics.reported_ec_ratio_uL_mAh,
                density_g_mL=density_g_mL,
                density_note=density_note,
            )
            if converted_ec is not None:
                derived_calculations.append(converted_ec)

        # Prefer total cell capacity over circular coin-disc diameter on pouch/cylindrical/prismatic
        # cells or whenever cell_capacity_mAh exceeds single-disc capacity by >2x.
        single_disc_cap_mAh: Optional[float] = None
        if (
            _is_valid_number(metrics.electrode_diameter_mm)
            and _is_valid_number(metrics.areal_loading_mAh_cm2)
            and float(metrics.electrode_diameter_mm) > 0.0
            and float(metrics.areal_loading_mAh_cm2) > 0.0
        ):
            radius_cm = float(metrics.electrode_diameter_mm) / 20.0
            single_disc_cap_mAh = math.pi * (radius_cm ** 2) * float(metrics.areal_loading_mAh_cm2)

        prefer_capacity_ec = metrics.cell_format in _NON_COIN_CELL_FORMATS or (
            _is_valid_number(metrics.cell_capacity_mAh)
            and single_disc_cap_mAh is not None
            and float(metrics.cell_capacity_mAh) > 2.0 * single_disc_cap_mAh
        )

        if prefer_capacity_ec:
            implied_ec = calculate_implied_ec_ratio_from_capacity(
                metrics.electrolyte_volume_uL,
                metrics.cell_capacity_mAh,
                density_g_mL=density_g_mL,
                density_note=density_note,
            )
            if implied_ec is None:
                implied_ec = calculate_implied_ec_ratio(
                    metrics.electrolyte_volume_uL,
                    metrics.electrode_diameter_mm,
                    metrics.areal_loading_mAh_cm2,
                    density_g_mL=density_g_mL,
                    density_note=density_note,
                )
        else:
            implied_ec = calculate_implied_ec_ratio(
                metrics.electrolyte_volume_uL,
                metrics.electrode_diameter_mm,
                metrics.areal_loading_mAh_cm2,
                density_g_mL=density_g_mL,
                density_note=density_note,
            )
            if implied_ec is None:
                implied_ec = calculate_implied_ec_ratio_from_capacity(
                    metrics.electrolyte_volume_uL,
                    metrics.cell_capacity_mAh,
                    density_g_mL=density_g_mL,
                    density_note=density_note,
                )
        if implied_ec is not None:
            if converted_ec is not None:
                derived_calculations.append(
                    implied_ec.model_copy(update={"metric_key": "ec_ratio_implied"})
                )
            else:
                derived_calculations.append(implied_ec)

    # Build deterministic scorecard over track-applicable metrics only
    scorecard: List[MetricAuditItem] = []
    for key in applicable_keys:
        if key == "areal_loading":
            scorecard.append(_audit_areal_loading(metrics, active_profile))
        elif key == "np_ratio":
            scorecard.append(_audit_np_ratio(metrics, active_profile, implied_np))
        elif key == "ec_ratio":
            scorecard.append(_audit_ec_ratio(metrics, active_profile, converted_ec, implied_ec))
        elif key == "liquid_plasticizer":
            scorecard.append(_audit_liquid_plasticizer(metrics, active_profile))
        elif key == "stack_pressure":
            scorecard.append(_audit_stack_pressure(metrics, active_profile))
        elif key == "separator_thickness":
            scorecard.append(_audit_separator_thickness(metrics, active_profile))
        elif key == "operating_temp":
            scorecard.append(_audit_operating_temp(metrics, active_profile))
        elif key == "cell_format":
            scorecard.append(_audit_cell_format(metrics, active_profile))

    practical_count = sum(1 for item in scorecard if item.status == AuditStatus.PRACTICAL)
    borderline_count = sum(1 for item in scorecard if item.status == AuditStatus.BORDERLINE)
    omitted_count = sum(1 for item in scorecard if item.status == AuditStatus.OMITTED)
    lab_gap_count = sum(1 for item in scorecard if item.status == AuditStatus.LAB_GAP)

    key_gaps = [
        f"{item.metric_label}: {item.value_display} (target {item.target_benchmark})"
        for item in scorecard
        if item.status == AuditStatus.LAB_GAP
    ]
    key_omissions = [
        f"{item.metric_label}: Omitted in Full Text (target {item.target_benchmark})"
        for item in scorecard
        if item.status == AuditStatus.OMITTED
    ]

    overall_score = _compute_readiness_score(scorecard)
    resolved_audit_id = audit_id or _generate_audit_id(metrics, active_track)

    return RealityAuditReport(
        audit_id=resolved_audit_id,
        paper_id=metrics.paper_id,
        document_title=metrics.document_title,
        track=active_track,
        metrics=metrics,
        derived_calculations=derived_calculations,
        scorecard=scorecard,
        overall_readiness_score=overall_score,
        practical_count=practical_count,
        borderline_count=borderline_count,
        omitted_count=omitted_count,
        lab_gap_count=lab_gap_count,
        key_gaps=key_gaps,
        key_omissions=key_omissions,
        benchmark_profile=active_profile,
    )


def audit_batch(
    metrics_list: Sequence[ExtractedExperimentalMetrics],
    *,
    profile: Optional[BenchmarkThresholdProfile] = None,
    track: Optional[TechTrack | str] = None,
) -> List[RealityAuditReport]:
    """Deterministically audit a sequence of manuscripts."""
    return [
        audit_manuscript(metrics, profile=profile, track=track)
        for metrics in metrics_list
    ]


class RealityAuditor:
    """Stateful facade wrapping deterministic reality auditing with an editable benchmark profile."""

    def __init__(
        self,
        *,
        profile: Optional[BenchmarkThresholdProfile] = None,
        track: Optional[TechTrack | str] = None,
    ) -> None:
        self.track: Optional[TechTrack] = TechTrack.coerce(track) if track is not None else None
        self.profile: Optional[BenchmarkThresholdProfile] = profile

    def audit(
        self,
        metrics: ExtractedExperimentalMetrics,
        *,
        track: Optional[TechTrack | str] = None,
        audit_id: Optional[str] = None,
    ) -> RealityAuditReport:
        resolved_track = track if track is not None else self.track
        return audit_manuscript(
            metrics,
            profile=self.profile,
            track=resolved_track,
            audit_id=audit_id,
        )

    def audit_many(
        self,
        metrics_list: Sequence[ExtractedExperimentalMetrics],
        *,
        track: Optional[TechTrack | str] = None,
    ) -> List[RealityAuditReport]:
        resolved_track = track if track is not None else self.track
        return audit_batch(
            metrics_list,
            profile=self.profile,
            track=resolved_track,
        )


# =============================================================================
# Tabular Comparison & CLI Report Formatting Helpers
# =============================================================================


def summarize_audit_comparison_rows(reports: Sequence[RealityAuditReport]) -> List[Dict[str, Any]]:
    """
    Flatten a list of RealityAuditReport objects into side-by-side comparison dicts
    suitable for Tab 2 tables and CSV/XLSX export.
    """
    rows: List[Dict[str, Any]] = []
    for report in reports:
        row: Dict[str, Any] = {
            "audit_id": report.audit_id,
            "paper_id": report.paper_id or "",
            "document_title": report.document_title,
            "track": report.track.value,
            "overall_readiness_score": report.overall_readiness_score,
            "practical_count": report.practical_count,
            "borderline_count": report.borderline_count,
            "omitted_count": report.omitted_count,
            "lab_gap_count": report.lab_gap_count,
        }
        for item in report.scorecard:
            row[item.metric_key] = item.value_display
            row[f"{item.metric_key}_status"] = STATUS_LABELS[item.status]
            row[f"{item.metric_key}_provenance"] = PROVENANCE_LABELS[item.provenance]
        row["key_gaps"] = "; ".join(report.key_gaps)
        row["key_omissions"] = "; ".join(report.key_omissions)
        rows.append(row)
    return rows


def format_audit_report_text(report: RealityAuditReport) -> str:
    """Format a RealityAuditReport into a clean, inspectable CLI/terminal scorecard."""
    lines: List[str] = [
        f"=== Practical Reality Audit: {report.document_title} ===",
        f"Audit ID: {report.audit_id} | Track: {report.track.value} | "
        f"Readiness Score: {report.overall_readiness_score:.1f}/100",
        (
            f"Summary: {report.practical_count} Practical | "
            f"{report.borderline_count} Borderline | "
            f"{report.omitted_count} Omitted | "
            f"{report.lab_gap_count} Confirmed Lab-Gap"
        ),
        "-" * 78,
    ]
    for item in report.scorecard:
        icon = STATUS_ICONS[item.status]
        prov = PROVENANCE_LABELS[item.provenance]
        lines.append(
            f"{icon:10s} {item.metric_label}: {item.value_display} "
            f"[{STATUS_LABELS[item.status]} | {prov}]"
        )
        lines.append(f"           Target: {item.target_benchmark} | Source: {item.cited_source}")
        if item.derived_calculation is not None:
            lines.append(f"           Formula: {item.derived_calculation.formula_display}")
        if item.verbatim_quote:
            formatted_quote = " | ".join(
                format_chem_text(part) for part in item.verbatim_quote.split(" | ")
            )
            lines.append(f'           Quote: "{formatted_quote}"')

    if report.key_gaps:
        lines.append("-" * 78)
        lines.append("Confirmed Lab-to-Commercial Gaps:")
        for gap in report.key_gaps:
            lines.append(f"  - {gap}")

    if report.key_omissions:
        lines.append("-" * 78)
        lines.append("Omitted in Full Text (Transparency Flags):")
        for omission in report.key_omissions:
            lines.append(f"  - {omission}")

    return "\n".join(lines)
