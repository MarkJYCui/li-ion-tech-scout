"""
Unit tests, real-export (`openpyxl` + OpenXML `.docx` + `.html`) integration tests,
and headless `AppTest` UI verification for `ui/tab_brief.py` and its `app.py`
integration (Task T11b).
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import openpyxl
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

import app as app_module
from export_engine import export_scouting_brief_bundle
from localization import TRANSLATIONS, get_text, missing_keys
from models import (
    CellFormat,
    Claim1ReviewCard,
    TechTrack,
    ValidationGate,
)
from samples.demo_loader import DEMO_QSE_ID, DEMO_SSB_ID, load_demo_bundle
from scouting.domain_config import get_default_benchmark_profile
from ui import tab_brief
from ui.tab_brief import (
    SIMULATOR_SCALAR_KEYS,
    build_export_manifest_dataframe,
    build_scenario_chart_alt,
    build_scenario_echarts_option,
    build_standalone_simulation_report,
    classify_recommendation_tier,
    collect_shortlisted_entries,
    compute_brief_portfolio_kpis,
    compute_upstream_fingerprint,
    count_linked_gates,
    editor_dataframe_to_roadmap,
    format_decision_badge,
    format_fit_level_badge,
    format_gate_duration,
    resolve_effective_patent_summary,
    roadmap_to_editor_dataframe,
)
from ui.widgets import TABLE_DOUBLE_CLICK_HINT_EN
from validation.scenario_planner import build_scouting_brief_payload

APP_PATH = str(Path(__file__).resolve().parent.parent / "app.py")


# =============================================================================
# 1. Import Smoke, Localization Parity, Badges & Pure Helpers
# =============================================================================


class TestTab4SmokeAndPureHelpers:
    def test_imports_and_bilingual_parity(self) -> None:
        assert callable(tab_brief.render_brief_tab)
        assert callable(tab_brief.reset_tab4_state)
        assert callable(app_module.main)
        assert missing_keys() == {}

    def test_badges_and_decision_tiers_never_color_only(self) -> None:
        proceed_samples = (
            "Proceed to Pilot / JDP Evaluation — Practical Benchmarks Met",
            "推进至中试 / JDP 评估 — 实用化基准已达标",
            "推進至中試 / JDP 評估 — 實用化基準已達標",
            "建议推进至中试 / 联合开发（JDP）评估",
            "建議推進至中試 / 聯合開發（JDP）評估",
        )
        hold_samples = (
            "Hold — High Lab-to-Commercial Gap & IP Risk; Execute Stage 1 Gate First",
            "暂缓 — 实验室与产业差距大且知识产权风险高；须先执行第 1 阶段关卡",
            "暫緩 — 實驗室與產業差距大且知識產權風險高；須先執行第 1 階段關卡",
        )
        conditional_samples = (
            "Conditional Go — Validate Flagged Practical Gaps Before Pouch Scale-Up",
            "有条件推进 — 在软包放大前验证已标记的实用化差距",
            "有條件推進 — 在軟包放大前驗證已標記的實用化差距",
            "有条件推进 — 开展第 1 阶段扣式电池基线测试与全文审计",
            "有條件推進 — 開展第 1 階段鈕扣電池基線測試與全文審計",
        )

        for rec in proceed_samples:
            assert classify_recommendation_tier(rec) == "proceed"
        for rec in hold_samples:
            assert classify_recommendation_tier(rec) == "hold"
        for rec in conditional_samples:
            assert classify_recommendation_tier(rec) == "conditional"

        for lang in ("en", "zh", "zh-HK"):
            for level in ("strong", "moderate", "weak", "not_recommended"):
                badge = format_fit_level_badge(level, lang)
                assert "-badge[" in badge
                assert ":material/" in badge
            for rec in proceed_samples:
                dbadge = format_decision_badge(rec, lang)
                assert dbadge.startswith(":green-badge[:material/check_circle:")
            for rec in hold_samples:
                dbadge = format_decision_badge(rec, lang)
                assert dbadge.startswith(":red-badge[:material/cancel:")
            for rec in conditional_samples:
                dbadge = format_decision_badge(rec, lang)
                assert dbadge.startswith(":orange-badge[:material/flag:")

    def test_collect_shortlist_and_merge_standalone_claim1(self) -> None:
        bundle = load_demo_bundle(DEMO_QSE_ID, lang="en")
        all_entries = bundle.literature_entries
        shortlist_ids = {all_entries[0].paper.paper_id}
        # Entries with shortlisted=True in the demo bundle plus explicit shortlist_ids
        selected = collect_shortlisted_entries(all_entries, shortlist_ids)
        assert len(selected) >= 1
        assert all_entries[0].paper.paper_id in {e.paper.paper_id for e in selected}

        # Standalone Claim 1 card when no patent CSV was uploaded
        standalone_card = Claim1ReviewCard(
            patent_number="US20250999888A1",
            assignee="Custom Battery Co",
            raw_claim_text="1. A quasi-solid lithium battery with 15 wt% fluorinated gel.",
            risk_level="high",
            unverified_performance_claims=["1,000 cycles at -30 °C"],
        )
        synthesized = resolve_effective_patent_summary(None, [standalone_card])
        assert synthesized is not None
        assert synthesized.unique_family_count == 0
        assert len(synthesized.claim_reviews) == 1
        assert synthesized.claim_reviews[0].patent_number == "US20250999888A1"

        # Canonical claim1_reviews replaces stale cards on patent_summary (U-06)
        replaced = resolve_effective_patent_summary(bundle.patent_summary, [standalone_card])
        assert replaced is not None
        assert len(replaced.claim_reviews) == 1
        assert replaced.claim_reviews[0].patent_number == "US20250999888A1"

        # Clearing claim1_reviews=[] never resurrects stale cards from patent_summary (U-06)
        cleared = resolve_effective_patent_summary(bundle.patent_summary, [])
        assert cleared is not None
        assert cleared.claim_reviews == []

        # Omitting claim1_reviews (None) preserves patent_summary.claim_reviews
        preserved = resolve_effective_patent_summary(bundle.patent_summary, None)
        assert preserved is not None
        assert len(preserved.claim_reviews) == len(bundle.patent_summary.claim_reviews)

        # Lazy crossover recomputation clears stale crossovers when Tab 1 papers are empty (U-06)
        assert len(bundle.patent_summary.paper_patent_crossovers) >= 1
        no_xo = resolve_effective_patent_summary(
            bundle.patent_summary,
            bundle.patent_summary.claim_reviews,
            crossover_papers=[],
            recompute_crossovers=True,
        )
        assert no_xo is not None
        assert no_xo.paper_patent_crossovers == []

    def test_u13_u14_u15_pure_helpers_and_localization_cleanup(self) -> None:
        # U-14: pruned priority scenario localization keys from EN, ZH, and ZH-HK
        for lang in ("en", "zh", "zh-HK"):
            assert "tab4_scenario_priority_label" not in TRANSLATIONS[lang]
            assert "tab4_scenario_priority_auto" not in TRANSLATIONS[lang]
        assert missing_keys() == {}

        # U-13: localized data_editor default placeholders in ZH and ZH-HK (no English/Simplified leakage)
        partial_df = pd.DataFrame(
            [
                {
                    "stage_number": 1,
                    "gate_id": "",
                    "test_objective": "补充界面阻抗测试",
                    "target_metric": "",
                    "go_criterion": "",
                    "no_go_trigger": "",
                    "linked_gap_or_omission": "自定义安全补测",
                    "estimated_duration_weeks": 3,
                }
            ]
        )
        zh_rm = editor_dataframe_to_roadmap(
            partial_df,
            technology_name="",
            track=TechTrack.QSE_LMB,
            overall_recommendation="",
            lang="zh",
        )
        gate = zh_rm.stage_1_gates[0]
        assert gate.target_metric == get_text("tab4_gate_default_metric", "zh")
        assert gate.go_criterion == get_text("tab4_gate_default_go", "zh")
        assert gate.no_go_trigger == get_text("tab4_gate_default_nogo", "zh")
        assert "Define" not in gate.go_criterion
        assert "Conditional Go" not in zh_rm.overall_recommendation
        assert zh_rm.overall_recommendation == get_text("tab4_default_recommendation", "zh")
        assert zh_rm.technology_name == tab_brief.DEFAULT_TRACK_TOPICS[TechTrack.QSE_LMB]["zh"]

        hk_rm = editor_dataframe_to_roadmap(
            partial_df,
            technology_name="",
            track=TechTrack.SSB,
            overall_recommendation="",
            lang="zh-HK",
        )
        hk_gate = hk_rm.stage_1_gates[0]
        assert hk_gate.target_metric == get_text("tab4_gate_default_metric", "zh-HK")
        assert hk_gate.go_criterion == get_text("tab4_gate_default_go", "zh-HK")
        assert hk_gate.no_go_trigger == get_text("tab4_gate_default_nogo", "zh-HK")
        assert hk_rm.overall_recommendation == get_text("tab4_default_recommendation", "zh-HK")
        assert hk_rm.technology_name == "硫化物與鹵化物全固態電池（低壓界面）"

        # Default track topics & brief titles across all 3 languages
        assert tab_brief.DEFAULT_TRACK_TOPICS[TechTrack.SSB]["zh"] == "硫化物与卤化物全固态电池（低压界面）"
        assert tab_brief.DEFAULT_TRACK_TOPICS[TechTrack.QSE_LMB]["zh-HK"] == "準固態 / 原位凝膠聚合物電解質鋰金屬電池"
        assert tab_brief.DEFAULT_TRACK_TOPICS[TechTrack.CONVENTIONAL_LI]["zh-HK"] == "高倍率長壽命常規液態鋰離子電池"
        assert tab_brief._default_brief_title("Demo", "en") == "Li-Scout Executive Tech & Patent Scouting Brief — Demo"
        assert tab_brief._default_brief_title("演示", "zh") == "Li-Scout 技术与专利前沿评估简报 — 演示"
        assert tab_brief._default_brief_title("示範", "zh-HK") == "Li-Scout 技術與專利前沿評估簡報 — 示範"

        # U-13: language-agnostic linked gate counting & localized duration suffix
        gates = [
            ValidationGate(
                gate_id="G1.1",
                stage_number=1,
                stage_name="S1",
                test_objective="Test A",
                target_metric="Metric A",
                go_criterion="Go A",
                no_go_trigger="NoGo A",
                linked_gap_or_omission="自定义安全补测",
                estimated_duration_weeks=3,
            ),
            ValidationGate(
                gate_id="G1.2",
                stage_number=1,
                stage_name="S1",
                test_objective="Test B",
                target_metric="Metric B",
                go_criterion="Go B",
                no_go_trigger="NoGo B",
                linked_gap_or_omission="—",
                estimated_duration_weeks=None,
            ),
            ValidationGate(
                gate_id="G1.3",
                stage_number=1,
                stage_name="S1",
                test_objective="Test C",
                target_metric="Metric C",
                go_criterion="Go C",
                no_go_trigger="NoGo C",
                linked_gap_or_omission=None,
                estimated_duration_weeks=4,
            ),
        ]
        assert count_linked_gates(gates) == 1
        assert format_gate_duration(3, "en") == "3w"
        assert format_gate_duration(3, "zh") == "3 周"
        assert format_gate_duration(3, "zh-HK") == "3 週"
        assert format_gate_duration(None, "zh") == "—"
        assert format_gate_duration(None, "zh-HK") == "—"

        # U-15: takeaway-oriented dynamic chart alt without chart-type prefixes
        bundle = load_demo_bundle(DEMO_QSE_ID, lang="en")
        alt_en = build_scenario_chart_alt(bundle.scenario_matches, lang="en")
        assert not alt_en.lower().startswith(("horizontal bar", "bar chart", "chart of"))
        assert bundle.scenario_matches[0].scenario_label in alt_en
        assert f"{bundle.scenario_matches[0].fit_score:.1f}/100" in alt_en

        bundle_zh = load_demo_bundle(DEMO_QSE_ID, lang="zh")
        alt_zh = build_scenario_chart_alt(bundle_zh.scenario_matches, lang="zh")
        assert bundle_zh.scenario_matches[0].scenario_label in alt_zh
        assert f"{bundle_zh.scenario_matches[0].fit_score:.1f}/100" in alt_zh

        bundle_hk = load_demo_bundle(DEMO_QSE_ID, lang="zh-HK")
        alt_hk = build_scenario_chart_alt(bundle_hk.scenario_matches, lang="zh-HK")
        assert bundle_hk.scenario_matches[0].scenario_label in alt_hk
        assert f"{bundle_hk.scenario_matches[0].fit_score:.1f}/100" in alt_hk

    @pytest.mark.parametrize(
        "track",
        [TechTrack.QSE_LMB, TechTrack.SSB, TechTrack.CONVENTIONAL_LI],
    )
    def test_standalone_simulation_report_across_tracks(self, track: TechTrack) -> None:
        profile = get_default_benchmark_profile(track)
        report = build_standalone_simulation_report(
            track=track,
            benchmark_profile=profile,
            technology_topic="Simulated practical cell target",
            areal_loading_mAh_cm2=4.2,
            np_ratio=2.0,
            li_foil_thickness_um=40.0,
            ec_ratio_g_Ah=2.6,
            liquid_plasticizer_wt_pct=15.0,
            stack_pressure_MPa=1.5,
            separator_thickness_um=30.0,
            operating_temp_C=25.0,
            cold_test_temp_C=-30.0,
            cell_format=CellFormat.MULTI_LAYER_POUCH,
            cycle_life_count=800,
            coulombic_efficiency_pct=99.7,
            ionic_conductivity_mS_cm=1.5,
            lang="en",
        )
        assert report.track == track
        assert report.overall_readiness_score >= 85.0
        assert report.lab_gap_count == 0


# =============================================================================
# 2. ECharts, Editable Roadmap Round-Trip & Real OpenXML/openpyxl Verification
# =============================================================================


class TestTab4ChartsRoadmapAndExports:
    @pytest.mark.parametrize("bundle_id", [DEMO_QSE_ID, DEMO_SSB_ID])
    @pytest.mark.parametrize("lang", ["en", "zh", "zh-HK"])
    def test_echarts_kpis_manifest_and_roadmap_roundtrip(
        self, bundle_id: str, lang: str
    ) -> None:
        bundle = load_demo_bundle(bundle_id, lang=lang)
        option, df = build_scenario_echarts_option(bundle.scenario_matches, lang=lang)
        assert isinstance(df, pd.DataFrame)
        assert len(df) == 4
        assert list(df.columns) == ["scenario", "score", "fit_level"]
        assert option["dataset"]["source"] is df
        assert option["series"][0]["type"] == "bar"

        kpis = compute_brief_portfolio_kpis(
            shortlisted_papers=bundle.shortlisted_entries,
            reality_audits=bundle.reality_audits,
            patent_summary=bundle.patent_summary,
            scenario_matches=bundle.scenario_matches,
            validation_roadmap=bundle.validation_roadmap,
        )
        assert kpis.paper_count == len(bundle.shortlisted_entries)
        assert kpis.audit_count == len(bundle.reality_audits)
        assert kpis.unique_families == bundle.patent_summary.unique_family_count
        assert kpis.gate_count >= 3
        assert kpis.total_weeks > 0

        # Upstream fingerprint hashes analytical upstream state only (U-04: no technology_topic)
        fp_full = compute_upstream_fingerprint(
            track=bundle.meta.track,
            shortlisted_papers=bundle.shortlisted_entries,
            reality_audits=bundle.reality_audits,
            patent_summary=bundle.patent_summary,
        )
        fp_no_audit = compute_upstream_fingerprint(
            track=bundle.meta.track,
            shortlisted_papers=bundle.shortlisted_entries,
            reality_audits=[],
            patent_summary=bundle.patent_summary,
        )
        assert fp_full != fp_no_audit

        # Roadmap DataFrame round-trip with user edits, a new custom gate, and a blank row
        editor_df = roadmap_to_editor_dataframe(bundle.validation_roadmap)
        orig_count = len(editor_df)
        editor_df.loc[0, "go_criterion"] = "Custom user Go target >= 95% retention"
        custom_row = pd.DataFrame(
            [
                {
                    "stage_number": 2,
                    "gate_id": "",
                    "test_objective": "Custom pouch nail-penetration pre-screen",
                    "target_metric": "Peak surface temperature (°C)",
                    "go_criterion": "No fire, peak temp < 90 °C",
                    "no_go_trigger": "Thermal runaway or venting flame",
                    "linked_gap_or_omission": "Manual Safety Addition",
                    "estimated_duration_weeks": 5,
                },
                {
                    "stage_number": None,
                    "gate_id": "",
                    "test_objective": "",
                    "target_metric": "",
                    "go_criterion": "",
                    "no_go_trigger": "",
                    "linked_gap_or_omission": "",
                    "estimated_duration_weeks": None,
                },
            ]
        )
        combined_df = pd.concat([editor_df, custom_row], ignore_index=True)
        rebuilt = editor_dataframe_to_roadmap(
            combined_df,
            technology_name=bundle.meta.get_topic(lang),
            track=bundle.meta.track,
            overall_recommendation="Conditional Go — Custom User Review",
            lang=lang,
        )
        assert len(rebuilt.all_gates()) == orig_count + 1
        assert rebuilt.all_gates()[0].go_criterion == "Custom user Go target >= 95% retention"
        assert any(
            g.test_objective == "Custom pouch nail-penetration pre-screen" and g.gate_id.startswith("G2.")
            for g in rebuilt.stage_2_gates
        )

        # Verify edited roadmap flows straight into .docx, openpyxl-validated .xlsx, and .html
        payload = build_scouting_brief_payload(
            technology_topic=bundle.meta.get_topic(lang),
            track=bundle.meta.track,
            shortlisted_papers=bundle.shortlisted_entries,
            reality_audits=bundle.reality_audits,
            patent_summary=bundle.patent_summary,
            scenario_matches=bundle.scenario_matches,
            validation_roadmap=rebuilt,
            language=lang,
        )
        manifest_df = build_export_manifest_dataframe(payload, lang=lang)
        assert len(manifest_df) == 6

        exported = export_scouting_brief_bundle(payload)
        # 1. Verify .docx ZIP & custom gate presence
        with zipfile.ZipFile(io.BytesIO(exported["docx"])) as zf:
            doc_xml = zf.read("word/document.xml").decode("utf-8")
            assert "Custom pouch nail-penetration pre-screen" in doc_xml
            assert "Conditional Go — Custom User Review" in doc_xml

        # 2. Verify .xlsx round-trip with real unmocked openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(exported["xlsx"]))
        roadmap_sheet_name = (
            "6_驗證路線圖"
            if lang == "zh-HK"
            else ("6_验证路线图" if lang == "zh" else "6_Validation_Roadmap")
        )
        assert roadmap_sheet_name in wb.sheetnames
        rm_sheet = wb[roadmap_sheet_name]
        sheet_text = "\n".join(
            str(cell or "") for row in rm_sheet.iter_rows(values_only=True) for cell in row
        )
        assert "Custom pouch nail-penetration pre-screen" in sheet_text
        assert "Custom user Go target >= 95% retention" in sheet_text

        # 3. Verify offline .html
        assert "Custom pouch nail-penetration pre-screen" in exported["html"]
        assert "<!DOCTYPE html>" in exported["html"]


# =============================================================================
# 3. Headless Streamlit AppTest UI Verification for Tab 4
# =============================================================================


def _tab4_harness_script(
    lang: str,
    track_value: str,
    load_demo: bool,
) -> None:
    import streamlit as st

    from models import TechTrack
    from samples.demo_loader import DEMO_QSE_ID, DEMO_SSB_ID, load_demo_bundle
    from scouting.domain_config import get_default_benchmark_profile
    from ui.tab_brief import render_brief_tab

    st.session_state.setdefault("lang", lang)
    track = TechTrack.coerce(track_value)
    profile = get_default_benchmark_profile(track)

    if load_demo and not st.session_state.get("_t4_harness_seeded"):
        bid = DEMO_SSB_ID if track == TechTrack.SSB else DEMO_QSE_ID
        bundle = load_demo_bundle(bid, lang=st.session_state["lang"])
        st.session_state["lit_entries"] = list(bundle.literature_entries)
        st.session_state["lit_shortlist_ids"] = {
            e.paper.paper_id
            for e in bundle.literature_entries
            if e.shortlisted or e.paper.shortlisted
        }
        st.session_state["reality_audits"] = list(bundle.reality_audits)
        st.session_state["patent_records"] = list(bundle.patent_records)
        st.session_state["patent_summary"] = bundle.patent_summary
        st.session_state["claim1_reviews"] = [s.review_card for s in bundle.claim1_samples]
        st.session_state["demo_loaded_id"] = bid
        st.session_state["_t4_harness_seeded"] = True

    render_brief_tab(
        lang=st.session_state["lang"],
        active_track=track,
        benchmark_profile=profile,
    )


class TestTab4AppTestUI:
    def test_standalone_mode_simulator_and_demo_loader(self) -> None:
        # Start 100% standalone with zero Tabs 1–3 upstream data
        at = AppTest.from_function(
            _tab4_harness_script,
            args=("en", TechTrack.QSE_LMB.value, False),
        ).run(timeout=15)
        assert not at.exception
        assert at.session_state["brief_payload"] is not None
        assert len(at.session_state["brief_payload"].scenario_matches) == 4
        assert len(at.echarts_chart) == 1
        assert len(at.data_editor) == 1

        # Customize topic & activate the standalone What-If Practical-Cell Simulator
        at.text_input(key="t4_topic").set_value(
            "Fluorinated non-flammable in-situ gel polymer electrolyte (-30 C)"
        )
        at.toggle(key="t4_use_standalone_sim").set_value(True).run(timeout=15)
        assert not at.exception

        payload_sim = at.session_state["brief_payload"]
        assert len(payload_sim.reality_audits) == 1
        assert payload_sim.reality_audits[0].audit_id == "standalone_what_if_sim"
        assert payload_sim.metadata["standalone_simulation_active"] is True

        # Click Load Demo SSB Bundle inside Tab 4 and verify full cross-tab hydration
        at.button(key="t4_load_demo_ssb_btn").click().run(timeout=15)
        assert not at.exception
        assert at.session_state["demo_loaded_id"] == DEMO_SSB_ID
        assert len(at.session_state["reality_audits"]) >= 3
        assert at.session_state["patent_summary"] is not None
        assert at.session_state["patent_summary"].unique_family_count >= 10

    def test_cross_tab_demo_roadmap_edit_recompute_and_language_switch(self) -> None:
        at = AppTest.from_function(
            _tab4_harness_script,
            args=("en", TechTrack.QSE_LMB.value, True),
        ).run(timeout=15)
        assert not at.exception
        payload = at.session_state["brief_payload"]
        assert payload is not None
        assert len(payload.shortlisted_papers) >= 1
        assert len(payload.reality_audits) >= 3
        assert payload.patent_summary is not None
        assert len(payload.validation_roadmap.all_gates()) >= 4

        # Simulate editing a gate cell and adding a new row via the keyed data_editor state
        orig_gate_count = len(payload.validation_roadmap.all_gates())
        editor_rev = at.session_state["t4_roadmap_editor_rev"]
        editor_key = f"t4_roadmap_editor_{editor_rev}"
        at.session_state[editor_key] = {
            "edited_rows": {0: {"go_criterion": "Edited Go Criterion >= 92%"}},
            "added_rows": [
                {
                    "stage_number": 3,
                    "gate_id": "G3.9",
                    "test_objective": "Pilot dry-room pouch assembly run",
                    "target_metric": "Yield (%)",
                    "go_criterion": ">= 95% pilot yield",
                    "no_go_trigger": "< 80% yield",
                    "linked_gap_or_omission": "Pilot Scale Check",
                    "estimated_duration_weeks": 6,
                }
            ],
            "deleted_rows": [],
        }
        at.run(timeout=15)
        assert not at.exception
        updated_payload = at.session_state["brief_payload"]
        updated_gates = updated_payload.validation_roadmap.all_gates()
        assert len(updated_gates) == orig_gate_count + 1
        assert any(g.go_criterion == "Edited Go Criterion >= 92%" for g in updated_gates)
        assert any(g.gate_id == "G3.9" for g in updated_gates)

        # Verify Stage 1–3 summary cards visibly render edited Go Criterion & new gate live
        all_captions = "\n".join(c.value for c in at.caption)
        all_markdowns = "\n".join(m.value for m in at.markdown)
        assert "Edited Go Criterion >= 92%" in all_captions
        assert ">= 95% pilot yield" in all_captions
        assert "G3.9" in all_markdowns
        assert "Live edits active" in all_markdowns
        # Verify Top KPI card #4 puts score/100 as primary value and scenario + gates in delta (U-15)
        assert "/100" in at.metric[3].value
        top_label = updated_payload.scenario_matches[0].scenario_label
        assert top_label in at.metric[3].delta
        assert f"{orig_gate_count + 1} gates" in at.metric[3].delta

        # U-18: clicking Auto-recompute bumps revision and pops superseded editor key
        old_editor_key = editor_key
        at.button(key="t4_recompute_roadmap_btn").click().run(timeout=15)
        assert not at.exception
        assert old_editor_key not in at.session_state
        reset_gates = at.session_state["brief_payload"].validation_roadmap.all_gates()
        assert not any(g.gate_id == "G3.9" for g in reset_gates)

        # Select a specific scenario focus and stage filter, then switch to 简体中文
        at.segmented_control(key="t4_stage_filter_en").set_value("2").run(timeout=15)
        assert not at.exception
        at.session_state["lang"] = "zh"
        at.run(timeout=15)
        assert not at.exception
        assert "可行性矩阵、场景匹配与决策简报" in at.subheader[0].value
        assert at.segmented_control(key="t4_stage_filter_zh").value == "2"
        assert at.session_state["brief_payload"].language == "zh"

        # Verify ZH stage cards use localized duration suffix (周) and non-zero linked count (U-13)
        zh_captions = "\n".join(c.value for c in at.caption)
        zh_markdowns = "\n".join(m.value for m in at.markdown)
        assert "项关联标签页 2/3 标记" in zh_captions
        assert "0 项关联标签页 2/3 标记" not in zh_captions
        assert "周):" in zh_markdowns
        assert "w):" not in zh_markdowns

        # Switch to 繁體中文（香港）(zh-HK) and verify clean Traditional Chinese rendering
        at.session_state["lang"] = "zh-HK"
        at.run(timeout=15)
        assert not at.exception
        assert "可行性矩陣、場景匹配與決策簡報" in at.subheader[0].value
        assert at.segmented_control(key="t4_stage_filter_zh-HK").value == "2"
        hk_payload = at.session_state["brief_payload"]
        assert hk_payload.language == "zh-HK"
        assert "技術與專利前沿評估簡報" in hk_payload.brief_title
        hk_captions = "\n".join(c.value for c in at.caption)
        hk_markdowns = "\n".join(m.value for m in at.markdown)
        assert "項關聯分頁 2/3 標記" in hk_captions
        assert "0 項關聯分頁 2/3 標記" not in hk_captions
        assert "标签页" not in hk_captions
        assert "週):" in hk_markdowns
        assert "周):" not in hk_markdowns
        assert "w):" not in hk_markdowns

        # U-14: removed priority scenario selector & metadata key
        assert "priority_scenario" not in at.session_state["brief_payload"].metadata
        assert "t4_priority_scenario" not in at.session_state

    def test_what_if_simulator_auto_activates_and_changes_scores_in_demo_mode(self) -> None:
        at = AppTest.from_function(
            _tab4_harness_script,
            args=("en", TechTrack.QSE_LMB.value, True),
        ).run(timeout=15)
        assert not at.exception
        assert at.session_state["t4_use_standalone_sim"] is False
        baseline_scores = {
            s.scenario.value: s.fit_score
            for s in at.session_state["brief_payload"].scenario_matches
        }

        # Edit simulator parameters directly without manually clicking the toggle first
        at.number_input(key="t4_sim_areal_loading").set_value(1.0)
        at.number_input(key="t4_sim_plasticizer").set_value(55.0)
        at.selectbox(key="t4_sim_cell_format_en").select(CellFormat.COIN_FULL_CELL).run(timeout=15)
        assert not at.exception

        # Simulator auto-activates in 'replace' mode and immediately drops scenario scores
        assert at.session_state["t4_use_standalone_sim"] is True
        assert at.session_state["t4_sim_mode"] == "replace"
        sim_payload = at.session_state["brief_payload"]
        assert len(sim_payload.reality_audits) == 1
        assert sim_payload.reality_audits[0].audit_id == "standalone_what_if_sim"
        sim_scores = {s.scenario.value: s.fit_score for s in sim_payload.scenario_matches}
        assert sim_scores["high_safety_semi_solid"] < baseline_scores["high_safety_semi_solid"] - 20.0
        assert sim_scores["high_energy_ev_evtol"] < baseline_scores["high_energy_ev_evtol"] - 20.0

    def test_app_shell_boots_cleanly_with_tab4_wired(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=15).run()
        assert not at.exception
        assert at.session_state["brief_payload"] is not None
        assert len(at.session_state["brief_payload"].scenario_matches) == 4

    def test_u01_full_sidebar_demo_bundle_buttons_in_demo_and_custom_modes(self) -> None:
        """Reproduce U-01 with full `app._render_sidebar()` instantiated in Demo & Custom modes."""
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        assert not at.exception

        # Open Tab 4 while starting in Demo QSE mode
        at.session_state["active_tab_idx"] = 3
        at.session_state["main_tabs_en"] = get_text("tab_4_brief", "en")
        at.run(timeout=20)
        assert not at.exception
        assert at.session_state["workspace_mode"] == DEMO_QSE_ID
        assert at.session_state["t4_sim_cold_enable"] is True

        # Click "Load Demo SSB Bundle" from Tab 4 while in Demo QSE mode (previously crashed)
        at.button(key="t4_load_demo_ssb_btn").click().run(timeout=20)
        assert not at.exception
        assert at.session_state["workspace_mode"] == DEMO_SSB_ID
        assert at.session_state["sidebar_workspace_mode_en"] == DEMO_SSB_ID
        assert at.session_state["demo_loaded_id"] == DEMO_SSB_ID
        assert at.session_state["active_track"] == TechTrack.SSB.value
        assert at.session_state["sidebar_active_track_en"] == TechTrack.SSB
        assert at.session_state["t4_sim_cold_enable"] is False
        # Extra rerun verifies sidebar does NOT revert workspace mode back to QSE
        at.run(timeout=20)
        assert not at.exception
        assert at.session_state["workspace_mode"] == DEMO_SSB_ID
        assert at.session_state["demo_loaded_id"] == DEMO_SSB_ID

        # Switch sidebar to Custom Mode, then click "Load Demo QSE Bundle" from Tab 4
        at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run(timeout=20)
        assert not at.exception
        assert at.session_state["workspace_mode"] == "custom"
        assert at.session_state["demo_loaded_id"] is None

        at.button(key="t4_load_demo_qse_btn").click().run(timeout=20)
        assert not at.exception
        assert at.session_state["workspace_mode"] == DEMO_QSE_ID
        assert at.session_state["sidebar_workspace_mode_en"] == DEMO_QSE_ID
        assert at.session_state["demo_loaded_id"] == DEMO_QSE_ID
        assert at.session_state["active_track"] == TechTrack.QSE_LMB.value
        assert at.session_state["sidebar_active_track_en"] == TechTrack.QSE_LMB
        assert at.session_state["t4_sim_cold_enable"] is True
        assert len(at.session_state["reality_audits"]) >= 3

        # Switch back to Custom Mode and click "Load Demo SSB Bundle" from Tab 4
        at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run(timeout=20)
        assert not at.exception
        at.button(key="t4_load_demo_ssb_btn").click().run(timeout=20)
        assert not at.exception
        assert at.session_state["workspace_mode"] == DEMO_SSB_ID
        assert at.session_state["demo_loaded_id"] == DEMO_SSB_ID
        assert at.session_state["active_track"] == TechTrack.SSB.value

    def test_u02_tab4_state_and_roadmap_edits_survive_tab_switches(self) -> None:
        """Verify U-02: switching Tab 4 -> Tab 1 -> Tab 4 preserves all inputs & roadmap edits."""
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        assert not at.exception

        # Navigate to Tab 4
        at.session_state["active_tab_idx"] = 3
        at.session_state["main_tabs_en"] = get_text("tab_4_brief", "en")
        at.run(timeout=20)
        assert not at.exception

        # Customize Tab 4 inputs, simulator parameters, checkboxes, and roadmap gates
        at.text_input(key="t4_topic").set_value("Custom Solid-Polymer Electrolyte Target")
        at.text_input(key="t4_brief_title").set_value("Custom Q4 Board Scouting Brief")
        at.text_input(key="t4_overall_recommendation").set_value("Proceed — Custom Board Go")
        at.text_area(key="t4_exec_summary").set_value("Custom executive summary narrative.")
        at.checkbox(key="t4_include_tab1").set_value(False)
        at.number_input(key="t4_sim_areal_loading").set_value(5.75)
        at.number_input(key="t4_sim_cycles").set_value(1250)
        at.run(timeout=20)
        assert not at.exception

        editor_rev = at.session_state["t4_roadmap_editor_rev"]
        editor_key = f"t4_roadmap_editor_{editor_rev}"
        at.session_state[editor_key] = {
            "edited_rows": {0: {"go_criterion": "Persisted Go >= 94%"}},
            "added_rows": [
                {
                    "stage_number": 3,
                    "gate_id": "G3.77",
                    "test_objective": "Persisted pilot dry-room check",
                    "target_metric": "Yield (%)",
                    "go_criterion": ">= 96% yield",
                    "no_go_trigger": "< 85% yield",
                    "linked_gap_or_omission": "Pilot Scale",
                    "estimated_duration_weeks": 5,
                }
            ],
            "deleted_rows": [],
        }
        at.run(timeout=20)
        assert not at.exception

        # Switch away to Tab 1 (Tab 4 unmounts & data_editor widget key is GC'd)
        at.session_state["active_tab_idx"] = 0
        at.session_state["main_tabs_en"] = get_text("tab_1_literature", "en")
        at.run(timeout=20)
        assert not at.exception

        # Switch back to Tab 4
        at.session_state["active_tab_idx"] = 3
        at.session_state["main_tabs_en"] = get_text("tab_4_brief", "en")
        at.run(timeout=20)
        assert not at.exception

        assert at.session_state["t4_topic"] == "Custom Solid-Polymer Electrolyte Target"
        assert at.session_state["t4_brief_title"] == "Custom Q4 Board Scouting Brief"
        assert at.session_state["t4_overall_recommendation"] == "Proceed — Custom Board Go"
        assert at.session_state["t4_exec_summary"] == "Custom executive summary narrative."
        assert at.session_state["t4_include_tab1"] is False
        assert at.session_state["t4_use_standalone_sim"] is True
        assert at.session_state["t4_sim_areal_loading"] == pytest.approx(5.75)
        assert at.session_state["t4_sim_cycles"] == 1250

        restored_gates = at.session_state["brief_payload"].validation_roadmap.all_gates()
        assert any(g.go_criterion == "Persisted Go >= 94%" for g in restored_gates)
        assert any(g.gate_id == "G3.77" for g in restored_gates)
        all_markdowns = "\n".join(m.value for m in at.markdown)
        assert "Live edits active" in all_markdowns

    def test_u04_topic_edit_and_lang_toggle_preserve_roadmap_and_banner_on_upstream_change(
        self,
    ) -> None:
        """Verify U-04: topic edits & EN<->ZH preserve roadmap edits; upstream change shows banner."""
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        assert not at.exception

        at.session_state["active_tab_idx"] = 3
        at.session_state["main_tabs_en"] = get_text("tab_4_brief", "en")
        at.run(timeout=20)
        assert not at.exception

        rev_before = at.session_state["t4_roadmap_editor_rev"]
        editor_key = f"t4_roadmap_editor_{rev_before}"
        at.session_state[editor_key] = {
            "edited_rows": {0: {"go_criterion": "Protected User Edit >= 93%"}},
            "added_rows": [
                {
                    "stage_number": 2,
                    "gate_id": "G2.88",
                    "test_objective": "Protected thermal abuse gate",
                    "target_metric": "Peak T (°C)",
                    "go_criterion": "< 85 °C",
                    "no_go_trigger": "Venting",
                    "linked_gap_or_omission": "Safety Review",
                    "estimated_duration_weeks": 4,
                }
            ],
            "deleted_rows": [],
        }
        at.run(timeout=20)
        assert not at.exception

        # 1. Edit Technology Topic -> roadmap edits MUST survive and NO banner shown
        at.text_input(key="t4_topic").set_value("Edited Gel Polymer Topic v2").run(timeout=20)
        assert not at.exception
        assert at.session_state["t4_roadmap_editor_rev"] == rev_before
        gates_after_topic = at.session_state["brief_payload"].validation_roadmap.all_gates()
        assert any(g.go_criterion == "Protected User Edit >= 93%" for g in gates_after_topic)
        assert any(g.gate_id == "G2.88" for g in gates_after_topic)
        info_texts = "\n".join(el.value for el in at.info)
        assert get_text("tab4_roadmap_upstream_changed_banner", "en") not in info_texts

        # 2. Toggle EN -> 简体中文 -> roadmap edits MUST survive
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("zh").run(timeout=20)
        assert not at.exception
        assert at.session_state["t4_roadmap_editor_rev"] == rev_before
        gates_after_zh = at.session_state["brief_payload"].validation_roadmap.all_gates()
        assert any(g.go_criterion == "Protected User Edit >= 93%" for g in gates_after_zh)
        assert any(g.gate_id == "G2.88" for g in gates_after_zh)

        # Toggle back to EN
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("en").run(timeout=20)
        assert not at.exception
        assert at.session_state["t4_roadmap_editor_rev"] == rev_before

        # 3. Change analytical upstream state (toggle What-If simulator on) ->
        #    edits MUST stay preserved AND non-destructive banner MUST appear
        at.toggle(key="t4_use_standalone_sim").set_value(True).run(timeout=20)
        assert not at.exception
        assert at.session_state["t4_roadmap_editor_rev"] == rev_before
        gates_after_upstream = at.session_state["brief_payload"].validation_roadmap.all_gates()
        assert any(g.go_criterion == "Protected User Edit >= 93%" for g in gates_after_upstream)
        assert any(g.gate_id == "G2.88" for g in gates_after_upstream)
        info_texts = "\n".join(el.value for el in at.info)
        assert get_text("tab4_roadmap_upstream_changed_banner", "en") in info_texts

        # 4. Clicking Auto-recompute refreshes gates, removes banner, and pops old editor key
        at.button(key="t4_recompute_roadmap_btn").click().run(timeout=20)
        assert not at.exception
        assert at.session_state["t4_roadmap_editor_rev"] == rev_before + 1
        assert editor_key not in at.session_state
        gates_recomputed = at.session_state["brief_payload"].validation_roadmap.all_gates()
        assert not any(g.gate_id == "G2.88" for g in gates_recomputed)
        info_texts = "\n".join(el.value for el in at.info)
        assert get_text("tab4_roadmap_upstream_changed_banner", "en") not in info_texts

    def test_u06_lazy_crossovers_and_deleted_claim1_in_tab4(self) -> None:
        """Verify U-06: clearing/changing Tab 1 papers recomputes crossovers lazily & deleted Claim 1 stays deleted."""
        at = AppTest.from_function(
            _tab4_harness_script,
            args=("en", TechTrack.QSE_LMB.value, True),
        ).run(timeout=15)
        assert not at.exception
        initial_ps = at.session_state["brief_payload"].patent_summary
        assert initial_ps is not None
        assert len(initial_ps.paper_patent_crossovers) >= 5
        assert len(initial_ps.claim_reviews) >= 2

        # Clear Tab 1 papers & delete all Claim 1 cards WITHOUT visiting Tab 3
        at.session_state["lit_entries"] = []
        at.session_state["lit_shortlist_ids"] = set()
        at.session_state["claim1_reviews"] = []
        at.run(timeout=15)
        assert not at.exception

        refreshed_ps = at.session_state["brief_payload"].patent_summary
        assert refreshed_ps is not None
        assert refreshed_ps.paper_patent_crossovers == []
        assert refreshed_ps.claim_reviews == []

        # Restore entries with shortlist-only crossover mode and a single non-matching shortlist entry
        bundle = load_demo_bundle(DEMO_QSE_ID, lang="en")
        single_entry = bundle.literature_entries[-1].model_copy(deep=True)
        single_entry.shortlisted = True
        single_entry.paper.shortlisted = True
        other_entries = []
        for ent in bundle.literature_entries[:-1]:
            c = ent.model_copy(deep=True)
            c.shortlisted = False
            c.paper.shortlisted = False
            other_entries.append(c)
        at.session_state["lit_entries"] = [*other_entries, single_entry]
        at.session_state["lit_shortlist_ids"] = {single_entry.paper.paper_id}
        at.session_state["t3_crossover_shortlist_only"] = True
        at.run(timeout=15)
        assert not at.exception
        sl_ps = at.session_state["brief_payload"].patent_summary
        assert sl_ps is not None
        assert all(
            xo.paper_id == single_entry.paper.paper_id
            for xo in sl_ps.paper_patent_crossovers
        )

    def test_u09_u10_u17_track_change_resets_sim_cold_and_lazy_preview_expander(self) -> None:
        """Verify U-09/U-17 track-change simulator sync, reset hygiene, and U-10 lazy preview expander."""
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        assert not at.exception

        at.session_state["active_tab_idx"] = 3
        at.session_state["main_tabs_en"] = get_text("tab_4_brief", "en")
        at.run(timeout=20)
        assert not at.exception

        # U-10: preview expander starts collapsed so only the roadmap data_editor renders (no manifest df)
        assert len(at.dataframe) == 1
        assert at.dataframe[0].key == f"t4_roadmap_editor_{at.session_state['t4_roadmap_editor_rev']}"

        # Opening preview expander lazily renders the 6-row export manifest dataframe
        at.session_state["t4_preview_expander"] = True
        at.run(timeout=20)
        assert not at.exception
        assert len(at.dataframe) == 2
        assert len(at.dataframe[1].value) == 6

        # U-09: QSE starts with cold test enabled; switching Active Track to SSB resets it to False
        assert at.session_state["t4_sim_cold_enable"] is True
        at.sidebar.selectbox(key="sidebar_active_track_en").select(TechTrack.SSB).run(timeout=20)
        assert not at.exception
        assert at.session_state["t4_sim_cold_enable"] is False
        assert at.session_state["t4_sim_track"] == TechTrack.SSB.value

        # Activating What-If simulator on SSB should NOT erroneously rank Sub-Zero #1
        at.toggle(key="t4_use_standalone_sim").set_value(True).run(timeout=20)
        assert not at.exception
        top_ssb_scenario = at.session_state["brief_payload"].scenario_matches[0].scenario.value
        assert top_ssb_scenario != "subzero_extreme_cold"

        # Verify all 13 simulator keys exist in SIMULATOR_SCALAR_KEYS and reset_tab4_state clears them
        assert len(SIMULATOR_SCALAR_KEYS) == 13
        at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run(timeout=20)
        assert not at.exception
        assert at.session_state["t4_use_standalone_sim"] is False
        assert at.session_state["t4_sim_cold_enable"] is False

    def test_table_double_click_hint_renders_for_roadmap_editor_and_manifest_table(self) -> None:
        at = AppTest.from_function(
            _tab4_harness_script,
            args=("en", TechTrack.QSE_LMB.value, True),
        ).run(timeout=15)
        assert not at.exception

        # Preview expander starts collapsed: only Validation Roadmap st.data_editor + its 1 hint render
        assert len(at.data_editor) == 1
        assert len(at.dataframe) == 1
        hint_captions = [c.value for c in at.caption if TABLE_DOUBLE_CLICK_HINT_EN in c.value]
        assert len(hint_captions) == 1
        assert ":material/info:" in hint_captions[0]

        # Open Export Package Manifest expander -> 2 tables, 2 hints (second inside the preview expander)
        at.session_state["t4_preview_expander"] = True
        at.run(timeout=15)
        assert not at.exception
        assert len(at.dataframe) == 2
        assert sum(1 for c in at.caption if TABLE_DOUBLE_CLICK_HINT_EN in c.value) == 2
        assert any(
            TABLE_DOUBLE_CLICK_HINT_EN in c.value
            for c in at.expander(key="t4_preview_expander").caption
        )

    def test_tab4_expanders_persist_across_track_tab_and_lang_switches(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=25).run()
        assert not at.exception

        at.session_state["main_tabs_en"] = get_text("tab_4_brief", "en")
        at.run(timeout=25)
        assert not at.exception

        # Demo QSE has Tab 2 audits -> standalone simulator starts collapsed (eager), preview collapsed (lazy)
        assert at.expander(key="t4_standalone_sim_expander").proto.expanded is False
        assert at.number_input(key="t4_sim_areal_loading") is not None
        assert at.expander(key="t4_preview_expander").proto.expanded is False
        assert len(at.expander(key="t4_preview_expander").dataframe) == 0

        # Open both expanders
        at.session_state["t4_standalone_sim_expander"] = True
        at.session_state["t4_preview_expander"] = True
        at.run(timeout=25)
        assert not at.exception
        assert at.expander(key="t4_standalone_sim_expander").proto.expanded is True
        assert at.expander(key="t4_preview_expander").proto.expanded is True
        assert len(at.expander(key="t4_preview_expander").dataframe) == 1

        # 1. Switch Active Technology Track: QSE -> SSB -> Conventional Li
        for target_track in (TechTrack.SSB, TechTrack.CONVENTIONAL_LI):
            at.sidebar.selectbox(key="sidebar_active_track_en").select(target_track).run(timeout=25)
            assert not at.exception
            assert at.expander(key="t4_standalone_sim_expander").proto.expanded is True
            assert at.expander(key="t4_preview_expander").proto.expanded is True
            assert len(at.expander(key="t4_preview_expander").dataframe) == 1

        # 2. Switch Tab 4 -> Tab 1 -> Tab 4
        at.session_state["main_tabs_en"] = get_text("tab_1_literature", "en")
        at.run(timeout=25)
        assert not at.exception
        at.session_state["main_tabs_en"] = get_text("tab_4_brief", "en")
        at.run(timeout=25)
        assert not at.exception
        assert at.expander(key="t4_standalone_sim_expander").proto.expanded is True
        assert at.expander(key="t4_preview_expander").proto.expanded is True
        assert len(at.expander(key="t4_preview_expander").dataframe) == 1

        # 3. Toggle EN -> ZH -> EN
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("zh").run(timeout=25)
        assert not at.exception
        assert at.expander(key="t4_standalone_sim_expander").proto.expanded is True
        assert at.expander(key="t4_preview_expander").proto.expanded is True
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("en").run(timeout=25)
        assert not at.exception
        assert at.expander(key="t4_standalone_sim_expander").proto.expanded is True
        assert at.expander(key="t4_preview_expander").proto.expanded is True

        # 4. Explicitly collapse both -> stay closed across track & tab switches while simulator stays eager
        at.session_state["t4_standalone_sim_expander"] = False
        at.session_state["t4_preview_expander"] = False
        at.run(timeout=25)
        assert not at.exception

        at.sidebar.selectbox(key="sidebar_active_track_en").select(TechTrack.QSE_LMB).run(timeout=25)
        at.session_state["main_tabs_en"] = get_text("tab_2_reality_audit", "en")
        at.run(timeout=25)
        at.session_state["main_tabs_en"] = get_text("tab_4_brief", "en")
        at.run(timeout=25)
        assert not at.exception
        assert at.expander(key="t4_standalone_sim_expander").proto.expanded is False
        assert at.number_input(key="t4_sim_areal_loading") is not None
        assert at.expander(key="t4_preview_expander").proto.expanded is False
        assert len(at.expander(key="t4_preview_expander").dataframe) == 0

