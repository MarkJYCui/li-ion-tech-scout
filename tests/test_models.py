"""
Unit tests for Li-Scout Pydantic v2 schemas (Tabs 1–4), coercion helpers,
localization parity, and UI CSS helpers.
"""

from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from localization import LANGUAGE_LABELS, SUPPORTED_LANGUAGES, TRANSLATIONS, get_text, missing_keys
from models import (
    ApplicationScenario,
    AssigneeCategory,
    AuditStatus,
    BenchmarkThresholdProfile,
    CellFormat,
    Claim1ReviewCard,
    DerivedCalculation,
    ExtractedExperimentalMetrics,
    LiteratureScoutEntry,
    MetricAuditItem,
    PaperRecord,
    PaperToPatentMatch,
    PatentFamilySummary,
    PatentLandscapeSummary,
    PatentRecord,
    RealityAuditReport,
    ScenarioMatchScore,
    ScoutingBriefPayload,
    SearchQueryConfig,
    SweepCheckpoint,
    SweepStatus,
    TechTrack,
    Tier1AbstractExtraction,
    ValidationGate,
    ValidationRoadmap,
    ValueProvenance,
    VerbatimEvidence,
    coerce_optional_float,
    coerce_optional_int,
    coerce_optional_str,
    coerce_str_list,
    normalize_doi,
)
from ui.styles import CUSTOM_CSS
from ui.widgets import escape_badge_text


# =============================================================================
# 1. Shared Coercion & Normalization Helpers
# =============================================================================


class TestCoercionHelpers:
    def test_coerce_optional_float_numbers_and_units(self) -> None:
        assert coerce_optional_float(3.5) == 3.5
        assert coerce_optional_float(4) == 4.0
        assert coerce_optional_float("3.2 mAh/cm2") == 3.2
        assert coerce_optional_float("~20 wt%") == 20.0
        assert coerce_optional_float("-41 °C") == -41.0
        assert coerce_optional_float("−25.5 °C") == -25.5
        assert coerce_optional_float("1,250.5 cycles") == 1250.5

    def test_coerce_optional_float_nulls_bools_and_nonfinite(self) -> None:
        assert coerce_optional_float(None) is None
        assert coerce_optional_float(True) is None
        assert coerce_optional_float(False) is None
        assert coerce_optional_float(float("nan")) is None
        assert coerce_optional_float(math.inf) is None
        assert coerce_optional_float("") is None
        assert coerce_optional_float("Not Reported") is None
        assert coerce_optional_float("Unspecified / N/A") is None
        assert coerce_optional_float("no numeric value here") is None

    def test_coerce_optional_int(self) -> None:
        assert coerce_optional_int("500 cycles") == 500
        assert coerce_optional_int("2024.0") == 2024
        assert coerce_optional_int("Not Reported") is None
        assert coerce_optional_int(True) is None

    def test_coerce_optional_str_hides_sentinels(self) -> None:
        assert coerce_optional_str("  NCM811  ") == "NCM811"
        assert coerce_optional_str("Not Reported") is None
        assert coerce_optional_str("Unspecified") is None
        assert coerce_optional_str("N/A") is None
        assert coerce_optional_str("   ") is None
        assert coerce_optional_str(None) is None
        assert coerce_optional_str(False) is None

    def test_coerce_str_list_deduplicates_and_splits(self) -> None:
        assert coerce_str_list("Nature Energy, Joule; Electrochimica Acta, Joule") == [
            "Nature Energy",
            "Joule",
            "Electrochimica Acta",
        ]
        assert coerce_str_list(["CATL", "Not Reported", " ", "CATL", "BYD"]) == ["CATL", "BYD"]
        assert coerce_str_list(None) == []

    def test_normalize_doi(self) -> None:
        assert normalize_doi("https://doi.org/10.1038/s41560-023-01234-5.") == "10.1038/s41560-023-01234-5"
        assert normalize_doi("DOI: 10.1016/J.ELECTACTA.2026.01.001 ") == "10.1016/j.electacta.2026.01.001"
        assert normalize_doi("N/A") is None


# =============================================================================
# 2. Tab 1: Literature Search, Tier 1 Extraction & Sweep Checkpoints
# =============================================================================


class TestTab1Models:
    def test_search_query_config_coercion_and_year_validation(self) -> None:
        cfg = SearchQueryConfig(
            keywords="  in-situ gel polymer electrolyte  ",
            journal_filter="Nature Energy, Joule; Electrochimica Acta",
            year_from="2020",
            year_to="2026",
            max_papers=500,
            batch_size=10,
        )
        assert cfg.keywords == "in-situ gel polymer electrolyte"
        assert cfg.journal_filter == ["Nature Energy", "Joule", "Electrochimica Acta"]
        assert cfg.year_from == 2020
        assert cfg.year_to == 2026

        with pytest.raises(ValidationError, match="year_from"):
            SearchQueryConfig(keywords="sulfide SSB", year_from=2026, year_to=2020)

        with pytest.raises(ValidationError):
            SearchQueryConfig(keywords="   ")

    def test_paper_record_infers_pi_and_normalizes_doi(self) -> None:
        paper = PaperRecord(
            paper_id="W123456789",
            title="Wide-Temperature Quasi-Solid Polymer Electrolyte",
            authors=["A. Researcher", "B. Coauthor", "C. Principal"],
            institutions="Tsinghua University; MIT",
            countries="CN, US",
            year="2025",
            doi="https://doi.org/10.1038/s41560-025-00001-x",
            citation_count="42",
        )
        assert paper.last_author_pi == "C. Principal"
        assert paper.institutions == ["Tsinghua University", "MIT"]
        assert paper.countries == ["CN", "US"]
        assert paper.year == 2025
        assert paper.doi == "10.1038/s41560-025-00001-x"
        assert paper.citation_count == 42

    def test_tier1_extraction_omits_not_reported_and_validates_score(self) -> None:
        ext = Tier1AbstractExtraction(
            paper_id="W123456789",
            electrolyte_or_tech_class="In-situ gel polymer electrolyte (QSE)",
            cathode_material="NCM811",
            anode_material="Not Reported",
            target_bottleneck="Sub-zero ionic conductivity and Li dendrite suppression",
            scale_signal="N/A",
            headline_claim="Retains 82% capacity at -40 °C",
            relevance_score="8.7",
        )
        assert ext.anode_material is None
        assert ext.scale_signal is None
        assert ext.relevance_score == 8.7
        reported = ext.reported_fields()
        assert "cathode_material" in reported
        assert "anode_material" not in reported
        assert "scale_signal" not in reported

        with pytest.raises(ValidationError):
            Tier1AbstractExtraction(paper_id="W1", relevance_score=11.5)
        with pytest.raises(ValidationError):
            Tier1AbstractExtraction(paper_id="W1", relevance_score=True)
        with pytest.raises(ValidationError):
            Tier1AbstractExtraction(paper_id="W1", relevance_score="high")

    def test_search_query_config_sort_normalization_and_validation(self) -> None:
        assert SearchQueryConfig(keywords="gel polymer").sort == "relevance"
        assert SearchQueryConfig(keywords="gel polymer", sort=None).sort == "relevance"
        assert SearchQueryConfig(keywords="gel polymer", sort="").sort == "relevance"
        assert SearchQueryConfig(keywords="gel polymer", sort="   ").sort == "relevance"
        assert SearchQueryConfig(keywords="gel polymer", sort="  DATE  ").sort == "date"
        assert SearchQueryConfig(keywords="gel polymer", sort="Citations").sort == "citations"
        assert SearchQueryConfig(keywords="gel polymer", sort="RELEVANCE").sort == "relevance"

        with pytest.raises(ValidationError, match="sort"):
            SearchQueryConfig(keywords="gel polymer", sort="author")
        with pytest.raises(ValidationError, match="sort"):
            SearchQueryConfig(keywords="gel polymer", sort=True)

    def test_sweep_checkpoint_json_roundtrip(self) -> None:
        paper = PaperRecord(paper_id="W100", title="Sulfide Argyrodite Interface")
        ext = Tier1AbstractExtraction(paper_id="W100", electrolyte_or_tech_class="Li6PS5Cl SSB", relevance_score=9.1)
        ckpt = SweepCheckpoint(
            query=SearchQueryConfig(keywords="argyrodite solid-state", sort="citations"),
            status=SweepStatus.QUOTA_PAUSED,
            next_cursor="IlsxNzAwMDAwMDAwMDAwLCAnVzEwMCddIg==",
            next_page=3,
            pagination_per_page=50,
            pagination_mode="page",
            has_more_results=True,
            pagination_exhausted_reason=None,
            source_api="openalex",
            total_available=1250,
            total_fetched=200,
            total_with_abstract=180,
            processed_paper_ids=["W100"],
            llm_requests_used=5,
            entries=[LiteratureScoutEntry(paper=paper, extraction=ext, shortlisted=True)],
        )
        raw_json = ckpt.model_dump_json()
        restored = SweepCheckpoint.model_validate_json(raw_json)
        assert restored == ckpt
        assert restored.query.sort == "citations"
        assert restored.status == SweepStatus.QUOTA_PAUSED
        assert restored.next_page == 3
        assert restored.pagination_per_page == 50
        assert restored.pagination_mode == "page"
        assert restored.has_more_results is True
        assert restored.pagination_exhausted_reason is None
        assert restored.source_api == "openalex"
        assert restored.total_available == 1250
        assert restored.entries[0].shortlisted is True

    def test_sweep_checkpoint_legacy_v1_json_compatibility_and_validation(self) -> None:
        legacy_v1_json = """
        {
          "checkpoint_version": "1.0",
          "query": {
            "keywords": "in-situ gel polymer electrolyte",
            "journal_filter": ["Nature Energy"],
            "year_from": 2020,
            "year_to": 2026,
            "max_papers": 200,
            "batch_size": 10,
            "max_llm_requests": null,
            "require_abstract": false
          },
          "status": "paused",
          "next_cursor": "LEGACY_CURSOR_TOKEN",
          "total_fetched": 1,
          "total_with_abstract": 1,
          "processed_paper_ids": ["W100"],
          "llm_requests_used": 1,
          "entries": [
            {
              "paper": {
                "paper_id": "W100",
                "title": "Legacy Checkpoint Paper",
                "authors": ["A. Author"],
                "abstract": "Detailed experimental study of a quasi-solid gel polymer electrolyte."
              },
              "extraction": {
                "paper_id": "W100",
                "electrolyte_or_tech_class": "QSE",
                "relevance_score": 8.5
              },
              "shortlisted": true
            }
          ],
          "last_error": null,
          "fallback_reasons": [],
          "updated_at": "2026-01-15T10:00:00+00:00"
        }
        """
        restored = SweepCheckpoint.model_validate_json(legacy_v1_json)
        assert restored.checkpoint_version == "1.0"
        assert restored.query.sort == "relevance"
        assert restored.next_cursor == "LEGACY_CURSOR_TOKEN"
        assert restored.next_page is None
        assert restored.pagination_per_page is None
        assert restored.pagination_mode is None
        assert restored.has_more_results is None
        assert restored.pagination_exhausted_reason is None
        assert restored.source_api == "openalex"
        assert restored.total_available == 0
        assert restored.entries[0].shortlisted is True

        # Validation bounds and enum constraints on new fields
        with pytest.raises(ValidationError):
            SweepCheckpoint(query=SearchQueryConfig(keywords="qse"), next_page=0)
        with pytest.raises(ValidationError):
            SweepCheckpoint(query=SearchQueryConfig(keywords="qse"), pagination_per_page=201)
        with pytest.raises(ValidationError):
            SweepCheckpoint(query=SearchQueryConfig(keywords="qse"), pagination_mode="offset")
        with pytest.raises(ValidationError):
            SweepCheckpoint(query=SearchQueryConfig(keywords="qse"), pagination_exhausted_reason="unknown")
        with pytest.raises(ValidationError):
            SweepCheckpoint(query=SearchQueryConfig(keywords="qse"), total_available=-1)

        # Valid exhausted reasons normalize cleanly
        for reason in ("exhausted", "KEYLESS_CAP_10000", "fallback_limit"):
            c = SweepCheckpoint(
                query=SearchQueryConfig(keywords="qse"),
                pagination_mode="PAGE",
                pagination_exhausted_reason=reason,
                has_more_results=False,
            )
            assert c.pagination_mode == "page"
            assert c.pagination_exhausted_reason == reason.lower()


# =============================================================================
# 3. Tab 2: Full-Text Experimental Metrics & Reality Audit Scorecard
# =============================================================================


class TestTab2Models:
    def test_extracted_experimental_metrics_coercion(self) -> None:
        metrics = ExtractedExperimentalMetrics(
            document_title="In-situ Poly(DOL) Gel Electrolyte for High-Voltage LMB",
            track="gel-polymer QSE",
            areal_loading_mAh_cm2="3.4 mAh/cm2",
            cathode_active_mass_loading_mg_cm2="18.2 mg/cm2",
            electrode_diameter_mm="12 mm",
            reported_np_ratio="Not Reported",
            li_foil_thickness_um="50 µm",
            electrolyte_volume_uL="35 uL",
            liquid_plasticizer_wt_pct="18.5 wt%",
            stack_pressure_MPa="N/A",
            electrolyte_separator_thickness_um="28 um",
            operating_temp_C="25 °C",
            cold_test_temp_C="-40 °C",
            cell_format="Single-layer 150 mAh pouch cell",
            cycle_life_count="400 cycles",
            capacity_retention_pct="84.2%",
            evidence_quotes=[
                VerbatimEvidence(
                    field_name="areal_loading_mAh_cm2",
                    quote="The NCM811 cathode areal loading was controlled at 3.4 mAh cm-2.",
                    page_number="4",
                    section="Experimental",
                )
            ],
        )
        assert metrics.track == TechTrack.QSE_LMB
        assert metrics.areal_loading_mAh_cm2 == 3.4
        assert metrics.reported_np_ratio is None
        assert metrics.li_foil_thickness_um == 50.0
        assert metrics.liquid_plasticizer_wt_pct == 18.5
        assert metrics.stack_pressure_MPa is None
        assert metrics.cold_test_temp_C == -40.0
        assert metrics.cell_format == CellFormat.SINGLE_LAYER_POUCH
        assert metrics.cycle_life_count == 400
        assert metrics.evidence_quotes[0].page_number == 4

    def test_cell_format_and_track_coercion_variants(self) -> None:
        assert CellFormat.coerce("CR2032 coin cell") == CellFormat.COIN_FULL_CELL
        assert CellFormat.coerce("Li||Li symmetric cell") == CellFormat.SYMMETRIC_OR_HALF_CELL
        assert CellFormat.coerce("2.5 Ah multi-layer pouch") == CellFormat.MULTI_LAYER_POUCH
        assert CellFormat.coerce("1.5 Ah pouch cell") == CellFormat.MULTI_LAYER_POUCH
        assert CellFormat.coerce("150 mAh pouch cell") == CellFormat.SINGLE_LAYER_POUCH
        assert CellFormat.coerce("18650 cylindrical") == CellFormat.CYLINDRICAL_PRISMATIC
        assert CellFormat.coerce("Not stated") == CellFormat.UNKNOWN

        assert TechTrack.coerce("sulfide all-solid-state") == TechTrack.SSB
        assert TechTrack.coerce("conventional liquid carbonate") == TechTrack.CONVENTIONAL_LI
        with pytest.raises(ValidationError):
            ExtractedExperimentalMetrics(document_title="Bad Track", track="aqueous_zinc")

    def test_extracted_metrics_physical_bounds_validation(self) -> None:
        with pytest.raises(ValidationError):
            ExtractedExperimentalMetrics(document_title="Negative Loading", areal_loading_mAh_cm2=-1.5)
        with pytest.raises(ValidationError):
            ExtractedExperimentalMetrics(document_title="Bad Plasticizer", liquid_plasticizer_wt_pct=120.0)
        with pytest.raises(ValidationError):
            ExtractedExperimentalMetrics(document_title="Zero Diameter", electrode_diameter_mm=0.0)
        with pytest.raises(ValidationError):
            ExtractedExperimentalMetrics(document_title="Zero Density", electrolyte_density_g_mL=0.0)

    def test_b08_anode_free_coerces_none_and_null_tokens_to_false(self) -> None:
        for null_val in (None, "", "null", "None", "N/A", "Not Reported", "unknown", "false", "no", "0"):
            m = ExtractedExperimentalMetrics(document_title="Null Anode Free", anode_free=null_val)
            assert m.anode_free is False, f"Expected False for anode_free={null_val!r}"

        for truthy_val in (True, "true", "True", "yes", "1", "anode-free", "zero-excess"):
            m = ExtractedExperimentalMetrics(document_title="Anode Free", anode_free=truthy_val)
            assert m.anode_free is True, f"Expected True for anode_free={truthy_val!r}"

    def test_benchmark_profile_defaults_and_ordering_validation(self) -> None:
        profile = BenchmarkThresholdProfile(track=TechTrack.SSB)
        assert profile.areal_loading_practical_min == 3.0
        assert profile.stack_pressure_practical_max_MPa == 2.0
        assert profile.stack_pressure_borderline_max_MPa == 10.0

        with pytest.raises(ValidationError, match="areal_loading_practical_min"):
            BenchmarkThresholdProfile(areal_loading_practical_min=1.5, areal_loading_borderline_min=2.0)
        with pytest.raises(ValidationError, match="stack_pressure_practical_max_MPa"):
            BenchmarkThresholdProfile(stack_pressure_practical_max_MPa=12.0, stack_pressure_borderline_max_MPa=10.0)

    def test_reality_audit_report_roundtrip(self) -> None:
        derived_np = DerivedCalculation(
            metric_key="np_ratio",
            value=3.03,
            unit="ratio",
            formula_display="N/P = (50 µm × 0.206 mAh/cm²) / 3.4 mAh/cm² = 3.03",
            inputs_used={"li_foil_thickness_um": 50.0, "areal_loading_mAh_cm2": 3.4},
        )
        item = MetricAuditItem(
            metric_key="np_ratio",
            metric_label="N/P Ratio",
            status=AuditStatus.BORDERLINE,
            provenance=ValueProvenance.DERIVED_FIRST_PRINCIPLES,
            value_numeric=3.03,
            value_display="3.03 (Derived)",
            target_benchmark="≤ 2.5",
            cited_source="Battery500; Liu et al. (Nat. Energy 2019)",
            derived_calculation=derived_np,
        )
        report = RealityAuditReport(
            audit_id="audit_001",
            document_title="Sample QSE Manuscript",
            track=TechTrack.QSE_LMB,
            metrics=ExtractedExperimentalMetrics(document_title="Sample QSE Manuscript", areal_loading_mAh_cm2=3.4),
            derived_calculations=[derived_np],
            scorecard=[item],
            overall_readiness_score=74.5,
            borderline_count=1,
            key_omissions=["E/C ratio omitted"],
        )
        restored = RealityAuditReport.model_validate_json(report.model_dump_json())
        assert restored == report
        assert restored.scorecard[0].provenance == ValueProvenance.DERIVED_FIRST_PRINCIPLES


# =============================================================================
# 4. Tab 3: Patent Landscape & Claim 1 Models
# =============================================================================


class TestTab3Models:
    def test_patent_record_coercion_and_jurisdiction_inference(self) -> None:
        rec = PatentRecord(
            publication_number="CN116543210A",
            title="In-situ polymerized gel electrolyte for lithium metal battery",
            filing_year="2023",
            publication_year="2024",
            simple_family_size="4",
            raw_assignees="Contemporary Amperex Technology Co Ltd; CATL",
            inventors="Zhang Wei; Li Ming",
            ipc_codes="H01M 10/0565; H01M 10/052",
            cpc_codes="H01M 10/0565, H01M 2300/0085",
            npl_citations_count="7",
        )
        assert rec.jurisdiction == "CN"
        assert rec.simple_family_id == "CN116543210A"
        assert rec.simple_family_size == 4
        assert rec.raw_assignees == ["Contemporary Amperex Technology Co Ltd", "CATL"]
        assert rec.ipc_codes == ["H01M 10/0565", "H01M 10/052"]
        assert rec.npl_citations_count == 7

    def test_claim1_review_card_and_landscape_summary(self) -> None:
        claim = Claim1ReviewCard(
            patent_number="US20240123456A1",
            assignee="Toyota Motor Corp",
            raw_claim_text="1. A solid-state battery comprising a sulfide electrolyte layer of thickness 10 to 50 um...",
            core_composition_bounds=["Li-P-S-Cl argyrodite sulfide"],
            numerical_ranges_claimed=["Thickness: 10–50 µm"],
            whitespace_opportunities=["Halide-coated cathode interface outside sulfide-only claim"],
            risk_level="HIGH",
        )
        assert claim.risk_level == "high"

        with pytest.raises(ValidationError, match="risk_level"):
            Claim1ReviewCard(raw_claim_text="1. A battery...", risk_level="extreme")

        summary = PatentLandscapeSummary(
            total_raw_records=12,
            unique_family_count=5,
            families=[
                PatentFamilySummary(
                    family_id="FAM-001",
                    representative_pub_number="US20240123456A1",
                    title="Low-pressure sulfide electrolyte",
                    earliest_year=2023,
                    family_size=4,
                    jurisdictions=["US", "JP", "CN", "EP"],
                    normalized_assignee="Toyota Motor Corp",
                    assignee_category=AssigneeCategory.AUTO_OEM,
                    cpc_subclasses=["H01M 10/0562"],
                )
            ],
            families_by_year={2023: 3, 2024: 2},
            assignee_category_counts={AssigneeCategory.AUTO_OEM.value: 2, AssigneeCategory.CELL_MAKER.value: 3},
            whitespace_matrix={"Toyota Motor Corp": {"H01M 10/0562": 4}},
            paper_patent_crossovers=[
                PaperToPatentMatch(
                    paper_id="W100",
                    paper_title="Low-Pressure Sulfide SSB",
                    matched_pi_or_institution="J. Janek",
                    patent_family_id="FAM-001",
                    patent_pub_number="US20240123456A1",
                    patent_assignee="Toyota Motor Corp",
                    match_type="inventor_pi",
                    fuzzy_score=91.5,
                )
            ],
            claim_reviews=[claim],
        )
        restored = PatentLandscapeSummary.model_validate_json(summary.model_dump_json())
        assert restored == summary


# =============================================================================
# 5. Tab 4: Scenario Matching, Validation Roadmap & Brief Payload
# =============================================================================


class TestTab4Models:
    def test_scenario_match_and_roadmap_validation(self) -> None:
        match = ScenarioMatchScore(
            scenario=ApplicationScenario.SUBZERO_EXTREME_COLD,
            scenario_label="Sub-Zero Extreme Cold",
            fit_score=88.0,
            fit_level="Strong",
            strengths=["Demonstrated -40 °C operation"],
            blockers=["E/C ratio not yet validated in Ah pouch"],
        )
        assert match.fit_level == "strong"

        with pytest.raises(ValidationError):
            ScenarioMatchScore(
                scenario=ApplicationScenario.LONG_LIFE_ESS,
                scenario_label="ESS",
                fit_score=105.0,
            )

        g1 = ValidationGate(
            gate_id="G1-1",
            stage_number=1,
            stage_name="Stage 1: Material & Coin Screening",
            test_objective="Verify ionic conductivity and plasticizer retention",
            target_metric="Liquid plasticizer ≤ 20 wt%",
            go_criterion="≥ 1.0 mS/cm at 25 °C with ≤ 20 wt% plasticizer",
            no_go_trigger="< 0.5 mS/cm or thermal leakage at 85 °C",
            linked_gap_or_omission="Plasticizer fraction omitted in Tab 2",
            estimated_duration_weeks="3",
        )
        g2 = ValidationGate(
            gate_id="G2-1",
            stage_number=2,
            stage_name="Stage 2: Single-Layer Practical Pouch",
            test_objective="Validate lean electrolyte & high areal loading",
            target_metric="≥ 3.5 mAh/cm², E/C ≤ 3.0 g/Ah, N/P ≤ 2.5",
            go_criterion="≥ 80% retention over 300 cycles at 0.5C",
            no_go_trigger="Rapid impedance growth before 150 cycles",
            estimated_duration_weeks=6,
        )
        roadmap = ValidationRoadmap(
            technology_name="In-situ Gel-Polymer QSE",
            track="QSE",
            stage_1_gates=[g1],
            stage_2_gates=[g2],
        )
        assert [g.gate_id for g in roadmap.all_gates()] == ["G1-1", "G2-1"]
        assert g1.estimated_duration_weeks == 3

        with pytest.raises(ValidationError):
            ValidationGate(
                gate_id="G4-1",
                stage_number=4,
                stage_name="Invalid Stage",
                test_objective="x",
                target_metric="x",
                go_criterion="x",
                no_go_trigger="x",
            )

    def test_scouting_brief_payload_full_roundtrip(self) -> None:
        brief = ScoutingBriefPayload(
            brief_title="QSE Frontier Scouting Brief",
            technology_topic="In-situ Gel-Polymer Electrolytes (H01M 10/0565)",
            track="quasi-solid",
            language="zh-CN",
            executive_summary="Promising sub-zero and safety profile; pouch lean-electrolyte validation required.",
            shortlisted_papers=[
                LiteratureScoutEntry(
                    paper=PaperRecord(paper_id="W1", title="In-situ QSE for -40 °C Li-Metal"),
                    extraction=Tier1AbstractExtraction(paper_id="W1", relevance_score=9.2),
                    shortlisted=True,
                )
            ],
            scenario_matches=[
                ScenarioMatchScore(
                    scenario=ApplicationScenario.HIGH_SAFETY_SEMI_SOLID,
                    scenario_label="High-Safety Semi-Solid",
                    fit_score=86.0,
                    fit_level="strong",
                )
            ],
        )
        assert brief.language == "zh"
        assert brief.track == TechTrack.QSE_LMB

        serialized = brief.model_dump_json()
        restored = ScoutingBriefPayload.model_validate_json(serialized)
        assert restored == brief

        for raw_lang, expected in (
            (None, "en"),
            ("en", "en"),
            ("en-US", "en"),
            ("zh", "zh"),
            ("zh-CN", "zh"),
            ("zh_cn", "zh"),
            ("zh-Hans", "zh"),
            ("zh-HK", "zh-HK"),
            ("zh-hk", "zh-HK"),
            ("zh_hk", "zh-HK"),
            ("zh-Hant", "zh-HK"),
            ("zh-Hant-HK", "zh-HK"),
        ):
            payload_lang = ScoutingBriefPayload(
                brief_title="Trilingual Brief",
                technology_topic="QSE",
                language=raw_lang,
            )
            assert payload_lang.language == expected
            roundtripped = ScoutingBriefPayload.model_validate_json(payload_lang.model_dump_json())
            assert roundtripped.language == expected

        with pytest.raises(ValidationError, match="Unsupported language.*'en', 'zh', or 'zh-HK'"):
            ScoutingBriefPayload(
                brief_title="Invalid Lang",
                technology_topic="SSB",
                language="fr",
            )


# =============================================================================
# 6. Localization Parity & UI Style Smoke Checks
# =============================================================================


class TestScaffoldSanity:
    def test_localization_trilingual_parity_and_lookup(self) -> None:
        assert SUPPORTED_LANGUAGES == ("en", "zh", "zh-HK")
        assert LANGUAGE_LABELS == {
            "en": "English",
            "zh": "简体中文",
            "zh-HK": "繁體中文（香港）",
        }
        assert missing_keys() == {}
        assert "Li-Scout" in get_text("app_title", "en")
        assert "锂电前沿技术探索与可行性平台" in get_text("app_title", "zh")
        assert "鋰電前沿技術探索與可行性平台" in get_text("app_title", "zh-HK")
        assert get_text("sidebar_language", "en") == "Language / 语言 / 語言"
        assert get_text("sidebar_language", "zh") == "语言 / Language"
        assert get_text("sidebar_language", "zh-HK") == "語言 / Language"
        # All three languages share identical key sets
        assert set(TRANSLATIONS["en"].keys()) == set(TRANSLATIONS["zh"].keys())
        assert set(TRANSLATIONS["en"].keys()) == set(TRANSLATIONS["zh-HK"].keys())
        # Unknown language falls back to English; unknown key returns key itself
        assert get_text("app_name", "de") == "Li-Scout"
        assert get_text("app_name", "zh-HK") == "Li-Scout"
        assert get_text("nonexistent_key_xyz", "zh") == "nonexistent_key_xyz"
        assert get_text("nonexistent_key_xyz", "zh-HK") == "nonexistent_key_xyz"

    def test_styles_css_and_badge_escaping(self) -> None:
        assert 'ul[data-testid="stSelectboxVirtualDropdown"]' in CUSTOM_CSS
        assert "[data-theme=\"dark\"]" not in CUSTOM_CSS
        assert ".badge-derived" not in CUSTOM_CSS
        assert "opacity: 1 !important" not in CUSTOM_CSS
        assert 'div[data-baseweb="popover"]' not in CUSTOM_CSS
        assert "overflow-wrap: anywhere" not in CUSTOM_CSS
        assert escape_badge_text("Derived [First-Principles]") == r"Derived \[First-Principles\]"
