"""
UI smoke tests, pure Tab 1 analytics tests, and headless `AppTest` verification
for `app.py` and `ui/tab_literature.py` (Task T09).
"""

from __future__ import annotations

import json
import re
import string
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

import app as app_module
from localization import SUPPORTED_LANGUAGES, TRANSLATIONS, get_text, missing_keys
from models import (
    LiteratureScoutEntry,
    PaperRecord,
    SearchQueryConfig,
    SweepStatus,
    TechTrack,
    Tier1AbstractExtraction,
)
from samples.demo_loader import DEMO_QSE_ID, DEMO_SSB_ID, load_demo_literature
from scouting.extractor import (
    Tier1AbstractExtractor,
    init_sweep_checkpoint,
    save_checkpoint_json,
)
from scouting.search import TOP_BATTERY_JOURNALS, SearchResult
from ui import tab_literature
from ui.tab_literature import (
    APPEND_FLASH_KEY,
    GOOGLE_AI_STUDIO_KEY_URL,
    SEARCH_FLASH_KEY,
    SHORTLIST_TOAST_ICON,
    SHORTLIST_TOP5_DONE_ICON,
    _make_checkpoint_download_callable,
    are_top_papers_shortlisted,
    build_checkpoint_from_entries,
    build_radar_chart_alts,
    build_table_editor_key,
    classify_abstract_quality,
    classify_paper_abstract,
    collect_fallback_reasons,
    compute_radar_metrics,
    evaluate_append_state,
    filter_and_sort_entries,
    format_abstract_quality_summary_warning,
    format_append_mismatch_fields,
    format_extraction_method_label,
    format_missing_abstract_card_warning,
    format_partial_abstract_expander_warning,
    format_shortlist_toast_message,
    get_append_query_mismatches,
    is_rsc_journal,
    queries_match_for_append,
    resolve_paper_link_url,
    summarize_abstract_quality,
    sync_shortlist_flags,
)
from ui.widgets import (
    TABLE_DOUBLE_CLICK_HINT_EN,
    escape_markdown_text,
    format_markdown_blockquote,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_PATH = str(REPO_ROOT / "app.py")


def _apply_table_editor_row_edit(at: AppTest, row_idx: int, shortlist_val: bool) -> None:
    """Simulate a real client checkbox click on Tab 1's `st.data_editor`."""
    assert len(at.dataframe) >= 1, "Expected Tab 1 st.data_editor to be mounted"
    wid = at.dataframe[0].proto.id
    ws = at._tree.get_widget_states()
    existing = next((w for w in ws.widgets if w.id == wid), None)
    payload = json.dumps(
        {
            "edited_rows": {str(row_idx): {"shortlist": bool(shortlist_val)}},
            "added_rows": [],
            "deleted_rows": [],
        }
    )
    if existing is not None:
        existing.string_value = payload
    else:
        entry = ws.widgets.add()
        entry.id = wid
        entry.string_value = payload
    at._run(widget_state=ws)


# =============================================================================
# 1. Import Smoke & Localization Parity Tests
# =============================================================================


class TestImportSmokeAndLocalization:
    def test_app_and_tab1_import_cleanly(self) -> None:
        assert callable(app_module.main)
        assert callable(tab_literature.render_literature_tab)
        assert missing_keys() == {}
        assert SUPPORTED_LANGUAGES == ("en", "zh", "zh-HK")

        fmt = string.Formatter()
        badge_re = re.compile(r":(green|blue|orange|red|violet|yellow|gray|grey|primary)-badge\[")
        for key in TRANSLATIONS["en"]:
            placeholders = {
                lang: sorted(
                    (fname, fspec)
                    for _, fname, fspec, _ in fmt.parse(TRANSLATIONS[lang][key])
                    if fname is not None
                )
                for lang in SUPPORTED_LANGUAGES
            }
            assert placeholders["en"] == placeholders["zh"] == placeholders["zh-HK"], key
            badges = {
                lang: badge_re.findall(TRANSLATIONS[lang][key])
                for lang in SUPPORTED_LANGUAGES
            }
            assert badges["en"] == badges["zh"] == badges["zh-HK"], key


# =============================================================================
# 2. Pure Tab 1 Analytics, Filtering & Checkpoint Helpers
# =============================================================================


class TestTab1PureHelpers:
    def test_compute_radar_metrics_on_demo_qse(self) -> None:
        entries = load_demo_literature(DEMO_QSE_ID)
        radar = compute_radar_metrics(entries, top_n=10)

        assert radar.with_abstract_count == len(entries)
        assert radar.triaged_count == len(entries)
        assert radar.unique_institutions >= 8
        assert radar.unique_pis >= 8
        assert radar.unique_countries >= 5
        assert not radar.institutions_df.empty
        assert not radar.pis_df.empty
        assert not radar.countries_df.empty
        assert not radar.velocity_df.empty
        # Velocity cumulative column is monotonically increasing
        cum_vals = radar.velocity_df["cumulative"].tolist()
        assert cum_vals == sorted(cum_vals)
        assert cum_vals[-1] == len(entries)

    def test_filter_and_sort_entries_and_shortlist_sync(self) -> None:
        entries = load_demo_literature(DEMO_QSE_ID)
        # Filter by text query
        subzero = filter_and_sort_entries(entries, text_query="-40", sort_by="relevance")
        assert len(subzero) >= 1
        assert any("Sub-Zero" in e.paper.title or "-40" in (e.extraction.headline_claim or "") for e in subzero)

        # Sort by citations descending
        by_cites = filter_and_sort_entries(entries, sort_by="citations")
        cites = [e.paper.citation_count for e in by_cites]
        assert cites == sorted(cites, reverse=True)

        # Shortlist sync + build checkpoint roundtrip
        ckpt = build_checkpoint_from_entries(entries, keywords="gel polymer electrolyte")
        target_ids = {entries[0].paper.paper_id, entries[1].paper.paper_id}
        sync_shortlist_flags(entries, target_ids, ckpt)

        sl_only = filter_and_sort_entries(entries, shortlisted_only=True)
        assert {e.paper.paper_id for e in sl_only} == target_ids
        assert sum(1 for e in ckpt.entries if e.shortlisted) == 2


# =============================================================================
# 3. Headless Streamlit AppTest Behavioral Verification
# =============================================================================


class TestAppShellAndTab1UI:
    def test_initial_demo_qse_load_renders_radar_and_zero_exceptions(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=15).run()
        assert not at.exception
        assert at.session_state["lang"] == "en"
        assert at.session_state["workspace_mode"] == DEMO_QSE_ID
        assert at.session_state["active_track"] == TechTrack.QSE_LMB.value
        assert len(at.session_state["lit_entries"]) == 14
        # All 4 Global Lab / PI / Country / Velocity ECharts radar charts render
        assert len(at.echarts_chart) == 4
        for chart in at.echarts_chart:
            source_ref = chart.spec["dataset"]["source"]
            df = chart.datasets[source_ref["name"]]
            assert len(df) > 0

    def test_language_toggle_en_to_zh_and_back(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=15).run()
        assert not at.exception
        assert "Li-Ion Frontier Tech Scouting" in at.title[0].value

        # Select non-default Tab 1 formatted selectbox/segmented options before switching language
        at.selectbox(key="t1_batch_size_en").select(15).run()
        at.selectbox(key="t1_sort_en").select("citations").run()
        at.segmented_control(key="t1_view_mode_en").set_value("table").run()
        assert not at.exception
        assert at.session_state["t1_batch_size"] == 15

        # Switch to Simplified Chinese via the sidebar segmented control
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("zh").run()
        assert not at.exception
        assert at.session_state["lang"] == "zh"
        assert "锂电前沿技术探索" in at.title[0].value
        # Workspace Mode, Active Track, and Tab 1 formatted selectboxes immediately remount in Chinese
        # without stale English formatted strings (e.g., '10 (Balanced)') leaking into int()
        assert at.sidebar.selectbox(key="sidebar_workspace_mode_zh").label == get_text(
            "sidebar_mode", "zh"
        )
        assert at.sidebar.selectbox(key="sidebar_active_track_zh").label == get_text(
            "sidebar_track", "zh"
        )
        assert at.selectbox(key="t1_batch_size_zh").value == 15
        assert at.selectbox(key="t1_sort_zh").value == "citations"
        assert at.segmented_control(key="t1_view_mode_zh").value == "table"

        # Switch to Traditional Chinese (Hong Kong) via the sidebar segmented control
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("zh-HK").run()
        assert not at.exception
        assert at.session_state["lang"] == "zh-HK"
        assert "鋰電前沿技術探索" in at.title[0].value
        assert at.sidebar.selectbox(key="sidebar_workspace_mode_zh-HK").label == get_text(
            "sidebar_mode", "zh-HK"
        )
        assert at.sidebar.selectbox(key="sidebar_active_track_zh-HK").label == get_text(
            "sidebar_track", "zh-HK"
        )
        assert at.selectbox(key="t1_batch_size_zh-HK").value == 15
        assert at.selectbox(key="t1_sort_zh-HK").value == "citations"
        assert at.segmented_control(key="t1_view_mode_zh-HK").value == "table"

        # Switch back to English
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("en").run()
        assert not at.exception
        assert at.session_state["lang"] == "en"
        assert "Li-Ion Frontier Tech Scouting" in at.title[0].value
        assert at.sidebar.selectbox(key="sidebar_workspace_mode_en").label == "Workspace Mode"
        assert at.sidebar.selectbox(key="sidebar_active_track_en").label == "Active Technology Track"
        assert at.selectbox(key="t1_batch_size_en").value == 15

    def test_workspace_mode_switch_demo_qse_to_ssb_and_custom(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=15).run()
        assert not at.exception

        # Switch to Demo SSB
        at.sidebar.selectbox(key="sidebar_workspace_mode_en").select(DEMO_SSB_ID).run()
        assert not at.exception
        assert at.session_state["workspace_mode"] == DEMO_SSB_ID
        assert at.session_state["active_track"] == TechTrack.SSB.value
        assert len(at.session_state["lit_entries"]) == 15
        assert len(at.echarts_chart) == 4

        # Switch to Custom Live Scouting mode
        at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
        assert not at.exception
        assert at.session_state["workspace_mode"] == "custom"
        assert len(at.session_state["lit_entries"]) == 0

    def test_fill_top_battery_journals_helper_and_shortlist_controls(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=15).run()
        assert not at.exception

        # Click "Fill Top Battery Journals" helper button
        at.button(key="t1_fill_top_journals_btn").click().run()
        assert not at.exception
        assert at.session_state["t1_journals"] == ", ".join(TOP_BATTERY_JOURNALS)

        # Clear shortlist then shortlist top 5
        at.button(key="t1_shortlist_clear_btn").click().run()
        assert not at.exception
        assert len(at.session_state["lit_shortlist_ids"]) == 0

        at.button(key="t1_shortlist_top5_btn").click().run()
        assert not at.exception
        assert len(at.session_state["lit_shortlist_ids"]) == 5

    def test_editable_benchmark_thresholds_validation_and_reset(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=15).run()
        assert not at.exception

        # Edit practical areal loading min to 4.0 mAh/cm2
        at.sidebar.number_input(key="bench_qse_lmb_areal_loading_practical_min").set_value(4.0).run()
        assert not at.exception
        assert at.session_state["benchmark_profiles"]["qse_lmb"].areal_loading_practical_min == 4.0

        # Invalid ordering (practical < borderline) shows a friendly warning (no raw Pydantic error)
        at.sidebar.number_input(key="bench_qse_lmb_areal_loading_practical_min").set_value(1.5).run()
        assert not at.exception
        assert len(at.sidebar.error) == 0
        assert len(at.sidebar.warning) >= 1
        warn_text = at.sidebar.warning[0].value
        assert "pydantic" not in warn_text.lower()
        assert "mAh/cm²" in warn_text
        # Previous valid value (4.0) remains active until user fixes ordering or resets
        assert at.session_state["benchmark_profiles"]["qse_lmb"].areal_loading_practical_min == 4.0

        # Reset restores literature default (3.0)
        at.sidebar.button(key="sidebar_bench_reset_btn_qse_lmb").click().run()
        assert not at.exception
        assert len(at.sidebar.warning) == 0
        assert at.session_state["benchmark_profiles"]["qse_lmb"].areal_loading_practical_min == 3.0

    def test_custom_search_chunked_autosweep_and_checkpoint_resume(self) -> None:
        sample_papers = [
            PaperRecord(
                paper_id="W9001",
                title="In-situ Gel-Polymer Electrolyte for 4.0 mAh/cm2 NCM811||Li Pouch Cells",
                authors=["A. First", "B. Senior"],
                last_author_pi="B. Senior",
                institutions=["Stanford University"],
                countries=["US"],
                year=2025,
                venue="Nature Energy",
                abstract=(
                    "An in-situ gel-polymer electrolyte with 18 wt% fluorinated plasticizer enables "
                    "NCM811||Li pouch cells retaining 85% capacity over 300 cycles at -20 C."
                ),
                citation_count=55,
            ),
            PaperRecord(
                paper_id="W9002",
                title="Sulfide Argyrodite Li6PS5Cl Solid-State Battery Under 2 MPa Stack Pressure",
                authors=["C. Researcher", "D. Lead"],
                last_author_pi="D. Lead",
                institutions=["Tsinghua University"],
                countries=["CN"],
                year=2026,
                venue="Joule",
                abstract=(
                    "A sulfide Li6PS5Cl all-solid-state electrolyte delivers 2.5 mS/cm ionic conductivity "
                    "and stable cycling in coin full cells under 2 MPa low stack pressure."
                ),
                citation_count=22,
            ),
        ]
        mock_search_result = SearchResult(
            papers=sample_papers,
            next_cursor=None,
            total_available=2,
            resolved_sources={"Nature Energy": "S2764984488"},
            source_api="openalex",
        )

        with patch("scouting.search.FrontierSearchClient.search_papers", return_value=mock_search_result):
            at = AppTest.from_file(APP_PATH, default_timeout=15).run()
            # Switch to Custom mode
            at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
            assert not at.exception

            # Run Phase A OpenAlex search
            at.text_input(key="t1_keywords").set_value("gel polymer electrolyte").run()
            at.text_input(key="t1_journals").set_value("Nature Energy").run()
            at.button(key="t1_fetch_btn").click().run()
            assert not at.exception
            assert len(at.session_state["lit_entries"]) == 2
            assert len(at.echarts_chart) == 4
            assert at.session_state["lit_checkpoint"].status == SweepStatus.IDLE

            # Run Phase B chunked Auto-Sweep (offline heuristic mode since no Gemini key)
            at.session_state["gemini_api_key"] = ""
            at.button(key="t1_start_sweep_btn").click().run()
            assert not at.exception
            ckpt = at.session_state["lit_checkpoint"]
            assert ckpt.status == SweepStatus.COMPLETED
            assert len(ckpt.processed_paper_ids) == 2
            assert all(e.extraction is not None for e in at.session_state["lit_entries"])

        # Verify checkpoint JSON upload & restore flow
        saved_ckpt = init_sweep_checkpoint(
            SearchQueryConfig(keywords="restored sulfide topic", journal_filter=["Joule"]),
            sample_papers[:1],
        )
        saved_ckpt.entries[0].shortlisted = True
        saved_ckpt.entries[0].paper.shortlisted = True
        ckpt_bytes = save_checkpoint_json(saved_ckpt).encode("utf-8")

        at2 = AppTest.from_file(APP_PATH, default_timeout=15).run()
        at2.file_uploader(key="t1_ckpt_uploader").upload("saved_ckpt.json", ckpt_bytes).run()
        at2.button(key="t1_ckpt_apply_btn").click().run()
        assert not at2.exception
        assert len(at2.session_state["lit_entries"]) == 1
        assert at2.session_state["lit_entries"][0].paper.paper_id == "W9001"
        assert "W9001" in at2.session_state["lit_shortlist_ids"]
        assert at2.session_state["t1_keywords"] == "restored sulfide topic"


# =============================================================================
# 4. Task T14j Regression Tests (U-02, U-03, U-08/09, U-10, U-11, U-15, U-16/17)
# =============================================================================


class TestTab1T14jRegressions:
    def test_u03_table_editor_key_scoping_and_clear_sort_filter_integrity(self) -> None:
        # Pure key fingerprint checks
        k_r0_ab = build_table_editor_key(["P1", "P2"], rev=0, lang="en")
        k_r1_ab = build_table_editor_key(["P1", "P2"], rev=1, lang="en")
        k_r0_ba = build_table_editor_key(["P2", "P1"], rev=0, lang="en")
        k_r0_zh = build_table_editor_key(["P1", "P2"], rev=0, lang="zh")
        assert len({k_r0_ab, k_r1_ab, k_r0_ba, k_r0_zh}) == 4

        # Live AppTest flow in Table Editor mode
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        assert not at.exception
        at.segmented_control(key="t1_view_mode_en").set_value("table").run()
        assert not at.exception

        # Identify the first un-shortlisted row in the rendered table
        displayed = filter_and_sort_entries(at.session_state["lit_entries"], sort_by="relevance")
        initial_sl = set(at.session_state["lit_shortlist_ids"])
        target_idx = next(
            i for i, e in enumerate(displayed) if e.paper.paper_id not in initial_sl
        )
        target_pid = displayed[target_idx].paper.paper_id

        # Simulate checking that row in st.data_editor
        _apply_table_editor_row_edit(at, target_idx, True)
        assert not at.exception
        assert target_pid in at.session_state["lit_shortlist_ids"]
        assert len(at.session_state["lit_shortlist_ids"]) == len(initial_sl) + 1

        # Clicking "Clear shortlist" while in Table mode MUST NOT be reverted by stale edited_rows
        rev_before_clear = at.session_state["t1_table_editor_rev"]
        at.button(key="t1_shortlist_clear_btn").click().run()
        assert not at.exception
        assert at.session_state["t1_table_editor_rev"] > rev_before_clear
        assert len(at.session_state["lit_shortlist_ids"]) == 0
        # Extra rerun confirms stale edited_rows do not resurface
        at.run()
        assert not at.exception
        assert len(at.session_state["lit_shortlist_ids"]) == 0

        # Clicking "Shortlist top 5" while in Table mode stays intact
        at.button(key="t1_shortlist_top5_btn").click().run()
        assert not at.exception
        assert len(at.session_state["lit_shortlist_ids"]) == 5

        # Edit one additional row in Table mode, then Sort and Filter -> shortlist IDs stay exact
        displayed2 = filter_and_sort_entries(at.session_state["lit_entries"], sort_by="relevance")
        sl_after_top5 = set(at.session_state["lit_shortlist_ids"])
        extra_idx = next(
            i for i, e in enumerate(displayed2) if e.paper.paper_id not in sl_after_top5
        )
        extra_pid = displayed2[extra_idx].paper.paper_id
        _apply_table_editor_row_edit(at, extra_idx, True)
        assert not at.exception
        expected_sl = sl_after_top5 | {extra_pid}
        assert set(at.session_state["lit_shortlist_ids"]) == expected_sl

        # Change Sort (relevance -> citations -> year) -> shortlist must NOT be corrupted
        at.selectbox(key="t1_filter_sort_en").select("citations").run()
        assert not at.exception
        assert set(at.session_state["lit_shortlist_ids"]) == expected_sl

        at.selectbox(key="t1_filter_sort_en").select("year").run()
        assert not at.exception
        assert set(at.session_state["lit_shortlist_ids"]) == expected_sl

        # Apply text filter -> shortlist must NOT be corrupted
        at.text_input(key="t1_filter_text").set_value("electrolyte").run()
        assert not at.exception
        assert set(at.session_state["lit_shortlist_ids"]) == expected_sl

    def test_u02_tab1_inputs_and_filters_survive_tab_switches_and_tab4_handoff(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=25).run()
        assert not at.exception

        # Switch to Custom mode and populate stateful Phase A & Phase B inputs
        at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
        assert not at.exception
        at.text_input(key="t1_keywords").set_value("fluorinated gel polymer electrolyte").run()
        at.text_input(key="t1_journals").set_value("Nature Energy, Joule").run()
        at.number_input(key="t1_year_from").set_value(2022).run()
        at.number_input(key="t1_year_to").set_value(2025).run()
        at.selectbox(key="t1_sort_en").select("citations").run()
        at.selectbox(key="t1_sweep_preset_en").select("custom").run()
        at.number_input(key="t1_custom_max_papers").set_value(150).run()
        at.checkbox(key="t1_backfill_abstracts").set_value(False).run()
        at.checkbox(key="t1_require_abstract").set_value(True).run()
        at.selectbox(key="t1_batch_size_en").select(15).run()
        at.number_input(key="t1_max_llm_requests").set_value(40).run()
        at.number_input(key="t1_chunk_batches").set_value(3).run()
        assert not at.exception

        # Navigate Tab 1 -> Tab 2 -> Tab 4 and verify t1_keywords survives for Tab 4 handoff
        at.session_state["main_tabs_en"] = get_text(app_module.TAB_LABEL_KEYS[1], "en")
        at.run()
        assert not at.exception
        assert at.session_state["t1_keywords"] == "fluorinated gel polymer electrolyte"

        at.session_state["main_tabs_en"] = get_text(app_module.TAB_LABEL_KEYS[3], "en")
        at.run()
        assert not at.exception
        assert at.session_state["t1_keywords"] == "fluorinated gel polymer electrolyte"

        # Return to Tab 1 and verify EVERY stateful search/budget control survived
        at.session_state["main_tabs_en"] = get_text(app_module.TAB_LABEL_KEYS[0], "en")
        at.run()
        assert not at.exception
        assert at.text_input(key="t1_keywords").value == "fluorinated gel polymer electrolyte"
        assert at.text_input(key="t1_journals").value == "Nature Energy, Joule"
        assert at.number_input(key="t1_year_from").value == 2022
        assert at.number_input(key="t1_year_to").value == 2025
        assert at.selectbox(key="t1_sort_en").value == "citations"
        assert at.selectbox(key="t1_sweep_preset_en").value == "custom"
        assert at.number_input(key="t1_custom_max_papers").value == 150
        assert at.checkbox(key="t1_backfill_abstracts").value is False
        assert at.checkbox(key="t1_require_abstract").value is True
        assert at.selectbox(key="t1_batch_size_en").value == 15
        assert at.number_input(key="t1_max_llm_requests").value == 40
        assert at.number_input(key="t1_chunk_batches").value == 3

        # Also verify Demo mode deck filters survive Tab 1 -> Tab 2 -> Tab 1
        at.sidebar.selectbox(key="sidebar_workspace_mode_en").select(DEMO_QSE_ID).run()
        assert not at.exception
        at.text_input(key="t1_filter_text").set_value("pouch").run()
        at.slider(key="t1_filter_min_score").set_value(5.0).run()
        at.toggle(key="t1_filter_shortlist_only").set_value(True).run()
        at.session_state["main_tabs_en"] = get_text(app_module.TAB_LABEL_KEYS[1], "en")
        at.run()
        at.session_state["main_tabs_en"] = get_text(app_module.TAB_LABEL_KEYS[0], "en")
        at.run()
        assert not at.exception
        assert at.text_input(key="t1_filter_text").value == "pouch"
        assert at.slider(key="t1_filter_min_score").value == 5.0
        assert at.toggle(key="t1_filter_shortlist_only").value is True

    def test_u11_phase_a_warnings_render_cleanly(self) -> None:
        paper = PaperRecord(
            paper_id="W7001",
            title="High-Voltage Quasi-Solid Electrolyte Study",
            authors=["A. Researcher"],
            last_author_pi="A. Researcher",
            institutions=["MIT"],
            countries=["US"],
            year=2025,
            venue="Joule",
            abstract="A quasi-solid gel electrolyte operating at $100/kWh target cost.",
            citation_count=10,
        )
        mock_res = SearchResult(
            papers=[paper],
            next_cursor=None,
            total_available=1,
            resolved_sources={},
            source_api="semantic_scholar",
            warnings=[
                "OpenAlex returned 429; automatically fell back to Semantic Scholar.",
                "Europe PMC abstract backfill capped at 50 DOIs.",
            ],
        )
        with patch("scouting.search.FrontierSearchClient.search_papers", return_value=mock_res):
            at = AppTest.from_file(APP_PATH, default_timeout=20).run()
            at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
            at.text_input(key="t1_keywords").set_value("quasi-solid electrolyte").run()
            at.button(key="t1_fetch_btn").click().run()
            assert not at.exception
            warn_blob = "\n".join(w.value for w in at.warning)
            assert "Semantic Scholar" in warn_blob
            assert "Europe PMC" in warn_blob

    @pytest.mark.parametrize(
        "terminal_status",
        [
            SweepStatus.PAUSED,
            SweepStatus.QUOTA_PAUSED,
            SweepStatus.STOPPED,
            SweepStatus.COMPLETED,
        ],
    )
    def test_u11_last_error_and_fallback_banner_surface_across_all_states(
        self, terminal_status: SweepStatus
    ) -> None:
        paper = PaperRecord(
            paper_id="W7101",
            title="Sulfide Solid Electrolyte Interphase Study",
            authors=["J. Lead"],
            last_author_pi="J. Lead",
            institutions=["Stanford University"],
            countries=["US"],
            year=2025,
            venue="Nature Energy",
            abstract="All-solid-state sulfide Li6PS5Cl electrolyte tested in pouch full cells.",
            citation_count=18,
        )
        ckpt = init_sweep_checkpoint(SearchQueryConfig(keywords="sulfide"), [paper])
        ckpt.entries[0].extraction = Tier1AbstractExtraction(
            paper_id="W7101",
            electrolyte_or_tech_class="Sulfide SSE",
            relevance_score=7.5,
            extraction_method="heuristic_fallback",
        )
        ckpt.processed_paper_ids = ["W7101"]
        ckpt.status = terminal_status
        ckpt.last_error = "Gemini API authentication failed (401): invalid API key."

        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        at.session_state["lit_checkpoint"] = ckpt
        at.session_state["lit_entries"] = list(ckpt.entries)
        at.session_state["lit_sweep_active"] = False
        at.run()
        assert not at.exception

        all_alerts = "\n".join(
            [w.value for w in at.warning] + [e.value for e in at.error]
        )
        assert "authentication failed" in all_alerts
        assert "Rule-based fallback applied" in "\n".join(w.value for w in at.warning)
        if terminal_status == SweepStatus.COMPLETED:
            # Must NOT display a misleading green success banner when fallback/error occurred
            assert len(at.success) == 0

    def test_u11_leaving_tab1_auto_pauses_active_sweep(self) -> None:
        paper = PaperRecord(
            paper_id="W7201",
            title="Pending Abstract Paper",
            authors=["K. Author"],
            last_author_pi="K. Author",
            institutions=["ETH Zurich"],
            countries=["CH"],
            year=2025,
            venue="Joule",
            abstract="Sufficiently long abstract for Tier 1 battery triage testing.",
            citation_count=5,
        )
        ckpt = init_sweep_checkpoint(SearchQueryConfig(keywords="battery"), [paper])
        ckpt.status = SweepStatus.RUNNING

        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        at.session_state["lit_checkpoint"] = ckpt
        at.session_state["lit_entries"] = list(ckpt.entries)
        at.session_state["lit_sweep_active"] = True

        # Leave Tab 1 -> switch to Tab 2
        at.session_state["main_tabs_en"] = get_text(app_module.TAB_LABEL_KEYS[1], "en")
        at.run()
        assert not at.exception
        assert at.session_state["lit_sweep_active"] is False
        assert at.session_state["lit_checkpoint"].status == SweepStatus.PAUSED

        # Returning to Tab 1 must stay paused and NOT trigger run_sweep_chunk
        with patch(
            "scouting.extractor.Tier1AbstractExtractor.run_sweep_chunk",
            side_effect=AssertionError("Auto-sweep should remain paused after returning to Tab 1"),
        ):
            at.session_state["main_tabs_en"] = get_text(app_module.TAB_LABEL_KEYS[0], "en")
            at.run()
            assert not at.exception
            assert at.session_state["lit_sweep_active"] is False

    def test_u08_u09_phase_a_and_checkpoint_clear_stale_toggles_and_filters(self) -> None:
        papers = [
            PaperRecord(
                paper_id="W8001",
                title="Fresh Search Paper 1",
                authors=["A. PI"],
                last_author_pi="A. PI",
                institutions=["Tsinghua University"],
                countries=["CN"],
                year=2026,
                venue="Nature Energy",
                abstract="In-situ gel polymer electrolyte for high-loading pouch cells.",
                citation_count=30,
            ),
            PaperRecord(
                paper_id="W8002",
                title="Fresh Search Paper 2",
                authors=["B. PI"],
                last_author_pi="B. PI",
                institutions=["Stanford University"],
                countries=["US"],
                year=2025,
                venue="Joule",
                abstract="Low-temperature fluorinated electrolyte for lithium metal batteries.",
                citation_count=15,
            ),
        ]
        mock_res = SearchResult(
            papers=papers,
            next_cursor=None,
            total_available=2,
            resolved_sources={},
            source_api="openalex",
        )
        with patch("scouting.search.FrontierSearchClient.search_papers", return_value=mock_res):
            at = AppTest.from_file(APP_PATH, default_timeout=20).run()
            # Enable shortlist-only filter & inject stale card toggle keys before Phase A search
            at.toggle(key="t1_filter_shortlist_only").set_value(True).run()
            at.session_state["t1_sl_W8001"] = True
            at.session_state["t1_sl_STALE_OLD"] = True
            at.text_input(key="t1_keywords").set_value("fresh battery topic").run()
            at.button(key="t1_fetch_btn").click().run()
            assert not at.exception

            assert at.session_state["t1_filter_shortlist_only"] is False
            assert "t1_sl_STALE_OLD" not in at.session_state
            assert at.toggle(key="t1_sl_W8001").value is False
            assert len(at.session_state["lit_shortlist_ids"]) == 0
            # Sidebar KPIs and header Shortlist badge reflect updated counts on same rerun
            assert at.sidebar.metric[0].value == "2"
            assert at.sidebar.metric[1].value == "0"
            assert any("Shortlisted: 0" in m.value for m in at.main.markdown)
            # Newly fetched papers are visible (not hidden by stale shortlist-only filter)
            assert not any("No papers match" in info.value for info in at.info)

        # Checkpoint load also purges stale toggles and resets t1_filter_shortlist_only
        saved_ckpt = init_sweep_checkpoint(SearchQueryConfig(keywords="ckpt topic"), papers)
        saved_ckpt.entries[0].shortlisted = True
        saved_ckpt.entries[0].paper.shortlisted = True
        ckpt_bytes = save_checkpoint_json(saved_ckpt).encode("utf-8")

        at2 = AppTest.from_file(APP_PATH, default_timeout=20).run()
        at2.toggle(key="t1_filter_shortlist_only").set_value(True).run()
        at2.session_state["t1_sl_W8002"] = True
        at2.session_state["t1_sl_STALE_CKPT"] = True
        at2.file_uploader(key="t1_ckpt_uploader").upload("ckpt.json", ckpt_bytes).run()
        at2.button(key="t1_ckpt_apply_btn").click().run()
        assert not at2.exception
        assert at2.session_state["t1_filter_shortlist_only"] is False
        assert "t1_sl_STALE_CKPT" not in at2.session_state
        assert at2.toggle(key="t1_sl_W8001").value is True
        assert at2.toggle(key="t1_sl_W8002").value is False
        assert at2.sidebar.metric[0].value == "2"
        assert at2.sidebar.metric[1].value == "1"

    def test_u10_checkpoint_download_is_lazy_and_not_serialized_on_reruns(self) -> None:
        with patch(
            "ui.tab_literature.save_checkpoint_json",
            wraps=save_checkpoint_json,
        ) as spy_save:
            at = AppTest.from_file(APP_PATH, default_timeout=20).run()
            assert not at.exception
            at.text_input(key="t1_filter_text").set_value("gel").run()
            assert not at.exception
            assert spy_save.call_count == 0

        # Direct verification of the lazy download callable itself
        entries = load_demo_literature(DEMO_QSE_ID)[:2]
        ckpt = build_checkpoint_from_entries(entries, keywords="qse lazy test")
        original_updated_at = ckpt.updated_at
        serializer = _make_checkpoint_download_callable(ckpt)
        raw_bytes = serializer()
        assert isinstance(raw_bytes, bytes)
        parsed = json.loads(raw_bytes.decode("utf-8"))
        assert len(parsed["entries"]) == 2
        assert ckpt.updated_at == original_updated_at

    def test_u15_link_column_uses_none_for_missing_urls_and_accurate_label_and_dynamic_alts(
        self,
    ) -> None:
        p_oa = PaperRecord(
            paper_id="U1",
            title="Paper With OA PDF",
            authors=["A. One"],
            year=2025,
            open_access_pdf_url="https://example.org/oa.pdf",
            landing_page_url="https://publisher.example.org/1",
            doi="10.1000/oa1",
        )
        p_paywalled = PaperRecord(
            paper_id="U2",
            title="Paper With Paywalled Landing Only",
            authors=["B. Two"],
            year=2025,
            landing_page_url="https://publisher.example.org/paywalled",
        )
        p_doi = PaperRecord(
            paper_id="U3",
            title="Paper With DOI Only",
            authors=["C. Three"],
            year=2025,
            doi="10.1038/s41560-025-00001-x",
        )
        p_none = PaperRecord(
            paper_id="U4",
            title="Paper With No URL",
            authors=["D. Four"],
            year=2025,
        )
        assert resolve_paper_link_url(p_oa) == "https://example.org/oa.pdf"
        assert resolve_paper_link_url(p_paywalled) == "https://publisher.example.org/paywalled"
        assert resolve_paper_link_url(p_doi) == "https://doi.org/10.1038/s41560-025-00001-x"
        assert resolve_paper_link_url(p_none) is None

        # Verify in live AppTest Table Editor: None (never "") and "PDF / DOI" column config
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        at.session_state["lit_entries"] = [
            LiteratureScoutEntry(paper=p) for p in (p_oa, p_paywalled, p_doi, p_none)
        ]
        at.session_state["lit_checkpoint"] = None
        at.session_state["lit_shortlist_ids"] = set()
        at.segmented_control(key="t1_view_mode_en").set_value("table").run()
        assert not at.exception

        df_rendered = at.dataframe[0].value
        urls = df_rendered["pdf_url"].tolist()
        assert "" not in urls
        assert pd.isna(urls[-1]) or urls[-1] is None
        col_cfg = json.loads(at.dataframe[0].proto.columns)
        assert col_cfg["pdf_url"]["label"] == "PDF / DOI"
        assert col_cfg["pdf_url"]["type_config"]["display_text"] == "PDF / DOI"

        # Verify dynamic takeaway chart alts in EN, ZH & ZH-HK contain zero chart-type prefixes
        demo_entries = load_demo_literature(DEMO_QSE_ID)
        radar = compute_radar_metrics(demo_entries, top_n=10)
        forbidden_prefixes = ("bar chart", "horizontal bar", "line chart", "combo chart", "柱状图", "折线图", "柱狀圖", "折線圖")
        for lang_code in SUPPORTED_LANGUAGES:
            alts = build_radar_chart_alts(radar, lang_code)
            assert set(alts.keys()) == {"institutions", "pis", "countries", "velocity"}
            top_inst = str(radar.institutions_df.iloc[-1]["institution"])
            top_pi = str(radar.pis_df.iloc[-1]["pi"])
            top_cc = str(radar.countries_df.iloc[0]["country"])
            assert top_inst in alts["institutions"]
            assert top_pi in alts["pis"]
            assert top_cc in alts["countries"]
            for alt_val in alts.values():
                low = alt_val.lower()
                for bad in forbidden_prefixes:
                    assert bad not in low

    def test_u16_u17_abstract_escaping_shared_widgets_and_zero_deprecated_apis(self) -> None:
        # Pure escaping helper checks
        assert r"\$100/kWh" in escape_markdown_text("Cost target $100/kWh vs $150/kWh")
        assert r"\*in situ\*" in escape_markdown_text("*in situ* gelation")
        bq = format_markdown_blockquote(
            "Line 1 costs $100/kWh\n1. Second line with _x_ = 0.5",
            lead_markdown="**Claim:** ",
        )
        assert bq.startswith("> **Claim:** Line 1 costs \\$100/kWh\n> 1\\. Second line")

        # AppTest rendering an abstract with $ and Markdown tokens uses st.text (literal, no KaTeX)
        tricky_paper = PaperRecord(
            paper_id="M1",
            title="Sub-$100/kWh *In Situ* Gel Electrolyte for LiNi0.8Co0.1Mn0.1O2",
            authors=["M. Author"],
            last_author_pi="M. Author",
            institutions=["Test University"],
            countries=["US"],
            year=2025,
            venue="Joule",
            abstract="Projected cost $95/kWh vs $140/kWh using *in situ* Li6PS5Cl with _x_ = 0.5.",
            citation_count=42,
        )
        tricky_entry = LiteratureScoutEntry(
            paper=tricky_paper,
            extraction=Tier1AbstractExtraction(
                paper_id="M1",
                electrolyte_or_tech_class="QSE ($95/kWh)",
                headline_claim="Costs $95/kWh at _x_ = 0.5\n1. Retains 90% over 300 cycles",
                relevance_score=9.1,
                extraction_method="gemini",
            ),
        )
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        at.session_state["lit_entries"] = [tricky_entry]
        at.session_state["lit_checkpoint"] = None
        at.session_state["lit_shortlist_ids"] = set()
        at.run()
        assert not at.exception
        # Abstract rendered literally via st.text (zero Markdown/KaTeX parsing)
        assert any("$95/kWh vs $140/kWh" in txt.value for txt in at.text)
        # Title and blockquote escape $ safely inside st.markdown
        md_blob = "\n".join(m.value for m in at.markdown)
        assert r"Sub-\$100/kWh" in md_blob
        assert r"Costs \$95/kWh" in md_blob

        # U-17 & hygiene: no duplicated local _lang_* helpers and zero deprecated Streamlit APIs
        src = (REPO_ROOT / "ui" / "tab_literature.py").read_text(encoding="utf-8")
        assert "def _lang_selectbox" not in src
        assert "def _lang_segmented_control" not in src
        assert "def _escape_badge_text" not in src
        assert "from ui.widgets import" in src
        for deprecated in (
            "use_container_width",
            "unsafe_allow_html",
            "unsafe_allow_javascript",
            "st.radio(",
            "st.experimental_rerun",
        ):
            assert deprecated not in src, f"Deprecated API {deprecated!r} found in tab_literature.py"


# =============================================================================
# 5. Phase B Hardening UI Tests: Badges, Table Scoring, Redaction, Retry,
#    Offline-Rules Button & Checkpoint Fallback Round-Trip
# =============================================================================


class TestTab1PhaseBHardeningUI:
    def _make_mixed_checkpoint(self):
        p1 = PaperRecord(
            paper_id="P_GEM",
            title="Gemini Scored Gel Polymer Paper",
            authors=["A. First", "B. PI"],
            last_author_pi="B. PI",
            institutions=["MIT"],
            countries=["US"],
            year=2025,
            venue="Nature Energy",
            abstract="In-situ gel polymer electrolyte for high-loading NCM811 pouch cells.",
            citation_count=40,
        )
        p2 = PaperRecord(
            paper_id="P_FB",
            title="Fallback Scored Sulfide Paper",
            authors=["C. Author", "D. PI"],
            last_author_pi="D. PI",
            institutions=["Stanford University"],
            countries=["US"],
            year=2025,
            venue="Joule",
            abstract="Sulfide argyrodite Li6PS5Cl all-solid-state electrolyte under 2 MPa stack pressure.",
            citation_count=25,
        )
        ckpt = init_sweep_checkpoint(SearchQueryConfig(keywords="solid electrolyte", batch_size=5), [p1, p2])
        ckpt.entries[0].extraction = Tier1AbstractExtraction(
            paper_id="P_GEM",
            electrolyte_or_tech_class="In-situ Gel-Polymer (QSE)",
            relevance_score=9.1,
            extraction_method="gemini",
        )
        ckpt.entries[0].shortlisted = True
        ckpt.entries[0].paper.shortlisted = True
        ckpt.entries[1].extraction = Tier1AbstractExtraction(
            paper_id="P_FB",
            electrolyte_or_tech_class="Sulfide SSE",
            relevance_score=7.4,
            extraction_method="heuristic_fallback",
            fallback_reason="Gemini returned an empty response with no output text for this abstract.",
        )
        ckpt.processed_paper_ids = ["P_GEM", "P_FB"]
        ckpt.status = SweepStatus.COMPLETED
        ckpt.fallback_reasons = [
            "Gemini returned an empty response with no output text for this abstract."
        ]
        return ckpt

    def test_fallback_badge_on_cards_table_scoring_column_and_key_redaction(self) -> None:
        fake_key = "AIzaSySecretUiRedactionTestKey123456789"
        ckpt = self._make_mixed_checkpoint()
        ckpt.last_error = f"Temporary issue with token {fake_key}"
        ckpt.fallback_reasons = [f"Gemini returned invalid JSON (key={fake_key})"]
        ckpt.entries[1].extraction.fallback_reason = f"Gemini returned invalid JSON ({fake_key})"

        # Pure helper checks
        reasons = collect_fallback_reasons(ckpt.entries, ckpt)
        assert len(reasons) == 2
        assert all(fake_key not in r for r in reasons)
        assert format_extraction_method_label(ckpt.entries[0].extraction, "en") == "Gemini AI"
        assert format_extraction_method_label(ckpt.entries[1].extraction, "en") == "Rule-based fallback"
        assert format_extraction_method_label(None, "en") == "Pending"

        # Cards view: fallback badge + plain reason visible; API key redacted; Retry button hidden when no key
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        at.session_state["gemini_api_key"] = ""
        at.session_state["lit_checkpoint"] = ckpt
        at.session_state["lit_entries"] = list(ckpt.entries)
        at.session_state["lit_shortlist_ids"] = {"P_GEM"}
        at.session_state["lit_sweep_active"] = False
        at.run()
        assert not at.exception

        md_blob = "\n".join(m.value for m in at.markdown)
        cap_blob = "\n".join(c.value for c in at.caption)
        warn_blob = "\n".join(w.value for w in at.warning)
        assert "Rule-based fallback" in md_blob
        assert "Rule-based fallback reason:" in cap_blob
        assert "invalid JSON" in warn_blob
        assert fake_key not in md_blob
        assert fake_key not in cap_blob
        assert fake_key not in warn_blob
        # Retry button MUST NOT render when no Gemini API key is active
        assert all(b.key != "t1_retry_fallback_btn" for b in at.button)

        # Table Editor view: "Scoring" column distinguishes Gemini AI vs Rule-based fallback
        at.segmented_control(key="t1_view_mode_en").set_value("table").run()
        assert not at.exception
        df_rendered = at.dataframe[0].value
        assert "scoring" in df_rendered.columns
        scoring_by_title = dict(zip(df_rendered["title"].tolist(), df_rendered["scoring"].tolist()))
        assert scoring_by_title["Gemini Scored Gel Polymer Paper"] == "Gemini AI"
        assert scoring_by_title["Fallback Scored Sulfide Paper"] == "Rule-based fallback"

    def test_retry_fallback_button_resets_only_fallback_papers_and_reruns_with_gemini(self) -> None:
        ckpt = self._make_mixed_checkpoint()
        retried_ids: list[str] = []

        def fake_run_chunk(self_ext, live_ckpt, **kwargs):
            pending = [
                e.paper for e in live_ckpt.entries if e.extraction is None
            ]
            retried_ids.extend(p.paper_id for p in pending)
            for e in live_ckpt.entries:
                if e.extraction is None:
                    e.extraction = Tier1AbstractExtraction(
                        paper_id=e.paper.paper_id,
                        electrolyte_or_tech_class="Sulfide Argyrodite (Gemini Retried)",
                        relevance_score=8.9,
                        extraction_method="gemini",
                    )
                    if e.paper.paper_id not in live_ckpt.processed_paper_ids:
                        live_ckpt.processed_paper_ids.append(e.paper.paper_id)
            live_ckpt.llm_requests_used += 1
            live_ckpt.status = SweepStatus.COMPLETED
            live_ckpt.fallback_reasons = []
            live_ckpt.last_error = None
            return live_ckpt

        with patch.object(Tier1AbstractExtractor, "run_sweep_chunk", fake_run_chunk):
            at = AppTest.from_file(APP_PATH, default_timeout=20).run()
            at.sidebar.text_input(key="sidebar_gemini_key_input").set_value(
                "AIzaSyDummyActiveKeyForUiTest1234567890"
            ).run()
            at.session_state["lit_checkpoint"] = ckpt
            at.session_state["lit_entries"] = list(ckpt.entries)
            at.session_state["lit_shortlist_ids"] = {"P_GEM"}
            at.session_state["lit_sweep_active"] = False
            at.run()
            assert not at.exception

            # Retry button is visible when API key is active and >=1 fallback paper exists
            retry_btn = at.button(key="t1_retry_fallback_btn")
            assert "Retry 1 fallback papers with Gemini" in retry_btn.label

            retry_btn.click().run()
            assert not at.exception

            # ONLY the fallback paper P_FB was re-run; P_GEM and its shortlist flag stayed intact
            assert retried_ids == ["P_FB"]
            entries_by_id = {e.paper.paper_id: e for e in at.session_state["lit_entries"]}
            assert entries_by_id["P_GEM"].extraction.extraction_method == "gemini"
            assert entries_by_id["P_GEM"].extraction.relevance_score == pytest.approx(9.1)
            assert "P_GEM" in at.session_state["lit_shortlist_ids"]
            assert entries_by_id["P_FB"].extraction.extraction_method == "gemini"
            assert entries_by_id["P_FB"].extraction.relevance_score == pytest.approx(8.9)
            # After all fallbacks succeed, Retry button disappears cleanly
            assert all(b.key != "t1_retry_fallback_btn" for b in at.button)

    def test_paused_outage_offers_offline_rules_button_and_checkpoint_roundtrip_preserves_fallbacks(
        self,
    ) -> None:
        ckpt = self._make_mixed_checkpoint()
        # Simulate outage pause where P_GEM succeeded and P_FB is still pending
        ckpt.entries[1].extraction = None
        ckpt.processed_paper_ids = ["P_GEM"]
        ckpt.status = SweepStatus.PAUSED
        ckpt.fallback_reasons = []
        ckpt.last_error = (
            "Gemini servers were temporarily busy or unavailable (503) after 4 attempts. "
            "Completed papers are saved — click Start / Resume to try again later, "
            "or score remaining papers with offline rules."
        )

        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        at.sidebar.text_input(key="sidebar_gemini_key_input").set_value(
            "AIzaSyDummyActiveKeyForUiTest1234567890"
        ).run()
        at.session_state["lit_checkpoint"] = ckpt
        at.session_state["lit_entries"] = list(ckpt.entries)
        at.session_state["lit_shortlist_ids"] = {"P_GEM"}
        at.session_state["lit_sweep_active"] = False
        at.run()
        assert not at.exception

        # Optional offline-rules button appears while paused with pending papers
        offline_btn = at.button(key="t1_score_remaining_offline_btn")
        assert "Score 1 remaining with offline rules" in offline_btn.label
        offline_btn.click().run()
        assert not at.exception

        final_ckpt = at.session_state["lit_checkpoint"]
        assert final_ckpt.status == SweepStatus.COMPLETED
        by_id = {e.paper.paper_id: e for e in at.session_state["lit_entries"]}
        assert by_id["P_GEM"].extraction.extraction_method == "gemini"
        assert by_id["P_FB"].extraction.extraction_method == "heuristic_fallback"
        assert by_id["P_FB"].extraction.fallback_reason is not None

        # Round-trip that checkpoint through Save -> Load in a fresh AppTest session
        ckpt_bytes = save_checkpoint_json(final_ckpt).encode("utf-8")
        assert b"AIzaSy" not in ckpt_bytes

        at2 = AppTest.from_file(APP_PATH, default_timeout=20).run()
        at2.sidebar.text_input(key="sidebar_gemini_key_input").set_value(
            "AIzaSyDummyActiveKeyForUiTest1234567890"
        ).run()
        at2.file_uploader(key="t1_ckpt_uploader").upload("fb_ckpt.json", ckpt_bytes).run()
        at2.button(key="t1_ckpt_apply_btn").click().run()
        assert not at2.exception

        loaded_by_id = {e.paper.paper_id: e for e in at2.session_state["lit_entries"]}
        assert loaded_by_id["P_FB"].extraction.extraction_method == "heuristic_fallback"
        assert loaded_by_id["P_FB"].extraction.fallback_reason is not None
        assert "Rule-based fallback" in "\n".join(m.value for m in at2.markdown)
        assert "offline rules" in "\n".join(w.value for w in at2.warning).lower()
        assert any(b.key == "t1_retry_fallback_btn" for b in at2.button)

    def test_cross_chunk_pacer_timestamp_passed_and_persisted_in_session_state(self) -> None:
        ckpt = self._make_mixed_checkpoint()
        ckpt.entries[0].extraction = None
        ckpt.entries[1].extraction = None
        ckpt.processed_paper_ids = []
        ckpt.status = SweepStatus.RUNNING

        seen_initial_ts: list[object] = []
        orig_init = Tier1AbstractExtractor.__init__

        def spy_init(self_ext, *args, **kwargs):
            seen_initial_ts.append(kwargs.get("initial_last_request_ts"))
            orig_init(self_ext, *args, **kwargs)

        def fake_run_chunk(self_ext, live_ckpt, **kwargs):
            self_ext._pacer._last_request_ts = 1234.5
            for e in live_ckpt.entries:
                e.extraction = Tier1AbstractExtraction(
                    paper_id=e.paper.paper_id,
                    electrolyte_or_tech_class="QSE",
                    relevance_score=8.5,
                    extraction_method="gemini",
                )
                if e.paper.paper_id not in live_ckpt.processed_paper_ids:
                    live_ckpt.processed_paper_ids.append(e.paper.paper_id)
            live_ckpt.status = SweepStatus.COMPLETED
            return live_ckpt

        with (
            patch.object(Tier1AbstractExtractor, "__init__", spy_init),
            patch.object(Tier1AbstractExtractor, "run_sweep_chunk", fake_run_chunk),
        ):
            at = AppTest.from_file(APP_PATH, default_timeout=20).run()
            at.sidebar.text_input(key="sidebar_gemini_key_input").set_value(
                "AIzaSyDummyActiveKeyForUiTest1234567890"
            ).run()
            at.session_state["lit_pacer_last_request_ts"] = 1230.0
            at.session_state["lit_checkpoint"] = ckpt
            at.session_state["lit_entries"] = list(ckpt.entries)
            at.session_state["lit_sweep_active"] = True
            at.run()
            assert not at.exception
            assert seen_initial_ts == [1230.0]
            assert at.session_state["lit_pacer_last_request_ts"] == pytest.approx(1234.5)


# =============================================================================
# 6. Phase A Search Controls, Renamed Label & Visible Backfill Summary UI Tests
# =============================================================================


class TestTab1PhaseASearchControlsAndBackfillUI:
    def test_renamed_english_label_and_require_abstract_toggle_wiring(self) -> None:
        assert missing_keys() == {}
        assert get_text("tab1_sweep_limit", "en") == "Max Papers to Fetch"
        assert get_text("tab1_sweep_limit", "zh") == "最大获取文献数"
        assert get_text("tab1_sweep_limit", "zh-HK") == "最大獲取文獻數"

        captured_configs: list[SearchQueryConfig] = []

        def fake_search(self_client, query, **kwargs):
            captured_configs.append(query)
            return SearchResult(
                papers=[
                    PaperRecord(
                        paper_id="W_ABS_TEST",
                        title="Fluorinated Quasi-Solid Electrolyte for Li-Metal Pouch Cells",
                        authors=["A. First", "B. PI"],
                        last_author_pi="B. PI",
                        institutions=["MIT"],
                        countries=["US"],
                        year=2025,
                        venue="Nature Energy",
                        abstract="Full abstract describing a fluorinated gel polymer electrolyte.",
                        citation_count=12,
                    )
                ],
                next_cursor=None,
                total_available=1,
                resolved_sources={},
                backfilled_s2_count=0,
                backfilled_epmc_count=0,
                source_api="openalex",
            )

        with patch("scouting.search.FrontierSearchClient.search_papers", fake_search):
            at = AppTest.from_file(APP_PATH, default_timeout=20).run()
            assert not at.exception
            assert at.selectbox(key="t1_sweep_preset_en").label == "Max Papers to Fetch"

            # Default state: "Only fetch papers with abstracts" is OFF with plain-English tooltip
            req_cb = at.checkbox(key="t1_require_abstract")
            assert req_cb.label == "Only fetch papers with abstracts"
            assert req_cb.value is False
            assert "Global Lab Radar" in (req_cb.help or "")

            # Switch to Custom mode, run with toggle OFF -> require_abstract=False
            at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
            at.text_input(key="t1_keywords").set_value("fluorinated electrolyte").run()
            at.button(key="t1_fetch_btn").click().run()
            assert not at.exception
            assert len(captured_configs) == 1
            assert captured_configs[0].require_abstract is False

            # Enable toggle ON -> search_papers receives require_abstract=True
            at.checkbox(key="t1_require_abstract").set_value(True).run()
            at.button(key="t1_fetch_btn").click().run()
            assert not at.exception
            assert len(captured_configs) == 2
            assert captured_configs[1].require_abstract is True
            assert at.session_state["lit_checkpoint"].query.require_abstract is True

        # Checkpoint save/load round-trips require_abstract=True
        ckpt_bytes = save_checkpoint_json(at.session_state["lit_checkpoint"]).encode("utf-8")
        at2 = AppTest.from_file(APP_PATH, default_timeout=20).run()
        assert at2.checkbox(key="t1_require_abstract").value is False
        at2.file_uploader(key="t1_ckpt_uploader").upload("req_abs_ckpt.json", ckpt_bytes).run()
        at2.button(key="t1_ckpt_apply_btn").click().run()
        assert not at2.exception
        assert at2.checkbox(key="t1_require_abstract").value is True

    def test_phase_a_displays_backfill_recovery_summary_alongside_warnings(self) -> None:
        paper = PaperRecord(
            paper_id="W_BF_UI",
            title="Recovered Abstract Battery Paper",
            authors=["A. Researcher", "B. Senior"],
            last_author_pi="B. Senior",
            institutions=["Stanford University"],
            countries=["US"],
            year=2025,
            venue="Energy & Environmental Science",
            abstract="Full recovered abstract describing a practical quasi-solid battery cell.",
            citation_count=20,
        )
        mock_res = SearchResult(
            papers=[paper],
            next_cursor=None,
            total_available=120,
            resolved_sources={"Energy & Environmental Science": "S181762467"},
            backfilled_s2_count=7,
            backfilled_epmc_count=3,
            source_api="openalex",
            warnings=[
                "Semantic Scholar abstract lookup was temporarily rate-limited (HTTP 429) after 4 attempts. "
                "Remaining missing abstracts fell back to Europe PMC.",
                "Europe PMC abstract backfill capped at 100 of 115 remaining DOIs.",
            ],
        )

        # Initial Demo load (no live search run yet) must NOT show a stale backfill summary
        at_demo = AppTest.from_file(APP_PATH, default_timeout=20).run()
        assert not at_demo.exception
        assert not any("Abstract recovery:" in c.value for c in at_demo.caption)

        with patch("scouting.search.FrontierSearchClient.search_papers", return_value=mock_res):
            at = AppTest.from_file(APP_PATH, default_timeout=20).run()
            at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
            at.text_input(key="t1_keywords").set_value("quasi-solid electrolyte").run()
            at.button(key="t1_fetch_btn").click().run()
            assert not at.exception

            cap_blob = "\n".join(c.value for c in at.caption)
            assert "Abstract recovery: 10 recovered" in cap_blob
            assert "Semantic Scholar: 7" in cap_blob
            assert "Europe PMC: 3" in cap_blob

            warn_blob = "\n".join(w.value for w in at.warning)
            assert "Semantic Scholar" in warn_blob and "429" in warn_blob
            assert "Europe PMC" in warn_blob and "100" in warn_blob

        # When backfill toggle is OFF and 0 recovered, backfill summary line is hidden
        mock_no_bf = SearchResult(
            papers=[paper],
            next_cursor=None,
            total_available=1,
            backfilled_s2_count=0,
            backfilled_epmc_count=0,
            source_api="openalex",
        )
        with patch("scouting.search.FrontierSearchClient.search_papers", return_value=mock_no_bf):
            at3 = AppTest.from_file(APP_PATH, default_timeout=20).run()
            at3.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
            at3.checkbox(key="t1_backfill_abstracts").set_value(False).run()
            at3.text_input(key="t1_keywords").set_value("solid electrolyte").run()
            at3.button(key="t1_fetch_btn").click().run()
            assert not at3.exception
            assert not any("Abstract recovery:" in c.value for c in at3.caption)

    def test_invalid_api_key_stops_tab1_sweep_immediately_and_shows_clear_error(self) -> None:
        papers = [
            PaperRecord(
                paper_id="W_BADKEY_1",
                title="Gel Polymer Electrolyte Paper 1",
                authors=["A. Researcher"],
                last_author_pi="A. Researcher",
                institutions=["MIT"],
                countries=["US"],
                year=2025,
                venue="Joule",
                abstract="Quasi-solid gel polymer electrolyte achieving high stability in pouch cells.",
                citation_count=10,
            ),
            PaperRecord(
                paper_id="W_BADKEY_2",
                title="Gel Polymer Electrolyte Paper 2",
                authors=["B. Researcher"],
                last_author_pi="B. Researcher",
                institutions=["Stanford University"],
                countries=["US"],
                year=2025,
                venue="Nature Energy",
                abstract="In-situ polymerized electrolyte tested in practical lithium metal cells.",
                citation_count=15,
            ),
        ]
        bad_key = "AQ.InvalidUiSweepKey1234567890"
        calls = {"n": 0}

        def reject_key(_self, _batch, _prompt):
            calls["n"] += 1
            raise RuntimeError(
                f"401 UNAUTHENTICATED: API key not valid ({bad_key})"
            )

        with patch.object(Tier1AbstractExtractor, "_invoke_gemini_once", reject_key):
            at = AppTest.from_file(APP_PATH, default_timeout=20).run()
            at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
            at.sidebar.text_input(key="sidebar_gemini_key_input").set_value(bad_key).run()
            # No format warning and no "Online AI mode active"
            assert len(at.sidebar.warning) == 0
            assert len(at.sidebar.success) == 0

            ckpt = init_sweep_checkpoint(SearchQueryConfig(keywords="gel polymer", batch_size=5), papers)
            at.session_state["lit_checkpoint"] = ckpt
            at.session_state["lit_entries"] = list(ckpt.entries)
            at.session_state["lit_sweep_active"] = False
            at.run()

            at.button(key="t1_start_sweep_btn").click().run()
            assert not at.exception
            assert calls["n"] == 1
            assert at.session_state["lit_sweep_active"] is False
            assert at.session_state["lit_checkpoint"].status == SweepStatus.STOPPED
            # Zero papers silently scored with offline fallback
            assert all(e.extraction is None for e in at.session_state["lit_entries"])
            err_blob = "\n".join(e.value for e in at.error)
            assert "not valid" in err_blob.lower()
            assert bad_key not in err_blob
            assert all(b.key != "t1_score_remaining_offline_btn" for b in at.button)

    def test_table_double_click_hint_renders_in_table_view_only(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        assert not at.exception

        # Default Cards view has no table and no double-click hint
        assert len(at.data_editor) == 0
        assert sum(1 for c in at.caption if TABLE_DOUBLE_CLICK_HINT_EN in c.value) == 0

        # Switching to Table view renders the Literature Table Editor with the hint directly above it
        at.segmented_control(key="t1_view_mode_en").set_value("table").run()
        assert not at.exception
        assert len(at.data_editor) == 1
        hint_captions = [c.value for c in at.caption if TABLE_DOUBLE_CLICK_HINT_EN in c.value]
        assert len(hint_captions) == 1
        assert ":material/info:" in hint_captions[0]

        # Switching to zh and zh-HK localizes the shared table double-click hint
        for lang_code in ("zh", "zh-HK"):
            at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value(lang_code).run()
            assert not at.exception
            expected_hint = get_text("common_table_double_click_hint", lang_code)
            loc_hints = [c.value for c in at.caption if expected_hint in c.value]
            assert len(loc_hints) == 1
            assert ":material/info:" in loc_hints[0]


# =============================================================================
# 7. Interactive UI Polish Task 2: Shortlist Top-5 Visual State & Tab 2 Toast
# =============================================================================


class TestTab1ShortlistVisualStateAndToast:
    def test_are_top_papers_shortlisted_and_toast_formatter_unit(self) -> None:
        entries = load_demo_literature(DEMO_QSE_ID)
        ranked = filter_and_sort_entries(entries, sort_by="relevance")
        top5_ids = {e.paper.paper_id for e in ranked[:5]}
        initial_sl = {e.paper.paper_id for e in entries if e.shortlisted or e.paper.shortlisted}

        # Demo QSE starts with 4 shortlisted papers (not covering all top 5)
        assert len(initial_sl) == 4
        assert are_top_papers_shortlisted(entries, initial_sl) is False

        # Exact top 5 or superset of top 5 -> True
        assert are_top_papers_shortlisted(entries, top5_ids) is True
        assert are_top_papers_shortlisted(entries, top5_ids | {ranked[6].paper.paper_id}) is True

        # 5 shortlisted papers missing one of the top 5 -> False
        non_top5_five = (top5_ids - {ranked[0].paper.paper_id}) | {ranked[7].paper.paper_id}
        assert len(non_top5_five) == 5
        assert are_top_papers_shortlisted(entries, non_top5_five) is False

        # Edge case: dataset with fewer than 5 papers
        three_entries = entries[:3]
        three_ids = {e.paper.paper_id for e in three_entries}
        assert are_top_papers_shortlisted(three_entries, set()) is False
        assert are_top_papers_shortlisted(three_entries, {three_entries[0].paper.paper_id}) is False
        assert are_top_papers_shortlisted(three_entries, three_ids) is True

        # Edge cases: empty dataset or non-positive top_n
        assert are_top_papers_shortlisted([], set()) is False
        assert are_top_papers_shortlisted(entries, top5_ids, top_n=0) is False

        # Toast message singular / plural / zero guards across all 3 languages
        for lang_code in SUPPORTED_LANGUAGES:
            assert format_shortlist_toast_message(0, lang=lang_code) == ""
            assert format_shortlist_toast_message(-3, lang=lang_code) == ""
            assert format_shortlist_toast_message(1, lang=lang_code) == get_text(
                "tab1_shortlist_toast_single", lang_code
            )
            assert format_shortlist_toast_message(2, lang=lang_code) == get_text(
                "tab1_shortlist_toast_plural", lang_code, count=2
            )
            assert format_shortlist_toast_message(5, lang=lang_code) == get_text(
                "tab1_shortlist_toast_plural", lang_code, count=5
            )
        assert (
            format_shortlist_toast_message(1)
            == "1 paper shortlisted — check Tab 2 to inspect shortlisted papers."
        )
        assert (
            format_shortlist_toast_message(2)
            == "2 papers shortlisted — check Tab 2 to inspect shortlisted papers."
        )
        assert (
            format_shortlist_toast_message(5)
            == "5 papers shortlisted — check Tab 2 to inspect shortlisted papers."
        )

    def test_shortlist_top5_button_visual_state_and_toast_lifecycle(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        assert not at.exception

        # Demo QSE starts with 4 shortlisted papers (3 of top 5 + #6) -> button is enabled
        assert len(at.session_state["lit_shortlist_ids"]) == 4
        assert len(at.toast) == 0
        top5_btn = at.button(key="t1_shortlist_top5_btn")
        assert top5_btn.disabled is False
        assert top5_btn.label == get_text("tab1_shortlist_top5_btn", "en")
        assert top5_btn.icon == ":material/star:"
        assert not top5_btn.help

        # Clicking "Shortlist top 5" adds the missing 2 top-5 papers, fires plural toast, and disables button
        top5_btn.click().run()
        assert not at.exception
        assert len(at.session_state["lit_shortlist_ids"]) == 6
        assert len(at.toast) == 1
        assert (
            at.toast[0].value
            == "2 papers shortlisted — check Tab 2 to inspect shortlisted papers."
        )
        assert at.toast[0].icon == SHORTLIST_TOAST_ICON

        done_btn = at.button(key="t1_shortlist_top5_btn")
        assert done_btn.disabled is True
        assert done_btn.label == get_text("tab1_shortlist_top5_done_label", "en")
        assert done_btn.icon == SHORTLIST_TOP5_DONE_ICON
        assert done_btn.help == get_text("tab1_shortlist_top5_done_help", "en")

        # Unrelated rerun does NOT replay the one-shot toast
        at.text_input(key="t1_filter_text").set_value("gel").run()
        assert not at.exception
        assert len(at.toast) == 0
        assert at.button(key="t1_shortlist_top5_btn").disabled is True
        at.text_input(key="t1_filter_text").set_value("").run()
        assert not at.exception

        # Un-toggling one top-5 card does NOT fire toast and immediately re-enables the button
        ranked = filter_and_sort_entries(at.session_state["lit_entries"], sort_by="relevance")
        top1_pid = ranked[0].paper.paper_id
        at.toggle(key=f"t1_sl_{top1_pid}").set_value(False).run()
        assert not at.exception
        assert len(at.toast) == 0
        reenabled_btn = at.button(key="t1_shortlist_top5_btn")
        assert reenabled_btn.disabled is False
        assert reenabled_btn.label == get_text("tab1_shortlist_top5_btn", "en")
        assert reenabled_btn.icon == ":material/star:"
        assert not reenabled_btn.help

        # Clicking "Shortlist top 5" again adds just 1 paper -> singular toast & disabled again
        reenabled_btn.click().run()
        assert not at.exception
        assert len(at.toast) == 1
        assert (
            at.toast[0].value
            == "1 paper shortlisted — check Tab 2 to inspect shortlisted papers."
        )
        assert at.toast[0].icon == SHORTLIST_TOAST_ICON
        assert at.button(key="t1_shortlist_top5_btn").disabled is True

        # Clicking "Clear shortlist" stays quiet (no toast) and re-enables the button
        at.button(key="t1_shortlist_clear_btn").click().run()
        assert not at.exception
        assert len(at.session_state["lit_shortlist_ids"]) == 0
        assert len(at.toast) == 0
        cleared_btn = at.button(key="t1_shortlist_top5_btn")
        assert cleared_btn.disabled is False
        assert cleared_btn.label == get_text("tab1_shortlist_top5_btn", "en")
        assert cleared_btn.icon == ":material/star:"

        # Shortlisting top 5 from empty adds 5 papers -> plural toast & disabled
        cleared_btn.click().run()
        assert not at.exception
        assert len(at.session_state["lit_shortlist_ids"]) == 5
        assert len(at.toast) == 1
        assert (
            at.toast[0].value
            == "5 papers shortlisted — check Tab 2 to inspect shortlisted papers."
        )
        assert at.button(key="t1_shortlist_top5_btn").disabled is True

    def test_card_toggle_fires_toast_on_shortlist_and_stays_quiet_on_unshortlist(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        assert not at.exception

        ranked = filter_and_sort_entries(at.session_state["lit_entries"], sort_by="relevance")
        initial_sl = set(at.session_state["lit_shortlist_ids"])
        missing_top5 = [e.paper.paper_id for e in ranked[:5] if e.paper.paper_id not in initial_sl]
        assert len(missing_top5) == 2

        # Toggle first missing top-5 card ON -> fires singular Tab 2 toast
        at.toggle(key=f"t1_sl_{missing_top5[0]}").set_value(True).run()
        assert not at.exception
        assert missing_top5[0] in at.session_state["lit_shortlist_ids"]
        assert len(at.toast) == 1
        assert (
            at.toast[0].value
            == "1 paper shortlisted — check Tab 2 to inspect shortlisted papers."
        )
        assert at.toast[0].icon == SHORTLIST_TOAST_ICON
        assert at.button(key="t1_shortlist_top5_btn").disabled is False

        # Toggle it OFF -> stays quiet (no toast)
        at.toggle(key=f"t1_sl_{missing_top5[0]}").set_value(False).run()
        assert not at.exception
        assert missing_top5[0] not in at.session_state["lit_shortlist_ids"]
        assert len(at.toast) == 0

        # Toggle both missing top-5 cards ON -> completing top 5 via cards disables the button
        at.toggle(key=f"t1_sl_{missing_top5[0]}").set_value(True).run()
        assert len(at.toast) == 1
        at.toggle(key=f"t1_sl_{missing_top5[1]}").set_value(True).run()
        assert not at.exception
        assert len(at.toast) == 1
        assert at.button(key="t1_shortlist_top5_btn").disabled is True
        assert at.button(key="t1_shortlist_top5_btn").label == get_text(
            "tab1_shortlist_top5_done_label", "en"
        )

    def test_table_editor_shortlist_toast_survives_rerun_and_updates_top5_button(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        assert not at.exception
        at.segmented_control(key="t1_view_mode_en").set_value("table").run()
        assert not at.exception
        assert len(at.toast) == 0

        displayed = filter_and_sort_entries(at.session_state["lit_entries"], sort_by="relevance")
        initial_sl = set(at.session_state["lit_shortlist_ids"])
        missing_top5_indices = [
            idx for idx, entry in enumerate(displayed[:5]) if entry.paper.paper_id not in initial_sl
        ]
        assert len(missing_top5_indices) == 2

        # Check first missing top-5 row ON -> survives st.rerun() and fires singular Tab 2 toast
        _apply_table_editor_row_edit(at, missing_top5_indices[0], True)
        assert not at.exception
        assert displayed[missing_top5_indices[0]].paper.paper_id in at.session_state["lit_shortlist_ids"]
        assert len(at.toast) == 1
        assert (
            at.toast[0].value
            == "1 paper shortlisted — check Tab 2 to inspect shortlisted papers."
        )
        assert at.toast[0].icon == SHORTLIST_TOAST_ICON
        assert at.button(key="t1_shortlist_top5_btn").disabled is False

        # Check second missing top-5 row ON -> fires toast AND disables "Shortlist top 5" button
        _apply_table_editor_row_edit(at, missing_top5_indices[1], True)
        assert not at.exception
        assert len(at.toast) == 1
        assert (
            at.toast[0].value
            == "1 paper shortlisted — check Tab 2 to inspect shortlisted papers."
        )
        assert at.button(key="t1_shortlist_top5_btn").disabled is True
        assert at.button(key="t1_shortlist_top5_btn").label == get_text(
            "tab1_shortlist_top5_done_label", "en"
        )

        # Uncheck that row OFF -> does NOT fire toast and immediately re-enables the button
        _apply_table_editor_row_edit(at, missing_top5_indices[1], False)
        assert not at.exception
        assert displayed[missing_top5_indices[1]].paper.paper_id not in at.session_state["lit_shortlist_ids"]
        assert len(at.toast) == 0
        assert at.button(key="t1_shortlist_top5_btn").disabled is False
        assert at.button(key="t1_shortlist_top5_btn").label == get_text("tab1_shortlist_top5_btn", "en")

    def test_shortlist_top5_button_gracefully_handles_fewer_than_five_papers(self) -> None:
        small_entries = load_demo_literature(DEMO_QSE_ID)[:3]
        two_ids = {small_entries[0].paper.paper_id, small_entries[1].paper.paper_id}

        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        at.session_state["lit_entries"] = small_entries
        at.session_state["lit_checkpoint"] = None
        at.session_state["lit_shortlist_ids"] = set(two_ids)
        at.run()
        assert not at.exception

        btn = at.button(key="t1_shortlist_top5_btn")
        assert btn.disabled is False

        btn.click().run()
        assert not at.exception
        assert len(at.session_state["lit_shortlist_ids"]) == 3
        assert len(at.toast) == 1
        assert (
            at.toast[0].value
            == "1 paper shortlisted — check Tab 2 to inspect shortlisted papers."
        )
        done_btn = at.button(key="t1_shortlist_top5_btn")
        assert done_btn.disabled is True
        assert done_btn.label == get_text("tab1_shortlist_top5_done_label", "en")
        assert done_btn.icon == SHORTLIST_TOP5_DONE_ICON

    def test_shortlist_top5_button_and_toast_localize_in_zh_and_zh_hk(self) -> None:
        for lang_code in ("zh", "zh-HK"):
            at = AppTest.from_file(APP_PATH, default_timeout=20).run()
            at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value(lang_code).run()
            assert not at.exception

            top5_btn = at.button(key="t1_shortlist_top5_btn")
            assert top5_btn.disabled is False
            assert top5_btn.label == get_text("tab1_shortlist_top5_btn", lang_code)

            top5_btn.click().run()
            assert not at.exception
            assert len(at.toast) == 1
            assert at.toast[0].value == get_text("tab1_shortlist_toast_plural", lang_code, count=2)

            done_btn = at.button(key="t1_shortlist_top5_btn")
            assert done_btn.disabled is True
            assert done_btn.label == get_text("tab1_shortlist_top5_done_label", lang_code)
            assert done_btn.help == get_text("tab1_shortlist_top5_done_help", lang_code)


class TestTab1ExpanderPersistence:
    def test_tab1_abstract_expander_persists_across_track_tab_and_lang_switches(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=25).run()
        assert not at.exception

        ranked = filter_and_sort_entries(at.session_state["lit_entries"], sort_by="relevance")
        target_entry = next(e for e in ranked if e.paper.abstract)
        exp_key = f"t1_abstract_exp_{target_entry.paper.paper_id}"

        # Starts collapsed with abstract text eagerly mounted inside
        exp0 = at.expander(key=exp_key)
        assert exp0.proto.expanded is False
        assert len(exp0.text) == 1

        # Open abstract expander
        at.session_state[exp_key] = True
        at.run(timeout=25)
        assert not at.exception
        assert at.expander(key=exp_key).proto.expanded is True

        # Switch Active Technology Track: QSE -> SSB -> Conventional Li
        for target_track in (TechTrack.SSB, TechTrack.CONVENTIONAL_LI):
            at.sidebar.selectbox(key="sidebar_active_track_en").select(target_track).run(timeout=25)
            assert not at.exception
            assert at.expander(key=exp_key).proto.expanded is True

        # Switch Tab 1 -> Tab 2 -> Tab 1 (Tab 1 unmounts while on Tab 2)
        at.session_state["main_tabs_en"] = get_text("tab_2_reality_audit", "en")
        at.run(timeout=25)
        assert not at.exception
        assert exp_key not in at.session_state

        at.session_state["main_tabs_en"] = get_text("tab_1_literature", "en")
        at.run(timeout=25)
        assert not at.exception
        assert at.expander(key=exp_key).proto.expanded is True

        # Toggle EN -> ZH -> ZH-HK -> EN
        for target_lang in ("zh", "zh-HK", "en"):
            at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value(target_lang).run(
                timeout=25
            )
            assert not at.exception
            assert at.expander(key=exp_key).proto.expanded is True

        # Explicitly collapse -> stays closed across track and Tab 1 -> Tab 2 -> Tab 1 switches
        at.session_state[exp_key] = False
        at.run(timeout=25)
        assert at.expander(key=exp_key).proto.expanded is False

        at.sidebar.selectbox(key="sidebar_active_track_en").select(TechTrack.QSE_LMB).run(timeout=25)
        at.session_state["main_tabs_en"] = get_text("tab_2_reality_audit", "en")
        at.run(timeout=25)
        at.session_state["main_tabs_en"] = get_text("tab_1_literature", "en")
        at.run(timeout=25)
        assert not at.exception
        assert at.expander(key=exp_key).proto.expanded is False


# =============================================================================
# 8. Plain-English Copy Refresh, Step 2 API Callout & 0–10 Relevance Score Guide
# =============================================================================


class TestTab1PlainEnglishCopyApiCalloutAndScoreGuide:
    def test_plain_english_labels_across_tab1_sidebar_and_readme_with_trilingual_sync(self) -> None:
        assert missing_keys() == {}
        en = TRANSLATIONS["en"]
        zh = TRANSLATIONS["zh"]
        hk = TRANSLATIONS["zh-HK"]

        # Exact approved plain-English labels in localization.py (EN)
        expected_en_labels = {
            "tab1_search_section": "Step 1 — Literature Search & Global Lab Radar (No API Key Needed)",
            "tab1_sweep_section": "Step 2 — Abstract Screening & Key-Insight Extraction",
            "tab1_btn_extract": "Start / Resume Abstract Screening",
            "tab1_btn_pause": "Pause Screening",
            "tab1_btn_stop": "Stop Screening",
            "tab1_btn_save_ckpt": "Save Progress (.json)",
            "tab1_btn_load_ckpt": "Resume Saved Progress",
            "tab1_batch_size": "Papers per batch",
            "tab1_max_requests": "Max AI requests",
            "tab1_chunk_batches": "Batches per progress update",
            "tab1_kpi_triaged": "Abstracts Screened",
            "tab1_deck_title": "Screened Papers & Shortlist",
            "tab1_not_triaged_badge": "Not yet screened",
        }
        for key, expected in expected_en_labels.items():
            assert en[key] == expected, f"Expected EN {key!r} == {expected!r}, got {en[key]!r}"

        # No developer jargon in Tab 1 or sidebar Gemini popover EN strings
        checked_en_keys = [
            k
            for k in en
            if k.startswith("tab1_") or k.startswith("sidebar_api_") or k == "app_subtitle"
        ]
        forbidden_jargon = (
            "tier 1",
            "tier 2",
            "phase a",
            "phase b",
            "auto-sweep",
            "triage",
            "checkpoint",
            "llm",
        )
        for key in checked_en_keys:
            low = en[key].lower()
            for term in forbidden_jargon:
                assert term not in low, f"Jargon {term!r} found in EN {key!r}: {en[key]!r}"

        # Sidebar Gemini popover uses plain-English screening wording
        assert "Tab 1 abstract screening" in en["sidebar_api_help"]
        assert "Tab 1 Abstract Screening" in en["sidebar_api_quota_guide"]
        assert "5,000 papers/day free" in en["sidebar_api_quota_guide"]

        # Finalized plain-language zh-CN and zh-HK Tab 1 labels (zero legacy Tier 1 / Phase B jargon)
        assert zh["tab1_btn_extract"] == "开始 / 继续摘要筛选"
        assert zh["tab1_kpi_triaged"] == "已筛选摘要"
        assert zh["tab1_sweep_section"] == "步骤 2 — 摘要筛选与关键洞察提取"
        assert hk["tab1_btn_extract"] == "開始 / 繼續摘要篩選"
        assert hk["tab1_kpi_triaged"] == "已篩選摘要"
        assert hk["tab1_sweep_section"] == "步驟 2 — 摘要篩選與關鍵洞察提取"
        for lang_tbl in (zh, hk):
            for key in checked_en_keys:
                low_cjk = lang_tbl[key].lower()
                assert "tier 1" not in low_cjk, (key, lang_tbl[key])
                assert "阶段 b" not in low_cjk and "階段 b" not in low_cjk, (key, lang_tbl[key])

        # English README uses plain English and explains 0–10 relevance scores
        readme_en = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        for forbidden_doc in ("Tier 1", "Tier 2", "Phase A", "Phase B", "Auto-Sweep"):
            assert forbidden_doc not in readme_en, f"Found {forbidden_doc!r} in README.md"
        assert "Full-Text PDF Screening" in readme_en
        assert "≥ 8.5" in readme_en and "6.5–8.4" in readme_en and "< 6.5" in readme_en
        assert "offline" in readme_en.lower() and "keyword" in readme_en.lower()

        # Render live AppTest (including an unscreened paper to verify "Not yet screened")
        unscreened = LiteratureScoutEntry(
            paper=PaperRecord(
                paper_id="W_UNSCREENED",
                title="Unscreened Solid Electrolyte Paper",
                authors=["A. First", "B. PI"],
                last_author_pi="B. PI",
                institutions=["MIT"],
                countries=["US"],
                year=2026,
                venue="Joule",
                abstract="An unscreened abstract describing a practical solid-state electrolyte.",
                citation_count=3,
            ),
            extraction=None,
        )
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        assert not at.exception
        # Keep <= CARDS_PER_PAGE so the unscreened paper renders on page 1
        at.session_state["lit_entries"] = [unscreened, *list(at.session_state["lit_entries"])[:3]]
        at.session_state["lit_checkpoint"] = None
        at.run()
        assert not at.exception

        md_blob = "\n".join(m.value for m in at.main.markdown)
        cap_blob = "\n".join(c.value for c in at.main.caption)
        sidebar_md_blob = "\n".join(m.value for m in at.sidebar.markdown)
        assert "Step 1 — Literature Search & Global Lab Radar (No API Key Needed)" in md_blob
        assert "Step 2 — Abstract Screening & Key-Insight Extraction" in md_blob
        assert "Screened Papers & Shortlist" in md_blob
        assert "Tab 1 Abstract Screening" in sidebar_md_blob
        assert at.button(key="t1_start_sweep_btn").label == "Start / Resume Abstract Screening"
        assert at.button(key="t1_pause_sweep_btn").label == "Pause Screening"
        assert at.button(key="t1_stop_sweep_btn").label == "Stop Screening"
        assert at.selectbox(key="t1_batch_size_en").label == "Papers per batch"
        max_req_input = at.number_input(key="t1_max_llm_requests")
        assert max_req_input.label == "Max AI requests"
        assert max_req_input.proto.help == get_text("tab1_max_requests_help", "en")
        assert at.number_input(key="t1_chunk_batches").label == "Batches per progress update"
        assert any(m.label == "Abstracts Screened" for m in at.main.metric)
        assert "Not yet screened" in cap_blob

        # Ensure forbidden developer jargon does not surface in rendered main Tab 1 text
        visible_tab1_text = "\n".join([md_blob, cap_blob]).lower()
        for bad in ("tier 1", "tier 2", "phase a", "phase b", "auto-sweep"):
            assert bad not in visible_tab1_text

        # Toggle to zh and zh-HK and verify Max AI requests tooltip & Tab 1 headings localize
        for lang_code in ("zh", "zh-HK"):
            at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value(lang_code).run()
            assert not at.exception
            assert at.number_input(key="t1_max_llm_requests").proto.help == get_text(
                "tab1_max_requests_help", lang_code
            )
            assert at.button(key="t1_start_sweep_btn").label == get_text(
                "tab1_btn_extract", lang_code
            )

    def test_step2_api_key_callout_shows_only_when_no_key_saved(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=20)
        at.session_state["gemini_api_key"] = ""
        at.session_state["sidebar_gemini_key_input"] = ""
        at.run()
        assert not at.exception

        def _find_step2_heading(app_test: AppTest, lang_code: str):
            title = get_text("tab1_sweep_section", lang_code)
            matches = [m for m in app_test.main.markdown if title in m.value]
            assert len(matches) == 1, f"Expected 1 Step 2 heading for {lang_code}, got {len(matches)}"
            return matches[0]

        # Without a saved key: compact inline badge + native '?' tooltip render on Step 2 heading,
        # no heavy st.info banner or primary link button in main Tab 1, and inline link in offline caption
        studio_md_link = f"[Google AI Studio]({GOOGLE_AI_STUDIO_KEY_URL})"
        heading_en = _find_step2_heading(at, "en")
        expected_badge_en = get_text("tab1_step2_api_badge", "en")
        expected_help_en = get_text("tab1_step2_api_help", "en", studio_link=studio_md_link)
        assert f":blue-badge[:material/key: {expected_badge_en}]" in heading_en.value
        assert heading_en.proto.help == expected_help_en
        for expected_phrase in (
            "Tech / Electrolyte",
            "Cathode / Anode",
            "Target Bottleneck",
            "Scale Signal",
            "Headline Claim",
            "Relevance Score",
            "5,000 papers/day free",
            GOOGLE_AI_STUDIO_KEY_URL,
            "Step 1 literature search",
            "Global Lab Radar",
            "offline keyword screening",
        ):
            assert expected_phrase in heading_en.proto.help

        assert all(lb.url != GOOGLE_AI_STUDIO_KEY_URL for lb in at.main.link_button)
        expected_link_en = (
            f"[{get_text('tab1_step2_api_link_label', 'en')}]({GOOGLE_AI_STUDIO_KEY_URL})"
        )
        expected_offline_cap_en = (
            f":material/offline_bolt: "
            f"{get_text('tab1_sweep_offline_note', 'en', link=expected_link_en)}"
        )
        assert any(c.value == expected_offline_cap_en for c in at.main.caption)

        # Toggle to zh and zh-HK -> Step 2 badge, '?' tooltip, and offline caption link localize cleanly
        for lang_code in ("zh", "zh-HK"):
            at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value(lang_code).run()
            assert not at.exception
            loc_heading = _find_step2_heading(at, lang_code)
            loc_badge = get_text("tab1_step2_api_badge", lang_code)
            loc_help = get_text("tab1_step2_api_help", lang_code, studio_link=studio_md_link)
            assert f":blue-badge[:material/key: {loc_badge}]" in loc_heading.value
            assert loc_heading.proto.help == loc_help
            loc_link = (
                f"[{get_text('tab1_step2_api_link_label', lang_code)}]({GOOGLE_AI_STUDIO_KEY_URL})"
            )
            loc_offline_cap = (
                f":material/offline_bolt: "
                f"{get_text('tab1_sweep_offline_note', lang_code, link=loc_link)}"
            )
            assert any(c.value == loc_offline_cap for c in at.main.caption)

        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("en").run()
        assert not at.exception

        # Save a Gemini API key in the sidebar -> badge, '?' tooltip, and offline caption link hide cleanly
        at.sidebar.text_input(key="sidebar_gemini_key_input").set_value(
            "AIzaSyStep2CalloutHideTestKey123456789"
        ).run()
        assert not at.exception
        heading_live = _find_step2_heading(at, "en")
        assert heading_live.value == f"**:material/bolt: {get_text('tab1_sweep_section', 'en')}**"
        assert not heading_live.proto.help
        assert expected_badge_en not in heading_live.value
        assert all(GOOGLE_AI_STUDIO_KEY_URL not in c.value for c in at.main.caption)

        # Clear the key -> badge, '?' tooltip, and offline caption link reappear cleanly
        at.sidebar.button(key="sidebar_clear_api_key_btn").click().run()
        assert not at.exception
        heading_back = _find_step2_heading(at, "en")
        assert f":blue-badge[:material/key: {expected_badge_en}]" in heading_back.value
        assert heading_back.proto.help == expected_help_en
        assert any(c.value == expected_offline_cap_en for c in at.main.caption)

    def test_relevance_score_legend_and_slider_table_hover_tooltips(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        assert not at.exception

        # Compact 1-line color & score guide renders under "Screened Papers & Shortlist"
        en_legend = get_text("tab1_score_legend", "en")
        assert any(c.value == en_legend for c in at.main.caption)
        for token in (
            "Green ≥ 8.5",
            "strong match",
            "Blue 6.5–8.4",
            "relevant",
            "Orange < 6.5",
            "lower match",
            "Gemini AI",
            "offline mode",
        ):
            assert token in en_legend

        # Min relevance score slider carries concise 0–10 tooltip
        slider = at.slider(key="t1_filter_min_score")
        assert slider.label == "Min relevance score"
        assert slider.proto.help == get_text("tab1_filter_min_score_help", "en")
        assert "0–10" in slider.proto.help
        assert "Gemini AI" in slider.proto.help
        assert "offline" in slider.proto.help.lower()

        # Table view Score column carries concise 0–10 tooltip
        at.segmented_control(key="t1_view_mode_en").set_value("table").run()
        assert not at.exception
        assert any(c.value == en_legend for c in at.main.caption)
        col_cfg = json.loads(at.dataframe[0].proto.columns)
        assert col_cfg["score"]["label"] == "Score"
        assert col_cfg["score"]["help"] == get_text("tab1_col_score_help", "en")
        assert "0–10" in col_cfg["score"]["help"]
        assert "Gemini AI" in col_cfg["score"]["help"]
        assert "offline" in col_cfg["score"]["help"].lower()

        # Switch to zh and zh-HK -> score legend (with badges), slider tooltip, and Score column tooltip localize
        for lang_code in ("zh", "zh-HK"):
            at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value(lang_code).run()
            assert not at.exception
            expected_legend = get_text("tab1_score_legend", lang_code)
            assert ":green-badge[" in expected_legend
            assert ":blue-badge[" in expected_legend
            assert ":orange-badge[" in expected_legend
            assert any(c.value == expected_legend for c in at.main.caption)
            assert at.slider(key="t1_filter_min_score").proto.help == get_text(
                "tab1_filter_min_score_help", lang_code
            )
            loc_col_cfg = json.loads(at.dataframe[0].proto.columns)
            assert loc_col_cfg["score"]["label"] == get_text("tab1_col_score", lang_code)
            assert loc_col_cfg["score"]["help"] == get_text("tab1_col_score_help", lang_code)


# =============================================================================
# 9. Missing & Partial Abstract Detection, Warnings, Badges & Table Status
# =============================================================================


class TestTab1MissingAndPartialAbstractWarnings:
    @staticmethod
    def _long_abstract(length: int = 420, ending: str = ".") -> str:
        base = (
            "We develop a fluorinated quasi-solid gel polymer electrolyte for high-voltage "
            "lithium metal pouch cells with high cathode areal loading and lean electrolyte "
            "conditions demonstrating stable cycling across wide operating temperatures "
        )
        body_len = max(1, length - len(ending))
        repeated = (base * ((body_len // len(base)) + 2))[:body_len].rstrip(" .,;:-")
        if len(repeated) < body_len:
            repeated = repeated + ("x" * (body_len - len(repeated)))
        return repeated + ending

    def test_classify_abstract_quality_missing_all_partial_rules_and_ok(self) -> None:
        # Missing: None, blank, whitespace, or < 20 chars
        for raw in (None, "", "   ", "Short abstract.", "1234567890123456789"):
            info = classify_abstract_quality(raw, venue="Nature Energy")
            assert info.status == "missing"
            assert info.is_rsc is False

        # Missing on an RSC paper still reports is_rsc=True
        rsc_missing = classify_abstract_quality("", doi="10.1039/d5ee00001a")
        assert rsc_missing.status == "missing"
        assert rsc_missing.is_rsc is True

        # Rule 1: Ends with ellipsis or "Read more" / "View full abstract" (even when >= 400 chars)
        for ending in (
            "...",
            "…",
            " [...]",
            " […].",
            ". Read more",
            ". READ MORE!",
            ". Read more...",
            ". View full abstract",
            ". [View full abstract] >>",
            "... Graphical abstract",
        ):
            text = self._long_abstract(430, ending=ending)
            info = classify_abstract_quality(text, venue="Nature Energy")
            assert info.status == "partial", f"Expected partial for ending {ending!r}"
            assert info.reason == "truncation_marker"

        # Rule 2: Mid-sentence cutoff missing closing punctuation (ignoring trailing Graphical abstract)
        for raw_text in (
            self._long_abstract(320, ending=""),
            self._long_abstract(320, ending=","),
            self._long_abstract(320, ending=" (in pouch cells)"),
            self._long_abstract(320, ending=" Graphical abstract"),
        ):
            info = classify_abstract_quality(raw_text, venue="Joule")
            assert info.status == "partial", f"Expected partial for cutoff {raw_text[-30:]!r}"
            assert info.reason == "mid_sentence_cutoff"

        # Valid sentence endings & trailing "Graphical abstract" labels stay "ok"
        for ok_ending in (
            ".",
            "!",
            "?",
            '."',
            ".”",
            ".)",
            ".]",
            ". Graphical abstract",
            ". Graphical Abstract:",
            ".\nGraphical abstract",
            ". (Graphical abstract)",
            " as shown in the graphical abstract.",
        ):
            text = self._long_abstract(320, ending=ok_ending)
            info = classify_abstract_quality(text, venue="Joule")
            assert info.status == "ok", f"Expected ok for ending {ok_ending!r}, got {info}"

        # Rule 3: RSC journals (< 400 chars partial, >= 400 chars ok) — by 10.1039/ DOI prefix
        rsc_short_by_doi = self._long_abstract(399, ending=".")
        rsc_ok_by_doi = self._long_abstract(400, ending=".")
        info_doi_short = classify_abstract_quality(
            rsc_short_by_doi,
            doi="https://doi.org/10.1039/D4TA01234A",
            venue="Unknown Venue",
        )
        assert info_doi_short.status == "partial"
        assert info_doi_short.is_rsc is True
        assert info_doi_short.reason == "short_rsc"

        info_doi_ok = classify_abstract_quality(
            rsc_ok_by_doi,
            doi="10.1039/d4ta01234a",
            venue="Unknown Venue",
        )
        assert info_doi_ok.status == "ok"
        assert info_doi_ok.is_rsc is True

        # Rule 3: RSC journals identified by journal name (no DOI)
        rsc_venues = (
            "Energy & Environmental Science",
            "Journal of Materials Chemistry A",
            "Chemical Science",
            "Chemical Communications",
            "Chemical Society Reviews",
            "EES Batteries",
            "Energy Advances",
            "EES Catalysis",
            "Materials Horizons",
            "Nanoscale",
            "Physical Chemistry Chemical Physics",
            "RSC Advances",
            "Dalton Transactions",
            "Sustainable Energy & Fuels",
            "Green Chemistry",
            "Faraday Discussions",
        )
        for venue in rsc_venues:
            assert is_rsc_journal(venue=venue) is True, f"Expected RSC match for {venue!r}"
            short_info = classify_abstract_quality(self._long_abstract(340, ending="."), venue=venue)
            assert short_info.status == "partial" and short_info.is_rsc is True
            long_info = classify_abstract_quality(self._long_abstract(420, ending="."), venue=venue)
            assert long_info.status == "ok" and long_info.is_rsc is True

        # Non-RSC publishers (including Wiley's Energy & Environmental Materials) are NOT flagged as RSC
        for non_rsc in (
            "Nature Energy",
            "Joule",
            "Advanced Energy Materials",
            "ACS Energy Letters",
            "Energy Storage Materials",
            "Energy & Environmental Materials",
        ):
            assert is_rsc_journal(venue=non_rsc) is False
            mid_info = classify_abstract_quality(self._long_abstract(320, ending="."), venue=non_rsc)
            assert mid_info.status == "ok" and mid_info.is_rsc is False

        # Rule 4: Other publishers (< 250 chars partial, >= 250 chars ok)
        other_short = classify_abstract_quality(self._long_abstract(249, ending="."), venue="Joule")
        assert other_short.status == "partial"
        assert other_short.is_rsc is False
        assert other_short.reason == "short_abstract"

        other_ok = classify_abstract_quality(self._long_abstract(250, ending="."), venue="Joule")
        assert other_ok.status == "ok"
        assert other_ok.is_rsc is False

        # Pure formatting & scoring label helpers across EN, ZH & ZH-HK
        for lang_code in SUPPORTED_LANGUAGES:
            assert format_abstract_quality_summary_warning(0, 0, lang=lang_code) is None
            assert format_abstract_quality_summary_warning(1, 0, lang=lang_code) == get_text(
                "tab1_abstract_summary_missing_single", lang_code
            )
            assert format_abstract_quality_summary_warning(3, 0, lang=lang_code) == get_text(
                "tab1_abstract_summary_missing_plural", lang_code, missing=3
            )
            assert format_abstract_quality_summary_warning(0, 1, lang=lang_code) == get_text(
                "tab1_abstract_summary_partial_single", lang_code
            )
            assert format_abstract_quality_summary_warning(0, 2, lang=lang_code) == get_text(
                "tab1_abstract_summary_partial_plural", lang_code, partial=2
            )
            both_loc = format_abstract_quality_summary_warning(2, 3, lang=lang_code) or ""
            assert get_text(
                "tab1_abstract_summary_missing_plural_clause", lang_code, missing=2
            ) in both_loc
            assert get_text(
                "tab1_abstract_summary_partial_plural_clause", lang_code, partial=3
            ) in both_loc
            assert format_missing_abstract_card_warning(
                has_publisher_link=True, lang=lang_code
            ) == get_text("tab1_missing_abstract_card_warn_link", lang_code)
            assert format_missing_abstract_card_warning(
                has_publisher_link=False, lang=lang_code
            ) == get_text("tab1_missing_abstract_card_warn_no_link", lang_code)
            assert "Publisher / DOI" not in get_text(
                "tab1_missing_abstract_card_warn_no_link", lang_code
            )
            assert format_partial_abstract_expander_warning(
                is_rsc=True, has_publisher_link=True, lang=lang_code
            ) == get_text("tab1_partial_abstract_rsc_link_warn", lang_code)
            assert format_partial_abstract_expander_warning(
                is_rsc=True, has_publisher_link=False, lang=lang_code
            ) == get_text("tab1_partial_abstract_rsc_no_link_warn", lang_code)
            assert format_partial_abstract_expander_warning(
                is_rsc=False, has_publisher_link=True, lang=lang_code
            ) == get_text("tab1_partial_abstract_general_link_warn", lang_code)
            assert format_partial_abstract_expander_warning(
                is_rsc=False, has_publisher_link=False, lang=lang_code
            ) == get_text("tab1_partial_abstract_general_no_link_warn", lang_code)
            assert format_extraction_method_label(
                None, lang_code, has_abstract=False
            ) == get_text("tab1_method_no_abstract", lang_code)
            assert format_extraction_method_label(
                None, lang_code, has_abstract=True
            ) == get_text("tab1_method_pending", lang_code)

        # Default-arg English checks
        assert "1 loaded paper has no indexed abstract" in (
            format_abstract_quality_summary_warning(1, 0) or ""
        )
        assert "3 loaded papers have no indexed abstract" in (
            format_abstract_quality_summary_warning(3, 0) or ""
        )
        assert "1 loaded paper appears to have a partial" in (
            format_abstract_quality_summary_warning(0, 1) or ""
        )
        assert "2 loaded papers appear to have partial" in (
            format_abstract_quality_summary_warning(0, 2) or ""
        )
        both_msg = format_abstract_quality_summary_warning(2, 3) or ""
        assert "2 loaded papers have no indexed abstract" in both_msg
        assert "3 appear to have partial" in both_msg
        assert "Publisher / DOI" in both_msg
        assert "Publisher / DOI" not in get_text("tab1_partial_abstract_rsc_no_link_warn", "en")
        assert "Publisher / DOI" not in get_text("tab1_partial_abstract_general_no_link_warn", "en")

        # Real demo bundles: QSE flags its 2 short RSC abstracts (keeping W4389398624 ok); SSB has 0
        qse_entries = load_demo_literature(DEMO_QSE_ID)
        assert summarize_abstract_quality(qse_entries) == (0, 2)
        eer_entry = next(e for e in qse_entries if e.paper.paper_id == "W4389398624")
        assert classify_paper_abstract(eer_entry.paper).status == "ok"
        assert summarize_abstract_quality(load_demo_literature(DEMO_SSB_ID)) == (0, 0)

    def test_summary_warning_banner_appears_only_when_missing_or_partial_present(self) -> None:
        complete_entry = LiteratureScoutEntry(
            paper=PaperRecord(
                paper_id="W_OK_ONLY",
                title="Complete Abstract Battery Study",
                authors=["A. First", "B. PI"],
                last_author_pi="B. PI",
                institutions=["MIT"],
                countries=["US"],
                year=2025,
                venue="Nature Energy",
                doi="10.1038/s41560-025-00010-1",
                abstract=self._long_abstract(360, ending="."),
                citation_count=20,
            ),
            extraction=Tier1AbstractExtraction(
                paper_id="W_OK_ONLY",
                electrolyte_or_tech_class="QSE",
                relevance_score=8.8,
                extraction_method="gemini",
            ),
        )
        missing_entry = LiteratureScoutEntry(
            paper=PaperRecord(
                paper_id="W_MISS_SUM",
                title="Missing Abstract Study",
                authors=["C. PI"],
                last_author_pi="C. PI",
                institutions=["Stanford University"],
                countries=["US"],
                year=2025,
                venue="Energy & Environmental Science",
                doi="10.1039/d5ee00010a",
                abstract=None,
                citation_count=12,
            ),
            extraction=None,
        )
        partial_entry = LiteratureScoutEntry(
            paper=PaperRecord(
                paper_id="W_PART_SUM",
                title="Shortened Abstract Study",
                authors=["D. PI"],
                last_author_pi="D. PI",
                institutions=["ETH Zurich"],
                countries=["CH"],
                year=2025,
                venue="Joule",
                doi="10.1016/j.joule.2025.0001",
                abstract=self._long_abstract(310, ending="..."),
                citation_count=15,
            ),
            extraction=None,
        )

        # Case 1: All complete abstracts -> ZERO warning banners in both Cards and Table view
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        at.session_state["lit_entries"] = [complete_entry]
        at.session_state["lit_checkpoint"] = None
        at.session_state["lit_shortlist_ids"] = set()
        at.run()
        assert not at.exception
        assert len(at.main.warning) == 0

        at.segmented_control(key="t1_view_mode_en").set_value("table").run()
        assert not at.exception
        assert len(at.main.warning) == 0

        # Case 2: Both missing and partial -> compact summary banner renders in Table AND Cards view
        at.session_state["lit_entries"] = [complete_entry, missing_entry, partial_entry]
        at.run()
        assert not at.exception
        expected_both = format_abstract_quality_summary_warning(1, 1)
        assert expected_both is not None
        assert any(w.value == expected_both for w in at.main.warning)

        at.segmented_control(key="t1_view_mode_en").set_value("cards").run()
        assert not at.exception
        assert any(w.value == expected_both for w in at.main.warning)

        # Toggle to zh and zh-HK -> summary warning banner localizes cleanly
        for lang_code in ("zh", "zh-HK"):
            at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value(lang_code).run()
            assert not at.exception
            expected_loc = format_abstract_quality_summary_warning(1, 1, lang=lang_code)
            assert expected_loc is not None
            assert any(w.value == expected_loc for w in at.main.warning)

    def test_missing_abstract_cards_status_and_warning_with_and_without_link(self) -> None:
        miss_with_link = LiteratureScoutEntry(
            paper=PaperRecord(
                paper_id="W_MISS_LINK",
                title="Paywalled Paper Without Indexed Abstract",
                authors=["A. First", "B. PI"],
                last_author_pi="B. PI",
                institutions=["MIT"],
                countries=["US"],
                year=2025,
                venue="Energy & Environmental Science",
                doi="10.1039/d5ee00999a",
                abstract=None,
                citation_count=18,
            ),
            extraction=None,
        )
        miss_no_link = LiteratureScoutEntry(
            paper=PaperRecord(
                paper_id="W_MISS_NOLINK",
                title="No-Link Paper With Under-20-Char Abstract",
                authors=["C. First", "D. PI"],
                last_author_pi="D. PI",
                institutions=["Stanford University"],
                countries=["US"],
                year=2025,
                venue="Joule",
                doi=None,
                landing_page_url=None,
                abstract="No abstract.",
                citation_count=5,
            ),
            extraction=None,
        )

        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        at.session_state["lit_entries"] = [miss_with_link, miss_no_link]
        at.session_state["lit_checkpoint"] = None
        at.session_state["lit_shortlist_ids"] = set()
        at.run()
        assert not at.exception

        # Card WITH DOI/URL: replaced status + Publisher / DOI warning banner + no View abstract expander
        card_link = at.container(key="t1_card_W_MISS_LINK")
        cap_link = "\n".join(c.value for c in card_link.caption)
        assert get_text("tab1_no_abstract_status", "en") in cap_link
        assert "Not yet screened" not in cap_link
        assert len(card_link.warning) == 1
        assert card_link.warning[0].value == get_text("tab1_missing_abstract_card_warn_link", "en")
        assert "Publisher / DOI" in card_link.warning[0].value
        assert len(card_link.expander) == 0

        # Card WITHOUT DOI/URL: replaced status + graceful no-link warning banner + no View abstract expander
        card_nolink = at.container(key="t1_card_W_MISS_NOLINK")
        cap_nolink = "\n".join(c.value for c in card_nolink.caption)
        assert get_text("tab1_no_abstract_status", "en") in cap_nolink
        assert "Not yet screened" not in cap_nolink
        assert len(card_nolink.warning) == 1
        assert card_nolink.warning[0].value == get_text(
            "tab1_missing_abstract_card_warn_no_link", "en"
        )
        assert "Publisher / DOI" not in card_nolink.warning[0].value
        assert len(card_nolink.expander) == 0

        # Switch to zh and zh-HK -> missing-abstract status & card warnings localize
        for lang_code in ("zh", "zh-HK"):
            at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value(lang_code).run()
            assert not at.exception
            c_link = at.container(key="t1_card_W_MISS_LINK")
            assert get_text("tab1_no_abstract_status", lang_code) in "\n".join(
                c.value for c in c_link.caption
            )
            assert c_link.warning[0].value == get_text(
                "tab1_missing_abstract_card_warn_link", lang_code
            )
            c_nolink = at.container(key="t1_card_W_MISS_NOLINK")
            assert c_nolink.warning[0].value == get_text(
                "tab1_missing_abstract_card_warn_no_link", lang_code
            )

    def test_partial_abstract_cards_badge_and_expander_warnings_rsc_general_and_no_url(self) -> None:
        rsc_with_link = LiteratureScoutEntry(
            paper=PaperRecord(
                paper_id="W_RSC_LINK",
                title="RSC Journal Short Abstract With DOI",
                authors=["A. PI"],
                last_author_pi="A. PI",
                institutions=["Cambridge University"],
                countries=["GB"],
                year=2025,
                venue="Journal of Materials Chemistry A",
                doi="10.1039/d5ta00123a",
                abstract=self._long_abstract(310, ending="."),
                citation_count=40,
            ),
            extraction=Tier1AbstractExtraction(
                paper_id="W_RSC_LINK",
                electrolyte_or_tech_class="QSE",
                relevance_score=8.7,
                extraction_method="gemini",
            ),
        )
        rsc_no_link = LiteratureScoutEntry(
            paper=PaperRecord(
                paper_id="W_RSC_NOLINK",
                title="RSC Journal Short Abstract Without URL",
                authors=["B. PI"],
                last_author_pi="B. PI",
                institutions=["Oxford University"],
                countries=["GB"],
                year=2025,
                venue="EES Batteries",
                doi=None,
                landing_page_url=None,
                abstract=self._long_abstract(300, ending="."),
                citation_count=10,
            ),
            extraction=None,
        )
        gen_with_link = LiteratureScoutEntry(
            paper=PaperRecord(
                paper_id="W_GEN_LINK",
                title="Non-RSC Truncated Abstract With URL",
                authors=["C. PI"],
                last_author_pi="C. PI",
                institutions=["MIT"],
                countries=["US"],
                year=2025,
                venue="Joule",
                landing_page_url="https://publisher.example.org/joule/1234",
                abstract=self._long_abstract(320, ending="..."),
                citation_count=25,
            ),
            extraction=Tier1AbstractExtraction(
                paper_id="W_GEN_LINK",
                electrolyte_or_tech_class="Sulfide SSE",
                relevance_score=8.2,
                extraction_method="gemini",
            ),
        )
        gen_no_link = LiteratureScoutEntry(
            paper=PaperRecord(
                paper_id="W_GEN_NOLINK",
                title="Non-RSC Cutoff Abstract Without URL",
                authors=["D. PI"],
                last_author_pi="D. PI",
                institutions=["Tsinghua University"],
                countries=["CN"],
                year=2025,
                venue="Nature Energy",
                doi=None,
                landing_page_url=None,
                abstract=self._long_abstract(300, ending=""),
                citation_count=8,
            ),
            extraction=None,
        )
        ok_entry = LiteratureScoutEntry(
            paper=PaperRecord(
                paper_id="W_COMPLETE",
                title="Complete Abstract Control Paper",
                authors=["E. PI"],
                last_author_pi="E. PI",
                institutions=["Stanford University"],
                countries=["US"],
                year=2025,
                venue="Nature Energy",
                doi="10.1038/s41560-025-00099-9",
                abstract=self._long_abstract(450, ending="."),
                citation_count=50,
            ),
            extraction=Tier1AbstractExtraction(
                paper_id="W_COMPLETE",
                electrolyte_or_tech_class="QSE",
                relevance_score=9.2,
                extraction_method="gemini",
            ),
        )

        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        at.session_state["lit_entries"] = [
            ok_entry,
            rsc_with_link,
            gen_with_link,
            rsc_no_link,
            gen_no_link,
        ]
        at.session_state["lit_checkpoint"] = None
        at.session_state["lit_shortlist_ids"] = set()
        at.run()
        assert not at.exception

        expected_badge = (
            f":orange-badge[:material/warning: {get_text('tab1_partial_abstract_badge', 'en')}]"
        )

        # Complete control paper: NO Partial abstract badge and NO expander warning
        ok_card = at.container(key="t1_card_W_COMPLETE")
        assert expected_badge not in "\n".join(m.value for m in ok_card.markdown)
        ok_exp = at.expander(key="t1_abstract_exp_W_COMPLETE")
        assert len(ok_exp.warning) == 0

        # RSC + DOI/URL (screened)
        c1 = at.container(key="t1_card_W_RSC_LINK")
        assert expected_badge in "\n".join(m.value for m in c1.markdown)
        exp1 = at.expander(key="t1_abstract_exp_W_RSC_LINK")
        assert len(exp1.warning) == 1
        assert exp1.warning[0].value == get_text("tab1_partial_abstract_rsc_link_warn", "en")
        assert "Royal Society of Chemistry" in exp1.warning[0].value
        assert "Publisher / DOI" in exp1.warning[0].value

        # RSC without URL (unscreened): badge + "Not yet screened" + RSC no-link warning
        c2 = at.container(key="t1_card_W_RSC_NOLINK")
        assert expected_badge in "\n".join(m.value for m in c2.markdown)
        assert "Not yet screened" in "\n".join(c.value for c in c2.caption)
        exp2 = at.expander(key="t1_abstract_exp_W_RSC_NOLINK")
        assert len(exp2.warning) == 1
        assert exp2.warning[0].value == get_text("tab1_partial_abstract_rsc_no_link_warn", "en")
        assert "Royal Society of Chemistry" in exp2.warning[0].value
        assert "Publisher / DOI" not in exp2.warning[0].value

        # Other publisher + URL (screened)
        c3 = at.container(key="t1_card_W_GEN_LINK")
        assert expected_badge in "\n".join(m.value for m in c3.markdown)
        exp3 = at.expander(key="t1_abstract_exp_W_GEN_LINK")
        assert len(exp3.warning) == 1
        assert exp3.warning[0].value == get_text("tab1_partial_abstract_general_link_warn", "en")
        assert "Royal Society of Chemistry" not in exp3.warning[0].value
        assert "Publisher / DOI" in exp3.warning[0].value

        # Other publisher without URL (unscreened)
        c4 = at.container(key="t1_card_W_GEN_NOLINK")
        assert expected_badge in "\n".join(m.value for m in c4.markdown)
        assert "Not yet screened" in "\n".join(c.value for c in c4.caption)
        exp4 = at.expander(key="t1_abstract_exp_W_GEN_NOLINK")
        assert len(exp4.warning) == 1
        assert exp4.warning[0].value == get_text("tab1_partial_abstract_general_no_link_warn", "en")
        assert "Royal Society of Chemistry" not in exp4.warning[0].value
        assert "Publisher / DOI" not in exp4.warning[0].value

        # Switch to zh and zh-HK -> partial badge & all 4 expander warnings localize
        for lang_code in ("zh", "zh-HK"):
            at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value(lang_code).run()
            assert not at.exception
            loc_badge = (
                f":orange-badge[:material/warning: "
                f"{get_text('tab1_partial_abstract_badge', lang_code)}]"
            )
            assert loc_badge in "\n".join(
                m.value for m in at.container(key="t1_card_W_RSC_LINK").markdown
            )
            assert at.expander(key="t1_abstract_exp_W_RSC_LINK").warning[0].value == get_text(
                "tab1_partial_abstract_rsc_link_warn", lang_code
            )
            assert at.expander(key="t1_abstract_exp_W_RSC_NOLINK").warning[0].value == get_text(
                "tab1_partial_abstract_rsc_no_link_warn", lang_code
            )
            assert at.expander(key="t1_abstract_exp_W_GEN_LINK").warning[0].value == get_text(
                "tab1_partial_abstract_general_link_warn", lang_code
            )
            assert at.expander(key="t1_abstract_exp_W_GEN_NOLINK").warning[0].value == get_text(
                "tab1_partial_abstract_general_no_link_warn", lang_code
            )

    def test_table_view_scoring_column_no_abstract_vs_pending(self) -> None:
        screened_entry = LiteratureScoutEntry(
            paper=PaperRecord(
                paper_id="T_SCREENED",
                title="Screened Complete Paper",
                authors=["A. PI"],
                year=2025,
                venue="Nature Energy",
                abstract=self._long_abstract(350, ending="."),
                citation_count=30,
            ),
            extraction=Tier1AbstractExtraction(
                paper_id="T_SCREENED",
                electrolyte_or_tech_class="QSE",
                relevance_score=9.0,
                extraction_method="gemini",
            ),
        )
        pending_ok_entry = LiteratureScoutEntry(
            paper=PaperRecord(
                paper_id="T_PENDING_OK",
                title="Unscreened Paper With Usable Abstract",
                authors=["B. PI"],
                year=2025,
                venue="Joule",
                abstract=self._long_abstract(320, ending="."),
                citation_count=10,
            ),
            extraction=None,
        )
        pending_partial_entry = LiteratureScoutEntry(
            paper=PaperRecord(
                paper_id="T_PENDING_PARTIAL",
                title="Unscreened Paper With Partial Abstract",
                authors=["C. PI"],
                year=2025,
                venue="Chemical Communications",
                doi="10.1039/d5cc00001a",
                abstract=self._long_abstract(260, ending="."),
                citation_count=10,
            ),
            extraction=None,
        )
        missing_none_entry = LiteratureScoutEntry(
            paper=PaperRecord(
                paper_id="T_MISSING_NONE",
                title="Paper With Blank Abstract",
                authors=["D. PI"],
                year=2025,
                venue="Energy & Environmental Science",
                doi="10.1039/d5ee00002a",
                abstract=None,
                citation_count=5,
            ),
            extraction=None,
        )
        missing_short_entry = LiteratureScoutEntry(
            paper=PaperRecord(
                paper_id="T_MISSING_SHORT",
                title="Paper With Under-20-Char Abstract",
                authors=["E. PI"],
                year=2025,
                venue="Joule",
                abstract="Too short.",
                citation_count=5,
            ),
            extraction=None,
        )

        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        at.session_state["lit_entries"] = [
            screened_entry,
            pending_ok_entry,
            pending_partial_entry,
            missing_none_entry,
            missing_short_entry,
        ]
        at.session_state["lit_checkpoint"] = None
        at.session_state["lit_shortlist_ids"] = set()
        at.segmented_control(key="t1_view_mode_en").set_value("table").run()
        assert not at.exception

        df_rendered = at.dataframe[0].value
        scoring_by_title = dict(zip(df_rendered["title"].tolist(), df_rendered["scoring"].tolist()))
        assert scoring_by_title["Screened Complete Paper"] == "Gemini AI"
        assert scoring_by_title["Unscreened Paper With Usable Abstract"] == "Pending"
        assert scoring_by_title["Unscreened Paper With Partial Abstract"] == "Pending"
        assert scoring_by_title["Paper With Blank Abstract"] == "No abstract"
        assert scoring_by_title["Paper With Under-20-Char Abstract"] == "No abstract"

        # Switch to zh and zh-HK -> "No abstract" vs "Pending" localize in Table Scoring column
        for lang_code in ("zh", "zh-HK"):
            at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value(lang_code).run()
            assert not at.exception
            df_loc = at.dataframe[0].value
            loc_map = dict(zip(df_loc["title"].tolist(), df_loc["scoring"].tolist()))
            assert loc_map["Unscreened Paper With Usable Abstract"] == get_text(
                "tab1_method_pending", lang_code
            )
            assert loc_map["Paper With Blank Abstract"] == get_text(
                "tab1_method_no_abstract", lang_code
            )
            assert loc_map["Paper With Under-20-Char Abstract"] == get_text(
                "tab1_method_no_abstract", lang_code
            )

    def test_readme_abstract_note_and_trilingual_abstract_keys_localized(self) -> None:
        assert missing_keys() == {}
        assert (
            set(TRANSLATIONS["en"].keys())
            == set(TRANSLATIONS["zh"].keys())
            == set(TRANSLATIONS["zh-HK"].keys())
        )

        # Both zh-CN and zh-HK now contain localized abstract warning & status labels
        assert TRANSLATIONS["zh"]["tab1_no_abstract_status"] == "无可用摘要 — 已跳过自动筛选"
        assert TRANSLATIONS["zh"]["tab1_partial_abstract_badge"] == "摘要不完整"
        assert TRANSLATIONS["zh"]["tab1_method_no_abstract"] == "无摘要"
        assert TRANSLATIONS["zh-HK"]["tab1_no_abstract_status"] == "無可用摘要 — 已跳過自動篩選"
        assert TRANSLATIONS["zh-HK"]["tab1_partial_abstract_badge"] == "摘要不完整"
        assert TRANSLATIONS["zh-HK"]["tab1_method_no_abstract"] == "無摘要"

        # English README documents missing/partial abstracts in plain English
        readme_en = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        assert "Missing or Shortened Abstracts in Tab 1" in readme_en
        assert "Royal Society of Chemistry" in readme_en
        assert "No abstract" in readme_en
        assert "Partial abstract" in readme_en
        assert "Publisher / DOI" in readme_en
        for forbidden_doc in ("Tier 1", "Tier 2", "Phase A", "Phase B", "Auto-Sweep"):
            assert forbidden_doc not in readme_en

        # Both Chinese READMEs document missing/partial abstracts in Simplified and HK Traditional Chinese
        readme_zh = (REPO_ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
        assert "标签页 1 中缺失或被截短的摘要" in readme_zh
        assert "Royal Society of Chemistry" in readme_zh
        assert "No abstract" in readme_zh
        assert "Partial abstract" in readme_zh
        assert "出版商 / DOI" in readme_zh

        readme_hk = (REPO_ROOT / "README.zh-HK.md").read_text(encoding="utf-8")
        assert "分頁 1 中缺失或被截短的摘要" in readme_hk
        assert "Royal Society of Chemistry" in readme_hk
        assert "No abstract" in readme_hk
        assert "Partial abstract" in readme_hk
        assert "出版商 / DOI" in readme_hk


# =============================================================================
# 8. Step S2: Optional Session OpenAlex Key & Service-Unavailable Banner Tests
# =============================================================================


class TestOpenAlexSessionKeyAndOutageBanner:
    def test_tab1_passes_session_openalex_key_and_redacts_in_errors(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)

        captured_keys: list[str] = []
        sample_paper = PaperRecord(
            paper_id="W_OA_KEY_1",
            title="Keyed OpenAlex Search Paper",
            authors=["A. First", "B. Senior"],
            last_author_pi="B. Senior",
            institutions=["Stanford University"],
            countries=["US"],
            year=2025,
            venue="Nature Energy",
            abstract="A practical quasi-solid gel polymer electrolyte for high-loading pouch cells.",
            citation_count=42,
        )

        class _RecordingClient:
            def __init__(self, *, openalex_api_key: str = "", **kwargs: object) -> None:
                captured_keys.append(openalex_api_key)

            def search_papers(self, *args: object, **kwargs: object) -> SearchResult:
                return SearchResult(
                    papers=[sample_paper],
                    next_cursor="cursor_next_123",
                    total_available=1,
                    source_api="openalex",
                    search_failed=False,
                )

        secret_oa_key = "oa-secret-session-key-987654321"
        with patch("ui.tab_literature.FrontierSearchClient", _RecordingClient):
            at = AppTest.from_file(APP_PATH, default_timeout=20)
            at.session_state["openalex_api_key"] = ""
            at.session_state["sidebar_openalex_key_input"] = ""
            at.run()
            assert not at.exception

            # Save OpenAlex key in sidebar and run a Custom search
            at.sidebar.text_input(key="sidebar_openalex_key_input").set_value(secret_oa_key).run()
            at.sidebar.button(key="sidebar_save_openalex_key_btn").click().run()
            assert not at.exception

            at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
            at.text_input(key="t1_keywords").set_value("gel polymer electrolyte").run()
            at.button(key="t1_fetch_btn").click().run()
            assert not at.exception
            assert captured_keys == [secret_oa_key]
            assert at.session_state["lit_search_meta"]["search_failed"] is False
            assert len(at.session_state["lit_entries"]) == 1

            # Clear OpenAlex key in sidebar and run again -> empty string passed
            at.sidebar.button(key="sidebar_clear_openalex_key_btn").click().run()
            at.button(key="t1_fetch_btn").click().run()
            assert not at.exception
            assert captured_keys == [secret_oa_key, ""]

        # Verify OpenAlex key is redacted from unexpected search exceptions
        class _FailingClient:
            def __init__(self, *, openalex_api_key: str = "", **kwargs: object) -> None:
                self.openalex_api_key = openalex_api_key

            def search_papers(self, *args: object, **kwargs: object) -> SearchResult:
                raise RuntimeError(
                    f"Request failed for https://api.openalex.org/works?api_key={self.openalex_api_key} "
                    f"with token {self.openalex_api_key}"
                )

        with patch("ui.tab_literature.FrontierSearchClient", _FailingClient):
            at_err = AppTest.from_file(APP_PATH, default_timeout=20)
            at_err.session_state["openalex_api_key"] = ""
            at_err.session_state["sidebar_openalex_key_input"] = ""
            at_err.run()
            at_err.sidebar.text_input(key="sidebar_openalex_key_input").set_value(
                secret_oa_key
            ).run()
            at_err.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
            at_err.text_input(key="t1_keywords").set_value("sulfide electrolyte").run()
            at_err.button(key="t1_fetch_btn").click().run()
            assert not at_err.exception
            assert len(at_err.main.error) >= 1
            err_blob = "\n".join(e.value for e in at_err.main.error)
            assert secret_oa_key not in err_blob
            assert escape_markdown_text("[REDACTED_API_KEY]") in err_blob

    def test_tab1_service_unavailable_banner_vs_genuine_zero_matches(self) -> None:
        outage_res = SearchResult(
            papers=[],
            next_cursor=None,
            total_available=0,
            source_api="openalex",
            search_failed=True,
            warnings=[
                "OpenAlex search is temporarily unavailable (HTTP 503). Anonymous traffic paused.",
                "Semantic Scholar search fallback rate-limited (HTTP 429).",
                "Europe PMC backup search failed (HTTP 503).",
            ],
        )

        # 1. Service outage (search_failed=True, papers=[]) -> shows Service Unavailable banner,
        #    NOT the misleading "No papers matched your query" banner
        with patch("scouting.search.FrontierSearchClient.search_papers", return_value=outage_res):
            at = AppTest.from_file(APP_PATH, default_timeout=20).run()
            at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
            at.text_input(key="t1_keywords").set_value("solid-state lithium battery").run()
            at.button(key="t1_fetch_btn").click().run()
            assert not at.exception
            assert at.session_state["lit_search_meta"]["search_failed"] is True
            assert len(at.session_state["lit_entries"]) == 0

            warn_titles = [w.proto.title for w in at.main.warning]
            warn_bodies = [w.value for w in at.main.warning]
            assert get_text("tab1_search_unavailable_title", "en") in warn_titles
            assert get_text("tab1_search_unavailable_body", "en") in warn_bodies
            assert get_text("tab1_search_warnings_title", "en", count=3) in warn_titles
            # Service unavailable notice appears ABOVE diagnostic details
            assert warn_titles.index(
                get_text("tab1_search_unavailable_title", "en")
            ) < warn_titles.index(get_text("tab1_search_warnings_title", "en", count=3))
            # Misleading empty-result message MUST NOT appear
            assert all(get_text("tab1_search_empty", "en") not in b for b in warn_bodies)
            assert all("No papers matched your query" not in b for b in warn_bodies)

            # Switch languages -> Service Unavailable banner localizes cleanly to zh and zh-HK
            for lang_code in ("zh", "zh-HK"):
                at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value(lang_code).run()
                assert not at.exception
                loc_titles = [w.proto.title for w in at.main.warning]
                loc_bodies = [w.value for w in at.main.warning]
                assert get_text("tab1_search_unavailable_title", lang_code) in loc_titles
                assert get_text("tab1_search_unavailable_body", lang_code) in loc_bodies
                assert all(
                    get_text("tab1_search_empty", lang_code) not in b for b in loc_bodies
                )

        # 2. Genuine 0-match query (search_failed=False, papers=[]) -> preserves "No papers matched"
        empty_res = SearchResult(
            papers=[],
            next_cursor=None,
            total_available=0,
            source_api="openalex",
            search_failed=False,
            warnings=[],
        )
        with patch("scouting.search.FrontierSearchClient.search_papers", return_value=empty_res):
            at2 = AppTest.from_file(APP_PATH, default_timeout=20).run()
            at2.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
            at2.text_input(key="t1_keywords").set_value("xyzzy_nonexistent_electrolyte_999").run()
            at2.button(key="t1_fetch_btn").click().run()
            assert not at2.exception
            assert at2.session_state["lit_search_meta"]["search_failed"] is False
            warn_titles2 = [w.proto.title for w in at2.main.warning]
            warn_bodies2 = [w.value for w in at2.main.warning]
            assert get_text("tab1_search_empty", "en") in warn_bodies2
            assert get_text("tab1_search_unavailable_title", "en") not in warn_titles2

    @pytest.mark.parametrize(
        ("source_api", "expected_source_label"),
        [
            ("semantic_scholar", "Semantic Scholar"),
            ("europe_pmc", "Europe PMC"),
        ],
    )
    def test_tab1_backup_search_results_render_cleanly_with_diagnostics(
        self, source_api: str, expected_source_label: str
    ) -> None:
        backup_paper = PaperRecord(
            paper_id=f"BK_{source_api}",
            title="Backup Source Quasi-Solid Battery Study",
            authors=["C. Author", "D. PI"],
            last_author_pi="D. PI",
            institutions=["ETH Zurich"],
            countries=["CH"],
            year=2025,
            venue="Joule",
            abstract="A gel-polymer electrolyte enabling practical high-loading lithium metal cells.",
            citation_count=19,
            source_api=source_api,
        )
        backup_res = SearchResult(
            papers=[backup_paper],
            next_cursor=None,
            total_available=12,
            source_api=source_api,
            search_failed=False,
            warnings=[
                f"Results were fetched via {expected_source_label} while OpenAlex was temporarily unavailable."
            ],
        )
        with patch("scouting.search.FrontierSearchClient.search_papers", return_value=backup_res):
            at = AppTest.from_file(APP_PATH, default_timeout=20).run()
            at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
            at.text_input(key="t1_keywords").set_value("quasi-solid electrolyte").run()
            at.button(key="t1_fetch_btn").click().run()
            assert not at.exception
            assert at.session_state["lit_search_meta"]["search_failed"] is False
            assert at.session_state["lit_search_meta"]["source_api"] == source_api
            assert len(at.session_state["lit_entries"]) == 1
            # Success banner names the backup source (not falsely OpenAlex)
            assert len(at.main.success) == 1
            assert expected_source_label in at.main.success[0].value
            assert "on OpenAlex" not in at.main.success[0].value
            # Diagnostic notice renders cleanly without showing empty or unavailable banners
            warn_titles = [w.proto.title for w in at.main.warning]
            warn_bodies = [w.value for w in at.main.warning]
            assert get_text("tab1_search_warnings_title", "en", count=1) in warn_titles
            assert any(expected_source_label in b for b in warn_bodies)
            assert get_text("tab1_search_unavailable_title", "en") not in warn_titles
            assert all(get_text("tab1_search_empty", "en") not in b for b in warn_bodies)
            # Global Lab Radar charts still render cleanly for the backup paper
            assert len(at.echarts_chart) == 4


# =============================================================================
# 9. Task 2: Tab 1 Load More & Append + Step 2 Screening Continuation Tests
# =============================================================================


class TestTab1LoadMoreAndAppend:
    @staticmethod
    def _make_paper(
        paper_id: str,
        title: str,
        *,
        pi: str,
        institution: str,
        country: str,
        year: int = 2025,
        venue: str = "Sample Battery Journal",
        doi: str | None = None,
        abstract: str | None = None,
        citations: int = 15,
    ) -> PaperRecord:
        return PaperRecord(
            paper_id=paper_id,
            title=title,
            authors=[f"Author {paper_id}", pi],
            last_author_pi=pi,
            institutions=[institution],
            countries=[country],
            year=year,
            venue=venue,
            doi=doi or f"10.9999/sample.{paper_id.lower()}",
            abstract=(
                abstract
                if abstract is not None
                else (
                    f"Experimental study {paper_id} investigating a practical quasi-solid polymer "
                    "electrolyte in high-loading lithium metal pouch cells with stable cycling "
                    "and low polarization across wide temperatures."
                )
            ),
            citation_count=citations,
        )

    def test_queries_match_for_append_and_build_checkpoint_sort(self) -> None:
        active = SearchQueryConfig(
            keywords="gel polymer electrolyte",
            journal_filter=["Nature Energy", "Joule"],
            year_from=2021,
            year_to=2025,
            max_papers=50,
            sort="citations",
            require_abstract=True,
        )

        # Exact match + case/whitespace/order normalization stays compatible
        assert queries_match_for_append(
            active,
            keywords="  GEL   Polymer Electrolyte  ",
            journal_filter="joule,  nature  energy",
            year_from=2021,
            year_to=2025,
            all_years=False,
            sort="CITATIONS",
            require_abstract=True,
        )
        assert (
            get_append_query_mismatches(
                active,
                keywords="  GEL   Polymer Electrolyte  ",
                journal_filter=["joule", "NATURE ENERGY"],
                year_from=2021,
                year_to=2025,
                all_years=False,
                sort="citations",
                require_abstract=True,
            )
            == []
        )

        # Changing batch size (max_papers) or backfill toggle stays compatible
        active_larger_batch = active.model_copy(update={"max_papers": 500})
        assert queries_match_for_append(
            active_larger_batch,
            keywords="gel polymer electrolyte",
            journal_filter="Nature Energy, Joule",
            year_from=2021,
            year_to=2025,
            all_years=False,
            sort="citations",
            require_abstract=True,
        )

        # None active_query never matches
        assert not queries_match_for_append(
            None,
            keywords="gel polymer electrolyte",
        )

        # Each changed filter individually triggers a mismatch with the exact field key
        assert get_append_query_mismatches(
            active,
            keywords="sulfide electrolyte",
            journal_filter="Nature Energy, Joule",
            year_from=2021,
            year_to=2025,
            all_years=False,
            sort="citations",
            require_abstract=True,
        ) == ["keywords"]
        assert not queries_match_for_append(
            active,
            keywords="sulfide electrolyte",
            journal_filter="Nature Energy, Joule",
            year_from=2021,
            year_to=2025,
            all_years=False,
            sort="citations",
            require_abstract=True,
        )

        assert get_append_query_mismatches(
            active,
            keywords="gel polymer electrolyte",
            journal_filter="Nature Energy",
            year_from=2021,
            year_to=2025,
            all_years=False,
            sort="citations",
            require_abstract=True,
        ) == ["journal_filter"]

        assert get_append_query_mismatches(
            active,
            keywords="gel polymer electrolyte",
            journal_filter="Nature Energy, Joule",
            year_from=2020,
            year_to=2025,
            all_years=False,
            sort="citations",
            require_abstract=True,
        ) == ["year_range"]

        assert get_append_query_mismatches(
            active,
            keywords="gel polymer electrolyte",
            journal_filter="Nature Energy, Joule",
            year_from=2021,
            year_to=2025,
            all_years=True,
            sort="citations",
            require_abstract=True,
        ) == ["year_range"]

        assert get_append_query_mismatches(
            active,
            keywords="gel polymer electrolyte",
            journal_filter="Nature Energy, Joule",
            year_from=2021,
            year_to=2025,
            all_years=False,
            sort="date",
            require_abstract=True,
        ) == ["sort"]

        assert get_append_query_mismatches(
            active,
            keywords="gel polymer electrolyte",
            journal_filter="Nature Energy, Joule",
            year_from=2021,
            year_to=2025,
            all_years=False,
            sort="citations",
            require_abstract=False,
        ) == ["require_abstract"]

        # Respects all_years when active_query has open year bounds (None, None)
        open_years_query = SearchQueryConfig(
            keywords="solid state battery",
            year_from=None,
            year_to=None,
            sort="relevance",
        )
        assert queries_match_for_append(
            open_years_query,
            keywords="solid state battery",
            year_from=2020,
            year_to=2026,
            all_years=True,
            sort="relevance",
            require_abstract=False,
        )
        assert get_append_query_mismatches(
            open_years_query,
            keywords="solid state battery",
            year_from=2020,
            year_to=2026,
            all_years=False,
            sort="relevance",
            require_abstract=False,
        ) == ["year_range"]

        # Localized mismatch field formatting across all three languages
        for lang_code in SUPPORTED_LANGUAGES:
            formatted = format_append_mismatch_fields(["keywords", "sort"], lang=lang_code)
            assert get_text("tab1_keywords_label", lang_code) in formatted
            assert get_text("tab1_sort_label", lang_code) in formatted

        # build_checkpoint_from_entries accepts and preserves `sort`
        sample_entry = LiteratureScoutEntry(
            paper=self._make_paper(
                "W_SORT_1",
                "Sample Sort Preservation Study",
                pi="Sample PI",
                institution="Example University",
                country="US",
            )
        )
        ckpt_default = build_checkpoint_from_entries([sample_entry], keywords="sample topic")
        assert ckpt_default.query.sort == "relevance"
        ckpt_date = build_checkpoint_from_entries(
            [sample_entry],
            keywords="sample topic",
            sort="date",
        )
        assert ckpt_date.query.sort == "date"

    def test_end_to_end_fetch_screen_shortlist_append_and_resume_screening(self) -> None:
        p1 = self._make_paper(
            "W_APP_1",
            "Sample Gel Polymer Electrolyte Paper Alpha",
            pi="Sample PI Alpha",
            institution="Example Institute Alpha",
            country="US",
            year=2024,
            citations=60,
        )
        p2 = self._make_paper(
            "W_APP_2",
            "Sample Fluorinated Gel Electrolyte Paper Beta",
            pi="Sample PI Beta",
            institution="Example Institute Beta",
            country="CN",
            year=2025,
            citations=40,
        )
        p3 = self._make_paper(
            "W_APP_3",
            "Sample Crosslinked Polymer Electrolyte Paper Gamma",
            pi="Sample PI Gamma",
            institution="Example Institute Gamma",
            country="JP",
            year=2025,
            citations=25,
        )
        p4 = self._make_paper(
            "W_APP_4",
            "Sample Low-Temperature Polymer Electrolyte Paper Delta",
            pi="Sample PI Delta",
            institution="Example Institute Delta",
            country="DE",
            year=2026,
            citations=12,
        )

        search_calls: list[dict[str, object]] = []

        def fake_search_papers(
            _self: object,
            query: SearchQueryConfig,
            **kwargs: object,
        ) -> SearchResult:
            search_calls.append({"query": query, "kwargs": dict(kwargs)})
            if len(search_calls) == 1:
                return SearchResult(
                    papers=[p1, p2],
                    next_cursor=None,
                    next_page=2,
                    pagination_per_page=50,
                    pagination_mode="page",
                    has_more_results=True,
                    pagination_exhausted_reason=None,
                    total_available=120,
                    backfilled_s2_count=1,
                    backfilled_epmc_count=1,
                    source_api="openalex",
                )
            # Second call (Load More & Append): include a duplicate of p1 + two new papers
            return SearchResult(
                papers=[p1.model_copy(deep=True), p3, p4],
                next_cursor=None,
                next_page=3,
                pagination_per_page=200,
                pagination_mode="page",
                has_more_results=True,
                pagination_exhausted_reason=None,
                total_available=120,
                backfilled_s2_count=2,
                backfilled_epmc_count=1,
                source_api="openalex",
            )

        score_map = {
            "W_APP_1": 9.4,
            "W_APP_2": 8.1,
            "W_APP_3": 8.8,
            "W_APP_4": 7.6,
        }
        screened_batches: list[list[str]] = []

        def fake_invoke_gemini(
            _self: Tier1AbstractExtractor,
            batch: list[PaperRecord],
            _prompt: str,
        ) -> str:
            screened_batches.append([p.paper_id for p in batch])
            items = [
                {
                    "paper_index": idx,
                    "paper_id": p.paper_id,
                    "electrolyte_or_tech_class": "QSE / Gel-Polymer",
                    "relevance_score": score_map[p.paper_id],
                    "headline_claim": f"Scored claim for {p.paper_id}.",
                }
                for idx, p in enumerate(batch)
            ]
            return json.dumps({"items": items})

        with (
            patch("scouting.search.FrontierSearchClient.search_papers", fake_search_papers),
            patch(
                "scouting.extractor.Tier1AbstractExtractor._invoke_gemini_once",
                fake_invoke_gemini,
            ),
            patch("scouting.extractor.RequestPacer.wait", return_value=0.0),
        ):
            at = AppTest.from_file(APP_PATH, default_timeout=25).run()
            assert not at.exception

            # Switch to Custom mode and configure a 50-paper search sorted by citations
            at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
            assert not at.exception
            assert "t1_append_bar" not in [c.proto.id for c in at.main.get("block")]
            assert at.button(key="t1_fetch_btn").proto.type == "primary"
            assert at.button(key="t1_fetch_btn").proto.help == get_text(
                "tab1_btn_search_help", "en"
            )
            cap_text = "\n".join(c.value for c in at.main.caption)
            assert get_text("tab1_search_workflow_hint", "en") in cap_text
            assert get_text("tab1_sweep_resume_hint", "en") in cap_text

            at.text_input(key="t1_keywords").set_value("gel polymer electrolyte").run()
            at.selectbox(key="t1_sort_en").select("citations").run()
            at.selectbox(key="t1_sweep_preset_en").select("50").run()
            at.button(key="t1_fetch_btn").click().run()
            assert not at.exception

            assert len(search_calls) == 1
            assert search_calls[0]["query"].sort == "citations"
            assert search_calls[0]["query"].max_papers == 50
            assert len(at.session_state["lit_entries"]) == 2
            assert at.session_state["lit_checkpoint"].next_page == 2
            assert at.session_state["lit_checkpoint"].pagination_per_page == 50
            assert at.session_state["lit_checkpoint"].has_more_results is True

            # Append-ready search switches Fetch button to secondary and shows Append bar
            assert at.button(key="t1_fetch_btn").proto.type == "secondary"
            append_btn = at.button(key="t1_append_btn")
            assert append_btn.disabled is False
            assert append_btn.label == "Load More & Append (+50)"
            assert append_btn.proto.icon == ":material/playlist_add:"
            assert append_btn.proto.type == "primary"
            bar_md = "\n".join(m.value for m in at.container(key="t1_append_bar").markdown)
            assert "2" in bar_md and "120" in bar_md

            # Step 2: Screen initial batch with mocked Gemini key entered via sidebar
            at.sidebar.text_input(key="sidebar_gemini_key_input").set_value(
                "test-fake-key-for-unit-test"
            ).run()
            at.button(key="t1_start_sweep_btn").click().run()
            assert not at.exception
            assert screened_batches == [["W_APP_1", "W_APP_2"]]
            assert at.session_state["lit_checkpoint"].status == SweepStatus.COMPLETED
            assert at.button(key="t1_start_sweep_btn").disabled is True

            # Shortlist W_APP_1
            at.toggle(key="t1_sl_W_APP_1").set_value(True).run()
            assert not at.exception
            assert at.session_state["lit_shortlist_ids"] == {"W_APP_1"}

            # Change Max Papers to Fetch (50 -> 200) and toggle Backfill OFF -> stays append-compatible
            at.selectbox(key="t1_sweep_preset_en").select("200").run()
            at.checkbox(key="t1_backfill_abstracts").set_value(False).run()
            assert not at.exception
            append_btn_200 = at.button(key="t1_append_btn")
            assert append_btn_200.disabled is False
            assert append_btn_200.label == "Load More & Append (+200)"

            # Click Load More & Append (+200)
            rev_before_append = at.session_state["t1_table_editor_rev"]
            at.button(key="t1_append_btn").click().run()
            assert not at.exception

            assert len(search_calls) == 2
            call2_query = search_calls[1]["query"]
            call2_kwargs = search_calls[1]["kwargs"]
            assert call2_query.max_papers == 200
            assert call2_query.sort == "citations"
            assert call2_kwargs["start_page"] == 2
            assert call2_kwargs["pagination_per_page"] == 50
            assert "cursor" not in call2_kwargs
            assert call2_kwargs["allow_s2_search_fallback"] is False
            assert call2_kwargs["allow_epmc_search_fallback"] is False
            assert set(call2_kwargs["exclude_paper_ids"]) == {"W_APP_1", "W_APP_2"}
            assert set(call2_kwargs["exclude_dois"]) == {p1.doi, p2.doi}
            assert set(call2_kwargs["exclude_titles"]) == {p1.title, p2.title}

            # Verify deduplication, preserved scores & shortlist, updated Radar & sidebar, re-enabled Step 2
            entries_after = at.session_state["lit_entries"]
            assert [e.paper.paper_id for e in entries_after] == [
                "W_APP_1",
                "W_APP_2",
                "W_APP_3",
                "W_APP_4",
            ]
            by_id = {e.paper.paper_id: e for e in entries_after}
            assert by_id["W_APP_1"].extraction is not None
            assert by_id["W_APP_1"].extraction.relevance_score == 9.4
            assert by_id["W_APP_2"].extraction is not None
            assert by_id["W_APP_2"].extraction.relevance_score == 8.1
            assert by_id["W_APP_3"].extraction is None
            assert by_id["W_APP_4"].extraction is None
            assert at.session_state["lit_shortlist_ids"] == {"W_APP_1"}
            assert by_id["W_APP_1"].shortlisted is True
            assert at.session_state["t1_table_editor_rev"] > rev_before_append

            # Backfill counts accumulated across initial fetch (1+1) + append (2+1)
            meta_after = at.session_state["lit_search_meta"]
            assert meta_after["backfilled_s2_count"] == 3
            assert meta_after["backfilled_epmc_count"] == 2
            assert any("Appended 2 new unique paper(s)" in s.value for s in at.main.success)

            # Global Lab Radar & sidebar metrics refreshed immediately to 4 papers / 4 institutions
            assert at.sidebar.metric[0].value == "4"
            assert at.sidebar.metric[1].value == "1"
            inst_chart = at.echarts_chart[0]
            inst_df = inst_chart.datasets[inst_chart.spec["dataset"]["source"]["name"]]
            assert set(inst_df["institution"].tolist()) == {
                "Example Institute Alpha",
                "Example Institute Beta",
                "Example Institute Gamma",
                "Example Institute Delta",
            }

            # Step 2 Start / Resume re-enabled immediately for the 2 newly appended abstracts
            assert at.session_state["lit_checkpoint"].status == SweepStatus.PAUSED
            assert at.button(key="t1_start_sweep_btn").disabled is False

            # Click Step 2 Start / Resume -> screens ONLY W_APP_3 and W_APP_4
            at.button(key="t1_start_sweep_btn").click().run()
            assert not at.exception
            assert screened_batches == [
                ["W_APP_1", "W_APP_2"],
                ["W_APP_3", "W_APP_4"],
            ]
            final_by_id = {e.paper.paper_id: e for e in at.session_state["lit_entries"]}
            assert final_by_id["W_APP_1"].extraction.relevance_score == 9.4
            assert final_by_id["W_APP_2"].extraction.relevance_score == 8.1
            assert final_by_id["W_APP_3"].extraction.relevance_score == 8.8
            assert final_by_id["W_APP_4"].extraction.relevance_score == 7.6
            assert at.session_state["lit_shortlist_ids"] == {"W_APP_1"}
            assert at.session_state["lit_checkpoint"].status == SweepStatus.COMPLETED
            assert at.button(key="t1_start_sweep_btn").disabled is True

    def test_append_bar_mismatch_exhausted_cap_fallback_legacy_and_mid_append_failure(
        self,
    ) -> None:
        p1 = self._make_paper(
            "W_EDGE_1",
            "Sample Edge State Paper One",
            pi="Sample PI One",
            institution="Example Lab One",
            country="US",
        )
        p2 = self._make_paper(
            "W_EDGE_2",
            "Sample Edge State Paper Two",
            pi="Sample PI Two",
            institution="Example Lab Two",
            country="GB",
        )

        # 1. Query mismatch disabling + warning, mid-append failure preservation, and exhausted state
        initial_res = SearchResult(
            papers=[p1],
            next_cursor=None,
            next_page=2,
            pagination_per_page=50,
            pagination_mode="page",
            has_more_results=True,
            total_available=2,
            source_api="openalex",
        )
        failed_append_res = SearchResult(
            papers=[],
            next_cursor=None,
            next_page=2,
            pagination_per_page=50,
            pagination_mode="page",
            has_more_results=True,
            total_available=2,
            source_api="openalex",
            search_failed=True,
            warnings=["OpenAlex search is temporarily unavailable (HTTP 503)."],
        )
        exhausted_append_res = SearchResult(
            papers=[p2],
            next_cursor=None,
            next_page=None,
            pagination_per_page=50,
            pagination_mode="page",
            has_more_results=False,
            pagination_exhausted_reason="exhausted",
            total_available=2,
            source_api="openalex",
        )

        results_queue = iter([initial_res, failed_append_res, exhausted_append_res])
        with patch(
            "scouting.search.FrontierSearchClient.search_papers",
            side_effect=lambda *a, **kw: next(results_queue),
        ):
            at = AppTest.from_file(APP_PATH, default_timeout=25).run()
            at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
            at.text_input(key="t1_keywords").set_value("solid electrolyte").run()
            at.selectbox(key="t1_sweep_preset_en").select("50").run()
            at.button(key="t1_fetch_btn").click().run()
            assert not at.exception
            assert at.button(key="t1_append_btn").disabled is False
            assert at.button(key="t1_fetch_btn").proto.type == "secondary"

            # Shortlist p1 and attach a prior extraction so we can verify preservation on failure
            at.toggle(key="t1_sl_W_EDGE_1").set_value(True).run()
            existing_ext = Tier1AbstractExtraction(
                paper_id="W_EDGE_1",
                electrolyte_or_tech_class="Sulfide SSE",
                relevance_score=9.1,
                extraction_method="gemini",
            )
            at.session_state["lit_checkpoint"].entries[0].extraction = existing_ext
            at.session_state["lit_checkpoint"].processed_paper_ids = ["W_EDGE_1"]
            at.session_state["lit_entries"][0].extraction = existing_ext
            at.run()
            assert not at.exception

            # Change keywords and sort -> Append disabled, Fetch returns to primary, mismatch lists both
            at.text_input(key="t1_keywords").set_value("different topic").run()
            at.selectbox(key="t1_sort_en").select("date").run()
            assert not at.exception
            assert at.button(key="t1_append_btn").disabled is True
            assert at.button(key="t1_fetch_btn").proto.type == "primary"
            mismatch_warns = "\n".join(
                w.value for w in at.container(key="t1_append_bar").warning
            )
            assert get_text("tab1_keywords_label", "en") in mismatch_warns
            assert get_text("tab1_sort_label", "en") in mismatch_warns

            # Revert inputs -> Append re-enables cleanly
            at.text_input(key="t1_keywords").set_value("solid electrolyte").run()
            at.selectbox(key="t1_sort_en").select("relevance").run()
            assert not at.exception
            assert at.button(key="t1_append_btn").disabled is False

            # Mid-append failure (search_failed=True) preserves existing state & surfaces warning
            at.button(key="t1_append_btn").click().run()
            assert not at.exception
            assert [e.paper.paper_id for e in at.session_state["lit_entries"]] == ["W_EDGE_1"]
            assert at.session_state["lit_shortlist_ids"] == {"W_EDGE_1"}
            assert at.session_state["lit_entries"][0].extraction.relevance_score == 9.1
            assert at.session_state["lit_checkpoint"].next_page == 2
            assert at.session_state["lit_checkpoint"].pagination_per_page == 50
            assert at.session_state["lit_checkpoint"].has_more_results is True
            bar_warns = at.container(key="t1_append_bar").warning
            assert any(
                w.proto.title == get_text("tab1_append_failed_title", "en")
                and "HTTP 503" in w.value
                for w in bar_warns
            )

            # Retry append succeeds and exhausts all results
            at.button(key="t1_append_btn").click().run()
            assert not at.exception
            assert [e.paper.paper_id for e in at.session_state["lit_entries"]] == [
                "W_EDGE_1",
                "W_EDGE_2",
            ]
            assert at.button(key="t1_append_btn").disabled is True
            assert at.button(key="t1_fetch_btn").proto.type == "primary"
            bar_infos = "\n".join(i.value for i in at.container(key="t1_append_bar").info)
            assert get_text("tab1_append_exhausted_notice", "en") in bar_infos

        # 2. Keyless 10,000 cap state suggests free OpenAlex API key in sidebar
        cap_res = SearchResult(
            papers=[p1],
            next_cursor=None,
            next_page=None,
            pagination_per_page=200,
            pagination_mode="page",
            has_more_results=False,
            pagination_exhausted_reason="keyless_cap_10000",
            total_available=25000,
            source_api="openalex",
        )
        with patch("scouting.search.FrontierSearchClient.search_papers", return_value=cap_res):
            at_cap = AppTest.from_file(APP_PATH, default_timeout=20).run()
            at_cap.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
            at_cap.text_input(key="t1_keywords").set_value("lithium battery").run()
            at_cap.button(key="t1_fetch_btn").click().run()
            assert not at_cap.exception
            assert at_cap.button(key="t1_append_btn").disabled is True
            cap_warns = "\n".join(
                w.value for w in at_cap.container(key="t1_append_bar").warning
            )
            assert "10,000" in cap_warns
            assert "OpenAlex API key" in cap_warns

        # 3. Fallback engine 100-result limit message (Semantic Scholar & Europe PMC)
        for src_api, src_name in (
            ("semantic_scholar", "Semantic Scholar"),
            ("europe_pmc", "Europe PMC"),
        ):
            fb_res = SearchResult(
                papers=[p1],
                next_cursor=None,
                next_page=None,
                pagination_mode=None,
                has_more_results=False,
                pagination_exhausted_reason="fallback_limit",
                total_available=500,
                source_api=src_api,
            )
            with patch("scouting.search.FrontierSearchClient.search_papers", return_value=fb_res):
                at_fb = AppTest.from_file(APP_PATH, default_timeout=20).run()
                at_fb.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
                at_fb.text_input(key="t1_keywords").set_value("solid electrolyte").run()
                at_fb.button(key="t1_fetch_btn").click().run()
                assert not at_fb.exception
                assert at_fb.button(key="t1_append_btn").disabled is True
                fb_infos = "\n".join(
                    i.value for i in at_fb.container(key="t1_append_bar").info
                )
                assert src_name in fb_infos
                assert "100" in fb_infos

        # 4. Legacy JSON checkpoint lacking pagination state
        legacy_payload = {
            "checkpoint_version": "1.0",
            "query": {
                "keywords": "legacy electrolyte query",
                "journal_filter": [],
                "year_from": 2020,
                "year_to": 2025,
                "max_papers": 50,
                "batch_size": 10,
                "require_abstract": False,
            },
            "status": "paused",
            "next_cursor": None,
            "total_fetched": 1,
            "total_with_abstract": 1,
            "processed_paper_ids": [],
            "llm_requests_used": 0,
            "entries": [
                {
                    "paper": p1.model_dump(mode="json"),
                    "extraction": None,
                    "shortlisted": False,
                }
            ],
        }
        at_leg = AppTest.from_file(APP_PATH, default_timeout=20).run()
        at_leg.file_uploader(key="t1_ckpt_uploader").upload(
            "legacy_ckpt.json",
            json.dumps(legacy_payload).encode("utf-8"),
        ).run()
        at_leg.button(key="t1_ckpt_apply_btn").click().run()
        assert not at_leg.exception
        assert at_leg.button(key="t1_append_btn").disabled is True
        leg_infos = "\n".join(i.value for i in at_leg.container(key="t1_append_bar").info)
        assert get_text("tab1_append_legacy_notice", "en") in leg_infos

    def test_checkpoint_upload_restores_pagination_and_sort_for_cursor_append(self) -> None:
        p1 = self._make_paper(
            "W_CUR_1",
            "Sample Cursor Resume Paper One",
            pi="Sample PI Cursor1",
            institution="Example University Cursor1",
            country="US",
        )
        p2 = self._make_paper(
            "W_CUR_2",
            "Sample Cursor Resume Paper Two",
            pi="Sample PI Cursor2",
            institution="Example University Cursor2",
            country="KR",
        )

        saved_ckpt = init_sweep_checkpoint(
            SearchQueryConfig(
                keywords="argyrodite solid electrolyte",
                journal_filter=["Joule"],
                year_from=2022,
                year_to=2026,
                sort="date",
                require_abstract=True,
            ),
            [p1],
            next_cursor="cursor_token_page2",
            pagination_mode="cursor",
            has_more_results=True,
            source_api="openalex",
            total_available=350,
        )
        saved_ckpt.entries[0].shortlisted = True
        saved_ckpt.entries[0].paper.shortlisted = True
        saved_ckpt.entries[0].extraction = Tier1AbstractExtraction(
            paper_id="W_CUR_1",
            electrolyte_or_tech_class="Sulfide SSE",
            relevance_score=9.3,
            extraction_method="gemini",
        )
        saved_ckpt.processed_paper_ids = ["W_CUR_1"]
        saved_ckpt.status = SweepStatus.COMPLETED
        ckpt_bytes = save_checkpoint_json(saved_ckpt).encode("utf-8")

        captured_append: list[dict[str, object]] = []

        def fake_cursor_append(
            _self: object,
            query: SearchQueryConfig,
            **kwargs: object,
        ) -> SearchResult:
            captured_append.append({"query": query, "kwargs": dict(kwargs)})
            return SearchResult(
                papers=[p2],
                next_cursor=None,
                pagination_mode="cursor",
                has_more_results=False,
                pagination_exhausted_reason="exhausted",
                total_available=350,
                source_api="openalex",
            )

        with patch("scouting.search.FrontierSearchClient.search_papers", fake_cursor_append):
            at = AppTest.from_file(APP_PATH, default_timeout=25).run()
            at.file_uploader(key="t1_ckpt_uploader").upload("cursor_ckpt.json", ckpt_bytes).run()
            at.button(key="t1_ckpt_apply_btn").click().run()
            assert not at.exception

            assert at.session_state["t1_sort"] == "date"
            assert at.selectbox(key="t1_sort_en").value == "date"
            assert at.session_state["lit_search_meta"]["total_available"] == 350
            assert at.button(key="t1_append_btn").disabled is False
            assert at.button(key="t1_fetch_btn").proto.type == "secondary"

            # Append directly from restored cursor checkpoint
            at.button(key="t1_append_btn").click().run()
            assert not at.exception
            assert len(captured_append) == 1
            assert captured_append[0]["kwargs"]["cursor"] == "cursor_token_page2"
            assert "start_page" not in captured_append[0]["kwargs"]
            assert captured_append[0]["kwargs"]["sort"] == "date"
            assert captured_append[0]["kwargs"]["allow_s2_search_fallback"] is False
            assert captured_append[0]["kwargs"]["allow_epmc_search_fallback"] is False
            assert [e.paper.paper_id for e in at.session_state["lit_entries"]] == [
                "W_CUR_1",
                "W_CUR_2",
            ]
            assert at.session_state["lit_shortlist_ids"] == {"W_CUR_1"}
            assert at.session_state["lit_entries"][0].extraction.relevance_score == 9.3
            assert at.button(key="t1_append_btn").disabled is True
            assert at.button(key="t1_start_sweep_btn").disabled is False

    def test_trilingual_append_keys_localization_and_workspace_reset_hygiene(self) -> None:
        # 100% trilingual key and placeholder parity across en, zh, zh-HK
        assert missing_keys() == {}
        assert (
            set(TRANSLATIONS["en"].keys())
            == set(TRANSLATIONS["zh"].keys())
            == set(TRANSLATIONS["zh-HK"].keys())
        )
        new_append_keys = (
            "tab1_search_workflow_hint",
            "tab1_sweep_resume_hint",
            "tab1_btn_search_help",
            "tab1_btn_append",
            "tab1_btn_append_help",
            "tab1_append_spinner",
            "tab1_append_status_with_total",
            "tab1_append_status_loaded_only",
            "tab1_append_field_sep",
            "tab1_append_field_journals",
            "tab1_append_field_years",
            "tab1_append_mismatch_warn",
            "tab1_append_exhausted_notice",
            "tab1_append_keyless_cap_warn",
            "tab1_append_fallback_limit_notice",
            "tab1_append_legacy_notice",
            "tab1_append_success",
            "tab1_append_no_new",
            "tab1_append_failed_title",
            "tab1_append_failed_body",
            "tab1_append_error",
            "tab1_append_invalid_state_warn",
        )
        for key in new_append_keys:
            for lang_code in SUPPORTED_LANGUAGES:
                val = TRANSLATIONS[lang_code][key]
                assert isinstance(val, str) and val.strip()
                for forbidden in ("tier 1", "tier 2", "phase a", "phase b", "auto-sweep"):
                    assert forbidden not in val.lower(), f"{lang_code}.{key}"

        # Live trilingual switch renders localized Append bar & resets flash + t1_sort cleanly
        p1 = self._make_paper(
            "W_I18N_1",
            "Sample Multilingual Append Study",
            pi="Sample PI",
            institution="Example University",
            country="US",
        )
        mock_res = SearchResult(
            papers=[p1],
            next_page=2,
            pagination_per_page=50,
            pagination_mode="page",
            has_more_results=True,
            total_available=80,
            source_api="openalex",
        )
        with patch("scouting.search.FrontierSearchClient.search_papers", return_value=mock_res):
            at = AppTest.from_file(APP_PATH, default_timeout=25).run()
            at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
            at.text_input(key="t1_keywords").set_value("gel polymer").run()
            at.selectbox(key="t1_sort_en").select("citations").run()
            at.selectbox(key="t1_sweep_preset_en").select("50").run()
            at.button(key="t1_fetch_btn").click().run()
            assert not at.exception

            for lang_code in ("en", "zh", "zh-HK"):
                if at.session_state["lang"] != lang_code:
                    at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value(
                        lang_code
                    ).run()
                    assert not at.exception
                assert at.button(key="t1_append_btn").label == get_text(
                    "tab1_btn_append", lang_code, count=50
                )
                assert at.button(key="t1_fetch_btn").proto.help == get_text(
                    "tab1_btn_search_help", lang_code
                )

            # Seed stale append/search flash keys + non-default t1_sort, then reset custom workspace
            at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("en").run()
            at.session_state[APPEND_FLASH_KEY] = ("success", "stale append flash")
            at.session_state[SEARCH_FLASH_KEY] = ("success", "stale search flash")
            at.sidebar.button(key="sidebar_reset_custom_btn").click().run()
            assert not at.exception
            assert APPEND_FLASH_KEY not in at.session_state
            assert SEARCH_FLASH_KEY not in at.session_state
            assert at.session_state["t1_sort"] == "relevance"
            assert at.selectbox(key="t1_sort_en").value == "relevance"

            # Set non-default t1_sort + flash, then switch to Demo QSE -> both reset cleanly
            at.selectbox(key="t1_sort_en").select("date").run()
            at.session_state[APPEND_FLASH_KEY] = ("info", "stale append flash 2")
            at.sidebar.selectbox(key="sidebar_workspace_mode_en").select(DEMO_QSE_ID).run()
            assert not at.exception
            assert APPEND_FLASH_KEY not in at.session_state
            assert at.session_state["t1_sort"] == "relevance"
            assert at.selectbox(key="t1_sort_en").value == "relevance"


