"""
End-to-End UI, Pipeline, Chemistry Typography & Bilingual Localization Smoke Tests
for Li-Scout (Task T12).

Covers:
1. Full EN / 简体中文 localization parity, format-placeholder matching, and static
   source scan verifying every `get_text(...)` / `t(...)` key exists in both languages.
2. End-to-end backend pipeline (Tabs 1–4 -> .docx / .xlsx / .html exports) across both
   real Demo QSE and Demo SSB bundles in EN & 简体中文, asserting:
   - Real `rapidfuzz`, `pdfplumber`, and `openpyxl` backends active (no silent fallback)
   - Presentation-layer Unicode chemistry & unit formatting active in exports
   - Strict protection of verbatim PDF quotes, IPC/CPC codes, patent numbers, and NCM/NMC/CR2032
3. Headless Streamlit `AppTest` end-to-end walkthrough across Demo QSE, Demo SSB,
   Custom mode, EN <-> 简体中文 switching, and all 4 tabs with zero exceptions.
4. Public release artifacts hygiene (README.md, README.zh-CN.md, LICENSE,
   third_party_licenses/, and sample QSE/SSB Executive Scouting Briefs).
"""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Set

import openpyxl
import pytest
from streamlit.testing.v1 import AppTest

from chem_format import format_chem_text
from export_engine import export_scouting_brief_bundle, generate_audit_comparison_xlsx
from localization import (
    SUPPORTED_LANGUAGES,
    TRANSLATIONS,
    get_evidence_field_label,
    get_text,
    missing_keys,
)
from models import (
    CellFormat,
    ExtractedExperimentalMetrics,
    TechTrack,
    VerbatimEvidence,
)
from patents.analyzer import get_fuzzy_backend
from samples.demo_loader import DEMO_QSE_ID, DEMO_SSB_ID, load_demo_bundle
from scouting.pdf_reader import _import_pdfplumber
from scouting.reality_audit import audit_manuscript
from validation.scenario_planner import build_scouting_brief_payload

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_PATH = str(REPO_ROOT / "app.py")

_LITERAL_I18N_KEY_RE = re.compile(
    r"""(?:\bget_text|\bt)\(\s*["']([a-z][a-z0-9_]*)["']"""
)
_FORMAT_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)(?:[:!][^}]*)?\}")


# =============================================================================
# 1. Full Bilingual EN & 简体中文 Localization Audit
# =============================================================================


class TestLocalizationAudit:
    def test_en_and_zh_keys_exact_parity(self) -> None:
        assert SUPPORTED_LANGUAGES == ("en", "zh", "zh-HK")
        assert missing_keys() == {}
        en_keys = set(TRANSLATIONS["en"].keys())
        zh_keys = set(TRANSLATIONS["zh"].keys())
        hk_keys = set(TRANSLATIONS["zh-HK"].keys())
        assert en_keys == zh_keys == hk_keys
        assert len(en_keys) >= 250

    def test_no_empty_or_whitespace_translations(self) -> None:
        for lang in SUPPORTED_LANGUAGES:
            for key, value in TRANSLATIONS[lang].items():
                assert isinstance(value, str), f"{lang}.{key} is not a string"
                assert value.strip(), f"{lang}.{key} is empty"

    def test_format_placeholders_match_between_en_and_zh(self) -> None:
        mismatches = []
        for key in sorted(TRANSLATIONS["en"].keys()):
            en_vars = set(_FORMAT_PLACEHOLDER_RE.findall(TRANSLATIONS["en"][key]))
            for lang in ("zh", "zh-HK"):
                loc_vars = set(_FORMAT_PLACEHOLDER_RE.findall(TRANSLATIONS[lang][key]))
                if en_vars != loc_vars:
                    mismatches.append((lang, key, sorted(en_vars), sorted(loc_vars)))
        assert mismatches == [], f"Format placeholder mismatches: {mismatches}"

    def test_every_codebase_i18n_key_exists_in_en_and_zh(self) -> None:
        source_files = [
            *REPO_ROOT.glob("*.py"),
            *(REPO_ROOT / "ui").glob("*.py"),
            *(REPO_ROOT / "validation").glob("*.py"),
            *(REPO_ROOT / "scouting").glob("*.py"),
            *(REPO_ROOT / "patents").glob("*.py"),
        ]
        used_keys: Set[str] = set()
        for src in source_files:
            content = src.read_text(encoding="utf-8")
            used_keys.update(_LITERAL_I18N_KEY_RE.findall(content))

        assert len(used_keys) >= 200
        for lang in SUPPORTED_LANGUAGES:
            missing = sorted(k for k in used_keys if k not in TRANSLATIONS[lang])
            assert missing == [], f"Keys missing in {lang}: {missing}"

    def test_get_text_lookup_and_formatting_both_languages(self) -> None:
        for lang in SUPPORTED_LANGUAGES:
            title = get_text("app_title", lang)
            assert "Li-Scout" in title
            formatted = get_text("tab1_showing_count", lang, shown=5, total=12, shortlisted=3)
            assert "5" in formatted and "12" in formatted and "3" in formatted

    def test_l02_mistranslations_fixed_in_zh(self) -> None:
        zh = TRANSLATIONS["zh"]
        hk = TRANSLATIONS["zh-HK"]
        assert "预设标签" in zh["tab3_ipc_presets_help"]
        assert "預設標籤" in hk["tab3_ipc_presets_help"]
        assert "芯片" not in zh["tab3_ipc_presets_help"]
        assert "芯片" not in hk["tab3_ipc_presets_help"]
        assert zh["tab1_kpi_triaged_sub"] == "占摘要总数 {pct}%"
        assert hk["tab1_kpi_triaged_sub"] == "佔摘要總數 {pct}%"
        assert "推荐免费密钥" in zh["sidebar_api_model_35_flash_lite"]
        assert "推薦免費密鑰" in hk["sidebar_api_model_35_flash_lite"]
        assert "快速免费密钥" in zh["sidebar_api_model_31_flash_lite"]
        assert "快速免費密鑰" in hk["sidebar_api_model_31_flash_lite"]
        all_zh = "\n".join(zh.values())
        all_hk = "\n".join(hk.values())
        for forbidden in ("分类芯片", "芯片", "摘要覆盖率"):
            assert forbidden not in all_zh, f"L-02 forbidden mistranslation found in zh: {forbidden}"
            assert forbidden not in all_hk, f"L-02 forbidden mistranslation found in zh-HK: {forbidden}"

    def test_l05_canonical_chinese_glossary_unified(self) -> None:
        zh = TRANSLATIONS["zh"]
        hk = TRANSLATIONS["zh-HK"]
        # Positive canonical checks (Simplified & Hong Kong Traditional)
        assert "堆叠压力" in zh["metric_stack_pressure"]
        assert "堆疊壓力" in hk["metric_stack_pressure"]
        assert "E/C 注液系数" in zh["metric_ec_ratio"]
        assert "E/C 注液係數" in hk["metric_ec_ratio"]
        assert "唯一专利同族" in zh["tab3_kpi_families"]
        assert "唯一專利同族" in hk["tab3_kpi_families"]
        assert "同族规模" in zh["tab3_col_family_size"]
        assert "同族規模" in hk["tab3_col_family_size"]
        assert "规避设计" in zh["tab3_claim1_design_around"]
        assert "迴避設計" in hk["tab3_claim1_design_around"]
        assert zh["status_lab_gap"] == "实验室与产业差距"
        assert hk["status_lab_gap"] == "實驗室與產業差距"
        assert zh["tab2_kpi_lab_gaps"] == "已确认产业差距"
        assert hk["tab2_kpi_lab_gaps"] == "已確認產業差距"
        assert zh["status_omitted"] == "全文未报道"
        assert hk["status_omitted"] == "全文未報道"
        assert zh["sidebar_metric_shortlisted"] == "已入围"
        assert hk["sidebar_metric_shortlisted"] == "已入圍"
        assert zh["tab2_kpi_readiness"] == "平均就绪度评分"
        assert hk["tab2_kpi_readiness"] == "平均就緒度評分"
        assert zh["tab2_readiness_label"] == "实用化就绪度评分"
        assert hk["tab2_readiness_label"] == "實用化就緒度評分"
        assert "验证关卡" in zh["tab4_roadmap_empty_warn"]
        assert "驗證關卡" in hk["tab4_roadmap_empty_warn"]
        assert "决策简报" in zh["tab4_header"]
        assert "決策簡報" in hk["tab4_header"]
        assert "评估简报" in zh["tab4_export_title"]
        assert "評估簡報" in hk["tab4_export_title"]
        assert "摘要筛选" in zh["tab1_btn_extract"]
        assert "摘要篩選" in hk["tab1_btn_extract"]
        assert "全文 PDF 审计" in zh["tab2_mode_live_note"]
        assert "全文 PDF 審計" in hk["tab2_mode_live_note"]
        assert "规则型回退" in zh["tab2_extractor_fallback"]
        assert "規則型回退" in hk["tab2_extractor_fallback"]
        assert "扣式" in zh["app_subtitle"]
        assert "鈕扣" in hk["app_subtitle"]

        # Negative drift checks across entire zh & zh-HK dicts
        forbidden_variants = (
            "堆叠外压",
            "堆压",
            "E/C 比",
            "独立简单专利族",
            "独立专利族",
            "家族规模",
            "绕道设计",
            "确认实验室差距",
            "确认存在实验室-产业差距",
            "实证实验室",
            "全文缺失",
            "抽取",
            "已入围候选",
            "候选文献",
            "平均实用化评分",
            "实用化评分",
            "验证节点",
            "默认节点",
            "高管技术探索简报",
            "高管探索简报",
            "高管简报",
            "技术探索简报",
            "探索简报",
            "一级摘要",
            "二级全文",
            "一级已初筛",
            "一级提取",
            "回退引擎",
            "后备模式",
            "后备解析",
            "匹配度",
            "扣电",
        )
        for lang_code, table in (("zh", zh), ("zh-HK", hk)):
            hits = [
                (k, bad)
                for k, v in table.items()
                for bad in forbidden_variants
                if bad in v
            ]
            assert hits == [], f"L-05 glossary drift found in {lang_code}: {hits}"

    def test_l06_l07_no_translationese_or_dev_jargon_in_zh(self) -> None:
        zh = TRANSLATIONS["zh"]
        hk = TRANSLATIONS["zh-HK"]
        forbidden_jargon = (
            "Source ID",
            "服务器端",
            "RPM 节流",
            "WebSocket 超时",
            "RPD 配额",
            "召回率较低",
            "表格感知",
            "性能上下文",
            "1 至多篇",
            "公司名称逗号",
            "低拥挤度",
            "空白申请人",
            "未显式检测到",
            "openpyxl 验证通过",
            "（圈）",
        )
        for lang_code, table in (("zh", zh), ("zh-HK", hk)):
            hits = [
                (k, bad)
                for k, v in table.items()
                for bad in forbidden_jargon
                if bad in v
            ]
            assert hits == [], f"L-06/L-07 jargon or translationese found in {lang_code}: {hits}"
        assert zh["tab4_sim_cycles"] == "已验证循环寿命（次）"
        assert hk["tab4_sim_cycles"] == "已驗證循環壽命（次）"
        assert zh["tab1_chart_velocity"] == "年度发表速度"
        assert hk["tab1_chart_velocity"] == "年度發表速度"
        assert zh["tab1_field_bottleneck"] == "目标瓶颈"
        assert hk["tab1_field_bottleneck"] == "目標瓶頸"
        assert zh["tab1_field_scale"] == "规模信号"
        assert hk["tab1_field_scale"] == "規模訊號"
        assert zh["tab1_col_scale"] == "规模信号"
        assert hk["tab1_col_scale"] == "規模訊號"
        assert zh["tab4_roadmap_col_nogo"] == "No-Go 触发条件"
        assert hk["tab4_roadmap_col_nogo"] == "No-Go 觸發條件"
        assert zh["scenario_subzero"] == "极寒低温"
        assert hk["scenario_subzero"] == "極寒低溫"

    def test_l09_chinese_punctuation_and_spacing_standardized(self) -> None:
        # Strip `{placeholder}` format tokens before checking ASCII colons
        placeholder_re = re.compile(r"\{[^}]+\}")
        cjk_ascii_colon_re = re.compile(r"[\u4e00-\u9fff0-9]\s*:(?!//)")
        tight_stage_re = {"zh": re.compile(r"阶段\d"), "zh-HK": re.compile(r"階段\d")}

        for lang_code in ("zh", "zh-HK"):
            table = TRANSLATIONS[lang_code]
            violations = []
            for k, v in table.items():
                if "(" in v or ")" in v:
                    violations.append((k, "half-width parens", v))
                if "'" in v:
                    violations.append((k, "ASCII single quote", v))
                if lang_code == "zh" and ("「" in v or "」" in v):
                    violations.append((k, "non-standard quotes for zh", v))
                if lang_code == "zh-HK" and ("“" in v or "”" in v):
                    violations.append((k, "non-standard quotes for zh-HK", v))
                if "％" in v:
                    violations.append((k, "full-width percent", v))
                if tight_stage_re[lang_code].search(v):
                    violations.append((k, "tight stage-number spacing", v))
                stripped = placeholder_re.sub("", v)
                if cjk_ascii_colon_re.search(stripped):
                    violations.append((k, "ASCII colon in CJK text", v))
            assert violations == [], f"L-09 punctuation/spacing violations in {lang_code}: {violations}"

        assert "S1：{s1}，S2：{s2}，S3：{s3}" in TRANSLATIONS["zh"]["tab4_preview_included_roadmap"]
        assert "S1：{s1}，S2：{s2}，S3：{s3}" in TRANSLATIONS["zh-HK"]["tab4_preview_included_roadmap"]
        assert "“+”" in TRANSLATIONS["zh"]["tab4_roadmap_editor_caption"]
        assert "「+」" in TRANSLATIONS["zh-HK"]["tab4_roadmap_editor_caption"]

    def test_l10_dead_preview_and_u14_priority_keys_pruned(self) -> None:
        pruned_keys = (
            "tab_preview_coming_soon",
            "tab2_preview_shortlist_ready",
            "tab2_preview_demo_audits",
            "tab3_preview_demo_patents",
            "tab4_preview_demo_brief",
            "tab4_scenario_priority_label",
            "tab4_scenario_priority_auto",
            "sidebar_api_invalid_format_warn",
            "tab4_roadmap_upstream_changed_btn",
        )
        for lang in SUPPORTED_LANGUAGES:
            for k in pruned_keys:
                assert k not in TRANSLATIONS[lang], f"Pruned key still present: {lang}.{k}"
        assert TRANSLATIONS["zh"]["tab3_claim1_placeholder"].startswith("例如：")
        assert TRANSLATIONS["zh-HK"]["tab3_claim1_placeholder"].startswith("例如：")

    def test_u15_chart_alt_texts_remove_chart_type_prefixes(self) -> None:
        chart_alt_keys = (
            "tab2_comparison_chart_alt",
            "tab3_family_chart_alt",
            "tab3_assignee_chart_alt",
            "tab3_whitespace_heatmap_alt",
            "tab4_scenario_chart_alt",
        )
        en_prefixes = (
            "horizontal stacked bar chart",
            "horizontal bar chart",
            "bar and cumulative trend chart",
            "bar chart",
            "heatmap of",
        )
        zh_terms = ("横向堆叠柱状图", "横向柱状图", "柱状折线组合图", "热力图", "橫向堆疊柱狀圖", "熱力圖")
        for key in chart_alt_keys:
            en_val = TRANSLATIONS["en"][key].lower()
            for pref in en_prefixes:
                assert not en_val.startswith(pref), f"EN {key} still starts with chart prefix: {pref}"
            for lang_code in ("zh", "zh-HK"):
                cjk_val = TRANSLATIONS[lang_code][key]
                for term in zh_terms:
                    assert term not in cjk_val, f"{lang_code} {key} still contains chart-type label: {term}"

    def test_l01_brief_page_count_reconciled_with_t14g(self) -> None:
        for key in ("tab4_desc", "tab4_export_docx_meta"):
            assert "2–3 page" not in TRANSLATIONS["en"][key]
            assert "2–3 页" not in TRANSLATIONS["zh"][key]
            assert "2–3 頁" not in TRANSLATIONS["zh-HK"][key]
        assert "2–4" in TRANSLATIONS["en"]["tab4_export_docx_meta"]
        assert "2–4 页" in TRANSLATIONS["zh"]["tab4_export_docx_meta"]
        assert "2–4 頁" in TRANSLATIONS["zh-HK"]["tab4_export_docx_meta"]

    def test_u13_u04_u06_u15_prep_keys_and_evidence_field_labels(self) -> None:
        required_prep_keys = (
            # U-15 Tab 1 LinkColumn & dynamic chart alt templates
            "tab1_col_pdf_or_doi",
            "tab1_link_pdf_or_doi",
            "tab2_comparison_chart_alt_dynamic",
            "tab3_family_chart_alt_dynamic",
            "tab3_assignee_chart_alt_dynamic",
            "tab3_whitespace_heatmap_alt_dynamic",
            "tab4_scenario_chart_alt_dynamic",
            # U-13 & U-06 Tab 2
            "tab2_derived_short_tag",
            "tab2_status_na",
            "tab2_api_error_fallback",
            "tab2_link_shortlist_label",
            "tab2_link_shortlist_auto",
            "tab2_link_shortlist_none",
            "tab2_link_shortlist_help",
            # U-13 Tab 3
            "tab3_unknown_assignee",
            "tab3_claim1_custom_title",
            "tab3_claim1_unspecified_assignee",
            "tab3_claim1_review_fallback_title",
            "tab3_claim1_risk_badge_high",
            "tab3_claim1_risk_badge_medium",
            "tab3_claim1_risk_badge_low",
            # U-13 & U-04 Tab 4
            "tab4_gate_default_objective",
            "tab4_gate_default_metric",
            "tab4_gate_default_go",
            "tab4_gate_default_nogo",
            "tab4_default_recommendation",
            "tab4_roadmap_duration_short",
            "tab4_roadmap_duration_unknown",
            "tab4_roadmap_upstream_changed_banner",
        )
        for lang in SUPPORTED_LANGUAGES:
            for key in required_prep_keys:
                assert key in TRANSLATIONS[lang], f"Missing prep key {lang}.{key}"

        assert get_text("tab2_derived_short_tag", "en") == "(Derived)"
        assert get_text("tab2_derived_short_tag", "zh") == "（反算）"
        assert get_text("tab2_derived_short_tag", "zh-HK") == "（反算）"
        assert get_text("tab2_status_na", "en") == "N/A"
        assert get_text("tab2_status_na", "zh") == "不适用"
        assert get_text("tab2_status_na", "zh-HK") == "不適用"
        assert get_text("tab2_api_error_fallback", "en") == "API error"
        assert get_text("tab2_api_error_fallback", "zh") == "API 错误"
        assert get_text("tab2_api_error_fallback", "zh-HK") == "API 錯誤"
        assert get_text("tab4_roadmap_duration_short", "en", weeks=4) == "4w"
        assert get_text("tab4_roadmap_duration_short", "zh", weeks=4) == "4 周"
        assert get_text("tab4_roadmap_duration_short", "zh-HK", weeks=4) == "4 週"

        # Every ExtractedExperimentalMetrics evidence field resolves cleanly in EN, ZH & ZH-HK
        evidence_fields = (
            "electrolyte_system",
            "cathode_material",
            "anode_material",
            "areal_loading_mAh_cm2",
            "cathode_active_mass_loading_mg_cm2",
            "electrode_diameter_mm",
            "reported_np_ratio",
            "li_foil_thickness_um",
            "anode_free",
            "reported_ec_ratio_g_Ah",
            "reported_ec_ratio_uL_mAh",
            "electrolyte_volume_uL",
            "electrolyte_density_g_mL",
            "liquid_plasticizer_wt_pct",
            "stack_pressure_MPa",
            "electrolyte_separator_thickness_um",
            "operating_temp_C",
            "cold_test_temp_C",
            "cell_format",
            "cell_capacity_mAh",
            "cycle_life_count",
            "capacity_retention_pct",
            "coulombic_efficiency_pct",
            "ionic_conductivity_mS_cm",
        )
        for field_name in evidence_fields:
            en_lbl = get_evidence_field_label(field_name, "en")
            zh_lbl = get_evidence_field_label(field_name, "zh")
            hk_lbl = get_evidence_field_label(field_name, "zh-HK")
            assert "_" not in en_lbl and en_lbl != field_name
            assert "_" not in zh_lbl and zh_lbl != field_name
            assert "_" not in hk_lbl and hk_lbl != field_name
            assert "(" not in zh_lbl and ")" not in zh_lbl
            assert "(" not in hk_lbl and ")" not in hk_lbl

    def test_step_s2_api_key_and_search_unavailable_trilingual_integrity(self) -> None:
        s2_keys = (
            "sidebar_api_header",
            "sidebar_api_header_active",
            "sidebar_api_gemini_section",
            "sidebar_api_openalex_section",
            "sidebar_api_openalex_help",
            "sidebar_api_openalex_get_free_key",
            "sidebar_api_openalex_input_label",
            "sidebar_api_openalex_input_placeholder",
            "sidebar_api_openalex_saved_toast",
            "sidebar_api_openalex_cleared_toast",
            "sidebar_api_security_notice",
            "sidebar_api_status_live_with_openalex",
            "sidebar_api_status_offline_with_openalex",
            "tab1_search_success_backup",
            "tab1_search_unavailable_title",
            "tab1_search_unavailable_body",
        )
        for lang in SUPPORTED_LANGUAGES:
            for key in s2_keys:
                assert key in TRANSLATIONS[lang], f"Missing Step S2 key {lang}.{key}"
                assert TRANSLATIONS[lang][key].strip()

        # Exact popover trigger labels across all 3 languages
        assert TRANSLATIONS["en"]["sidebar_api_header"] == "API Keys (Optional)"
        assert TRANSLATIONS["en"]["sidebar_api_header_active"] == "API Keys (Saved)"
        assert TRANSLATIONS["zh"]["sidebar_api_header"] == "API 密钥（可选）"
        assert TRANSLATIONS["zh"]["sidebar_api_header_active"] == "API 密钥（已保存）"
        assert TRANSLATIONS["zh-HK"]["sidebar_api_header"] == "API 密鑰（可選）"
        assert TRANSLATIONS["zh-HK"]["sidebar_api_header_active"] == "API 密鑰（已儲存）"

        # Hong Kong Traditional conventions & zero Simplified/Traditional cross-leaks
        simp_only = set("钥选签页实检无运暂锁标获贴临会内绝记缓写盘启离规过备复献务详试侧边栏单构较确")
        trad_only = set("鑰選籤頁實檢無運暫鎖標獲貼臨會內絕記緩寫盤啟離規過備複獻務詳試側邊欄單構較確")
        for key in s2_keys:
            hk_val = TRANSLATIONS["zh-HK"][key]
            zh_val = TRANSLATIONS["zh"][key]
            assert "金鑰" not in hk_val, f"Use 密鑰 not 金鑰 in zh-HK.{key}: {hk_val}"
            assert "保存" not in hk_val, f"Use 儲存 not 保存 in zh-HK.{key}: {hk_val}"
            assert not (set(hk_val) & simp_only), (
                f"Simplified character leak in zh-HK.{key}: {sorted(set(hk_val) & simp_only)}"
            )
            assert not (set(zh_val) & trad_only), (
                f"Traditional character leak in zh.{key}: {sorted(set(zh_val) & trad_only)}"
            )

        assert "「API 密鑰」" in TRANSLATIONS["zh-HK"]["tab1_search_unavailable_body"]
        assert "“API 密钥”" in TRANSLATIONS["zh"]["tab1_search_unavailable_body"]


# =============================================================================
# 2. End-to-End Backend Pipeline & Export Typography Verification
# =============================================================================


class TestE2EPipelineAndExportTypography:
    def test_real_primary_backends_active(self) -> None:
        assert get_fuzzy_backend() == "rapidfuzz"
        assert _import_pdfplumber() is not None

    @pytest.mark.parametrize("bundle_id", [DEMO_QSE_ID, DEMO_SSB_ID])
    @pytest.mark.parametrize("lang", ["en", "zh", "zh-HK"])
    def test_full_demo_bundle_export_roundtrip_and_typography(
        self, bundle_id: str, lang: str
    ) -> None:
        bundle = load_demo_bundle(bundle_id, lang=lang)
        assert len(bundle.literature_entries) >= 12
        assert len(bundle.shortlisted_entries) >= 3
        assert len(bundle.reality_audits) == 4
        assert bundle.patent_summary.unique_family_count >= 40
        assert len(bundle.patent_summary.paper_patent_crossovers) >= 5
        assert len(bundle.scenario_matches) == 4
        assert len(bundle.validation_roadmap.all_gates()) >= 4

        exported = export_scouting_brief_bundle(bundle.brief_payload)

        # 1. Valid .docx XML + language-appropriate East-Asian font
        with zipfile.ZipFile(io.BytesIO(exported["docx"])) as zf:
            doc_xml = zf.read("word/document.xml").decode("utf-8")
            ET.fromstring(doc_xml)
        assert len(exported["docx"]) > 4000
        if lang == "zh-HK":
            assert 'w:eastAsia="Microsoft JhengHei"' in doc_xml
            assert 'w:eastAsia="Microsoft YaHei"' not in doc_xml
        else:
            assert 'w:eastAsia="Microsoft YaHei"' in doc_xml
            assert 'w:eastAsia="Microsoft JhengHei"' not in doc_xml

        # 2. Valid 6-sheet .xlsx + Tab 2 comparison .xlsx round-trip via real openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(exported["xlsx"]))
        expected_sheets_by_lang = {
            "en": [
                "1_Executive_Overview",
                "2_Shortlisted_Literature",
                "3_Reality_Audit",
                "4_Patent_Landscape",
                "5_Scenario_Matrix",
                "6_Validation_Roadmap",
            ],
            "zh": [
                "1_执行摘要",
                "2_入围文献",
                "3_实用化条件审计",
                "4_专利全景",
                "5_场景矩阵",
                "6_验证路线图",
            ],
            "zh-HK": [
                "1_執行摘要",
                "2_入圍文獻",
                "3_實用化條件審計",
                "4_專利全景",
                "5_場景矩陣",
                "6_驗證路線圖",
            ],
        }
        assert wb.sheetnames == expected_sheets_by_lang[lang]

        comp_wb = openpyxl.load_workbook(
            io.BytesIO(generate_audit_comparison_xlsx(bundle.reality_audits, lang=lang))
        )
        expected_comp_sheet = {
            "en": "Reality_Audit_Comparison",
            "zh": "实用化审计对比",
            "zh-HK": "實用化審計對比",
        }[lang]
        assert comp_wb.sheetnames == [expected_comp_sheet]

        # Verify SSB exports render Unicode Li₆PS₅Cl & cm⁻² while protecting NCM811/NMC811 & IPC/CPC
        if bundle_id == DEMO_SSB_ID:
            assert "Li₆PS₅Cl" in doc_xml
            assert "Li₆PS₅Cl" in exported["html"]
            assert "C01B 25/14" in doc_xml
            assert "H01M 10/0562" in exported["html"]
            assert "NMC811" in doc_xml or "NCM811" in doc_xml
            assert "NMC₈₁₁" not in doc_xml
            assert "NCM₈₁₁" not in doc_xml

        # 3. Valid standalone offline .html (no external CDN dependencies + correct lang & font stack)
        html_str = exported["html"]
        assert html_str.startswith("<!DOCTYPE html>")
        assert "filterStage(" in html_str
        assert "filterAudit(" in html_str
        assert "https://cdn" not in html_str.lower()
        if lang == "zh-HK":
            assert '<html lang="zh-HK">' in html_str
            assert '"PingFang HK"' in html_str and '"Microsoft JhengHei"' in html_str
        elif lang == "zh":
            assert '<html lang="zh-CN">' in html_str
        else:
            assert '<html lang="en">' in html_str

    def test_exports_format_display_chemistry_and_verbatim_quotes_while_protecting_ids(self) -> None:
        from scouting.reality_audit import format_audit_report_text

        raw_verbatim = (
            "The NCM811 cathode with Li6PS5Cl, LiNi1/3Co1/3Mn1/3O2, LiPF6, and Li+ "
            "showed 4.2 mAh/cm2 at 1.5 mA cm–2 in CR2032 coin cells "
            "(H01M 10/0562, US11735767B2, 10.1038/s41467-025-64356-4, 2023-08-22)."
        )
        expected_formatted_quote = (
            "The NCM811 cathode with Li₆PS₅Cl, LiNi₁/₃Co₁/₃Mn₁/₃O₂, LiPF₆, and Li⁺ "
            "showed 4.2 mAh/cm² at 1.5 mA cm⁻² in CR2032 coin cells "
            "(H01M 10/0562, US11735767B2, 10.1038/s41467-025-64356-4, 2023-08-22)."
        )
        metrics = ExtractedExperimentalMetrics(
            paper_id="W9999",
            document_title="LiFePO4 and Li(Ni0.6Co0.2Mn0.2)O2 with Li6PS5Cl at 4.2 mAh/cm2 (NCM811)",
            track=TechTrack.SSB,
            electrolyte_system="Li6PS5Cl sulfide solid electrolyte with Li+ channels",
            cathode_material="Li(Ni0.6Co0.2Mn0.2)O2 / NCM622",
            anode_material="Li metal",
            areal_loading_mAh_cm2=4.2,
            reported_np_ratio=2.0,
            stack_pressure_MPa=1.5,
            electrolyte_separator_thickness_um=30.0,
            operating_temp_C=25.0,
            cell_format=CellFormat.SINGLE_LAYER_POUCH,
            evidence_quotes=[
                VerbatimEvidence(
                    field_name="areal_loading_mAh_cm2",
                    quote=raw_verbatim,
                    page_number=4,
                    section="Methods",
                )
            ],
        )
        audit = audit_manuscript(metrics)
        # Backend model keeps raw quote untouched for grounding verification
        assert audit.metrics.evidence_quotes[0].quote == raw_verbatim
        # CLI text summary formats the quote cleanly
        cli_text = format_audit_report_text(audit)
        assert expected_formatted_quote in cli_text

        payload = build_scouting_brief_payload(
            technology_topic="Li6PS5Cl & LiFePO4 Solid-State Cell (H01M 10/0562)",
            track=TechTrack.SSB,
            reality_audits=[audit],
            language="en",
        )
        exported = export_scouting_brief_bundle(payload)

        # .docx checks
        with zipfile.ZipFile(io.BytesIO(exported["docx"])) as zf:
            doc_xml = zf.read("word/document.xml").decode("utf-8")
        assert "LiFePO₄" in doc_xml
        assert "Li(Ni₀.₆Co₀.₂Mn₀.₂)O₂" in doc_xml
        assert "Li₆PS₅Cl" in doc_xml
        assert "4.2 mAh/cm²" in doc_xml
        assert "NCM811" in doc_xml
        assert "H01M 10/0562" in doc_xml
        assert expected_formatted_quote in doc_xml

        # .html checks
        html_str = exported["html"]
        assert "LiFePO₄" in html_str
        assert "Li(Ni₀.₆Co₀.₂Mn₀.₂)O₂" in html_str
        assert "Li₆PS₅Cl" in html_str
        assert expected_formatted_quote in html_str

        # .xlsx checks via openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(exported["xlsx"]))
        ws_audit = wb["3_Reality_Audit"]
        headers = [cell.value for cell in ws_audit[1]]
        title_idx = headers.index("Manuscript Title")
        quote_idx = headers.index("Verbatim Evidence Quote")
        row_titles = [row[title_idx].value for row in ws_audit.iter_rows(min_row=2)]
        row_quotes = [row[quote_idx].value for row in ws_audit.iter_rows(min_row=2) if row[quote_idx].value]
        assert any("LiFePO₄" in (t or "") and "Li(Ni₀.₆Co₀.₂Mn₀.₂)O₂" in (t or "") for t in row_titles)
        assert expected_formatted_quote in row_quotes


# =============================================================================
# 3. End-to-End Headless Streamlit AppTest Walkthrough
# =============================================================================


class TestE2EStreamlitSmoke:
    def test_app_boot_bilingual_and_workspace_mode_switches(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=25).run()
        assert not at.exception
        assert at.session_state["lang"] == "en"
        assert at.session_state["workspace_mode"] == DEMO_QSE_ID
        assert len(at.session_state["lit_entries"]) >= 12
        assert len(at.session_state["reality_audits"]) == 4
        assert at.session_state["patent_summary"] is not None

        # Switch to 简体中文
        at.segmented_control(key="sidebar_lang_toggle").set_value("zh").run()
        assert not at.exception
        assert at.session_state["lang"] == "zh"

        # Switch to Demo SSB in 简体中文
        at.selectbox(key="sidebar_workspace_mode_zh").select(DEMO_SSB_ID).run()
        assert not at.exception
        assert at.session_state["workspace_mode"] == DEMO_SSB_ID
        assert at.session_state["active_track"] == TechTrack.SSB.value
        assert len(at.session_state["lit_entries"]) >= 12

        # Verify Unicode-formatted Li₆PS₅Cl appears in Tab 1 rendered markdown while NMC811 stays intact
        all_md = "\n".join(el.value for el in at.markdown)
        assert "Li₆PS₅Cl" in all_md
        assert "NMC₈₁₁" not in all_md
        assert "NCM₈₁₁" not in all_md

        # Switch to 繁體中文（香港） and verify SSB track renders cleanly in zh-HK
        at.segmented_control(key="sidebar_lang_toggle").set_value("zh-HK").run()
        assert not at.exception
        assert at.session_state["lang"] == "zh-HK"
        at.selectbox(key="sidebar_workspace_mode_zh-HK").select(DEMO_QSE_ID).run()
        assert not at.exception
        assert at.session_state["workspace_mode"] == DEMO_QSE_ID
        assert at.session_state["active_track"] == TechTrack.QSE_LMB.value

        # Switch back to English and then Custom Live Scouting Mode
        at.segmented_control(key="sidebar_lang_toggle").set_value("en").run()
        assert not at.exception
        at.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
        assert not at.exception
        assert at.session_state["workspace_mode"] == "custom"
        assert at.session_state["lit_entries"] == []
        assert at.session_state["reality_audits"] == []

    @pytest.mark.parametrize("bundle_id", [DEMO_QSE_ID, DEMO_SSB_ID])
    @pytest.mark.parametrize("lang", ["en", "zh", "zh-HK"])
    def test_all_four_tabs_render_cleanly_end_to_end(self, bundle_id: str, lang: str) -> None:
        def _render_all_tabs(bid: str, language: str) -> None:
            import streamlit as st
            from samples.demo_loader import load_demo_bundle
            from scouting.domain_config import get_default_benchmark_profile
            from ui.tab_brief import render_brief_tab
            from ui.tab_literature import render_literature_tab
            from ui.tab_patents import render_patents_tab
            from ui.tab_reality_audit import render_reality_audit_tab

            bundle = load_demo_bundle(bid, lang=language)
            track = bundle.meta.track
            profile = get_default_benchmark_profile(track)

            st.session_state["lang"] = language
            st.session_state["demo_loaded_id"] = bid
            st.session_state["lit_entries"] = list(bundle.literature_entries)
            st.session_state["lit_shortlist_ids"] = {
                e.paper.paper_id for e in bundle.shortlisted_entries
            }
            st.session_state["demo_fulltext_examples"] = list(bundle.fulltext_examples)
            st.session_state["reality_audits"] = list(bundle.reality_audits)
            st.session_state["patent_records"] = list(bundle.patent_records)
            st.session_state["patent_summary"] = bundle.patent_summary
            st.session_state["claim1_samples"] = list(bundle.claim1_samples)
            st.session_state["claim1_reviews"] = [s.review_card for s in bundle.claim1_samples]
            st.session_state["brief_payload"] = bundle.brief_payload

            render_literature_tab(lang=language, active_track=track, gemini_api_key="")
            render_reality_audit_tab(
                lang=language,
                active_track=track,
                benchmark_profile=profile,
                gemini_api_key="",
            )
            render_patents_tab(lang=language, active_track=track, gemini_api_key="")
            render_brief_tab(lang=language, active_track=track, benchmark_profile=profile)

        at = AppTest.from_function(_render_all_tabs, args=(bundle_id, lang)).run(timeout=25)
        assert not at.exception
        # Confirm all 4 tabs render theme-native ECharts (zero Plotly) and tables/editors present
        assert len(at.echarts_chart) >= 8
        assert len(at.get("plotly_chart")) == 0
        assert len(at.dataframe) >= 4
        assert len(at.data_editor) >= 1


# =============================================================================
# 4. Public Release Artifacts & Sample Briefs Hygiene
# =============================================================================


class TestPublicReleaseArtifacts:
    def test_readme_license_and_third_party_attributions_present(self) -> None:
        readme_en = REPO_ROOT / "README.md"
        readme_zh = REPO_ROOT / "README.zh-CN.md"
        readme_hk = REPO_ROOT / "README.zh-HK.md"
        root_license = REPO_ROOT / "LICENSE"
        tp_dir = REPO_ROOT / "third_party_licenses"

        assert readme_en.is_file() and len(readme_en.read_text(encoding="utf-8")) > 1000
        assert readme_zh.is_file() and len(readme_zh.read_text(encoding="utf-8")) > 800
        assert readme_hk.is_file() and len(readme_hk.read_text(encoding="utf-8")) > 800
        assert root_license.is_file() and "MIT License" in root_license.read_text(encoding="utf-8")

        expected_licenses = [
            "PaperQA2-LICENSE.txt",
            "LeMat-Synth-LICENSE.txt",
            "pdfplumber-LICENSE.txt",
            "rapidfuzz-LICENSE.txt",
        ]
        for fname in expected_licenses:
            fpath = tp_dir / fname
            assert fpath.is_file(), f"Missing third-party license file: {fpath}"
            assert len(fpath.read_text(encoding="utf-8").strip()) > 200

        # Public READMEs must remain strictly company-agnostic & free of private plan paths
        for doc in (readme_en, readme_zh, readme_hk):
            body = doc.read_text(encoding="utf-8")
            assert "li_ion_tech_scouting_validation_platform_upgrade_plan" not in body
            assert "AIzaSy" not in body
            assert "demo_staging" not in body
            assert "bilingual" not in body.lower()
            assert "双语" not in body
            assert "雙語" not in body

    def test_generated_sample_scouting_briefs_valid(self) -> None:
        expected_briefs = [
            REPO_ROOT / "samples" / "demo_qse_executive_scouting_brief.docx",
            REPO_ROOT / "samples" / "demo_qse_executive_scouting_brief.html",
            REPO_ROOT / "samples" / "demo_ssb_executive_scouting_brief.docx",
            REPO_ROOT / "samples" / "demo_ssb_executive_scouting_brief.html",
        ]
        for brief_path in expected_briefs:
            assert brief_path.is_file(), f"Missing sample brief: {brief_path}"
            assert brief_path.stat().st_size > 4000
            if brief_path.suffix == ".docx":
                with zipfile.ZipFile(brief_path) as zf:
                    doc_xml = zf.read("word/document.xml").decode("utf-8")
                    ET.fromstring(doc_xml)
                    assert "Li-Scout" in doc_xml
            elif brief_path.suffix == ".html":
                html_text = brief_path.read_text(encoding="utf-8")
                assert html_text.startswith("<!DOCTYPE html>")
                assert "Li-Scout" in html_text
