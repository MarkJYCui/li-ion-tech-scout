"""
Unit & end-to-end integration tests for offline Demo Mode bundles (`demo_qse` & `demo_ssb`)
and `samples/demo_loader.py` — verifying 100% real OpenAlex literature, real audited PDFs,
real Lens.org H01M 10/0565 & H01M 10/0562 patents, and real published Claim 1 samples.
"""

from __future__ import annotations

import csv
import io
import zipfile

import pytest

from export_engine import (
    export_scouting_brief_bundle,
    generate_scouting_brief_docx,
    generate_scouting_brief_html,
    generate_scouting_brief_xlsx,
)
from models import (
    ApplicationScenario,
    AssigneeCategory,
    AuditStatus,
    TechTrack,
    ValueProvenance,
)
from patents.analyzer import identify_whitespace_opportunities
from patents.parser import (
    detect_patent_source_format,
    is_lens_id_patent_url,
    normalize_publication_number,
)
from samples.demo_loader import (
    AVAILABLE_DEMO_BUNDLES,
    DEMO_QSE_ID,
    DEMO_SSB_ID,
    list_demo_bundles,
    load_demo_bundle,
    load_demo_claim1_samples,
    load_demo_fulltext_examples,
    load_demo_literature,
    load_demo_meta,
    load_demo_patent_csv_path,
    load_demo_patent_landscape,
    load_demo_patents,
    resolve_demo_bundle_id,
)
from scouting.reality_audit import get_applicable_metrics, get_benchmark_profile


# =============================================================================
# 1. Discovery, Metadata & Alias Resolution
# =============================================================================


class TestDemoDiscoveryAndMetadata:
    def test_list_demo_bundles_returns_primary_qse_then_secondary_ssb(self) -> None:
        metas = list_demo_bundles()
        assert [m.bundle_id for m in metas] == [DEMO_QSE_ID, DEMO_SSB_ID]
        assert metas[0].track == TechTrack.QSE_LMB
        assert metas[0].is_primary is True
        assert metas[1].track == TechTrack.SSB
        assert metas[1].is_primary is False

        for meta in metas:
            assert meta.get_title("en") != meta.get_title("zh")
            assert meta.get_title("zh-HK") and meta.get_title("zh-HK") != meta.get_title("zh")
            assert meta.get_topic("en") != meta.get_topic("zh")
            assert meta.get_topic("zh-HK") and meta.get_topic("zh-HK") != meta.get_topic("zh")
            assert meta.get_description("en")
            assert meta.get_description("zh")
            assert meta.get_description("zh-HK") and meta.get_description("zh-HK") != meta.get_description("zh")
            # Fallback to zh when *_zh_hk is omitted on custom metadata instances
            no_hk = meta.model_copy(
                update={"title_zh_hk": "", "topic_zh_hk": "", "description_zh_hk": ""}
            )
            assert no_hk.get_title("zh-HK") == meta.title_zh
            assert no_hk.get_topic("zh-HK") == meta.topic_zh
            assert no_hk.get_description("zh-HK") == meta.description_zh
            assert meta.default_query.keywords
            assert len(meta.default_ipc_presets) >= 2
            assert "patents_google_csv" not in meta.files

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("demo_qse", DEMO_QSE_ID),
            ("qse", DEMO_QSE_ID),
            ("QSE_LMB", DEMO_QSE_ID),
            ("quasi-solid", DEMO_QSE_ID),
            (TechTrack.QSE_LMB, DEMO_QSE_ID),
            ("demo_ssb", DEMO_SSB_ID),
            ("ssb", DEMO_SSB_ID),
            ("sulfide", DEMO_SSB_ID),
            (TechTrack.SSB, DEMO_SSB_ID),
        ],
    )
    def test_resolve_demo_bundle_id_aliases(self, raw, expected: str) -> None:
        assert resolve_demo_bundle_id(raw) == expected

    def test_resolve_demo_bundle_id_rejects_unknown(self) -> None:
        with pytest.raises(ValueError):
            resolve_demo_bundle_id("unknown_track")
        with pytest.raises(ValueError):
            resolve_demo_bundle_id(TechTrack.CONVENTIONAL_LI)

    @pytest.mark.parametrize("bundle_id", AVAILABLE_DEMO_BUNDLES)
    def test_all_declared_bundle_files_exist_and_google_demo_removed(self, bundle_id: str) -> None:
        meta = load_demo_meta(bundle_id)
        csv_path = load_demo_patent_csv_path(meta.bundle_id, source_format="lens")
        assert csv_path.is_file()
        assert csv_path.stat().st_size > 100_000
        assert not (csv_path.parent / "patents_google.csv").exists()

        with pytest.raises(ValueError):
            load_demo_patent_csv_path(meta.bundle_id, source_format="google_patents")


# =============================================================================
# 2. Tab 1 Real OpenAlex Literature & Lab Metadata Quality
# =============================================================================


class TestDemoLiteratureMetadata:
    @pytest.mark.parametrize("bundle_id", AVAILABLE_DEMO_BUNDLES)
    def test_real_openalex_literature_has_global_lab_diversity_and_zero_clutter(
        self, bundle_id: str
    ) -> None:
        entries = load_demo_literature(bundle_id)
        assert 12 <= len(entries) <= 15

        countries = {c for e in entries for c in e.paper.countries}
        institutions = {inst for e in entries for inst in e.paper.institutions}
        years = {e.paper.year for e in entries if e.paper.year is not None}
        shortlisted = [e for e in entries if e.shortlisted]

        assert len(countries) >= 5
        assert len(institutions) >= 8
        assert min(years) <= 2021
        assert max(years) >= 2025
        assert len(shortlisted) == 4

        omitted_optional_found = False
        for entry in entries:
            assert entry.paper.paper_id.startswith("W")
            assert entry.paper.doi and entry.paper.doi.startswith("10.")
            assert entry.paper.source_api == "openalex"
            assert entry.paper.abstract and len(entry.paper.abstract) > 100
            assert entry.paper.last_author_pi
            assert entry.extraction is not None
            assert entry.extraction.paper_id == entry.paper.paper_id
            assert 0.0 < entry.extraction.relevance_score <= 10.0

            reported = entry.extraction.reported_fields()
            for val in reported.values():
                assert "not reported" not in str(val).lower()
                assert str(val).strip().lower() != "n/a"
            if len(reported) < 6:
                omitted_optional_found = True

        assert omitted_optional_found is True

    @pytest.mark.parametrize("bundle_id", AVAILABLE_DEMO_BUNDLES)
    def test_fulltext_examples_link_to_shortlisted_literature(self, bundle_id: str) -> None:
        entries = load_demo_literature(bundle_id)
        shortlisted_ids = {e.paper.paper_id for e in entries if e.shortlisted}
        examples = load_demo_fulltext_examples(bundle_id)
        assert len(examples) == 4
        for ex in examples:
            assert ex.paper_id in shortlisted_ids


# =============================================================================
# 3. Tab 2 Real Audited Full-Text Practical Examples
# =============================================================================


class TestDemoRealityAuditExamples:
    def test_qse_real_audited_examples_cover_practical_derived_lab_gap_and_omission(self) -> None:
        examples = {ex.example_id: ex for ex in load_demo_fulltext_examples(DEMO_QSE_ID)}
        expected_metrics = set(get_applicable_metrics(TechTrack.QSE_LMB))
        assert "stack_pressure" not in expected_metrics

        for ex in examples.values():
            report = ex.audit_report
            assert report.track == TechTrack.QSE_LMB
            audited_keys = {item.metric_key for item in report.scorecard}
            assert audited_keys == expected_metrics
            assert len(ex.metrics.evidence_quotes) >= 8
            notes = ex.metrics.extraction_notes or ""
            assert "pdfplumber" in notes
            assert "references_stripped=True" in notes
            assert ex.metrics.electrode_diameter_mm != 20.0
            assert ex.metrics.electrolyte_density_g_mL != 3.4
            assert ex.metrics.stack_pressure_MPa != 300.0
            assert ex.metrics.li_foil_thickness_um != 1.2
            for ev in ex.metrics.evidence_quotes:
                assert "with4Åmolecularsieves" not in ev.quote
                assert "yticapac" not in ev.quote.lower()

        # 1. Broad-temp (-40 C) fluorinated QSE pouch (Nat. Commun. 2025)
        pouch = examples["qse_natcomm_2025_fluorinated_pouch"]
        pouch_map = {item.metric_key: item for item in pouch.audit_report.scorecard}
        assert pouch.audit_report.practical_count >= 4
        assert pouch.audit_report.lab_gap_count == 0
        assert pouch_map["np_ratio"].status == AuditStatus.PRACTICAL
        assert pouch_map["ec_ratio"].status == AuditStatus.PRACTICAL
        assert pouch_map["separator_thickness"].status == AuditStatus.PRACTICAL
        assert pouch_map["operating_temp"].status == AuditStatus.PRACTICAL
        assert pouch_map["cell_format"].status == AuditStatus.BORDERLINE
        assert pouch.metrics.electrode_diameter_mm == 12.0
        assert pouch.metrics.electrolyte_density_g_mL is None
        assert pouch.metrics.anode_free is False
        assert pouch.metrics.cold_test_temp_C == -40.0

        # 2. Low-temp (-20 C) QSE (Nat. Commun. 2023) -> triggers Derived First-Principles N/P = 4.12
        lowtemp = examples["qse_natcomm_2023_lowtemp_derived_np"]
        lt_map = {item.metric_key: item for item in lowtemp.audit_report.scorecard}
        assert lt_map["areal_loading"].status == AuditStatus.BORDERLINE
        assert lt_map["np_ratio"].provenance == ValueProvenance.DERIVED_FIRST_PRINCIPLES
        assert lt_map["np_ratio"].value_numeric == pytest.approx(4.12, abs=0.05)
        assert lt_map["np_ratio"].status == AuditStatus.BORDERLINE
        assert lowtemp.metrics.electrode_diameter_mm is None
        assert lowtemp.metrics.cold_test_temp_C == -20.0

        # 3. Garnet quasi-solid 60 C coin cell (Nat. Commun. 2022) -> Confirmed Lab-Gaps
        garnet = examples["qse_natcomm_2022_garnet_lab_gap"].audit_report
        garnet_map = {item.metric_key: item for item in garnet.scorecard}
        assert garnet.lab_gap_count >= 3
        assert garnet_map["areal_loading"].status == AuditStatus.LAB_GAP
        assert garnet_map["operating_temp"].status == AuditStatus.LAB_GAP
        assert garnet_map["cell_format"].status == AuditStatus.LAB_GAP
        assert examples["qse_natcomm_2022_garnet_lab_gap"].metrics.stack_pressure_MPa is None

        # 4. Ion-bridging polyether QSE (Nat. Commun. 2025) -> 4 Ah pouch + Omission transparency flags
        polyether = examples["qse_natcomm_2025_ion_bridging_polyether"].audit_report
        poly_map = {item.metric_key: item for item in polyether.scorecard}
        assert polyether.omitted_count >= 3
        assert polyether.lab_gap_count == 0
        assert poly_map["np_ratio"].status == AuditStatus.PRACTICAL
        assert poly_map["operating_temp"].status == AuditStatus.PRACTICAL
        assert poly_map["cell_format"].status == AuditStatus.PRACTICAL
        assert poly_map["ec_ratio"].status == AuditStatus.OMITTED

    def test_ssb_real_audited_examples_cover_stack_pressure_gaps_and_omissions(
        self,
    ) -> None:
        examples = {ex.example_id: ex for ex in load_demo_fulltext_examples(DEMO_SSB_ID)}
        expected_metrics = set(get_applicable_metrics(TechTrack.SSB))
        assert "stack_pressure" in expected_metrics
        assert "ec_ratio" not in expected_metrics
        assert "liquid_plasticizer" not in expected_metrics

        for ex in examples.values():
            report = ex.audit_report
            assert report.track == TechTrack.SSB
            assert {item.metric_key for item in report.scorecard} == expected_metrics
            assert len(ex.metrics.evidence_quotes) >= 6
            notes = ex.metrics.extraction_notes or ""
            assert "pdfplumber" in notes
            assert "references_stripped=True" in notes
            for ev in ex.metrics.evidence_quotes:
                assert "with4Åmolecularsieves" not in ev.quote
                assert "yticapac" not in ev.quote.lower()

        # 1. Interface design (Nature 2023) -> 7.64 mAh/cm2 Practical, 2.5 MPa stack pressure (Borderline), Symmetric cell (Lab-Gap)
        iface = examples["ssb_nature_2023_interface_design"].audit_report
        iface_map = {item.metric_key: item for item in iface.scorecard}
        assert iface_map["stack_pressure"].status == AuditStatus.BORDERLINE
        assert iface_map["stack_pressure"].value_numeric == pytest.approx(2.5, abs=0.05)
        assert iface_map["areal_loading"].status == AuditStatus.PRACTICAL
        assert iface_map["areal_loading"].value_numeric == pytest.approx(7.64, abs=0.05)
        assert iface_map["cell_format"].status == AuditStatus.LAB_GAP

        # 2. Ductile SEI (Nature 2025) -> 5.0 mAh/cm2 & N/P 2.43 Practical, -30 C cold demo, Coin Full Cell Lab-Gap
        ductile = examples["ssb_nature_2025_ductile_sei"]
        duct_map = {item.metric_key: item for item in ductile.audit_report.scorecard}
        assert duct_map["areal_loading"].status == AuditStatus.PRACTICAL
        assert duct_map["np_ratio"].status == AuditStatus.PRACTICAL
        assert duct_map["cell_format"].status == AuditStatus.LAB_GAP
        assert ductile.metrics.cold_test_temp_C == -30.0

        # 3. Dielectric composite (Nat. Nanotechnol. 2023) -> Single-layer Pouch Borderline, clean non-leaked Omissions
        diel_ex = examples["ssb_natnano_2023_dielectric_composite"]
        diel = diel_ex.audit_report
        diel_map = {item.metric_key: item for item in diel.scorecard}
        assert diel_ex.metrics.anode_free is False
        assert diel_map["np_ratio"].status == AuditStatus.OMITTED
        assert diel_map["cell_format"].status == AuditStatus.BORDERLINE
        assert diel.omitted_count >= 3

        # 4. Melt infiltration (Nat. Mater. 2021) -> 15 um Practical, 60 C & Coin Cell Lab-Gap
        melt = examples["ssb_natmater_2021_melt_infiltration"].audit_report
        melt_map = {item.metric_key: item for item in melt.scorecard}
        assert melt_map["separator_thickness"].status == AuditStatus.PRACTICAL
        assert melt_map["operating_temp"].status == AuditStatus.LAB_GAP
        assert melt_map["cell_format"].status == AuditStatus.LAB_GAP

    def test_custom_editable_benchmark_profile_recalculates_demo_scorecard(self) -> None:
        relaxed_ssb = get_benchmark_profile(
            TechTrack.SSB,
            overrides={"stack_pressure_practical_max_MPa": 3.0},
        )
        examples = {
            ex.example_id: ex
            for ex in load_demo_fulltext_examples(DEMO_SSB_ID, benchmark_profile=relaxed_ssb)
        }
        iface_map = {
            item.metric_key: item
            for item in examples["ssb_nature_2023_interface_design"].audit_report.scorecard
        }
        assert iface_map["stack_pressure"].status == AuditStatus.PRACTICAL


# =============================================================================
# 4. Tab 3 Real Lens.org Patent CSVs & Published Claim 1 Samples
# =============================================================================


class TestDemoPatentDatasetsAndAnalyzer:
    @pytest.mark.parametrize("bundle_id", AVAILABLE_DEMO_BUNDLES)
    def test_real_lens_csv_format_alignment_and_exact_urls(self, bundle_id: str) -> None:
        lens_path = load_demo_patent_csv_path(bundle_id, source_format="lens")

        with lens_path.open("r", encoding="utf-8-sig") as fh:
            rows = list(csv.reader(fh))
        header_len = len(rows[0])
        assert len(rows) == 101  # header + 100 real Lens.org patent records
        assert all(len(r) == header_len for r in rows[1:] if r)

        assert detect_patent_source_format(lens_path) == "lens"
        lens_records = load_demo_patents(bundle_id, source_format="lens")
        assert len(lens_records) == 100
        assert all(r.source_format == "lens" for r in lens_records)

        # Every bundled Lens.org CSV record upgrades legacy Lens-ID links into
        # working https://www.lens.org/lens/patent/<JURIS>_<DOCNUM>_<KIND> URLs
        with lens_path.open("r", encoding="utf-8-sig", newline="") as fh:
            expected_by_pub = {
                normalize_publication_number(row["Display Key"]): (
                    "https://www.lens.org/lens/patent/"
                    + row["Display Key"].strip().replace(" ", "_").replace("/", "_")
                )
                for row in csv.DictReader(fh)
            }
        for rec in lens_records:
            assert rec.patent_url is not None
            assert rec.patent_url.startswith("https://www.lens.org/lens/patent/")
            assert not is_lens_id_patent_url(rec.patent_url)
            assert "?q=" not in rec.patent_url and "/search/" not in rec.patent_url
            assert rec.patent_url == expected_by_pub[rec.publication_number]

        by_pub = {rec.publication_number: rec.patent_url for rec in lens_records}
        if bundle_id == DEMO_QSE_ID:
            assert by_pub["US11735767B2"] == "https://www.lens.org/lens/patent/US_11735767_B2"
            assert by_pub["US20250357535A1"] == "https://www.lens.org/lens/patent/US_2025_0357535_A1"
            assert by_pub["WO2023008970A1"] == "https://www.lens.org/lens/patent/WO_2023_008970_A1"
            assert by_pub["HUE071924T2"] == "https://www.lens.org/lens/patent/HU_E071924_T2"
        elif bundle_id == DEMO_SSB_ID:
            assert by_pub["US11682790B2"] == "https://www.lens.org/lens/patent/US_11682790_B2"
            assert by_pub["US20230299334A1"] == "https://www.lens.org/lens/patent/US_2023_0299334_A1"

    def test_qse_real_patent_landscape_dedup_normalization_and_crossovers(self) -> None:
        summary = load_demo_patent_landscape(DEMO_QSE_ID, source_format="lens")

        assert summary.total_raw_records == 100
        assert summary.unique_family_count < summary.total_raw_records
        assert summary.unique_family_count >= 50

        # LG Chem + LG Energy Solution + LG New Energy all normalize to LG Energy Solution
        by_assignee = {f.normalized_assignee for f in summary.families}
        assert {"LG Energy Solution", "CATL", "SK On", "General Motors", "Tsinghua University"}.issubset(
            by_assignee
        )
        assert "Lg New Energy Co Ltd" not in by_assignee
        lges_fams = [f for f in summary.families if f.normalized_assignee == "LG Energy Solution"]
        assert len(lges_fams) >= 16

        # All 4 organization buckets represented
        for cat in (
            AssigneeCategory.CELL_MAKER.value,
            AssigneeCategory.AUTO_OEM.value,
            AssigneeCategory.UNIVERSITY_INSTITUTE.value,
            AssigneeCategory.MATERIAL_STARTUP.value,
        ):
            assert summary.assignee_category_counts.get(cat, 0) >= 2

        # White-space matrix populated and has actionable opportunities
        assert summary.whitespace_matrix
        opportunities = identify_whitespace_opportunities(summary.whitespace_matrix)
        assert len(opportunities) >= 4

        # Genuine real-world PI & institution crossovers
        pi_matches = {
            (m.matched_pi_or_institution, m.patent_assignee)
            for m in summary.paper_patent_crossovers
            if m.match_type == "inventor_pi"
        }
        assert ("Weidong Zhou", "Univ Beijing Chem Tech") in pi_matches
        assert ("Konstantinos Gerasopoulos", "Univ Johns Hopkins") in pi_matches
        assert ("Zhumabay Bakenov", "Autonomous Organization of Education Nazarbayev Univ") in pi_matches

        inst_matches = {
            (m.matched_pi_or_institution, m.patent_assignee)
            for m in summary.paper_patent_crossovers
            if m.match_type == "institution_assignee"
        }
        assert ("Johns Hopkins University", "Univ Johns Hopkins") in inst_matches
        assert ("Beijing University of Chemical Technology", "Univ Beijing Chem Tech") in inst_matches
        assert ("Tsinghua University", "Tsinghua University") in inst_matches

    def test_ssb_real_patent_landscape_dedup_normalization_and_crossovers(self) -> None:
        summary = load_demo_patent_landscape(DEMO_SSB_ID, source_format="lens")

        assert summary.total_raw_records == 100
        assert summary.unique_family_count < summary.total_raw_records
        assert summary.unique_family_count >= 60

        by_assignee = {f.normalized_assignee for f in summary.families}
        assert {"Idemitsu Kosan", "Samsung SDI", "Toyota", "Mitsui Kinzoku", "Solid Power"}.issubset(
            by_assignee
        )

        # All 4 organization buckets represented
        for cat in (
            AssigneeCategory.CELL_MAKER.value,
            AssigneeCategory.AUTO_OEM.value,
            AssigneeCategory.UNIVERSITY_INSTITUTE.value,
            AssigneeCategory.MATERIAL_STARTUP.value,
        ):
            assert summary.assignee_category_counts.get(cat, 0) >= 2

        # Genuine real-world PI & institution crossovers
        pi_matches = {
            (m.matched_pi_or_institution, m.patent_assignee)
            for m in summary.paper_patent_crossovers
            if m.match_type == "inventor_pi"
        }
        assert ("Xiayin Yao", "Chinese Academy of Sciences") in pi_matches
        assert ("Liangbing Hu", "University of Maryland") in pi_matches
        assert ("Jiangping Tu", "Zhejiang University") in pi_matches
        assert ("Hongli Zhu", "Univ Northeastern") in pi_matches
        assert ("Raphaële J. Clément", "University of California") in pi_matches

        inst_matches = {
            (m.matched_pi_or_institution, m.patent_assignee)
            for m in summary.paper_patent_crossovers
            if m.match_type == "institution_assignee"
        }
        assert ("Zhejiang University", "Zhejiang University") in inst_matches
        assert ("Northeastern University", "Univ Northeastern") in inst_matches

    def test_real_claim1_samples_produce_structured_review_cards(self) -> None:
        qse_samples = load_demo_claim1_samples(DEMO_QSE_ID)
        assert [s.patent_number for s in qse_samples] == ["US11735767B2", "US20250357535A1"]
        assert qse_samples[0].review_card.assignee == "LG Energy Solution"
        assert qse_samples[1].review_card.assignee == "CATL"
        for s in qse_samples:
            assert len(s.claim_text) > 150
            assert len(s.review_card.core_composition_bounds) >= 1
            assert s.review_card.design_around_notes

        ssb_samples = load_demo_claim1_samples(DEMO_SSB_ID)
        assert [s.patent_number for s in ssb_samples] == ["US11682790B2", "US20230299334A1"]
        assert ssb_samples[0].review_card.assignee == "Samsung SDI"
        assert ssb_samples[1].review_card.assignee == "Toyota"
        # Samsung SDI US11682790B2 has explicit molar ratios & room-temp conductivity claim
        assert len(ssb_samples[0].review_card.numerical_ranges_claimed) >= 3
        assert len(ssb_samples[0].review_card.unverified_performance_claims) >= 1
        # Toyota US20230299334A1 is a broad open-ended argyrodite claim -> high FTO risk
        assert ssb_samples[1].review_card.risk_level == "high"


# =============================================================================
# 5. End-to-End Demo Bundle Loading & Executive Brief Exports
# =============================================================================


class TestEndToEndDemoBundlesAndExports:
    def test_load_demo_bundle_qse_en_and_export_all_formats(self) -> None:
        bundle = load_demo_bundle(DEMO_QSE_ID, lang="en")
        assert bundle.meta.bundle_id == DEMO_QSE_ID
        assert len(bundle.literature_entries) == 14
        assert len(bundle.shortlisted_entries) == 4
        assert len(bundle.reality_audits) == 4
        assert bundle.patent_summary.unique_family_count >= 50
        assert len(bundle.scenario_matches) == 4
        assert len(bundle.validation_roadmap.all_gates()) >= 6

        # QSE with -40 C cold demo scores strongly on Sub-Zero Extreme Cold
        scores_by_scenario = {s.scenario: s.fit_score for s in bundle.scenario_matches}
        assert scores_by_scenario[ApplicationScenario.SUBZERO_EXTREME_COLD] >= 65.0
        assert all(0.0 <= score <= 100.0 for score in scores_by_scenario.values())

        # End-to-end export smoke test (.docx, .xlsx, .html)
        docx_bytes = generate_scouting_brief_docx(bundle.brief_payload)
        xlsx_bytes = generate_scouting_brief_xlsx(bundle.brief_payload)
        html_str = generate_scouting_brief_html(bundle.brief_payload)
        exported_bundle = export_scouting_brief_bundle(bundle.brief_payload)
        assert set(exported_bundle["filenames"].keys()) == {"docx", "xlsx", "html"}

        with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
            assert "word/document.xml" in zf.namelist()
        with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
            assert "xl/workbook.xml" in zf.namelist()
            sheet4_xml = zf.read("xl/worksheets/sheet4.xml").decode("utf-8")
            assert "https://www.lens.org/lens/patent/US_11735767_B2" in sheet4_xml
            assert "https://www.lens.org/lens/patent/US_2025_0357535_A1" in sheet4_xml
            assert "https://lens.org/" not in sheet4_xml
        assert "<!DOCTYPE html>" in html_str
        assert "Quasi-Solid" in html_str

    def test_load_demo_bundle_ssb_zh_and_export_all_formats(self) -> None:
        bundle = load_demo_bundle(DEMO_SSB_ID, lang="zh")
        assert bundle.meta.bundle_id == DEMO_SSB_ID
        assert bundle.brief_payload.language == "zh"
        assert len(bundle.literature_entries) == 15
        assert len(bundle.shortlisted_entries) == 4
        assert len(bundle.reality_audits) == 4
        assert bundle.patent_summary.unique_family_count >= 60
        assert len(bundle.scenario_matches) == 4
        assert len(bundle.validation_roadmap.all_gates()) >= 6

        # Roadmap must link to SSB stack pressure / Claim 1 IP flags (localized in ZH)
        gate_links = " ".join(
            g.linked_gap_or_omission or "" for g in bundle.validation_roadmap.all_gates()
        )
        assert "堆叠压力" in gate_links
        assert "权利要求 1" in gate_links or "专利" in gate_links

        docx_bytes = generate_scouting_brief_docx(bundle.brief_payload)
        xlsx_bytes = generate_scouting_brief_xlsx(bundle.brief_payload)
        html_str = generate_scouting_brief_html(bundle.brief_payload)
        exported_bundle = export_scouting_brief_bundle(bundle.brief_payload)
        assert set(exported_bundle["filenames"].keys()) == {"docx", "xlsx", "html"}

        with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
            assert "word/document.xml" in zf.namelist()
        with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
            assert "xl/workbook.xml" in zf.namelist()
            sheet4_xml = zf.read("xl/worksheets/sheet4.xml").decode("utf-8")
            assert "https://www.lens.org/lens/patent/US_11682790_B2" in sheet4_xml
            assert "https://www.lens.org/lens/patent/US_2023_0299334_A1" in sheet4_xml
            assert "https://lens.org/" not in sheet4_xml
        assert "<!DOCTYPE html>" in html_str
        assert "硫化物" in html_str

    @pytest.mark.parametrize("bundle_id", AVAILABLE_DEMO_BUNDLES)
    def test_regenerated_sample_briefs_and_localized_demo_metadata_hygiene(
        self, bundle_id: str
    ) -> None:
        import html as html_lib
        import re
        import xml.etree.ElementTree as ET
        from chem_format import format_chem_text
        from samples.demo_loader import SAMPLES_DIR

        meta = load_demo_meta(bundle_id)
        assert "(QSE)" not in meta.title_zh and "(SSB)" not in meta.title_zh
        assert "(QSE)" not in meta.title_zh_hk and "(SSB)" not in meta.title_zh_hk
        assert "堆压" not in meta.topic_zh and "堆压" not in meta.description_zh
        assert "堆壓" not in meta.topic_zh_hk and "堆壓" not in meta.description_zh_hk
        if bundle_id == DEMO_SSB_ID:
            assert "硫银锗矿" in meta.topic_zh
            assert "硫银锗矿" in meta.description_zh
            assert "硫銀鍺礦" in meta.topic_zh_hk
            assert "硫銀鍺礦" in meta.description_zh_hk
            assert "银锗矿" not in meta.topic_zh.replace("硫银锗矿", "")
            assert "银锗矿" not in meta.description_zh.replace("硫银锗矿", "")

        examples = load_demo_fulltext_examples(bundle_id)
        formatted_json_quotes = {
            format_chem_text(ev.quote) for ex in examples for ev in ex.metrics.evidence_quotes
        }
        for ex in examples:
            assert "堆压" not in ex.label_zh
            assert "全文缺失" not in ex.label_zh
            assert "实证实验室-产业差距" not in ex.label_zh
            assert ex.label_zh_hk
            assert ex.get_label("zh-HK") == ex.label_zh_hk
            assert ex.get_label("zh") == ex.label_zh
            assert ex.get_label("en") == ex.label_en
            assert ex.label_zh_hk != ex.label_zh
            # Fallback to zh when label_zh_hk is omitted
            assert ex.model_copy(update={"label_zh_hk": ""}).get_label("zh-HK") == ex.label_zh

        docx_path = SAMPLES_DIR / f"{bundle_id}_executive_scouting_brief.docx"
        html_path = SAMPLES_DIR / f"{bundle_id}_executive_scouting_brief.html"
        assert docx_path.is_file() and html_path.is_file()

        html_str = html_path.read_text(encoding="utf-8")
        html_no_script = re.sub(r"<script\b[^>]*>.*?</script>", "", html_str, flags=re.S | re.I)
        assert not re.search(r"&(?!#(?:\d+|x[0-9a-fA-F]+);|[A-Za-z][A-Za-z0-9]+;)", html_no_script)
        assert not re.search(r"Siemens per cent\b(?!imeter)", html_str)

        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        with zipfile.ZipFile(docx_path, "r") as zf:
            doc_root = ET.fromstring(zf.read("word/document.xml"))
        tables = doc_root.findall(".//w:tbl", ns)
        assert len(tables) >= 5
        for tbl in tables:
            assert tbl.find("w:tblGrid", ns) is not None
            trs = tbl.findall("w:tr", ns)
            assert trs[0].find("w:trPr/w:tblHeader", ns) is not None
            for tr in trs:
                cells = ["".join(t.text or "" for t in tc.findall(".//w:t", ns)) for tc in tr.findall("w:tc", ns)]
                assert sum(1 for c in cells if "Omitted in Full Text" in c) <= 1

        docx_text = "\n".join(
            "".join(t.text or "" for t in p.findall(".//w:t", ns))
            for p in doc_root.findall(".//w:p", ns)
        )
        assert not re.search(r"Siemens per cent\b(?!imeter)", docx_text)

        # Zero duplicate crossover bullets
        crossover_lis = re.findall(r"<li>(.*?&rarr;.*?)</li>", html_str, flags=re.S)
        assert len(crossover_lis) == len(set(crossover_lis))

        # Verbatim PDF quotes in regenerated HTML render formatted subscripts/superscripts cleanly
        html_quotes = [
            html_lib.unescape(m)
            for m in re.findall(r"<blockquote>&ldquo;(.*?)&rdquo;</blockquote>", html_str, flags=re.S)
        ]
        assert len(html_quotes) >= 6
        for q in html_quotes:
            assert q in formatted_json_quotes or all(
                part in formatted_json_quotes for part in q.split(" | ")
            )
        joined_quotes = "\n".join(html_quotes)
        if bundle_id == DEMO_QSE_ID:
            assert "Li₇La₃Zr₀.₄Hf₀.₄Sn₀.₄Sc₀.₄Ta₀.₄O₁₂" in joined_quotes
            assert "LiNi₁/₃Co₁/₃Mn₁/₃O₂" in joined_quotes
            assert "cm², an areal capacity of 1.17 mAh/cm²" in joined_quotes
            assert "H₂O" in joined_quotes
            assert "Li⁺" in joined_quotes
        else:
            assert "Li₆PS₅Cl" in joined_quotes
            assert "5 mA cm⁻²" in joined_quotes
            assert "2.18 × 10⁻⁴ S cm⁻¹" in joined_quotes
            assert any("1 mS cm⁻¹" in fq for fq in formatted_json_quotes)

        if bundle_id == DEMO_SSB_ID:
            for na_html in re.findall(r"<p class='next-action'>(.*?)</p>", html_str, flags=re.S):
                low = na_html.lower()
                for forbidden in ("liquid plasticizer", "e/c ratio", "g/ah", "in-situ gel"):
                    assert forbidden not in low

    @pytest.mark.parametrize("bundle_id", AVAILABLE_DEMO_BUNDLES)
    def test_demo_bundle_trilingual_brief_title_and_zh_hk_metadata(self, bundle_id: str) -> None:
        b_en = load_demo_bundle(bundle_id, lang="en")
        b_zh = load_demo_bundle(bundle_id, lang="zh")
        b_hk = load_demo_bundle(bundle_id, lang="zh-HK")

        assert b_en.brief_payload.brief_title == f"Li-Scout Executive Brief — {b_en.meta.title_en}"
        assert b_zh.brief_payload.brief_title == f"Li-Scout 决策简报 — {b_zh.meta.title_zh}"
        assert b_hk.brief_payload.brief_title == f"Li-Scout 決策簡報 — {b_hk.meta.title_zh_hk}"
        assert b_en.brief_payload.technology_topic == b_en.meta.topic_en
        assert b_zh.brief_payload.technology_topic == b_zh.meta.topic_zh
        assert b_hk.brief_payload.technology_topic == b_hk.meta.topic_zh_hk

        if bundle_id == DEMO_QSE_ID:
            assert b_hk.meta.title_zh_hk == "準固態 / 原位凝膠聚合物電解質（QSE）"
            assert any("鈕扣電池" in ex.get_label("zh-HK") for ex in b_hk.fulltext_examples)
            assert any("扣式电池" in ex.get_label("zh") for ex in b_zh.fulltext_examples)
        else:
            assert b_hk.meta.title_zh_hk == "硫化物與鹵化物全固態電解質（SSB）"
            assert any("鈕扣電池" in ex.get_label("zh-HK") for ex in b_hk.fulltext_examples)
            assert any("扣式电池" in ex.get_label("zh") for ex in b_zh.fulltext_examples)
