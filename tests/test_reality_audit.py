"""
TDD unit & integration tests for scouting/reality_audit.py (Tab 2 Backend — Task T05).

Covers:
- Literature-cited, editable benchmark profiles (QSE/LMB, All-Solid-State SSB, Conventional Li-Ion)
- Pure-Python first-principles back-calculations tagged Derived (First-Principles):
  * Implied N/P ratio from Li foil thickness + cathode areal loading
  * Implied E/C ratio from electrolyte volume + electrode diameter + areal loading
  * E/C unit conversion (uL/mAh -> g/Ah) & capacity-based fallback with carbonate/fluorinated densities
- Deterministic classification separating Practical/Target Met, Borderline/Caution,
  Omitted in Full Text, and Confirmed Lab-to-Commercial Gap
- Strict track isolation (auditing only track-relevant metrics)
- Verbatim quote propagation, comparison rows, CLI summary formatting, and
  Tier 2 extractor -> RealityAuditor end-to-end sanity check
"""

from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from models import (
    AuditStatus,
    BenchmarkThresholdProfile,
    CellFormat,
    ExtractedExperimentalMetrics,
    RealityAuditReport,
    TechTrack,
    ValueProvenance,
    VerbatimEvidence,
)
from scouting.extractor import Tier2FullTextExtractor
from scouting.reality_audit import (
    BENCHMARK_CITATIONS,
    CARBONATE_ELECTROLYTE_DENSITY_G_ML,
    FLUORINATED_ELECTROLYTE_DENSITY_G_ML,
    LI_AREAL_CAPACITY_MAH_PER_CM2_PER_UM,
    TRACK_APPLICABLE_METRICS,
    RealityAuditor,
    audit_batch,
    audit_manuscript,
    calculate_implied_ec_ratio,
    calculate_implied_ec_ratio_from_capacity,
    calculate_implied_np_ratio,
    convert_ec_uL_mAh_to_g_Ah,
    format_audit_report_text,
    get_applicable_metrics,
    get_benchmark_metadata,
    get_benchmark_profile,
    is_fluorinated_electrolyte,
    resolve_electrolyte_density,
    summarize_audit_comparison_rows,
)


# =============================================================================
# 1. Literature-Cited, Editable Benchmark Profiles
# =============================================================================


class TestBenchmarkProfiles:
    def test_default_profiles_match_section_2_spec_for_all_tracks(self) -> None:
        qse = get_benchmark_profile(TechTrack.QSE_LMB)
        ssb = get_benchmark_profile("all-solid-state")
        conv = get_benchmark_profile("conventional Li-Ion")

        assert qse.track == TechTrack.QSE_LMB
        assert qse.areal_loading_practical_min == pytest.approx(3.0)
        assert qse.areal_loading_borderline_min == pytest.approx(2.0)
        assert qse.np_ratio_practical_max == pytest.approx(2.5)
        assert qse.np_ratio_borderline_max == pytest.approx(5.0)
        assert qse.li_thickness_practical_max_um == pytest.approx(50.0)
        assert qse.li_thickness_borderline_max_um == pytest.approx(100.0)
        assert qse.ec_ratio_practical_max_g_Ah == pytest.approx(3.0)
        assert qse.ec_ratio_borderline_max_g_Ah == pytest.approx(5.0)
        assert qse.plasticizer_practical_max_wt_pct == pytest.approx(20.0)
        assert qse.plasticizer_borderline_max_wt_pct == pytest.approx(40.0)
        assert qse.separator_thickness_practical_max_um == pytest.approx(50.0)
        assert qse.separator_thickness_borderline_max_um == pytest.approx(100.0)
        assert qse.operating_temp_practical_max_C == pytest.approx(30.0)
        assert qse.operating_temp_borderline_max_C == pytest.approx(50.0)
        assert qse.operating_temp_elevated_gap_min_C == pytest.approx(55.0)

        assert ssb.track == TechTrack.SSB
        assert ssb.stack_pressure_practical_max_MPa == pytest.approx(2.0)
        assert ssb.stack_pressure_borderline_max_MPa == pytest.approx(10.0)
        assert ssb.separator_thickness_practical_max_um == pytest.approx(50.0)

        assert conv.track == TechTrack.CONVENTIONAL_LI
        assert conv.areal_loading_practical_min == pytest.approx(3.0)
        assert conv.ec_ratio_practical_max_g_Ah == pytest.approx(3.0)

    def test_editable_profile_overrides_and_validation(self) -> None:
        ev_profile = get_benchmark_profile(
            TechTrack.QSE_LMB,
            overrides={
                "areal_loading_practical_min": 4.0,
                "separator_thickness_practical_max_um": 30.0,
                "default_electrolyte_density_g_mL": 1.35,
            },
        )
        assert ev_profile.areal_loading_practical_min == pytest.approx(4.0)
        assert ev_profile.separator_thickness_practical_max_um == pytest.approx(30.0)
        assert ev_profile.default_electrolyte_density_g_mL == pytest.approx(1.35)

        # Invalid inverted threshold raises Pydantic ValidationError
        with pytest.raises(ValidationError):
            get_benchmark_profile(
                TechTrack.SSB,
                overrides={"stack_pressure_practical_max_MPa": 15.0, "stack_pressure_borderline_max_MPa": 10.0},
            )

        # Unknown field override fails loudly
        with pytest.raises(ValueError, match="Unknown benchmark threshold"):
            get_benchmark_profile(TechTrack.QSE_LMB, overrides={"nonexistent_threshold": 99.0})

    def test_applicable_metrics_and_literature_citations_by_track(self) -> None:
        qse_metrics = get_applicable_metrics(TechTrack.QSE_LMB)
        ssb_metrics = get_applicable_metrics(TechTrack.SSB)
        conv_metrics = get_applicable_metrics(TechTrack.CONVENTIONAL_LI)

        assert qse_metrics == TRACK_APPLICABLE_METRICS[TechTrack.QSE_LMB]
        assert "liquid_plasticizer" in qse_metrics
        assert "ec_ratio" in qse_metrics
        assert "np_ratio" in qse_metrics
        assert "stack_pressure" not in qse_metrics

        assert "stack_pressure" in ssb_metrics
        assert "separator_thickness" in ssb_metrics
        assert "np_ratio" in ssb_metrics
        assert "ec_ratio" not in ssb_metrics
        assert "liquid_plasticizer" not in ssb_metrics

        assert conv_metrics == ("areal_loading", "ec_ratio", "operating_temp", "cell_format")
        assert "np_ratio" not in conv_metrics
        assert "stack_pressure" not in conv_metrics
        assert "liquid_plasticizer" not in conv_metrics
        assert "separator_thickness" not in conv_metrics

        for key in set(qse_metrics) | set(ssb_metrics) | set(conv_metrics):
            assert key in BENCHMARK_CITATIONS and BENCHMARK_CITATIONS[key]

        meta = get_benchmark_metadata(TechTrack.SSB)
        meta_keys = [row["metric_key"] for row in meta]
        assert meta_keys == list(ssb_metrics)
        pressure_meta = next(r for r in meta if r["metric_key"] == "stack_pressure")
        assert "Janek & Zeier" in pressure_meta["cited_source"]

    def test_l01_liquid_plasticizer_benchmark_citation_is_company_agnostic(self) -> None:
        citation = BENCHMARK_CITATIONS["liquid_plasticizer"]
        assert "condensed" not in citation.lower()
        assert citation == "Industrial semi-solid / gel-polymer electrolyte benchmarks"


# =============================================================================
# 2. First-Principles Back-Calculations
# =============================================================================


class TestFirstPrinciplesMath:
    def test_implied_np_ratio_formula_and_provenance(self) -> None:
        assert LI_AREAL_CAPACITY_MAH_PER_CM2_PER_UM == pytest.approx(0.206)

        # Practical thin Li (20 um) on high-loading cathode (4.0 mAh/cm2) -> N/P = 1.03
        calc_low = calculate_implied_np_ratio(20.0, 4.0)
        assert calc_low is not None
        assert calc_low.metric_key == "np_ratio"
        assert calc_low.value == pytest.approx((20.0 * 0.206) / 4.0, rel=1e-4)
        assert calc_low.provenance == ValueProvenance.DERIVED_FIRST_PRINCIPLES
        assert "0.206" in calc_low.formula_display
        assert calc_low.inputs_used["li_foil_thickness_um"] == pytest.approx(20.0)
        assert calc_low.inputs_used["areal_loading_mAh_cm2"] == pytest.approx(4.0)
        assert calc_low.assumptions is not None

        # Thick lab Li chip (450 um) on low-loading cathode (1.5 mAh/cm2) -> N/P = 61.8
        calc_thick = calculate_implied_np_ratio(450.0, 1.5)
        assert calc_thick is not None
        assert calc_thick.value == pytest.approx(61.8, rel=1e-4)

        # Anode-free (0 um Li) -> N/P = 0.0 ONLY when anode_free=True (B-10)
        assert calculate_implied_np_ratio(0.0, 3.5) is None
        calc_zero = calculate_implied_np_ratio(0.0, 3.5, anode_free=True)
        assert calc_zero is not None
        assert calc_zero.value == pytest.approx(0.0)

    def test_implied_np_ratio_invalid_inputs_return_none(self) -> None:
        assert calculate_implied_np_ratio(None, 3.0) is None
        assert calculate_implied_np_ratio(50.0, None) is None
        assert calculate_implied_np_ratio(50.0, 0.0) is None
        assert calculate_implied_np_ratio(50.0, -2.0) is None
        assert calculate_implied_np_ratio(-10.0, 3.0) is None
        assert calculate_implied_np_ratio(float("nan"), 3.0) is None
        assert calculate_implied_np_ratio(50.0, float("inf")) is None

    def test_implied_ec_ratio_carbonate_and_fluorinated_densities(self) -> None:
        assert CARBONATE_ELECTROLYTE_DENSITY_G_ML == pytest.approx(1.2)
        assert FLUORINATED_ELECTROLYTE_DENSITY_G_ML == pytest.approx(1.4)

        # 35 uL, 12 mm diameter, 3.4 mAh/cm2, carbonate density 1.2 g/mL
        area_cm2 = math.pi * (12.0 / 20.0) ** 2
        expected_uL_mAh = 35.0 / (area_cm2 * 3.4)
        expected_g_Ah_carb = expected_uL_mAh * 1.2

        calc_carb = calculate_implied_ec_ratio(35.0, 12.0, 3.4, density_g_mL=1.2)
        assert calc_carb is not None
        assert calc_carb.metric_key == "ec_ratio"
        assert calc_carb.unit == "g/Ah"
        assert calc_carb.provenance == ValueProvenance.DERIVED_FIRST_PRINCIPLES
        assert calc_carb.value == pytest.approx(expected_g_Ah_carb, rel=1e-4)
        assert calc_carb.inputs_used["ec_ratio_uL_mAh"] == pytest.approx(expected_uL_mAh, rel=1e-3)
        assert calc_carb.inputs_used["electrolyte_density_g_mL"] == pytest.approx(1.2)
        assert "µL/mAh" in calc_carb.formula_display and "g/Ah" in calc_carb.formula_display

        # Same cell with fluorinated electrolyte (1.4 g/mL)
        calc_fl = calculate_implied_ec_ratio(35.0, 12.0, 3.4, density_g_mL=1.4)
        assert calc_fl is not None
        assert calc_fl.value == pytest.approx(expected_uL_mAh * 1.4, rel=1e-4)

    def test_implied_ec_ratio_invalid_inputs_and_fallbacks(self) -> None:
        assert calculate_implied_ec_ratio(None, 12.0, 3.0) is None
        assert calculate_implied_ec_ratio(30.0, None, 3.0) is None
        assert calculate_implied_ec_ratio(30.0, 12.0, None) is None
        assert calculate_implied_ec_ratio(-5.0, 12.0, 3.0) is None
        assert calculate_implied_ec_ratio(0.0, 12.0, 3.0) is None
        assert calculate_implied_ec_ratio(30.0, 0.0, 3.0) is None
        assert calculate_implied_ec_ratio(30.0, 12.0, 0.0) is None
        assert calculate_implied_ec_ratio(30.0, 12.0, 3.0, density_g_mL=0.0) is None

        # Unit conversion from reported uL/mAh -> g/Ah
        conv = convert_ec_uL_mAh_to_g_Ah(2.5, density_g_mL=1.2)
        assert conv is not None
        assert conv.value == pytest.approx(3.0)
        assert conv.provenance == ValueProvenance.DERIVED_FIRST_PRINCIPLES

        # Capacity-based E/C fallback (e.g., 350 uL in 150 mAh pouch cell @ 1.2 g/mL -> 2.8 g/Ah)
        cap_ec = calculate_implied_ec_ratio_from_capacity(350.0, 150.0, density_g_mL=1.2)
        assert cap_ec is not None
        assert cap_ec.value == pytest.approx((350.0 / 150.0) * 1.2, rel=1e-4)
        assert cap_ec.provenance == ValueProvenance.DERIVED_FIRST_PRINCIPLES
        assert calculate_implied_ec_ratio_from_capacity(350.0, 0.0) is None
        assert calculate_implied_ec_ratio_from_capacity(0.0, 150.0) is None

    def test_fluorinated_density_detection_and_resolution(self) -> None:
        assert is_fluorinated_electrolyte("All-fluorinated LHCE with LiFSI-FEC-TTE") is True
        assert is_fluorinated_electrolyte("1 M LiPF6 in EC/DMC carbonate electrolyte") is False
        assert is_fluorinated_electrolyte(None) is False

        default_profile = get_benchmark_profile(TechTrack.QSE_LMB)

        # Explicit reported density wins
        m_reported = ExtractedExperimentalMetrics(
            document_title="Reported density",
            electrolyte_system="Fluorinated LHCE",
            electrolyte_density_g_mL=1.52,
        )
        rho, note = resolve_electrolyte_density(m_reported, default_profile)
        assert rho == pytest.approx(1.52)
        assert "reported" in note.lower()

        # Fluorinated chemistry auto-selects 1.4 g/mL when using default profile density
        m_fluor = ExtractedExperimentalMetrics(
            document_title="Fluorinated QSE",
            electrolyte_system="In-situ fluorinated gel polymer with HFE/FEC",
        )
        rho_fl, note_fl = resolve_electrolyte_density(m_fluor, default_profile)
        assert rho_fl == pytest.approx(1.4)
        assert "fluorinated" in note_fl.lower()

        # Custom profile override takes precedence over auto-default
        custom_profile = get_benchmark_profile(
            TechTrack.QSE_LMB,
            overrides={"default_electrolyte_density_g_mL": 1.32},
        )
        rho_custom, note_custom = resolve_electrolyte_density(m_fluor, custom_profile)
        assert rho_custom == pytest.approx(1.32)
        assert "custom" in note_custom.lower()

    def test_b17_minor_fec_additive_in_carbonate_electrolyte_uses_carbonate_density(self) -> None:
        default_profile = get_benchmark_profile(TechTrack.QSE_LMB)

        for carbonate_with_fec in (
            "1 M LiPF6 in EC/DMC (1:1) with 5 wt% FEC",
            "1 M LiPF6 in EC/EMC (3:7) + 2% FEC",
            "1 M LiPF6 in EC/DEC (1:1 v/v) containing 10 vol% FEC additive",
            "1 M LiPF6 in EC/EMC (3:7) with 5 wt% fluoroethylene carbonate additive",
        ):
            assert is_fluorinated_electrolyte(carbonate_with_fec) is False, carbonate_with_fec
            rho, note = resolve_electrolyte_density(
                ExtractedExperimentalMetrics(
                    document_title="Carbonate + Minor FEC",
                    electrolyte_system=carbonate_with_fec,
                ),
                default_profile,
            )
            assert rho == pytest.approx(CARBONATE_ELECTROLYTE_DENSITY_G_ML)
            assert "carbonate" in note.lower()

        # Bulk fluorinated solvent / LHCE still resolves to 1.4 g/mL even if EC/DMC or FEC appears
        for bulk_fluor in (
            "1 M LiFSI in EC/DMC/TTE localized high-concentration electrolyte (LHCE)",
            "All-fluorinated LHCE with LiFSI-FEC-TTE",
            "1 M LiFSI in FEC/FEMC (1:1)",
        ):
            assert is_fluorinated_electrolyte(bulk_fluor) is True, bulk_fluor
            rho_fl, _ = resolve_electrolyte_density(
                ExtractedExperimentalMetrics(
                    document_title="Bulk Fluorinated",
                    electrolyte_system=bulk_fluor,
                ),
                default_profile,
            )
            assert rho_fl == pytest.approx(FLUORINATED_ELECTROLYTE_DENSITY_G_ML)


# =============================================================================
# 3. Deterministic Classification & Boundary Verification
# =============================================================================


class TestMetricClassification:
    def _item_map(self, report: RealityAuditReport) -> dict:
        return {item.metric_key: item for item in report.scorecard}

    @pytest.mark.parametrize(
        ("loading", "expected"),
        [
            (4.5, AuditStatus.PRACTICAL),
            (3.0, AuditStatus.PRACTICAL),
            (2.99, AuditStatus.BORDERLINE),
            (2.0, AuditStatus.BORDERLINE),
            (1.99, AuditStatus.LAB_GAP),
            (0.8, AuditStatus.LAB_GAP),
            (None, AuditStatus.OMITTED),
        ],
    )
    def test_areal_loading_boundaries(self, loading: float | None, expected: AuditStatus) -> None:
        metrics = ExtractedExperimentalMetrics(
            document_title="Areal Loading Boundary",
            track=TechTrack.QSE_LMB,
            areal_loading_mAh_cm2=loading,
            cathode_active_mass_loading_mg_cm2=12.0 if loading is None else None,
        )
        report = audit_manuscript(metrics)
        item = self._item_map(report)["areal_loading"]
        assert item.status == expected
        if loading is None:
            assert item.provenance == ValueProvenance.OMITTED
            assert "12" in item.rationale  # Mentions mass loading context without fabricating mAh/cm2
        else:
            assert item.provenance == ValueProvenance.DIRECTLY_REPORTED

    def test_np_ratio_direct_derived_anode_free_li_fallback_and_omitted(self) -> None:
        # 1. Directly reported practical N/P
        r_direct = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Direct N/P",
                track=TechTrack.QSE_LMB,
                reported_np_ratio=2.2,
            )
        )
        it_direct = self._item_map(r_direct)["np_ratio"]
        assert it_direct.status == AuditStatus.PRACTICAL
        assert it_direct.provenance == ValueProvenance.DIRECTLY_REPORTED
        assert it_direct.value_numeric == pytest.approx(2.2)

        # 2. Derived N/P (Borderline: 50 um Li / 3.4 mAh/cm2 -> 3.03)
        r_derived = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Derived N/P Borderline",
                track=TechTrack.QSE_LMB,
                areal_loading_mAh_cm2=3.4,
                li_foil_thickness_um=50.0,
            )
        )
        it_derived = self._item_map(r_derived)["np_ratio"]
        assert it_derived.status == AuditStatus.BORDERLINE
        assert it_derived.provenance == ValueProvenance.DERIVED_FIRST_PRINCIPLES
        assert it_derived.value_numeric == pytest.approx(3.0294, rel=1e-3)
        assert it_derived.derived_calculation is not None
        assert "Derived (First-Principles)" in it_derived.value_display
        assert any(d.metric_key == "np_ratio" for d in r_derived.derived_calculations)

        # 3. Derived N/P (Confirmed Lab-Gap: 450 um thick Li chip / 1.5 mAh/cm2 -> 61.8)
        r_gap = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Thick Li Chip Coin Cell",
                track=TechTrack.QSE_LMB,
                areal_loading_mAh_cm2=1.5,
                li_foil_thickness_um=450.0,
            )
        )
        it_gap = self._item_map(r_gap)["np_ratio"]
        assert it_gap.status == AuditStatus.LAB_GAP
        assert it_gap.provenance == ValueProvenance.DERIVED_FIRST_PRINCIPLES
        assert it_gap.value_numeric == pytest.approx(61.8, rel=1e-3)

        # 4. Anode-free -> Practical
        r_af = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Anode-Free QSE",
                track=TechTrack.QSE_LMB,
                anode_free=True,
                areal_loading_mAh_cm2=3.5,
            )
        )
        it_af = self._item_map(r_af)["np_ratio"]
        assert it_af.status == AuditStatus.PRACTICAL
        assert "anode-free" in it_af.value_display.lower()

        # 5. Li foil thickness fallback when areal loading is omitted
        r_li_only = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Li Thickness Only",
                track=TechTrack.QSE_LMB,
                li_foil_thickness_um=250.0,
            )
        )
        it_li = self._item_map(r_li_only)["np_ratio"]
        assert it_li.status == AuditStatus.LAB_GAP
        assert it_li.provenance == ValueProvenance.DIRECTLY_REPORTED
        assert it_li.unit == "µm"

        # 6. Cross-check divergence note when reported N/P conflicts with thick Li foil
        r_conflict = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Discrepant N/P Claim",
                track=TechTrack.QSE_LMB,
                areal_loading_mAh_cm2=2.0,
                reported_np_ratio=2.0,
                li_foil_thickness_um=100.0,  # Implied N/P = 10.3!
            )
        )
        it_conf = self._item_map(r_conflict)["np_ratio"]
        assert it_conf.provenance == ValueProvenance.DIRECTLY_REPORTED
        assert it_conf.derived_calculation is not None
        assert "10.3" in it_conf.rationale or "discrep" in it_conf.rationale.lower()

        # 7. Omitted when no anode excess data reported
        r_omit = audit_manuscript(
            ExtractedExperimentalMetrics(document_title="Omitted N/P", track=TechTrack.QSE_LMB)
        )
        it_omit = self._item_map(r_omit)["np_ratio"]
        assert it_omit.status == AuditStatus.OMITTED
        assert it_omit.provenance == ValueProvenance.OMITTED

    def test_b17_anode_free_prioritized_over_control_li_foil_with_crosscheck_note(self) -> None:
        report = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Anode-Free Pouch With Symmetric Control Foil",
                track=TechTrack.QSE_LMB,
                anode_free=True,
                li_foil_thickness_um=200.0,
                areal_loading_mAh_cm2=3.5,
            )
        )
        item = self._item_map(report)["np_ratio"]
        assert item.status == AuditStatus.PRACTICAL
        assert item.provenance == ValueProvenance.DIRECTLY_REPORTED
        assert item.value_numeric == pytest.approx(0.0)
        assert "anode-free" in item.value_display.lower()
        assert "200" in item.rationale
        assert "11.77" in item.rationale or "cross-check" in item.rationale.lower()

    def test_b10_zero_inputs_rejected_in_audit_manuscript(self) -> None:
        # Zero electrolyte volume must NOT yield PRACTICAL 0.0 g/Ah
        r_zero_ec = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Zero Volume Extraction",
                track=TechTrack.QSE_LMB,
                electrolyte_volume_uL=0.0,
                electrode_diameter_mm=12.0,
                areal_loading_mAh_cm2=3.5,
                cell_capacity_mAh=1000.0,
                cell_format=CellFormat.MULTI_LAYER_POUCH,
            )
        )
        assert self._item_map(r_zero_ec)["ec_ratio"].status == AuditStatus.OMITTED

        # Zero Li thickness with anode_free=False must NOT yield PRACTICAL 0.0 N/P or 0 um
        r_zero_li_with_loading = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Zero Li Non-Anode-Free",
                track=TechTrack.QSE_LMB,
                anode_free=False,
                li_foil_thickness_um=0.0,
                areal_loading_mAh_cm2=3.5,
            )
        )
        assert self._item_map(r_zero_li_with_loading)["np_ratio"].status == AuditStatus.OMITTED

        r_zero_li_only = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Zero Li Only Non-Anode-Free",
                track=TechTrack.QSE_LMB,
                anode_free=False,
                li_foil_thickness_um=0.0,
            )
        )
        assert self._item_map(r_zero_li_only)["np_ratio"].status == AuditStatus.OMITTED

    def test_b10_pouch_and_high_capacity_prefer_capacity_ec_over_coin_disc_diameter(self) -> None:
        # Multi-layer pouch (1 Ah, 2000 uL) that also mentions 12 mm coin punch diameter in Methods
        for fmt in (
            CellFormat.MULTI_LAYER_POUCH,
            CellFormat.SINGLE_LAYER_POUCH,
            CellFormat.CYLINDRICAL_PRISMATIC,
            CellFormat.UNKNOWN,  # cell_capacity_mAh=1000 >> 2 * single-disc (~3.96 mAh)
        ):
            report = audit_manuscript(
                ExtractedExperimentalMetrics(
                    document_title=f"High-Cap Cell ({fmt.value})",
                    track=TechTrack.QSE_LMB,
                    cell_format=fmt,
                    electrode_diameter_mm=12.0,
                    areal_loading_mAh_cm2=3.5,
                    electrolyte_volume_uL=2000.0,
                    cell_capacity_mAh=1000.0,
                )
            )
            ec_item = self._item_map(report)["ec_ratio"]
            assert ec_item.status == AuditStatus.PRACTICAL
            assert ec_item.value_numeric == pytest.approx(2.40, rel=1e-3)
            assert ec_item.derived_calculation is not None
            assert "cell_capacity_mAh" in ec_item.derived_calculation.inputs_used

        # Genuine coin full cell with matching small capacity (4 mAh <= 2 * 3.96 mAh) uses disc geometry
        coin_report = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Coin Full Cell",
                track=TechTrack.QSE_LMB,
                cell_format=CellFormat.COIN_FULL_CELL,
                electrode_diameter_mm=12.0,
                areal_loading_mAh_cm2=3.5,
                electrolyte_volume_uL=40.0,
                cell_capacity_mAh=4.0,
            )
        )
        coin_ec = self._item_map(coin_report)["ec_ratio"]
        assert coin_ec.status == AuditStatus.LAB_GAP
        assert coin_ec.derived_calculation is not None
        assert "electrode_diameter_mm" in coin_ec.derived_calculation.inputs_used

    def test_b17_converted_and_implied_ec_distinguished_and_crosschecked(self) -> None:
        # Reported 2.0 uL/mAh -> converts to 2.40 g/Ah (PRACTICAL),
        # while 80 uL in 12 mm / 2.0 mAh/cm2 coin disc implies ~42.44 g/Ah!
        report = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Converted + Implied E/C Cross-Check",
                track=TechTrack.QSE_LMB,
                reported_ec_ratio_uL_mAh=2.0,
                electrolyte_volume_uL=80.0,
                electrode_diameter_mm=12.0,
                areal_loading_mAh_cm2=2.0,
                cell_format=CellFormat.COIN_FULL_CELL,
            )
        )
        ec_item = self._item_map(report)["ec_ratio"]
        assert ec_item.status == AuditStatus.PRACTICAL
        assert ec_item.value_numeric == pytest.approx(2.40, rel=1e-3)
        assert "discrepancy" in ec_item.rationale.lower()
        assert "42.44" in ec_item.rationale

        # derived_calculations must have NO duplicate metric_key values
        keys = [d.metric_key for d in report.derived_calculations]
        assert len(keys) == len(set(keys))
        assert keys.count("ec_ratio") == 1
        assert len(keys) == 2
        values = sorted(round(d.value, 2) for d in report.derived_calculations)
        assert values == [2.40, 42.44]

    def test_ec_ratio_direct_converted_derived_and_omitted(self) -> None:
        # 1. Directly reported g/Ah (Practical)
        r_direct = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Lean E/C",
                track=TechTrack.QSE_LMB,
                reported_ec_ratio_g_Ah=2.8,
            )
        )
        it_direct = self._item_map(r_direct)["ec_ratio"]
        assert it_direct.status == AuditStatus.PRACTICAL
        assert it_direct.provenance == ValueProvenance.DIRECTLY_REPORTED

        # 2. Reported uL/mAh converted via fluorinated density (3.0 uL/mAh * 1.4 = 4.2 g/Ah -> Borderline)
        r_ul = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Fluorinated uL/mAh",
                track=TechTrack.QSE_LMB,
                electrolyte_system="Fluorinated LHCE",
                reported_ec_ratio_uL_mAh=3.0,
            )
        )
        it_ul = self._item_map(r_ul)["ec_ratio"]
        assert it_ul.status == AuditStatus.BORDERLINE
        assert it_ul.provenance == ValueProvenance.DERIVED_FIRST_PRINCIPLES
        assert it_ul.value_numeric == pytest.approx(4.2, rel=1e-3)

        # 3. Derived from electrolyte volume + diameter + areal loading (Flooded coin cell -> Lab-Gap)
        r_flooded = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Flooded Coin Cell",
                track=TechTrack.CONVENTIONAL_LI,
                electrolyte_volume_uL=60.0,
                electrode_diameter_mm=12.0,
                areal_loading_mAh_cm2=1.5,
            )
        )
        it_flooded = self._item_map(r_flooded)["ec_ratio"]
        assert it_flooded.status == AuditStatus.LAB_GAP
        assert it_flooded.provenance == ValueProvenance.DERIVED_FIRST_PRINCIPLES
        assert it_flooded.value_numeric > 40.0
        assert it_flooded.derived_calculation is not None

        # 4. Derived from electrolyte volume + pouch cell capacity (320 uL / 150 mAh * 1.2 = 2.56 g/Ah -> Practical)
        r_pouch_vol = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Lean Pouch by Capacity",
                track=TechTrack.QSE_LMB,
                electrolyte_volume_uL=320.0,
                cell_capacity_mAh=150.0,
            )
        )
        it_pv = self._item_map(r_pouch_vol)["ec_ratio"]
        assert it_pv.status == AuditStatus.PRACTICAL
        assert it_pv.provenance == ValueProvenance.DERIVED_FIRST_PRINCIPLES
        assert it_pv.value_numeric == pytest.approx(2.56, rel=1e-3)

        # 5. Omitted when only volume is given without area/loading or cell capacity
        r_partial = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Volume Without Area",
                track=TechTrack.QSE_LMB,
                electrolyte_volume_uL=50.0,
            )
        )
        it_partial = self._item_map(r_partial)["ec_ratio"]
        assert it_partial.status == AuditStatus.OMITTED
        assert "50" in it_partial.rationale

    @pytest.mark.parametrize(
        ("plasticizer", "expected"),
        [
            (15.0, AuditStatus.PRACTICAL),
            (20.0, AuditStatus.PRACTICAL),
            (25.0, AuditStatus.BORDERLINE),
            (40.0, AuditStatus.BORDERLINE),
            (55.0, AuditStatus.LAB_GAP),
            (None, AuditStatus.OMITTED),
        ],
    )
    def test_liquid_plasticizer_boundaries(self, plasticizer: float | None, expected: AuditStatus) -> None:
        report = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="QSE Plasticizer",
                track=TechTrack.QSE_LMB,
                liquid_plasticizer_wt_pct=plasticizer,
            )
        )
        assert self._item_map(report)["liquid_plasticizer"].status == expected

    @pytest.mark.parametrize(
        ("pressure", "expected"),
        [
            (0.5, AuditStatus.PRACTICAL),
            (2.0, AuditStatus.PRACTICAL),
            (5.0, AuditStatus.BORDERLINE),
            (10.0, AuditStatus.BORDERLINE),
            (25.0, AuditStatus.LAB_GAP),
            (None, AuditStatus.OMITTED),
        ],
    )
    def test_stack_pressure_boundaries_ssb(self, pressure: float | None, expected: AuditStatus) -> None:
        report = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="SSB Pressure",
                track=TechTrack.SSB,
                stack_pressure_MPa=pressure,
            )
        )
        assert self._item_map(report)["stack_pressure"].status == expected

    @pytest.mark.parametrize(
        ("thickness", "expected"),
        [
            (25.0, AuditStatus.PRACTICAL),
            (50.0, AuditStatus.PRACTICAL),
            (75.0, AuditStatus.BORDERLINE),
            (100.0, AuditStatus.BORDERLINE),
            (500.0, AuditStatus.LAB_GAP),
            (None, AuditStatus.OMITTED),
        ],
    )
    def test_separator_thickness_boundaries(self, thickness: float | None, expected: AuditStatus) -> None:
        report = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Separator Thickness",
                track=TechTrack.SSB,
                electrolyte_separator_thickness_um=thickness,
            )
        )
        assert self._item_map(report)["separator_thickness"].status == expected

    @pytest.mark.parametrize(
        ("op_temp", "cold_temp", "expected"),
        [
            (25.0, None, AuditStatus.PRACTICAL),
            (30.0, None, AuditStatus.PRACTICAL),
            (25.0, -40.0, AuditStatus.PRACTICAL),
            (None, -30.0, AuditStatus.PRACTICAL),
            (35.0, None, AuditStatus.BORDERLINE),
            (50.0, None, AuditStatus.BORDERLINE),
            (52.0, None, AuditStatus.LAB_GAP),
            (55.0, None, AuditStatus.LAB_GAP),
            (60.0, None, AuditStatus.LAB_GAP),
            (45.0, -30.0, AuditStatus.PRACTICAL),  # Monotonic wide-temp demo across all val > practical_max
            (52.0, -30.0, AuditStatus.PRACTICAL),  # Monotonic wide-temp demo
            (60.0, -30.0, AuditStatus.PRACTICAL),  # Wide-temp demo, NOT elevated-temp-only
            (None, None, AuditStatus.OMITTED),
        ],
    )
    def test_operating_temperature_boundaries(
        self, op_temp: float | None, cold_temp: float | None, expected: AuditStatus
    ) -> None:
        report = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Temperature Test",
                track=TechTrack.QSE_LMB,
                operating_temp_C=op_temp,
                cold_test_temp_C=cold_temp,
            )
        )
        item = self._item_map(report)["operating_temp"]
        assert item.status == expected

    def test_b09_operating_temp_borderline_max_override_and_subzero_rationale(self) -> None:
        # 1) Editing operating_temp_borderline_max_C to 40 °C must turn 45 °C into LAB_GAP
        strict_temp = get_benchmark_profile(
            TechTrack.QSE_LMB,
            overrides={"operating_temp_borderline_max_C": 40.0},
        )
        r_40 = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="40 C Cell",
                track=TechTrack.QSE_LMB,
                operating_temp_C=40.0,
            ),
            profile=strict_temp,
        )
        r_45 = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="45 C Cell",
                track=TechTrack.QSE_LMB,
                operating_temp_C=45.0,
            ),
            profile=strict_temp,
        )
        assert self._item_map(r_40)["operating_temp"].status == AuditStatus.BORDERLINE
        assert self._item_map(r_45)["operating_temp"].status == AuditStatus.LAB_GAP

        # 2) Dedicated sub-zero rationale when operating_temp_C <= 0 °C (never "room/ambient")
        for cold_op in (-30.0, 0.0):
            r_cold = audit_manuscript(
                ExtractedExperimentalMetrics(
                    document_title=f"Cold {cold_op} C Cell",
                    track=TechTrack.QSE_LMB,
                    operating_temp_C=cold_op,
                )
            )
            cold_item = self._item_map(r_cold)["operating_temp"]
            assert cold_item.status == AuditStatus.PRACTICAL
            assert "room/ambient" not in cold_item.rationale.lower()
            assert "sub-zero" in cold_item.rationale.lower() or "cold" in cold_item.rationale.lower()

    @pytest.mark.parametrize(
        ("fmt", "expected"),
        [
            (CellFormat.MULTI_LAYER_POUCH, AuditStatus.PRACTICAL),
            (CellFormat.CYLINDRICAL_PRISMATIC, AuditStatus.PRACTICAL),
            (CellFormat.SINGLE_LAYER_POUCH, AuditStatus.BORDERLINE),
            (CellFormat.COIN_FULL_CELL, AuditStatus.LAB_GAP),
            (CellFormat.SYMMETRIC_OR_HALF_CELL, AuditStatus.LAB_GAP),
            (CellFormat.UNKNOWN, AuditStatus.OMITTED),
        ],
    )
    def test_cell_format_classification(self, fmt: CellFormat, expected: AuditStatus) -> None:
        report = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Format Test",
                track=TechTrack.QSE_LMB,
                cell_format=fmt,
            )
        )
        assert self._item_map(report)["cell_format"].status == expected


# =============================================================================
# 4. Track Isolation, Editable Thresholds, Reporting & End-to-End Integration
# =============================================================================


class TestTrackAuditsAndReporting:
    def test_track_isolation_audits_only_relevant_metrics(self) -> None:
        # QSE/LMB: 7 metrics, no stack_pressure even if populated
        qse_report = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="QSE Manuscript",
                track=TechTrack.QSE_LMB,
                stack_pressure_MPa=50.0,
            )
        )
        qse_keys = [i.metric_key for i in qse_report.scorecard]
        assert len(qse_keys) == 7
        assert "stack_pressure" not in qse_keys
        assert "liquid_plasticizer" in qse_keys
        assert "ec_ratio" in qse_keys

        # SSB: 6 metrics, includes stack_pressure, excludes ec_ratio & liquid_plasticizer
        ssb_report = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="SSB Manuscript",
                track=TechTrack.SSB,
                reported_ec_ratio_g_Ah=12.0,
                liquid_plasticizer_wt_pct=80.0,
                stack_pressure_MPa=1.5,
            )
        )
        ssb_keys = [i.metric_key for i in ssb_report.scorecard]
        assert len(ssb_keys) == 6
        assert "stack_pressure" in ssb_keys
        assert "ec_ratio" not in ssb_keys
        assert "liquid_plasticizer" not in ssb_keys

        # Conventional Li-Ion: 4 metrics only
        conv_report = audit_manuscript(
            ExtractedExperimentalMetrics(
                document_title="Conventional Li-Ion Manuscript",
                track=TechTrack.CONVENTIONAL_LI,
                li_foil_thickness_um=500.0,
                stack_pressure_MPa=30.0,
                liquid_plasticizer_wt_pct=90.0,
                electrolyte_separator_thickness_um=300.0,
            )
        )
        conv_keys = [i.metric_key for i in conv_report.scorecard]
        assert conv_keys == ["areal_loading", "ec_ratio", "operating_temp", "cell_format"]

    def test_editable_profile_changes_audit_outcomes_deterministically(self) -> None:
        metrics = ExtractedExperimentalMetrics(
            document_title="3.5 mAh/cm2 SSB Cell",
            track=TechTrack.SSB,
            areal_loading_mAh_cm2=3.5,
            reported_np_ratio=2.2,
            stack_pressure_MPa=1.8,
            electrolyte_separator_thickness_um=40.0,
            operating_temp_C=25.0,
            cell_format=CellFormat.MULTI_LAYER_POUCH,
        )
        default_report = audit_manuscript(metrics)
        assert default_report.practical_count == 6
        assert default_report.overall_readiness_score == pytest.approx(100.0)

        # Tighten to strict EV targets (loading >= 4.0, pressure <= 1.0, separator <= 30)
        strict_ev = get_benchmark_profile(
            TechTrack.SSB,
            overrides={
                "areal_loading_practical_min": 4.0,
                "stack_pressure_practical_max_MPa": 1.0,
                "separator_thickness_practical_max_um": 30.0,
            },
        )
        strict_report = audit_manuscript(metrics, profile=strict_ev)
        strict_map = {i.metric_key: i for i in strict_report.scorecard}
        assert strict_map["areal_loading"].status == AuditStatus.BORDERLINE
        assert strict_map["stack_pressure"].status == AuditStatus.BORDERLINE
        assert strict_map["separator_thickness"].status == AuditStatus.BORDERLINE
        assert strict_report.practical_count == 3
        assert strict_report.borderline_count == 3
        assert strict_report.overall_readiness_score < default_report.overall_readiness_score

    def test_score_ordering_and_separation_of_gaps_vs_omissions(self) -> None:
        practical_pouch = ExtractedExperimentalMetrics(
            paper_id="W_PRACTICAL",
            document_title="Practical Ah-Scale QSE Pouch",
            track=TechTrack.QSE_LMB,
            areal_loading_mAh_cm2=4.0,
            reported_np_ratio=2.0,
            reported_ec_ratio_g_Ah=2.5,
            liquid_plasticizer_wt_pct=15.0,
            electrolyte_separator_thickness_um=25.0,
            operating_temp_C=25.0,
            cold_test_temp_C=-40.0,
            cell_format=CellFormat.MULTI_LAYER_POUCH,
            evidence_quotes=[
                VerbatimEvidence(
                    field_name="areal_loading_mAh_cm2",
                    quote="Cathode areal loading was 4.0 mAh cm-2.",
                    page_number=3,
                ),
                VerbatimEvidence(
                    field_name="reported_ec_ratio_g_Ah",
                    quote="Lean electrolyte E/C ratio was controlled at 2.5 g Ah-1.",
                    page_number=4,
                ),
            ],
        )
        omitted_paper = ExtractedExperimentalMetrics(
            paper_id="W_OMITTED",
            document_title="Sparse Undocumented QSE Paper",
            track=TechTrack.QSE_LMB,
        )
        lab_gap_coin = ExtractedExperimentalMetrics(
            paper_id="W_LAB_GAP",
            document_title="Flooded Thick-Li Lab Coin Cell",
            track=TechTrack.QSE_LMB,
            areal_loading_mAh_cm2=1.2,
            li_foil_thickness_um=450.0,
            electrolyte_volume_uL=80.0,
            electrode_diameter_mm=12.0,
            liquid_plasticizer_wt_pct=65.0,
            electrolyte_separator_thickness_um=250.0,
            operating_temp_C=60.0,
            cell_format=CellFormat.COIN_FULL_CELL,
        )

        r_prac, r_omit, r_gap = audit_batch([practical_pouch, omitted_paper, lab_gap_coin])

        assert r_prac.overall_readiness_score == pytest.approx(100.0)
        assert r_prac.practical_count == 7
        assert r_prac.key_gaps == []
        assert r_prac.key_omissions == []
        prac_map = {i.metric_key: i for i in r_prac.scorecard}
        assert prac_map["areal_loading"].verbatim_quote == "Cathode areal loading was 4.0 mAh cm-2."
        assert prac_map["ec_ratio"].verbatim_quote == "Lean electrolyte E/C ratio was controlled at 2.5 g Ah-1."

        assert r_omit.omitted_count == 7
        assert r_omit.lab_gap_count == 0
        assert len(r_omit.key_omissions) == 7
        assert r_omit.key_gaps == []

        assert r_gap.lab_gap_count == 7
        assert r_gap.omitted_count == 0
        assert len(r_gap.key_gaps) == 7
        assert r_gap.key_omissions == []
        assert r_gap.overall_readiness_score == pytest.approx(0.0)

        assert r_prac.overall_readiness_score > r_omit.overall_readiness_score > r_gap.overall_readiness_score

        # JSON round-trip validation
        restored = RealityAuditReport.model_validate_json(r_gap.model_dump_json())
        assert restored == r_gap

    def test_auditor_facade_comparison_rows_and_cli_text(self) -> None:
        auditor = RealityAuditor(
            profile=get_benchmark_profile(TechTrack.QSE_LMB, overrides={"areal_loading_practical_min": 3.5})
        )
        metrics = ExtractedExperimentalMetrics(
            paper_id="W_SAMPLE_1",
            document_title="In-Situ Poly(DOL) Gel Electrolyte for -40 C LMB",
            track=TechTrack.QSE_LMB,
            electrolyte_system="In-situ fluorinated gel polymer electrolyte",
            areal_loading_mAh_cm2=3.6,
            li_foil_thickness_um=50.0,
            electrolyte_volume_uL=30.0,
            electrode_diameter_mm=12.0,
            liquid_plasticizer_wt_pct=18.0,
            electrolyte_separator_thickness_um=30.0,
            operating_temp_C=25.0,
            cold_test_temp_C=-40.0,
            cell_format=CellFormat.SINGLE_LAYER_POUCH,
        )
        report = auditor.audit(metrics)
        assert report.audit_id == "audit_W_SAMPLE_1"
        assert len(report.derived_calculations) == 2  # Both N/P and E/C derived!

        rows = summarize_audit_comparison_rows([report])
        assert len(rows) == 1
        row = rows[0]
        assert row["document_title"] == metrics.document_title
        assert row["track"] == TechTrack.QSE_LMB.value
        assert row["overall_readiness_score"] == report.overall_readiness_score
        assert "areal_loading" in row
        assert "np_ratio" in row
        assert "ec_ratio" in row

        rendered = format_audit_report_text(report)
        assert "In-Situ Poly(DOL) Gel Electrolyte" in rendered
        assert "Derived (First-Principles)" in rendered
        assert "N/P" in rendered and "E/C" in rendered

    def test_end_to_end_tier2_extractor_into_reality_auditor(self) -> None:
        """Checkpoint 1 integration check: raw manuscript text -> Tier 2 extraction -> RealityAuditReport."""
        sample_qse_manuscript = (
            "[Page 1]\n"
            "In-Situ Crosslinked Gel-Polymer Electrolyte Enabling Sub-Zero Lithium-Metal Pouch Cells\n\n"
            "[Page 3]\n"
            "Experimental Section\n"
            "The NCM811 cathode had an areal loading of 3.4 mAh cm-2 and an electrode diameter of 12 mm. "
            "A 50 um lithium metal foil was paired with the cathode. "
            "The in-situ gel-polymer electrolyte contained 18 wt% liquid plasticizer and had a membrane thickness of 28 um. "
            "During assembly, 40 uL of precursor electrolyte was injected into each CR2032 coin cell. "
            "Electrochemical cycling was conducted at 25 C and low-temperature tests were performed at -40 C. "
            "The cell delivered 85.4% capacity retention after 350 cycles.\n"
        )
        extractor = Tier2FullTextExtractor()  # Offline deterministic heuristic
        metrics = extractor.extract_from_text(
            sample_qse_manuscript,
            document_title="In-Situ Crosslinked Gel-Polymer Electrolyte",
            track=TechTrack.QSE_LMB,
            paper_id="SAMPLE_QSE_01",
        )
        report = audit_manuscript(metrics)

        item_map = {item.metric_key: item for item in report.scorecard}
        assert item_map["areal_loading"].status == AuditStatus.PRACTICAL
        assert item_map["np_ratio"].provenance == ValueProvenance.DERIVED_FIRST_PRINCIPLES
        assert item_map["np_ratio"].status == AuditStatus.BORDERLINE  # (50 * 0.206) / 3.4 = 3.03
        assert item_map["ec_ratio"].provenance == ValueProvenance.DERIVED_FIRST_PRINCIPLES
        assert item_map["ec_ratio"].status == AuditStatus.LAB_GAP  # 40 uL in 12 mm coin -> ~12.48 g/Ah
        assert item_map["liquid_plasticizer"].status == AuditStatus.PRACTICAL
        assert item_map["separator_thickness"].status == AuditStatus.PRACTICAL
        assert item_map["operating_temp"].status == AuditStatus.PRACTICAL
        assert item_map["cell_format"].status == AuditStatus.LAB_GAP  # CR2032 coin cell
        assert report.practical_count == 4
        assert report.borderline_count == 1
        assert report.lab_gap_count == 2
        assert report.omitted_count == 0
        assert len(report.derived_calculations) == 2
        assert item_map["areal_loading"].verbatim_quote is not None
