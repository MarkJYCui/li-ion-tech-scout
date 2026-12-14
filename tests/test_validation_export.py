"""
TDD test suite for Li-Scout Tab 4 Backend:
- validation/scenario_planner.py (Application Scenario Matcher & 3-Stage Go/No-Go Validation Roadmap)
- export_engine.py (Pure-Python stdlib .docx, .xlsx, .html Executive Scouting Brief & audit exports)
"""

from __future__ import annotations

import csv
import io
import math
import xml.etree.ElementTree as ET
import zipfile
from typing import Dict, List

import pytest

from models import (
    ApplicationScenario,
    AssigneeCategory,
    CellFormat,
    Claim1ReviewCard,
    ExtractedExperimentalMetrics,
    LiteratureScoutEntry,
    PaperRecord,
    PaperToPatentMatch,
    PatentFamilySummary,
    PatentLandscapeSummary,
    RealityAuditReport,
    ScenarioMatchScore,
    ScoutingBriefPayload,
    TechTrack,
    Tier1AbstractExtraction,
    ValidationRoadmap,
    VerbatimEvidence,
)
from scouting.reality_audit import audit_manuscript


# =============================================================================
# Shared Fixtures & Sample Domain Builders
# =============================================================================


def _make_sample_papers() -> List[LiteratureScoutEntry]:
    p1 = PaperRecord(
        paper_id="W1001",
        title="In-situ fluorinated gel-polymer electrolyte for high-energy 4.5 V Li-metal pouch cells",
        authors=["Ming Zhang", "Wei Chen", "Prof. Lin Wang"],
        last_author_pi="Prof. Lin Wang",
        institutions=["Tsinghua University", "National Energy Battery Lab"],
        countries=["CN"],
        year=2025,
        venue="Nature Energy",
        doi="10.1038/s41560-025-01001-x",
        abstract="An in-situ polymerized quasi-solid gel electrolyte enables 4.2 mAh/cm2 NMC811||Li pouch cells.",
        citation_count=48,
        open_access_pdf_url="https://example.org/qse-pouch.pdf",
        shortlisted=True,
    )
    e1 = Tier1AbstractExtraction(
        paper_id="W1001",
        electrolyte_or_tech_class="In-situ fluorinated gel-polymer QSE",
        cathode_material="NMC811",
        anode_material="Li metal (40 µm)",
        target_bottleneck="Lean-electrolyte pouch cycling and thermal runaway suppression",
        scale_signal="Multi-layer 1.5 Ah pouch cell",
        headline_claim="91% retention over 300 cycles at 4.2 mAh/cm2 and E/C = 2.4 g/Ah",
        relevance_score=9.4,
    )
    p2 = PaperRecord(
        paper_id="W1002",
        title="Anti-freezing weakly solvating gel electrolyte operating down to -40 °C",
        authors=["Jia Li", "Prof. Elena Rossi"],
        last_author_pi="Prof. Elena Rossi",
        institutions=["ETH Zurich"],
        countries=["CH"],
        year=2024,
        venue="Joule",
        doi="10.1016/j.joule.2024.08.002",
        abstract="Anti-freezing polymer gel achieves 2.1 mS/cm and stable cycling at -40 °C.",
        citation_count=31,
        open_access_pdf_url="https://example.org/cold-qse.pdf",
        shortlisted=True,
    )
    e2 = Tier1AbstractExtraction(
        paper_id="W1002",
        electrolyte_or_tech_class="Anti-freezing sub-zero gel-polymer QSE",
        cathode_material="LFP / NMC622",
        anode_material="Graphite / Li metal",
        target_bottleneck="Sub-zero desolvation kinetics and ionic transport",
        scale_signal="Single-layer pouch cell",
        headline_claim="82% room-temperature capacity retained at -40 °C",
        relevance_score=8.8,
    )
    return [
        LiteratureScoutEntry(paper=p1, extraction=e1, shortlisted=True),
        LiteratureScoutEntry(paper=p2, extraction=e2, shortlisted=True),
    ]


def _make_practical_qse_audit() -> RealityAuditReport:
    metrics = ExtractedExperimentalMetrics(
        paper_id="W1001",
        document_title="In-situ fluorinated gel-polymer electrolyte for 1.5 Ah Li-metal pouch cells",
        track=TechTrack.QSE_LMB,
        electrolyte_system="In-situ fluorinated PEGDA/FEC quasi-solid gel-polymer electrolyte",
        cathode_material="NMC811",
        anode_material="Li metal foil",
        areal_loading_mAh_cm2=4.2,
        li_foil_thickness_um=40.0,
        reported_ec_ratio_g_Ah=2.4,
        liquid_plasticizer_wt_pct=15.0,
        electrolyte_separator_thickness_um=28.0,
        operating_temp_C=25.0,
        cell_format=CellFormat.MULTI_LAYER_POUCH,
        cell_capacity_mAh=1500.0,
        cycle_life_count=350,
        capacity_retention_pct=91.0,
        coulombic_efficiency_pct=99.6,
        ionic_conductivity_mS_cm=1.8,
        evidence_quotes=[
            VerbatimEvidence(
                field_name="areal_loading_mAh_cm2",
                quote="The NMC811 cathode areal loading was controlled at 4.2 mAh cm-2.",
                page_number=3,
                section="Experimental",
            ),
            VerbatimEvidence(
                field_name="liquid_plasticizer_wt_pct",
                quote="Liquid plasticizer fraction was limited to 15 wt% after in-situ curing.",
                page_number=4,
                section="Results",
            ),
        ],
    )
    return audit_manuscript(metrics)


def _make_lab_gap_qse_audit() -> RealityAuditReport:
    """QSE paper with multiple confirmed lab gaps and omitted metrics (derived N/P & E/C)."""
    metrics = ExtractedExperimentalMetrics(
        paper_id="W2001",
        document_title="High-plasticizer gel polymer electrolyte tested in flooded coin cells",
        track=TechTrack.QSE_LMB,
        electrolyte_system="PVDF-HFP carbonate gel polymer electrolyte",
        cathode_material="NMC811",
        anode_material="Li metal foil",
        areal_loading_mAh_cm2=1.4,
        li_foil_thickness_um=250.0,  # Derived N/P = 250*0.206/1.4 = 36.8 (LAB_GAP)
        electrolyte_volume_uL=80.0,
        electrode_diameter_mm=12.0,  # Derived E/C >> 5 g/Ah (LAB_GAP)
        liquid_plasticizer_wt_pct=58.0,  # LAB_GAP (> 40 wt%)
        electrolyte_separator_thickness_um=None,  # OMITTED
        operating_temp_C=60.0,  # LAB_GAP (elevated-temp-only)
        cell_format=CellFormat.COIN_FULL_CELL,  # LAB_GAP
        cycle_life_count=120,
        capacity_retention_pct=84.0,
        coulombic_efficiency_pct=97.8,
        evidence_quotes=[
            VerbatimEvidence(
                field_name="areal_loading_mAh_cm2",
                quote="Cathode active loading corresponded to 1.4 mAh cm-2 in CR2032 coin cells.",
                page_number=7,
                section="Methods",
            )
        ],
    )
    return audit_manuscript(metrics)


def _make_cold_qse_audit() -> RealityAuditReport:
    metrics = ExtractedExperimentalMetrics(
        paper_id="W1002",
        document_title="Anti-freezing weakly solvating gel electrolyte down to -40 °C",
        track=TechTrack.QSE_LMB,
        electrolyte_system="Fluorinated anti-freezing PAA/ether gel-polymer electrolyte",
        cathode_material="NMC622",
        anode_material="Li metal",
        areal_loading_mAh_cm2=3.1,
        reported_np_ratio=2.2,
        reported_ec_ratio_g_Ah=2.8,
        liquid_plasticizer_wt_pct=18.0,
        electrolyte_separator_thickness_um=35.0,
        operating_temp_C=25.0,
        cold_test_temp_C=-40.0,
        cell_format=CellFormat.SINGLE_LAYER_POUCH,
        cell_capacity_mAh=180.0,
        cycle_life_count=400,
        capacity_retention_pct=88.0,
        coulombic_efficiency_pct=99.5,
        ionic_conductivity_mS_cm=2.1,
    )
    return audit_manuscript(metrics)


def _make_high_pressure_ssb_audit() -> RealityAuditReport:
    metrics = ExtractedExperimentalMetrics(
        paper_id="W3001",
        document_title="Argyrodite sulfide all-solid-state cell cycled at 50 MPa and 60 °C",
        track=TechTrack.SSB,
        electrolyte_system="Li6PS5Cl sulfide solid electrolyte",
        cathode_material="NMC811",
        anode_material="Li-In alloy",
        areal_loading_mAh_cm2=2.2,  # BORDERLINE
        reported_np_ratio=None,  # OMITTED
        stack_pressure_MPa=50.0,  # LAB_GAP (> 10 MPa)
        electrolyte_separator_thickness_um=160.0,  # LAB_GAP (> 100 um)
        operating_temp_C=60.0,  # LAB_GAP (>= 55 C)
        cell_format=CellFormat.COIN_FULL_CELL,  # LAB_GAP
        ionic_conductivity_mS_cm=3.2,
    )
    return audit_manuscript(metrics)


def _make_long_life_ess_audit() -> RealityAuditReport:
    metrics = ExtractedExperimentalMetrics(
        paper_id="W4001",
        document_title="Ultra-long-life LFP/graphite prismatic cell with flame-retardant electrolyte",
        track=TechTrack.CONVENTIONAL_LI,
        electrolyte_system="Non-flammable phosphate-carbonate hybrid liquid electrolyte",
        cathode_material="LFP (LiFePO4)",
        anode_material="Graphite",
        areal_loading_mAh_cm2=3.8,
        reported_ec_ratio_g_Ah=2.1,
        operating_temp_C=25.0,
        cell_format=CellFormat.CYLINDRICAL_PRISMATIC,
        cell_capacity_mAh=5000.0,
        cycle_life_count=2500,
        capacity_retention_pct=90.5,
        coulombic_efficiency_pct=99.92,
        ionic_conductivity_mS_cm=8.5,
    )
    return audit_manuscript(metrics)


def _make_sample_patent_summary(*, high_risk_claim: bool = True) -> PatentLandscapeSummary:
    fam1 = PatentFamilySummary(
        family_id="FAM:CN118000001A",
        representative_pub_number="US20240123456A1",
        title="In-situ polymerized fluorinated gel electrolyte & lithium metal pouch cell",
        earliest_year=2023,
        family_size=5,
        jurisdictions=["CN", "US", "EP", "JP", "WO"],
        normalized_assignee="CATL",
        assignee_category=AssigneeCategory.CELL_MAKER,
        cpc_subclasses=["H01M 10/0565", "H01M 10/052"],
        member_pub_numbers=["CN118000001A", "US20240123456A1", "EP4300001A1"],
        inventors=["Lin Wang", "Ming Zhang"],
        patent_url="https://patents.google.com/patent/US20240123456A1/en",
    )
    fam2 = PatentFamilySummary(
        family_id="FAM:WO2024055555A1",
        representative_pub_number="WO2024055555A1",
        title="Semi-solid polymer electrolyte membrane with ceramic filler",
        earliest_year=2024,
        family_size=3,
        jurisdictions=["WO", "US", "KR"],
        normalized_assignee="Tsinghua University",
        assignee_category=AssigneeCategory.UNIVERSITY_INSTITUTE,
        cpc_subclasses=["H01M 10/0565", "H01M 10/0567"],
        member_pub_numbers=["WO2024055555A1", "US20240999999A1"],
        inventors=["Lin Wang", "Wei Chen"],
        patent_url="https://patents.google.com/patent/WO2024055555A1/en",
    )
    crossover = PaperToPatentMatch(
        paper_id="W1001",
        paper_title="In-situ fluorinated gel-polymer electrolyte for high-energy 4.5 V Li-metal pouch cells",
        matched_pi_or_institution="Prof. Lin Wang",
        patent_family_id="FAM:WO2024055555A1",
        patent_pub_number="WO2024055555A1",
        patent_assignee="Tsinghua University",
        match_type="inventor_pi",
        fuzzy_score=96.5,
    )
    claim_card = Claim1ReviewCard(
        patent_number="US20240123456A1",
        assignee="CATL",
        raw_claim_text=(
            "1. A quasi-solid gel polymer electrolyte comprising 5 to 25 wt% fluorinated acrylate "
            "monomer, 1.0 to 2.0 M LiFSI salt, and 10 to 30 wt% FEC plasticizer, achieving > 2.0 mS/cm."
        ),
        core_composition_bounds=[
            "fluorinated acrylate monomer (5-25 wt%)",
            "LiFSI salt (1.0-2.0 M)",
            "FEC plasticizer (10-30 wt%)",
        ],
        numerical_ranges_claimed=["5 to 25 wt%", "1.0 to 2.0 M", "10 to 30 wt%"],
        process_or_structural_limitations=["in-situ thermal curing at 60-80 °C"],
        whitespace_opportunities=["Non-acrylate crosslinkers or dual-salt LiTFSI/LiDFOB formulations"],
        unverified_performance_claims=["Ionic conductivity > 2.0 mS/cm at 25 °C without pouch cycle proof"],
        design_around_notes="Substitute fluorinated acrylate with ether-urethane oligomer outside 5-25 wt% window.",
        risk_level="high" if high_risk_claim else "low",
    )
    return PatentLandscapeSummary(
        total_raw_records=8,
        unique_family_count=2,
        families=[fam1, fam2],
        families_by_year={2023: 1, 2024: 1},
        assignee_category_counts={
            AssigneeCategory.CELL_MAKER.value: 1,
            AssigneeCategory.UNIVERSITY_INSTITUTE.value: 1,
        },
        whitespace_matrix={
            "CATL": {"H01M 10/0565": 1, "H01M 10/052": 1, "H01M 10/0567": 0},
            "Tsinghua University": {"H01M 10/0565": 1, "H01M 10/052": 0, "H01M 10/0567": 1},
        },
        paper_patent_crossovers=[crossover],
        claim_reviews=[claim_card],
    )


def _extract_docx_text(docx_bytes: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
        assert zf.testzip() is None
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    return "\n".join(el.text or "" for el in root.findall(".//w:t", ns))


def _parse_xlsx_sheets(xlsx_bytes: bytes) -> Dict[str, List[List[str]]]:
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as zf:
        assert zf.testzip() is None
        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
        ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        sheet_els = wb_root.findall(".//s:sheets/s:sheet", ns)
        sheets: Dict[str, List[List[str]]] = {}
        for idx, el in enumerate(sheet_els, start=1):
            name = el.attrib["name"]
            sheet_root = ET.fromstring(zf.read(f"xl/worksheets/sheet{idx}.xml"))
            rows: List[List[str]] = []
            for row_el in sheet_root.findall(".//s:sheetData/s:row", ns):
                row_vals: List[str] = []
                for cell_el in row_el.findall("s:c", ns):
                    t_el = cell_el.find(".//s:is/s:t", ns)
                    v_el = cell_el.find("s:v", ns)
                    if t_el is not None:
                        row_vals.append(t_el.text or "")
                    elif v_el is not None:
                        row_vals.append(v_el.text or "")
                    else:
                        row_vals.append("")
                rows.append(row_vals)
            sheets[name] = rows
    return sheets


# =============================================================================
# 1. Application Scenario Matcher Tests
# =============================================================================


class TestApplicationScenarioMatcher:
    def test_returns_all_four_scenarios_sorted_descending(self) -> None:
        from validation.scenario_planner import match_application_scenarios

        matches = match_application_scenarios(
            track=TechTrack.QSE_LMB,
            reality_audits=[_make_practical_qse_audit()],
            shortlisted_papers=_make_sample_papers(),
            patent_summary=_make_sample_patent_summary(high_risk_claim=False),
        )
        assert len(matches) == 4
        assert all(isinstance(m, ScenarioMatchScore) for m in matches)
        assert {m.scenario for m in matches} == set(ApplicationScenario)
        scores = [m.fit_score for m in matches]
        assert scores == sorted(scores, reverse=True)
        for m in matches:
            assert 0.0 <= m.fit_score <= 100.0
            assert m.fit_level in ("strong", "moderate", "weak", "not_recommended")
            assert m.recommended_next_action

    def test_practical_qse_pouch_scores_strong_for_ev_and_high_safety(self) -> None:
        from validation.scenario_planner import match_application_scenarios

        matches = match_application_scenarios(
            track=TechTrack.QSE_LMB,
            reality_audits=[_make_practical_qse_audit()],
        )
        by_scenario = {m.scenario: m for m in matches}
        ev = by_scenario[ApplicationScenario.HIGH_ENERGY_EV_EVTOL]
        safety = by_scenario[ApplicationScenario.HIGH_SAFETY_SEMI_SOLID]

        assert ev.fit_score >= 75.0
        assert ev.fit_level == "strong"
        assert len(ev.strengths) >= 2
        assert safety.fit_score >= 75.0
        assert safety.fit_level == "strong"

    def test_cold_qse_ranks_subzero_strong_while_elevated_temp_ssb_penalized(self) -> None:
        from validation.scenario_planner import match_application_scenarios

        cold_matches = match_application_scenarios(
            track=TechTrack.QSE_LMB,
            reality_audits=[_make_cold_qse_audit()],
            shortlisted_papers=_make_sample_papers(),
        )
        cold_by = {m.scenario: m for m in cold_matches}
        assert cold_by[ApplicationScenario.SUBZERO_EXTREME_COLD].fit_score >= 75.0
        assert cold_by[ApplicationScenario.SUBZERO_EXTREME_COLD].fit_level == "strong"

        hot_ssb_matches = match_application_scenarios(
            track=TechTrack.SSB,
            reality_audits=[_make_high_pressure_ssb_audit()],
        )
        hot_by = {m.scenario: m for m in hot_ssb_matches}
        subzero_hot = hot_by[ApplicationScenario.SUBZERO_EXTREME_COLD]
        ess_hot = hot_by[ApplicationScenario.LONG_LIFE_ESS]
        assert subzero_hot.fit_score < 45.0
        assert any("temp" in b.lower() or "60" in b for b in subzero_hot.blockers)
        assert ess_hot.fit_score < 50.0
        assert any("pressure" in b.lower() or "50" in b for b in ess_hot.blockers)

    def test_high_plasticizer_coin_qse_penalized_on_safety_and_ev(self) -> None:
        from validation.scenario_planner import match_application_scenarios

        matches = match_application_scenarios(
            track=TechTrack.QSE_LMB,
            reality_audits=[_make_lab_gap_qse_audit()],
        )
        by_scenario = {m.scenario: m for m in matches}
        assert by_scenario[ApplicationScenario.HIGH_SAFETY_SEMI_SOLID].fit_score < 55.0
        assert any(
            "plasticizer" in b.lower() or "58" in b
            for b in by_scenario[ApplicationScenario.HIGH_SAFETY_SEMI_SOLID].blockers
        )
        assert by_scenario[ApplicationScenario.HIGH_ENERGY_EV_EVTOL].fit_score < 50.0

    def test_long_life_lfp_prismatic_scores_strong_for_ess(self) -> None:
        from validation.scenario_planner import match_application_scenarios

        matches = match_application_scenarios(
            track=TechTrack.CONVENTIONAL_LI,
            reality_audits=[_make_long_life_ess_audit()],
        )
        by_scenario = {m.scenario: m for m in matches}
        ess = by_scenario[ApplicationScenario.LONG_LIFE_ESS]
        assert ess.fit_score >= 75.0
        assert ess.fit_level == "strong"
        assert matches[0].scenario == ApplicationScenario.LONG_LIFE_ESS

    def test_patent_high_risk_claim_adds_ip_blocker_and_standalone_bilingual_works(self) -> None:
        from validation.scenario_planner import match_application_scenarios

        matches_ip = match_application_scenarios(
            track=TechTrack.QSE_LMB,
            reality_audits=[_make_practical_qse_audit()],
            patent_summary=_make_sample_patent_summary(high_risk_claim=True),
        )
        assert any(
            any("ip" in b.lower() or "claim" in b.lower() or "us20240123456a1" in b.lower() for b in m.blockers)
            for m in matches_ip
        )

        # Standalone with no audits/papers/patents + Chinese labels
        standalone_zh = match_application_scenarios(
            track=TechTrack.QSE_LMB,
            technology_topic="准固态原位凝胶聚合物电解质",
            lang="zh",
        )
        assert len(standalone_zh) == 4
        assert any("高能量密度" in m.scenario_label or "长寿命 ESS" in m.scenario_label for m in standalone_zh)


# =============================================================================
# 2. 3-Stage Go/No-Go Validation Gate Generator Tests
# =============================================================================


class TestValidationRoadmapBuilder:
    def test_auto_populates_three_stages_from_qse_audit_gaps_and_patent_risks(self) -> None:
        from validation.scenario_planner import build_validation_roadmap

        roadmap = build_validation_roadmap(
            technology_name="PVDF-HFP Gel-Polymer Electrolyte",
            track=TechTrack.QSE_LMB,
            reality_audits=[_make_lab_gap_qse_audit()],
            patent_summary=_make_sample_patent_summary(high_risk_claim=True),
        )
        assert isinstance(roadmap, ValidationRoadmap)
        assert len(roadmap.stage_1_gates) >= 2
        assert len(roadmap.stage_2_gates) >= 2
        assert len(roadmap.stage_3_gates) >= 1

        all_gates = roadmap.all_gates()
        assert [g.stage_number for g in roadmap.stage_1_gates] == [1] * len(roadmap.stage_1_gates)
        assert [g.stage_number for g in roadmap.stage_2_gates] == [2] * len(roadmap.stage_2_gates)
        assert [g.stage_number for g in roadmap.stage_3_gates] == [3] * len(roadmap.stage_3_gates)

        # Gate IDs are unique and follow stage prefixes
        ids = [g.gate_id for g in all_gates]
        assert len(ids) == len(set(ids))
        assert all(g.gate_id.startswith(f"G{g.stage_number}.") for g in all_gates)

        combined_text = " ".join(
            f"{g.test_objective} {g.target_metric} {g.go_criterion} {g.linked_gap_or_omission or ''}"
            for g in all_gates
        ).lower()

        # Tab 2 flagged gaps/omissions must flow into gates
        assert "plasticizer" in combined_text
        assert "n/p" in combined_text or "li" in combined_text
        assert "e/c" in combined_text
        assert "separator" in combined_text or "thickness" in combined_text
        assert "pouch" in combined_text
        assert "temp" in combined_text or "25" in combined_text

        # Tab 3 patent Claim 1 / crossover intelligence must flow into gates
        assert "us20240123456a1" in combined_text or "claim 1" in combined_text or "fto" in combined_text
        assert "tsinghua" in combined_text or "lin wang" in combined_text or "jdp" in combined_text

        # Severe gaps + high IP risk should not be an unconditional Go
        assert "hold" in roadmap.overall_recommendation.lower() or "conditional" in roadmap.overall_recommendation.lower()

    def test_ssb_roadmap_isolates_ssb_gaps_without_irrelevant_liquid_plasticizer(self) -> None:
        from validation.scenario_planner import build_validation_roadmap

        roadmap = build_validation_roadmap(
            technology_name="Li6PS5Cl Argyrodite SSB",
            track=TechTrack.SSB,
            reality_audits=[_make_high_pressure_ssb_audit()],
        )
        all_gates = roadmap.all_gates()
        combined_text = " ".join(
            f"{g.test_objective} {g.target_metric} {g.linked_gap_or_omission or ''}"
            for g in all_gates
        ).lower()

        assert "pressure" in combined_text or "mpa" in combined_text
        assert "thickness" in combined_text or "µm" in combined_text or "um" in combined_text
        assert "temp" in combined_text or "25" in combined_text
        assert "plasticizer" not in combined_text

    def test_standalone_roadmap_without_audits_or_patents_still_generates_all_3_stages(self) -> None:
        from validation.scenario_planner import build_validation_roadmap

        roadmap = build_validation_roadmap(
            technology_name="Candidate Semi-Solid Electrolyte",
            track=TechTrack.QSE_LMB,
        )
        assert len(roadmap.stage_1_gates) >= 1
        assert len(roadmap.stage_2_gates) >= 1
        assert len(roadmap.stage_3_gates) >= 1
        for g in roadmap.all_gates():
            assert g.go_criterion
            assert g.no_go_trigger
            assert g.estimated_duration_weeks is not None and g.estimated_duration_weeks >= 1

    def test_build_scouting_brief_payload_assembles_all_tabs_and_roundtrips_json(self) -> None:
        from validation.scenario_planner import build_scouting_brief_payload

        payload = build_scouting_brief_payload(
            technology_topic="In-situ Fluorinated Gel-Polymer QSE",
            track=TechTrack.QSE_LMB,
            shortlisted_papers=_make_sample_papers(),
            reality_audits=[_make_practical_qse_audit(), _make_lab_gap_qse_audit()],
            patent_summary=_make_sample_patent_summary(high_risk_claim=True),
            language="en",
        )
        assert isinstance(payload, ScoutingBriefPayload)
        assert len(payload.scenario_matches) == 4
        assert payload.validation_roadmap is not None
        assert len(payload.validation_roadmap.all_gates()) >= 3
        assert payload.executive_summary
        assert payload.generated_at

        restored = ScoutingBriefPayload.model_validate_json(payload.model_dump_json())
        assert restored.brief_title == payload.brief_title
        assert len(restored.scenario_matches) == 4


# =============================================================================
# 3. Pure-Python OpenXML (.xlsx / .docx) & Interactive .html Exporter Tests
# =============================================================================


class TestOpenXMLPrimitives:
    def test_make_multi_sheet_xlsx_sanitizes_sheet_names_xml_and_special_numbers(self) -> None:
        from export_engine import make_multi_sheet_xlsx

        xlsx_bytes = make_multi_sheet_xlsx(
            {
                "Very_Long_Sheet:Name/With?Invalid*Chars[1]_Over31": [
                    ["Header & <Tag>", "Numeric", "Special"],
                    ["Row <1> & \"Quote\"\x00\x0b", 3.14159, float("nan")],
                    ["中文单元格", True, float("inf")],
                ],
                "Very_Long_Sheet:Name/With?Invalid*Chars[1]_Over31_Dup": [
                    ["Col A"],
                    ["Duplicate truncated name handled safely"],
                ],
            }
        )
        assert isinstance(xlsx_bytes, bytes)
        assert xlsx_bytes[:2] == b"PK"

        sheets = _parse_xlsx_sheets(xlsx_bytes)
        assert len(sheets) == 2
        for sname in sheets:
            assert len(sname) <= 31
            assert not any(ch in sname for ch in ":\\/?*[]")

        first_rows = next(iter(sheets.values()))
        assert first_rows[0][0] == "Header & <Tag>"
        assert "Row <1>" in first_rows[1][0]
        assert "\x00" not in first_rows[1][0]
        assert first_rows[2][0] == "中文单元格"

    def test_make_docx_valid_zip_xml_sections_and_unicode(self) -> None:
        from export_engine import make_docx

        docx_bytes = make_docx(
            "Li-Scout Test Brief & <Validation>",
            [
                ("heading", "1. Overview"),
                ("subheading", "1.1 Key Findings"),
                ("paragraph", "Contains special chars: <A & B> \"quoted\" and control\x07char."),
                ("callout", "Executive Decision: Conditional Go pending lean E/C <= 3.0 g/Ah."),
                ("bullet", "中文支持测试：高比能准固态电池"),
                ("table", [["Metric", "Value"], ["Areal Loading", "4.2 mAh/cm²"]]),
            ],
            subtitle="Automated Unit Test Subtitle",
            metadata_line="Track: QSE/LMB | Generated: 2026-12-05",
        )
        assert isinstance(docx_bytes, bytes)
        assert docx_bytes[:2] == b"PK"

        text = _extract_docx_text(docx_bytes)
        assert "Li-Scout Test Brief & <Validation>" in text
        assert "Executive Decision: Conditional Go" in text
        assert "中文支持测试：高比能准固态电池" in text
        assert "4.2 mAh/cm²" in text
        assert "\x07" not in text


class TestExecutiveBriefExporters:
    def _build_full_payload(self, lang: str = "en") -> ScoutingBriefPayload:
        from validation.scenario_planner import build_scouting_brief_payload

        return build_scouting_brief_payload(
            technology_topic="In-situ Fluorinated Gel-Polymer QSE",
            track=TechTrack.QSE_LMB,
            shortlisted_papers=_make_sample_papers(),
            reality_audits=[_make_practical_qse_audit(), _make_lab_gap_qse_audit()],
            patent_summary=_make_sample_patent_summary(high_risk_claim=True),
            language=lang,
        )

    def test_generate_scouting_brief_docx_bundles_tabs_1_to_4_en_and_zh(self) -> None:
        from export_engine import generate_scouting_brief_docx

        payload_en = self._build_full_payload("en")
        docx_en = generate_scouting_brief_docx(payload_en)
        text_en = _extract_docx_text(docx_en)

        # Verifies all 4 tabs are present in the exported Word brief
        assert "In-situ Fluorinated Gel-Polymer QSE" in text_en
        assert "Prof. Lin Wang" in text_en  # Tab 1
        assert "4.2 mAh/cm²" in text_en or "4.2" in text_en  # Tab 2
        assert "Derived (First-Principles)" in text_en  # Tab 2 derived N/P & E/C
        assert "US20240123456A1" in text_en  # Tab 3 Claim 1 / family
        assert "CATL" in text_en  # Tab 3 assignee
        assert "High-Energy EV / eVTOL" in text_en  # Tab 4 scenario
        assert "G1.1" in text_en and "G2.1" in text_en and "G3.1" in text_en  # Tab 4 roadmap

        # Chinese brief generation (Simplified & Hong Kong Traditional)
        payload_zh = self._build_full_payload("zh")
        docx_zh = generate_scouting_brief_docx(payload_zh)
        text_zh = _extract_docx_text(docx_zh)
        assert "执行摘要" in text_zh or "评估简报" in text_zh
        assert "G1.1" in text_zh

        payload_hk = self._build_full_payload("zh-HK")
        docx_hk = generate_scouting_brief_docx(payload_hk)
        text_hk = _extract_docx_text(docx_hk)
        assert "執行摘要" in text_hk and "評估簡報" in text_hk
        assert "G1.1" in text_hk
        with zipfile.ZipFile(io.BytesIO(docx_hk), "r") as zf:
            hk_xml = zf.read("word/document.xml").decode("utf-8")
        assert 'w:eastAsia="Microsoft JhengHei"' in hk_xml
        assert 'w:eastAsia="Microsoft YaHei"' not in hk_xml

    def test_generate_scouting_brief_xlsx_contains_six_structured_worksheets(self) -> None:
        from export_engine import generate_scouting_brief_xlsx

        payload = self._build_full_payload("en")
        xlsx_bytes = generate_scouting_brief_xlsx(payload)
        sheets = _parse_xlsx_sheets(xlsx_bytes)

        expected_sheets = [
            "1_Executive_Overview",
            "2_Shortlisted_Literature",
            "3_Reality_Audit",
            "4_Patent_Landscape",
            "5_Scenario_Matrix",
            "6_Validation_Roadmap",
        ]
        assert list(sheets.keys()) == expected_sheets
        # Each sheet has header + at least 1 data row
        for name in expected_sheets:
            assert len(sheets[name]) >= 2, f"Sheet {name} should contain data rows"

        # Spot-check content across sheets
        lit_flat = " ".join(" ".join(r) for r in sheets["2_Shortlisted_Literature"])
        assert "Nature Energy" in lit_flat and "Prof. Lin Wang" in lit_flat

        audit_flat = " ".join(" ".join(r) for r in sheets["3_Reality_Audit"])
        assert "Derived (First-Principles)" in audit_flat

        patent_rows = sheets["4_Patent_Landscape"]
        patent_flat = " ".join(" ".join(r) for r in patent_rows)
        assert "CATL" in patent_flat and "US20240123456A1" in patent_flat
        # Verify Google Patents family URLs stay intact while crossovers & Claim 1 rows get valid links
        url_col_values = [row[8] for row in patent_rows[1:] if len(row) >= 9]
        assert all(u.startswith("https://") for u in url_col_values)
        assert "https://patents.google.com/patent/US20240123456A1/en" in url_col_values
        assert "https://patents.google.com/patent/WO2024055555A1/en" in url_col_values

        # Also verify legacy Lens-ID URLs on PatentFamilySummary are upgraded in 4_Patent_Landscape
        legacy_payload = payload.model_copy(deep=True)
        assert legacy_payload.patent_summary is not None
        legacy_payload.patent_summary.families[0].patent_url = "https://lens.org/059-980-542-194-725"
        legacy_payload.patent_summary.families[1].patent_url = (
            "https://www.lens.org/lens/patent/055-299-484-582-072"
        )
        legacy_sheets = _parse_xlsx_sheets(generate_scouting_brief_xlsx(legacy_payload))
        legacy_urls = [row[8] for row in legacy_sheets["4_Patent_Landscape"][1:] if len(row) >= 9]
        assert "https://www.lens.org/lens/patent/US_2024_0123456_A1" in legacy_urls
        assert "https://www.lens.org/lens/patent/WO_2024_055555_A1" in legacy_urls
        assert not any("059-980-542-194-725" in u or "055-299-484-582-072" in u for u in legacy_urls)

        scenario_rows = sheets["5_Scenario_Matrix"]
        assert len(scenario_rows) == 5  # 1 header + 4 scenarios

        roadmap_flat = " ".join(" ".join(r) for r in sheets["6_Validation_Roadmap"])
        assert "G1.1" in roadmap_flat and "G2.1" in roadmap_flat and "G3.1" in roadmap_flat

    def test_generate_scouting_brief_html_is_self_contained_interactive_and_xss_safe(self) -> None:
        from export_engine import generate_scouting_brief_html

        payload = self._build_full_payload("en")
        payload.executive_summary += " <script>alert('xss')</script>"

        html_doc = generate_scouting_brief_html(payload)
        assert isinstance(html_doc, str)
        assert html_doc.lstrip().startswith("<!DOCTYPE html>")
        assert "</html>" in html_doc

        # Self-contained offline requirement: no external CDN script/stylesheet tags
        assert 'src="http' not in html_doc.lower()
        assert 'href="https://cdn' not in html_doc.lower()

        # Interactive JS controls & print support
        assert "<script>" in html_doc
        assert "window.print" in html_doc
        assert "filterStage" in html_doc or "data-stage" in html_doc
        assert "filterAudit" in html_doc or "data-status" in html_doc

        # XSS payload must be escaped
        assert "<script>alert('xss')</script>" not in html_doc
        assert "&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;" in html_doc or "&lt;script&gt;" in html_doc

        # Cross-tab contents rendered
        assert "Prof. Lin Wang" in html_doc
        assert "US20240123456A1" in html_doc
        assert "High-Energy EV / eVTOL" in html_doc
        assert "G1.1" in html_doc

    def test_standalone_minimal_payload_and_bundle_export(self) -> None:
        from export_engine import (
            export_scouting_brief_bundle,
            generate_audit_comparison_csv,
            generate_audit_comparison_xlsx,
        )

        minimal = ScoutingBriefPayload(
            brief_title="Standalone QSE Brief",
            technology_topic="In-situ Gel Polymer",
            track=TechTrack.QSE_LMB,
        )
        bundle = export_scouting_brief_bundle(minimal)
        assert bundle["docx"][:2] == b"PK"
        assert bundle["xlsx"][:2] == b"PK"
        assert "<!DOCTYPE html>" in bundle["html"]
        assert bundle["filenames"]["docx"].endswith(".docx")
        assert bundle["filenames"]["xlsx"].endswith(".xlsx")
        assert bundle["filenames"]["html"].endswith(".html")

        # Validate standalone Tab 2 comparison table exporters
        audits = [_make_practical_qse_audit(), _make_lab_gap_qse_audit()]
        csv_text = generate_audit_comparison_csv(audits)
        parsed_csv = list(csv.reader(io.StringIO(csv_text)))
        assert len(parsed_csv) == 3  # header + 2 reports
        assert "overall_readiness_score" in parsed_csv[0]

        xlsx_comp = generate_audit_comparison_xlsx(audits)
        comp_sheets = _parse_xlsx_sheets(xlsx_comp)
        assert len(comp_sheets) >= 1
        assert len(next(iter(comp_sheets.values()))) == 3

    def test_openxml_package_parts_and_xml_wellformedness_verified_completely(self) -> None:
        from export_engine import (
            generate_audit_comparison_csv,
            generate_audit_comparison_xlsx,
            generate_scouting_brief_docx,
            generate_scouting_brief_html,
            generate_scouting_brief_xlsx,
            make_multi_sheet_xlsx,
        )

        payload_zh = self._build_full_payload("zh")
        docx_bytes = generate_scouting_brief_docx(payload_zh)
        xlsx_bytes = generate_scouting_brief_xlsx(payload_zh)
        html_zh = generate_scouting_brief_html(payload_zh)

        # Verify every XML part inside .docx parses cleanly with ElementTree
        with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
            names = set(zf.namelist())
            assert {"[Content_Types].xml", "_rels/.rels", "word/document.xml"} <= names
            for part in names:
                ET.fromstring(zf.read(part))

        # Verify every XML part inside .xlsx parses cleanly with ElementTree
        with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as zf:
            names = set(zf.namelist())
            assert {
                "[Content_Types].xml",
                "_rels/.rels",
                "xl/workbook.xml",
                "xl/_rels/workbook.xml.rels",
                "xl/styles.xml",
                "xl/worksheets/sheet1.xml",
                "xl/worksheets/sheet6.xml",
            } <= names
            for part in names:
                ET.fromstring(zf.read(part))

        # Verify Chinese interactive HTML includes localized headings and white-space heatmap
        assert 'lang="zh-CN"' in html_zh
        assert "执行摘要" in html_zh
        assert "专利权人 &times; CPC" in html_zh
        assert "<th>专利权人 \\ CPC</th>" in html_zh
        assert "H01M 10/0565" in html_zh

        # Verify Hong Kong Traditional Chinese (zh-HK) OpenXML well-formedness, fonts & HTML metadata
        payload_hk = self._build_full_payload("zh-HK")
        docx_hk = generate_scouting_brief_docx(payload_hk)
        xlsx_hk = generate_scouting_brief_xlsx(payload_hk)
        html_hk = generate_scouting_brief_html(payload_hk)
        with zipfile.ZipFile(io.BytesIO(docx_hk), "r") as zf:
            for part in zf.namelist():
                ET.fromstring(zf.read(part))
            hk_doc_xml = zf.read("word/document.xml").decode("utf-8")
        assert 'w:eastAsia="Microsoft JhengHei"' in hk_doc_xml
        with zipfile.ZipFile(io.BytesIO(xlsx_hk), "r") as zf:
            for part in zf.namelist():
                ET.fromstring(zf.read(part))
        assert '<html lang="zh-HK">' in html_hk
        assert "執行摘要" in html_hk
        assert "專利權人 &times; CPC" in html_hk
        assert "<th>專利權人 \\ CPC</th>" in html_hk

        # Verify empty helpers degrade gracefully without crashing across EN / ZH / ZH-HK
        empty_xlsx = make_multi_sheet_xlsx({})
        assert len(_parse_xlsx_sheets(empty_xlsx)) == 1
        assert "audit_id" in generate_audit_comparison_csv([])
        assert list(_parse_xlsx_sheets(generate_audit_comparison_xlsx([], lang="en")).keys()) == [
            "Reality_Audit_Comparison"
        ]
        assert list(_parse_xlsx_sheets(generate_audit_comparison_xlsx([], lang="zh")).keys()) == [
            "实用化审计对比"
        ]
        assert list(_parse_xlsx_sheets(generate_audit_comparison_xlsx([], lang="zh-HK")).keys()) == [
            "實用化審計對比"
        ]

    def test_overall_recommendation_escalates_cleanly_for_all_practical_low_ip_risk(self) -> None:
        from validation.scenario_planner import build_validation_roadmap

        roadmap_go = build_validation_roadmap(
            technology_name="In-situ Fluorinated QSE Pouch",
            track=TechTrack.QSE_LMB,
            reality_audits=[_make_practical_qse_audit()],
            patent_summary=_make_sample_patent_summary(high_risk_claim=False),
        )
        assert "proceed" in roadmap_go.overall_recommendation.lower()
        assert len(roadmap_go.stage_1_gates) >= 1
        assert len(roadmap_go.stage_2_gates) >= 1
        assert len(roadmap_go.stage_3_gates) >= 1


# =============================================================================
# 4. T14f Regression & Localization Tests (B-03, B-04, B-19, B-24, L-03, L-05)
# =============================================================================


class TestScenarioPlannerT14fFixes:
    def test_b03_thin_li_foil_without_areal_loading_not_misread_as_np_ratio(self) -> None:
        from validation.scenario_planner import match_application_scenarios

        # 20 um thin Li foil with areal loading omitted -> reality_audit stores 20.0 (unit='µm')
        thin_li_metrics = ExtractedExperimentalMetrics(
            paper_id="W_THIN_LI",
            document_title="Ultra-thin 20 um Li-metal foil QSE pouch cell",
            track=TechTrack.QSE_LMB,
            electrolyte_system="In-situ gel-polymer electrolyte",
            cathode_material="NMC811",
            anode_material="Li metal foil (20 µm)",
            areal_loading_mAh_cm2=None,
            reported_np_ratio=None,
            li_foil_thickness_um=20.0,
            reported_ec_ratio_g_Ah=2.5,
            liquid_plasticizer_wt_pct=15.0,
            electrolyte_separator_thickness_um=30.0,
            operating_temp_C=25.0,
            cell_format=CellFormat.SINGLE_LAYER_POUCH,
        )
        thin_audit = audit_manuscript(thin_li_metrics)
        np_item = next(it for it in thin_audit.scorecard if it.metric_key == "np_ratio")
        assert np_item.value_numeric == pytest.approx(20.0)
        assert np_item.unit == "µm"

        # Compare against thick 250 um Li foil (also areal_loading omitted)
        thick_li_audit = audit_manuscript(
            thin_li_metrics.model_copy(update={"paper_id": "W_THICK_LI", "li_foil_thickness_um": 250.0})
        )

        thin_by = {
            m.scenario: m
            for m in match_application_scenarios(track=TechTrack.QSE_LMB, reality_audits=[thin_audit])
        }
        thick_by = {
            m.scenario: m
            for m in match_application_scenarios(track=TechTrack.QSE_LMB, reality_audits=[thick_li_audit])
        }

        ev_thin = thin_by[ApplicationScenario.HIGH_ENERGY_EV_EVTOL]
        ess_thin = thin_by[ApplicationScenario.LONG_LIFE_ESS]
        ev_thick = thick_by[ApplicationScenario.HIGH_ENERGY_EV_EVTOL]

        assert all("N/P = 20" not in b and "Excessive Li reservoir" not in b for b in ev_thin.blockers)
        assert any("20 µm" in s for s in ev_thin.strengths)
        assert ev_thin.fit_score >= ev_thick.fit_score + 20.0
        assert all("N/P = 20" not in b for b in ess_thin.blockers)

        # Genuine dimensionless N/P = 20 (unit='ratio') must still be penalized
        true_high_np_audit = audit_manuscript(
            thin_li_metrics.model_copy(
                update={"paper_id": "W_HIGH_NP", "reported_np_ratio": 20.0, "li_foil_thickness_um": None}
            )
        )
        high_np_ev = {
            m.scenario: m
            for m in match_application_scenarios(track=TechTrack.QSE_LMB, reality_audits=[true_high_np_audit])
        }[ApplicationScenario.HIGH_ENERGY_EV_EVTOL]
        assert any("N/P = 20" in b for b in high_np_ev.blockers)
        assert high_np_ev.fit_score < ev_thin.fit_score - 15.0

    def test_b19_ssb_actions_bullets_and_default_gates_are_track_aware(self) -> None:
        from validation.scenario_planner import build_validation_roadmap, match_application_scenarios

        # 1. High-pressure SSB (non-strong scenarios) & standalone SSB (default fallback gates)
        for audits in ([_make_high_pressure_ssb_audit()], []):
            for lang in ("en", "zh", "zh-HK"):
                matches = match_application_scenarios(
                    track=TechTrack.SSB,
                    technology_topic="Li6PS5Cl sulfide all-solid-state battery",
                    reality_audits=audits,
                    lang=lang,
                )
                roadmap = build_validation_roadmap(
                    technology_name="Li6PS5Cl Argyrodite SSB",
                    track=TechTrack.SSB,
                    reality_audits=audits,
                    scenario_matches=matches,
                    lang=lang,
                )
                all_text = " ".join(
                    [
                        *(s for m in matches for s in (*m.strengths, *m.blockers, m.recommended_next_action or "")),
                        *(
                            f"{g.test_objective} {g.target_metric} {g.go_criterion} "
                            f"{g.no_go_trigger} {g.linked_gap_or_omission or ''}"
                            for g in roadmap.all_gates()
                        ),
                    ]
                )
                import re

                low = all_text.lower()
                # Dry inorganic SSB must NEVER emit liquid plasticizer or liquid E/C recommendations
                for forbidden_pat in (
                    r"plasticizer",
                    r"g/ah",
                    r"\be[/-]c\b",
                    r"增塑剂",
                    r"注液系数",
                ):
                    assert re.search(forbidden_pat, low) is None, (
                        f"Forbidden liquid pattern {forbidden_pat!r} leaked in SSB ({lang})"
                    )

                by_sc = {m.scenario: m for m in matches}
                safety_action = by_sc[ApplicationScenario.HIGH_SAFETY_SEMI_SOLID].recommended_next_action or ""
                ev_action = by_sc[ApplicationScenario.HIGH_ENERGY_EV_EVTOL].recommended_next_action or ""
                assert ("mpa" in safety_action.lower() or "堆叠压力" in safety_action)
                assert ("h₂s" in safety_action.lower() or "h2s" in safety_action.lower())
                assert ("mpa" in ev_action.lower() or "堆叠压力" in ev_action)
                assert ("µm" in ev_action or "um" in ev_action.lower())

    def test_b19_custom_benchmark_profile_thresholds_flow_into_scores_and_gates(self) -> None:
        from models import BenchmarkThresholdProfile
        from validation.scenario_planner import build_validation_roadmap, match_application_scenarios

        # Cell parameters that pass defaults (3.0 loading, 2.5 N/P, 3.0 E/C, 20 wt%, 50 um)
        # but fail stricter custom profile (4.5 loading, 1.8 N/P, 2.0 E/C, 12 wt%, 25 um)
        metrics = ExtractedExperimentalMetrics(
            paper_id="W_CUSTOM_PROFILE",
            document_title="QSE pouch tested against stricter industrial benchmarks",
            track=TechTrack.QSE_LMB,
            electrolyte_system="In-situ fluorinated QSE",
            cathode_material="NMC811",
            anode_material="Li metal",
            areal_loading_mAh_cm2=3.5,
            reported_np_ratio=2.2,
            reported_ec_ratio_g_Ah=2.8,
            liquid_plasticizer_wt_pct=18.0,
            electrolyte_separator_thickness_um=40.0,
            operating_temp_C=25.0,
            cell_format=CellFormat.SINGLE_LAYER_POUCH,
        )
        strict_profile = BenchmarkThresholdProfile(
            track=TechTrack.QSE_LMB,
            areal_loading_practical_min=4.5,
            areal_loading_borderline_min=3.0,
            np_ratio_practical_max=1.8,
            np_ratio_borderline_max=3.5,
            li_thickness_practical_max_um=30.0,
            li_thickness_borderline_max_um=70.0,
            ec_ratio_practical_max_g_Ah=2.0,
            ec_ratio_borderline_max_g_Ah=3.5,
            plasticizer_practical_max_wt_pct=12.0,
            plasticizer_borderline_max_wt_pct=25.0,
            separator_thickness_practical_max_um=25.0,
            separator_thickness_borderline_max_um=60.0,
        )

        default_audit = audit_manuscript(metrics)
        strict_audit = audit_manuscript(metrics, profile=strict_profile)

        default_by = {
            m.scenario: m
            for m in match_application_scenarios(track=TechTrack.QSE_LMB, reality_audits=[default_audit])
        }
        strict_by = {
            m.scenario: m
            for m in match_application_scenarios(track=TechTrack.QSE_LMB, reality_audits=[strict_audit])
        }

        assert strict_by[ApplicationScenario.HIGH_ENERGY_EV_EVTOL].fit_score < (
            default_by[ApplicationScenario.HIGH_ENERGY_EV_EVTOL].fit_score - 15.0
        )
        assert strict_by[ApplicationScenario.HIGH_SAFETY_SEMI_SOLID].fit_score < (
            default_by[ApplicationScenario.HIGH_SAFETY_SEMI_SOLID].fit_score - 10.0
        )

        # Custom threshold values appear in next actions and roadmap Go criteria
        ev_next = strict_by[ApplicationScenario.HIGH_ENERGY_EV_EVTOL].recommended_next_action or ""
        assert "4.5" in ev_next and "1.8" in ev_next and "2 g/Ah" in ev_next
        safety_next = strict_by[ApplicationScenario.HIGH_SAFETY_SEMI_SOLID].recommended_next_action or ""
        assert "12 wt%" in safety_next

        strict_roadmap = build_validation_roadmap(
            technology_name="Strict QSE Target",
            track=TechTrack.QSE_LMB,
            reality_audits=[strict_audit],
        )
        gate_go_text = " ".join(g.go_criterion for g in strict_roadmap.all_gates())
        assert "12 wt%" in gate_go_text
        assert "1.8" in gate_go_text
        assert "2 g/Ah" in gate_go_text
        assert "4.5 mAh/cm²" in gate_go_text
        assert "25 µm" in gate_go_text

    def test_b04_l03_l05_zh_planner_zero_chinglish_canonical_glossary_and_tab4_link_guard(self) -> None:
        from ui.tab_brief import classify_recommendation_tier
        from validation.scenario_planner import (
            build_scouting_brief_payload,
            build_validation_roadmap,
            format_fit_level_display,
        )

        # Use clean Chinese patent review card so zero English leaks can hide in inputs
        zh_claim = Claim1ReviewCard(
            patent_number="CN118000001A",
            assignee="宁德时代",
            raw_claim_text="1. 一种原位固化氟代凝胶聚合物准固态电解质...",
            core_composition_bounds=["氟代丙烯酸酯单体（5–25 wt%）"],
            numerical_ranges_claimed=["5–25 wt%", "1.0–2.0 M"],
            whitespace_opportunities=["采用非丙烯酸酯交联剂替代方案"],
            unverified_performance_claims=["25 °C 离子电导率 > 2.0 mS/cm（缺乏软包验证）"],
            design_around_notes="将单体体系替换为醚类氨基甲酸酯低聚物",
            risk_level="high",
        )
        zh_patents = _make_sample_patent_summary(high_risk_claim=True).model_copy(
            update={"claim_reviews": [zh_claim]}
        )

        payload_zh = build_scouting_brief_payload(
            technology_topic="原位氟代凝胶聚合物准固态电解质",
            track=TechTrack.QSE_LMB,
            shortlisted_papers=_make_sample_papers(),
            reality_audits=[_make_practical_qse_audit(), _make_lab_gap_qse_audit()],
            patent_summary=zh_patents,
            language="zh",
        )

        # Brief title uses finalized zh title from batch4a_final.md
        assert "技术与专利前沿评估简报" in payload_zh.brief_title
        assert "探索简报" not in payload_zh.brief_title
        assert "高管" not in payload_zh.brief_title

        # Executive summary checks (L-03 + L-05 + batch4a_final.md)
        summary = payload_zh.executive_summary
        assert "原位氟代凝胶聚合物准固态电解质" in summary
        assert "「" not in summary and "」" not in summary
        assert "。 " not in summary
        for required_term in (
            "前沿技术与专利评估简报",
            "入围论文",
            "实用化就绪度",
            "已确认产业差距",
            "全文未报道",
            "简单同族",
            "适配度评分",
            "总体决策：",
        ):
            assert required_term in summary, f"Missing canonical term {required_term!r} in ZH summary"
        for leaked_token in (
            "QSE_LMB",
            "strong",
            "moderate",
            "weak",
            "not_recommended",
            "Conditional Go",
            "Proceed",
            "Hold",
            "技术探索简报",
            "候选文献",
            "匹配度",
            "堆压",
            "堆叠外压",
            "绕道设计",
            "验证节点",
            "扣电",
            "全文缺失",
            "独立简单专利族",
        ):
            assert leaked_token not in summary, f"Forbidden token {leaked_token!r} leaked in ZH summary"

        # Scenarios: fit_level stays machine enum, display helper localizes cleanly, all text is ZH
        forbidden_en_fragments = (
            "Tab 2",
            "Tab 3",
            "Omitted in Full Text",
            "Derived (First-Principles)",
            "Coin Full Cell",
            "Stack Pressure",
            "Cathode Areal Loading",
            "Excessive ",
            "Borderline ",
            "Validate ",
            "Verify ",
            "Close practical",
            "Quantify ",
            "Execute ",
            "Demonstrate ",
            "Advance to ",
            "Coin/lab",
            "High-risk IP",
            "Baseline Stage",
            "Standard Stage",
            "(target ",
            "Conditional Go",
            "Proceed to",
            "Hold —",
            "「",
            "」",
            "堆压",
            "堆叠外压",
            "E/C 注液系数",
            "绕道设计",
            "验证节点",
            "扣电",
            "全文缺失",
        )
        for sc in payload_zh.scenario_matches:
            assert sc.fit_level in ("strong", "moderate", "weak", "not_recommended")
            assert format_fit_level_display(sc.fit_level, "zh") in ("强适配", "中等适配", "弱适配", "不建议")
            sc_blob = " ".join([*sc.strengths, *sc.blockers, sc.recommended_next_action or ""])
            for frag in forbidden_en_fragments:
                assert frag not in sc_blob, f"Leaked {frag!r} in ZH scenario {sc.scenario.value}: {sc_blob}"

        # Roadmap gates & linked_gap_or_omission
        assert payload_zh.validation_roadmap is not None
        gates = payload_zh.validation_roadmap.all_gates()
        for g in gates:
            g_blob = " ".join(
                [
                    g.test_objective,
                    g.target_metric,
                    g.go_criterion,
                    g.no_go_trigger,
                    g.linked_gap_or_omission or "",
                ]
            )
            for frag in forbidden_en_fragments:
                assert frag not in g_blob, f"Leaked {frag!r} in ZH gate {g.gate_id}: {g_blob}"

        # Linked gaps use 标签页 2 / 标签页 3 (verified by U-13 guard in ui/tab_brief.py)
        linked_zh = [
            g for g in gates if g.linked_gap_or_omission and ("标签页 2" in g.linked_gap_or_omission or "标签页 3" in g.linked_gap_or_omission)
        ]
        assert len(linked_zh) >= 4

        # All 3 overall_recommendation tiers localize cleanly and map to right badge tier
        rm_proceed_zh = build_validation_roadmap(
            technology_name="高安全准固态软包",
            track=TechTrack.QSE_LMB,
            reality_audits=[_make_practical_qse_audit()],
            patent_summary=_make_sample_patent_summary(high_risk_claim=False),
            lang="zh",
        )
        assert classify_recommendation_tier(rm_proceed_zh.overall_recommendation) == "proceed"
        assert "Proceed" not in rm_proceed_zh.overall_recommendation

        rm_hold_zh = build_validation_roadmap(
            technology_name="富液高增塑剂扣式电芯",
            track=TechTrack.QSE_LMB,
            reality_audits=[_make_lab_gap_qse_audit()],
            patent_summary=zh_patents,
            lang="zh",
        )
        assert classify_recommendation_tier(rm_hold_zh.overall_recommendation) == "hold"
        assert "Hold" not in rm_hold_zh.overall_recommendation

        rm_cond_zh = build_validation_roadmap(
            technology_name="候选准固态电解质",
            track=TechTrack.QSE_LMB,
            lang="zh",
        )
        assert classify_recommendation_tier(rm_cond_zh.overall_recommendation) == "conditional"
        assert "Conditional" not in rm_cond_zh.overall_recommendation
        assert "扣式电池" in rm_cond_zh.overall_recommendation

        # Verify Hong Kong Traditional Chinese (zh-HK) roadmap, summary, and recommendation tiers
        payload_hk = build_scouting_brief_payload(
            technology_topic="原位氟代凝膠聚合物準固態電解質",
            track=TechTrack.QSE_LMB,
            shortlisted_papers=_make_sample_papers(),
            reality_audits=[_make_practical_qse_audit(), _make_lab_gap_qse_audit()],
            patent_summary=zh_patents,
            language="zh-HK",
        )
        assert "技術與專利前沿評估簡報" in payload_hk.brief_title
        for required_hk in (
            "前沿技術與專利評估簡報",
            "入圍論文",
            "實用化就緒度",
            "已確認產業差距",
            "全文未報道",
            "簡單同族",
            "適配度評分",
            "總體決策：",
        ):
            assert required_hk in payload_hk.executive_summary
        assert payload_hk.validation_roadmap is not None
        assert len(payload_hk.validation_roadmap.all_gates()) == len(gates)
        assert any(
            g.linked_gap_or_omission and "分頁 2" in g.linked_gap_or_omission
            for g in payload_hk.validation_roadmap.all_gates()
        )
        assert all(
            "标签页" not in (g.linked_gap_or_omission or "")
            for g in payload_hk.validation_roadmap.all_gates()
        )
        rm_proceed_hk = build_validation_roadmap(
            technology_name="高安全準固態軟包",
            track=TechTrack.QSE_LMB,
            reality_audits=[_make_practical_qse_audit()],
            patent_summary=_make_sample_patent_summary(high_risk_claim=False),
            lang="zh-HK",
        )
        assert classify_recommendation_tier(rm_proceed_hk.overall_recommendation) == "proceed"
        assert rm_proceed_hk.overall_recommendation.startswith("推進至中試")

        rm_hold_hk = build_validation_roadmap(
            technology_name="富液高增塑劑鈕扣電池",
            track=TechTrack.QSE_LMB,
            reality_audits=[_make_lab_gap_qse_audit()],
            patent_summary=zh_patents,
            lang="zh-HK",
        )
        assert classify_recommendation_tier(rm_hold_hk.overall_recommendation) == "hold"
        assert rm_hold_hk.overall_recommendation.startswith("暫緩")

        rm_cond_hk = build_validation_roadmap(
            technology_name="候選準固態電解質",
            track=TechTrack.QSE_LMB,
            lang="zh-HK",
        )
        assert classify_recommendation_tier(rm_cond_hk.overall_recommendation) == "conditional"
        assert rm_cond_hk.overall_recommendation.startswith("有條件推進")
        assert "鈕扣電池" in rm_cond_hk.overall_recommendation

    def test_b24_cold_regex_supports_unicode_minus_celsius_symbol_and_minus_70_80(self) -> None:
        from validation.scenario_planner import _COLD_RE, match_application_scenarios

        for positive in (
            "Operates down to −70 °C in pouch cells",
            "Stable cycling at -80 °C",
            "Wide-temp electrolyte tested at −40 ℃",
            "Cycling at -70℃ with high capacity",
            "Sub-zero −80℃ battery",
            "Tested at -30 C",
        ):
            assert _COLD_RE.search(positive) is not None, f"Expected _COLD_RE to match {positive!r}"

        for negative in (
            "Cycled at 25-60 °C elevated range",
            "Operated at 60 °C in oven",
            "Room temperature 25 ℃ cell",
        ):
            assert _COLD_RE.search(negative) is None, f"Did not expect _COLD_RE to match {negative!r}"

        # End-to-end scenario score picks up −80 ℃ signal in topic
        cold_matches = match_application_scenarios(
            track=TechTrack.QSE_LMB,
            technology_topic="Electrolyte operating at −80 ℃",
        )
        cold_sc = {m.scenario: m for m in cold_matches}[ApplicationScenario.SUBZERO_EXTREME_COLD]
        assert any("sub-zero" in s.lower() or "anti-freezing" in s.lower() for s in cold_sc.strengths)


# =============================================================================
# 5. T14g Export Localization, OpenXML/HTML Polish, CSV Guard & Pluralization
# =============================================================================


class TestExportEngineT14gFixes:
    def _build_zh_payload(self) -> ScoutingBriefPayload:
        from validation.scenario_planner import build_scouting_brief_payload

        zh_claim = Claim1ReviewCard(
            patent_number="CN118000001A",
            assignee="宁德时代",
            raw_claim_text="1. 一种原位固化氟代凝胶聚合物准固态电解质...",
            core_composition_bounds=["氟代丙烯酸酯单体（5–25 wt%）"],
            numerical_ranges_claimed=["5–25 wt%", "1.0–2.0 M"],
            whitespace_opportunities=["采用非丙烯酸酯交联剂替代方案"],
            unverified_performance_claims=["25 °C 离子电导率 > 2.0 mS/cm（缺乏软包验证）"],
            design_around_notes="将单体体系替换为醚类氨基甲酸酯低聚物",
            risk_level="high",
        )
        zh_patents = _make_sample_patent_summary(high_risk_claim=True).model_copy(
            update={"claim_reviews": [zh_claim]}
        )
        return build_scouting_brief_payload(
            technology_topic="原位氟代凝胶聚合物准固态电解质",
            track=TechTrack.QSE_LMB,
            shortlisted_papers=_make_sample_papers(),
            reality_audits=[_make_practical_qse_audit(), _make_lab_gap_qse_audit()],
            patent_summary=zh_patents,
            language="zh",
        )

    def _build_zh_hk_payload(self) -> ScoutingBriefPayload:
        from validation.scenario_planner import build_scouting_brief_payload

        hk_claim = Claim1ReviewCard(
            patent_number="CN118000001A",
            assignee="寧德時代",
            raw_claim_text="1. 一種原位固化氟代凝膠聚合物準固態電解質...",
            core_composition_bounds=["氟代丙烯酸酯單體（5–25 wt%）"],
            numerical_ranges_claimed=["5–25 wt%", "1.0–2.0 M"],
            whitespace_opportunities=["採用非丙烯酸酯交聯劑替代方案"],
            unverified_performance_claims=["25 °C 離子電導率 > 2.0 mS/cm（缺乏軟包驗證）"],
            design_around_notes="將單體體系替換為醚類氨基甲酸酯低聚物",
            risk_level="high",
        )
        hk_claim_no_pub = Claim1ReviewCard(
            patent_number="",
            assignee="示例企業",
            raw_claim_text="1. 含氟凝膠聚合物電解質膜。",
            core_composition_bounds=["含氟凝膠聚合物"],
            numerical_ranges_claimed=["10–20 wt%"],
            whitespace_opportunities=["無鹵素交聯體系"],
            design_around_notes="調整聚合物交聯比例",
            risk_level="low",
        )
        hk_patents = _make_sample_patent_summary(high_risk_claim=True).model_copy(
            update={"claim_reviews": [hk_claim, hk_claim_no_pub]}
        )
        return build_scouting_brief_payload(
            technology_topic="原位氟代凝膠聚合物準固態電解質",
            track=TechTrack.QSE_LMB,
            shortlisted_papers=_make_sample_papers(),
            reality_audits=[_make_practical_qse_audit(), _make_lab_gap_qse_audit()],
            patent_summary=hk_patents,
            language="zh-HK",
        )

    def test_b04_l03_l05_l07_full_zh_localization_docx_xlsx_html(self) -> None:
        from export_engine import (
            generate_audit_comparison_xlsx,
            generate_scouting_brief_docx,
            generate_scouting_brief_html,
            generate_scouting_brief_xlsx,
        )

        payload_zh = self._build_zh_payload()
        docx_zh = generate_scouting_brief_docx(payload_zh)
        xlsx_zh = generate_scouting_brief_xlsx(payload_zh)
        html_zh = generate_scouting_brief_html(payload_zh)

        text_docx = _extract_docx_text(docx_zh)
        sheets_zh = _parse_xlsx_sheets(xlsx_zh)
        with zipfile.ZipFile(io.BytesIO(docx_zh), "r") as zf:
            docx_zh_xml = zf.read("word/document.xml").decode("utf-8")

        # 1. .docx full ZH localization, font selection, and finalized batch4b wording
        assert 'w:eastAsia="Microsoft YaHei"' in docx_zh_xml
        assert 'w:eastAsia="Microsoft JhengHei"' not in docx_zh_xml
        assert "总体建议：" in text_docx
        assert "总体建议: " not in text_docx
        for required in (
            "主题：",
            "技术路线：",
            "生成时间：",
            "KPI 维度",
            "汇总值",
            "信号 / 解读",
            "论文标题",
            "已审计稿件",
            "指标",
            "代表性公开号",
            "同族成员数",
            "产业应用场景",
            "测试目标",
            "Go 判定标准",
            "No-Go 触发条件",
            "实验室与产业差距",
            "全文未报道",
            "按参数反算",
            "文献直接报道",
            "规避设计",
            "独立专利同族",
            "简单同族",
            "扣式全电池",
            "平均就绪度 ",
            "项产业差距",
            "项未报道",
            "项高风险权利要求 1 预警",
            "个分阶段 Go/No-Go 关卡",
            "专利数据范围：",
            "条原始专利公开记录去重后为",
            "构成明细：",
            "S1",
        ):
            assert required in text_docx, f"Missing ZH text {required!r} in .docx"

        for leaked in (
            "KPI Dimension",
            "Summary Value",
            "Paper Title",
            "Audited Manuscript",
            "Topic:",
            "Track:",
            "Generated:",
            "QSE_LMB",
            "Derived (First-Principles)",
            "Omitted in Full Text",
            "Confirmed Lab-to-Commercial Gap",
            "Corpus Scope:",
            "High-Risk Claim 1 Alert",
            "White-space:",
            "Design-around:",
            "分頁",
            "簡報",
            "審計",
            "專利",
            "迴避設計",
            "鈕扣",
            "「",
            "」",
        ):
            assert leaked not in text_docx, f"Leaked {leaked!r} in ZH .docx"

        # 2. .xlsx full ZH localization (sheet names <= 31 chars, headers, fields, notes, values)
        expected_zh_sheets = [
            "1_执行摘要",
            "2_入围文献",
            "3_实用化条件审计",
            "4_专利全景",
            "5_场景矩阵",
            "6_验证路线图",
        ]
        assert list(sheets_zh.keys()) == expected_zh_sheets
        for sname in sheets_zh:
            assert len(sname) <= 31
            assert not any(ch in sname for ch in ":\\/?*[]")

        assert sheets_zh["1_执行摘要"][0] == ["字段", "值", "备注"]
        ov_map = {r[0]: (r[1], r[2]) for r in sheets_zh["1_执行摘要"][1:]}
        assert "简报标题" in ov_map
        assert "当前技术路线" in ov_map
        assert "QSE_LMB" not in ov_map["当前技术路线"][0]
        assert ov_map["语言"][0] == "简体中文"
        assert "入围文献数量" in ov_map
        assert "平均实用化就绪度评分" in ov_map
        assert "独立专利同族数" in ov_map
        assert "适配度评分 " in ov_map["最佳匹配场景"][1]

        audit_zh_flat = " ".join(" ".join(r) for r in sheets_zh["3_实用化条件审计"])
        assert "按参数反算" in audit_zh_flat
        assert "实验室与产业差距" in audit_zh_flat
        assert "全文未报道" in audit_zh_flat
        assert "Derived (First-Principles)" not in audit_zh_flat
        assert "Omitted in Full Text" not in audit_zh_flat

        patent_zh_rows = sheets_zh["4_专利全景"][1:]
        patent_zh_types = {r[0] for r in patent_zh_rows}
        assert patent_zh_types == {"专利同族", "PI 与专利关联", "权利要求 1 审查"}
        assert any(r[7].startswith("PI / 机构：") and " | 论文：" in r[7] for r in patent_zh_rows)

        scenario_zh_levels = {r[3] for r in sheets_zh["5_场景矩阵"][1:]}
        assert scenario_zh_levels <= {"强", "中等", "弱", "不推荐"}

        # 3. .html full ZH localization, lang tag, font stack, and finalized batch4b wording
        assert "总体建议：" in html_zh
        assert "总体建议: " not in html_zh
        for required_html in (
            '<html lang="zh-CN">',
            '"Microsoft YaHei"',
            "技术路线：",
            "生成时间：",
            "显示原文证据引文",
            "执行摘要",
            "文献",
            "实用化审计",
            "专利",
            "应用场景",
            "验证关卡",
            "平均实用化就绪度",
            "产业差距 / 未报道",
            "独立专利同族数",
            "最佳场景匹配",
            "全部状态",
            "实验室与产业差距",
            "全文未报道",
            "按参数反算",
            "专利权人 &times; CPC",
            "<th>专利权人 \\ CPC</th>",
            "边界：",
            "数值范围：",
            "技术空白区：",
            "规避设计：",
            "未验证主张：",
            "优势",
            "障碍",
            "下一步行动：",
            "条原始公开记录去重得到",
            "个简单同族。",
            "评分 ",
            ">S1<",
        ):
            assert required_html in html_zh, f"Missing ZH text {required_html!r} in .html"

        for leaked_html in (
            "Shortlisted Papers",
            "Mean Practical Readiness",
            "Lab-Gaps / Omissions",
            "Unique Patent Families",
            "Top Scenario Match",
            "Show Verbatim Evidence Quotes",
            "Paper &amp; Venue",
            "Paper & Venue",
            "Benchmark, Formula &amp; Evidence",
            "Benchmark, Formula & Evidence",
            "Track:",
            "Generated:",
            "QSE_LMB",
            "Derived (First-Principles)",
            "Omitted in Full Text",
            "匹配置信度",
            "分頁",
            "簡報",
            "迴避設計",
        ):
            assert leaked_html not in html_zh, f"Leaked {leaked_html!r} in ZH .html"

        # 4. Minimal empty ZH payload + Tab 2 comparison export -> exact empty-state notices
        minimal_zh = ScoutingBriefPayload(
            brief_title="独立准固态技术评估简报",
            technology_topic="原位凝胶聚合物电解质",
            track=TechTrack.QSE_LMB,
            language="zh",
        )
        min_docx_text = _extract_docx_text(generate_scouting_brief_docx(minimal_zh))
        min_html = generate_scouting_brief_html(minimal_zh)
        min_sheets = _parse_xlsx_sheets(generate_scouting_brief_xlsx(minimal_zh))
        for blob in (min_docx_text, min_html):
            assert "本简报未包含任何入围文献条目。" in blob
            assert "尚未生成任何分阶段验证关卡。" in blob
        assert "本简报未包含任何入围文献条目。" in " ".join(min_sheets["2_入围文献"][1])
        assert "尚未生成任何分阶段验证关卡。" in " ".join(min_sheets["6_验证路线图"][1])

        comp_empty_zh = _parse_xlsx_sheets(generate_audit_comparison_xlsx([], lang="zh"))
        assert list(comp_empty_zh.keys()) == ["实用化审计对比"]
        assert comp_empty_zh["实用化审计对比"] == [["提示"], ["暂无可用的实用化审计报告。"]]

    def test_full_zh_hk_localization_fonts_lang_tags_and_tab2_comparison_exports(self) -> None:
        from export_engine import (
            export_scouting_brief_bundle,
            generate_audit_comparison_xlsx,
            generate_scouting_brief_docx,
            generate_scouting_brief_html,
            generate_scouting_brief_xlsx,
        )

        payload_hk = self._build_zh_hk_payload()
        bundle_hk = export_scouting_brief_bundle(payload_hk)
        docx_hk = bundle_hk["docx"]
        xlsx_hk = bundle_hk["xlsx"]
        html_hk = bundle_hk["html"]

        text_docx = _extract_docx_text(docx_hk)
        sheets_hk = _parse_xlsx_sheets(xlsx_hk)
        with zipfile.ZipFile(io.BytesIO(docx_hk), "r") as zf:
            docx_hk_xml = zf.read("word/document.xml").decode("utf-8")

        # 1. Word (.docx): Microsoft JhengHei font, HK Traditional labels, zero Simplified leaks
        assert 'w:eastAsia="Microsoft JhengHei"' in docx_hk_xml
        assert 'w:eastAsia="Microsoft YaHei"' not in docx_hk_xml
        assert "總體建議：" in text_docx
        assert "總體建議: " not in text_docx
        for required_hk in (
            "主題：",
            "技術路線：",
            "生成時間：",
            "KPI 維度",
            "彙總值",
            "訊號 / 解讀",
            "入圍文獻（分頁 1）",
            "全文實用化條件審計（分頁 2）",
            "專利情報（分頁 3）",
            "首選產業應用場景（分頁 4）",
            "平均就緒度 ",
            "項產業差距",
            "項未報道",
            "個獨立專利同族",
            "項高風險權利要求 1 預警",
            "個分階段 Go/No-Go 關卡",
            "專利數據範圍：",
            "條原始專利公開記錄去重後為",
            "個簡單同族。構成明細：",
            "實驗室與產業差距",
            "全文未報道",
            "按參數反算",
            "文獻直接報道",
            "迴避設計",
            "鈕扣全電池",
            "引文：「",
            "評分 ",
            "S1",
        ):
            assert required_hk in text_docx, f"Missing zh-HK text {required_hk!r} in .docx"

        # 2. Excel (.xlsx): valid 6 HK sheet names <= 31 chars, HK headers/values, zero raw/Simplified leaks
        expected_hk_sheets = [
            "1_執行摘要",
            "2_入圍文獻",
            "3_實用化條件審計",
            "4_專利全景",
            "5_場景矩陣",
            "6_驗證路線圖",
        ]
        assert list(sheets_hk.keys()) == expected_hk_sheets
        for sname in sheets_hk:
            assert len(sname) <= 31
            assert not any(ch in sname for ch in ":\\/?*[]")

        assert sheets_hk["1_執行摘要"][0] == ["欄位", "值", "備註"]
        ov_hk = {r[0]: (r[1], r[2]) for r in sheets_hk["1_執行摘要"][1:]}
        assert ov_hk["語言"][0] == "繁體中文（香港）"
        assert "QSE / 凝膠聚合物與鋰金屬（LMB）" in ov_hk["當前技術路線"][0]
        assert "適配度評分 " in ov_hk["最佳匹配場景"][1]

        audit_hk_flat = " ".join(" ".join(r) for r in sheets_hk["3_實用化條件審計"])
        assert "按參數反算" in audit_hk_flat
        assert "實驗室與產業差距" in audit_hk_flat
        assert "全文未報道" in audit_hk_flat
        assert "QSE / 凝膠聚合物與鋰金屬（LMB）" in audit_hk_flat
        assert "qse_lmb" not in audit_hk_flat

        patent_hk_rows = sheets_hk["4_專利全景"][1:]
        assert {r[0] for r in patent_hk_rows} == {"專利同族", "PI 與專利關聯", "權利要求 1 審查"}
        assert any(r[7].startswith("PI / 機構：") and " | 論文：" in r[7] for r in patent_hk_rows)
        assert any(r[1] == "權利要求 1" for r in patent_hk_rows)
        assert any(r[3] == "電芯製造商" for r in patent_hk_rows)
        assert any(r[3] == "PI ↔ 發明人" for r in patent_hk_rows)

        scenario_hk_levels = {r[3] for r in sheets_hk["5_場景矩陣"][1:]}
        assert scenario_hk_levels <= {"強", "中等", "弱", "不推薦"}

        # 3. HTML (.html): <html lang="zh-HK">, HK font stack, finalized HK wording
        assert '<html lang="zh-HK">' in html_hk
        for hk_font in ('"PingFang HK"', '"Microsoft JhengHei"', '"Noto Sans HK"', '"Noto Sans CJK HK"'):
            assert hk_font in html_hk, f"Missing HK font {hk_font} in HTML"
        assert '"Microsoft YaHei"' not in html_hk
        for required_html_hk in (
            "總體建議：",
            "技術路線：",
            "生成時間：",
            "顯示原文證據引文",
            "列印 / 另存為 PDF",
            "專利權人 &times; CPC",
            "<th>專利權人 \\ CPC</th>",
            "條原始公開記錄去重得到",
            "個簡單同族。",
            "評分 ",
            "1 篇論文：「",
            "<h4>權利要求 1 — 示例企業</h4>",
            "迴避設計：",
            "技術空白區：",
            ">S1<",
        ):
            assert required_html_hk in html_hk, f"Missing zh-HK text {required_html_hk!r} in .html"

        # Zero Simplified-Chinese or raw English enum leaks across all 3 zh-HK formats
        xlsx_hk_flat = "\n".join(
            " ".join(row) for rows in sheets_hk.values() for row in rows
        )
        forbidden_in_hk = (
            "标签页",
            "简报",
            "执行",
            "文献",
            "审计",
            "专利",
            "场景",
            "验证",
            "关卡",
            "实用",
            "报道",
            "数据",
            "论文",
            "机构",
            "权利",
            "规避设计",
            "扣式",
            "匹配置信度",
            "qse_lmb",
            "cell_maker",
            "inventor_pi",
            "Derived (First-Principles)",
            "Omitted in Full Text",
        )
        for fmt_name, blob in (("docx", text_docx), ("xlsx", xlsx_hk_flat), ("html", html_hk)):
            for bad in forbidden_in_hk:
                assert bad not in blob, f"Leaked {bad!r} in zh-HK {fmt_name}"

        # 4. Minimal empty zh-HK payload + Tab 2 comparison Excel (populated & empty)
        minimal_hk = ScoutingBriefPayload(
            brief_title="獨立準固態技術評估簡報",
            technology_topic="原位凝膠聚合物電解質",
            track=TechTrack.QSE_LMB,
            language="zh-HK",
        )
        min_docx_hk = _extract_docx_text(generate_scouting_brief_docx(minimal_hk))
        min_html_hk = generate_scouting_brief_html(minimal_hk)
        min_sheets_hk = _parse_xlsx_sheets(generate_scouting_brief_xlsx(minimal_hk))
        for blob in (min_docx_hk, min_html_hk):
            assert "本簡報未包含任何入圍文獻條目。" in blob
            assert "尚未生成任何分階段驗證關卡。" in blob
        assert "本簡報未包含任何入圍文獻條目。" in " ".join(min_sheets_hk["2_入圍文獻"][1])
        assert "尚未生成任何分階段驗證關卡。" in " ".join(min_sheets_hk["6_驗證路線圖"][1])

        comp_empty_hk = _parse_xlsx_sheets(generate_audit_comparison_xlsx([], lang="zh-HK"))
        assert list(comp_empty_hk.keys()) == ["實用化審計對比"]
        assert comp_empty_hk["實用化審計對比"] == [["提示"], ["暫無可用的實用化審計報告。"]]

        comp_pop_hk = _parse_xlsx_sheets(
            generate_audit_comparison_xlsx(payload_hk.reality_audits, lang="zh-HK")
        )
        assert list(comp_pop_hk.keys()) == ["實用化審計對比"]
        assert len(comp_pop_hk["實用化審計對比"]) == 1 + len(payload_hk.reality_audits)

    def test_b20_docx_openxml_tblgrid_tblheader_cantsplit_keepnext_sectpr_and_br(self) -> None:
        from export_engine import generate_scouting_brief_docx, make_docx

        raw_docx = make_docx(
            "OpenXML Layout Verification",
            [
                ("heading", "1. Primary Section"),
                ("subheading", "1.1 Subheading"),
                ("paragraph", "First line\nSecond line"),
                (
                    "table",
                    [
                        ["Metric", "Value", "Notes"],
                        ["Loading", "4.2 mAh/cm²", "Line A\nLine B"],
                        ["N/P Ratio", "1.8", "Target met"],
                    ],
                ),
            ],
        )
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        w_ns = f"{{{ns['w']}}}"

        with zipfile.ZipFile(io.BytesIO(raw_docx), "r") as zf:
            root = ET.fromstring(zf.read("word/document.xml"))

        body = root.find("w:body", ns)
        assert body is not None
        # <w:sectPr> must be present at the end of <w:body> with page size and margins
        sect_pr = body[-1]
        assert sect_pr.tag == f"{w_ns}sectPr"
        assert sect_pr.find("w:pgSz", ns) is not None
        assert sect_pr.find("w:pgMar", ns) is not None

        # Headings and subheadings must carry <w:keepNext/>
        keep_next_paras = [p for p in body.findall("w:p", ns) if p.find("w:pPr/w:keepNext", ns) is not None]
        assert len(keep_next_paras) >= 2

        # Embedded \n converted to <w:br/>
        br_els = root.findall(".//w:br", ns)
        assert len(br_els) >= 2

        # Every <w:tbl> has <w:tblGrid> with <w:gridCol>, <w:tblHeader/> on row 0, <w:cantSplit/> on data rows
        tables = root.findall(".//w:tbl", ns)
        assert len(tables) == 1
        tbl = tables[0]
        tbl_grid = tbl.find("w:tblGrid", ns)
        assert tbl_grid is not None
        grid_cols = tbl_grid.findall("w:gridCol", ns)
        assert len(grid_cols) == 3
        col_widths = [int(gc.attrib[f"{w_ns}w"]) for gc in grid_cols]
        assert all(w > 0 for w in col_widths)
        assert sum(col_widths) > 8000

        trs = tbl.findall("w:tr", ns)
        assert trs[0].find("w:trPr/w:tblHeader", ns) is not None
        for data_tr in trs[1:]:
            assert data_tr.find("w:trPr/w:cantSplit", ns) is not None

        # Also validate every table in full executive brief .docx
        from validation.scenario_planner import build_scouting_brief_payload

        full_payload = build_scouting_brief_payload(
            technology_topic="In-situ Fluorinated Gel-Polymer QSE",
            track=TechTrack.QSE_LMB,
            shortlisted_papers=_make_sample_papers(),
            reality_audits=[_make_practical_qse_audit(), _make_lab_gap_qse_audit()],
            patent_summary=_make_sample_patent_summary(high_risk_claim=True),
            language="en",
        )
        full_docx = generate_scouting_brief_docx(full_payload)
        with zipfile.ZipFile(io.BytesIO(full_docx), "r") as zf:
            full_root = ET.fromstring(zf.read("word/document.xml"))
        full_body = full_root.find("w:body", ns)
        assert full_body is not None and full_body[-1].tag == f"{w_ns}sectPr"
        full_tables = full_root.findall(".//w:tbl", ns)
        assert len(full_tables) >= 5
        for t in full_tables:
            grid = t.find("w:tblGrid", ns)
            assert grid is not None
            gcols = grid.findall("w:gridCol", ns)
            rows = t.findall("w:tr", ns)
            assert len(gcols) == len(rows[0].findall("w:tc", ns))
            assert rows[0].find("w:trPr/w:tblHeader", ns) is not None
            for dr in rows[1:]:
                assert dr.find("w:trPr/w:cantSplit", ns) is not None
        # Verbatim PDF quote formats scientific units cleanly in .docx while protecting NCM811
        full_text = _extract_docx_text(full_docx)
        assert "The NMC811 cathode areal loading was controlled at 4.2 mAh cm⁻²." in full_text

    def test_b20_deduplicated_crossovers_in_docx_and_html(self) -> None:
        from export_engine import generate_scouting_brief_docx, generate_scouting_brief_html
        from validation.scenario_planner import build_scouting_brief_payload

        dup_crossovers = [
            PaperToPatentMatch(
                paper_id="W10",
                paper_title="Chloride-rich sulfide electrolyte paper A",
                matched_pi_or_institution="University of California San Diego",
                patent_family_id="FAM:WO2025106666A1",
                patent_pub_number="WO2025106666A1",
                patent_assignee="University of California",
                match_type="institution_assignee",
                fuzzy_score=82.8,
            ),
            PaperToPatentMatch(
                paper_id="W11",
                paper_title="Dry-film sulfide membrane paper B",
                matched_pi_or_institution="University of California San Diego",
                patent_family_id="FAM:WO2025106666A1",
                patent_pub_number="WO2025106666A1",
                patent_assignee="University of California",
                match_type="institution_assignee",
                fuzzy_score=82.8,
            ),
            PaperToPatentMatch(
                paper_id="W12",
                paper_title="Interface coating for argyrodite SSB paper C",
                matched_pi_or_institution="University of California San Diego",
                patent_family_id="FAM:WO2025106666A1",
                patent_pub_number="WO2025106666A1",
                patent_assignee="University of California",
                match_type="institution_assignee",
                fuzzy_score=82.8,
            ),
            PaperToPatentMatch(
                paper_id="W13",
                paper_title="Single crossover paper on gel electrolyte",
                matched_pi_or_institution="Prof. Lin Wang",
                patent_family_id="FAM:WO2024055555A1",
                patent_pub_number="WO2024055555A1",
                patent_assignee="Tsinghua University",
                match_type="inventor_pi",
                fuzzy_score=96.5,
            ),
        ]
        ps = _make_sample_patent_summary(high_risk_claim=False).model_copy(
            update={"paper_patent_crossovers": dup_crossovers}
        )

        # EN checks (verify crossover bullets are deduplicated, distinct from roadmap references)
        payload_en = build_scouting_brief_payload(
            technology_topic="Argyrodite SSB",
            track=TechTrack.SSB,
            patent_summary=ps,
            language="en",
        )
        docx_en = _extract_docx_text(generate_scouting_brief_docx(payload_en))
        html_en = generate_scouting_brief_html(payload_en)
        assert docx_en.count("University of California San Diego → University of California") == 1
        assert html_en.count("University of California San Diego</strong> &rarr; University of California") == 1
        assert "3 papers" in docx_en and "3 papers" in html_en
        assert "1 paper:" in docx_en and "1 paper:" in html_en
        assert "Chloride-rich sulfide electrolyte paper A" in docx_en
        assert "Single crossover paper on gel electrolyte" in html_en

        # ZH checks
        payload_zh = build_scouting_brief_payload(
            technology_topic="硫化物全固态电解质",
            track=TechTrack.SSB,
            patent_summary=ps,
            language="zh",
        )
        docx_zh = _extract_docx_text(generate_scouting_brief_docx(payload_zh))
        html_zh = generate_scouting_brief_html(payload_zh)
        assert docx_zh.count("University of California San Diego → University of California") == 1
        assert html_zh.count("University of California San Diego</strong> &rarr; University of California") == 1
        assert "3 篇论文，例如“Chloride-rich sulfide electrolyte paper A”" in docx_zh
        assert "3 篇论文，例如“Chloride-rich sulfide electrolyte paper A”" in html_zh
        assert "1 篇论文：“Single crossover paper on gel electrolyte”" in html_zh
        assert "评分 82.8%" in docx_zh and "评分 82.8%" in html_zh

        # ZH-HK checks
        payload_hk = build_scouting_brief_payload(
            technology_topic="硫化物全固態電解質",
            track=TechTrack.SSB,
            patent_summary=ps,
            language="zh-HK",
        )
        docx_hk = _extract_docx_text(generate_scouting_brief_docx(payload_hk))
        html_hk = generate_scouting_brief_html(payload_hk)
        assert docx_hk.count("University of California San Diego → University of California") == 1
        assert html_hk.count("University of California San Diego</strong> &rarr; University of California") == 1
        assert "3 篇論文，例如「Chloride-rich sulfide electrolyte paper A」" in docx_hk
        assert "3 篇論文，例如「Chloride-rich sulfide electrolyte paper A」" in html_hk
        assert "1 篇論文：「Single crossover paper on gel electrolyte」" in html_hk
        assert "評分 82.8%" in docx_hk and "評分 82.8%" in html_hk

    def test_b20_omitted_rows_render_em_dash_for_value_and_provenance(self) -> None:
        from export_engine import (
            generate_scouting_brief_docx,
            generate_scouting_brief_html,
            generate_scouting_brief_xlsx,
        )
        from validation.scenario_planner import build_scouting_brief_payload

        audit = _make_lab_gap_qse_audit()  # separator_thickness is OMITTED
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}

        for lang, status_expected, metric_expected, sheet_name in (
            ("en", "Omitted in Full Text", "Electrolyte / Separator Thickness", "3_Reality_Audit"),
            ("zh", "全文未报道", "电解质 / 隔膜厚度", "3_实用化条件审计"),
            ("zh-HK", "全文未報道", "電解質 / 隔膜厚度", "3_實用化條件審計"),
        ):
            payload = build_scouting_brief_payload(
                technology_topic="QSE Omission Test",
                track=TechTrack.QSE_LMB,
                reality_audits=[audit],
                language=lang,
            )

            # 1. .xlsx check
            sheets = _parse_xlsx_sheets(generate_scouting_brief_xlsx(payload))
            omitted_xlsx_rows = [r for r in sheets[sheet_name][1:] if r[4] == metric_expected]
            assert len(omitted_xlsx_rows) == 1
            assert omitted_xlsx_rows[0][5] == "—"  # Audited Value
            assert omitted_xlsx_rows[0][6] == status_expected  # Status
            assert omitted_xlsx_rows[0][7] == "—"  # Provenance

            # 2. .docx table row check (consolidated evidence table: [Ref, Metric, Value, Status, Provenance, Evidence])
            docx_bytes = generate_scouting_brief_docx(payload)
            with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
                root = ET.fromstring(zf.read("word/document.xml"))
            found_docx_row = False
            for tr in root.findall(".//w:tbl/w:tr", ns):
                cells = [
                    "".join(t.text or "" for t in tc.findall(".//w:t", ns))
                    for tc in tr.findall("w:tc", ns)
                ]
                if len(cells) >= 5 and cells[1] == metric_expected:
                    assert cells[2] == "—"
                    assert cells[3] == status_expected
                    assert cells[4] == "—"
                    found_docx_row = True
            assert found_docx_row

            # 3. .html row check
            import re

            html_doc = generate_scouting_brief_html(payload)
            row_m = re.search(
                r"<tr class='audit-row' data-status='omitted'>(.*?)</tr>",
                html_doc,
                re.DOTALL,
            )
            assert row_m is not None
            row_html = row_m.group(1)
            assert "<td>—</td>" in row_html
            assert row_html.count(status_expected) == 1

    def test_b20_html_print_css_and_zero_raw_unescaped_ampersands(self) -> None:
        import re

        from export_engine import generate_scouting_brief_html
        from validation.scenario_planner import build_scouting_brief_payload

        for lang in ("en", "zh", "zh-HK"):
            payload = build_scouting_brief_payload(
                technology_topic="Gel & Solid Electrolyte",
                track=TechTrack.QSE_LMB,
                shortlisted_papers=_make_sample_papers(),
                reality_audits=[_make_practical_qse_audit(), _make_lab_gap_qse_audit()],
                patent_summary=_make_sample_patent_summary(high_risk_claim=True),
                language=lang,
            )
            html_doc = generate_scouting_brief_html(payload)

            # @media print checks
            print_m = re.search(r"@media print\s*\{(.*?)\n\s*\}", html_doc, re.DOTALL)
            assert print_m is not None
            print_block = print_m.group(1)
            assert "print-color-adjust: exact" in print_block
            assert not re.search(r"section\.panel\s*\{[^}]*break-inside\s*:\s*avoid", print_block)
            assert ".audit-card" in print_block and "break-inside: avoid" in print_block

            # Zero raw unescaped '&' anywhere outside valid HTML entities and JS '&&'
            html_no_script = re.sub(r"<script>.*?</script>", "", html_doc, flags=re.DOTALL)
            raw_amps = re.findall(
                r"&(?!(?:amp|lt|gt|quot|#x27|#39|middot|times|rarr|ldquo|rdquo|nbsp);)",
                html_no_script,
            )
            assert raw_amps == [], f"Found raw unescaped '&' in {lang} HTML"

    def test_b23_csv_formula_injection_neutralized_and_cjk_xlsx_widths(self) -> None:
        from export_engine import generate_audit_comparison_csv, make_multi_sheet_xlsx

        # 1. CSV formula injection guard for =, +, -, @, \t, \r
        payloads = [
            "=CMD|' /C calc'!A0",
            "+1+2+cmd|' /C calc'!A0",
            "-2+3+cmd|' /C calc'!A0",
            "@SUM(1+1)*cmd|' /C calc'!A0",
            "\t=1+1",
            "\r=1+1",
            " =HYPERLINK(\"http://evil.example\")",
        ]
        reports = []
        for idx, dangerous_title in enumerate(payloads):
            rep = audit_manuscript(
                ExtractedExperimentalMetrics(
                    paper_id=f"=P{idx}",
                    document_title="Placeholder",
                    track=TechTrack.QSE_LMB,
                    areal_loading_mAh_cm2=3.5,
                )
            )
            # Bypass Pydantic whitespace stripping so raw leading \t / \r / space payloads reach CSV export
            rep = rep.model_copy(update={"document_title": dangerous_title})
            reports.append(rep)
        benign = _make_practical_qse_audit()
        reports.append(benign)

        csv_text = generate_audit_comparison_csv(reports)
        parsed = list(csv.reader(io.StringIO(csv_text)))
        headers = parsed[0]
        title_idx = headers.index("document_title")
        pid_idx = headers.index("paper_id")
        score_idx = headers.index("overall_readiness_score")

        for idx, dangerous_title in enumerate(payloads):
            row = parsed[1 + idx]
            assert row[title_idx] == f"'{dangerous_title}"
            assert row[pid_idx] == f"'=P{idx}"
            # Numeric score column must stay numeric (not prefixed with ')
            float(row[score_idx])

        benign_row = parsed[-1]
        assert not benign_row[title_idx].startswith("'")
        assert benign_row[title_idx] == benign.document_title

        # 2. CJK East-Asian wide char column widths in make_multi_sheet_xlsx
        xlsx_bytes = make_multi_sheet_xlsx(
            {
                "WidthTest": [
                    ["ASCII_12_CHR", "中文宽字符列标题测试文本"],
                    ["123456789012", "准固态凝胶聚合物电解质电芯"],
                ]
            }
        )
        with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as zf:
            sheet_root = ET.fromstring(zf.read("xl/worksheets/sheet1.xml"))
        ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        cols = sheet_root.findall(".//s:cols/s:col", ns)
        assert len(cols) == 2
        ascii_w = float(cols[0].attrib["width"])
        cjk_w = float(cols[1].attrib["width"])
        assert ascii_w == pytest.approx(16.0, abs=0.5)
        assert cjk_w >= 28.0, f"Expected wide CJK column width >= 28.0, got {cjk_w}"

    def test_b24_clean_pluralization_in_exports_and_claim1_analyzer(self) -> None:
        from export_engine import generate_scouting_brief_docx, generate_scouting_brief_html
        from models import ValidationGate
        from patents.analyzer import analyze_claim1
        from validation.scenario_planner import build_scouting_brief_payload

        # 1. Singular counts in EN exports (zero "(s)" or "(ies)")
        one_fam_ps = _make_sample_patent_summary(high_risk_claim=True).model_copy(
            update={
                "total_raw_records": 1,
                "unique_family_count": 1,
                "families": _make_sample_patent_summary().families[:1],
            }
        )
        one_gap_audit = audit_manuscript(
            ExtractedExperimentalMetrics(
                paper_id="W_ONE",
                document_title="One gap and one omission audit",
                track=TechTrack.QSE_LMB,
                areal_loading_mAh_cm2=4.0,
                reported_np_ratio=2.0,
                reported_ec_ratio_g_Ah=2.5,
                liquid_plasticizer_wt_pct=15.0,
                electrolyte_separator_thickness_um=None,  # 1 omission
                operating_temp_C=25.0,
                cell_format=CellFormat.COIN_FULL_CELL,  # 1 lab-gap
            )
        )
        payload = build_scouting_brief_payload(
            technology_topic="Singular Count Test",
            track=TechTrack.QSE_LMB,
            shortlisted_papers=_make_sample_papers()[:1],
            reality_audits=[one_gap_audit],
            patent_summary=one_fam_ps,
            language="en",
        )
        payload.validation_roadmap = ValidationRoadmap(
            technology_name="Singular Count Test",
            track=TechTrack.QSE_LMB,
            stage_1_gates=[
                ValidationGate(
                    gate_id="G1.1",
                    stage_number=1,
                    stage_name="Stage 1",
                    test_objective="Verify baseline",
                    target_metric="Thickness",
                    go_criterion="<= 50 um",
                    no_go_trigger="> 100 um",
                )
            ],
            overall_recommendation="Conditional Go",
        )

        docx_text = _extract_docx_text(generate_scouting_brief_docx(payload))
        html_doc = generate_scouting_brief_html(payload)

        assert "(s)" not in docx_text and "(ies)" not in docx_text
        assert "(s)" not in html_doc and "(ies)" not in html_doc
        assert "1 Lab-Gap" in docx_text and "1 Omission" in docx_text
        assert "1 Unique Family" in docx_text
        assert "1 High-Risk Claim 1 Alert" in docx_text
        assert "1 Staged Go/No-Go Gate" in docx_text
        assert "1 raw patent publication deduplicated to 1 Simple Family" in docx_text
        assert "<strong>1</strong> Simple Patent Family from <strong>1</strong> raw publication record." in html_doc

        # 2. Claim 1 analyzer pluralization ("1 composition element" vs "2+ composition elements")
        claim_one = (
            "1. A solid electrolyte comprising a fluorinated polymer, a LiFSI lithium salt, "
            "and a ceramic filler having 10 to 30 wt% salt and 20 to 40 um thickness."
        )
        card_one = analyze_claim1(claim_one, patent_number="US1", assignee="Sample Corp")
        assert "1 composition element" in (card_one.design_around_notes or "")
        assert "1 composition elements" not in (card_one.design_around_notes or "")
        assert "1 numerical ranges" not in (card_one.design_around_notes or "")

        claim_multi = (
            "1. A solid electrolyte comprising: (a) a fluorinated polymer matrix; "
            "(b) a LiFSI lithium salt; and (c) a ceramic oxide filler having 10 to 30 wt% salt "
            "and 20 to 40 um thickness."
        )
        card_multi = analyze_claim1(claim_multi, patent_number="US2", assignee="Sample Corp")
        assert "1 composition elements" not in (card_multi.design_around_notes or "")
        assert "composition elements" in (card_multi.design_around_notes or "")

    def test_english_brief_exports_use_plain_english_abstract_screened_labels(self) -> None:
        from export_engine import (
            generate_scouting_brief_docx,
            generate_scouting_brief_html,
            generate_scouting_brief_xlsx,
        )
        from validation.scenario_planner import build_scouting_brief_payload

        # Include one paper with an extraction that has no headline/tech text so fallback label fires
        papers = _make_sample_papers()
        bare_paper = PaperRecord(
            paper_id="W1003",
            title="Plain-English Export Label Paper",
            authors=["A. First", "Prof. B. Senior"],
            last_author_pi="Prof. B. Senior",
            institutions=["MIT"],
            countries=["US"],
            year=2025,
            venue="Joule",
            abstract="Abstract screened with no explicit headline claim populated.",
            citation_count=10,
            shortlisted=True,
        )
        bare_entry = LiteratureScoutEntry(
            paper=bare_paper,
            extraction=Tier1AbstractExtraction(paper_id="W1003", relevance_score=7.8),
            shortlisted=True,
        )
        payload_en = build_scouting_brief_payload(
            technology_topic="In-situ Fluorinated Gel-Polymer QSE",
            track=TechTrack.QSE_LMB,
            shortlisted_papers=[*papers, bare_entry],
            reality_audits=[_make_practical_qse_audit()],
            patent_summary=_make_sample_patent_summary(high_risk_claim=False),
            language="en",
        )

        docx_text = _extract_docx_text(generate_scouting_brief_docx(payload_en))
        html_text = generate_scouting_brief_html(payload_en)
        xlsx_sheets = _parse_xlsx_sheets(generate_scouting_brief_xlsx(payload_en))
        xlsx_flat = " ".join(
            " ".join(row) for rows in xlsx_sheets.values() for row in rows
        )

        assert "Abstract-screened frontier papers" in docx_text
        assert "Abstract screened" in docx_text

        for blob in (docx_text, html_text, xlsx_flat):
            low = blob.lower()
            assert "tier 1" not in low
            assert "tier 2" not in low
            assert "abstract triaged" not in low
            assert "abstract-triaged" not in low

        # Verify finalized Chinese (zh & zh-HK) export labels
        payload_zh = self._build_zh_payload()
        zh_docx_text = _extract_docx_text(generate_scouting_brief_docx(payload_zh))
        assert "经摘要筛选的前沿论文" in zh_docx_text

        payload_hk = self._build_zh_hk_payload()
        hk_docx_text = _extract_docx_text(generate_scouting_brief_docx(payload_hk))
        assert "經摘要篩選的前沿論文" in hk_docx_text




