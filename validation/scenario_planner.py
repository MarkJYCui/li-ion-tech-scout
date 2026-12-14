"""
Application Scenario Matcher & 3-Stage Coin-to-Pouch Go/No-Go Validation Planner
for Li-Scout (Tab 4 Backend).

Provides:
- `match_application_scenarios`: deterministic electrochemical & IP suitability scoring
  across 4 industrial deployment scenarios:
    1. High-Energy EV / eVTOL
    2. Sub-Zero Extreme Cold
    3. High-Safety Semi-Solid
    4. Long-Life ESS
- `build_validation_roadmap`: 3-stage Go/No-Go validation gate generator
  (Stage 1: Material & Coin-Cell Screening -> Stage 2: Single-Layer Practical Pouch ->
  Stage 3: Multi-Layer Pouch / JDP Milestone) auto-populated directly from Tab 2
  Reality Audit gaps/omissions and Tab 3 Patent/Claim 1 intelligence.
- `build_scouting_brief_payload`: cross-tab orchestrator assembling a complete,
  export-ready `ScoutingBriefPayload`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence, Tuple

from localization import get_text
from models import (
    ApplicationScenario,
    AssigneeCategory,
    AuditStatus,
    BenchmarkThresholdProfile,
    CellFormat,
    Claim1ReviewCard,
    LiteratureScoutEntry,
    MetricAuditItem,
    PatentLandscapeSummary,
    RealityAuditReport,
    ScenarioMatchScore,
    ScoutingBriefPayload,
    TechTrack,
    ValidationGate,
    ValidationRoadmap,
)
from scouting.domain_config import get_default_benchmark_profile
from scouting.reality_audit import get_applicable_metrics


# =============================================================================
# Scenario Metadata, Localization Helpers & Format Ranking Constants
# =============================================================================

SCENARIO_I18N_KEYS: Dict[ApplicationScenario, str] = {
    ApplicationScenario.HIGH_ENERGY_EV_EVTOL: "scenario_ev_evtol",
    ApplicationScenario.SUBZERO_EXTREME_COLD: "scenario_subzero",
    ApplicationScenario.HIGH_SAFETY_SEMI_SOLID: "scenario_high_safety_semi_solid",
    ApplicationScenario.LONG_LIFE_ESS: "scenario_long_life_ess",
}

TRACK_I18N_KEYS: Dict[TechTrack, str] = {
    TechTrack.QSE_LMB: "track_qse_lmb",
    TechTrack.SSB: "track_ssb",
    TechTrack.CONVENTIONAL_LI: "track_conventional_li",
}

FIT_LEVEL_I18N_KEYS: Dict[str, str] = {
    "strong": "tab4_fit_strong",
    "moderate": "tab4_fit_moderate",
    "weak": "tab4_fit_weak",
    "not_recommended": "tab4_fit_not_recommended",
}

_METRIC_LABELS_ZH: Dict[str, str] = {
    "areal_loading": "正极面容量",
    "np_ratio": "N/P 比 / 锂箔厚度",
    "ec_ratio": "注液系数（E/C）",
    "ec_ratio_implied": "注液系数（E/C，隐含交叉校验）",
    "liquid_plasticizer": "液态增塑剂含量",
    "stack_pressure": "堆叠压力",
    "separator_thickness": "电解质 / 隔膜厚度",
    "operating_temp": "工作温度",
    "cell_format": "电芯形态",
}

_METRIC_LABELS_ZH_HK: Dict[str, str] = {
    "areal_loading": "正極面容量",
    "np_ratio": "N/P 比 / 鋰箔厚度",
    "ec_ratio": "注液係數（E/C）",
    "ec_ratio_implied": "注液係數（E/C，隱含交叉校驗）",
    "liquid_plasticizer": "液態增塑劑含量",
    "stack_pressure": "堆疊壓力",
    "separator_thickness": "電解質 / 隔膜厚度",
    "operating_temp": "工作溫度",
    "cell_format": "電芯形態",
}

_METRIC_LABELS_BY_LANG: Dict[str, Dict[str, str]] = {
    "zh": _METRIC_LABELS_ZH,
    "zh-HK": _METRIC_LABELS_ZH_HK,
}

_DEFAULT_RECOMMENDATION_ZH_MAP: Dict[str, str] = {
    "Conditional Go — Validate Flagged Gaps": "有条件推进 — 验证已标记差距",
    "Conditional Go — Complete Tab 2 Full-Text Audit & Claim 1 FTO Clearance": (
        "有条件推进 — 完成标签页 2 全文审计与权利要求 1 FTO 排查"
    ),
    "Conditional Go — Run Stage 1 Coin-Cell Baseline & Full-Text Audit": (
        "有条件推进 — 开展第 1 阶段扣式电池基线测试与全文审计"
    ),
    "Proceed to Pilot / JDP Evaluation — Practical Benchmarks Met": (
        "推进至中试 / JDP 评估 — 实用化基准已达标"
    ),
    "Hold — High Lab-to-Commercial Gap & IP Risk; Execute Stage 1 Gate First": (
        "暂缓 — 实验室与产业差距大且知识产权风险高；须先执行第 1 阶段关卡"
    ),
    "Conditional Go — Validate Flagged Practical Gaps & Claim 1 FTO Design-Around": (
        "有条件推进 — 验证已标记的实用化差距并完成权利要求 1 FTO 规避设计"
    ),
    "Conditional Go — Validate Flagged Practical Gaps Before Pouch Scale-Up": (
        "有条件推进 — 在软包放大前验证已标记的实用化差距"
    ),
}

_DEFAULT_RECOMMENDATION_ZH_HK_MAP: Dict[str, str] = {
    "Conditional Go — Validate Flagged Gaps": "有條件推進 — 驗證已標記差距",
    "Conditional Go — Complete Tab 2 Full-Text Audit & Claim 1 FTO Clearance": (
        "有條件推進 — 完成分頁 2 全文審計與權利要求 1 FTO 排查"
    ),
    "Conditional Go — Run Stage 1 Coin-Cell Baseline & Full-Text Audit": (
        "有條件推進 — 開展第 1 階段鈕扣電池基線測試與全文審計"
    ),
    "Proceed to Pilot / JDP Evaluation — Practical Benchmarks Met": (
        "推進至中試 / JDP 評估 — 實用化基準已達標"
    ),
    "Hold — High Lab-to-Commercial Gap & IP Risk; Execute Stage 1 Gate First": (
        "暫緩 — 實驗室與產業差距大且知識產權風險高；須先執行第 1 階段關卡"
    ),
    "Conditional Go — Validate Flagged Practical Gaps & Claim 1 FTO Design-Around": (
        "有條件推進 — 驗證已標記的實用化差距並完成權利要求 1 FTO 迴避設計"
    ),
    "Conditional Go — Validate Flagged Practical Gaps Before Pouch Scale-Up": (
        "有條件推進 — 在軟包放大前驗證已標記的實用化差距"
    ),
}

_DEFAULT_RECOMMENDATION_BY_LANG: Dict[str, Dict[str, str]] = {
    "zh": _DEFAULT_RECOMMENDATION_ZH_MAP,
    "zh-HK": _DEFAULT_RECOMMENDATION_ZH_HK_MAP,
}

_COLD_DEMO_PAREN_RE = re.compile(r"\s*\(cold demo:\s*([^)]+)\)")

_CELL_FORMAT_RANK: Dict[CellFormat, int] = {
    CellFormat.UNKNOWN: 0,
    CellFormat.SYMMETRIC_OR_HALF_CELL: 1,
    CellFormat.COIN_FULL_CELL: 2,
    CellFormat.SINGLE_LAYER_POUCH: 3,
    CellFormat.MULTI_LAYER_POUCH: 4,
    CellFormat.CYLINDRICAL_PRISMATIC: 4,
}

_HIGH_ENERGY_RE = re.compile(
    r"\b(?:nmc\s*811|ncm\s*811|nmc\s*9\d\d|ni[- ]?rich|nca|li[- ]?metal|lmb|"
    r"anode[- ]?free|si/?c|silicon|4\.[456]\s*v|high[- ]?voltage|high[- ]?energy)\b",
    re.IGNORECASE,
)
_COLD_RE = re.compile(
    r"(?:sub[- ]?zero|anti[- ]?freez\w*|low[- ]?temp\w*|extreme\s*cold|"
    r"weakly[- ]?solvat\w*|(?<!\d)[-−–]\s*[2-9]\d\s*(?:°?\s*c\b|℃))",
    re.IGNORECASE,
)
_SAFETY_RE = re.compile(
    r"\b(?:non[- ]?flammable|flame[- ]?retardant|fire[- ]?proof|self[- ]?extinguish\w*|"
    r"quasi[- ]?solid|semi[- ]?solid|in[- ]?situ\s*(?:gel|polymer)|solid[- ]?state|"
    r"thermal\s*runaway|nail\s*penetration|high[- ]?safety)\b",
    re.IGNORECASE,
)
_ESS_RE = re.compile(
    r"\b(?:lfp|lifepo4|lmfp|graphite|ess|grid[- ]?scale|stationary\s*storage|"
    r"long[- ]?life|long[- ]?cycle|low[- ]?cost)\b",
    re.IGNORECASE,
)


def _norm_lang(lang: str) -> str:
    low = str(lang or "").strip().lower().replace("_", "-")
    if low in ("zh-hk", "zh-hant", "zh-hant-hk") or low.startswith("zh-hk-") or low.startswith("zh-hant-"):
        return "zh-HK"
    if low.startswith("zh"):
        return "zh"
    return "en"


def _pick_lang(lang: str, en: str, zh: str, zh_hk: str) -> str:
    norm = _norm_lang(lang)
    if norm == "zh-HK":
        return zh_hk
    if norm == "zh":
        return zh
    return en


def _localize_metric_label(metric_key: str, fallback: str, lang: str = "en") -> str:
    norm = _norm_lang(lang)
    mapping = _METRIC_LABELS_BY_LANG.get(norm)
    if mapping is None:
        return fallback
    return mapping.get(metric_key, fallback)


def _localize_default_recommendation(recommendation: str, lang: str = "en") -> str:
    norm = _norm_lang(lang)
    mapping = _DEFAULT_RECOMMENDATION_BY_LANG.get(norm)
    if mapping is None:
        return recommendation
    return mapping.get(recommendation, recommendation)


def format_track_display(track: TechTrack | str, lang: str = "en") -> str:
    """Return a localized human-readable label for a technology track."""
    resolved = TechTrack.coerce(track)
    norm_lang = _norm_lang(lang)
    return get_text(TRACK_I18N_KEYS[resolved], norm_lang)


def format_fit_level_display(fit_level: str, lang: str = "en") -> str:
    """Return a localized human-readable label for a machine fit_level slug."""
    norm_lang = _norm_lang(lang)
    key = FIT_LEVEL_I18N_KEYS.get((fit_level or "moderate").strip().lower(), "tab4_fit_moderate")
    return get_text(key, norm_lang)


def _clamp_score(score: float) -> float:
    return round(max(0.0, min(100.0, score)), 1)


def _score_to_fit_level(score: float) -> str:
    if score >= 75.0:
        return "strong"
    if score >= 50.0:
        return "moderate"
    if score >= 30.0:
        return "weak"
    return "not_recommended"


def _dedupe_keep_order(items: Sequence[str]) -> List[str]:
    seen: set[str] = set()
    out: List[str] = []
    for item in items:
        clean = item.strip()
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def _plural(count: int, singular: str, plural: str) -> str:
    return f"{count} {singular if count == 1 else plural}"


def _localize_target_benchmark(
    metric_key: str,
    profile: BenchmarkThresholdProfile,
    fallback: str,
    lang: str = "en",
) -> str:
    norm = _norm_lang(lang)
    if norm == "en":
        return fallback
    is_hk = norm == "zh-HK"
    borderline = "臨界" if is_hk else "临界"
    if metric_key == "areal_loading":
        return (
            f"≥ {profile.areal_loading_practical_min:g} mAh/cm²"
            f"（{borderline} {profile.areal_loading_borderline_min:g}–{profile.areal_loading_practical_min:g}）"
        )
    if metric_key == "np_ratio":
        anode_free = "無負極" if is_hk else "无负极"
        return (
            f"N/P ≤ {profile.np_ratio_practical_max:g}"
            f"（或 Li ≤ {profile.li_thickness_practical_max_um:g} µm / {anode_free}）"
        )
    if metric_key in ("ec_ratio", "ec_ratio_implied"):
        return (
            f"≤ {profile.ec_ratio_practical_max_g_Ah:g} g/Ah"
            f"（{borderline} {profile.ec_ratio_practical_max_g_Ah:g}–{profile.ec_ratio_borderline_max_g_Ah:g}）"
        )
    if metric_key == "liquid_plasticizer":
        return (
            f"≤ {profile.plasticizer_practical_max_wt_pct:g} wt%"
            f"（{borderline} {profile.plasticizer_practical_max_wt_pct:g}–{profile.plasticizer_borderline_max_wt_pct:g}）"
        )
    if metric_key == "stack_pressure":
        return (
            f"≤ {profile.stack_pressure_practical_max_MPa:g} MPa"
            f"（{borderline} {profile.stack_pressure_practical_max_MPa:g}–{profile.stack_pressure_borderline_max_MPa:g}）"
        )
    if metric_key == "separator_thickness":
        return (
            f"≤ {profile.separator_thickness_practical_max_um:g} µm"
            f"（{borderline} {profile.separator_thickness_practical_max_um:g}–{profile.separator_thickness_borderline_max_um:g}）"
        )
    if metric_key == "operating_temp":
        if is_hk:
            return (
                f"≤ {profile.operating_temp_practical_max_C:g} °C"
                f"（室溫 / ≤ −20 °C 低溫演示；臨界 ≤ {profile.operating_temp_borderline_max_C:g} °C；"
                f"僅高溫差距 ≥ {profile.operating_temp_elevated_gap_min_C:g} °C）"
            )
        return (
            f"≤ {profile.operating_temp_practical_max_C:g} °C"
            f"（室温 / ≤ −20 °C 低温演示；临界 ≤ {profile.operating_temp_borderline_max_C:g} °C；"
            f"仅高温差距 ≥ {profile.operating_temp_elevated_gap_min_C:g} °C）"
        )
    if metric_key == "cell_format":
        return "多層 / Ah 軟包或圓柱/方形" if is_hk else "多层 / Ah 软包或圆柱/方形"
    return fallback


def _localize_target_benchmark_zh(
    metric_key: str,
    profile: BenchmarkThresholdProfile,
    fallback: str,
) -> str:
    return _localize_target_benchmark(metric_key, profile, fallback, lang="zh")


def _localize_target_benchmark_zh_hk(
    metric_key: str,
    profile: BenchmarkThresholdProfile,
    fallback: str,
) -> str:
    return _localize_target_benchmark(metric_key, profile, fallback, lang="zh-HK")


def _localize_value_display(item: MetricAuditItem, lang: str = "en") -> str:
    raw = (item.value_display or "").strip()
    norm = _norm_lang(lang)
    if norm == "en":
        return raw
    is_hk = norm == "zh-HK"
    if not raw or raw == "Omitted in Full Text":
        return "全文未報道" if is_hk else "全文未报道"
    if raw == "Anode-free (N/P = 0)":
        return "無負極（N/P = 0）" if is_hk else "无负极（N/P = 0）"

    text = raw
    if is_hk:
        replacements = (
            ("; Derived (First-Principles))", "；按參數反算）"),
            (" (Derived (First-Principles))", "（按參數反算）"),
            ("; Derived (First-Principles)", "；按參數反算"),
            ("Derived (First-Principles)", "按參數反算"),
            ("Multi-layer / Ah Pouch", "多層 / Ah 軟包"),
            ("Cylindrical / Prismatic", "圓柱 / 方形"),
            ("Single-layer Pouch", "單層軟包"),
            ("Coin Full Cell", "鈕扣全電池"),
            ("Symmetric / Half Cell", "對稱 / 半電池"),
            (" (wide-temp)", "（寬溫）"),
            (" (cold demo)", "（低溫演示）"),
            (" to ", " 至 "),
        )
        cold_demo_repl = r"（低溫演示：\1）"
    else:
        replacements = (
            ("; Derived (First-Principles))", "；按参数反算）"),
            (" (Derived (First-Principles))", "（按参数反算）"),
            ("; Derived (First-Principles)", "；按参数反算"),
            ("Derived (First-Principles)", "按参数反算"),
            ("Multi-layer / Ah Pouch", "多层 / Ah 软包"),
            ("Cylindrical / Prismatic", "圆柱 / 方形"),
            ("Single-layer Pouch", "单层软包"),
            ("Coin Full Cell", "扣式全电池"),
            ("Symmetric / Half Cell", "对称 / 半电池"),
            (" (wide-temp)", "（宽温）"),
            (" (cold demo)", "（低温演示）"),
            (" to ", " 至 "),
        )
        cold_demo_repl = r"（低温演示：\1）"
    for src, dst in replacements:
        text = text.replace(src, dst)
    text = _COLD_DEMO_PAREN_RE.sub(cold_demo_repl, text)
    # Normalize mixed ASCII/full-width parens if we replaced a suffix with ）
    if "）" in text and " (" in text:
        text = text.replace(" (", "（")
    return text


def _localize_value_display_zh(item: MetricAuditItem) -> str:
    return _localize_value_display(item, lang="zh")


def _localize_value_display_zh_hk(item: MetricAuditItem) -> str:
    return _localize_value_display(item, lang="zh-HK")


# =============================================================================
# Cross-Tab Evidence Aggregation
# =============================================================================


@dataclass
class _AggregatedEvidence:
    track: TechTrack
    profile: BenchmarkThresholdProfile = field(default_factory=BenchmarkThresholdProfile)
    corpus_text: str = ""
    audit_count: int = 0
    avg_readiness: Optional[float] = None

    # Best demonstrated values across audited manuscripts
    best_areal_loading: Optional[float] = None
    worst_areal_loading: Optional[float] = None
    best_np_ratio: Optional[float] = None
    worst_np_ratio: Optional[float] = None
    best_li_thickness_um: Optional[float] = None
    any_anode_free: bool = False
    best_ec_ratio_g_Ah: Optional[float] = None
    worst_ec_ratio_g_Ah: Optional[float] = None
    best_plasticizer_wt_pct: Optional[float] = None
    worst_plasticizer_wt_pct: Optional[float] = None
    best_stack_pressure_MPa: Optional[float] = None
    worst_stack_pressure_MPa: Optional[float] = None
    best_separator_thickness_um: Optional[float] = None
    worst_separator_thickness_um: Optional[float] = None
    min_operating_temp_C: Optional[float] = None
    max_operating_temp_C: Optional[float] = None
    min_cold_test_temp_C: Optional[float] = None
    best_cell_format: CellFormat = CellFormat.UNKNOWN
    best_cycle_life: Optional[int] = None
    best_capacity_retention: Optional[float] = None
    best_coulombic_efficiency: Optional[float] = None
    best_ionic_conductivity: Optional[float] = None

    # Audit scorecard items grouped by metric_key
    metric_items: Dict[str, List[MetricAuditItem]] = field(default_factory=dict)
    total_lab_gaps: int = 0
    total_omissions: int = 0

    # Patent intelligence
    unique_family_count: int = 0
    high_risk_claims: List[Claim1ReviewCard] = field(default_factory=list)
    unverified_patent_claims: List[Tuple[str, str]] = field(default_factory=list)
    whitespace_notes: List[str] = field(default_factory=list)
    crossover_targets: List[str] = field(default_factory=list)
    top_assignees: List[str] = field(default_factory=list)
    cell_maker_families: int = 0


def _best_metric_numeric(
    items: Sequence[MetricAuditItem],
    *,
    prefer_min: bool,
    unit: Optional[str] = None,
) -> Optional[float]:
    vals = [
        it.value_numeric
        for it in items
        if it.value_numeric is not None and (unit is None or it.unit == unit)
    ]
    if not vals:
        return None
    return min(vals) if prefer_min else max(vals)


def _aggregate_evidence(
    track: TechTrack,
    technology_topic: str = "",
    shortlisted_papers: Sequence[LiteratureScoutEntry] = (),
    reality_audits: Sequence[RealityAuditReport] = (),
    patent_summary: Optional[PatentLandscapeSummary] = None,
    benchmark_profile: Optional[BenchmarkThresholdProfile] = None,
    lang: str = "en",
) -> _AggregatedEvidence:
    resolved_profile = (
        benchmark_profile
        if benchmark_profile is not None
        else (
            reality_audits[0].benchmark_profile
            if reality_audits
            else get_default_benchmark_profile(track)
        )
    )
    ev = _AggregatedEvidence(track=track, profile=resolved_profile)
    text_parts: List[str] = [technology_topic or ""]

    for entry in shortlisted_papers:
        text_parts.append(entry.paper.title)
        if entry.paper.abstract:
            text_parts.append(entry.paper.abstract)
        if entry.extraction:
            for val in entry.extraction.reported_fields().values():
                text_parts.append(str(val))

    readiness_scores: List[float] = []
    for report in reality_audits:
        ev.audit_count += 1
        readiness_scores.append(report.overall_readiness_score)
        ev.total_lab_gaps += report.lab_gap_count
        ev.total_omissions += report.omitted_count

        m = report.metrics
        text_parts.append(report.document_title)
        for field_val in (m.electrolyte_system, m.cathode_material, m.anode_material, m.extraction_notes):
            if field_val:
                text_parts.append(field_val)

        if m.anode_free:
            ev.any_anode_free = True
        if m.li_foil_thickness_um is not None:
            ev.best_li_thickness_um = (
                m.li_foil_thickness_um
                if ev.best_li_thickness_um is None
                else min(ev.best_li_thickness_um, m.li_foil_thickness_um)
            )
        if m.operating_temp_C is not None:
            ev.min_operating_temp_C = (
                m.operating_temp_C
                if ev.min_operating_temp_C is None
                else min(ev.min_operating_temp_C, m.operating_temp_C)
            )
            ev.max_operating_temp_C = (
                m.operating_temp_C
                if ev.max_operating_temp_C is None
                else max(ev.max_operating_temp_C, m.operating_temp_C)
            )
        if m.cold_test_temp_C is not None:
            ev.min_cold_test_temp_C = (
                m.cold_test_temp_C
                if ev.min_cold_test_temp_C is None
                else min(ev.min_cold_test_temp_C, m.cold_test_temp_C)
            )
        if _CELL_FORMAT_RANK.get(m.cell_format, 0) > _CELL_FORMAT_RANK.get(ev.best_cell_format, 0):
            ev.best_cell_format = m.cell_format
        if m.cycle_life_count is not None:
            ev.best_cycle_life = (
                m.cycle_life_count
                if ev.best_cycle_life is None
                else max(ev.best_cycle_life, m.cycle_life_count)
            )
        if m.capacity_retention_pct is not None:
            ev.best_capacity_retention = (
                m.capacity_retention_pct
                if ev.best_capacity_retention is None
                else max(ev.best_capacity_retention, m.capacity_retention_pct)
            )
        if m.coulombic_efficiency_pct is not None:
            ev.best_coulombic_efficiency = (
                m.coulombic_efficiency_pct
                if ev.best_coulombic_efficiency is None
                else max(ev.best_coulombic_efficiency, m.coulombic_efficiency_pct)
            )
        if m.ionic_conductivity_mS_cm is not None:
            ev.best_ionic_conductivity = (
                m.ionic_conductivity_mS_cm
                if ev.best_ionic_conductivity is None
                else max(ev.best_ionic_conductivity, m.ionic_conductivity_mS_cm)
            )

        for item in report.scorecard:
            ev.metric_items.setdefault(item.metric_key, []).append(item)

    if readiness_scores:
        ev.avg_readiness = round(sum(readiness_scores) / len(readiness_scores), 1)

    # Extract scorecard-backed values (includes Derived First-Principles N/P & E/C!)
    ev.best_areal_loading = _best_metric_numeric(ev.metric_items.get("areal_loading", []), prefer_min=False)
    ev.worst_areal_loading = _best_metric_numeric(ev.metric_items.get("areal_loading", []), prefer_min=True)

    # Filter np_ratio scorecard items strictly to dimensionless unit == "ratio" so
    # µm-only Li foil records (Priority 4 in reality_audit.py) fall through cleanly
    # to ev.best_li_thickness_um instead of being misread as N/P = <thickness>.
    np_items = ev.metric_items.get("np_ratio", [])
    ev.best_np_ratio = _best_metric_numeric(np_items, prefer_min=True, unit="ratio")
    ev.worst_np_ratio = _best_metric_numeric(np_items, prefer_min=False, unit="ratio")
    if ev.best_li_thickness_um is None:
        ev.best_li_thickness_um = _best_metric_numeric(np_items, prefer_min=True, unit="µm")

    ev.best_ec_ratio_g_Ah = _best_metric_numeric(ev.metric_items.get("ec_ratio", []), prefer_min=True)
    ev.worst_ec_ratio_g_Ah = _best_metric_numeric(ev.metric_items.get("ec_ratio", []), prefer_min=False)
    ev.best_plasticizer_wt_pct = _best_metric_numeric(ev.metric_items.get("liquid_plasticizer", []), prefer_min=True)
    ev.worst_plasticizer_wt_pct = _best_metric_numeric(ev.metric_items.get("liquid_plasticizer", []), prefer_min=False)
    ev.best_stack_pressure_MPa = _best_metric_numeric(ev.metric_items.get("stack_pressure", []), prefer_min=True)
    ev.worst_stack_pressure_MPa = _best_metric_numeric(ev.metric_items.get("stack_pressure", []), prefer_min=False)
    ev.best_separator_thickness_um = _best_metric_numeric(
        ev.metric_items.get("separator_thickness", []), prefer_min=True
    )
    ev.worst_separator_thickness_um = _best_metric_numeric(
        ev.metric_items.get("separator_thickness", []), prefer_min=False
    )

    # Patent landscape signals
    if patent_summary is not None:
        ev.unique_family_count = patent_summary.unique_family_count
        ev.cell_maker_families = patent_summary.assignee_category_counts.get(
            AssigneeCategory.CELL_MAKER.value, 0
        )
        assignee_counts: Dict[str, int] = {}
        for fam in patent_summary.families:
            assignee_counts[fam.normalized_assignee] = assignee_counts.get(fam.normalized_assignee, 0) + 1
        ev.top_assignees = [
            name for name, _ in sorted(assignee_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
        ]
        fallback_patent_label = _pick_lang(lang, "Reviewed Patent", "已审阅专利", "已審閱專利")
        for card in patent_summary.claim_reviews:
            if card.risk_level == "high":
                ev.high_risk_claims.append(card)
            pnum = card.patent_number or fallback_patent_label
            for claim in card.unverified_performance_claims:
                ev.unverified_patent_claims.append((pnum, claim))
            for ws in card.whitespace_opportunities:
                ev.whitespace_notes.append(ws)
        for xo in patent_summary.paper_patent_crossovers:
            ev.crossover_targets.append(f"{xo.matched_pi_or_institution} ({xo.patent_assignee}, {xo.patent_pub_number})")

    ev.corpus_text = " ".join(text_parts)
    return ev


def _apply_ip_modifier(
    ev: _AggregatedEvidence,
    score: float,
    strengths: List[str],
    blockers: List[str],
    lang: str,
    *,
    penalty: float = 6.0,
) -> float:
    norm_lang = _norm_lang(lang)
    if ev.high_risk_claims:
        fallback_claim = _pick_lang(norm_lang, "Claim 1", "权利要求 1", "權利要求 1")
        sep = ", " if norm_lang == "en" else "、"
        pnums = sep.join(c.patent_number or fallback_claim for c in ev.high_risk_claims[:2])
        blockers.append(
            _pick_lang(
                norm_lang,
                f"High-risk IP / Claim 1 FTO overlap flagged ({pnums}); design-around required.",
                f"已标记高风险知识产权 / 权利要求 1 FTO 重叠（{pnums}）；需进行规避设计。",
                f"已標記高風險知識產權 / 權利要求 1 FTO 重疊（{pnums}）；須進行迴避設計。",
            )
        )
        score -= penalty
    elif ev.whitespace_notes:
        score += 3.0
        strengths.append(
            _pick_lang(
                norm_lang,
                f"Identified IP white-space opportunity: {ev.whitespace_notes[0]}",
                f"识别到专利空白区机会：{ev.whitespace_notes[0]}",
                f"識別到專利空白區機會：{ev.whitespace_notes[0]}",
            )
        )
    return score


# =============================================================================
# 1. Application Scenario Matcher
# =============================================================================


def _score_ev_evtol(ev: _AggregatedEvidence, lang: str) -> ScenarioMatchScore:
    norm_lang = _norm_lang(lang)
    p = ev.profile
    ev_high_loading = round(p.areal_loading_practical_min + 1.0, 2)

    label = get_text(SCENARIO_I18N_KEYS[ApplicationScenario.HIGH_ENERGY_EV_EVTOL], norm_lang)
    score = 52.0 if ev.track in (TechTrack.QSE_LMB, TechTrack.SSB) else 45.0
    strengths: List[str] = []
    blockers: List[str] = []

    if ev.best_areal_loading is not None:
        val = ev.best_areal_loading
        if val >= ev_high_loading:
            score += 16.0
            strengths.append(
                _pick_lang(
                    norm_lang,
                    f"EV-grade high cathode areal loading ({val:g} mAh/cm² >= {ev_high_loading:g}).",
                    f"EV 级高正极面容量（{val:g} mAh/cm² >= {ev_high_loading:g}）。",
                    f"EV 級高正極面容量（{val:g} mAh/cm² >= {ev_high_loading:g}）。",
                )
            )
        elif val >= p.areal_loading_practical_min:
            score += 12.0
            strengths.append(
                _pick_lang(
                    norm_lang,
                    f"Practical cathode areal loading ({val:g} mAh/cm² >= {p.areal_loading_practical_min:g}).",
                    f"实用化正极面容量（{val:g} mAh/cm² >= {p.areal_loading_practical_min:g}）。",
                    f"實用化正極面容量（{val:g} mAh/cm² >= {p.areal_loading_practical_min:g}）。",
                )
            )
        elif val >= p.areal_loading_borderline_min:
            score += 3.0
            blockers.append(
                _pick_lang(
                    norm_lang,
                    f"Borderline areal loading ({val:g} mAh/cm²); >= {ev_high_loading:g} mAh/cm² needed for EV/eVTOL.",
                    f"面容量处于临界水平（{val:g} mAh/cm²）；EV/eVTOL 需 >= {ev_high_loading:g} mAh/cm²。",
                    f"面容量處於臨界水平（{val:g} mAh/cm²）；EV/eVTOL 需 >= {ev_high_loading:g} mAh/cm²。",
                )
            )
        else:
            score -= 14.0
            blockers.append(
                _pick_lang(
                    norm_lang,
                    f"Low cathode areal loading ({val:g} mAh/cm² < {p.areal_loading_borderline_min:g}) limits cell energy density.",
                    f"正极面容量偏低（{val:g} mAh/cm² < {p.areal_loading_borderline_min:g}），限制电芯能量密度。",
                    f"正極面容量偏低（{val:g} mAh/cm² < {p.areal_loading_borderline_min:g}），限制電芯能量密度。",
                )
            )

    if ev.track in (TechTrack.QSE_LMB, TechTrack.SSB):
        if ev.any_anode_free:
            score += 13.0
            strengths.append(
                _pick_lang(
                    norm_lang,
                    "Anode-free Li-metal architecture maximizes gravimetric & volumetric energy density.",
                    "无负极锂金属架构可最大化质量能量密度与体积能量密度。",
                    "無負極鋰金屬架構可最大化質量能量密度與體積能量密度。",
                )
            )
        elif ev.best_np_ratio is not None:
            val = ev.best_np_ratio
            if val <= p.np_ratio_practical_max:
                score += 12.0
                strengths.append(
                    _pick_lang(
                        norm_lang,
                        f"Lean anode excess (N/P = {val:g} <= {p.np_ratio_practical_max:g}) supports >350 Wh/kg cells.",
                        f"负极过量程度较低（N/P = {val:g} <= {p.np_ratio_practical_max:g}），可支撑 >350 Wh/kg 电芯。",
                        f"負極過量程度較低（N/P = {val:g} <= {p.np_ratio_practical_max:g}），可支撐 >350 Wh/kg 電芯。",
                    )
                )
            elif val <= p.np_ratio_borderline_max:
                score -= 3.0
                blockers.append(
                    _pick_lang(
                        norm_lang,
                        f"Moderate Li excess (N/P = {val:g}); tighten to <= {p.np_ratio_practical_max:g} for EV targets.",
                        f"锂过量程度中等（N/P = {val:g}）；面向 EV 目标需收紧至 <= {p.np_ratio_practical_max:g}。",
                        f"鋰過量程度中等（N/P = {val:g}）；面向 EV 目標須收緊至 <= {p.np_ratio_practical_max:g}。",
                    )
                )
            else:
                score -= 13.0
                blockers.append(
                    _pick_lang(
                        norm_lang,
                        f"Excessive Li reservoir (N/P = {val:g} > {p.np_ratio_borderline_max:g}) inflates inactive mass.",
                        f"锂储库过量（N/P = {val:g} > {p.np_ratio_borderline_max:g}），增加非活性物质质量。",
                        f"鋰儲庫過量（N/P = {val:g} > {p.np_ratio_borderline_max:g}），增加非活性物質質量。",
                    )
                )
        elif ev.best_li_thickness_um is not None:
            val = ev.best_li_thickness_um
            if val <= p.li_thickness_practical_max_um:
                score += 11.0
                strengths.append(
                    _pick_lang(
                        norm_lang,
                        f"Thin Li metal foil ({val:g} µm <= {p.li_thickness_practical_max_um:g} µm).",
                        f"锂金属箔较薄（{val:g} µm <= {p.li_thickness_practical_max_um:g} µm）。",
                        f"鋰金屬箔較薄（{val:g} µm <= {p.li_thickness_practical_max_um:g} µm）。",
                    )
                )
            elif val > p.li_thickness_borderline_max_um:
                score -= 12.0
                blockers.append(
                    _pick_lang(
                        norm_lang,
                        f"Thick Li foil ({val:g} µm > {p.li_thickness_borderline_max_um:g} µm) masks cycle-life decay.",
                        f"锂箔过厚（{val:g} µm > {p.li_thickness_borderline_max_um:g} µm），掩盖循环寿命衰减。",
                        f"鋰箔過厚（{val:g} µm > {p.li_thickness_borderline_max_um:g} µm），掩蓋循環壽命衰減。",
                    )
                )
    else:
        strengths.append(
            _pick_lang(
                norm_lang,
                "Conventional Li-ion architecture with mature electrode balancing.",
                "常规锂离子架构，电极配比技术成熟。",
                "常規鋰離子架構，電極配比技術成熟。",
            )
        )

    if ev.track != TechTrack.SSB:
        if ev.best_ec_ratio_g_Ah is not None:
            val = ev.best_ec_ratio_g_Ah
            if val <= p.ec_ratio_practical_max_g_Ah:
                score += 10.0
                strengths.append(
                    _pick_lang(
                        norm_lang,
                        f"Lean electrolyte ratio (E/C = {val:g} g/Ah <= {p.ec_ratio_practical_max_g_Ah:g}).",
                        f"注液系数较低（E/C = {val:g} g/Ah <= {p.ec_ratio_practical_max_g_Ah:g}）。",
                        f"注液係數較低（E/C = {val:g} g/Ah <= {p.ec_ratio_practical_max_g_Ah:g}）。",
                    )
                )
            elif val <= p.ec_ratio_borderline_max_g_Ah:
                score -= 2.0
                blockers.append(
                    _pick_lang(
                        norm_lang,
                        f"Borderline E/C ratio ({val:g} g/Ah); reduce to <= {p.ec_ratio_practical_max_g_Ah:g} g/Ah.",
                        f"注液系数（E/C）处于临界水平（{val:g} g/Ah）；需降至 <= {p.ec_ratio_practical_max_g_Ah:g} g/Ah。",
                        f"注液係數（E/C）處於臨界水平（{val:g} g/Ah）；須降至 <= {p.ec_ratio_practical_max_g_Ah:g} g/Ah。",
                    )
                )
            else:
                score -= 13.0
                blockers.append(
                    _pick_lang(
                        norm_lang,
                        f"Flooded electrolyte (E/C = {val:g} g/Ah > {p.ec_ratio_borderline_max_g_Ah:g}) degrades cell-level Wh/kg.",
                        f"电解液过量（E/C = {val:g} g/Ah > {p.ec_ratio_borderline_max_g_Ah:g}），降低电芯级 Wh/kg。",
                        f"電解液過量（E/C = {val:g} g/Ah > {p.ec_ratio_borderline_max_g_Ah:g}），降低電芯級 Wh/kg。",
                    )
                )
    else:
        if ev.best_stack_pressure_MPa is not None:
            val = ev.best_stack_pressure_MPa
            if val <= p.stack_pressure_practical_max_MPa:
                score += 8.0
                strengths.append(
                    _pick_lang(
                        norm_lang,
                        f"Pack-compatible low SSB stack pressure ({val:g} MPa <= {p.stack_pressure_practical_max_MPa:g}).",
                        f"SSB 堆叠压力低且与电池包兼容（{val:g} MPa <= {p.stack_pressure_practical_max_MPa:g}）。",
                        f"SSB 堆疊壓力低且與電池包兼容（{val:g} MPa <= {p.stack_pressure_practical_max_MPa:g}）。",
                    )
                )
            elif val <= p.stack_pressure_borderline_max_MPa:
                score -= 6.0
                blockers.append(
                    _pick_lang(
                        norm_lang,
                        f"Moderate stack pressure ({val:g} MPa) adds module fixture mass.",
                        f"堆叠压力中等（{val:g} MPa），增加模组夹持结构质量。",
                        f"堆疊壓力中等（{val:g} MPa），增加模組夾持結構質量。",
                    )
                )
            else:
                score -= 18.0
                blockers.append(
                    _pick_lang(
                        norm_lang,
                        f"Excessive SSB stack pressure ({val:g} MPa > {p.stack_pressure_borderline_max_MPa:g} MPa) prohibits EV/eVTOL packs.",
                        f"SSB 堆叠压力过高（{val:g} MPa > {p.stack_pressure_borderline_max_MPa:g} MPa），无法用于 EV/eVTOL 电池包。",
                        f"SSB 堆疊壓力過高（{val:g} MPa > {p.stack_pressure_borderline_max_MPa:g} MPa），無法用於 EV/eVTOL 電池包。",
                    )
                )

    if ev.best_separator_thickness_um is not None:
        val = ev.best_separator_thickness_um
        if val <= p.separator_thickness_practical_max_um:
            score += 6.0
            strengths.append(
                _pick_lang(
                    norm_lang,
                    f"Thin electrolyte/separator layer ({val:g} µm <= {p.separator_thickness_practical_max_um:g} µm).",
                    f"电解质 / 隔膜层较薄（{val:g} µm <= {p.separator_thickness_practical_max_um:g} µm）。",
                    f"電解質 / 隔膜層較薄（{val:g} µm <= {p.separator_thickness_practical_max_um:g} µm）。",
                )
            )
        elif val > p.separator_thickness_borderline_max_um:
            score -= 10.0
            blockers.append(
                _pick_lang(
                    norm_lang,
                    f"Thick electrolyte/separator ({val:g} µm > {p.separator_thickness_borderline_max_um:g} µm) penalizes Wh/L.",
                    f"电解质 / 隔膜过厚（{val:g} µm > {p.separator_thickness_borderline_max_um:g} µm），不利于 Wh/L。",
                    f"電解質 / 隔膜過厚（{val:g} µm > {p.separator_thickness_borderline_max_um:g} µm），不利於 Wh/L。",
                )
            )

    if ev.best_cell_format in (CellFormat.MULTI_LAYER_POUCH, CellFormat.CYLINDRICAL_PRISMATIC):
        score += 10.0
        strengths.append(
            _pick_lang(
                norm_lang,
                "Validated at commercial/multi-layer Ah-class cell format.",
                "已在商业化 / 多层安时级电芯规格上完成验证。",
                "已在商業化 / 多層安時級電芯規格上完成驗證。",
            )
        )
    elif ev.best_cell_format == CellFormat.SINGLE_LAYER_POUCH:
        score += 4.0
        blockers.append(
            _pick_lang(
                norm_lang,
                "Single-layer pouch validated; multi-layer stacked Ah-scale validation pending.",
                "单层软包已获验证；多层堆叠安时级验证尚待开展。",
                "單層軟包已獲驗證；多層堆疊安時級驗證尚待開展。",
            )
        )
    elif ev.best_cell_format in (CellFormat.COIN_FULL_CELL, CellFormat.SYMMETRIC_OR_HALF_CELL):
        score -= 10.0
        if ev.track == TechTrack.SSB:
            blockers.append(
                _pick_lang(
                    norm_lang,
                    "Coin/lab-cell proof only; SSB pouch energy density and stack expansion unproven.",
                    "仅有扣式电池 / 实验室电池验证；SSB 软包能量密度与堆叠膨胀尚未证实。",
                    "僅有鈕扣電池 / 實驗室電池驗證；SSB 軟包能量密度與堆疊膨脹尚未證實。",
                )
            )
        else:
            blockers.append(
                _pick_lang(
                    norm_lang,
                    "Coin/lab-cell proof only; pouch-level energy density and gassing unproven.",
                    "仅有扣式电池 / 实验室电池验证；软包级能量密度与产气情况尚未证实。",
                    "僅有鈕扣電池 / 實驗室電池驗證；軟包級能量密度與產氣情況尚未證實。",
                )
            )

    if ev.min_operating_temp_C is not None and ev.min_operating_temp_C >= p.operating_temp_elevated_gap_min_C:
        score -= 12.0
        blockers.append(
            _pick_lang(
                norm_lang,
                f"Elevated-temperature-only cycling ({ev.min_operating_temp_C:g} °C) unsuitable for ambient EV operation.",
                f"仅在高温下循环（{ev.min_operating_temp_C:g} °C），不适用于 EV 常温工况。",
                f"僅在高溫下循環（{ev.min_operating_temp_C:g} °C），不適用於 EV 常溫工況。",
            )
        )

    if _HIGH_ENERGY_RE.search(ev.corpus_text):
        score += 5.0
        strengths.append(
            _pick_lang(
                norm_lang,
                "High-energy chemistry signals (Ni-rich cathode / Li-metal / Si-C / high voltage).",
                "出现高能量密度化学体系信号（高镍正极 / 锂金属 / Si-C / 高电压）。",
                "出現高能量密度化學體系訊號（高鎳正極 / 鋰金屬 / Si-C / 高電壓）。",
            )
        )

    score = _apply_ip_modifier(ev, score, strengths, blockers, norm_lang, penalty=6.0)
    final_score = _clamp_score(score)
    fit_level = _score_to_fit_level(final_score)

    if not strengths:
        track_lbl = format_track_display(ev.track, norm_lang)
        strengths.append(
            _pick_lang(
                norm_lang,
                f"{track_lbl} offers a viable pathway toward high-energy cell architectures.",
                f"{track_lbl} 为通向高能量密度电芯架构提供了可行路径。",
                f"{track_lbl} 為通向高能量密度電芯架構提供了可行路徑。",
            )
        )
    if not blockers and ev.audit_count == 0:
        if ev.track == TechTrack.SSB:
            blockers.append(
                _pick_lang(
                    norm_lang,
                    (
                        f"No full-text practical-cell audit uploaded yet; verify areal loading "
                        f"(>= {p.areal_loading_practical_min:g} mAh/cm²), lean N/P, thin inorganic SE "
                        f"(<= {p.separator_thickness_practical_max_um:g} µm), and stack pressure "
                        f"(<= {p.stack_pressure_practical_max_MPa:g} MPa)."
                    ),
                    (
                        f"尚未上传全文实用化电芯审计；请核实面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）、"
                        f"低 N/P、薄无机固态电解质（<= {p.separator_thickness_practical_max_um:g} µm）"
                        f"与堆叠压力（<= {p.stack_pressure_practical_max_MPa:g} MPa）。"
                    ),
                    (
                        f"尚未上載全文實用化電芯審計；請核實面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）、"
                        f"低 N/P、薄無機固態電解質（<= {p.separator_thickness_practical_max_um:g} µm）"
                        f"與堆疊壓力（<= {p.stack_pressure_practical_max_MPa:g} MPa）。"
                    ),
                )
            )
        elif ev.track == TechTrack.CONVENTIONAL_LI:
            blockers.append(
                _pick_lang(
                    norm_lang,
                    (
                        f"No full-text practical-cell audit uploaded yet; verify areal loading "
                        f"(>= {p.areal_loading_practical_min:g} mAh/cm²) and lean E/C "
                        f"(<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah)."
                    ),
                    (
                        f"尚未上传全文实用化电芯审计；请核实面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）"
                        f"与低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）。"
                    ),
                    (
                        f"尚未上載全文實用化電芯審計；請核實面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）"
                        f"與低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）。"
                    ),
                )
            )
        else:
            blockers.append(
                _pick_lang(
                    norm_lang,
                    (
                        f"No full-text practical-cell audit uploaded yet; verify areal loading "
                        f"(>= {p.areal_loading_practical_min:g} mAh/cm²), lean N/P, and lean E/C "
                        f"(<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah)."
                    ),
                    (
                        f"尚未上传全文实用化电芯审计；请核实面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）、"
                        f"低 N/P 与低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）。"
                    ),
                    (
                        f"尚未上載全文實用化電芯審計；請核實面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）、"
                        f"低 N/P 與低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）。"
                    ),
                )
            )

    if fit_level == "strong":
        if ev.track == TechTrack.SSB:
            next_action = _pick_lang(
                norm_lang,
                (
                    f"Advance to multi-layer Ah SSB pouch benchmarking (350–400 Wh/kg target) under "
                    f"<= {p.stack_pressure_practical_max_MPa:g} MPa stack pressure & fast-charge evaluation."
                ),
                (
                    f"推进多层安时级 SSB 软包对标测试（目标 350–400 Wh/kg），"
                    f"堆叠压力 <= {p.stack_pressure_practical_max_MPa:g} MPa，并开展快充评估。"
                ),
                (
                    f"推進多層安時級 SSB 軟包對標測試（目標 350–400 Wh/kg），"
                    f"堆疊壓力 <= {p.stack_pressure_practical_max_MPa:g} MPa，並開展快充評估。"
                ),
            )
        else:
            next_action = _pick_lang(
                norm_lang,
                "Advance to multi-layer Ah pouch benchmarking (350–400 Wh/kg target) & fast-charge evaluation.",
                "推进多层安时级软包对标测试（目标 350–400 Wh/kg）与快充评估。",
                "推進多層安時級軟包對標測試（目標 350–400 Wh/kg）與快充評估。",
            )
    elif ev.track == TechTrack.SSB:
        next_action = _pick_lang(
            norm_lang,
            (
                f"Close practical areal loading (>= {p.areal_loading_practical_min:g} mAh/cm²), "
                f"lean N/P (<= {p.np_ratio_practical_max:g}), thin inorganic SE "
                f"(<= {p.separator_thickness_practical_max_um:g} µm), and low stack pressure "
                f"(<= {p.stack_pressure_practical_max_MPa:g} MPa) gaps in single-layer SSB pouch."
            ),
            (
                f"在单层 SSB 软包中缩小实用化面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）、"
                f"低 N/P（<= {p.np_ratio_practical_max:g}）、薄无机固态电解质（<= {p.separator_thickness_practical_max_um:g} µm）"
                f"与低堆叠压力（<= {p.stack_pressure_practical_max_MPa:g} MPa）方面的差距。"
            ),
            (
                f"在單層 SSB 軟包中收窄實用化面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）、"
                f"低 N/P（<= {p.np_ratio_practical_max:g}）、薄無機固態電解質（<= {p.separator_thickness_practical_max_um:g} µm）"
                f"與低堆疊壓力（<= {p.stack_pressure_practical_max_MPa:g} MPa）方面的差距。"
            ),
        )
    elif ev.track == TechTrack.CONVENTIONAL_LI:
        next_action = _pick_lang(
            norm_lang,
            (
                f"Close practical areal loading (>= {p.areal_loading_practical_min:g} mAh/cm²) "
                f"and lean E/C (<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah) gaps in single-layer pouch."
            ),
            (
                f"在单层软包中缩小实用化面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）"
                f"与低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）方面的差距。"
            ),
            (
                f"在單層軟包中收窄實用化面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）"
                f"與低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）方面的差距。"
            ),
        )
    else:
        next_action = _pick_lang(
            norm_lang,
            (
                f"Close practical areal loading (>= {p.areal_loading_practical_min:g} mAh/cm²), "
                f"lean N/P (<= {p.np_ratio_practical_max:g}), and lean E/C "
                f"(<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah) gaps in single-layer pouch."
            ),
            (
                f"在单层软包中缩小实用化面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）、"
                f"低 N/P（<= {p.np_ratio_practical_max:g}）与低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）方面的差距。"
            ),
            (
                f"在單層軟包中收窄實用化面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）、"
                f"低 N/P（<= {p.np_ratio_practical_max:g}）與低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）方面的差距。"
            ),
        )

    return ScenarioMatchScore(
        scenario=ApplicationScenario.HIGH_ENERGY_EV_EVTOL,
        scenario_label=label,
        fit_score=final_score,
        fit_level=fit_level,
        strengths=_dedupe_keep_order(strengths),
        blockers=_dedupe_keep_order(blockers),
        recommended_next_action=next_action,
    )


def _score_subzero_cold(ev: _AggregatedEvidence, lang: str) -> ScenarioMatchScore:
    norm_lang = _norm_lang(lang)
    p = ev.profile

    label = get_text(SCENARIO_I18N_KEYS[ApplicationScenario.SUBZERO_EXTREME_COLD], norm_lang)
    score = 44.0 if ev.track in (TechTrack.QSE_LMB, TechTrack.CONVENTIONAL_LI) else 32.0
    strengths: List[str] = []
    blockers: List[str] = []

    has_cold_proof = False
    if ev.min_cold_test_temp_C is not None:
        has_cold_proof = True
        val = ev.min_cold_test_temp_C
        if val <= -30.0:
            score += 34.0
            strengths.append(
                _pick_lang(
                    norm_lang,
                    f"Verified extreme sub-zero operation down to {val:g} °C.",
                    f"已验证可低至 {val:g} °C 的极端零下工况运行。",
                    f"已驗證可低至 {val:g} °C 的極端零下工況運行。",
                )
            )
        elif val <= -20.0:
            score += 26.0
            strengths.append(
                _pick_lang(
                    norm_lang,
                    f"Verified sub-zero cold operation at {val:g} °C (<= -20 °C target).",
                    f"已验证在 {val:g} °C 下的零下低温运行（达到 <= -20 °C 目标）。",
                    f"已驗證在 {val:g} °C 下的零下低溫運行（達到 <= -20 °C 目標）。",
                )
            )
        elif val <= 0.0:
            score += 14.0
            strengths.append(
                _pick_lang(
                    norm_lang,
                    f"Demonstrated cold testing at {val:g} °C.",
                    f"已展示 {val:g} °C 的低温测试结果。",
                    f"已展示 {val:g} °C 的低溫測試結果。",
                )
            )
    elif ev.min_operating_temp_C is not None and ev.min_operating_temp_C <= 0.0:
        has_cold_proof = True
        score += 24.0
        strengths.append(
            _pick_lang(
                norm_lang,
                f"Operates directly at sub-zero temperature ({ev.min_operating_temp_C:g} °C).",
                f"可直接在零下温度下运行（{ev.min_operating_temp_C:g} °C）。",
                f"可直接在零下溫度下運行（{ev.min_operating_temp_C:g} °C）。",
            )
        )

    if not has_cold_proof:
        if ev.min_operating_temp_C is not None and ev.min_operating_temp_C >= p.operating_temp_elevated_gap_min_C:
            score -= 26.0
            blockers.append(
                _pick_lang(
                    norm_lang,
                    (
                        f"Elevated-temperature-only testing ({ev.min_operating_temp_C:g} °C); "
                        "severe ionic transport freeze-out risk below 0 °C."
                    ),
                    f"仅在高温下测试（{ev.min_operating_temp_C:g} °C）；0 °C 以下存在离子传输严重冻结风险。",
                    f"僅在高溫下測試（{ev.min_operating_temp_C:g} °C）；0 °C 以下存在離子傳輸嚴重凍結風險。",
                )
            )
        elif ev.min_operating_temp_C is not None and ev.min_operating_temp_C > p.operating_temp_practical_max_C:
            score -= 14.0
            blockers.append(
                _pick_lang(
                    norm_lang,
                    f"Requires elevated operating temperature ({ev.min_operating_temp_C:g} °C) with no sub-zero evidence.",
                    f"需在高温下运行（{ev.min_operating_temp_C:g} °C），且无零下运行证据。",
                    f"須在高溫下運行（{ev.min_operating_temp_C:g} °C），且無零下運行證據。",
                )
            )
        elif ev.audit_count > 0:
            score -= 8.0
            blockers.append(
                _pick_lang(
                    norm_lang,
                    "No sub-zero (<= -20 °C) discharge or impedance validation reported in audited full text.",
                    "所审计全文中未报道零下（<= -20 °C）放电或阻抗验证。",
                    "所審計全文中未報道零下（<= -20 °C）放電或阻抗驗證。",
                )
            )
    elif ev.min_operating_temp_C is not None and ev.min_operating_temp_C <= p.operating_temp_practical_max_C:
        score += 4.0
        strengths.append(
            _pick_lang(
                norm_lang,
                "Supports wide-temperature operation including ambient room temperature.",
                "支持宽温域运行，涵盖常温工况。",
                "支援寬溫域運行，涵蓋常溫工況。",
            )
        )

    if ev.best_ionic_conductivity is not None:
        val = ev.best_ionic_conductivity
        if val >= 1.0:
            score += 10.0
            strengths.append(
                _pick_lang(
                    norm_lang,
                    f"High bulk ionic conductivity ({val:g} mS/cm) favors low-T kinetics.",
                    f"体相离子电导率高（{val:g} mS/cm），有利于低温动力学。",
                    f"體相離子電導率高（{val:g} mS/cm），有利於低溫動力學。",
                )
            )
        elif val >= 0.5:
            score += 5.0
            strengths.append(
                _pick_lang(
                    norm_lang,
                    f"Moderate ionic conductivity ({val:g} mS/cm).",
                    f"离子电导率中等（{val:g} mS/cm）。",
                    f"離子電導率中等（{val:g} mS/cm）。",
                )
            )
        else:
            score -= 10.0
            blockers.append(
                _pick_lang(
                    norm_lang,
                    f"Low ionic conductivity ({val:g} mS/cm < 0.5) restricts cold-cranking power.",
                    f"离子电导率偏低（{val:g} mS/cm < 0.5），限制低温启动功率。",
                    f"離子電導率偏低（{val:g} mS/cm < 0.5），限制低溫啟動功率。",
                )
            )

    if _COLD_RE.search(ev.corpus_text):
        score += 12.0
        strengths.append(
            _pick_lang(
                norm_lang,
                "Anti-freezing / weakly-solvating / sub-zero transport chemistry signals detected.",
                "检测到抗冻 / 弱溶剂化 / 零下传输化学体系信号。",
                "檢測到抗凍 / 弱溶劑化 / 零下傳輸化學體系訊號。",
            )
        )

    if ev.best_cell_format in (CellFormat.MULTI_LAYER_POUCH, CellFormat.CYLINDRICAL_PRISMATIC, CellFormat.SINGLE_LAYER_POUCH):
        score += 5.0
        strengths.append(
            _pick_lang(
                norm_lang,
                "Pouch/commercial cell format lowers thermal-mass extrapolation risk in cold chambers.",
                "软包 / 商业化电芯规格可降低低温箱中热质量外推风险。",
                "軟包 / 商業化電芯規格可降低低溫箱中熱質量外推風險。",
            )
        )

    if ev.best_stack_pressure_MPa is not None and ev.best_stack_pressure_MPa > p.stack_pressure_borderline_max_MPa:
        score -= 8.0
        blockers.append(
            _pick_lang(
                norm_lang,
                f"High stack pressure ({ev.best_stack_pressure_MPa:g} MPa) complicates thermal contraction management at low T.",
                f"堆叠压力偏高（{ev.best_stack_pressure_MPa:g} MPa），增加低温下热收缩管理难度。",
                f"堆疊壓力偏高（{ev.best_stack_pressure_MPa:g} MPa），增加低溫下熱收縮管理難度。",
            )
        )

    score = _apply_ip_modifier(ev, score, strengths, blockers, norm_lang, penalty=5.0)
    final_score = _clamp_score(score)
    fit_level = _score_to_fit_level(final_score)

    if not strengths:
        if ev.track == TechTrack.SSB:
            strengths.append(
                _pick_lang(
                    norm_lang,
                    "Candidate solid electrolyte can be screened for low-temperature bulk/grain-boundary transport and interfacial impedance.",
                    "可针对候选固态电解质的低温体相 / 晶界传输与界面阻抗开展筛选评估。",
                    "可針對候選固態電解質的低溫體相 / 晶界傳輸與界面阻抗開展篩選評估。",
                )
            )
        else:
            strengths.append(
                _pick_lang(
                    norm_lang,
                    "Candidate electrolyte chemistry can be screened for low-temperature desolvation barriers.",
                    "可针对候选电解质化学体系的低温去溶剂化能垒开展筛选评估。",
                    "可針對候選電解質化學體系的低溫去溶劑化能壘開展篩選評估。",
                )
            )
    if not blockers:
        if ev.track == TechTrack.SSB:
            blockers.append(
                _pick_lang(
                    norm_lang,
                    (
                        f"Validate sub-zero (-20 °C to -40 °C) interfacial impedance and solid-solid contact "
                        f"under <= {p.stack_pressure_practical_max_MPa:g} MPa stack pressure."
                    ),
                    f"验证零下（-20 °C 至 -40 °C）界面阻抗与固-固接触，堆叠压力 <= {p.stack_pressure_practical_max_MPa:g} MPa。",
                    f"驗證零下（-20 °C 至 -40 °C）界面阻抗與固-固接觸，堆疊壓力 <= {p.stack_pressure_practical_max_MPa:g} MPa。",
                )
            )
        else:
            blockers.append(
                _pick_lang(
                    norm_lang,
                    (
                        f"Validate cold-charge Li plating resistance at -20 °C to -40 °C under practical "
                        f"areal loading (>= {p.areal_loading_practical_min:g} mAh/cm²)."
                    ),
                    f"在实用化面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）条件下，验证 -20 °C 至 -40 °C 的低温充电抗析锂能力。",
                    f"在實用化面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）條件下，驗證 -20 °C 至 -40 °C 的低溫充電抗析鋰能力。",
                )
            )

    if fit_level in ("strong", "moderate"):
        if ev.track == TechTrack.SSB:
            next_action = _pick_lang(
                norm_lang,
                (
                    f"Run -30 °C / -40 °C rate-capability and interfacial impedance tests in a low-pressure "
                    f"(<= {p.stack_pressure_practical_max_MPa:g} MPa) single-layer SSB pouch."
                ),
                f"在低压（<= {p.stack_pressure_practical_max_MPa:g} MPa）单层 SSB 软包中开展 -30 °C / -40 °C 倍率性能与界面阻抗测试。",
                f"在低壓（<= {p.stack_pressure_practical_max_MPa:g} MPa）單層 SSB 軟包中開展 -30 °C / -40 °C 倍率性能與界面阻抗測試。",
            )
        else:
            next_action = _pick_lang(
                norm_lang,
                "Run -30 °C / -40 °C rate-capability and cold-charge plating tests in single-layer practical pouch.",
                "在单层实用化软包中开展 -30 °C / -40 °C 倍率性能与低温充电析锂测试。",
                "在單層實用化軟包中開展 -30 °C / -40 °C 倍率性能與低溫充電析鋰測試。",
            )
    elif ev.track == TechTrack.SSB:
        next_action = _pick_lang(
            norm_lang,
            "Measure sub-zero (-20 °C) solid-electrolyte ionic conductivity and cathode/SE interfacial Rct before pursuing cold-climate deployment.",
            "在推进寒区部署前，测定零下（-20 °C）固态电解质离子电导率与正极 / 固态电解质界面电荷转移电阻（Rct）。",
            "在推進寒區部署前，測定零下（-20 °C）固態電解質離子電導率與正極 / 固態電解質界面電荷轉移電阻（Rct）。",
        )
    else:
        next_action = _pick_lang(
            norm_lang,
            "Measure sub-zero ionic conductivity (-20 °C) and interfacial Rct before pursuing cold-climate deployment.",
            "在推进寒区部署前，测定零下（-20 °C）离子电导率与界面电荷转移电阻（Rct）。",
            "在推進寒區部署前，測定零下（-20 °C）離子電導率與界面電荷轉移電阻（Rct）。",
        )

    return ScenarioMatchScore(
        scenario=ApplicationScenario.SUBZERO_EXTREME_COLD,
        scenario_label=label,
        fit_score=final_score,
        fit_level=fit_level,
        strengths=_dedupe_keep_order(strengths),
        blockers=_dedupe_keep_order(blockers),
        recommended_next_action=next_action,
    )


def _score_high_safety_semi_solid(ev: _AggregatedEvidence, lang: str) -> ScenarioMatchScore:
    norm_lang = _norm_lang(lang)
    p = ev.profile

    label = get_text(SCENARIO_I18N_KEYS[ApplicationScenario.HIGH_SAFETY_SEMI_SOLID], norm_lang)
    if ev.track == TechTrack.QSE_LMB:
        score = 58.0
    elif ev.track == TechTrack.SSB:
        score = 54.0
    else:
        score = 38.0

    strengths: List[str] = []
    blockers: List[str] = []

    if ev.track == TechTrack.QSE_LMB:
        if ev.best_plasticizer_wt_pct is not None:
            val = ev.best_plasticizer_wt_pct
            if val <= p.plasticizer_practical_max_wt_pct:
                score += 18.0
                strengths.append(
                    _pick_lang(
                        norm_lang,
                        (
                            f"Low liquid plasticizer fraction ({val:g} wt% <= "
                            f"{p.plasticizer_practical_max_wt_pct:g} wt%) achieves true semi-solid safety."
                        ),
                        f"液态增塑剂占比低（{val:g} wt% <= {p.plasticizer_practical_max_wt_pct:g} wt%），可实现真正的半固态安全性能。",
                        f"液態增塑劑佔比低（{val:g} wt% <= {p.plasticizer_practical_max_wt_pct:g} wt%），可實現真正的半固態安全性能。",
                    )
                )
            elif val <= p.plasticizer_borderline_max_wt_pct:
                score += 4.0
                blockers.append(
                    _pick_lang(
                        norm_lang,
                        (
                            f"Borderline liquid plasticizer ({val:g} wt%); reduce to <= "
                            f"{p.plasticizer_practical_max_wt_pct:g} wt% for nail-penetration safety."
                        ),
                        f"液态增塑剂含量处于临界水平（{val:g} wt%）；为满足针刺安全需降至 <= {p.plasticizer_practical_max_wt_pct:g} wt%。",
                        f"液態增塑劑含量處於臨界水平（{val:g} wt%）；為滿足針刺安全須降至 <= {p.plasticizer_practical_max_wt_pct:g} wt%。",
                    )
                )
            else:
                score -= 22.0
                blockers.append(
                    _pick_lang(
                        norm_lang,
                        (
                            f"High liquid plasticizer ({val:g} wt% > "
                            f"{p.plasticizer_borderline_max_wt_pct:g} wt%) behaves like a flammable liquid electrolyte."
                        ),
                        f"液态增塑剂含量偏高（{val:g} wt% > {p.plasticizer_borderline_max_wt_pct:g} wt%），表现类似可燃液态电解液。",
                        f"液態增塑劑含量偏高（{val:g} wt% > {p.plasticizer_borderline_max_wt_pct:g} wt%），表現類似可燃液態電解液。",
                    )
                )
        elif ev.audit_count > 0:
            score -= 6.0
            blockers.append(
                _pick_lang(
                    norm_lang,
                    "Liquid plasticizer wt% omitted in full text; flammability reduction is unverified.",
                    "全文未报道液态增塑剂 wt%；可燃性降低效果未经验证。",
                    "全文未報道液態增塑劑 wt%；可燃性降低效果未經驗證。",
                )
            )
    elif ev.track == TechTrack.SSB:
        strengths.append(
            _pick_lang(
                norm_lang,
                "Inorganic solid electrolyte eliminates volatile organic liquid leakage.",
                "无机固态电解质可消除挥发性有机液体泄漏风险。",
                "無機固態電解質可消除揮發性有機液體洩漏風險。",
            )
        )
        if ev.best_stack_pressure_MPa is not None and ev.best_stack_pressure_MPa > p.stack_pressure_borderline_max_MPa:
            score -= 10.0
            blockers.append(
                _pick_lang(
                    norm_lang,
                    f"High stack pressure ({ev.best_stack_pressure_MPa:g} MPa) hinders safe module packaging.",
                    f"堆叠压力偏高（{ev.best_stack_pressure_MPa:g} MPa），制约模组安全封装。",
                    f"堆疊壓力偏高（{ev.best_stack_pressure_MPa:g} MPa），制約模組安全封裝。",
                )
            )
    else:
        if not _SAFETY_RE.search(ev.corpus_text):
            score -= 10.0
            blockers.append(
                _pick_lang(
                    norm_lang,
                    "Conventional liquid electrolyte lacks semi-solid / non-flammable safety architecture.",
                    "常规液态电解液缺乏半固态 / 不可燃安全架构。",
                    "常規液態電解液缺乏半固態 / 不可燃安全架構。",
                )
            )

    if ev.track != TechTrack.SSB and ev.best_ec_ratio_g_Ah is not None:
        val = ev.best_ec_ratio_g_Ah
        if val <= p.ec_ratio_practical_max_g_Ah:
            score += 8.0
            strengths.append(
                _pick_lang(
                    norm_lang,
                    f"Lean electrolyte inventory (E/C = {val:g} g/Ah) lowers thermal runaway fuel load.",
                    f"电解液用量低（E/C = {val:g} g/Ah），降低热失控可燃物负荷。",
                    f"電解液用量低（E/C = {val:g} g/Ah），降低熱失控可燃物負荷。",
                )
            )
        elif val > p.ec_ratio_borderline_max_g_Ah:
            score -= 14.0
            blockers.append(
                _pick_lang(
                    norm_lang,
                    (
                        f"Flooded electrolyte (E/C = {val:g} g/Ah > {p.ec_ratio_borderline_max_g_Ah:g}) "
                        "increases flammability & gassing hazard."
                    ),
                    f"电解液过量（E/C = {val:g} g/Ah > {p.ec_ratio_borderline_max_g_Ah:g}），增加可燃性与产气风险。",
                    f"電解液過量（E/C = {val:g} g/Ah > {p.ec_ratio_borderline_max_g_Ah:g}），增加可燃性與產氣風險。",
                )
            )

    if ev.best_separator_thickness_um is not None and ev.best_separator_thickness_um <= p.separator_thickness_practical_max_um:
        score += 5.0
        strengths.append(
            _pick_lang(
                norm_lang,
                f"Compact mechanical separator/electrolyte membrane ({ev.best_separator_thickness_um:g} µm).",
                f"薄型机械隔膜 / 电解质膜（{ev.best_separator_thickness_um:g} µm）。",
                f"薄型機械隔膜 / 電解質膜（{ev.best_separator_thickness_um:g} µm）。",
            )
        )

    if ev.best_cell_format in (CellFormat.MULTI_LAYER_POUCH, CellFormat.CYLINDRICAL_PRISMATIC):
        score += 10.0
        strengths.append(
            _pick_lang(
                norm_lang,
                "Multi-layer pouch / commercial cell format enables direct ARC and nail-penetration safety validation.",
                "多层软包 / 商业化电芯规格可直接开展 ARC 与针刺安全验证。",
                "多層軟包 / 商業化電芯規格可直接開展 ARC 與針刺安全驗證。",
            )
        )
    elif ev.best_cell_format == CellFormat.SINGLE_LAYER_POUCH:
        score += 4.0
    elif ev.best_cell_format in (CellFormat.COIN_FULL_CELL, CellFormat.SYMMETRIC_OR_HALF_CELL):
        score -= 10.0
        if ev.track == TechTrack.SSB:
            blockers.append(
                _pick_lang(
                    norm_lang,
                    "Coin/lab cell only; SSB pouch thermal abuse, nail penetration, and moisture/H₂S safety are unproven.",
                    "仅有扣式电池 / 实验室电池；SSB 软包的热滥用、针刺及水分 / H₂S 安全性尚未证实。",
                    "僅有鈕扣電池 / 實驗室電池；SSB 軟包的熱濫用、針刺及水分 / H₂S 安全性尚未證實。",
                )
            )
        else:
            blockers.append(
                _pick_lang(
                    norm_lang,
                    "Coin/lab cell only; pouch-level thermal runaway, gassing, and nail penetration are unproven.",
                    "仅有扣式电池 / 实验室电池；软包级热失控、产气与针刺表现尚未证实。",
                    "僅有鈕扣電池 / 實驗室電池；軟包級熱失控、產氣與針刺表現尚未證實。",
                )
            )

    if ev.min_operating_temp_C is not None and ev.min_operating_temp_C <= p.operating_temp_practical_max_C:
        score += 5.0
    elif ev.min_operating_temp_C is not None and ev.min_operating_temp_C >= p.operating_temp_elevated_gap_min_C:
        score -= 8.0
        blockers.append(
            _pick_lang(
                norm_lang,
                f"Requires elevated operating temperature ({ev.min_operating_temp_C:g} °C), narrowing thermal safety margin.",
                f"需在高温下运行（{ev.min_operating_temp_C:g} °C），压缩热安全裕度。",
                f"須在高溫下運行（{ev.min_operating_temp_C:g} °C），壓縮熱安全裕度。",
            )
        )

    if _SAFETY_RE.search(ev.corpus_text):
        score += 8.0
        strengths.append(
            _pick_lang(
                norm_lang,
                "Non-flammable / in-situ quasi-solid / thermal-safety design features reported.",
                "报道了不可燃 / 原位准固态 / 热安全设计特性。",
                "報道了不可燃 / 原位準固態 / 熱安全設計特性。",
            )
        )

    score = _apply_ip_modifier(ev, score, strengths, blockers, norm_lang, penalty=6.0)
    final_score = _clamp_score(score)
    fit_level = _score_to_fit_level(final_score)

    if not strengths:
        if ev.track == TechTrack.SSB:
            strengths.append(
                _pick_lang(
                    norm_lang,
                    "Inorganic solid-state architecture aligns with intrinsic safety-first screening.",
                    "无机固态架构契合以本征安全为先的筛选导向。",
                    "無機固態架構契合以本徵安全為先的篩選導向。",
                )
            )
        else:
            strengths.append(
                _pick_lang(
                    norm_lang,
                    "Candidate chemistry aligns with safety-first semi-solid screening.",
                    "候选化学体系契合以安全为先的半固态筛选导向。",
                    "候選化學體系契合以安全為先的半固態篩選導向。",
                )
            )
    if not blockers:
        if ev.track == TechTrack.SSB:
            blockers.append(
                _pick_lang(
                    norm_lang,
                    "Verify DSC/ARC thermal stability, nail-penetration / hot-box compliance, and moisture/H₂S release mitigation in SSB pouches.",
                    "在 SSB 软包中验证 DSC/ARC 热稳定性、针刺 / 热箱合规性，以及水分 / H₂S 释放抑制措施。",
                    "在 SSB 軟包中驗證 DSC/ARC 熱穩定性、針刺 / 熱箱合規性，以及水分 / H₂S 釋放抑制措施。",
                )
            )
        else:
            blockers.append(
                _pick_lang(
                    norm_lang,
                    "Verify DSC/ARC thermal onset temperature and pouch nail-penetration / hot-box compliance.",
                    "验证 DSC/ARC 起始放热温度与软包针刺 / 热箱合规性。",
                    "驗證 DSC/ARC 起始放熱溫度與軟包針刺 / 熱箱合規性。",
                )
            )

    if fit_level == "strong":
        if ev.track == TechTrack.SSB:
            next_action = _pick_lang(
                norm_lang,
                (
                    f"Execute SSB pouch-level ARC calorimetry, 130 °C hot-box, nail-penetration, "
                    f"and moisture/H₂S abuse safety qualification under <= {p.stack_pressure_practical_max_MPa:g} MPa stack pressure."
                ),
                (
                    f"在堆叠压力 <= {p.stack_pressure_practical_max_MPa:g} MPa 条件下，"
                    "完成 SSB 软包级 ARC 量热、130 °C 热箱、针刺及水分 / H₂S 滥用安全验证。"
                ),
                (
                    f"在堆疊壓力 <= {p.stack_pressure_practical_max_MPa:g} MPa 條件下，"
                    "完成 SSB 軟包級 ARC 量熱、130 °C 熱箱、針刺及水分 / H₂S 濫用安全驗證。"
                ),
            )
        else:
            next_action = _pick_lang(
                norm_lang,
                "Execute pouch-level ARC calorimetry, 130 °C hot-box, and nail-penetration safety qualification.",
                "完成软包级 ARC 量热、130 °C 热箱与针刺安全验证。",
                "完成軟包級 ARC 量熱、130 °C 熱箱與針刺安全驗證。",
            )
    elif ev.track == TechTrack.SSB:
        next_action = _pick_lang(
            norm_lang,
            (
                f"Reduce stack pressure (<= {p.stack_pressure_practical_max_MPa:g} MPa), "
                f"fabricate thin inorganic SE (<= {p.separator_thickness_practical_max_um:g} µm), "
                "and verify thermal/H₂S abuse safety in single-layer SSB pouch cells."
            ),
            (
                f"降低堆叠压力（<= {p.stack_pressure_practical_max_MPa:g} MPa）、"
                f"制备薄无机固态电解质（<= {p.separator_thickness_practical_max_um:g} µm），"
                "并在单层 SSB 软包电芯中验证热 / H₂S 滥用安全性。"
            ),
            (
                f"降低堆疊壓力（<= {p.stack_pressure_practical_max_MPa:g} MPa）、"
                f"製備薄無機固態電解質（<= {p.separator_thickness_practical_max_um:g} µm），"
                "並在單層 SSB 軟包電芯中驗證熱 / H₂S 濫用安全性。"
            ),
        )
    elif ev.track == TechTrack.CONVENTIONAL_LI:
        next_action = _pick_lang(
            norm_lang,
            (
                f"Validate flame-retardant electrolyte formulations in lean-E/C "
                f"(<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah) pouch cells with DSC/ARC thermal onset testing."
            ),
            (
                f"在低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）软包电芯中验证阻燃电解液配方，"
                "并开展 DSC/ARC 起始放热测试。"
            ),
            (
                f"在低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）軟包電芯中驗證阻燃電解液配方，"
                "並開展 DSC/ARC 起始放熱測試。"
            ),
        )
    else:
        next_action = _pick_lang(
            norm_lang,
            (
                f"Quantify liquid plasticizer (<= {p.plasticizer_practical_max_wt_pct:g} wt%) via TGA/DSC "
                f"and verify non-flammability in lean-E/C (<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah) pouch cells."
            ),
            (
                f"通过 TGA/DSC 定量测定液态增塑剂含量（<= {p.plasticizer_practical_max_wt_pct:g} wt%），"
                f"并在低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）软包电芯中验证不可燃性。"
            ),
            (
                f"透過 TGA/DSC 定量測定液態增塑劑含量（<= {p.plasticizer_practical_max_wt_pct:g} wt%），"
                f"並在低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）軟包電芯中驗證不可燃性。"
            ),
        )

    return ScenarioMatchScore(
        scenario=ApplicationScenario.HIGH_SAFETY_SEMI_SOLID,
        scenario_label=label,
        fit_score=final_score,
        fit_level=fit_level,
        strengths=_dedupe_keep_order(strengths),
        blockers=_dedupe_keep_order(blockers),
        recommended_next_action=next_action,
    )


def _score_long_life_ess(ev: _AggregatedEvidence, lang: str) -> ScenarioMatchScore:
    norm_lang = _norm_lang(lang)
    p = ev.profile

    label = get_text(SCENARIO_I18N_KEYS[ApplicationScenario.LONG_LIFE_ESS], norm_lang)
    if ev.track == TechTrack.CONVENTIONAL_LI:
        score = 54.0
    elif ev.track == TechTrack.QSE_LMB:
        score = 46.0
    else:
        score = 38.0

    strengths: List[str] = []
    blockers: List[str] = []

    if ev.best_cycle_life is not None:
        val = ev.best_cycle_life
        if val >= 2000:
            score += 22.0
            strengths.append(
                _pick_lang(
                    norm_lang,
                    f"Proven ultra-long cycle life ({val:,} cycles) suitable for grid ESS.",
                    f"已证实超长循环寿命（{val:,} 次循环），适用于电网 ESS。",
                    f"已證實超長循環壽命（{val:,} 次循環），適用於電網 ESS。",
                )
            )
        elif val >= 1000:
            score += 15.0
            strengths.append(
                _pick_lang(
                    norm_lang,
                    f"Strong cycle life demonstrated ({val:,} cycles).",
                    f"已展示优异循环寿命（{val:,} 次循环）。",
                    f"已展示優異循環壽命（{val:,} 次循環）。",
                )
            )
        elif val >= 500:
            score += 8.0
            strengths.append(
                _pick_lang(
                    norm_lang,
                    f"Moderate cycle life demonstrated ({val:,} cycles).",
                    f"已展示中等循环寿命（{val:,} 次循环）。",
                    f"已展示中等循環壽命（{val:,} 次循環）。",
                )
            )
        elif val < 200:
            score -= 10.0
            blockers.append(
                _pick_lang(
                    norm_lang,
                    f"Short demonstrated cycling ({val} cycles) is far below multi-thousand-cycle ESS targets.",
                    f"已展示的循环次数偏少（{val} 次循环），远低于数千次循环的 ESS 目标。",
                    f"已展示的循環次數偏少（{val} 次循環），遠低於數千次循環的 ESS 目標。",
                )
            )

    if ev.best_coulombic_efficiency is not None:
        val = ev.best_coulombic_efficiency
        if val >= 99.8:
            score += 10.0
            strengths.append(
                _pick_lang(
                    norm_lang,
                    f"High average Coulombic efficiency ({val:.2f}% >= 99.8%).",
                    f"平均库仑效率高（{val:.2f}% >= 99.8%）。",
                    f"平均庫侖效率高（{val:.2f}% >= 99.8%）。",
                )
            )
        elif val >= 99.5:
            score += 5.0
            strengths.append(
                _pick_lang(
                    norm_lang,
                    f"Solid Coulombic efficiency ({val:.2f}%).",
                    f"库仑效率稳健（{val:.2f}%）。",
                    f"庫侖效率穩健（{val:.2f}%）。",
                )
            )
        elif val < 98.5:
            score -= 12.0
            blockers.append(
                _pick_lang(
                    norm_lang,
                    f"Low Coulombic efficiency ({val:.2f}% < 98.5%) prevents long-life ESS operation.",
                    f"库仑效率偏低（{val:.2f}% < 98.5%），无法满足长寿命 ESS 运行要求。",
                    f"庫侖效率偏低（{val:.2f}% < 98.5%），無法滿足長壽命 ESS 運行要求。",
                )
            )

    if ev.best_capacity_retention is not None and ev.best_capacity_retention >= 85.0:
        score += 5.0
        strengths.append(
            _pick_lang(
                norm_lang,
                f"High capacity retention ({ev.best_capacity_retention:g}%).",
                f"容量保持率高（{ev.best_capacity_retention:g}%）。",
                f"容量保持率高（{ev.best_capacity_retention:g}%）。",
            )
        )

    if _ESS_RE.search(ev.corpus_text):
        score += 12.0
        strengths.append(
            _pick_lang(
                norm_lang,
                "Cost-effective, durable ESS-compatible chemistry signals (LFP / graphite / long-life).",
                "出现高性价比、耐久且与 ESS 兼容的化学体系信号（LFP / 石墨 / 长寿命）。",
                "出現高性價比、耐久且與 ESS 兼容的化學體系訊號（LFP / 石墨 / 長壽命）。",
            )
        )

    if ev.best_cell_format in (CellFormat.CYLINDRICAL_PRISMATIC, CellFormat.MULTI_LAYER_POUCH):
        score += 10.0
        strengths.append(
            _pick_lang(
                norm_lang,
                "Demonstrated in scalable prismatic/cylindrical or multi-layer Ah pouch format.",
                "已在可规模化的方形 / 圆柱或多层安时级软包规格上得到验证。",
                "已在可規模化的方形 / 圓柱或多層安時級軟包規格上得到驗證。",
            )
        )
    elif ev.best_cell_format in (CellFormat.COIN_FULL_CELL, CellFormat.SYMMETRIC_OR_HALF_CELL):
        score -= 10.0
        blockers.append(
            _pick_lang(
                norm_lang,
                "Coin/lab cell only; calendar aging and large-format ESS cycle durability unproven.",
                "仅有扣式电池 / 实验室电池；日历老化与大规格 ESS 循环耐久性尚未证实。",
                "僅有鈕扣電池 / 實驗室電池；日曆老化與大規格 ESS 循環耐久性尚未證實。",
            )
        )

    if ev.best_stack_pressure_MPa is not None:
        val = ev.best_stack_pressure_MPa
        if val > p.stack_pressure_borderline_max_MPa:
            score -= 22.0
            blockers.append(
                _pick_lang(
                    norm_lang,
                    f"High stack pressure ({val:g} MPa) is economically unviable for containerized ESS racks.",
                    f"堆叠压力过高（{val:g} MPa），对集装箱式 ESS 机架而言经济上不可行。",
                    f"堆疊壓力過高（{val:g} MPa），對貨櫃式 ESS 機架而言經濟上不可行。",
                )
            )
        elif val > p.stack_pressure_practical_max_MPa:
            score -= 10.0
            blockers.append(
                _pick_lang(
                    norm_lang,
                    f"Elevated stack pressure ({val:g} MPa) adds ESS pack cost.",
                    f"堆叠压力偏高（{val:g} MPa），增加 ESS 电池包成本。",
                    f"堆疊壓力偏高（{val:g} MPa），增加 ESS 電池包成本。",
                )
            )

    if ev.min_operating_temp_C is not None and ev.min_operating_temp_C >= p.operating_temp_elevated_gap_min_C:
        score -= 16.0
        blockers.append(
            _pick_lang(
                norm_lang,
                f"Requires heated operation ({ev.min_operating_temp_C:g} °C), creating parasitic ESS energy loss.",
                f"需加热运行（{ev.min_operating_temp_C:g} °C），造成 ESS 寄生能耗损失。",
                f"須加熱運行（{ev.min_operating_temp_C:g} °C），造成 ESS 寄生能耗損失。",
            )
        )
    elif ev.min_operating_temp_C is not None and ev.min_operating_temp_C <= p.operating_temp_practical_max_C:
        score += 4.0

    if ev.best_np_ratio is not None and ev.best_np_ratio > p.np_ratio_borderline_max:
        score -= 8.0
        blockers.append(
            _pick_lang(
                norm_lang,
                f"Excessive Li metal (N/P = {ev.best_np_ratio:g}) raises BoM cost and masks calendar fade.",
                f"锂金属过量（N/P = {ev.best_np_ratio:g}），推高 BoM 成本并掩盖日历衰减。",
                f"鋰金屬過量（N/P = {ev.best_np_ratio:g}），推高 BoM 成本並掩蓋日曆衰減。",
            )
        )
    elif (
        ev.best_np_ratio is None
        and ev.best_li_thickness_um is not None
        and ev.best_li_thickness_um > p.li_thickness_borderline_max_um
    ):
        score -= 8.0
        blockers.append(
            _pick_lang(
                norm_lang,
                (
                    f"Thick Li foil ({ev.best_li_thickness_um:g} µm > {p.li_thickness_borderline_max_um:g} µm) "
                    "raises BoM cost and masks calendar fade."
                ),
                f"锂箔过厚（{ev.best_li_thickness_um:g} µm > {p.li_thickness_borderline_max_um:g} µm），推高 BoM 成本并掩盖日历衰减。",
                f"鋰箔過厚（{ev.best_li_thickness_um:g} µm > {p.li_thickness_borderline_max_um:g} µm），推高 BoM 成本並掩蓋日曆衰減。",
            )
        )

    if ev.track != TechTrack.SSB and ev.best_ec_ratio_g_Ah is not None and ev.best_ec_ratio_g_Ah <= p.ec_ratio_practical_max_g_Ah:
        score += 5.0

    score = _apply_ip_modifier(ev, score, strengths, blockers, norm_lang, penalty=6.0)
    final_score = _clamp_score(score)
    fit_level = _score_to_fit_level(final_score)

    if not strengths:
        strengths.append(
            _pick_lang(
                norm_lang,
                "Room-temperature electrochemical operation can be evaluated against stationary ESS benchmarks.",
                "常温基础电化学性能可对照固定式 ESS 基准开展评估。",
                "常溫基礎電化學性能可對照固定式 ESS 基準開展評估。",
            )
        )
    if not blockers:
        blockers.append(
            _pick_lang(
                norm_lang,
                "Validate 45 °C accelerated calendar aging and $/kWh BoM competitiveness against LFP baselines.",
                "需验证 45 °C 加速日历老化及 $/kWh BoM 相对 LFP 基准的竞争力。",
                "須驗證 45 °C 加速日曆老化及 $/kWh BoM 相對 LFP 基準的競爭力。",
            )
        )

    if fit_level == "strong":
        next_action = _pick_lang(
            norm_lang,
            "Benchmark 1,000+ cycle durability, 45 °C calendar aging, and $/kWh BoM against commercial LFP ESS cells.",
            "对标商用 LFP ESS 电芯，测评 1,000 次以上循环耐久性、45 °C 日历老化及 $/kWh BoM。",
            "對標商用 LFP ESS 電芯，評估 1,000 次以上循環耐久性、45 °C 日曆老化及 $/kWh BoM。",
        )
    elif ev.track == TechTrack.SSB:
        next_action = _pick_lang(
            norm_lang,
            (
                f"Demonstrate >= 99.8% CE, <= {p.stack_pressure_practical_max_MPa:g} MPa stack pressure, "
                "ambient-temperature cycling, and cost-competitive inorganic SE BoM."
            ),
            f"实现 >= 99.8% CE、<= {p.stack_pressure_practical_max_MPa:g} MPa 堆叠压力、常温循环，以及具成本竞争力的无机固态电解质 BoM。",
            f"實現 >= 99.8% CE、<= {p.stack_pressure_practical_max_MPa:g} MPa 堆疊壓力、常溫循環，以及具成本競爭力的無機固態電解質 BoM。",
        )
    elif ev.track == TechTrack.CONVENTIONAL_LI:
        next_action = _pick_lang(
            norm_lang,
            (
                f"Demonstrate >= 99.8% CE, lean E/C (<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah), "
                "45 °C calendar stability, and cost-competitive LFP/electrolyte BoM."
            ),
            f"实现 >= 99.8% CE、低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）、45 °C 日历稳定性，以及具成本竞争力的 LFP / 电解液 BoM。",
            f"實現 >= 99.8% CE、低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）、45 °C 日曆穩定性，以及具成本競爭力的 LFP / 電解液 BoM。",
        )
    else:
        next_action = _pick_lang(
            norm_lang,
            (
                f"Demonstrate >= 99.8% CE, lean E/C (<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah), "
                "ambient cycling, and cost-competitive cathode/electrolyte BoM."
            ),
            f"实现 >= 99.8% CE、低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）、常温循环，以及具成本竞争力的正极 / 电解质 BoM。",
            f"實現 >= 99.8% CE、低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）、常溫循環，以及具成本競爭力的正極 / 電解質 BoM。",
        )

    return ScenarioMatchScore(
        scenario=ApplicationScenario.LONG_LIFE_ESS,
        scenario_label=label,
        fit_score=final_score,
        fit_level=fit_level,
        strengths=_dedupe_keep_order(strengths),
        blockers=_dedupe_keep_order(blockers),
        recommended_next_action=next_action,
    )


def match_application_scenarios(
    track: TechTrack | str = TechTrack.QSE_LMB,
    *,
    technology_topic: str = "",
    reality_audits: Sequence[RealityAuditReport] = (),
    shortlisted_papers: Sequence[LiteratureScoutEntry] = (),
    patent_summary: Optional[PatentLandscapeSummary] = None,
    benchmark_profile: Optional[BenchmarkThresholdProfile] = None,
    lang: str = "en",
) -> List[ScenarioMatchScore]:
    """
    Score a scouted technology across all 4 industrial application scenarios and
    return `ScenarioMatchScore` objects sorted by descending `fit_score`.
    """
    resolved_track = TechTrack.coerce(track)
    norm_lang = _norm_lang(lang)
    ev = _aggregate_evidence(
        resolved_track,
        technology_topic=technology_topic,
        shortlisted_papers=shortlisted_papers,
        reality_audits=reality_audits,
        patent_summary=patent_summary,
        benchmark_profile=benchmark_profile,
        lang=norm_lang,
    )
    scores = [
        _score_ev_evtol(ev, norm_lang),
        _score_subzero_cold(ev, norm_lang),
        _score_high_safety_semi_solid(ev, norm_lang),
        _score_long_life_ess(ev, norm_lang),
    ]
    scores.sort(key=lambda s: (-s.fit_score, s.scenario.value))
    return scores


# =============================================================================
# 2. 3-Stage Coin -> Single-Layer Pouch -> Multi-Layer Pouch/JDP Gate Builder
# =============================================================================


def _find_flagged_items(
    ev: _AggregatedEvidence,
    metric_key: str,
    lang: str = "en",
) -> Tuple[Optional[MetricAuditItem], Optional[str]]:
    """
    Return the highest-severity flagged MetricAuditItem for `metric_key`
    (LAB_GAP > OMITTED > BORDERLINE) and a human-readable link string.
    """
    items = ev.metric_items.get(metric_key, [])
    if not items:
        return None, None

    severity = {
        AuditStatus.LAB_GAP: 3,
        AuditStatus.OMITTED: 2,
        AuditStatus.BORDERLINE: 1,
        AuditStatus.PRACTICAL: 0,
        AuditStatus.NOT_APPLICABLE: 0,
    }
    worst = max(items, key=lambda it: severity.get(it.status, 0))
    if severity.get(worst.status, 0) == 0:
        return None, None

    norm_lang = _norm_lang(lang)
    if norm_lang in ("zh", "zh-HK"):
        status_tag = {
            AuditStatus.LAB_GAP: _pick_lang(
                norm_lang,
                "Tab 2 Confirmed Lab-Gap",
                "标签页 2 已确认产业差距",
                "分頁 2 已確認產業差距",
            ),
            AuditStatus.OMITTED: _pick_lang(
                norm_lang,
                "Tab 2 Omitted in Full Text",
                "标签页 2 全文未报道",
                "分頁 2 全文未報道",
            ),
            AuditStatus.BORDERLINE: _pick_lang(
                norm_lang,
                "Tab 2 Borderline/Caution",
                "标签页 2 临界 / 需关注",
                "分頁 2 臨界 / 須關注",
            ),
        }[worst.status]
        metric_label = _localize_metric_label(worst.metric_key, worst.metric_label, norm_lang)
        val_disp = _localize_value_display(worst, norm_lang)
        tgt_disp = _localize_target_benchmark(worst.metric_key, ev.profile, worst.target_benchmark, norm_lang)
        link = _pick_lang(
            norm_lang,
            f"{status_tag} — {worst.metric_label}: {worst.value_display} (target {worst.target_benchmark})",
            f"{status_tag} — {metric_label}：{val_disp}（目标 {tgt_disp}）",
            f"{status_tag} — {metric_label}：{val_disp}（目標 {tgt_disp}）",
        )
        return worst, link

    status_tag = {
        AuditStatus.LAB_GAP: "Tab 2 Confirmed Lab-Gap",
        AuditStatus.OMITTED: "Tab 2 Omitted in Full Text",
        AuditStatus.BORDERLINE: "Tab 2 Borderline/Caution",
    }[worst.status]
    link = f"{status_tag} — {worst.metric_label}: {worst.value_display} (target {worst.target_benchmark})"
    return worst, link


def _assign_gate_ids(stage_num: int, gates: List[ValidationGate]) -> List[ValidationGate]:
    out: List[ValidationGate] = []
    for idx, gate in enumerate(gates, start=1):
        out.append(gate.model_copy(update={"gate_id": f"G{stage_num}.{idx}"}))
    return out


def _determine_overall_recommendation(
    ev: _AggregatedEvidence,
    scenario_matches: Sequence[ScenarioMatchScore],
    lang: str = "en",
) -> str:
    norm_lang = _norm_lang(lang)
    top_fit = scenario_matches[0].fit_score if scenario_matches else 50.0
    high_ip = len(ev.high_risk_claims)

    if ev.audit_count == 0:
        if high_ip > 0:
            return _pick_lang(
                norm_lang,
                "Conditional Go — Complete Tab 2 Full-Text Audit & Claim 1 FTO Clearance",
                "有条件推进 — 完成标签页 2 全文审计与权利要求 1 FTO 排查",
                "有條件推進 — 完成分頁 2 全文審計與權利要求 1 FTO 排查",
            )
        return _pick_lang(
            norm_lang,
            "Conditional Go — Run Stage 1 Coin-Cell Baseline & Full-Text Audit",
            "有条件推进 — 开展第 1 阶段扣式电池基线测试与全文审计",
            "有條件推進 — 開展第 1 階段鈕扣電池基線測試與全文審計",
        )

    avg_readiness = ev.avg_readiness or 0.0
    if avg_readiness >= 75.0 and ev.total_lab_gaps == 0 and high_ip == 0 and top_fit >= 75.0:
        return _pick_lang(
            norm_lang,
            "Proceed to Pilot / JDP Evaluation — Practical Benchmarks Met",
            "推进至中试 / JDP 评估 — 实用化基准已达标",
            "推進至中試 / JDP 評估 — 實用化基準已達標",
        )
    if avg_readiness < 40.0 or (ev.total_lab_gaps >= 4 and high_ip > 0):
        return _pick_lang(
            norm_lang,
            "Hold — High Lab-to-Commercial Gap & IP Risk; Execute Stage 1 Gate First",
            "暂缓 — 实验室与产业差距大且知识产权风险高；须先执行第 1 阶段关卡",
            "暫緩 — 實驗室與產業差距大且知識產權風險高；須先執行第 1 階段關卡",
        )
    if high_ip > 0:
        return _pick_lang(
            norm_lang,
            "Conditional Go — Validate Flagged Practical Gaps & Claim 1 FTO Design-Around",
            "有条件推进 — 验证已标记的实用化差距并完成权利要求 1 FTO 规避设计",
            "有條件推進 — 驗證已標記的實用化差距並完成權利要求 1 FTO 迴避設計",
        )
    return _pick_lang(
        norm_lang,
        "Conditional Go — Validate Flagged Practical Gaps Before Pouch Scale-Up",
        "有条件推进 — 在软包放大前验证已标记的实用化差距",
        "有條件推進 — 在軟包放大前驗證已標記的實用化差距",
    )


def build_validation_roadmap(
    technology_name: str,
    track: TechTrack | str = TechTrack.QSE_LMB,
    *,
    reality_audits: Sequence[RealityAuditReport] = (),
    patent_summary: Optional[PatentLandscapeSummary] = None,
    shortlisted_papers: Sequence[LiteratureScoutEntry] = (),
    scenario_matches: Optional[Sequence[ScenarioMatchScore]] = None,
    benchmark_profile: Optional[BenchmarkThresholdProfile] = None,
    lang: str = "en",
) -> ValidationRoadmap:
    """
    Generate a 3-stage Coin -> Single-Layer Pouch -> Multi-Layer Pouch/JDP Go/No-Go
    validation roadmap auto-populated from Tab 2 gaps/omissions and Tab 3 IP findings.
    """
    resolved_track = TechTrack.coerce(track)
    norm_lang = _norm_lang(lang)
    is_cjk = norm_lang in ("zh", "zh-HK")
    applicable = set(get_applicable_metrics(resolved_track))
    ev = _aggregate_evidence(
        resolved_track,
        technology_topic=technology_name,
        shortlisted_papers=shortlisted_papers,
        reality_audits=reality_audits,
        patent_summary=patent_summary,
        benchmark_profile=benchmark_profile,
        lang=norm_lang,
    )
    p = ev.profile
    ev_high_loading = round(p.areal_loading_practical_min + 1.0, 2)

    stage1_name = get_text("stage_1_title", norm_lang)
    stage2_name = get_text("stage_2_title", norm_lang)
    stage3_name = get_text("stage_3_title", norm_lang)

    stage_1: List[ValidationGate] = []
    stage_2: List[ValidationGate] = []
    stage_3: List[ValidationGate] = []

    # -------------------------------------------------------------------------
    # Stage 1: Material & Coin-Cell Screening (from Tab 2 & Tab 3 gaps)
    # -------------------------------------------------------------------------
    if "liquid_plasticizer" in applicable:
        item, link = _find_flagged_items(ev, "liquid_plasticizer", norm_lang)
        if item is not None:
            plas_nogo = round((p.plasticizer_practical_max_wt_pct + p.plasticizer_borderline_max_wt_pct) / 2.0, 1)
            stage_1.append(
                ValidationGate(
                    gate_id="G1.tmp",
                    stage_number=1,
                    stage_name=stage1_name,
                    test_objective=_pick_lang(
                        norm_lang,
                        "Verify low liquid plasticizer content & gel immobilization (TGA/DSC + leakage press test)",
                        "验证低液态增塑剂含量与凝胶固定化效果（TGA/DSC + 加压渗漏测试）",
                        "驗證低液態增塑劑含量與凝膠固定化效果（TGA/DSC + 加壓滲漏測試）",
                    ),
                    target_metric=_pick_lang(
                        norm_lang,
                        "Liquid plasticizer fraction (wt%) & RT ionic conductivity (mS/cm)",
                        "液态增塑剂质量分数（wt%）与室温离子电导率（mS/cm）",
                        "液態增塑劑質量分數（wt%）與室溫離子電導率（mS/cm）",
                    ),
                    go_criterion=_pick_lang(
                        norm_lang,
                        (
                            f"Liquid plasticizer <= {p.plasticizer_practical_max_wt_pct:g} wt%, zero liquid "
                            "exudation under 1 MPa press, ionic conductivity >= 0.8 mS/cm at 25 °C"
                        ),
                        f"液态增塑剂 <= {p.plasticizer_practical_max_wt_pct:g} wt%，在 1 MPa 加压下无液体渗出，25 °C 时离子电导率 >= 0.8 mS/cm",
                        f"液態增塑劑 <= {p.plasticizer_practical_max_wt_pct:g} wt%，在 1 MPa 加壓下無液體滲出，25 °C 時離子電導率 >= 0.8 mS/cm",
                    ),
                    no_go_trigger=_pick_lang(
                        norm_lang,
                        (
                            f"Liquid plasticizer > {plas_nogo:g} wt% required for RT cycling "
                            "or visible free-liquid phase separation"
                        ),
                        f"室温循环需液态增塑剂 > {plas_nogo:g} wt%，或出现可见游离液相分离",
                        f"室溫循環需液態增塑劑 > {plas_nogo:g} wt%，或出現可見游離液相分離",
                    ),
                    linked_gap_or_omission=link,
                    estimated_duration_weeks=3,
                )
            )

    if "operating_temp" in applicable:
        item, link = _find_flagged_items(ev, "operating_temp", norm_lang)
        if item is not None:
            is_ssb = resolved_track == TechTrack.SSB
            stage_1.append(
                ValidationGate(
                    gate_id="G1.tmp",
                    stage_number=1,
                    stage_name=stage1_name,
                    test_objective=_pick_lang(
                        norm_lang,
                        "Validate ambient room-temperature (25 °C) cycling & interfacial impedance without external heating",
                        "验证无需外部加热的常温（25 °C）循环性能与界面阻抗",
                        "驗證無須外部加熱的常溫（25 °C）循環性能與界面阻抗",
                    ),
                    target_metric=_pick_lang(
                        norm_lang,
                        "Operating temperature (°C) & 25 °C area-specific resistance (Ohm·cm²)",
                        "工作温度（°C）与 25 °C 面比电阻（Ohm·cm²）",
                        "工作溫度（°C）與 25 °C 面比電阻（Ohm·cm²）",
                    ),
                    go_criterion=(
                        _pick_lang(
                            norm_lang,
                            (
                                f"Stable 0.5 C pressurized lab full-cell cycling at "
                                f"<= {p.operating_temp_practical_max_C:g} °C (25 °C RT) with >= 85% retention over "
                                "100 cycles and ASR <= 50 Ohm·cm²"
                            ),
                            (
                                f"在 <= {p.operating_temp_practical_max_C:g} °C（25 °C 室温）下，加压实验室全电池以 0.5 C 稳定循环，"
                                "100 次循环容量保持率 >= 85%，且 ASR <= 50 Ohm·cm²"
                            ),
                            (
                                f"在 <= {p.operating_temp_practical_max_C:g} °C（25 °C 室溫）下，加壓實驗室全電池以 0.5 C 穩定循環，"
                                "100 次循環容量保持率 >= 85%，且 ASR <= 50 Ohm·cm²"
                            ),
                        )
                        if is_ssb
                        else _pick_lang(
                            norm_lang,
                            (
                                f"Stable 0.5 C coin full-cell cycling at "
                                f"<= {p.operating_temp_practical_max_C:g} °C (25 °C RT) with >= 85% retention over "
                                "100 cycles and ASR <= 50 Ohm·cm²"
                            ),
                            (
                                f"在 <= {p.operating_temp_practical_max_C:g} °C（25 °C 室温）下，扣式全电池以 0.5 C 稳定循环，"
                                "100 次循环容量保持率 >= 85%，且 ASR <= 50 Ohm·cm²"
                            ),
                            (
                                f"在 <= {p.operating_temp_practical_max_C:g} °C（25 °C 室溫）下，鈕扣全電池以 0.5 C 穩定循環，"
                                "100 次循環容量保持率 >= 85%，且 ASR <= 50 Ohm·cm²"
                            ),
                        )
                    ),
                    no_go_trigger=_pick_lang(
                        norm_lang,
                        (
                            f"Cell fails to cycle at 25 °C or requires >= {p.operating_temp_borderline_max_C:g} °C "
                            "heating to sustain 0.2 C capacity"
                        ),
                        f"电芯无法在 25 °C 下循环，或需加热至 >= {p.operating_temp_borderline_max_C:g} °C 才能维持 0.2 C 容量",
                        f"電芯無法在 25 °C 下循環，或須加熱至 >= {p.operating_temp_borderline_max_C:g} °C 才能維持 0.2 C 容量",
                    ),
                    linked_gap_or_omission=link,
                    estimated_duration_weeks=4,
                )
            )

    if "separator_thickness" in applicable:
        item, link = _find_flagged_items(ev, "separator_thickness", norm_lang)
        if item is not None:
            is_ssb = resolved_track == TechTrack.SSB
            sep_max = p.separator_thickness_practical_max_um
            sep_bdr = p.separator_thickness_borderline_max_um
            stretch_suffix = (
                _pick_lang(
                    norm_lang,
                    " (stretch <= 30 µm)",
                    "（挑战目标 <= 30 µm）",
                    "（挑戰目標 <= 30 µm）",
                )
                if sep_max > 30.0
                else ""
            )
            stage_1.append(
                ValidationGate(
                    gate_id="G1.tmp",
                    stage_number=1,
                    stage_name=stage1_name,
                    test_objective=(
                        _pick_lang(
                            norm_lang,
                            "Fabricate thin, dense, pin-hole-free inorganic solid electrolyte layer and verify mechanical integrity",
                            "制备薄而致密、无针孔的无机固态电解质层，并验证其机械完整性",
                            "製備薄而緻密、無針孔的無機固態電解質層，並驗證其機械完整性",
                        )
                        if is_ssb
                        else _pick_lang(
                            norm_lang,
                            "Fabricate thin, pin-hole-free electrolyte/separator membrane and verify mechanical integrity",
                            "制备薄型无针孔的电解质 / 隔膜，并验证其机械完整性",
                            "製備薄型無針孔的電解質 / 隔膜，並驗證其機械完整性",
                        )
                    ),
                    target_metric=(
                        _pick_lang(
                            norm_lang,
                            "Inorganic solid electrolyte thickness (µm) & short-circuit yield (%)",
                            "无机固态电解质厚度（µm）与无短路良率（%）",
                            "無機固態電解質厚度（µm）與無短路良率（%）",
                        )
                        if is_ssb
                        else _pick_lang(
                            norm_lang,
                            "Electrolyte / separator thickness (µm) & short-circuit yield (%)",
                            "电解质 / 隔膜厚度（µm）与无短路良率（%）",
                            "電解質 / 隔膜厚度（µm）與無短路良率（%）",
                        )
                    ),
                    go_criterion=(
                        _pick_lang(
                            norm_lang,
                            (
                                f"Uniform inorganic SE layer thickness <= {sep_max:g} µm"
                                f"{stretch_suffix} with >= 90% cell assembly yield without micro-shorts"
                            ),
                            f"无机固态电解质层厚度均匀且 <= {sep_max:g} µm{stretch_suffix}，电芯组装良率 >= 90% 且无微短路",
                            f"無機固態電解質層厚度均勻且 <= {sep_max:g} µm{stretch_suffix}，電芯組裝良率 >= 90% 且無微短路",
                        )
                        if is_ssb
                        else _pick_lang(
                            norm_lang,
                            (
                                f"Uniform membrane thickness <= {sep_max:g} µm"
                                f"{stretch_suffix} with >= 90% cell assembly yield without micro-shorts"
                            ),
                            f"膜层厚度均匀且 <= {sep_max:g} µm{stretch_suffix}，电芯组装良率 >= 90% 且无微短路",
                            f"膜層厚度均勻且 <= {sep_max:g} µm{stretch_suffix}，電芯組裝良率 >= 90% 且無微短路",
                        )
                    ),
                    no_go_trigger=_pick_lang(
                        norm_lang,
                        f"Layer requires > {sep_bdr:g} µm thickness to avoid dendrite/handling shorts",
                        f"层厚需 > {sep_bdr:g} µm 才能避免枝晶 / 操作短路",
                        f"層厚需 > {sep_bdr:g} µm 才能避免枝晶 / 操作短路",
                    ),
                    linked_gap_or_omission=link,
                    estimated_duration_weeks=4,
                )
            )

    if "stack_pressure" in applicable:
        item, link = _find_flagged_items(ev, "stack_pressure", norm_lang)
        if item is not None:
            p_max = p.stack_pressure_practical_max_MPa
            p_bdr = p.stack_pressure_borderline_max_MPa
            stage_1.append(
                ValidationGate(
                    gate_id="G1.tmp",
                    stage_number=1,
                    stage_name=stage1_name,
                    test_objective=_pick_lang(
                        norm_lang,
                        "Verify low-pressure interfacial contact and critical current density (CCD) in pressurized lab cell",
                        "在加压实验室电池中验证低压界面接触与临界电流密度（CCD）",
                        "在加壓實驗室電池中驗證低壓界面接觸與臨界電流密度（CCD）",
                    ),
                    target_metric=_pick_lang(
                        norm_lang,
                        "Applied stack pressure (MPa) & CCD (mA/cm²)",
                        "施加堆叠压力（MPa）与 CCD（mA/cm²）",
                        "施加堆疊壓力（MPa）與 CCD（mA/cm²）",
                    ),
                    go_criterion=_pick_lang(
                        norm_lang,
                        f"Stable Li stripping/plating at stack pressure <= {p_max:g} MPa with CCD >= 2.0 mA/cm² at 25 °C",
                        f"在堆叠压力 <= {p_max:g} MPa 下实现稳定的锂剥离 / 沉积，25 °C 时 CCD >= 2.0 mA/cm²",
                        f"在堆疊壓力 <= {p_max:g} MPa 下實現穩定的鋰剝離 / 沉積，25 °C 時 CCD >= 2.0 mA/cm²",
                    ),
                    no_go_trigger=_pick_lang(
                        norm_lang,
                        f"Requires > {p_bdr:g} MPa stack pressure or exhibits severe voiding/impedance runaway at <= {p_max:g} MPa",
                        f"需 > {p_bdr:g} MPa 堆叠压力，或在 <= {p_max:g} MPa 下出现严重空隙化 / 阻抗失控",
                        f"需 > {p_bdr:g} MPa 堆疊壓力，或在 <= {p_max:g} MPa 下出現嚴重空隙化 / 阻抗失控",
                    ),
                    linked_gap_or_omission=link,
                    estimated_duration_weeks=4,
                )
            )

    if "areal_loading" in applicable:
        item, link = _find_flagged_items(ev, "areal_loading", norm_lang)
        if item is not None:
            is_ssb = resolved_track == TechTrack.SSB
            load_min = p.areal_loading_practical_min
            load_bdr = p.areal_loading_borderline_min
            stage_1.append(
                ValidationGate(
                    gate_id="G1.tmp",
                    stage_number=1,
                    stage_name=stage1_name,
                    test_objective=(
                        _pick_lang(
                            norm_lang,
                            "Upgrade composite cathode to industrial areal loading and verify rate/cycling stability in pressurized lab full cells",
                            "将复合正极提升至产业化面容量水平，并在加压实验室全电池中验证倍率 / 循环稳定性",
                            "將複合正極提升至產業化面容量水平，並在加壓實驗室全電池中驗證倍率 / 循環穩定性",
                        )
                        if is_ssb
                        else _pick_lang(
                            norm_lang,
                            "Upgrade cathode coating to industrial areal loading and verify rate/cycling stability in coin full cells",
                            "将正极涂布提升至产业化面容量水平，并在扣式全电池中验证倍率 / 循环稳定性",
                            "將正極塗布提升至產業化面容量水平，並在鈕扣全電池中驗證倍率 / 循環穩定性",
                        )
                    ),
                    target_metric=_pick_lang(
                        norm_lang,
                        "Cathode areal loading (mAh/cm²) & 0.5 C discharge utilization (%)",
                        "正极面容量（mAh/cm²）与 0.5 C 放电容量发挥率（%）",
                        "正極面容量（mAh/cm²）與 0.5 C 放電容量發揮率（%）",
                    ),
                    go_criterion=_pick_lang(
                        norm_lang,
                        (
                            f"Areal loading >= {load_min:g} mAh/cm² (EV target >= {ev_high_loading:g}) "
                            "with >= 85% theoretical capacity utilization at 0.5 C"
                        ),
                        f"面容量 >= {load_min:g} mAh/cm²（EV 目标 >= {ev_high_loading:g}），0.5 C 下理论容量发挥率 >= 85%",
                        f"面容量 >= {load_min:g} mAh/cm²（EV 目標 >= {ev_high_loading:g}），0.5 C 下理論容量發揮率 >= 85%",
                    ),
                    no_go_trigger=_pick_lang(
                        norm_lang,
                        f"Severe cathode delamination or < 70% utilization when loading exceeds {load_bdr:g} mAh/cm²",
                        f"面容量超过 {load_bdr:g} mAh/cm² 时出现严重正极脱层或容量发挥率 < 70%",
                        f"面容量超過 {load_bdr:g} mAh/cm² 時出現嚴重正極脫層或容量發揮率 < 70%",
                    ),
                    linked_gap_or_omission=link,
                    estimated_duration_weeks=3,
                )
            )

    if ev.unverified_patent_claims:
        pnum, claim_txt = ev.unverified_patent_claims[0]
        is_ssb = resolved_track == TechTrack.SSB
        stage_1.append(
            ValidationGate(
                gate_id="G1.tmp",
                stage_number=1,
                stage_name=stage1_name,
                test_objective=(
                    _pick_lang(
                        norm_lang,
                        f"Independent lab-cell reproduction of unverified Claim 1 performance claim ({pnum})",
                        f"对未经核实的权利要求 1 性能主张（{pnum}）开展独立实验室电池复现",
                        f"對未經核實的權利要求 1 性能主張（{pnum}）開展獨立實驗室電池復現",
                    )
                    if is_ssb
                    else _pick_lang(
                        norm_lang,
                        f"Independent coin-cell reproduction of unverified Claim 1 performance claim ({pnum})",
                        f"对未经核实的权利要求 1 性能主张（{pnum}）开展独立扣式电池复现",
                        f"對未經核實的權利要求 1 性能主張（{pnum}）開展獨立鈕扣電池復現",
                    )
                ),
                target_metric=_pick_lang(
                    norm_lang,
                    "Reproduced ionic conductivity / CE / cycling benchmark vs. patent disclosure",
                    "复现的离子电导率 / CE / 循环基准与专利披露值的对比",
                    "復現的離子電導率 / CE / 循環基準與專利披露值的對比",
                ),
                go_criterion=_pick_lang(
                    norm_lang,
                    "Measured lab baseline reproduces >= 85% of claimed metric under standardized control protocols",
                    "在标准化对照方案下，实测实验室基线可复现所主张指标的 >= 85%",
                    "在標準化對照方案下，實測實驗室基線可復現所主張指標的 >= 85%",
                ),
                no_go_trigger=_pick_lang(
                    norm_lang,
                    "Reproduced performance falls > 30% short of disclosed Claim 1 performance metric",
                    "复现性能较所披露的权利要求 1 性能指标低 > 30%",
                    "復現性能較所披露的權利要求 1 性能指標低 > 30%",
                ),
                linked_gap_or_omission=_pick_lang(
                    norm_lang,
                    f"Tab 3 Unverified Patent Claim ({pnum}): {claim_txt}",
                    f"标签页 3 未经核实的专利主张（{pnum}）：{claim_txt}",
                    f"分頁 3 未經核實的專利主張（{pnum}）：{claim_txt}",
                ),
                estimated_duration_weeks=3,
            )
        )

    # Ensure Stage 1 always has at least 1 actionable gate even in standalone/all-practical mode
    if not stage_1:
        baseline_s1_link = _pick_lang(
            norm_lang,
            "Baseline Stage 1 screening gate (no critical Stage 1 Tab 2 gaps flagged)",
            "第 1 阶段基线筛选关卡（未标记第 1 阶段标签页 2 关键差距）",
            "第 1 階段基線篩選關卡（未標記第 1 階段分頁 2 關鍵差距）",
        )
        if resolved_track == TechTrack.SSB:
            stage_1.append(
                ValidationGate(
                    gate_id="G1.tmp",
                    stage_number=1,
                    stage_name=stage1_name,
                    test_objective=_pick_lang(
                        norm_lang,
                        f"Baseline inorganic SE verification & low-pressure lab-cell control reproduction for {technology_name}",
                        f"{technology_name} 的无机固态电解质基线验证与低压实验室电池对照复现",
                        f"{technology_name} 的無機固態電解質基線驗證與低壓實驗室電池對照復現",
                    ),
                    target_metric=_pick_lang(
                        norm_lang,
                        (
                            f"RT ionic conductivity (mS/cm), thin inorganic SE (<= {p.separator_thickness_practical_max_um:g} µm), "
                            f"stack pressure (<= {p.stack_pressure_practical_max_MPa:g} MPa), & practical loading "
                            f"(>= {p.areal_loading_practical_min:g} mAh/cm²) CE"
                        ),
                        (
                            f"室温离子电导率（mS/cm）、薄无机固态电解质（<= {p.separator_thickness_practical_max_um:g} µm）、"
                            f"堆叠压力（<= {p.stack_pressure_practical_max_MPa:g} MPa）与实用化面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）下的 CE"
                        ),
                        (
                            f"室溫離子電導率（mS/cm）、薄無機固態電解質（<= {p.separator_thickness_practical_max_um:g} µm）、"
                            f"堆疊壓力（<= {p.stack_pressure_practical_max_MPa:g} MPa）與實用化面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）下的 CE"
                        ),
                    ),
                    go_criterion=_pick_lang(
                        norm_lang,
                        (
                            f"Reproducible pressurized full-cell cycling at >= {p.areal_loading_practical_min:g} mAh/cm², "
                            f"<= {p.stack_pressure_practical_max_MPa:g} MPa, <= {p.operating_temp_practical_max_C:g} °C (25 °C) "
                            "with average CE >= 99.5%"
                        ),
                        (
                            f"在 >= {p.areal_loading_practical_min:g} mAh/cm²、<= {p.stack_pressure_practical_max_MPa:g} MPa、"
                            f"<= {p.operating_temp_practical_max_C:g} °C（25 °C）条件下可重现加压全电池循环，平均 CE >= 99.5%"
                        ),
                        (
                            f"在 >= {p.areal_loading_practical_min:g} mAh/cm²、<= {p.stack_pressure_practical_max_MPa:g} MPa、"
                            f"<= {p.operating_temp_practical_max_C:g} °C（25 °C）條件下可重現加壓全電池循環，平均 CE >= 99.5%"
                        ),
                    ),
                    no_go_trigger=_pick_lang(
                        norm_lang,
                        (
                            f"Average CE < 98.5% or requires > {p.stack_pressure_borderline_max_MPa:g} MPa stack pressure / "
                            "heating to reproduce baseline capacity at 25 °C"
                        ),
                        f"平均 CE < 98.5%，或需 > {p.stack_pressure_borderline_max_MPa:g} MPa 堆叠压力 / 加热才能在 25 °C 下复现基线容量",
                        f"平均 CE < 98.5%，或需 > {p.stack_pressure_borderline_max_MPa:g} MPa 堆疊壓力 / 加熱才能在 25 °C 下復現基線容量",
                    ),
                    linked_gap_or_omission=baseline_s1_link,
                    estimated_duration_weeks=3,
                )
            )
        else:
            stage_1.append(
                ValidationGate(
                    gate_id="G1.tmp",
                    stage_number=1,
                    stage_name=stage1_name,
                    test_objective=_pick_lang(
                        norm_lang,
                        f"Baseline material verification & coin-cell control reproduction for {technology_name}",
                        f"{technology_name} 的基线材料验证与扣式电池对照复现",
                        f"{technology_name} 的基線材料驗證與鈕扣電池對照復現",
                    ),
                    target_metric=_pick_lang(
                        norm_lang,
                        (
                            f"RT ionic conductivity (mS/cm), anodic stability (V), & practical loading "
                            f"(>= {p.areal_loading_practical_min:g} mAh/cm²) CE"
                        ),
                        f"室温离子电导率（mS/cm）、抗氧化稳定性（V）与实用化面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）下的 CE",
                        f"室溫離子電導率（mS/cm）、抗氧化穩定性（V）與實用化面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）下的 CE",
                    ),
                    go_criterion=_pick_lang(
                        norm_lang,
                        (
                            f"Reproducible coin full-cell cycling at >= {p.areal_loading_practical_min:g} mAh/cm², "
                            f"<= {p.operating_temp_practical_max_C:g} °C (25 °C) with average CE >= 99.5%"
                        ),
                        f"在 >= {p.areal_loading_practical_min:g} mAh/cm²、<= {p.operating_temp_practical_max_C:g} °C（25 °C）条件下可重现扣式全电池循环，平均 CE >= 99.5%",
                        f"在 >= {p.areal_loading_practical_min:g} mAh/cm²、<= {p.operating_temp_practical_max_C:g} °C（25 °C）條件下可重現鈕扣全電池循環，平均 CE >= 99.5%",
                    ),
                    no_go_trigger=_pick_lang(
                        norm_lang,
                        "Average CE < 98.5% or inability to reproduce baseline capacity at 25 °C",
                        "平均 CE < 98.5%，或无法在 25 °C 下复现基线容量",
                        "平均 CE < 98.5%，或無法在 25 °C 下復現基線容量",
                    ),
                    linked_gap_or_omission=baseline_s1_link,
                    estimated_duration_weeks=3,
                )
            )

    # -------------------------------------------------------------------------
    # Stage 2: Single-Layer Practical Pouch (from Tab 2 & Tab 3 gaps)
    # -------------------------------------------------------------------------
    if "np_ratio" in applicable:
        item, link = _find_flagged_items(ev, "np_ratio", norm_lang)
        if item is not None:
            np_max = p.np_ratio_practical_max
            li_max = p.li_thickness_practical_max_um
            stage_2.append(
                ValidationGate(
                    gate_id="G2.tmp",
                    stage_number=2,
                    stage_name=stage2_name,
                    test_objective=_pick_lang(
                        norm_lang,
                        f"Validate thin Li metal foil (<= {li_max:g} µm) or lean N/P ratio in single-layer practical pouch cell",
                        f"在单层实用化软包电芯中验证薄锂金属箔（<= {li_max:g} µm）或低 N/P 比",
                        f"在單層實用化軟包電芯中驗證薄鋰金屬箔（<= {li_max:g} µm）或低 N/P 比",
                    ),
                    target_metric=_pick_lang(
                        norm_lang,
                        "N/P ratio / Li foil thickness (µm) & 80% retention cycle count",
                        "N/P 比 / 锂箔厚度（µm）与 80% 容量保持率的循环次数",
                        "N/P 比 / 鋰箔厚度（µm）與 80% 容量保持率的循環次數",
                    ),
                    go_criterion=_pick_lang(
                        norm_lang,
                        (
                            f"N/P <= {np_max:g} (Li <= {li_max:g} µm or anode-free) with >= 200 cycles "
                            "at >= 80% retention and CE >= 99.5%"
                        ),
                        f"N/P <= {np_max:g}（锂 <= {li_max:g} µm 或无负极），循环 >= 200 次且容量保持率 >= 80%、CE >= 99.5%",
                        f"N/P <= {np_max:g}（鋰 <= {li_max:g} µm 或無負極），循環 >= 200 次且容量保持率 >= 80%、CE >= 99.5%",
                    ),
                    no_go_trigger=_pick_lang(
                        norm_lang,
                        f"Rapid capacity knee (< 100 cycles) or Li depletion when N/P is reduced to <= {np_max:g}",
                        f"容量拐点提前出现（< 100 次循环），或 N/P 降至 <= {np_max:g} 时出现锂耗尽",
                        f"容量拐點提前出現（< 100 次循環），或 N/P 降至 <= {np_max:g} 時出現鋰耗盡",
                    ),
                    linked_gap_or_omission=link,
                    estimated_duration_weeks=6,
                )
            )

    if "ec_ratio" in applicable:
        item, link = _find_flagged_items(ev, "ec_ratio", norm_lang)
        if item is not None:
            ec_max = p.ec_ratio_practical_max_g_Ah
            ec_bdr = p.ec_ratio_borderline_max_g_Ah
            stage_2.append(
                ValidationGate(
                    gate_id="G2.tmp",
                    stage_number=2,
                    stage_name=stage2_name,
                    test_objective=_pick_lang(
                        norm_lang,
                        "Validate lean electrolyte injection, electrode wetting, and gas suppression in single-layer pouch",
                        "在单层软包中验证低电解液注入量、电极浸润与产气抑制",
                        "在單層軟包中驗證低電解液注入量、電極浸潤與產氣抑制",
                    ),
                    target_metric=_pick_lang(
                        norm_lang,
                        "E/C ratio (g/Ah) & post-formation pouch volume swelling (%)",
                        "注液系数（E/C，g/Ah）与化成后软包体积膨胀率（%）",
                        "注液係數（E/C，g/Ah）與化成後軟包體積膨脹率（%）",
                    ),
                    go_criterion=_pick_lang(
                        norm_lang,
                        (
                            f"E/C <= {ec_max:g} g/Ah with full cathode wetting, <= 5% gas swelling "
                            "after formation, and >= 200 stable cycles"
                        ),
                        f"E/C <= {ec_max:g} g/Ah，正极完全浸润，化成后产气膨胀 <= 5%，且稳定循环 >= 200 次",
                        f"E/C <= {ec_max:g} g/Ah，正極完全浸潤，化成後產氣膨脹 <= 5%，且穩定循環 >= 200 次",
                    ),
                    no_go_trigger=_pick_lang(
                        norm_lang,
                        (
                            "Electrolyte dry-out, severe polarization (> 150 mV rise), or > 15% pouch "
                            f"gassing at E/C <= {ec_bdr:g} g/Ah"
                        ),
                        f"出现电解液干涸、严重极化（上升 > 150 mV），或在 E/C <= {ec_bdr:g} g/Ah 时软包产气 > 15%",
                        f"出現電解液乾涸、嚴重極化（上升 > 150 mV），或在 E/C <= {ec_bdr:g} g/Ah 時軟包產氣 > 15%",
                    ),
                    linked_gap_or_omission=link,
                    estimated_duration_weeks=6,
                )
            )

    if "cell_format" in applicable:
        item, link = _find_flagged_items(ev, "cell_format", norm_lang)
        if item is not None and item.status in (AuditStatus.LAB_GAP, AuditStatus.OMITTED):
            is_ssb = resolved_track == TechTrack.SSB
            load_min = p.areal_loading_practical_min
            stage_2.append(
                ValidationGate(
                    gate_id="G2.tmp",
                    stage_number=2,
                    stage_name=stage2_name,
                    test_objective=(
                        _pick_lang(
                            norm_lang,
                            f"Scale from lab/coin cell to single-layer SSB pouch (50–200 mAh) under industrial areal loading & <= {p.stack_pressure_practical_max_MPa:g} MPa",
                            f"在产业化面容量及 <= {p.stack_pressure_practical_max_MPa:g} MPa 条件下，由实验室 / 扣式电池放大至单层 SSB 软包（50–200 mAh）",
                            f"在產業化面容量及 <= {p.stack_pressure_practical_max_MPa:g} MPa 條件下，由實驗室 / 鈕扣電池放大至單層 SSB 軟包（50–200 mAh）",
                        )
                        if is_ssb
                        else _pick_lang(
                            norm_lang,
                            "Scale from coin/lab cell to single-layer pouch (50–200 mAh) under industrial areal loading",
                            "在产业化面容量条件下，由扣式 / 实验室电池放大至单层软包（50–200 mAh）",
                            "在產業化面容量條件下，由鈕扣 / 實驗室電池放大至單層軟包（50–200 mAh）",
                        )
                    ),
                    target_metric=_pick_lang(
                        norm_lang,
                        "Single-layer pouch capacity retention (%) & impedance growth",
                        "单层软包容量保持率（%）与阻抗增长",
                        "單層軟包容量保持率（%）與阻抗增長",
                    ),
                    go_criterion=(
                        _pick_lang(
                            norm_lang,
                            (
                                f"50–200 mAh single-layer SSB pouch achieves >= 80% capacity retention over 200 cycles at "
                                f">= {load_min:g} mAh/cm² and <= {p.stack_pressure_practical_max_MPa:g} MPa"
                            ),
                            f"50–200 mAh 单层 SSB 软包在 >= {load_min:g} mAh/cm² 与 <= {p.stack_pressure_practical_max_MPa:g} MPa 条件下，200 次循环容量保持率 >= 80%",
                            f"50–200 mAh 單層 SSB 軟包在 >= {load_min:g} mAh/cm² 與 <= {p.stack_pressure_practical_max_MPa:g} MPa 條件下，200 次循環容量保持率 >= 80%",
                        )
                        if is_ssb
                        else _pick_lang(
                            norm_lang,
                            f"50–200 mAh single-layer pouch achieves >= 80% capacity retention over 200 cycles at >= {load_min:g} mAh/cm²",
                            f"50–200 mAh 单层软包在 >= {load_min:g} mAh/cm² 条件下，200 次循环容量保持率 >= 80%",
                            f"50–200 mAh 單層軟包在 >= {load_min:g} mAh/cm² 條件下，200 次循環容量保持率 >= 80%",
                        )
                    ),
                    no_go_trigger=(
                        _pick_lang(
                            norm_lang,
                            "Soft shorts, solid-electrolyte cracking/delamination, or < 70% retention within 100 pouch cycles",
                            "出现软短路、固态电解质开裂 / 脱层，或 100 次软包循环内容量保持率 < 70%",
                            "出現軟短路、固態電解質開裂 / 脫層，或 100 次軟包循環內容量保持率 < 70%",
                        )
                        if is_ssb
                        else _pick_lang(
                            norm_lang,
                            "Soft shorts, tab/seal corrosion, or < 70% retention within 100 pouch cycles",
                            "出现软短路、极耳 / 封口腐蚀，或 100 次软包循环内容量保持率 < 70%",
                            "出現軟短路、極耳 / 封口腐蝕，或 100 次軟包循環內容量保持率 < 70%",
                        )
                    ),
                    linked_gap_or_omission=link,
                    estimated_duration_weeks=6,
                )
            )

    if "stack_pressure" in applicable:
        item, link = _find_flagged_items(ev, "stack_pressure", norm_lang)
        if item is not None:
            p_max = p.stack_pressure_practical_max_MPa
            p_bdr = p.stack_pressure_borderline_max_MPa
            stage_2.append(
                ValidationGate(
                    gate_id="G2.tmp",
                    stage_number=2,
                    stage_name=stage2_name,
                    test_objective=_pick_lang(
                        norm_lang,
                        f"Demonstrate single-layer SSB pouch cycling in a lightweight <= {p_max:g} MPa spring-loaded fixture",
                        f"在轻量 <= {p_max:g} MPa 弹簧加载夹具中实现单层 SSB 软包循环",
                        f"在輕量 <= {p_max:g} MPa 彈簧加載夾具中實現單層 SSB 軟包循環",
                    ),
                    target_metric=_pick_lang(
                        norm_lang,
                        "Pouch fixture stack pressure (MPa) & stack thickness expansion (%)",
                        "软包夹具堆叠压力（MPa）与堆叠厚度膨胀率（%）",
                        "軟包夾具堆疊壓力（MPa）與堆疊厚度膨脹率（%）",
                    ),
                    go_criterion=_pick_lang(
                        norm_lang,
                        f"Single-layer pouch cycles >= 150 cycles at <= {p_max:g} MPa with < 10% irreversible thickness growth",
                        f"单层软包在 <= {p_max:g} MPa 下循环 >= 150 次，不可逆厚度增长 < 10%",
                        f"單層軟包在 <= {p_max:g} MPa 下循環 >= 150 次，不可逆厚度增長 < 10%",
                    ),
                    no_go_trigger=_pick_lang(
                        norm_lang,
                        f"Contact loss or delamination occurs below {p_bdr:g} MPa in single-layer pouch format",
                        f"单层软包规格下，压力低于 {p_bdr:g} MPa 即出现接触失效或脱层",
                        f"單層軟包規格下，壓力低於 {p_bdr:g} MPa 即出現接觸失效或脫層",
                    ),
                    linked_gap_or_omission=link,
                    estimated_duration_weeks=8,
                )
            )

    if ev.high_risk_claims:
        card = ev.high_risk_claims[0]
        pnum = card.patent_number or _pick_lang(
            norm_lang,
            "High-Risk Patent",
            "高风险专利",
            "高風險專利",
        )
        bounds_hint = "; ".join(card.numerical_ranges_claimed[:2]) or _pick_lang(
            norm_lang,
            "Claim 1 composition bounds",
            "权利要求 1 组成范围",
            "權利要求 1 組成範圍",
        )
        design_note = card.design_around_notes or _pick_lang(
            norm_lang,
            "Verify formulation outside Claim 1 independent bounds",
            "验证配方处于权利要求 1 独立范围之外",
            "驗證配方處於權利要求 1 獨立範圍之外",
        )
        assignee = card.assignee or _pick_lang(
            norm_lang,
            "Assignee",
            "专利权人",
            "專利權人",
        )
        stage_2.append(
            ValidationGate(
                gate_id="G2.tmp",
                stage_number=2,
                stage_name=stage2_name,
                test_objective=_pick_lang(
                    norm_lang,
                    f"Claim 1 Freedom-to-Operate (FTO) design-around validation outside {pnum} ({bounds_hint})",
                    f"针对 {pnum}（{bounds_hint}）范围之外的权利要求 1 自由实施（FTO）规避设计验证",
                    f"針對 {pnum}（{bounds_hint}）範圍之外的權利要求 1 自由實施（FTO）迴避設計驗證",
                ),
                target_metric=_pick_lang(
                    norm_lang,
                    "FTO-clean composition parity (%) vs. baseline pouch performance",
                    "FTO 无风险配方相对基线软包的性能保持度（%）",
                    "FTO 無風險配方相對基線軟包的性能保持度（%）",
                ),
                go_criterion=_pick_lang(
                    norm_lang,
                    f"Design-around formulation ({design_note}) retains >= 95% of baseline pouch performance with IP counsel clearance",
                    f"规避设计配方（{design_note}）保持 >= 95% 的基线软包性能，并获知识产权律师出具合规确认",
                    f"迴避設計配方（{design_note}）保持 >= 95% 的基線軟包性能，並獲知識產權律師出具合規確認",
                ),
                no_go_trigger=_pick_lang(
                    norm_lang,
                    "Removing/shifting claimed composition bounds degrades pouch retention below 75% and no licensing path exists",
                    "移除或调整所主张的组成范围后，软包容量保持率降至 75% 以下，且不存在许可路径",
                    "移除或調整所主張的組成範圍後，軟包容量保持率降至 75% 以下，且不存在授權路徑",
                ),
                linked_gap_or_omission=_pick_lang(
                    norm_lang,
                    f"Tab 3 High-Risk Claim 1 IP Overlap: {pnum} ({assignee})",
                    f"标签页 3 高风险权利要求 1 / 知识产权重叠：{pnum}（{assignee}）",
                    f"分頁 3 高風險權利要求 1 / 知識產權重疊：{pnum}（{assignee}）",
                ),
                estimated_duration_weeks=5,
            )
        )

    if not stage_2:
        if resolved_track == TechTrack.SSB:
            stage_2.append(
                ValidationGate(
                    gate_id="G2.tmp",
                    stage_number=2,
                    stage_name=stage2_name,
                    test_objective=_pick_lang(
                        norm_lang,
                        f"Single-layer practical SSB pouch confirmation (100–200 mAh) for {technology_name}",
                        f"{technology_name} 的单层实用化 SSB 软包验证（100–200 mAh）",
                        f"{technology_name} 的單層實用化 SSB 軟包驗證（100–200 mAh）",
                    ),
                    target_metric=_pick_lang(
                        norm_lang,
                        "Low-pressure SSB pouch cycle life, stack expansion (%), & 45 °C storage retention (%)",
                        "低压 SSB 软包循环寿命、堆叠膨胀率（%）与 45 °C 存储容量保持率（%）",
                        "低壓 SSB 軟包循環壽命、堆疊膨脹率（%）與 45 °C 儲存容量保持率（%）",
                    ),
                    go_criterion=_pick_lang(
                        norm_lang,
                        (
                            f">= 250 cycles at >= 80% retention under practical loading (>= {p.areal_loading_practical_min:g} mAh/cm²), "
                            f"lean N/P (<= {p.np_ratio_practical_max:g}), thin inorganic SE (<= {p.separator_thickness_practical_max_um:g} µm), "
                            f"and <= {p.stack_pressure_practical_max_MPa:g} MPa stack pressure with < 10% stack expansion"
                        ),
                        (
                            f"在实用化面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）、低 N/P（<= {p.np_ratio_practical_max:g}）、"
                            f"薄无机固态电解质（<= {p.separator_thickness_practical_max_um:g} µm）与 <= {p.stack_pressure_practical_max_MPa:g} MPa 堆叠压力下，"
                            "循环 >= 250 次且容量保持率 >= 80%，堆叠膨胀 < 10%"
                        ),
                        (
                            f"在實用化面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）、低 N/P（<= {p.np_ratio_practical_max:g}）、"
                            f"薄無機固態電解質（<= {p.separator_thickness_practical_max_um:g} µm）與 <= {p.stack_pressure_practical_max_MPa:g} MPa 堆疊壓力下，"
                            "循環 >= 250 次且容量保持率 >= 80%，堆疊膨脹 < 10%"
                        ),
                    ),
                    no_go_trigger=_pick_lang(
                        norm_lang,
                        "Irreversible stack expansion > 12% or capacity retention drops below 80% before 150 cycles",
                        "不可逆堆叠膨胀 > 12%，或在 150 次循环前容量保持率降至 80% 以下",
                        "不可逆堆疊膨脹 > 12%，或在 150 次循環前容量保持率降至 80% 以下",
                    ),
                    linked_gap_or_omission=_pick_lang(
                        norm_lang,
                        "Standard Stage 2 single-layer practical SSB pouch validation gate",
                        "第 2 阶段标准单层实用化 SSB 软包验证关卡",
                        "第 2 階段標準單層實用化 SSB 軟包驗證關卡",
                    ),
                    estimated_duration_weeks=6,
                )
            )
        else:
            s2_non_ssb_obj = _pick_lang(
                norm_lang,
                f"Single-layer practical pouch confirmation (100–200 mAh) for {technology_name}",
                f"{technology_name} 的单层实用化软包验证（100–200 mAh）",
                f"{technology_name} 的單層實用化軟包驗證（100–200 mAh）",
            )
            s2_non_ssb_metric = _pick_lang(
                norm_lang,
                "Lean-condition pouch cycle life, gassing (%), & 45 °C storage retention (%)",
                "低注液量工况下的软包循环寿命、产气率（%）与 45 °C 存储容量保持率（%）",
                "低注液量工況下的軟包循環壽命、產氣率（%）與 45 °C 儲存容量保持率（%）",
            )
            s2_non_ssb_nogo = _pick_lang(
                norm_lang,
                "Pouch swelling > 10% or capacity retention drops below 80% before 150 cycles",
                "软包膨胀 > 10%，或在 150 次循环前容量保持率降至 80% 以下",
                "軟包膨脹 > 10%，或在 150 次循環前容量保持率降至 80% 以下",
            )
            s2_non_ssb_link = _pick_lang(
                norm_lang,
                "Standard Stage 2 single-layer practical pouch validation gate",
                "第 2 阶段标准单层实用化软包验证关卡",
                "第 2 階段標準單層實用化軟包驗證關卡",
            )
            if resolved_track == TechTrack.CONVENTIONAL_LI:
                s2_non_ssb_go = _pick_lang(
                    norm_lang,
                    (
                        f">= 250 cycles at >= 80% retention under practical loading (>= {p.areal_loading_practical_min:g} mAh/cm²) "
                        f"and lean E/C (<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah) with <= 5% swelling"
                    ),
                    (
                        f"在实用化面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）与低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）条件下，"
                        "循环 >= 250 次且容量保持率 >= 80%，膨胀 <= 5%"
                    ),
                    (
                        f"在實用化面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）與低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）條件下，"
                        "循環 >= 250 次且容量保持率 >= 80%，膨脹 <= 5%"
                    ),
                )
            else:
                s2_non_ssb_go = _pick_lang(
                    norm_lang,
                    (
                        f">= 250 cycles at >= 80% retention under practical loading (>= {p.areal_loading_practical_min:g} mAh/cm²), "
                        f"lean N/P (<= {p.np_ratio_practical_max:g}), and lean E/C (<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah) "
                        "with <= 5% swelling"
                    ),
                    (
                        f"在实用化面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）、低 N/P（<= {p.np_ratio_practical_max:g}）"
                        f"与低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）条件下，循环 >= 250 次且容量保持率 >= 80%，膨胀 <= 5%"
                    ),
                    (
                        f"在實用化面容量（>= {p.areal_loading_practical_min:g} mAh/cm²）、低 N/P（<= {p.np_ratio_practical_max:g}）"
                        f"與低 E/C（<= {p.ec_ratio_practical_max_g_Ah:g} g/Ah）條件下，循環 >= 250 次且容量保持率 >= 80%，膨脹 <= 5%"
                    ),
                )
            stage_2.append(
                ValidationGate(
                    gate_id="G2.tmp",
                    stage_number=2,
                    stage_name=stage2_name,
                    test_objective=s2_non_ssb_obj,
                    target_metric=s2_non_ssb_metric,
                    go_criterion=s2_non_ssb_go,
                    no_go_trigger=s2_non_ssb_nogo,
                    linked_gap_or_omission=s2_non_ssb_link,
                    estimated_duration_weeks=6,
                )
            )

    # -------------------------------------------------------------------------
    # Stage 3: Multi-Layer Pouch / JDP Milestone
    # -------------------------------------------------------------------------
    cell_item, cell_link = _find_flagged_items(ev, "cell_format", norm_lang)
    if cell_item is not None or ev.best_cell_format not in (
        CellFormat.MULTI_LAYER_POUCH,
        CellFormat.CYLINDRICAL_PRISMATIC,
    ):
        if resolved_track == TechTrack.SSB:
            stage_3.append(
                ValidationGate(
                    gate_id="G3.tmp",
                    stage_number=3,
                    stage_name=stage3_name,
                    test_objective=_pick_lang(
                        norm_lang,
                        (
                            f"Multi-layer stacked Ah-class SSB pouch build (1–5 Ah) under <= {p.stack_pressure_practical_max_MPa:g} MPa, "
                            "thermal/nail/H₂S abuse safety, & energy density verification"
                        ),
                        (
                            f"在 <= {p.stack_pressure_practical_max_MPa:g} MPa 下构建多层堆叠安时级 SSB 软包（1–5 Ah），"
                            "并完成热 / 针刺 / H₂S 滥用安全性与能量密度验证"
                        ),
                        (
                            f"在 <= {p.stack_pressure_practical_max_MPa:g} MPa 下構建多層堆疊安時級 SSB 軟包（1–5 Ah），"
                            "並完成熱 / 針刺 / H₂S 濫用安全性與能量密度驗證"
                        ),
                    ),
                    target_metric=_pick_lang(
                        norm_lang,
                        "Cell-level gravimetric energy (Wh/kg), 500-cycle retention (%), stack expansion (%), & thermal/H₂S abuse pass rate",
                        "电芯级质量能量密度（Wh/kg）、500 次循环容量保持率（%）、堆叠膨胀率（%）与热 / H₂S 滥用通过率",
                        "電芯級質量能量密度（Wh/kg）、500 次循環容量保持率（%）、堆疊膨脹率（%）與熱 / H₂S 濫用通過率",
                    ),
                    go_criterion=_pick_lang(
                        norm_lang,
                        (
                            f">= 1 Ah multi-layer SSB pouch meets target Wh/kg under <= {p.stack_pressure_practical_max_MPa:g} MPa, "
                            "passes nail-penetration/130 °C hot-box & moisture/H₂S safety checks, and sustains >= 80% retention over 500 cycles"
                        ),
                        (
                            f">= 1 Ah 多层 SSB 软包在 <= {p.stack_pressure_practical_max_MPa:g} MPa 下达到目标 Wh/kg，"
                            "通过针刺 / 130 °C 热箱与水分 / H₂S 安全检查，且 500 次循环容量保持率 >= 80%"
                        ),
                        (
                            f">= 1 Ah 多層 SSB 軟包在 <= {p.stack_pressure_practical_max_MPa:g} MPa 下達到目標 Wh/kg，"
                            "通過針刺 / 130 °C 熱箱與水分 / H₂S 安全檢查，且 500 次循環容量保持率 >= 80%"
                        ),
                    ),
                    no_go_trigger=_pick_lang(
                        norm_lang,
                        "Thermal runaway or uncontrolled H₂S release during abuse, > 15% stack expansion, or pilot yield < 80%",
                        "滥用过程中发生热失控或 H₂S 失控释放、堆叠膨胀 > 15%，或中试良率 < 80%",
                        "濫用過程中發生熱失控或 H₂S 失控釋放、堆疊膨脹 > 15%，或中試良率 < 80%",
                    ),
                    linked_gap_or_omission=cell_link or _pick_lang(
                        norm_lang,
                        "Multi-layer Ah-class SSB pouch scale-up & thermal/H₂S safety qualification",
                        "多层安时级 SSB 软包放大与热 / H₂S 安全验证",
                        "多層安時級 SSB 軟包放大與熱 / H₂S 安全驗證",
                    ),
                    estimated_duration_weeks=12,
                )
            )
        else:
            stage_3.append(
                ValidationGate(
                    gate_id="G3.tmp",
                    stage_number=3,
                    stage_name=stage3_name,
                    test_objective=_pick_lang(
                        norm_lang,
                        "Multi-layer stacked Ah-class pouch build (1–5 Ah), safety abuse (ARC / nail / hot-box), & energy density verification",
                        "构建多层堆叠安时级软包（1–5 Ah），完成安全滥用测试（ARC / 针刺 / 热箱）与能量密度验证",
                        "構建多層堆疊安時級軟包（1–5 Ah），完成安全濫用測試（ARC / 針刺 / 熱箱）與能量密度驗證",
                    ),
                    target_metric=_pick_lang(
                        norm_lang,
                        "Cell-level gravimetric energy (Wh/kg), 500-cycle retention (%), & abuse test pass rate",
                        "电芯级质量能量密度（Wh/kg）、500 次循环容量保持率（%）与滥用测试通过率",
                        "電芯級質量能量密度（Wh/kg）、500 次循環容量保持率（%）與濫用測試通過率",
                    ),
                    go_criterion=_pick_lang(
                        norm_lang,
                        ">= 1 Ah multi-layer pouch meets target Wh/kg, passes nail-penetration/130 °C hot-box without fire, and sustains >= 80% retention over 500 cycles",
                        ">= 1 Ah 多层软包达到目标 Wh/kg，通过针刺 / 130 °C 热箱测试且不起火，且 500 次循环容量保持率 >= 80%",
                        ">= 1 Ah 多層軟包達到目標 Wh/kg，通過針刺 / 130 °C 熱箱測試且不起火，且 500 次循環容量保持率 >= 80%",
                    ),
                    no_go_trigger=_pick_lang(
                        norm_lang,
                        "Thermal runaway during safety abuse, > 15% stack swelling, or pilot yield < 80%",
                        "安全滥用测试中发生热失控、堆叠膨胀 > 15%，或中试良率 < 80%",
                        "安全濫用測試中發生熱失控、堆疊膨脹 > 15%，或中試良率 < 80%",
                    ),
                    linked_gap_or_omission=cell_link or _pick_lang(
                        norm_lang,
                        "Multi-layer Ah-class pouch scale-up & safety qualification",
                        "多层安时级软包放大与安全验证",
                        "多層安時級軟包放大與安全驗證",
                    ),
                    estimated_duration_weeks=12,
                )
            )
    else:
        pilot_link = _pick_lang(
            norm_lang,
            "Multi-layer format demonstrated; confirm pilot-line repeatability & BoM readiness",
            "已验证多层规格；需确认中试线重复性与 BoM 就绪度",
            "已驗證多層規格；須確認中試線重複性與 BoM 就緒度",
        )
        if resolved_track == TechTrack.SSB:
            stage_3.append(
                ValidationGate(
                    gate_id="G3.tmp",
                    stage_number=3,
                    stage_name=stage3_name,
                    test_objective=_pick_lang(
                        norm_lang,
                        "Pilot-line roll-to-roll thin inorganic SE sheet manufacturability, dry-room/H₂S process compatibility, BoM cost model ($/kWh), & multi-lot Ah cell qualification",
                        "中试线卷对卷薄无机固态电解质片材可制造性、干燥房 / H₂S 工艺兼容性、BoM 成本模型（$/kWh）与多批次安时级电芯验证",
                        "中試線卷對卷薄無機固態電解質片材可製造性、乾燥房 / H₂S 工藝兼容性、BoM 成本模型（$/kWh）與多批次安時級電芯驗證",
                    ),
                    target_metric=_pick_lang(
                        norm_lang,
                        "Pilot sheet coating speed, cell-to-cell variance (CV %), & projected $/kWh BoM",
                        "中试片材涂布速度、电芯间变异系数（CV %）与预测 $/kWh BoM",
                        "中試片材塗布速度、電芯間變異係數（CV %）與預測 $/kWh BoM",
                    ),
                    go_criterion=_pick_lang(
                        norm_lang,
                        ">= 3 pilot lots achieve <= 2% capacity CV, dry-room dew-point & low-pressure compatibility, and BoM within +/- 10% of commercial target",
                        ">= 3 个中试批次达到容量 CV <= 2%、干燥房露点与低压工艺兼容，且 BoM 处于商用目标的 +/- 10% 以内",
                        ">= 3 個中試批次達到容量 CV <= 2%、乾燥房露點與低壓工藝兼容，且 BoM 處於商用目標的 +/- 10% 以內",
                    ),
                    no_go_trigger=_pick_lang(
                        norm_lang,
                        "Process requires prohibitive capex/atmosphere control or BoM exceeds target by > 25%",
                        "工艺所需资本开支 / 气氛控制不可承受，或 BoM 超出目标 > 25%",
                        "工藝所需資本開支 / 氣氛控制不可承受，或 BoM 超出目標 > 25%",
                    ),
                    linked_gap_or_omission=pilot_link,
                    estimated_duration_weeks=10,
                )
            )
        else:
            stage_3.append(
                ValidationGate(
                    gate_id="G3.tmp",
                    stage_number=3,
                    stage_name=stage3_name,
                    test_objective=_pick_lang(
                        norm_lang,
                        "Pilot-line roll-to-roll manufacturability, BoM cost model ($/kWh), & multi-lot Ah cell qualification",
                        "中试线卷对卷可制造性、BoM 成本模型（$/kWh）与多批次安时级电芯验证",
                        "中試線卷對卷可製造性、BoM 成本模型（$/kWh）與多批次安時級電芯驗證",
                    ),
                    target_metric=_pick_lang(
                        norm_lang,
                        "Pilot coating speed, cell-to-cell variance (CV %), & projected $/kWh BoM",
                        "中试涂布速度、电芯间变异系数（CV %）与预测 $/kWh BoM",
                        "中試塗布速度、電芯間變異係數（CV %）與預測 $/kWh BoM",
                    ),
                    go_criterion=_pick_lang(
                        norm_lang,
                        ">= 3 pilot lots achieve <= 2% capacity CV, dry-room/process compatibility, and BoM within +/- 10% of commercial target",
                        ">= 3 个中试批次达到容量 CV <= 2%、干燥房 / 工艺兼容，且 BoM 处于商用目标的 +/- 10% 以内",
                        ">= 3 個中試批次達到容量 CV <= 2%、乾燥房 / 工藝兼容，且 BoM 處於商用目標的 +/- 10% 以內",
                    ),
                    no_go_trigger=_pick_lang(
                        norm_lang,
                        "Process requires prohibitive capex/solvent recovery or BoM exceeds target by > 25%",
                        "工艺所需资本开支 / 溶剂回收成本不可承受，或 BoM 超出目标 > 25%",
                        "工藝所需資本開支 / 溶劑回收成本不可承受，或 BoM 超出目標 > 25%",
                    ),
                    linked_gap_or_omission=pilot_link,
                    estimated_duration_weeks=10,
                )
            )

    if ev.crossover_targets or ev.top_assignees:
        partner_hint = (
            ("；" if is_cjk else "; ").join(ev.crossover_targets[:2])
            if ev.crossover_targets
            else ("、" if is_cjk else ", ").join(ev.top_assignees[:3])
        )
        stage_3.append(
            ValidationGate(
                gate_id="G3.tmp",
                stage_number=3,
                stage_name=stage3_name,
                test_objective=_pick_lang(
                    norm_lang,
                    f"JDP / Licensing technical due-diligence & full FTO clearance with key IP/PI stakeholders ({partner_hint})",
                    f"与关键知识产权 / PI 相关方（{partner_hint}）开展 JDP / 许可技术尽职调查与完整 FTO 排查",
                    f"與關鍵知識產權 / PI 持份者（{partner_hint}）開展 JDP / 授權技術盡職調查與完整 FTO 排查",
                ),
                target_metric=_pick_lang(
                    norm_lang,
                    "Signed JDP / MTA milestone agreement & formal external FTO legal opinion",
                    "已签署的 JDP / MTA 里程碑协议与正式外部 FTO 法律意见",
                    "已簽署的 JDP / MTA 里程碑協議與正式外部 FTO 法律意見",
                ),
                go_criterion=_pick_lang(
                    norm_lang,
                    "Clean FTO opinion or commercial license/JDP terms locked with pilot material supply commitment",
                    "取得无风险 FTO 意见，或在落实中试材料供应承诺的前提下锁定商业许可 / JDP 条款",
                    "取得無風險 FTO 意見，或在落實中試材料供應承諾的前提下鎖定商業授權 / JDP 條款",
                ),
                no_go_trigger=_pick_lang(
                    norm_lang,
                    "Unresolvable blocking patent family or supplier unable to deliver kg-scale batch consistency",
                    "存在无法解决的阻碍性专利同族，或供应商无法保证公斤级批次一致性",
                    "存在無法解決的阻礙性專利同族，或供應商無法保證公斤級批次一致性",
                ),
                linked_gap_or_omission=_pick_lang(
                    norm_lang,
                    f"Tab 3 Paper-to-Patent / Assignee Intelligence: {partner_hint}",
                    f"标签页 3 论文与专利关联 / 专利权人情报：{partner_hint}",
                    f"分頁 3 論文與專利關聯 / 專利權人情報：{partner_hint}",
                ),
                estimated_duration_weeks=8,
            )
        )
    else:
        stage_3.append(
            ValidationGate(
                gate_id="G3.tmp",
                stage_number=3,
                stage_name=stage3_name,
                test_objective=_pick_lang(
                    norm_lang,
                    "Pilot raw-material supply-chain qualification & JDP readiness review",
                    "中试原材料供应链资质确认与 JDP 就绪度评审",
                    "中試原材料供應鏈資格認證與 JDP 就緒度評審",
                ),
                target_metric=_pick_lang(
                    norm_lang,
                    "Kg-scale material purity/consistency & external FTO clearance",
                    "公斤级材料纯度 / 一致性与外部 FTO 排查",
                    "公斤級材料純度 / 一致性與外部 FTO 排查",
                ),
                go_criterion=_pick_lang(
                    norm_lang,
                    "Qualified multi-kg supplier batch matches coin/pouch baseline within 3% and FTO clearance granted",
                    "合格的多公斤级供应商批次与扣式 / 软包基线偏差在 3% 以内，且已获 FTO 合规放行",
                    "合格的多公斤級供應商批次與鈕扣 / 軟包基線偏差在 3% 以內，且已獲 FTO 合規放行",
                ),
                no_go_trigger=_pick_lang(
                    norm_lang,
                    "Single-source specialty precursor bottleneck or unacceptable scale-up cost",
                    "特种前驱体存在单一来源瓶颈，或放大成本不可接受",
                    "特種前驅體存在單一來源瓶頸，或放大成本不可接受",
                ),
                linked_gap_or_omission=_pick_lang(
                    norm_lang,
                    "Standard Stage 3 JDP & supply-chain milestone gate",
                    "第 3 阶段标准 JDP 与供应链里程碑关卡",
                    "第 3 階段標準 JDP 與供應鏈里程碑關卡",
                ),
                estimated_duration_weeks=8,
            )
        )

    s1 = _assign_gate_ids(1, stage_1)
    s2 = _assign_gate_ids(2, stage_2)
    s3 = _assign_gate_ids(3, stage_3)

    computed_matches = (
        list(scenario_matches)
        if scenario_matches is not None
        else match_application_scenarios(
            resolved_track,
            technology_topic=technology_name,
            reality_audits=reality_audits,
            shortlisted_papers=shortlisted_papers,
            patent_summary=patent_summary,
            benchmark_profile=benchmark_profile,
            lang=norm_lang,
        )
    )
    recommendation = _determine_overall_recommendation(ev, computed_matches, norm_lang)

    return ValidationRoadmap(
        technology_name=technology_name,
        track=resolved_track,
        stage_1_gates=s1,
        stage_2_gates=s2,
        stage_3_gates=s3,
        overall_recommendation=recommendation,
    )


# =============================================================================
# 3. Cross-Tab Executive Brief Payload Builder
# =============================================================================


def _synthesize_executive_summary(
    technology_topic: str,
    track: TechTrack,
    shortlisted_papers: Sequence[LiteratureScoutEntry],
    reality_audits: Sequence[RealityAuditReport],
    patent_summary: Optional[PatentLandscapeSummary],
    scenario_matches: Sequence[ScenarioMatchScore],
    roadmap: ValidationRoadmap,
    language: str,
) -> str:
    norm_lang = _norm_lang(language)
    top_scenario = scenario_matches[0] if scenario_matches else None
    avg_readiness = (
        round(sum(r.overall_readiness_score for r in reality_audits) / len(reality_audits), 1)
        if reality_audits
        else None
    )
    total_gaps = sum(r.lab_gap_count for r in reality_audits)
    total_omissions = sum(r.omitted_count for r in reality_audits)
    fam_count = patent_summary.unique_family_count if patent_summary else 0
    high_risk_count = (
        sum(1 for c in patent_summary.claim_reviews if c.risk_level == "high")
        if patent_summary
        else 0
    )

    if norm_lang in ("zh", "zh-HK"):
        localized_track = format_track_display(track, norm_lang)
        rec_raw = (roadmap.overall_recommendation or "").strip()
        rec_text = _localize_default_recommendation(rec_raw, norm_lang).rstrip("。")
        readiness_clause = (
            _pick_lang(
                norm_lang,
                "",
                f"（平均实用化就绪度 {avg_readiness:.1f}/100；{total_gaps} 项已确认产业差距，{total_omissions} 项全文未报道）",
                f"（平均實用化就緒度 {avg_readiness:.1f}/100；{total_gaps} 項已確認產業差距，{total_omissions} 項全文未報道）",
            )
            if avg_readiness is not None
            else ""
        )
        high_risk_clause = (
            _pick_lang(
                norm_lang,
                "",
                f"（{high_risk_count} 项高风险权利要求 1 FTO 预警）",
                f"（{high_risk_count} 項高風險權利要求 1 FTO 預警）",
            )
            if high_risk_count
            else ""
        )
        parts = [
            _pick_lang(
                norm_lang,
                "",
                f"本前沿技术与专利评估简报从文献情报、全文实用化电芯审计与知识产权格局分析三个维度评估 {technology_topic}（{localized_track} 技术路线）。",
                f"本前沿技術與專利評估簡報從文獻情報、全文實用化電芯審計與知識產權格局分析三個維度評估 {technology_topic}（{localized_track} 技術路線）。",
            ),
            _pick_lang(
                norm_lang,
                "",
                (
                    f"本简报综合了 {len(shortlisted_papers)} 篇入围论文、{len(reality_audits)} 项全文实用化条件审计"
                    f"{readiness_clause}，以及 {fam_count} 个去重后的简单同族{high_risk_clause}。"
                ),
                (
                    f"本簡報綜合了 {len(shortlisted_papers)} 篇入圍論文、{len(reality_audits)} 項全文實用化條件審計"
                    f"{readiness_clause}，以及 {fam_count} 個去重後的簡單同族{high_risk_clause}。"
                ),
            ),
        ]
        if top_scenario:
            localized_fit = format_fit_level_display(top_scenario.fit_level, norm_lang)
            parts.append(
                _pick_lang(
                    norm_lang,
                    "",
                    f"排名首位的产业部署目标是 {top_scenario.scenario_label}（适配度评分 {top_scenario.fit_score:.1f}/100，{localized_fit}）。",
                    f"排名首位的產業部署目標是 {top_scenario.scenario_label}（適配度評分 {top_scenario.fit_score:.1f}/100，{localized_fit}）。",
                )
            )
        parts.append(
            _pick_lang(
                norm_lang,
                "",
                f"总体决策：{rec_text}。",
                f"總體決策：{rec_text}。",
            )
        )
        return "".join(parts)

    localized_track_en = format_track_display(track, "en")
    parts = [
        (
            f"This Frontier Tech & Patent Scouting Brief evaluates {technology_topic} ({localized_track_en} track) "
            "across literature intelligence, full-text practical-cell auditing, and IP landscape analytics."
        ),
        (
            f"It synthesizes {_plural(len(shortlisted_papers), 'shortlisted paper', 'shortlisted papers')}, "
            f"{_plural(len(reality_audits), 'full-text reality audit', 'full-text reality audits')}"
            + (
                f" (mean practical readiness {avg_readiness:.1f}/100; "
                f"{_plural(total_gaps, 'confirmed lab-gap', 'confirmed lab-gaps')}, "
                f"{_plural(total_omissions, 'full-text omission', 'full-text omissions')})"
                if avg_readiness is not None
                else ""
            )
            + f", and {_plural(fam_count, 'deduplicated simple patent family', 'deduplicated simple patent families')}"
            + (
                f" ({_plural(high_risk_count, 'high-risk Claim 1 FTO alert', 'high-risk Claim 1 FTO alerts')})"
                if high_risk_count
                else ""
            )
            + "."
        ),
    ]
    if top_scenario:
        localized_fit_en = format_fit_level_display(top_scenario.fit_level, "en")
        parts.append(
            f"Top-ranked industrial deployment target is {top_scenario.scenario_label} "
            f"(fit score {top_scenario.fit_score:.1f}/100, {localized_fit_en})."
        )
    rec_en = (roadmap.overall_recommendation or "").strip().rstrip(".")
    parts.append(f"Overall decision: {rec_en}.")
    return " ".join(parts)


def build_scouting_brief_payload(
    technology_topic: str,
    track: TechTrack | str = TechTrack.QSE_LMB,
    *,
    brief_title: Optional[str] = None,
    shortlisted_papers: Sequence[LiteratureScoutEntry] = (),
    reality_audits: Sequence[RealityAuditReport] = (),
    patent_summary: Optional[PatentLandscapeSummary] = None,
    scenario_matches: Optional[Sequence[ScenarioMatchScore]] = None,
    validation_roadmap: Optional[ValidationRoadmap] = None,
    executive_summary: Optional[str] = None,
    benchmark_profile: Optional[BenchmarkThresholdProfile] = None,
    language: str = "en",
    generated_at: Optional[str] = None,
    metadata: Optional[Dict[str, object]] = None,
) -> ScoutingBriefPayload:
    """
    Build a complete, validated `ScoutingBriefPayload` bundling Tabs 1–4.
    Auto-computes scenario matches, 3-stage Go/No-Go roadmap, timestamp, and
    executive summary whenever they are not explicitly supplied.
    """
    resolved_track = TechTrack.coerce(track)
    norm_lang = _norm_lang(language)

    computed_scenarios = (
        list(scenario_matches)
        if scenario_matches is not None
        else match_application_scenarios(
            resolved_track,
            technology_topic=technology_topic,
            reality_audits=reality_audits,
            shortlisted_papers=shortlisted_papers,
            patent_summary=patent_summary,
            benchmark_profile=benchmark_profile,
            lang=norm_lang,
        )
    )

    computed_roadmap = (
        validation_roadmap
        if validation_roadmap is not None
        else build_validation_roadmap(
            technology_name=technology_topic,
            track=resolved_track,
            reality_audits=reality_audits,
            patent_summary=patent_summary,
            shortlisted_papers=shortlisted_papers,
            scenario_matches=computed_scenarios,
            benchmark_profile=benchmark_profile,
            lang=norm_lang,
        )
    )

    resolved_title = brief_title or _pick_lang(
        norm_lang,
        f"Li-Scout Executive Tech & Patent Scouting Brief — {technology_topic}",
        f"Li-Scout 技术与专利前沿评估简报 — {technology_topic}",
        f"Li-Scout 技術與專利前沿評估簡報 — {technology_topic}",
    )

    resolved_summary = (
        executive_summary
        if executive_summary is not None and executive_summary.strip()
        else _synthesize_executive_summary(
            technology_topic,
            resolved_track,
            shortlisted_papers,
            reality_audits,
            patent_summary,
            computed_scenarios,
            computed_roadmap,
            norm_lang,
        )
    )

    ts = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    return ScoutingBriefPayload(
        brief_title=resolved_title,
        technology_topic=technology_topic,
        track=resolved_track,
        language=norm_lang,
        generated_at=ts,
        executive_summary=resolved_summary,
        shortlisted_papers=list(shortlisted_papers),
        reality_audits=list(reality_audits),
        patent_summary=patent_summary,
        scenario_matches=computed_scenarios,
        validation_roadmap=computed_roadmap,
        metadata=dict(metadata or {}),
    )
