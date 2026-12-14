"""
Headless `AppTest` behavioral tests and unit checks for the Li-Scout App Shell
& Core UI Layer (Task T14i: U-02, U-07, U-08, U-09, U-10, U-17, U-18).

Verifies:
- U-07: Native dual Light/Dark `.streamlit/config.toml` and minimal, tightly-scoped
  `ui/styles.py` with zero `unsafe_allow_javascript`, zero dead classes, and zero
  global `!important` / `div[data-baseweb="popover"]` / `opacity: 1` overrides.
- U-02: Toggling `EN <-> 简体中文 <-> 繁體中文（香港）` stays on active Tabs 2, 3, and 4 instead of
  snapping back to Tab 1.
- U-08: Gemini API popover banner, sidebar Workspace Summary KPIs, and top-header
  Shortlist badge update on the exact same rerun (zero 1-rerun lag).
- U-09: Workspace mode switches (Demo QSE <-> Demo SSB <-> Custom) and Custom reset
  clear all Tab 1–4 filter, pagination, Claim 1 draft, and Tab 4 `t4_sim_*` keys.
- U-10: `_load_cached_demo_bundle` sets `max_entries=8` and `hydrate_demo_workspace`
  re-audits cached metrics via `sync_audits_to_profile()` without re-reading disk.
- U-17: Shared `ui/widgets.py` helpers (`lang_selectbox`, `lang_segmented_control`,
  `lang_pills_multi`, `escape_badge_text`) preserve selections across language toggles.
- U-18: Concise language-neutral `page_title="Li-Scout"` and zero deprecated APIs.
"""

from __future__ import annotations

import ast
import tomllib
from pathlib import Path
from unittest.mock import patch

import pytest
from streamlit.testing.v1 import AppTest

import app as app_module
from localization import LANGUAGE_LABELS, SUPPORTED_LANGUAGES, TRANSLATIONS, get_text
from models import PaperRecord, TechTrack
from samples.demo_loader import DEMO_QSE_ID, DEMO_SSB_ID
from scouting.search import SearchResult
from ui import styles as styles_module
from ui.widgets import escape_badge_text

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_PATH = str(REPO_ROOT / "app.py")
CONFIG_TOML_PATH = REPO_ROOT / ".streamlit" / "config.toml"


# =============================================================================
# 1. U-07 & U-18: Native Theme Config, Clean CSS, and Shell Hygiene
# =============================================================================


class TestThemeConfigAndStyleHygiene:
    def test_native_streamlit_config_toml_dual_light_dark(self) -> None:
        assert CONFIG_TOML_PATH.is_file(), "Missing native .streamlit/config.toml"
        cfg = tomllib.loads(CONFIG_TOML_PATH.read_text(encoding="utf-8"))

        theme = cfg["theme"]
        assert theme["showWidgetBorder"] is True
        assert theme["showSidebarBorder"] is True
        assert isinstance(theme["paddingTop"], str)
        assert isinstance(theme["paddingBottom"], str)

        for mode in ("light", "dark"):
            section = theme[mode]
            for required_key in (
                "primaryColor",
                "backgroundColor",
                "secondaryBackgroundColor",
                "textColor",
                "borderColor",
                "chartCategoricalColors",
                "chartSequentialColors",
            ):
                assert required_key in section, f"Missing theme.{mode}.{required_key}"
            assert len(section["chartSequentialColors"]) == 10
            assert "sidebar" in section
            assert "backgroundColor" in section["sidebar"]
            assert "textColor" in section["sidebar"]

        # Never enable the agent API in committed config.toml
        assert not cfg.get("server", {}).get("enableAgentApi", False)

    def test_styles_py_has_zero_js_polling_dead_classes_or_broken_overrides(self) -> None:
        src = (REPO_ROOT / "ui" / "styles.py").read_text(encoding="utf-8")
        assert "unsafe_allow_javascript" not in src
        assert "setInterval" not in src
        assert "_THEME_SYNC_SCRIPT" not in src
        assert "def render_badge" not in src
        assert not hasattr(styles_module, "render_badge")
        assert not hasattr(styles_module, "VALID_BADGE_VARIANTS")

        css = styles_module.CUSTOM_CSS
        assert 'ul[data-testid="stSelectboxVirtualDropdown"]' in css
        for forbidden in (
            "!important",
            "[data-theme=",
            'div[data-baseweb="popover"]',
            "opacity: 1",
            "overflow-wrap: anywhere",
            ".metric-card",
            ".badge-tag",
            ".literature-paper-card",
            ".stage1-card",
            ".callout-box",
            ".sidebar-credits-box",
        ):
            assert forbidden not in css, f"Forbidden CSS pattern still present: {forbidden}"

        # Runtime check: rendered st.html blocks contain zero scripts or data-theme rules
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        assert not at.exception
        html_blob = "\n".join(el.value for el in at.html)
        assert "stSelectboxVirtualDropdown" in html_blob
        assert "<script" not in html_blob.lower()
        assert "setInterval" not in html_blob
        assert "data-theme" not in html_blob

    def test_shell_modules_use_concise_page_title_and_zero_deprecated_apis(self) -> None:
        app_src = (REPO_ROOT / "app.py").read_text(encoding="utf-8")
        assert 'page_title="Li-Scout"' in app_src

        for rel in ("app.py", "ui/styles.py", "ui/widgets.py"):
            body = (REPO_ROOT / rel).read_text(encoding="utf-8")
            for deprecated in (
                "use_container_width",
                "unsafe_allow_html",
                "unsafe_allow_javascript",
                "st.radio(",
                "st.experimental_rerun",
            ):
                assert deprecated not in body, f"Deprecated API {deprecated!r} found in {rel}"


# =============================================================================
# 2. U-02: Language Toggle Preserves Active Tab (Tabs 2, 3, and 4)
# =============================================================================


class TestActiveTabPersistenceAcrossLanguageToggle:
    @pytest.mark.parametrize(
        ("tab_idx", "tab_key_en", "tab_key_zh", "tab_key_hk"),
        [
            (1, "t2_status_filter_en", "t2_status_filter_zh", "t2_status_filter_zh-HK"),
            (2, "t3_category_filter_en", "t3_category_filter_zh", "t3_category_filter_zh-HK"),
            (3, "t4_stage_filter_en", "t4_stage_filter_zh", "t4_stage_filter_zh-HK"),
        ],
    )
    def test_trilingual_toggle_stays_on_tabs_2_to_4(
        self, tab_idx: int, tab_key_en: str, tab_key_zh: str, tab_key_hk: str
    ) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=25).run()
        assert not at.exception
        assert at.session_state["active_tab_idx"] == 0

        # Navigate to the target tab in English
        en_label = get_text(app_module.TAB_LABEL_KEYS[tab_idx], "en")
        at.session_state["main_tabs_en"] = en_label
        at.run()
        assert not at.exception
        assert at.session_state["active_tab_idx"] == tab_idx
        assert tab_key_en in at.session_state

        # Toggle EN -> 简体中文 and verify we remain on the exact same tab
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("zh").run()
        assert not at.exception
        assert at.session_state["lang"] == "zh"
        assert at.session_state["active_tab_idx"] == tab_idx
        zh_label = get_text(app_module.TAB_LABEL_KEYS[tab_idx], "zh")
        assert at.session_state["main_tabs_zh"] == zh_label
        assert tab_key_zh in at.session_state

        # Toggle 简体中文 -> 繁體中文（香港） and verify we remain on the exact same tab
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("zh-HK").run()
        assert not at.exception
        assert at.session_state["lang"] == "zh-HK"
        assert at.session_state["active_tab_idx"] == tab_idx
        hk_label = get_text(app_module.TAB_LABEL_KEYS[tab_idx], "zh-HK")
        assert at.session_state["main_tabs_zh-HK"] == hk_label
        assert tab_key_hk in at.session_state

        # Toggle 繁體中文（香港） -> EN and verify we still remain on the exact same tab
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("en").run()
        assert not at.exception
        assert at.session_state["lang"] == "en"
        assert at.session_state["active_tab_idx"] == tab_idx
        assert at.session_state["main_tabs_en"] == en_label
        assert tab_key_en in at.session_state

    def test_three_language_switcher_options_labels_state_and_deselect_guard(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=25).run()
        assert not at.exception

        lang_ctrl = at.sidebar.segmented_control(key="sidebar_lang_toggle")
        assert lang_ctrl.proto.label == "Language / 语言 / 語言"
        assert list(lang_ctrl.options) == [
            LANGUAGE_LABELS[code] for code in SUPPORTED_LANGUAGES
        ]

        # Change sidebar track and Gemini model selection before switching languages
        at.sidebar.selectbox(key="sidebar_active_track_en").select(TechTrack.SSB).run()
        at.sidebar.selectbox(key="sidebar_gemini_model_choice_en").select("gemini-4-hydrogen").run()
        assert not at.exception
        initial_shortlist = set(at.session_state["lit_shortlist_ids"])

        # Switch EN -> zh
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("zh").run()
        assert not at.exception
        assert at.session_state["lang"] == "zh"
        assert at.sidebar.segmented_control(key="sidebar_lang_toggle").proto.label == "语言 / Language"
        assert at.title[0].value == get_text("app_title", "zh")
        assert at.session_state["active_track"] == TechTrack.SSB.value
        assert at.sidebar.selectbox(key="sidebar_active_track_zh").value == TechTrack.SSB
        assert at.sidebar.selectbox(key="sidebar_gemini_model_choice_zh").value == "gemini-4-hydrogen"
        assert set(at.session_state["lit_shortlist_ids"]) == initial_shortlist

        # Switch zh -> zh-HK
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("zh-HK").run()
        assert not at.exception
        assert at.session_state["lang"] == "zh-HK"
        assert at.sidebar.segmented_control(key="sidebar_lang_toggle").proto.label == "語言 / Language"
        assert at.title[0].value == get_text("app_title", "zh-HK")
        assert at.session_state["active_track"] == TechTrack.SSB.value
        assert at.sidebar.selectbox(key="sidebar_active_track_zh-HK").value == TechTrack.SSB
        assert at.sidebar.selectbox(key="sidebar_gemini_model_choice_zh-HK").value == "gemini-4-hydrogen"
        assert set(at.session_state["lit_shortlist_ids"]) == initial_shortlist

        # Guard against deselecting the active pill while on zh-HK
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value(None).run()
        assert not at.exception
        assert at.session_state["lang"] == "zh-HK"
        assert at.sidebar.segmented_control(key="sidebar_lang_toggle").value == "zh-HK"


# =============================================================================
# 3. U-08: Same-Rerun Freshness for Gemini Popover, Sidebar KPIs & Header Badge
# =============================================================================


class TestSameRerunFreshness:
    def test_gemini_popover_banner_and_caption_update_on_same_rerun(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=20)
        at.session_state["gemini_api_key"] = ""
        at.session_state["sidebar_gemini_key_input"] = ""
        at.run()
        assert not at.exception

        # Initially offline: info banner inside popover, zero success or warning banners in sidebar
        assert len(at.sidebar.info) == 1
        assert len(at.sidebar.success) == 0
        assert len(at.sidebar.warning) == 0
        assert "Offline mode" in at.sidebar.info[0].value

        # Enter an AQ.-prefixed Google AI Studio key + press Enter:
        # neutral "API key saved" confirmation only, no format warning, no "Online AI mode active"
        aq_key = "AQ." + ("B" * 40)
        at.sidebar.text_input(key="sidebar_gemini_key_input").set_value(aq_key).run()
        assert not at.exception
        assert at.session_state["gemini_api_key"] == aq_key
        assert len(at.sidebar.success) == 0
        assert len(at.sidebar.warning) == 0
        assert len(at.sidebar.info) == 1
        assert at.sidebar.info[0].value == "API key saved"
        default_model = at.session_state["gemini_model"]
        assert any(
            "API key saved" in cap.value and default_model in cap.value
            for cap in at.sidebar.caption
        )
        all_sidebar_text = "\n".join(
            [el.value for el in at.sidebar.info]
            + [el.value for el in at.sidebar.success]
            + [el.value for el in at.sidebar.warning]
            + [el.value for el in at.sidebar.caption]
        )
        assert "Unusual key format" not in all_sidebar_text
        assert "Online AI mode active" not in all_sidebar_text

        # Enter an arbitrary short key and click Save: still neutral "API key saved", no format warning
        at.sidebar.text_input(key="sidebar_gemini_key_input").set_value("short-test-key").run()
        at.sidebar.button(key="sidebar_save_api_key_btn").click().run()
        assert not at.exception
        assert at.session_state["gemini_api_key"] == "short-test-key"
        assert len(at.sidebar.warning) == 0
        assert len(at.sidebar.success) == 0
        assert at.sidebar.info[0].value == "API key saved"
        assert any("API key saved" in toast.value for toast in at.toast)

        # Enter a legacy AIza key -> same neutral confirmation
        legacy_key = "AIza" + ("A" * 35)
        at.sidebar.text_input(key="sidebar_gemini_key_input").set_value(legacy_key).run()
        assert not at.exception
        assert at.session_state["gemini_api_key"] == legacy_key
        assert len(at.sidebar.warning) == 0
        assert len(at.sidebar.success) == 0
        assert at.sidebar.info[0].value == "API key saved"

        # Switch preset model -> sidebar caption updates on same rerun
        at.sidebar.selectbox(key="sidebar_gemini_model_choice_en").select("gemini-4-hydrogen").run()
        assert not at.exception
        assert at.session_state["gemini_model"] == "gemini-4-hydrogen"
        assert any(
            "API key saved" in cap.value and "gemini-4-hydrogen" in cap.value
            for cap in at.sidebar.caption
        )

        # Switch to custom model ID -> sidebar caption updates on same rerun
        at.sidebar.selectbox(key="sidebar_gemini_model_choice_en").select("custom").run()
        assert not at.exception
        at.sidebar.text_input(key="gemini_custom_model_id").set_value("gemini-2.5-pro").run()
        assert not at.exception
        assert at.session_state["gemini_model"] == "gemini-2.5-pro"
        assert any(
            "API key saved" in cap.value and "gemini-2.5-pro" in cap.value
            for cap in at.sidebar.caption
        )

        # Clear key -> same rerun returns to offline info banner and offline caption
        at.sidebar.button(key="sidebar_clear_api_key_btn").click().run()
        assert not at.exception
        assert at.session_state["gemini_api_key"] == ""
        assert len(at.sidebar.success) == 0
        assert len(at.sidebar.warning) == 0
        assert len(at.sidebar.info) == 1
        assert "Offline mode" in at.sidebar.info[0].value
        assert any("Offline rule-based mode" in cap.value for cap in at.sidebar.caption)

    def test_openalex_api_key_popover_save_clear_trilingual_and_gemini_coexistence(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # 1. _read_initial_openalex_key reads local env ONLY and NEVER reads st.secrets
        monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        with patch.object(app_module.st, "secrets", {"OPENALEX_API_KEY": "owner-secret-key"}):
            assert app_module._read_initial_openalex_key() == ""
        monkeypatch.setenv("OPENALEX_API_KEY", "  local-env-oa-key  ")
        assert app_module._read_initial_openalex_key() == "local-env-oa-key"
        monkeypatch.delenv("OPENALEX_API_KEY", raising=False)

        # 2. Boot cleanly with neither key saved
        at = AppTest.from_file(APP_PATH, default_timeout=20)
        at.session_state["gemini_api_key"] = ""
        at.session_state["sidebar_gemini_key_input"] = ""
        at.session_state["openalex_api_key"] = ""
        at.session_state["sidebar_openalex_key_input"] = ""
        at.run()
        assert not at.exception

        popover = at.sidebar.get("popover")[0]
        assert popover.proto.popover.label == get_text("sidebar_api_header", "en")
        assert popover.proto.popover.label == "API Keys (Optional)"

        # Both external key link buttons exist in the sidebar popover
        sidebar_link_urls = [lb.url for lb in at.sidebar.link_button]
        assert app_module.GOOGLE_AI_STUDIO_KEY_URL in sidebar_link_urls
        assert app_module.OPENALEX_API_KEY_URL in sidebar_link_urls
        assert "https://openalex.org/rest-api" in sidebar_link_urls
        assert any(
            get_text("sidebar_api_security_notice", "en") in cap.value
            for cap in at.sidebar.caption
        )
        assert at.sidebar.button(key="sidebar_clear_openalex_key_btn").disabled is True

        # 3. Save an OpenAlex key alone -> popover label & status caption update on SAME rerun
        oa_key = "oa-session-key-1234567890"
        at.sidebar.text_input(key="sidebar_openalex_key_input").set_value(oa_key).run()
        at.sidebar.button(key="sidebar_save_openalex_key_btn").click().run()
        assert not at.exception
        assert at.session_state["openalex_api_key"] == oa_key
        assert at.session_state["gemini_api_key"] == ""
        assert at.sidebar.get("popover")[0].proto.popover.label == "API Keys (Saved)"
        assert at.sidebar.button(key="sidebar_clear_openalex_key_btn").disabled is False
        assert any(
            get_text("sidebar_api_openalex_saved_toast", "en") in toast.value
            for toast in at.toast
        )
        assert any(
            get_text("sidebar_api_status_offline_with_openalex", "en") in cap.value
            for cap in at.sidebar.caption
        )
        # Gemini offline info banner remains intact without breaking Gemini flow
        assert len(at.sidebar.info) == 1
        assert "Offline mode" in at.sidebar.info[0].value

        # 4. Also save a Gemini key -> both keys coexist cleanly
        gemini_key = "AQ." + ("C" * 36)
        at.sidebar.text_input(key="sidebar_gemini_key_input").set_value(gemini_key).run()
        assert not at.exception
        assert at.session_state["gemini_api_key"] == gemini_key
        assert at.session_state["openalex_api_key"] == oa_key
        assert at.sidebar.get("popover")[0].proto.popover.label == "API Keys (Saved)"
        assert at.sidebar.info[0].value == "API key saved"
        active_model = at.session_state["gemini_model"]
        assert any(
            get_text("sidebar_api_status_live_with_openalex", "en", model=active_model)
            in cap.value
            for cap in at.sidebar.caption
        )

        # 5. Switch languages EN -> zh -> zh-HK and verify trilingual labels & key persistence
        for lang_code in ("zh", "zh-HK"):
            at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value(lang_code).run()
            assert not at.exception
            assert at.session_state["gemini_api_key"] == gemini_key
            assert at.session_state["openalex_api_key"] == oa_key
            assert at.sidebar.get("popover")[0].proto.popover.label == get_text(
                "sidebar_api_header_active", lang_code
            )
            assert at.sidebar.text_input(key="sidebar_openalex_key_input").label == get_text(
                "sidebar_api_openalex_input_label", lang_code
            )
            assert any(
                lb.value == get_text("sidebar_api_openalex_get_free_key", lang_code)
                and lb.url == "https://openalex.org/rest-api"
                for lb in at.sidebar.link_button
            )
            assert any(
                get_text("sidebar_api_status_live_with_openalex", lang_code, model=active_model)
                in cap.value
                for cap in at.sidebar.caption
            )
            assert any(
                get_text("sidebar_api_security_notice", lang_code) in cap.value
                for cap in at.sidebar.caption
            )

        # 6. Clear OpenAlex key in zh-HK -> Gemini key remains active and popover stays Saved
        at.sidebar.button(key="sidebar_clear_openalex_key_btn").click().run()
        assert not at.exception
        assert at.session_state["openalex_api_key"] == ""
        assert at.session_state["gemini_api_key"] == gemini_key
        assert any(
            get_text("sidebar_api_openalex_cleared_toast", "zh-HK") in toast.value
            for toast in at.toast
        )
        assert at.sidebar.get("popover")[0].proto.popover.label == get_text(
            "sidebar_api_header_active", "zh-HK"
        )
        assert any(
            get_text("sidebar_api_status_live", "zh-HK", model=active_model) in cap.value
            for cap in at.sidebar.caption
        )

        # 7. Switch to zh, save OpenAlex key again, then clear Gemini key -> OpenAlex stays active
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("zh").run()
        assert not at.exception
        at.sidebar.text_input(key="sidebar_openalex_key_input").set_value(oa_key).run()
        at.sidebar.button(key="sidebar_save_openalex_key_btn").click().run()
        assert not at.exception
        assert any(
            get_text("sidebar_api_openalex_saved_toast", "zh") in toast.value
            for toast in at.toast
        )
        at.sidebar.button(key="sidebar_clear_api_key_btn").click().run()
        assert not at.exception
        assert at.session_state["gemini_api_key"] == ""
        assert at.session_state["openalex_api_key"] == oa_key
        assert at.sidebar.get("popover")[0].proto.popover.label == get_text(
            "sidebar_api_header_active", "zh"
        )
        assert any(
            get_text("sidebar_api_status_offline_with_openalex", "zh") in cap.value
            for cap in at.sidebar.caption
        )

        # 8. Switch back to EN and clear OpenAlex key -> returns to Optional & Offline (no key)
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("en").run()
        assert not at.exception
        at.sidebar.button(key="sidebar_clear_openalex_key_btn").click().run()
        assert not at.exception
        assert at.session_state["openalex_api_key"] == ""
        assert at.sidebar.get("popover")[0].proto.popover.label == "API Keys (Optional)"
        assert any(
            get_text("sidebar_api_status_offline", "en") in cap.value
            for cap in at.sidebar.caption
        )

    def test_sidebar_kpis_and_header_shortlist_badge_sync_on_same_rerun(self) -> None:
        # 1. Tab 1 card shortlist toggle immediately refreshes both header badge & sidebar KPI
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        assert not at.exception
        initial_sl = len(at.session_state["lit_shortlist_ids"])
        assert at.sidebar.metric[1].value == str(initial_sl)
        assert any(f"Shortlisted: {initial_sl}" in md.value for md in at.main.markdown)

        first_pid = at.session_state["lit_entries"][0].paper.paper_id
        toggle_widget = at.toggle(key=f"t1_sl_{first_pid}")
        toggle_widget.set_value(not toggle_widget.value).run()
        assert not at.exception
        updated_sl = len(at.session_state["lit_shortlist_ids"])
        assert updated_sl != initial_sl
        assert at.sidebar.metric[1].value == str(updated_sl)
        assert any(f"Shortlisted: {updated_sl}" in md.value for md in at.main.markdown)

        # 2. Tab 1 Custom Phase A search immediately updates sidebar paper count on same rerun
        sample_papers = [
            PaperRecord(
                paper_id="W8801",
                title="Gel Polymer Electrolyte Test Paper 1",
                authors=["A. Author"],
                last_author_pi="A. Author",
                institutions=["Test Institute"],
                countries=["US"],
                year=2025,
                venue="Joule",
                abstract="Gel polymer electrolyte study.",
                citation_count=12,
            ),
            PaperRecord(
                paper_id="W8802",
                title="Gel Polymer Electrolyte Test Paper 2",
                authors=["B. Author"],
                last_author_pi="B. Author",
                institutions=["Test Lab"],
                countries=["DE"],
                year=2026,
                venue="Nature Energy",
                abstract="In-situ polymerization study.",
                citation_count=8,
            ),
        ]
        mock_result = SearchResult(
            papers=sample_papers,
            next_cursor=None,
            total_available=2,
            resolved_sources={},
            source_api="openalex",
        )
        with patch("scouting.search.FrontierSearchClient.search_papers", return_value=mock_result):
            at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
            assert not at.exception
            assert at.sidebar.metric[0].value == "0"
            at.text_input(key="t1_keywords").set_value("gel polymer").run()
            at.button(key="t1_fetch_btn").click().run()
            assert not at.exception
            assert len(at.session_state["lit_entries"]) == 2
            assert at.sidebar.metric[0].value == "2"

        # 3. Tab 3 Demo Load in Custom mode immediately updates sidebar patent family KPI
        at.session_state["main_tabs_en"] = get_text(app_module.TAB_LABEL_KEYS[2], "en")
        at.run()
        assert not at.exception
        assert at.sidebar.metric[3].value == "0"

        at.button(key="t3_load_demo_qse_btn").click().run()
        assert not at.exception
        qse_fams = at.session_state["patent_summary"].unique_family_count
        assert qse_fams > 0
        assert at.sidebar.metric[3].value == str(qse_fams)

        at.button(key="t3_load_demo_ssb_btn").click().run()
        assert not at.exception
        ssb_fams = at.session_state["patent_summary"].unique_family_count
        assert ssb_fams > 0 and ssb_fams != qse_fams
        assert at.sidebar.metric[3].value == str(ssb_fams)


# =============================================================================
# 4. U-09: Workspace Switch & Custom Reset Clear All Tab 1–4 Filters & Drafts
# =============================================================================


class TestWorkspaceResetHygiene:
    @staticmethod
    def _seed_dirty_filters_and_drafts(at: AppTest) -> None:
        dirty = {
            "t1_filter_text": "sub-zero",
            "t1_filter_min_score": 4.0,
            "t1_filter_shortlist_only": True,
            "t1_filter_sort": "citations",
            "t1_filter_sort_en": "citations",
            "t1_cards_pagination": 2,
            "t2_status_filter": "lab_gap",
            "t2_status_filter_en": "lab_gap",
            "t2_status_filter_zh": "lab_gap",
            "t2_status_filter_zh-HK": "lab_gap",
            "t3_family_search": "sulfide",
            "t3_category_filter": "electrolyte",
            "t3_category_filter_en": "electrolyte",
            "t3_crossover_shortlist_only": True,
            "t3_heatmap_top_n": 8,
            "t3_claim1_pub_input": "US1234567B2",
            "t3_claim1_assignee_input": "Example Corp",
            "t3_claim1_text_input": "1. A solid-state cell comprising...",
            "t4_sim_cold_enable": True,
            "t4_sim_cold_temp": -40.0,
            "t4_sim_areal_loading": 6.5,
            "t4_sim_stack_pressure": 15.0,
            "t4_sim_cycles": 800,
        }
        for key, val in dirty.items():
            at.session_state[key] = val

    @staticmethod
    def _assert_filters_and_drafts_clean(at: AppTest) -> None:
        assert at.session_state.get("t1_filter_text", "") == ""
        assert at.session_state.get("t1_filter_min_score", 0.0) == 0.0
        assert at.session_state.get("t1_filter_shortlist_only", False) is False
        assert at.session_state.get("t1_filter_sort", "relevance") == "relevance"
        assert at.session_state.get("t1_cards_pagination", 1) == 1
        assert "t2_status_filter" not in at.session_state
        assert "t2_status_filter_en" not in at.session_state
        assert "t2_status_filter_zh" not in at.session_state
        assert "t2_status_filter_zh-HK" not in at.session_state
        assert "t3_family_search" not in at.session_state
        assert "t3_category_filter" not in at.session_state
        assert "t3_category_filter_en" not in at.session_state
        assert "t3_crossover_shortlist_only" not in at.session_state
        assert "t3_heatmap_top_n" not in at.session_state
        assert "t3_claim1_pub_input" not in at.session_state
        assert "t3_claim1_assignee_input" not in at.session_state
        assert "t3_claim1_text_input" not in at.session_state
        for key in list(at.session_state.keys()):
            if isinstance(key, str) and key.startswith("t4_sim_"):
                raise AssertionError(f"Stale Tab 4 simulator key survived workspace reset: {key}")

    def test_workspace_switches_and_custom_clear_reset_all_tab_filters_and_drafts(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=25).run()
        assert not at.exception

        # Demo QSE -> Demo SSB
        self._seed_dirty_filters_and_drafts(at)
        at.sidebar.selectbox(key="sidebar_workspace_mode_en").select(DEMO_SSB_ID).run()
        assert not at.exception
        assert at.session_state["workspace_mode"] == DEMO_SSB_ID
        self._assert_filters_and_drafts_clean(at)

        # Demo SSB -> Custom
        self._seed_dirty_filters_and_drafts(at)
        at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
        assert not at.exception
        assert at.session_state["workspace_mode"] == "custom"
        self._assert_filters_and_drafts_clean(at)

        # Explicit "Reset / Clear Custom Workspace" button
        self._seed_dirty_filters_and_drafts(at)
        at.sidebar.button(key="sidebar_reset_custom_btn").click().run()
        assert not at.exception
        self._assert_filters_and_drafts_clean(at)


# =============================================================================
# 5. U-10: Demo Bundle Cache Bounds & Zero Disk Re-Read on Hydration
# =============================================================================


class TestDemoCacheEfficiency:
    def test_demo_bundle_cache_declares_max_entries_and_avoids_disk_reread(self) -> None:
        app_tree = ast.parse((REPO_ROOT / "app.py").read_text(encoding="utf-8"))
        cache_fn = next(
            node
            for node in app_tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "_load_cached_demo_bundle"
        )
        max_entries_vals = [
            kw.value.value
            for dec in cache_fn.decorator_list
            if isinstance(dec, ast.Call)
            for kw in dec.keywords
            if kw.arg == "max_entries" and isinstance(kw.value, ast.Constant)
        ]
        assert max_entries_vals == [8]

        # Warm the cache for QSE & SSB via normal app runs
        at = AppTest.from_file(APP_PATH, default_timeout=25).run()
        assert not at.exception
        at.sidebar.selectbox(key="sidebar_workspace_mode_en").select(DEMO_SSB_ID).run()
        assert not at.exception

        # Edit a QSE benchmark threshold, then switch back to cached QSE while blocking disk re-read
        at.sidebar.selectbox(key="sidebar_workspace_mode_en").select(DEMO_QSE_ID).run()
        assert not at.exception
        at.sidebar.number_input(key="bench_qse_lmb_areal_loading_practical_min").set_value(4.5).run()
        assert not at.exception

        with patch(
            "samples.demo_loader.load_demo_fulltext_examples",
            side_effect=AssertionError("Should reuse cached bundle metrics, not re-read disk"),
        ):
            at.sidebar.selectbox(key="sidebar_workspace_mode_en").select(DEMO_SSB_ID).run()
            assert not at.exception
            at.sidebar.selectbox(key="sidebar_workspace_mode_en").select(DEMO_QSE_ID).run()
            assert not at.exception

        # Cached examples were still re-audited against the edited 4.5 mAh/cm2 threshold
        audits = at.session_state["reality_audits"]
        assert len(audits) == 4
        assert all(r.benchmark_profile.areal_loading_practical_min == 4.5 for r in audits)


# =============================================================================
# 6. U-17: Shared Language-Aware Widget Helpers (`ui/widgets.py`)
# =============================================================================


class TestSharedWidgetHelpers:
    def test_escape_badge_text(self) -> None:
        assert escape_badge_text("NCM811 [4.2 mAh/cm²]") == r"NCM811 \[4.2 mAh/cm²\]"
        assert escape_badge_text("Plain text") == "Plain text"
        assert escape_badge_text(42) == "42"

    def test_lang_widgets_preserve_values_across_language_switches(self) -> None:
        def _widget_script() -> None:
            import streamlit as st
            from ui.widgets import (
                lang_pills_multi,
                lang_segmented_control,
                lang_selectbox,
            )

            st.session_state.setdefault("lang", "en")
            lang = st.segmented_control(
                "Language",
                ["en", "zh", "zh-HK"],
                key="lang_switch",
                default=st.session_state["lang"],
            )
            if lang in ("en", "zh", "zh-HK"):
                st.session_state["lang"] = lang
            lang = st.session_state["lang"]

            sel = lang_selectbox(
                "Sort" if lang == "en" else "排序",
                ["relevance", "citations", "year"],
                canonical_key="demo_sort",
                lang=lang,
                format_func=lambda v: f"{lang}:{v}",
                default="relevance",
                persist_state="session",
            )
            seg = lang_segmented_control(
                "View" if lang == "en" else ("视图" if lang == "zh" else "檢視"),
                ["cards", "table"],
                canonical_key="demo_view",
                lang=lang,
                format_func=lambda v: f"{lang}:{v}",
                default="cards",
                persist_state="session",
            )
            pills = lang_pills_multi(
                "Tags" if lang == "en" else ("标签" if lang == "zh" else "標籤"),
                ["a", "b", "c"],
                canonical_key="demo_tags",
                lang=lang,
                format_func=lambda v: f"{lang}:{v}",
                default=["a"],
                persist_state="session",
            )
            st.write(f"{sel}|{seg}|{','.join(pills)}")

        at = AppTest.from_function(_widget_script).run(timeout=15)
        assert not at.exception
        assert at.markdown[0].value == "relevance|cards|a"

        # Change all three controls in EN
        at.selectbox(key="demo_sort_en").select("citations").run()
        at.segmented_control(key="demo_view_en").set_value("table").run()
        at.pills(key="demo_tags_en").set_value(["b", "c"]).run()
        assert not at.exception
        assert at.markdown[0].value == "citations|table|b,c"

        # Toggle to ZH and verify all values carry over cleanly with ZH keys
        at.segmented_control(key="lang_switch").set_value("zh").run()
        assert not at.exception
        assert at.selectbox(key="demo_sort_zh").value == "citations"
        assert at.segmented_control(key="demo_view_zh").value == "table"
        assert set(at.pills(key="demo_tags_zh").value) == {"b", "c"}
        assert at.markdown[0].value == "citations|table|b,c"

        # Toggle to ZH-HK and verify all values carry over cleanly with ZH-HK keys
        at.segmented_control(key="lang_switch").set_value("zh-HK").run()
        assert not at.exception
        assert at.selectbox(key="demo_sort_zh-HK").value == "citations"
        assert at.segmented_control(key="demo_view_zh-HK").value == "table"
        assert set(at.pills(key="demo_tags_zh-HK").value) == {"b", "c"}
        assert at.markdown[0].value == "citations|table|b,c"

        # Attempt to deselect segmented_control -> guard restores canonical value
        at.segmented_control(key="demo_view_zh-HK").set_value(None).run()
        assert not at.exception
        assert at.session_state["demo_view"] == "table"
        assert at.segmented_control(key="demo_view_zh-HK").value == "table"

    def test_lang_selectbox_rejects_empty_options(self) -> None:
        def _empty_script() -> None:
            from ui.widgets import lang_selectbox

            lang_selectbox("Empty", [], canonical_key="empty_sel", lang="en")

        at = AppTest.from_function(_empty_script).run(timeout=10)
        assert at.exception
        assert "at least one element" in str(at.exception[0].message)

    def test_render_table_double_click_hint_localizes_via_session_state_and_explicit_lang(self) -> None:
        def _hint_script() -> None:
            import streamlit as st
            from ui.widgets import render_table_double_click_hint

            st.session_state.setdefault("lang", "en")
            render_table_double_click_hint()
            render_table_double_click_hint(lang="zh-HK")

        at = AppTest.from_function(_hint_script).run(timeout=10)
        assert not at.exception
        assert at.caption[0].value == f":material/info: {get_text('common_table_double_click_hint', 'en')}"
        assert at.caption[1].value == f":material/info: {get_text('common_table_double_click_hint', 'zh-HK')}"

        for lang_code in ("zh", "zh-HK"):
            at.session_state["lang"] = lang_code
            at.run(timeout=10)
            assert not at.exception
            assert (
                at.caption[0].value
                == f":material/info: {get_text('common_table_double_click_hint', lang_code)}"
            )


# =============================================================================
# 7. Persistent Expander Helper & Sidebar Benchmarks Expander Persistence
# =============================================================================


class TestPersistentExpanders:
    def test_persistent_expander_helper_callbacks_dynamic_label_and_unmount(self) -> None:
        def _exp_script() -> None:
            import streamlit as st
            from ui.widgets import persistent_expander

            st.session_state.setdefault("label_ver", 1)
            st.session_state.setdefault("mounted", True)
            if st.session_state["mounted"]:
                exp_open = persistent_expander(
                    f"Dynamic Panel v{st.session_state['label_ver']}",
                    key="demo_dyn_exp",
                    default_expanded=True,
                )
                if exp_open.open:
                    with exp_open:
                        st.caption("dynamic_body")

        at = AppTest.from_function(_exp_script).run(timeout=15)
        assert not at.exception
        exp = at.expander(key="demo_dyn_exp")
        assert exp.proto.expanded is True
        assert len(exp.caption) == 1

        # Simulate a real frontend click collapsing the expander (fires _on_toggle callback)
        ws = at._tree.get_widget_states()
        existing = next((w for w in ws.widgets if w.id == exp.proto.id), None)
        if existing is not None:
            existing.bool_value = False
        else:
            entry = ws.widgets.add()
            entry.id = exp.proto.id
            entry.bool_value = False
        at._run(widget_state=ws)
        assert not at.exception
        assert at.expander(key="demo_dyn_exp").proto.expanded is False
        assert at.session_state["_persisted_expanders"]["demo_dyn_exp"] is False
        assert len(at.expander(key="demo_dyn_exp").caption) == 0

        # Change label dynamically while closed -> stays closed even though default_expanded=True
        at.session_state["label_ver"] = 2
        at.run(timeout=15)
        assert not at.exception
        assert at.expander(key="demo_dyn_exp").label == "Dynamic Panel v2"
        assert at.expander(key="demo_dyn_exp").proto.expanded is False

        # Unmount and remount -> still closed
        at.session_state["mounted"] = False
        at.run(timeout=15)
        assert "demo_dyn_exp" not in at.session_state
        at.session_state["mounted"] = True
        at.run(timeout=15)
        assert not at.exception
        assert at.expander(key="demo_dyn_exp").proto.expanded is False

        # Re-open via client widget state click, change label, unmount & remount -> stays open
        exp_re = at.expander(key="demo_dyn_exp")
        ws2 = at._tree.get_widget_states()
        existing2 = next((w for w in ws2.widgets if w.id == exp_re.proto.id), None)
        if existing2 is not None:
            existing2.bool_value = True
        else:
            entry2 = ws2.widgets.add()
            entry2.id = exp_re.proto.id
            entry2.bool_value = True
        at._run(widget_state=ws2)
        assert not at.exception
        assert at.expander(key="demo_dyn_exp").proto.expanded is True

        at.session_state["label_ver"] = 3
        at.run(timeout=15)
        assert at.expander(key="demo_dyn_exp").label == "Dynamic Panel v3"
        assert at.expander(key="demo_dyn_exp").proto.expanded is True

        at.session_state["mounted"] = False
        at.run(timeout=15)
        at.session_state["mounted"] = True
        at.run(timeout=15)
        assert not at.exception
        assert at.expander(key="demo_dyn_exp").proto.expanded is True
        assert len(at.expander(key="demo_dyn_exp").caption) == 1

    def test_sidebar_benchmarks_expander_persists_across_tracks_tabs_lang_and_reset(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=25).run()
        assert not at.exception

        # Starts collapsed while eagerly keeping inner bench_* inputs mounted
        sb_exp = at.sidebar.expander(key="sidebar_benchmarks_expander")
        assert sb_exp.proto.expanded is False
        assert at.sidebar.number_input(key="bench_qse_lmb_areal_loading_practical_min") is not None

        # Open Sidebar Benchmarks expander
        at.session_state["sidebar_benchmarks_expander"] = True
        at.run(timeout=25)
        assert not at.exception
        assert at.sidebar.expander(key="sidebar_benchmarks_expander").proto.expanded is True
        assert at.session_state["_persisted_expanders"]["sidebar_benchmarks_expander"] is True

        # Switch Active Technology Track: QSE -> SSB -> Conventional Li
        for target_track in (TechTrack.SSB, TechTrack.CONVENTIONAL_LI):
            at.sidebar.selectbox(key="sidebar_active_track_en").select(target_track).run(timeout=25)
            assert not at.exception
            assert at.sidebar.expander(key="sidebar_benchmarks_expander").proto.expanded is True
            assert at.session_state["sidebar_benchmarks_expander"] is True

        # Switch tabs (Tab 1 -> Tab 2 -> Tab 4 -> Tab 1)
        for tab_key in ("tab_2_reality_audit", "tab_4_brief", "tab_1_literature"):
            at.session_state["main_tabs_en"] = get_text(tab_key, "en")
            at.run(timeout=25)
            assert not at.exception
            assert at.sidebar.expander(key="sidebar_benchmarks_expander").proto.expanded is True

        # Toggle EN -> ZH -> ZH-HK -> EN (label changes across all 3 languages)
        for target_lang in ("zh", "zh-HK", "en"):
            at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value(target_lang).run(timeout=25)
            assert not at.exception
            assert at.sidebar.expander(key="sidebar_benchmarks_expander").proto.expanded is True

        # Workspace switch (runs reset_tab_filters_and_drafts) does NOT clear _persisted_expanders
        at.sidebar.selectbox(key="sidebar_workspace_mode_en").select(DEMO_SSB_ID).run(timeout=25)
        assert not at.exception
        assert at.sidebar.expander(key="sidebar_benchmarks_expander").proto.expanded is True

        # Explicitly collapse -> stays collapsed across track & tab switches while staying eager
        at.session_state["sidebar_benchmarks_expander"] = False
        at.run(timeout=25)
        assert at.sidebar.expander(key="sidebar_benchmarks_expander").proto.expanded is False

        at.sidebar.selectbox(key="sidebar_active_track_en").select(TechTrack.QSE_LMB).run(timeout=25)
        at.session_state["main_tabs_en"] = get_text("tab_2_reality_audit", "en")
        at.run(timeout=25)
        assert not at.exception
        assert at.sidebar.expander(key="sidebar_benchmarks_expander").proto.expanded is False
        assert at.sidebar.number_input(key="bench_qse_lmb_areal_loading_practical_min") is not None


class TestSidebarBenchmarkGuideAndTooltips:
    def test_every_benchmark_field_has_defined_trilingual_tooltip(self) -> None:
        assert set(app_module.BENCHMARK_FIELD_HELP_KEYS.keys()) == set(
            app_module.BENCHMARK_FIELD_NAMES
        )
        for lang_code in SUPPORTED_LANGUAGES:
            guide = TRANSLATIONS[lang_code]["sidebar_benchmarks_guide"]
            assert isinstance(guide, str) and len(guide.strip()) >= 80, lang_code
            for field_name, loc_key in app_module.BENCHMARK_FIELD_HELP_KEYS.items():
                assert loc_key in TRANSLATIONS[lang_code], f"Missing {loc_key} for {lang_code}"
                tooltip = TRANSLATIONS[lang_code][loc_key]
                assert isinstance(tooltip, str) and len(tooltip.strip()) >= 12, (
                    field_name,
                    lang_code,
                )

    def test_sidebar_benchmark_guide_and_tooltips_render_across_all_tracks_and_languages(
        self,
    ) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=25).run()
        assert not at.exception

        for lang_code in ("en", "zh", "zh-HK"):
            if at.session_state["lang"] != lang_code:
                at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value(lang_code).run(
                    timeout=25
                )
                assert not at.exception

            sb_exp = at.sidebar.expander(key="sidebar_benchmarks_expander")
            exp_captions = [cap.value for cap in sb_exp.caption]
            expected_caption = get_text("sidebar_benchmarks_caption", lang_code)
            expected_guide = get_text("sidebar_benchmarks_guide", lang_code)
            assert expected_caption in exp_captions
            assert expected_guide in exp_captions
            assert exp_captions.index(expected_guide) == exp_captions.index(expected_caption) + 1

            # Verify every rendered threshold number input across QSE, SSB, and Conventional Li
            covered_fields: set[str] = set()
            track_widget_key = f"sidebar_active_track_{lang_code}"
            for track in (TechTrack.QSE_LMB, TechTrack.SSB, TechTrack.CONVENTIONAL_LI):
                at.sidebar.selectbox(key=track_widget_key).select(track).run(timeout=25)
                assert not at.exception
                exp_now = at.sidebar.expander(key="sidebar_benchmarks_expander")
                assert len(exp_now.number_input) > 0
                prefix = f"bench_{track.value}_"
                for num_inp in exp_now.number_input:
                    key = num_inp.key or ""
                    assert key.startswith(prefix), f"Unexpected sidebar input key: {key!r}"
                    field_name = key[len(prefix):]
                    assert field_name in app_module.BENCHMARK_FIELD_HELP_KEYS
                    expected_help = get_text(
                        app_module.BENCHMARK_FIELD_HELP_KEYS[field_name],
                        lang_code,
                    )
                    assert num_inp.proto.help == expected_help
                    covered_fields.add(field_name)

            # All 17 benchmark fields were rendered and verified across the 3 tracks in this language
            assert covered_fields == set(app_module.BENCHMARK_FIELD_NAMES)
