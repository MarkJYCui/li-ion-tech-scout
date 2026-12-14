"""
Unit tests, real-PDF integration tests, and headless `AppTest` UI verification
for `ui/tab_reality_audit.py` and its `app.py` integration (Task T10).
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Sequence

import openpyxl
import pytest
import streamlit.proto.Metric_pb2 as metric_pb2
from streamlit.testing.v1 import AppTest

import app as app_module
from export_engine import generate_audit_comparison_csv, generate_audit_comparison_xlsx
from localization import get_text, missing_keys
from models import (
    AuditStatus,
    ExtractedExperimentalMetrics,
    LiteratureScoutEntry,
    PaperRecord,
    TechTrack,
    ValueProvenance,
    VerbatimEvidence,
)
from samples.demo_loader import (
    DEMO_QSE_ID,
    DEMO_SSB_ID,
    load_demo_fulltext_examples,
    load_demo_literature,
)
from scouting.reality_audit import audit_manuscript, get_benchmark_profile
from ui import tab_reality_audit
from ui.tab_reality_audit import (
    EVIDENCE_FIELD_LABEL_KEYS,
    LINK_SHORTLIST_AUTO,
    LINK_SHORTLIST_NONE,
    TAB2_BENCHMARKS_GUIDE_EN,
    TAB2_BENCHMARKS_GUIDE_TITLE_EN,
    _short_status_tag,
    audit_uploaded_pdf_bytes,
    build_comparison_dataframe,
    build_scorecard_status_legend,
    build_status_breakdown_chart_alt,
    build_status_breakdown_chart_df,
    compute_audit_portfolio_kpis,
    format_extractor_label,
    format_parser_label,
    format_provenance_badge,
    format_status_badge,
    get_localized_evidence_field_label,
    localize_metric_value_display,
    match_pdf_to_shortlisted_paper,
    merge_audit_reports,
    merge_demo_fulltext_examples,
    sync_audits_to_profile,
)
from ui.widgets import TABLE_DOUBLE_CLICK_HINT_EN

APP_PATH = str(Path(__file__).resolve().parent.parent / "app.py")


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _make_minimal_pdf_bytes(lines: Sequence[str], *, title: str = "") -> bytes:
    """Create a valid single-page PDF 1.4 byte buffer with stdlib only (readable by pdfplumber)."""
    stream_cmds = ["BT", "/F1 11 Tf", "50 750 Td", "15 TL"]
    for idx, line in enumerate(lines):
        escaped = _pdf_escape(line)
        if idx == 0:
            stream_cmds.append(f"({escaped}) Tj")
        else:
            stream_cmds.append(f"T* ({escaped}) Tj")
    stream_cmds.append("ET")
    stream_bytes = "\n".join(stream_cmds).encode("latin-1", errors="ignore")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream\nendobj\n"
        ),
    ]
    info_ref = b""
    if title:
        objects.append(
            f"6 0 obj\n<< /Title ({_pdf_escape(title)}) >>\nendobj\n".encode("latin-1", errors="ignore")
        )
        info_ref = b" /Info 6 0 R"

    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(buf.tell())
        buf.write(obj)
    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buf.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.write(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R{info_ref.decode('ascii')} >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return buf.getvalue()


# =============================================================================
# 1. Import Smoke, Localization Parity & Badge Formatting Tests
# =============================================================================


class TestTab2SmokeAndBadges:
    def test_imports_and_bilingual_parity(self) -> None:
        assert callable(tab_reality_audit.render_reality_audit_tab)
        assert callable(app_module.main)
        assert missing_keys() == {}

    def test_status_and_provenance_badges_include_icons_and_text_in_en_and_zh(self) -> None:
        for lang in ("en", "zh", "zh-HK"):
            for status in AuditStatus:
                badge = format_status_badge(status, lang)
                assert "-badge[" in badge
                assert ":material/" in badge
            for prov in ValueProvenance:
                pbadge = format_provenance_badge(prov, lang)
                assert "-badge[" in pbadge
                assert ":material/" in pbadge

    def test_plain_language_parser_and_extractor_labels(self) -> None:
        for lang in ("en", "zh", "zh-HK"):
            fb_label = format_extractor_label("heuristic_fallback", "gemini-3.1-flash-lite", lang)
            assert "heuristic_fallback" not in fb_label
            assert "_" not in fb_label
            gem_label = format_extractor_label("gemini", "gemini-3.1-flash-lite", lang)
            assert "gemini-3.1-flash-lite" in gem_label
            parser_label = format_parser_label("pdfplumber", lang)
            assert "pdfplumber" not in parser_label

    def test_tier2_interactions_error_falls_back_to_generate_content_before_heuristic(self) -> None:
        import json
        from unittest.mock import MagicMock

        from scouting.extractor import Tier2FullTextExtractor

        source = (
            "[Page 1]\n"
            "Experimental Section\n"
            "Cathode areal loading was 4.1 mAh/cm2 in multi-layer pouch cells at 25 C."
        )
        valid_payload = json.dumps(
            {
                "document_title": "Fallback Test Paper",
                "areal_loading_mAh_cm2": 4.1,
                "operating_temp_C": 25.0,
                "cell_format": "multi_layer_pouch",
                "evidence_quotes": [
                    {
                        "field_name": "areal_loading_mAh_cm2",
                        "quote": "Cathode areal loading was 4.1 mAh/cm2 in multi-layer pouch cells at 25 C.",
                        "page_number": 1,
                    },
                    {
                        "field_name": "operating_temp_C",
                        "quote": "Cathode areal loading was 4.1 mAh/cm2 in multi-layer pouch cells at 25 C.",
                        "page_number": 1,
                    },
                    {
                        "field_name": "cell_format",
                        "quote": "Cathode areal loading was 4.1 mAh/cm2 in multi-layer pouch cells at 25 C.",
                        "page_number": 1,
                    },
                ],
            }
        )

        client = MagicMock()
        client.interactions.create.side_effect = RuntimeError("400 INVALID_ARGUMENT: interactions unsupported")
        client.models.generate_content.return_value = MagicMock(text=valid_payload)

        ext = Tier2FullTextExtractor(
            model_name="gemini-3.1-flash-lite",
            genai_client=client,
            min_request_interval_sec=0.0,
        )
        metrics = ext.extract_from_text(source, document_title="Fallback Test Paper", track=TechTrack.QSE_LMB)
        assert ext.last_extraction_method == "gemini"
        assert ext.last_fallback_reason is None
        assert metrics.areal_loading_mAh_cm2 == pytest.approx(4.1)
        client.interactions.create.assert_called_once()
        client.models.generate_content.assert_called_once()
        assert client.models.generate_content.call_args.kwargs["model"] == "gemini-3.1-flash-lite"


# =============================================================================
# 2. Pure Tab 2 Analytics, Sync, Real-PDF Pipeline & Export Helpers
# =============================================================================


class TestTab2PureHelpers:
    def test_kpis_sync_merge_and_comparison_dataframe_on_demo_qse(self) -> None:
        examples = load_demo_fulltext_examples(DEMO_QSE_ID)
        reports = [ex.audit_report for ex in examples]

        kpis = compute_audit_portfolio_kpis(reports)
        assert kpis.audited_count == len(reports)
        assert 0.0 <= kpis.mean_readiness <= 100.0
        assert kpis.total_derived >= 1
        assert kpis.total_lab_gaps >= 1
        assert kpis.total_omitted >= 1

        # Tightening threshold deterministically re-audits without losing audit_id
        strict_profile = get_benchmark_profile(
            TechTrack.QSE_LMB,
            overrides={"areal_loading_practical_min": 6.0},
        )
        synced = sync_audits_to_profile(
            reports,
            active_track=TechTrack.QSE_LMB,
            benchmark_profile=strict_profile,
        )
        assert [r.audit_id for r in synced] == [r.audit_id for r in reports]
        assert all(r.benchmark_profile.areal_loading_practical_min == 6.0 for r in synced)

        # Merge prepends incoming & deduplicates by audit_id
        merged = merge_audit_reports(reports, [reports[-1]])
        assert len(merged) == len(reports)
        assert merged[0].audit_id == reports[-1].audit_id

        # Trilingual comparison DataFrame & chart DataFrame
        df_en = build_comparison_dataframe(reports, active_track=TechTrack.QSE_LMB, lang="en")
        df_zh = build_comparison_dataframe(reports, active_track=TechTrack.QSE_LMB, lang="zh")
        df_zh_hk = build_comparison_dataframe(reports, active_track=TechTrack.QSE_LMB, lang="zh-HK")
        assert len(df_en) == len(reports)
        assert len(df_zh) == len(reports)
        assert len(df_zh_hk) == len(reports)
        assert "Manuscript" in df_en.columns
        assert "论文" in df_zh.columns
        assert "論文" in df_zh_hk.columns
        assert "Cathode Areal Loading" in df_en.columns
        assert "正极面容量" in df_zh.columns
        assert "正極面容量" in df_zh_hk.columns

        chart_df = build_status_breakdown_chart_df(reports)
        assert len(chart_df) == len(reports)
        assert set(["manuscript", "practical", "borderline", "omitted", "lab_gap"]).issubset(
            chart_df.columns
        )

    def test_real_pdfplumber_end_to_end_audit_derives_np_and_ec_with_quotes(self) -> None:
        pdf_bytes = _make_minimal_pdf_bytes(
            [
                "Experimental Section",
                "NCM811 cathodes were prepared with an areal loading of 2.5 mAh/cm2 and 12 mm electrode diameter.",
                "CR2032 coin full cells were assembled with a 250 um Li metal foil and 80 uL of carbonate electrolyte.",
                "The gel polymer electrolyte contained 18 wt% liquid plasticizer and a 45 um separator membrane.",
                "Electrochemical cycling was conducted at 25 C for 300 cycles with 88% capacity retention.",
                "References",
                "[1] Liu et al., Nature Energy 2019, 4, 180-186.",
            ],
            title="Real PDF QSE Test Manuscript",
        )
        profile = get_benchmark_profile(TechTrack.QSE_LMB)
        report, meta = audit_uploaded_pdf_bytes(
            pdf_bytes,
            filename="qse_test_paper.pdf",
            active_track=TechTrack.QSE_LMB,
            benchmark_profile=profile,
            gemini_api_key="",
        )

        # Real unmocked pdfplumber backend confirmed
        assert meta["parser_backend"] == "pdfplumber"
        assert meta["page_count"] == 1
        assert meta["references_stripped"] is True
        assert meta["extraction_method"] == "heuristic"

        # First-principles back-calculations triggered for BOTH N/P and E/C
        derived_by_key = {d.metric_key: d for d in report.derived_calculations}
        assert "np_ratio" in derived_by_key
        assert "ec_ratio" in derived_by_key
        # N/P = (250 * 0.206) / 2.5 = 20.6 -> Confirmed Lab-Gap
        assert abs(derived_by_key["np_ratio"].value - 20.6) < 0.05
        # E/C = [80 / (pi * 0.6^2 * 2.5)] * 1.2 ≈ 33.95 g/Ah -> Confirmed Lab-Gap
        assert derived_by_key["ec_ratio"].value > 30.0

        by_key = {item.metric_key: item for item in report.scorecard}
        assert by_key["np_ratio"].provenance == ValueProvenance.DERIVED_FIRST_PRINCIPLES
        assert by_key["np_ratio"].status == AuditStatus.LAB_GAP
        assert by_key["ec_ratio"].provenance == ValueProvenance.DERIVED_FIRST_PRINCIPLES
        assert by_key["ec_ratio"].status == AuditStatus.LAB_GAP
        assert by_key["liquid_plasticizer"].status == AuditStatus.PRACTICAL
        assert by_key["cell_format"].status == AuditStatus.LAB_GAP
        assert len(report.metrics.evidence_quotes) >= 5

        # Exported .xlsx round-trips cleanly via real openpyxl
        xlsx_bytes = generate_audit_comparison_xlsx([report])
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
        assert "Reality_Audit_Comparison" in wb.sheetnames
        ws = wb["Reality_Audit_Comparison"]
        assert ws.max_row == 2
        csv_text = generate_audit_comparison_csv([report])
        assert "Real PDF QSE Test Manuscript" in csv_text


# =============================================================================
# 3. Headless Streamlit AppTest Verification for Tab 2 UI
# =============================================================================


def _tab2_harness_script(
    lang: str,
    track_value: str,
    load_demo: bool,
    with_shortlist: bool,
) -> None:
    import streamlit as st

    from models import TechTrack
    from samples.demo_loader import (
        DEMO_QSE_ID,
        DEMO_SSB_ID,
        load_demo_fulltext_examples,
        load_demo_literature,
    )
    from scouting.reality_audit import get_benchmark_profile
    from ui.tab_reality_audit import render_reality_audit_tab

    st.session_state.setdefault("lang", lang)
    track = TechTrack.coerce(track_value)
    profile = st.session_state.get("custom_profile") or get_benchmark_profile(track)

    if load_demo and not st.session_state.get("_harness_seeded"):
        bid = DEMO_SSB_ID if track == TechTrack.SSB else DEMO_QSE_ID
        examples = load_demo_fulltext_examples(bid, benchmark_profile=profile)
        st.session_state["demo_fulltext_examples"] = examples
        st.session_state["reality_audits"] = [ex.audit_report for ex in examples]
        if with_shortlist:
            lit = load_demo_literature(bid)
            st.session_state["lit_entries"] = lit
            st.session_state["lit_shortlist_ids"] = {
                e.paper.paper_id for e in lit if e.shortlisted or e.paper.shortlisted
            }
        st.session_state["_harness_seeded"] = True

    render_reality_audit_tab(
        lang=st.session_state["lang"],
        active_track=track,
        benchmark_profile=profile,
        gemini_api_key="",
    )


class TestTab2AppTestUI:
    def test_standalone_pdf_upload_and_full_scorecard_flow(self) -> None:
        pdf1 = _make_minimal_pdf_bytes(
            [
                "Methods",
                "Cathode areal loading was 2.0 mAh/cm2 with 12 mm electrode diameter.",
                "Coin full cells used 200 um Li foil and 75 uL carbonate electrolyte at 25 C.",
                "In-situ gel polymer electrolyte contained 15 wt% liquid plasticizer and 35 um separator.",
            ],
            title="Standalone Flooded Coin Cell QSE",
        )
        pdf2 = _make_minimal_pdf_bytes(
            [
                "Methods",
                "Multi-layer pouch cells (1.5 Ah) used NCM811 cathodes at 4.2 mAh/cm2 areal loading.",
                "Anode N/P ratio was 1.8 and lean electrolyte E/C ratio was 2.5 g/Ah with 12 wt% plasticizer.",
                "Separator thickness was 25 um and cycling was carried out at 25 C.",
            ],
            title="Standalone Practical Ah Pouch QSE",
        )

        # Start 100% standalone (no Tab 1 papers, no Demo examples)
        at = AppTest.from_function(
            _tab2_harness_script,
            args=("en", TechTrack.QSE_LMB.value, False, False),
        ).run(timeout=15)
        assert not at.exception
        assert len(at.session_state["reality_audits"]) == 0
        assert len(at.info) >= 1  # Empty state callout shown

        # Upload 2 PDFs directly and click Run Practical Reality Audit
        at.file_uploader(key="t2_pdf_uploader").upload("coin_qse.pdf", pdf1)
        at.file_uploader(key="t2_pdf_uploader").upload("pouch_qse.pdf", pdf2)
        at.run(timeout=15)
        assert not at.exception

        at.button(key="t2_run_audit_btn").click().run(timeout=15)
        assert not at.exception
        assert len(at.session_state["reality_audits"]) == 2
        assert len(at.success) >= 1
        # Clear button is immediately enabled on the same click (U-08)
        assert at.button(key="t2_clear_audits_btn").disabled is False

        # Verify parser metadata recorded real pdfplumber for both uploaded PDFs
        meta_map = at.session_state["reality_audit_meta"]
        assert len(meta_map) == 2
        assert all(m["parser_backend"] == "pdfplumber" for m in meta_map.values())

        # Verify ECharts status breakdown + comparison dataframe rendered while collapsed
        # expanders skip heavy benchmark/evidence tables until opened (U-10)
        assert len(at.echarts_chart) == 1
        assert len(at.dataframe) == 1

        # Opening the benchmark & verbatim-evidence expanders renders their dataframes lazily
        at.session_state["t2_benchmarks_expander"] = True
        at.session_state["t2_evidence_expander"] = True
        at.run(timeout=15)
        assert not at.exception
        assert len(at.dataframe) == 3

        # Verify status filter segmented control works without error
        at.segmented_control(key="t2_status_filter_en").set_value("lab_gap").run(timeout=15)
        assert not at.exception
        assert at.session_state["t2_status_filter"] == "lab_gap"

        # Verify clear audit list resets cleanly
        at.button(key="t2_clear_audits_btn").click().run(timeout=15)
        assert not at.exception
        assert len(at.session_state["reality_audits"]) == 0

        # Verify one-click Load Demo QSE Examples restores 4 demo scorecards
        at.button(key="t2_load_demo_qse_btn").click().run(timeout=15)
        assert not at.exception
        assert len(at.session_state["reality_audits"]) == 4

    def test_demo_qse_with_shortlist_strip_and_en_zh_language_switch(self) -> None:
        at = AppTest.from_function(
            _tab2_harness_script,
            args=("en", TechTrack.QSE_LMB.value, True, True),
        ).run(timeout=15)
        assert not at.exception
        assert len(at.session_state["reality_audits"]) == 4
        # Tab 1 shortlist helper strip rendered with OA PDF link buttons
        assert len(at.link_button) >= 4

        # Choose a non-default status filter and second manuscript, then switch to 简体中文
        second_id = at.session_state["reality_audits"][1].audit_id
        at.selectbox(key="t2_selected_audit_id_en").select(second_id).run(timeout=15)
        at.segmented_control(key="t2_status_filter_en").set_value("omitted").run(timeout=15)
        assert not at.exception

        at.session_state["lang"] = "zh"
        at.run(timeout=15)
        assert not at.exception
        assert "全文实用化条件审计" in at.subheader[0].value
        assert at.selectbox(key="t2_selected_audit_id_zh").value == second_id
        assert at.segmented_control(key="t2_status_filter_zh").value == "omitted"

        # Remove single audit reduces count from 4 to 3 cleanly
        at.button(key=f"t2_remove_audit_btn_{second_id}").click().run(timeout=15)
        assert not at.exception
        assert len(at.session_state["reality_audits"]) == 3

    def test_app_shell_boots_cleanly_with_tab2_wired(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=15).run()
        assert not at.exception
        assert len(at.session_state["reality_audits"]) == 4

        # Sidebar Gemini popover exposes free Google AI Studio link & unified model selector
        link_urls = [lb.url for lb in at.sidebar.link_button]
        assert "https://aistudio.google.com/apikey" in link_urls
        at.sidebar.selectbox(key="sidebar_gemini_model_choice_en").select("gemini-3.1-flash-lite").run()
        assert not at.exception
        assert at.session_state["gemini_model"] == "gemini-3.1-flash-lite"
        assert at.session_state["tier1_model"] == "gemini-3.1-flash-lite"

        # Switching language preserves selected Gemini model cleanly
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("zh").run()
        assert not at.exception
        assert at.sidebar.selectbox(key="sidebar_gemini_model_choice_zh").value == "gemini-3.1-flash-lite"
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("en").run()
        assert not at.exception

        # Editing sidebar benchmark threshold immediately updates Tab 2 reality_audits too
        at.sidebar.number_input(key="bench_qse_lmb_areal_loading_practical_min").set_value(5.0).run()
        assert not at.exception
        assert all(
            r.benchmark_profile.areal_loading_practical_min == 5.0
            for r in at.session_state["reality_audits"]
        )

    def test_omitted_metric_does_not_repeat_omitted_badge_and_shows_selected_model(self) -> None:
        def _script() -> None:
            import streamlit as st

            from models import TechTrack
            from samples.demo_loader import DEMO_QSE_ID, load_demo_fulltext_examples
            from scouting.reality_audit import get_benchmark_profile
            from ui.tab_reality_audit import render_reality_audit_tab

            profile = get_benchmark_profile(TechTrack.QSE_LMB)
            examples = load_demo_fulltext_examples(DEMO_QSE_ID, benchmark_profile=profile)
            # Pick the archetype containing omitted metrics
            omitted_ex = [ex for ex in examples if ex.audit_report.omitted_count > 0][0]
            st.session_state["reality_audits"] = [omitted_ex.audit_report]
            st.session_state["t2_selected_audit_id"] = omitted_ex.audit_report.audit_id
            render_reality_audit_tab(
                lang="en",
                active_track=TechTrack.QSE_LMB,
                benchmark_profile=profile,
                gemini_api_key="AIzaSyDummyKeyForUiCheck123456789012345",
                gemini_model="gemini-3.1-flash-lite",
            )

        at = AppTest.from_function(_script).run(timeout=15)
        assert not at.exception
        captions_text = "\n".join(c.value for c in at.caption)
        assert "gemini-3.1-flash-lite" in captions_text
        assert "gemini-4-hydrogen" not in captions_text

        # Ensure no scorecard markdown line renders two "Omitted in Full Text" badges side by side
        for md in at.markdown:
            assert md.value.count("Omitted in Full Text") <= 1


# =============================================================================
# 4. Task T14k Regression & Polish Verification (U-05, U-06, U-08, U-10, U-13, U-15, U-16, U-18)
# =============================================================================


class TestTab2T14kFixes:
    def test_u05_load_demo_ssb_from_custom_qse_switches_track_and_merges_examples(self) -> None:
        """U-05: Loading Demo SSB Examples in Custom QSE mode switches track, resolves SSB profile, and merges demo examples."""
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        assert not at.exception

        # Switch to Custom Live Scouting mode (starts on QSE_LMB track with 0 audits)
        at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
        assert not at.exception
        assert at.session_state["active_track"] == TechTrack.QSE_LMB.value
        assert len(at.session_state["reality_audits"]) == 0

        # Customize an SSB benchmark threshold in state to prove SSB's active profile is resolved
        custom_ssb_profile = get_benchmark_profile(
            TechTrack.SSB,
            overrides={"stack_pressure_practical_max_MPa": 3.5},
        )
        at.session_state["benchmark_profiles"][TechTrack.SSB.value] = custom_ssb_profile
        at.session_state["bench_ssb_stack_pressure_practical_max_MPa"] = 3.5

        # Navigate to Tab 2
        at.session_state["main_tabs_en"] = get_text("tab_2_reality_audit", "en")
        at.run()
        assert not at.exception

        # Click Load Demo SSB Examples while currently on QSE_LMB
        at.button(key="t2_load_demo_ssb_btn").click().run()
        assert not at.exception

        assert at.session_state["active_track"] == TechTrack.SSB.value
        assert at.session_state["sidebar_active_track_en"] == TechTrack.SSB
        assert at.session_state["sidebar_active_track_zh"] == TechTrack.SSB

        audits = at.session_state["reality_audits"]
        assert len(audits) == 4
        for rep in audits:
            assert rep.track == TechTrack.SSB
            assert rep.benchmark_profile.stack_pressure_practical_max_MPa == pytest.approx(3.5)
            keys = {item.metric_key for item in rep.scorecard}
            assert "stack_pressure" in keys
            assert "ec_ratio" not in keys
            assert "liquid_plasticizer" not in keys

        # Loading Demo QSE Examples afterwards switches to QSE_LMB and MERGES demo_fulltext_examples by example_id
        at.button(key="t2_load_demo_qse_btn").click().run()
        assert not at.exception
        assert at.session_state["active_track"] == TechTrack.QSE_LMB.value
        assert at.session_state["sidebar_active_track_en"] == TechTrack.QSE_LMB
        assert len(at.session_state["reality_audits"]) == 8
        demo_examples = at.session_state["demo_fulltext_examples"]
        assert len(demo_examples) == 8
        example_ids = {ex.example_id for ex in demo_examples}
        assert len(example_ids) == 8

    def test_u06_match_pdf_to_shortlisted_paper_doi_and_fuzzy_title(self) -> None:
        """U-06 unit: normalized DOI, fuzzy title, and non-matching guard."""
        p1 = LiteratureScoutEntry(
            paper=PaperRecord(
                paper_id="W_SHORT_01",
                title="Fluorinated Gel-Polymer Electrolytes for Lean-Electrolyte Lithium Metal Pouch Cells",
                doi="10.1038/s41560-025-11111-1",
                year=2025,
                last_author_pi="Alice Chen",
            ),
            shortlisted=True,
        )
        p2 = LiteratureScoutEntry(
            paper=PaperRecord(
                paper_id="W_SHORT_02",
                title="In-Situ Crosslinked Ether Electrolytes Enabling High-Loading NCM811 Batteries",
                doi=None,
                year=2024,
                last_author_pi="Bob Zhang",
            ),
            shortlisted=True,
        )

        # 1. Exact normalized DOI match on Page 1
        assert (
            match_pdf_to_shortlisted_paper(
                [p1, p2],
                document_title="Unrelated Filename",
                pdf_text="[Page 1]\nNature Energy | https://doi.org/10.1038/S41560-025-11111-1.\nExperimental...",
            )
            == "W_SHORT_01"
        )

        # 2. Ignore citing DOIs that appear only on Page 2+ (References / Discussion)
        assert (
            match_pdf_to_shortlisted_paper(
                [p1, p2],
                document_title="Completely Different Sodium Ion Study",
                pdf_text=(
                    "[Page 1]\nSodium-Ion Cathode Kinetics\n"
                    "[Page 2]\nReferences\n[1] DOI: 10.1038/s41560-025-11111-1\n"
                ),
            )
            is None
        )

        # 3. Fuzzy title match when DOI is missing
        assert (
            match_pdf_to_shortlisted_paper(
                [p1, p2],
                document_title="In situ crosslinked ether electrolytes enabling high loading NCM811 batteries",
                pdf_text="[Page 1]\nMethods\nCathode loading 4.0 mAh/cm2.",
            )
            == "W_SHORT_02"
        )

        # 4. Unrelated battery PDF does not false-positive
        assert (
            match_pdf_to_shortlisted_paper(
                [p1, p2],
                document_title="Standalone Practical Ah Pouch QSE",
                source_filename="pouch_qse.pdf",
                pdf_text="[Page 1]\nMethods\nMulti-layer pouch cells at 25 C.",
            )
            is None
        )

    def test_u06_uploaded_pdf_stamps_paper_id_and_turns_shortlist_badge_green(self) -> None:
        """U-06 UI: uploaded PDF auto-matches shortlisted paper by DOI & manual selector stamps paper_id."""
        def _u06_script() -> None:
            import streamlit as st

            from models import LiteratureScoutEntry, PaperRecord, TechTrack
            from scouting.reality_audit import get_benchmark_profile
            from ui.tab_reality_audit import render_reality_audit_tab

            if not st.session_state.get("_u06_seeded"):
                e1 = LiteratureScoutEntry(
                    paper=PaperRecord(
                        paper_id="W_SL_DOI_1",
                        title="Fluorinated Gel-Polymer Electrolytes for Lean-Electrolyte Pouch Cells",
                        doi="10.1038/s41560-025-22222-2",
                        year=2025,
                        last_author_pi="Dr. Lin",
                        shortlisted=True,
                    ),
                    shortlisted=True,
                )
                e2 = LiteratureScoutEntry(
                    paper=PaperRecord(
                        paper_id="W_SL_MAN_2",
                        title="Low-Tortuosity Sulfide Composite Separators for Solid-State Cells",
                        doi=None,
                        year=2025,
                        last_author_pi="Dr. Park",
                        shortlisted=True,
                    ),
                    shortlisted=True,
                )
                st.session_state["lit_entries"] = [e1, e2]
                st.session_state["lit_shortlist_ids"] = {"W_SL_DOI_1", "W_SL_MAN_2"}
                st.session_state["_u06_seeded"] = True

            render_reality_audit_tab(
                lang="en",
                active_track=TechTrack.QSE_LMB,
                benchmark_profile=get_benchmark_profile(TechTrack.QSE_LMB),
                gemini_api_key="",
            )

        pdf_doi = _make_minimal_pdf_bytes(
            [
                "DOI: 10.1038/s41560-025-22222-2",
                "Experimental Section",
                "Cathode areal loading was 4.0 mAh/cm2 in multi-layer pouch cells at 25 C.",
                "Anode N/P ratio was 1.8 and lean electrolyte E/C ratio was 2.4 g/Ah.",
            ],
            title="Article 22222",
        )
        pdf_manual = _make_minimal_pdf_bytes(
            [
                "Experimental Section",
                "Cathode areal loading was 3.5 mAh/cm2 in single-layer pouch cells at 25 C.",
            ],
            title="Unlabeled Draft Scan",
        )
        pdf_standalone = _make_minimal_pdf_bytes(
            [
                "DOI: 10.1038/s41560-025-22222-2",
                "Methods: areal loading was 3.1 mAh/cm2 at 25 C.",
            ],
            title="Standalone Copy Without Link",
        )

        at = AppTest.from_function(_u06_script).run(timeout=15)
        assert not at.exception
        # Before uploading: selector exists and neither shortlisted paper is Audited yet
        assert at.selectbox(key="t2_link_shortlist_paper_id_en").value == LINK_SHORTLIST_AUTO
        md_all = "\n".join(m.value for m in at.markdown)
        assert ":green-badge[:material/fact_check: Audited]" not in md_all

        # 1. Auto-match uploaded PDF by DOI -> stamps paper_id="W_SL_DOI_1" & turns badge green
        at.file_uploader(key="t2_pdf_uploader").upload("paper1.pdf", pdf_doi)
        at.run(timeout=15)
        at.button(key="t2_run_audit_btn").click().run(timeout=15)
        assert not at.exception
        audits = at.session_state["reality_audits"]
        assert len(audits) == 1
        assert audits[0].paper_id == "W_SL_DOI_1"
        assert audits[0].metrics.paper_id == "W_SL_DOI_1"
        md_after_1 = "\n".join(m.value for m in at.markdown)
        assert md_after_1.count(":green-badge[:material/fact_check: Audited]") == 1

        # 2. Manual link via selector stamps paper_id="W_SL_MAN_2" -> both badges turn green
        at.selectbox(key="t2_link_shortlist_paper_id_en").select("W_SL_MAN_2").run(timeout=15)
        at.file_uploader(key="t2_pdf_uploader").upload("draft_scan.pdf", pdf_manual)
        at.run(timeout=15)
        at.button(key="t2_run_audit_btn").click().run(timeout=15)
        assert not at.exception
        paper_ids = {r.paper_id for r in at.session_state["reality_audits"]}
        assert {"W_SL_DOI_1", "W_SL_MAN_2"}.issubset(paper_ids)
        md_after_2 = "\n".join(m.value for m in at.markdown)
        assert md_after_2.count(":green-badge[:material/fact_check: Audited]") == 2

        # 3. Selecting "Do not link" leaves paper_id=None even if PDF contains a matching DOI
        at.selectbox(key="t2_link_shortlist_paper_id_en").select(LINK_SHORTLIST_NONE).run(timeout=15)
        at.file_uploader(key="t2_pdf_uploader").upload("standalone.pdf", pdf_standalone)
        at.run(timeout=15)
        at.button(key="t2_run_audit_btn").click().run(timeout=15)
        assert not at.exception
        standalone_rep = [
            r
            for r in at.session_state["reality_audits"]
            if r.document_title == "Standalone Copy Without Link"
        ][0]
        assert standalone_rep.paper_id is None

    def test_u08_sidebar_kpis_sync_immediately_on_pdf_upload_and_delete(self) -> None:
        """U-08: Sidebar 'Audited PDFs' KPI stays in sync immediately after PDF upload and single delete."""
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        assert not at.exception

        # Switch to Custom mode and Tab 2
        at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
        at.session_state["main_tabs_en"] = get_text("tab_2_reality_audit", "en")
        at.run()
        assert not at.exception

        def _sidebar_audited_value() -> str:
            audited_label = get_text("sidebar_metric_audited", "en")
            for m in at.sidebar.metric:
                if m.label == audited_label:
                    return str(m.value)
            raise AssertionError("Sidebar Audited PDFs metric not found")

        assert _sidebar_audited_value() == "0"

        pdf_bytes = _make_minimal_pdf_bytes(
            [
                "Experimental Section",
                "Cathode areal loading was 3.6 mAh/cm2 in coin full cells at 25 C.",
                "Anode N/P ratio was 2.0 and lean electrolyte E/C ratio was 2.8 g/Ah.",
            ],
            title="Sidebar Sync Test PDF",
        )
        at.file_uploader(key="t2_pdf_uploader").upload("sync_test.pdf", pdf_bytes)
        at.run()
        at.button(key="t2_run_audit_btn").click().run()
        assert not at.exception
        assert len(at.session_state["reality_audits"]) == 1
        assert _sidebar_audited_value() == "1"
        assert at.button(key="t2_clear_audits_btn").disabled is False

        # Single delete immediately syncs sidebar KPI back to 0
        audit_id = at.session_state["reality_audits"][0].audit_id
        at.button(key=f"t2_remove_audit_btn_{audit_id}").click().run()
        assert not at.exception
        assert len(at.session_state["reality_audits"]) == 0
        assert _sidebar_audited_value() == "0"

    def test_u10_cached_export_bytes_skip_redundant_rebuilds(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """U-10: `.xlsx` and `.csv` export builders are cached by report signature & lang."""
        tab_reality_audit._cached_audit_comparison_xlsx.clear()
        tab_reality_audit._cached_audit_comparison_csv.clear()

        examples = load_demo_fulltext_examples(DEMO_QSE_ID)
        reports = [ex.audit_report for ex in examples]
        cache_key = tab_reality_audit._audit_reports_cache_key(reports)

        xlsx_calls = {"n": 0}
        csv_calls = {"n": 0}
        orig_xlsx = tab_reality_audit.generate_audit_comparison_xlsx
        orig_csv = tab_reality_audit.generate_audit_comparison_csv

        def _counted_xlsx(reps, lang="en"):
            xlsx_calls["n"] += 1
            return orig_xlsx(reps, lang=lang)

        def _counted_csv(reps):
            csv_calls["n"] += 1
            return orig_csv(reps)

        monkeypatch.setattr(tab_reality_audit, "generate_audit_comparison_xlsx", _counted_xlsx)
        monkeypatch.setattr(tab_reality_audit, "generate_audit_comparison_csv", _counted_csv)

        x1 = tab_reality_audit._cached_audit_comparison_xlsx(cache_key, "en", reports)
        x2 = tab_reality_audit._cached_audit_comparison_xlsx(cache_key, "en", reports)
        c1 = tab_reality_audit._cached_audit_comparison_csv(cache_key, reports)
        c2 = tab_reality_audit._cached_audit_comparison_csv(cache_key, reports)
        assert x1 == x2
        assert c1 == c2
        assert xlsx_calls["n"] == 1
        assert csv_calls["n"] == 1

        # Different languages build localized ZH / ZH-HK sheet names cleanly and cache separately
        x_zh = tab_reality_audit._cached_audit_comparison_xlsx(cache_key, "zh", reports)
        assert xlsx_calls["n"] == 2
        wb_zh = openpyxl.load_workbook(io.BytesIO(x_zh))
        assert "实用化审计对比" in wb_zh.sheetnames

        x_hk = tab_reality_audit._cached_audit_comparison_xlsx(cache_key, "zh-HK", reports)
        assert xlsx_calls["n"] == 3
        wb_hk = openpyxl.load_workbook(io.BytesIO(x_hk))
        assert "實用化審計對比" in wb_hk.sheetnames

    def test_u13_zh_zero_raw_snake_case_and_localized_strings(self) -> None:
        """U-13: Zero raw snake_case field names, localized (Derived), PI:, N/A, and API error in ZH."""
        # 1. Every evidence field maps to a human-readable localized label with zero underscores
        for field_key in EVIDENCE_FIELD_LABEL_KEYS:
            en_label = get_localized_evidence_field_label(field_key, "en")
            zh_label = get_localized_evidence_field_label(field_key, "zh")
            zh_hk_label = get_localized_evidence_field_label(field_key, "zh-HK")
            assert "_" not in en_label
            assert "_" not in zh_label
            assert "_" not in zh_hk_label
            assert zh_label != field_key
            assert zh_hk_label != field_key

        assert _short_status_tag(AuditStatus.NOT_APPLICABLE, "en") == "N/A"
        assert _short_status_tag(AuditStatus.NOT_APPLICABLE, "zh") == "不适用"
        assert _short_status_tag(AuditStatus.NOT_APPLICABLE, "zh-HK") == "不適用"

        # 2. Comparison DataFrame & non-compact derived display localize cleanly in zh and zh-HK
        examples = load_demo_fulltext_examples(DEMO_QSE_ID)
        reports = [ex.audit_report for ex in examples]
        for zh_lang, expected_full_tag in (("zh", "按参数反算"), ("zh-HK", "按參數反算")):
            df_loc = build_comparison_dataframe(reports, active_track=TechTrack.QSE_LMB, lang=zh_lang)
            all_cells = " | ".join(str(v) for v in df_loc.values.flatten())
            assert "Derived" not in all_cells
            assert "（反算）" in all_cells
            derived_items = [
                item
                for rep in reports
                for item in rep.scorecard
                if item.provenance == ValueProvenance.DERIVED_FIRST_PRINCIPLES
            ]
            assert derived_items
            full_disp = localize_metric_value_display(derived_items[0], zh_lang, compact=False)
            assert expected_full_tag in full_disp
            assert "Derived" not in full_disp

        # 3. Full AppTest in ZH with opened Verbatim Evidence table, shortlist PI, and fallback warning
        def _u13_zh_script() -> None:
            import streamlit as st

            from models import TechTrack
            from samples.demo_loader import (
                DEMO_QSE_ID,
                load_demo_fulltext_examples,
                load_demo_literature,
            )
            from scouting.reality_audit import get_benchmark_profile
            from ui.tab_reality_audit import render_reality_audit_tab

            if not st.session_state.get("_u13_seeded"):
                profile = get_benchmark_profile(TechTrack.QSE_LMB)
                exs = load_demo_fulltext_examples(DEMO_QSE_ID, benchmark_profile=profile)
                # Ensure a report with no extraction_notes tests the localized API error fallback
                rep0 = exs[0].audit_report.model_copy(
                    update={"metrics": exs[0].audit_report.metrics.model_copy(update={"extraction_notes": None})}
                )
                exs[0].audit_report = rep0
                st.session_state["demo_fulltext_examples"] = exs
                st.session_state["reality_audits"] = [ex.audit_report for ex in exs]
                st.session_state["reality_audit_meta"] = {
                    rep0.audit_id: {
                        "parser_backend": "pdfplumber",
                        "page_count": 10,
                        "tables_count": 1,
                        "references_stripped": True,
                        "extraction_method": "heuristic_fallback",
                        "model_name": "gemini-3.1-flash-lite",
                        "fallback_reason": None,
                        "warnings": [],
                    }
                }
                lit = load_demo_literature(DEMO_QSE_ID)
                st.session_state["lit_entries"] = lit
                st.session_state["lit_shortlist_ids"] = {
                    e.paper.paper_id for e in lit if e.shortlisted or e.paper.shortlisted
                }
                st.session_state["t2_evidence_expander"] = True
                st.session_state["_u13_seeded"] = True

            render_reality_audit_tab(
                lang="zh",
                active_track=TechTrack.QSE_LMB,
                benchmark_profile=get_benchmark_profile(TechTrack.QSE_LMB),
                gemini_api_key="",
            )

        at = AppTest.from_function(_u13_zh_script).run(timeout=15)
        assert not at.exception

        # Shortlist captions use localized PI label & localized table double-click hint
        captions_joined = "\n".join(c.value for c in at.caption)
        assert "PI:" in captions_joined
        assert get_text("common_table_double_click_hint", "zh") in captions_joined

        # Fallback notice uses localized "API 错误" instead of hardcoded "API error"
        warnings_joined = "\n".join(w.value for w in at.warning)
        assert "API error" not in warnings_joined
        assert "API 错误" in warnings_joined

        # Opened Verbatim Evidence DataFrame has zero raw snake_case parameter names
        field_col = get_text("tab2_ev_col_field", "zh")
        ev_dfs = [df for df in at.dataframe if field_col in df.value.columns]
        assert len(ev_dfs) == 1
        ev_df_widget = ev_dfs[0]
        assert ev_df_widget.proto.alt == get_text("tab2_ev_table_alt", "zh")
        field_values = list(ev_df_widget.value[field_col])
        assert len(field_values) > 0
        for val in field_values:
            assert "_" not in str(val), f"Raw snake_case field leaked into ZH evidence table: {val!r}"

    def test_u15_kpi_delta_color_off_stable_keys_and_dynamic_alt(self) -> None:
        """U-15: k2.metric uses delta_color='off' (no green arrow on 0 Practical), stable keys & takeaway dynamic alt."""
        def _u15_script() -> None:
            import streamlit as st

            from models import CellFormat, ExtractedExperimentalMetrics, TechTrack
            from scouting.reality_audit import audit_manuscript, get_benchmark_profile
            from ui.tab_reality_audit import render_reality_audit_tab

            profile = get_benchmark_profile(TechTrack.QSE_LMB)
            # Construct a manuscript with 0 practical metrics (all lab-gap or omitted)
            metrics = ExtractedExperimentalMetrics(
                document_title="Zero Practical Lab-Gap Cell",
                track=TechTrack.QSE_LMB,
                areal_loading_mAh_cm2=0.8,
                li_foil_thickness_um=300.0,
                operating_temp_C=60.0,
                cell_format=CellFormat.COIN_FULL_CELL,
            )
            rep = audit_manuscript(metrics, profile=profile, track=TechTrack.QSE_LMB)
            assert rep.practical_count == 0
            st.session_state["reality_audits"] = [rep]
            st.session_state["t2_benchmarks_expander"] = True
            render_reality_audit_tab(
                lang="en",
                active_track=TechTrack.QSE_LMB,
                benchmark_profile=profile,
                gemini_api_key="",
            )

        at = AppTest.from_function(_u15_script).run(timeout=15)
        assert not at.exception

        # k2 (Mean Readiness Score with "0 Practical") MUST NOT show a green upward arrow
        k2 = at.metric[1]
        assert k2.delta == "0 Practical"
        assert k2.proto.color == metric_pb2.Metric.MetricColor.GRAY
        assert k2.proto.direction == metric_pb2.Metric.MetricDirection.NONE

        # Stable keys & accessible alt text on dataframes and ECharts chart
        import inspect

        render_src = inspect.getsource(tab_reality_audit.render_reality_audit_tab)
        for expected_key in (
            'key="t2_benchmarks_df"',
            'key="t2_evidence_quotes_df"',
            'key="t2_comparison_df"',
            'key="t2_status_breakdown_chart"',
        ):
            assert expected_key in render_src

        assert len(at.dataframe) == 2
        df_alts = {df.proto.alt for df in at.dataframe}
        assert get_text("tab2_bench_table_alt", "en") in df_alts
        assert get_text("tab2_comparison_table_alt", "en") in df_alts

        assert len(at.echarts_chart) == 1
        chart = at.echarts_chart[0]
        assert "t2_status_breakdown_chart" in (chart.proto.id or "")

        # Rendered dynamic takeaway alt has no chart-type prefix
        rendered_alt = chart.proto.alt
        assert rendered_alt
        assert not rendered_alt.lower().startswith(("horizontal bar", "bar chart", "stacked bar"))
        assert "1 manuscript" in rendered_alt and "0 practical" in rendered_alt

        kpis = compute_audit_portfolio_kpis(at.session_state["reality_audits"])
        alt_zh = build_status_breakdown_chart_alt(kpis, "zh")
        assert "1 篇论文的审计分布" in alt_zh and "0 项达标" in alt_zh
        alt_zh_hk = build_status_breakdown_chart_alt(kpis, "zh-HK")
        assert "1 篇論文的審計分佈" in alt_zh_hk and "0 項達標" in alt_zh_hk

    def test_u16_verbatim_quotes_escape_dollar_markdown_and_newlines(self) -> None:
        """U-16: Verbatim PDF quotes escape `$`, `*`, `_`, and prefix every line with `> `."""
        def _u16_script() -> None:
            import streamlit as st

            from models import ExtractedExperimentalMetrics, TechTrack, VerbatimEvidence
            from scouting.reality_audit import audit_manuscript, get_benchmark_profile
            from ui.tab_reality_audit import render_reality_audit_tab

            profile = get_benchmark_profile(TechTrack.QSE_LMB)
            metrics = ExtractedExperimentalMetrics(
                document_title="Markdown Safety Quote Paper ($100/kWh)",
                track=TechTrack.QSE_LMB,
                areal_loading_mAh_cm2=4.0,
                evidence_quotes=[
                    VerbatimEvidence(
                        field_name="areal_loading_mAh_cm2",
                        quote="Target cost < $100/kWh with *4.0 mAh/cm2* NCM_811.\n1. Tested across 200 cycles.",
                        page_number=3,
                        section="Methods *A*",
                    )
                ],
            )
            rep = audit_manuscript(metrics, profile=profile, track=TechTrack.QSE_LMB)
            st.session_state["reality_audits"] = [rep]
            render_reality_audit_tab(
                lang="en",
                active_track=TechTrack.QSE_LMB,
                benchmark_profile=profile,
                gemini_api_key="",
            )

        at = AppTest.from_function(_u16_script).run(timeout=15)
        assert not at.exception
        quote_mds = [m.value for m in at.markdown if "Verbatim Evidence Quote" in m.value]
        assert len(quote_mds) == 1
        q_md = quote_mds[0]
        # Escaped dollar prevents KaTeX math mode, escaped * / _, every line starts with '> ',
        # and scientific units format cleanly with Unicode superscripts
        assert r"\$100/kWh" in q_md
        assert r"\*4.0 mAh/cm²\*" in q_md
        assert r"NCM\_811" in q_md
        lines = q_md.splitlines()
        assert len(lines) == 2
        assert all(line.startswith("> ") for line in lines)
        assert r"1\." in lines[1]

    def test_verbatim_quotes_format_chem_and_protect_non_formulas_in_cards_and_table(self) -> None:
        """Verbatim Evidence Quotes format formulas/ions/units in both scorecard cards and evidence log table."""
        def _chem_quote_script() -> None:
            import streamlit as st

            from models import ExtractedExperimentalMetrics, TechTrack, VerbatimEvidence
            from scouting.reality_audit import audit_manuscript, get_benchmark_profile
            from ui.tab_reality_audit import render_reality_audit_tab

            profile = get_benchmark_profile(TechTrack.QSE_LMB)
            metrics = ExtractedExperimentalMetrics(
                document_title="Chem Quote Formatting Verification",
                track=TechTrack.QSE_LMB,
                areal_loading_mAh_cm2=4.2,
                evidence_quotes=[
                    VerbatimEvidence(
                        field_name="areal_loading_mAh_cm2",
                        quote=(
                            "Li6PS5Cl and LiNi1/3Co1/3Mn1/3O2 delivered 4.2 mAh/cm2 at 5 mA cm–2 "
                            "with Li+ transport (US11735767B2, 10.1038/s41467-025-64356-4, 2023-08-22)."
                        ),
                        page_number=2,
                        section="Results",
                    )
                ],
            )
            rep = audit_manuscript(metrics, profile=profile, track=TechTrack.QSE_LMB)
            st.session_state["reality_audits"] = [rep]
            st.session_state["t2_evidence_expander"] = True
            render_reality_audit_tab(
                lang="en",
                active_track=TechTrack.QSE_LMB,
                benchmark_profile=profile,
                gemini_api_key="",
            )

        at = AppTest.from_function(_chem_quote_script).run(timeout=15)
        assert not at.exception
        expected_substr = (
            "Li₆PS₅Cl and LiNi₁/₃Co₁/₃Mn₁/₃O₂ delivered 4.2 mAh/cm² at 5 mA cm⁻² "
            "with Li⁺ transport (US11735767B2, 10.1038/s41467-025-64356-4, 2023-08-22)."
        )
        quote_mds = [m.value for m in at.markdown if "Verbatim Evidence Quote" in m.value]
        assert len(quote_mds) == 1
        assert expected_substr in quote_mds[0]

        quote_col = get_text("tab2_ev_col_quote", "en")
        ev_dfs = [df for df in at.dataframe if quote_col in df.value.columns]
        assert len(ev_dfs) == 1
        assert ev_dfs[0].value[quote_col].iloc[0] == expected_substr

    def test_u18_remove_single_audit_prunes_demo_fulltext_examples(self) -> None:
        """U-18: Single-audit deletion removes the report from both reality_audits and demo_fulltext_examples."""
        at = AppTest.from_function(
            _tab2_harness_script,
            args=("en", TechTrack.QSE_LMB.value, True, False),
        ).run(timeout=15)
        assert not at.exception
        assert len(at.session_state["reality_audits"]) == 4
        assert len(at.session_state["demo_fulltext_examples"]) == 4

        target_id = at.session_state["reality_audits"][0].audit_id
        at.session_state["reality_audit_meta"][target_id] = {"parser_backend": "pdfplumber"}

        at.button(key=f"t2_remove_audit_btn_{target_id}").click().run(timeout=15)
        assert not at.exception
        assert len(at.session_state["reality_audits"]) == 3
        assert len(at.session_state["demo_fulltext_examples"]) == 3
        assert all(r.audit_id != target_id for r in at.session_state["reality_audits"])
        assert all(
            ex.audit_report.audit_id != target_id
            for ex in at.session_state["demo_fulltext_examples"]
        )
        assert target_id not in at.session_state["reality_audit_meta"]

    def test_invalid_api_key_stops_tab2_multi_pdf_audit_immediately_without_fallback(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from scouting.extractor import Tier2FullTextExtractor

        bad_key = "AQ.InvalidTab2UiKey1234567890"
        calls = {"n": 0}

        def reject_key(_self, _prompt: str) -> str:
            calls["n"] += 1
            raise RuntimeError(
                f"401 UNAUTHENTICATED: API key not valid ({bad_key})"
            )

        monkeypatch.setattr(Tier2FullTextExtractor, "_invoke_gemini_once", reject_key)

        pdf_1 = _make_minimal_pdf_bytes(
            [
                "Experimental Section",
                "Cathode areal loading was 4.0 mAh/cm2 in pouch cells at 25 C.",
            ],
            title="First Manuscript",
        )
        pdf_2 = _make_minimal_pdf_bytes(
            [
                "Experimental Section",
                "Cathode areal loading was 3.5 mAh/cm2 in coin cells at 25 C.",
            ],
            title="Second Manuscript",
        )

        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
        at.sidebar.text_input(key="sidebar_gemini_key_input").set_value(bad_key).run()
        at.session_state["main_tabs_en"] = get_text("tab_2_reality_audit", "en")
        at.run()
        assert not at.exception

        at.file_uploader(key="t2_pdf_uploader").upload("paper_1.pdf", pdf_1)
        at.file_uploader(key="t2_pdf_uploader").upload("paper_2.pdf", pdf_2)
        at.run()
        at.button(key="t2_run_audit_btn").click().run()
        assert not at.exception

        # Stopped after the very first PDF — second PDF never sent, zero offline fallback reports added
        assert calls["n"] == 1
        assert len(at.session_state["reality_audits"]) == 0
        assert len(at.success) == 0
        err_blob = "\n".join(e.value for e in at.error)
        assert "not valid" in err_blob.lower()
        assert bad_key not in err_blob

    def test_table_double_click_hint_renders_for_all_three_tab2_tables(self) -> None:
        at = AppTest.from_function(
            _tab2_harness_script,
            args=("en", TechTrack.QSE_LMB.value, True, False),
        ).run(timeout=15)
        assert not at.exception

        # Collapsed lazy expanders: only the multi-paper comparison dataframe + its 1 hint render
        assert len(at.dataframe) == 1
        hint_captions = [c.value for c in at.caption if TABLE_DOUBLE_CLICK_HINT_EN in c.value]
        assert len(hint_captions) == 1
        assert ":material/info:" in hint_captions[0]

        # Open Active Benchmarks expander -> 2 tables, 2 hints (one inside the expander)
        at.session_state["t2_benchmarks_expander"] = True
        at.run(timeout=15)
        assert not at.exception
        assert len(at.dataframe) == 2
        assert sum(1 for c in at.caption if TABLE_DOUBLE_CLICK_HINT_EN in c.value) == 2
        assert any(
            TABLE_DOUBLE_CLICK_HINT_EN in c.value
            for c in at.expander(key="t2_benchmarks_expander").caption
        )

        # Open Verbatim PDF Evidence Quotes expander -> 3 tables, 3 hints (one inside the expander)
        at.session_state["t2_evidence_expander"] = True
        at.run(timeout=15)
        assert not at.exception
        assert len(at.dataframe) == 3
        assert sum(1 for c in at.caption if TABLE_DOUBLE_CLICK_HINT_EN in c.value) == 3
        assert any(
            TABLE_DOUBLE_CLICK_HINT_EN in c.value
            for c in at.expander(key="t2_evidence_expander").caption
        )

    def test_tab2_expanders_persist_across_track_paper_tab_and_lang_changes(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=25).run()
        assert not at.exception

        at.session_state["main_tabs_en"] = get_text("tab_2_reality_audit", "en")
        at.run(timeout=25)
        assert not at.exception

        # Shortlist strip defaults open (4 <= 4); benchmarks & evidence start collapsed and lazy
        assert at.expander(key="t2_shortlist_strip_expander").proto.expanded is True
        assert at.expander(key="t2_benchmarks_expander").proto.expanded is False
        assert len(at.expander(key="t2_benchmarks_expander").dataframe) == 0
        assert at.expander(key="t2_evidence_expander").proto.expanded is False
        assert len(at.expander(key="t2_evidence_expander").dataframe) == 0

        # Open benchmarks & evidence expanders
        at.session_state["t2_benchmarks_expander"] = True
        at.session_state["t2_evidence_expander"] = True
        at.run(timeout=25)
        assert not at.exception
        bench_lbl_qse = at.expander(key="t2_benchmarks_expander").label
        ev_lbl_initial = at.expander(key="t2_evidence_expander").label
        assert at.expander(key="t2_benchmarks_expander").proto.expanded is True
        assert len(at.expander(key="t2_benchmarks_expander").dataframe) == 1
        assert at.expander(key="t2_evidence_expander").proto.expanded is True
        assert len(at.expander(key="t2_evidence_expander").dataframe) == 1

        # 1. Switch Active Technology Track (changes t2_benchmarks_expander label dynamically)
        at.sidebar.selectbox(key="sidebar_active_track_en").select(TechTrack.SSB).run(timeout=25)
        assert not at.exception
        assert at.expander(key="t2_benchmarks_expander").label != bench_lbl_qse
        assert at.expander(key="t2_benchmarks_expander").proto.expanded is True
        assert len(at.expander(key="t2_benchmarks_expander").dataframe) == 1
        assert at.expander(key="t2_evidence_expander").proto.expanded is True
        assert at.expander(key="t2_shortlist_strip_expander").proto.expanded is True

        # 2. Switch selected audited paper (changes t2_evidence_expander quote count label)
        audits = at.session_state["reality_audits"]
        current_aid = at.session_state["t2_selected_audit_id"]
        current_quotes = len(next(r for r in audits if r.audit_id == current_aid).metrics.evidence_quotes)
        other_audit = next(
            (r for r in audits if r.audit_id != current_aid and len(r.metrics.evidence_quotes) != current_quotes),
            next(r for r in audits if r.audit_id != current_aid),
        )
        at.selectbox(key="t2_selected_audit_id_en").select(other_audit.audit_id).run(timeout=25)
        assert not at.exception
        if len(other_audit.metrics.evidence_quotes) != current_quotes:
            assert at.expander(key="t2_evidence_expander").label != ev_lbl_initial
        assert at.expander(key="t2_evidence_expander").proto.expanded is True
        assert at.expander(key="t2_benchmarks_expander").proto.expanded is True
        assert at.expander(key="t2_shortlist_strip_expander").proto.expanded is True

        # 3. Switch Tab 2 -> Tab 1 -> Tab 2
        at.session_state["main_tabs_en"] = get_text("tab_1_literature", "en")
        at.run(timeout=25)
        assert not at.exception
        at.session_state["main_tabs_en"] = get_text("tab_2_reality_audit", "en")
        at.run(timeout=25)
        assert not at.exception
        assert at.expander(key="t2_benchmarks_expander").proto.expanded is True
        assert at.expander(key="t2_evidence_expander").proto.expanded is True
        assert at.expander(key="t2_shortlist_strip_expander").proto.expanded is True

        # 4. Toggle EN -> ZH -> EN (changes all 3 labels)
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("zh").run(timeout=25)
        assert not at.exception
        assert at.expander(key="t2_benchmarks_expander").proto.expanded is True
        assert at.expander(key="t2_evidence_expander").proto.expanded is True
        assert at.expander(key="t2_shortlist_strip_expander").proto.expanded is True
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("en").run(timeout=25)
        assert not at.exception
        assert at.expander(key="t2_benchmarks_expander").proto.expanded is True
        assert at.expander(key="t2_evidence_expander").proto.expanded is True
        assert at.expander(key="t2_shortlist_strip_expander").proto.expanded is True

        # 5. Explicitly collapse all 3 -> stay closed across track, paper, tab, and lang changes
        at.session_state["t2_benchmarks_expander"] = False
        at.session_state["t2_evidence_expander"] = False
        at.session_state["t2_shortlist_strip_expander"] = False
        at.run(timeout=25)
        assert not at.exception

        at.sidebar.selectbox(key="sidebar_active_track_en").select(TechTrack.CONVENTIONAL_LI).run(timeout=25)
        at.selectbox(key="t2_selected_audit_id_en").select(current_aid).run(timeout=25)
        at.session_state["main_tabs_en"] = get_text("tab_1_literature", "en")
        at.run(timeout=25)
        at.session_state["main_tabs_en"] = get_text("tab_2_reality_audit", "en")
        at.run(timeout=25)
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("zh").run(timeout=25)
        assert not at.exception
        assert at.expander(key="t2_benchmarks_expander").proto.expanded is False
        assert len(at.expander(key="t2_benchmarks_expander").dataframe) == 0
        assert at.expander(key="t2_evidence_expander").proto.expanded is False
        assert len(at.expander(key="t2_evidence_expander").dataframe) == 0
        assert at.expander(key="t2_shortlist_strip_expander").proto.expanded is False

    def test_tab2_scorecard_status_legend_and_benchmarks_plain_english_note(self) -> None:
        # Pure helper verification: all 4 scorecard color badges + localized descriptions (en / zh / zh-HK)
        legend_en = build_scorecard_status_legend("en")
        for expected_part in (
            ":green-badge[:material/check_circle: Practical / Target Met] (meets commercial target)",
            ":orange-badge[:material/warning: Borderline / Caution] (close, not commercial-ready yet)",
            ":yellow-badge[:material/visibility_off: Omitted in Full Text] (not reported in paper)",
            ":red-badge[:material/error: Confirmed Lab-to-Commercial Gap] (far from commercial scale)",
        ):
            assert expected_part in legend_en

        legend_zh = build_scorecard_status_legend("zh")
        for expected_part in (
            ":green-badge[:material/check_circle: 实用化 / 达标]（达到商业目标）",
            ":orange-badge[:material/warning: 临界 / 需关注]（接近，但尚未具备商业化条件）",
            ":yellow-badge[:material/visibility_off: 全文未报道]（论文未报道）",
            ":red-badge[:material/error: 实验室与产业差距]（远未达到商业规模）",
        ):
            assert expected_part in legend_zh
        assert "meets commercial target" not in legend_zh

        legend_zh_hk = build_scorecard_status_legend("zh-HK")
        for expected_part in (
            ":green-badge[:material/check_circle: 實用化 / 達標]（達到商業目標）",
            ":orange-badge[:material/warning: 臨界 / 須關注]（接近，但尚未具備商業化條件）",
            ":yellow-badge[:material/visibility_off: 全文未報道]（論文未報道）",
            ":red-badge[:material/error: 實驗室與產業差距]（遠未達商業規模）",
        ):
            assert expected_part in legend_zh_hk
        assert "meets commercial target" not in legend_zh_hk
        assert "达到商业目标" not in legend_zh_hk

        at = AppTest.from_function(
            _tab2_harness_script,
            args=("en", TechTrack.QSE_LMB.value, True, False),
        ).run(timeout=15)
        assert not at.exception

        # 1-line status key renders under the Reality Scorecard heading
        assert any(cap.value == legend_en for cap in at.caption)

        # Opening Active Track Cited Benchmark Thresholds reveals the plain-English guide right above the table
        at.session_state["t2_benchmarks_expander"] = True
        at.run(timeout=15)
        assert not at.exception
        bench_exp = at.expander(key="t2_benchmarks_expander")
        assert len(bench_exp.info) == 1
        guide_info = bench_exp.info[0]
        assert guide_info.proto.title == TAB2_BENCHMARKS_GUIDE_TITLE_EN
        assert guide_info.value == TAB2_BENCHMARKS_GUIDE_EN
        assert "never hide or filter out papers in Tab 1" in guide_info.value
        assert "Practical = 100%" in guide_info.value
        assert "Borderline = 60%" in guide_info.value
        assert "Omitted = 25%" in guide_info.value
        assert "Confirmed Lab-Gap = 0%" in guide_info.value

        # Switch Tab 2 to zh-HK: legend, scoring guide, demo archetype badge & table hint all localize cleanly
        at.session_state["lang"] = "zh-HK"
        at.run(timeout=15)
        assert not at.exception
        assert "全文實用化條件審計" in at.subheader[0].value
        assert any(cap.value == legend_zh_hk for cap in at.caption)
        bench_exp_hk = at.expander(key="t2_benchmarks_expander")
        assert len(bench_exp_hk.info) == 1
        assert bench_exp_hk.info[0].proto.title == get_text("tab2_benchmarks_guide_title", "zh-HK")
        assert bench_exp_hk.info[0].value == get_text("tab2_benchmarks_guide", "zh-HK")
        assert "評分標尺，而非檢索篩選器" in bench_exp_hk.info[0].value
        assert "達到商業目標" in legend_zh_hk
        md_hk = "\n".join(m.value for m in at.markdown)
        assert "寬溫域（-40 °C）氟化 QSE 安時級軟包（Nat. Commun. 2025）" in md_hk
        assert any(
            get_text("common_table_double_click_hint", "zh-HK") in cap.value
            for cap in bench_exp_hk.caption
        )


