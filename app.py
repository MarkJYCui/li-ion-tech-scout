"""
Li-Scout — Li-Ion Frontier Tech Scouting & Feasibility Platform (Streamlit Shell).

Architecture:
- Clean sidebar: EN / 简体中文 / 繁體中文（香港） language switcher, Demo Track 1 (QSE) / Demo Track 2 (SSB) vs. Custom
  Live Scouting mode, Active Technology Track selector, Gemini API key popover, and
  literature-cited editable Practical-Cell Benchmark Thresholds expander.
- 4 standalone-capable tabs passing shortlisted papers, audits, and patent intelligence forward:
  1. Frontier Literature & Global Lab Radar (`ui/tab_literature.py`)
  2. Full-Text Practical Reality Audit (`ui/tab_reality_audit.py`)
  3. Patent Landscape & Paper-to-Patent (`ui/tab_patents.py`)
  4. Feasibility Matrix, Scenario Matching & Scouting Brief (`ui/tab_brief.py`)
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

import streamlit as st
from dotenv import load_dotenv
from pydantic import ValidationError

from localization import LANGUAGE_LABELS, get_text
from models import BenchmarkThresholdProfile, TechTrack
from samples.demo_loader import (
    DEMO_QSE_ID,
    DEMO_SSB_ID,
    DemoBundle,
    load_demo_bundle,
)
from scouting.domain_config import (
    DEFAULT_TIER1_MODEL,
    SUPPORTED_GEMINI_MODELS,
    get_default_benchmark_profile,
)
from scouting.reality_audit import get_applicable_metrics, get_benchmark_profile
from ui.styles import inject_global_styles
from ui.tab_brief import render_brief_tab, reset_tab4_state
from ui.tab_literature import (
    APPEND_FLASH_KEY,
    SEARCH_FLASH_KEY,
    bump_tab1_table_editor_rev,
    pause_active_sweep,
    render_literature_tab,
)
from ui.tab_patents import render_patents_tab
from ui.tab_reality_audit import render_reality_audit_tab, sync_audits_to_profile
from ui.widgets import persistent_expander

load_dotenv()

WORKSPACE_MODES: Tuple[str, ...] = (DEMO_QSE_ID, DEMO_SSB_ID, "custom")

TRACK_OPTIONS: Tuple[TechTrack, ...] = (
    TechTrack.QSE_LMB,
    TechTrack.SSB,
    TechTrack.CONVENTIONAL_LI,
)

TRACK_LABEL_KEYS: Dict[TechTrack, str] = {
    TechTrack.QSE_LMB: "track_qse_lmb",
    TechTrack.SSB: "track_ssb",
    TechTrack.CONVENTIONAL_LI: "track_conventional_li",
}

MODE_LABEL_KEYS: Dict[str, str] = {
    DEMO_QSE_ID: "mode_demo_qse",
    DEMO_SSB_ID: "mode_demo_ssb",
    "custom": "mode_custom",
}

GEMINI_MODEL_OPTIONS: Tuple[str, ...] = (*SUPPORTED_GEMINI_MODELS, "custom")

GEMINI_MODEL_LABEL_KEYS: Dict[str, str] = {
    "gemini-3.5-flash-lite": "sidebar_api_model_35_flash_lite",
    "gemini-3.1-flash-lite": "sidebar_api_model_31_flash_lite",
    "gemini-4-hydrogen": "sidebar_api_model_4_hydrogen",
    "custom": "sidebar_api_model_custom",
}

GOOGLE_AI_STUDIO_KEY_URL: str = "https://aistudio.google.com/apikey"
OPENALEX_API_KEY_URL: str = "https://openalex.org/rest-api"

TAB_LABEL_KEYS: Tuple[str, ...] = (
    "tab_1_literature",
    "tab_2_reality_audit",
    "tab_3_patents",
    "tab_4_brief",
)

_TAB_FILTER_AND_DRAFT_EXACT_KEYS: Tuple[str, ...] = (
    "t1_cards_pagination",
    APPEND_FLASH_KEY,
    SEARCH_FLASH_KEY,
    "_t1_ckpt_flash_msg",
    "t3_family_search",
    "t3_crossover_shortlist_only",
    "t3_heatmap_top_n",
    "_t3_claim1_pending_fill",
)

_TAB_FILTER_AND_DRAFT_PREFIXES: Tuple[str, ...] = (
    "t1_filter_",
    "t2_status_filter",
    "t3_category_filter",
    "t3_claim1_",
    "t4_sim_",
    "t4_roadmap_editor_",
)

BENCHMARK_FIELD_NAMES: Tuple[str, ...] = (
    "areal_loading_practical_min",
    "areal_loading_borderline_min",
    "np_ratio_practical_max",
    "np_ratio_borderline_max",
    "li_thickness_practical_max_um",
    "li_thickness_borderline_max_um",
    "ec_ratio_practical_max_g_Ah",
    "ec_ratio_borderline_max_g_Ah",
    "plasticizer_practical_max_wt_pct",
    "plasticizer_borderline_max_wt_pct",
    "stack_pressure_practical_max_MPa",
    "stack_pressure_borderline_max_MPa",
    "separator_thickness_practical_max_um",
    "separator_thickness_borderline_max_um",
    "operating_temp_practical_max_C",
    "operating_temp_borderline_max_C",
    "operating_temp_elevated_gap_min_C",
)

BENCHMARK_FIELD_HELP_KEYS: Dict[str, str] = {
    "areal_loading_practical_min": "bench_areal_practical_help",
    "areal_loading_borderline_min": "bench_areal_borderline_help",
    "np_ratio_practical_max": "bench_np_practical_help",
    "np_ratio_borderline_max": "bench_np_borderline_help",
    "li_thickness_practical_max_um": "bench_li_practical_help",
    "li_thickness_borderline_max_um": "bench_li_borderline_help",
    "ec_ratio_practical_max_g_Ah": "bench_ec_practical_help",
    "ec_ratio_borderline_max_g_Ah": "bench_ec_borderline_help",
    "plasticizer_practical_max_wt_pct": "bench_plasticizer_practical_help",
    "plasticizer_borderline_max_wt_pct": "bench_plasticizer_borderline_help",
    "stack_pressure_practical_max_MPa": "bench_pressure_practical_help",
    "stack_pressure_borderline_max_MPa": "bench_pressure_borderline_help",
    "separator_thickness_practical_max_um": "bench_sep_practical_help",
    "separator_thickness_borderline_max_um": "bench_sep_borderline_help",
    "operating_temp_practical_max_C": "bench_temp_practical_help",
    "operating_temp_borderline_max_C": "bench_temp_borderline_help",
    "operating_temp_elevated_gap_min_C": "bench_temp_gap_help",
}


# =============================================================================
# Cached Offline Demo Bundle Loader
# =============================================================================


@st.cache_data(ttl="30m", max_entries=8, show_spinner=False)
def _load_cached_demo_bundle(bundle_id: str, lang: str) -> DemoBundle:
    """Load and cache an offline demo bundle (100% zero API key, zero network)."""
    return load_demo_bundle(bundle_id, lang=lang)


# =============================================================================
# Environment / Secrets & Centralized Session State Helpers
# =============================================================================


def _read_initial_gemini_key() -> str:
    """Read Gemini API key from environment or `st.secrets` without failing when absent."""
    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key:
        return env_key
    try:
        secret_key = str(st.secrets.get("GEMINI_API_KEY", "")).strip()
        if secret_key:
            return secret_key
    except Exception:
        pass
    return ""


def _read_initial_openalex_key() -> str:
    """Read OpenAlex API key from local environment only (never from `st.secrets`)."""
    return os.environ.get("OPENALEX_API_KEY", "").strip()


def init_session_state() -> None:
    """Initialize all cross-tab Li-Scout session state keys in one place."""
    st.session_state.setdefault("lang", "en")
    st.session_state.setdefault("active_tab_idx", 0)
    st.session_state.setdefault("workspace_mode", DEMO_QSE_ID)
    st.session_state.setdefault("active_track", TechTrack.QSE_LMB.value)
    st.session_state.setdefault("gemini_api_key", _read_initial_gemini_key())
    st.session_state.setdefault("openalex_api_key", _read_initial_openalex_key())
    st.session_state.setdefault("gemini_model", DEFAULT_TIER1_MODEL)
    st.session_state.setdefault("tier1_model", st.session_state["gemini_model"])
    st.session_state.setdefault("gemini_model_choice", DEFAULT_TIER1_MODEL)
    st.session_state.setdefault("gemini_custom_model_id", "")
    st.session_state.setdefault("demo_loaded_id", None)
    st.session_state.setdefault("demo_loaded_lang", None)

    if "benchmark_profiles" not in st.session_state:
        st.session_state["benchmark_profiles"] = {
            track.value: get_default_benchmark_profile(track)
            for track in TRACK_OPTIONS
        }

    # Tab 1 shared state
    st.session_state.setdefault("lit_entries", [])
    st.session_state.setdefault("lit_checkpoint", None)
    st.session_state.setdefault("lit_search_meta", {})
    st.session_state.setdefault("lit_sweep_active", False)
    st.session_state.setdefault("lit_stop_requested", False)
    st.session_state.setdefault("lit_shortlist_ids", set())
    st.session_state.setdefault("lit_pacer_last_request_ts", None)
    st.session_state.setdefault("t1_table_editor_rev", 0)

    # Forward-compatible Tabs 2–4 shared state
    st.session_state.setdefault("demo_fulltext_examples", [])
    st.session_state.setdefault("reality_audits", [])
    st.session_state.setdefault("reality_audit_meta", {})
    st.session_state.setdefault("patent_records", [])
    st.session_state.setdefault("patent_summary", None)
    st.session_state.setdefault("claim1_samples", [])
    st.session_state.setdefault("claim1_reviews", [])
    st.session_state.setdefault("brief_payload", None)


def get_active_benchmark_profile(track: TechTrack) -> BenchmarkThresholdProfile:
    """Return the active user-editable `BenchmarkThresholdProfile` for `track`."""
    profiles: Dict[str, BenchmarkThresholdProfile] = st.session_state.setdefault(
        "benchmark_profiles", {}
    )
    if track.value not in profiles:
        profiles[track.value] = get_default_benchmark_profile(track)
    return profiles[track.value]


def _clear_tab1_card_toggle_keys() -> None:
    for key in list(st.session_state.keys()):
        if isinstance(key, str) and key.startswith("t1_sl_"):
            st.session_state.pop(key, None)


def reset_tab_filters_and_drafts() -> None:
    """Clear all Tab 1–4 filter, pagination, draft, and simulator keys across workspace switches."""
    exact_keys = set(_TAB_FILTER_AND_DRAFT_EXACT_KEYS)
    for key in list(st.session_state.keys()):
        if not isinstance(key, str):
            continue
        if key in exact_keys or key.startswith(_TAB_FILTER_AND_DRAFT_PREFIXES):
            st.session_state.pop(key, None)


def hydrate_demo_workspace(bundle_id: str, lang: str) -> DemoBundle:
    """Populate session state across Tabs 1–4 from the selected offline Demo Bundle."""
    bundle = _load_cached_demo_bundle(bundle_id, lang=lang).model_copy(deep=True)
    active_profile = get_active_benchmark_profile(bundle.meta.track)

    # Reuse cached bundle metrics and deterministically re-audit against active thresholds
    cached_examples = list(bundle.fulltext_examples)
    synced_audits = sync_audits_to_profile(
        [ex.audit_report for ex in cached_examples],
        active_track=bundle.meta.track,
        benchmark_profile=active_profile,
    )
    for ex, synced_report in zip(cached_examples, synced_audits):
        ex.audit_report = synced_report

    _clear_tab1_card_toggle_keys()
    reset_tab_filters_and_drafts()
    bump_tab1_table_editor_rev()

    st.session_state["active_track"] = bundle.meta.track.value
    for lang_code in LANGUAGE_LABELS:
        st.session_state[f"sidebar_active_track_{lang_code}"] = bundle.meta.track
    st.session_state["lit_entries"] = list(bundle.literature_entries)
    st.session_state["lit_shortlist_ids"] = {
        e.paper.paper_id
        for e in bundle.literature_entries
        if e.shortlisted or e.paper.shortlisted
    }
    st.session_state["lit_checkpoint"] = None
    st.session_state["lit_search_meta"] = {}
    st.session_state["lit_sweep_active"] = False
    st.session_state["lit_stop_requested"] = False

    # Sync Tab 1 query state immediately (before Tab 1 widgets instantiate) AND queue pending sync
    dq = bundle.meta.default_query
    demo_sort = dq.sort if dq.sort in ("relevance", "date", "citations") else "relevance"
    sync_fields: Dict[str, Any] = {
        "t1_keywords": dq.keywords,
        "t1_journals": ", ".join(dq.journal_filter),
        "t1_all_years": dq.year_from is None and dq.year_to is None,
        "t1_require_abstract": bool(dq.require_abstract),
        "t1_sort": demo_sort,
    }
    if dq.year_from is not None:
        sync_fields["t1_year_from"] = dq.year_from
    if dq.year_to is not None:
        sync_fields["t1_year_to"] = dq.year_to
    for sync_k, sync_v in sync_fields.items():
        st.session_state[sync_k] = sync_v
    for lang_code in LANGUAGE_LABELS:
        st.session_state[f"t1_sort_{lang_code}"] = demo_sort
    st.session_state["_t1_pending_query_sync"] = sync_fields

    # Hydrate Tabs 2–4 demo data
    st.session_state["demo_fulltext_examples"] = cached_examples
    st.session_state["reality_audits"] = synced_audits
    st.session_state["reality_audit_meta"] = {}
    first_audit_id = (
        synced_audits[0].audit_id if synced_audits else None
    )
    st.session_state["t2_selected_audit_id"] = first_audit_id
    for lang_code in LANGUAGE_LABELS:
        st.session_state[f"t2_selected_audit_id_{lang_code}"] = first_audit_id
    st.session_state["patent_records"] = list(bundle.patent_records)
    st.session_state["patent_summary"] = bundle.patent_summary
    st.session_state["claim1_samples"] = list(bundle.claim1_samples)
    st.session_state["claim1_reviews"] = [s.review_card for s in bundle.claim1_samples]
    st.session_state["t3_ipc_presets"] = []
    st.session_state["t3_claim1_selected_idx"] = 0
    for lang_code in LANGUAGE_LABELS:
        st.session_state[f"t3_ipc_presets_{lang_code}"] = []
        st.session_state[f"t3_claim1_selected_idx_{lang_code}"] = 0
        st.session_state[f"t3_claim1_sample_choice_{lang_code}"] = "custom"
    st.session_state["t3_claim1_sample_choice"] = "custom"
    st.session_state["brief_payload"] = bundle.brief_payload
    reset_tab4_state()

    st.session_state["demo_loaded_id"] = bundle_id
    st.session_state["demo_loaded_lang"] = lang
    return bundle


def reset_custom_workspace() -> None:
    """Reset workspace state to a clean Custom Live Scouting slate."""
    _clear_tab1_card_toggle_keys()
    reset_tab_filters_and_drafts()
    bump_tab1_table_editor_rev()
    st.session_state["lit_entries"] = []
    st.session_state["lit_checkpoint"] = None
    st.session_state["lit_search_meta"] = {}
    st.session_state["lit_sweep_active"] = False
    st.session_state["lit_stop_requested"] = False
    st.session_state["lit_shortlist_ids"] = set()
    st.session_state["demo_fulltext_examples"] = []
    st.session_state["reality_audits"] = []
    st.session_state["reality_audit_meta"] = {}
    st.session_state["t2_selected_audit_id"] = None
    for lang_code in LANGUAGE_LABELS:
        st.session_state.pop(f"t2_selected_audit_id_{lang_code}", None)
    st.session_state["patent_records"] = []
    st.session_state["patent_summary"] = None
    st.session_state["claim1_samples"] = []
    st.session_state["claim1_reviews"] = []
    st.session_state["t3_ipc_presets"] = []
    st.session_state["t3_claim1_selected_idx"] = 0
    st.session_state["t3_claim1_sample_choice"] = "custom"
    for lang_code in LANGUAGE_LABELS:
        st.session_state[f"t3_ipc_presets_{lang_code}"] = []
        st.session_state[f"t3_claim1_selected_idx_{lang_code}"] = 0
        st.session_state[f"t3_claim1_sample_choice_{lang_code}"] = "custom"
    st.session_state["brief_payload"] = None
    reset_tab4_state()
    st.session_state["demo_loaded_id"] = None
    st.session_state["demo_loaded_lang"] = None
    custom_sync: Dict[str, Any] = {
        "t1_keywords": "",
        "t1_journals": "",
        "t1_all_years": False,
        "t1_year_from": 2020,
        "t1_year_to": 2026,
        "t1_require_abstract": False,
        "t1_sort": "relevance",
    }
    for sync_k, sync_v in custom_sync.items():
        st.session_state[sync_k] = sync_v
    for lang_code in LANGUAGE_LABELS:
        st.session_state[f"t1_sort_{lang_code}"] = "relevance"
    st.session_state["_t1_pending_query_sync"] = custom_sync


def _reset_benchmarks_cb(track_value: str) -> None:
    """Restore literature-default benchmark thresholds for the selected track."""
    track = TechTrack.coerce(track_value)
    default_profile = get_default_benchmark_profile(track)
    st.session_state["benchmark_profiles"][track.value] = default_profile
    for field_name in BENCHMARK_FIELD_NAMES:
        widget_key = f"bench_{track.value}_{field_name}"
        st.session_state[widget_key] = float(getattr(default_profile, field_name))
    st.session_state["_bench_reset_flash"] = True


def _resolve_gemini_model_from_state() -> str:
    """Resolve the effective Gemini model ID from session state."""
    choice = st.session_state.get("gemini_model_choice", DEFAULT_TIER1_MODEL)
    if choice == "custom":
        custom_id = (st.session_state.get("gemini_custom_model_id") or "").strip()
        return custom_id or DEFAULT_TIER1_MODEL
    if choice in SUPPORTED_GEMINI_MODELS:
        return str(choice)
    return DEFAULT_TIER1_MODEL


def _clear_gemini_key_cb() -> None:
    st.session_state["gemini_api_key"] = ""
    st.session_state["sidebar_gemini_key_input"] = ""
    st.session_state["_gemini_key_cleared_flash"] = True


def _on_gemini_key_input_change_cb() -> None:
    """Immediately sync pasted/edited Gemini API key before the popover renders."""
    raw = (st.session_state.get("sidebar_gemini_key_input") or "").strip()
    st.session_state["gemini_api_key"] = raw


def _save_gemini_key_cb() -> None:
    raw = (st.session_state.get("sidebar_gemini_key_input") or "").strip()
    st.session_state["gemini_api_key"] = raw
    if raw:
        st.session_state["_gemini_key_saved_flash"] = True
    else:
        st.session_state["_gemini_key_cleared_flash"] = True


def _clear_openalex_key_cb() -> None:
    st.session_state["openalex_api_key"] = ""
    st.session_state["sidebar_openalex_key_input"] = ""
    st.session_state["_openalex_key_cleared_flash"] = True


def _on_openalex_key_input_change_cb() -> None:
    """Immediately sync pasted/edited OpenAlex API key before the popover renders."""
    raw = (st.session_state.get("sidebar_openalex_key_input") or "").strip()
    st.session_state["openalex_api_key"] = raw


def _save_openalex_key_cb() -> None:
    raw = (st.session_state.get("sidebar_openalex_key_input") or "").strip()
    st.session_state["openalex_api_key"] = raw
    if raw:
        st.session_state["_openalex_key_saved_flash"] = True
    else:
        st.session_state["_openalex_key_cleared_flash"] = True


def _on_gemini_model_choice_change_cb(widget_key: str, lang_code: str) -> None:
    """Sync Gemini model selection and resolved model ID before popover banners render."""
    val = st.session_state.get(widget_key)
    if val in GEMINI_MODEL_OPTIONS:
        st.session_state["gemini_model_choice"] = val
        for lc in LANGUAGE_LABELS:
            if lc != lang_code:
                st.session_state[f"sidebar_gemini_model_choice_{lc}"] = val
    resolved = _resolve_gemini_model_from_state()
    st.session_state["gemini_model"] = resolved
    st.session_state["tier1_model"] = resolved


def _on_gemini_custom_model_change_cb() -> None:
    """Sync custom Gemini model ID immediately on Enter before popover banners render."""
    resolved = _resolve_gemini_model_from_state()
    st.session_state["gemini_model"] = resolved
    st.session_state["tier1_model"] = resolved


def _on_tab_change_cb(lang_code: str, tab_labels: Tuple[str, ...]) -> None:
    """Persist the active top-level tab index (0–3) across language switches."""
    selected_label = st.session_state.get(f"main_tabs_{lang_code}")
    if selected_label in tab_labels:
        new_idx = tab_labels.index(selected_label)
        st.session_state["active_tab_idx"] = new_idx
        if new_idx != 0 and st.session_state.get("lit_sweep_active", False):
            pause_active_sweep()


def _on_lang_change_cb() -> None:
    """Update active language immediately before widgets render and sync language-scoped selectors."""
    chosen = st.session_state.get("sidebar_lang_toggle")
    if chosen in LANGUAGE_LABELS:
        st.session_state["lang"] = chosen
        st.session_state[f"sidebar_workspace_mode_{chosen}"] = st.session_state.get(
            "workspace_mode", DEMO_QSE_ID
        )
        current_track = TechTrack.coerce(
            st.session_state.get("active_track", TechTrack.QSE_LMB.value)
        )
        st.session_state[f"sidebar_active_track_{chosen}"] = current_track
        st.session_state[f"sidebar_gemini_model_choice_{chosen}"] = st.session_state.get(
            "gemini_model_choice", DEFAULT_TIER1_MODEL
        )
        # Drop any stale tab key for the target language so `default=tab_labels[active_tab_idx]` applies
        st.session_state.pop(f"main_tabs_{chosen}", None)
    else:
        # Guard against deselecting the active segmented_control pill
        st.session_state["sidebar_lang_toggle"] = st.session_state.get("lang", "en")


def _collect_benchmark_warnings(
    overrides: Dict[str, float],
    lang: str,
) -> List[str]:
    """Return user-friendly localized warning messages for any invalid threshold ordering."""
    warnings: List[str] = []

    if (
        "areal_loading_practical_min" in overrides
        and "areal_loading_borderline_min" in overrides
        and overrides["areal_loading_practical_min"] < overrides["areal_loading_borderline_min"]
    ):
        warnings.append(
            get_text(
                "bench_warn_areal_loading",
                lang,
                p=overrides["areal_loading_practical_min"],
                b=overrides["areal_loading_borderline_min"],
            )
        )

    if (
        "np_ratio_practical_max" in overrides
        and "np_ratio_borderline_max" in overrides
        and overrides["np_ratio_practical_max"] > overrides["np_ratio_borderline_max"]
    ):
        warnings.append(
            get_text(
                "bench_warn_np_ratio",
                lang,
                p=overrides["np_ratio_practical_max"],
                b=overrides["np_ratio_borderline_max"],
            )
        )

    if (
        "li_thickness_practical_max_um" in overrides
        and "li_thickness_borderline_max_um" in overrides
        and overrides["li_thickness_practical_max_um"] > overrides["li_thickness_borderline_max_um"]
    ):
        warnings.append(
            get_text(
                "bench_warn_li_thickness",
                lang,
                p=overrides["li_thickness_practical_max_um"],
                b=overrides["li_thickness_borderline_max_um"],
            )
        )

    if (
        "ec_ratio_practical_max_g_Ah" in overrides
        and "ec_ratio_borderline_max_g_Ah" in overrides
        and overrides["ec_ratio_practical_max_g_Ah"] > overrides["ec_ratio_borderline_max_g_Ah"]
    ):
        warnings.append(
            get_text(
                "bench_warn_ec_ratio",
                lang,
                p=overrides["ec_ratio_practical_max_g_Ah"],
                b=overrides["ec_ratio_borderline_max_g_Ah"],
            )
        )

    if (
        "plasticizer_practical_max_wt_pct" in overrides
        and "plasticizer_borderline_max_wt_pct" in overrides
        and overrides["plasticizer_practical_max_wt_pct"] > overrides["plasticizer_borderline_max_wt_pct"]
    ):
        warnings.append(
            get_text(
                "bench_warn_plasticizer",
                lang,
                p=overrides["plasticizer_practical_max_wt_pct"],
                b=overrides["plasticizer_borderline_max_wt_pct"],
            )
        )

    if (
        "stack_pressure_practical_max_MPa" in overrides
        and "stack_pressure_borderline_max_MPa" in overrides
        and overrides["stack_pressure_practical_max_MPa"] > overrides["stack_pressure_borderline_max_MPa"]
    ):
        warnings.append(
            get_text(
                "bench_warn_stack_pressure",
                lang,
                p=overrides["stack_pressure_practical_max_MPa"],
                b=overrides["stack_pressure_borderline_max_MPa"],
            )
        )

    if (
        "separator_thickness_practical_max_um" in overrides
        and "separator_thickness_borderline_max_um" in overrides
        and overrides["separator_thickness_practical_max_um"]
        > overrides["separator_thickness_borderline_max_um"]
    ):
        warnings.append(
            get_text(
                "bench_warn_separator",
                lang,
                p=overrides["separator_thickness_practical_max_um"],
                b=overrides["separator_thickness_borderline_max_um"],
            )
        )

    if (
        "operating_temp_practical_max_C" in overrides
        and "operating_temp_borderline_max_C" in overrides
        and "operating_temp_elevated_gap_min_C" in overrides
        and not (
            overrides["operating_temp_practical_max_C"]
            <= overrides["operating_temp_borderline_max_C"]
            <= overrides["operating_temp_elevated_gap_min_C"]
        )
    ):
        warnings.append(
            get_text(
                "bench_warn_operating_temp",
                lang,
                p=overrides["operating_temp_practical_max_C"],
                b=overrides["operating_temp_borderline_max_C"],
                g=overrides["operating_temp_elevated_gap_min_C"],
            )
        )

    return warnings


# =============================================================================
# Sidebar Renderer
# =============================================================================


def _render_sidebar() -> Tuple[str, str, TechTrack, BenchmarkThresholdProfile, Any]:
    """Render the clean global Li-Scout control sidebar and reserve the KPI summary slot."""
    lang = st.session_state.get("lang", "en")

    def t(key: str, **kwargs: object) -> str:
        return get_text(key, lang, **kwargs)

    with st.sidebar:
        st.markdown(f"## :material/battery_charging_full: {t('sidebar_title')}")

        # 1. Language Switcher (English / 简体中文 / 繁體中文（香港）)
        st.session_state.setdefault("sidebar_lang_toggle", lang)
        st.segmented_control(
            t("sidebar_language"),
            options=list(LANGUAGE_LABELS.keys()),
            format_func=lambda code: LANGUAGE_LABELS[code],
            key="sidebar_lang_toggle",
            on_change=_on_lang_change_cb,
            width="stretch",
        )
        lang = st.session_state.get("lang", "en")

        # 2. Workspace Mode (Demo QSE / Demo SSB / Custom)
        # Language-scoped key forces BaseWeb Select to immediately remount translated option labels
        mode_widget_key = f"sidebar_workspace_mode_{lang}"
        st.session_state.setdefault(
            mode_widget_key,
            st.session_state.get("workspace_mode", DEMO_QSE_ID),
        )
        selected_mode = st.selectbox(
            t("sidebar_mode"),
            options=list(WORKSPACE_MODES),
            format_func=lambda m: t(MODE_LABEL_KEYS[m]),
            key=mode_widget_key,
        )
        if selected_mode not in WORKSPACE_MODES:
            selected_mode = st.session_state.get("workspace_mode", DEMO_QSE_ID)
        if selected_mode != st.session_state.get("workspace_mode"):
            prev_mode = st.session_state.get("workspace_mode")
            st.session_state["workspace_mode"] = selected_mode
            for lang_code in LANGUAGE_LABELS:
                if lang_code != lang:
                    st.session_state[f"sidebar_workspace_mode_{lang_code}"] = selected_mode
            if selected_mode in (DEMO_QSE_ID, DEMO_SSB_ID):
                hydrate_demo_workspace(selected_mode, lang)
            elif prev_mode in (DEMO_QSE_ID, DEMO_SSB_ID):
                reset_custom_workspace()
            st.rerun()

        # Initial hydration if entering a Demo Mode for the first time
        if selected_mode in (DEMO_QSE_ID, DEMO_SSB_ID):
            if st.session_state.get("demo_loaded_id") != selected_mode:
                hydrate_demo_workspace(selected_mode, lang)
            elif st.session_state.get("demo_loaded_lang") != lang:
                # Refresh localized brief payload while preserving user's Tab 1 shortlist
                refreshed = _load_cached_demo_bundle(selected_mode, lang=lang)
                st.session_state["brief_payload"] = refreshed.brief_payload
                st.session_state["demo_loaded_lang"] = lang
        else:
            st.button(
                t("sidebar_clear_custom_btn"),
                icon=":material/delete_sweep:",
                on_click=reset_custom_workspace,
                key="sidebar_reset_custom_btn",
                width="stretch",
            )

        # 3. Active Technology Track Selector (language-scoped key for instant label refresh)
        current_track = TechTrack.coerce(st.session_state.get("active_track", TechTrack.QSE_LMB.value))
        track_widget_key = f"sidebar_active_track_{lang}"
        st.session_state.setdefault(track_widget_key, current_track)
        selected_track = st.selectbox(
            t("sidebar_track"),
            options=list(TRACK_OPTIONS),
            format_func=lambda tr: t(TRACK_LABEL_KEYS[tr]),
            key=track_widget_key,
        )
        if selected_track not in TRACK_OPTIONS:
            selected_track = current_track
        st.session_state["active_track"] = selected_track.value

        st.divider()

        # 4. API Keys & Model Popover (Google Gemini Tabs 1–3 + optional OpenAlex Tab 1)
        api_key_now = (st.session_state.get("gemini_api_key") or "").strip()
        openalex_key_now = (st.session_state.get("openalex_api_key") or "").strip()
        active_model_now = (
            st.session_state.get("gemini_model")
            or st.session_state.get("tier1_model")
            or DEFAULT_TIER1_MODEL
        )
        has_any_api_key = bool(api_key_now or openalex_key_now)
        popover_title = (
            t("sidebar_api_header_active") if has_any_api_key else t("sidebar_api_header")
        )
        popover_icon = ":material/key:"
        with st.popover(
            popover_title,
            icon=popover_icon,
            width="stretch",
        ):
            # Reserve banner slot at the top of the popover and fill after inputs settle
            popover_banner_slot = st.container()

            st.markdown(f"**{t('sidebar_api_gemini_section')}**")
            st.caption(t("sidebar_api_help"))
            st.link_button(
                t("sidebar_api_get_free_key"),
                GOOGLE_AI_STUDIO_KEY_URL,
                icon=":material/open_in_new:",
                width="stretch",
            )

            st.session_state.setdefault("sidebar_gemini_key_input", api_key_now)
            entered_key = st.text_input(
                t("sidebar_api_input_label"),
                type="password",
                placeholder=t("sidebar_api_input_placeholder"),
                key="sidebar_gemini_key_input",
                on_change=_on_gemini_key_input_change_cb,
            )
            cleaned_entered = (entered_key or "").strip()
            if cleaned_entered != api_key_now:
                st.session_state["gemini_api_key"] = cleaned_entered
                api_key_now = cleaned_entered

            btn_save_col, btn_clear_col = st.columns(2)
            with btn_save_col:
                st.button(
                    t("sidebar_api_save_btn"),
                    type="primary",
                    icon=":material/save:",
                    on_click=_save_gemini_key_cb,
                    key="sidebar_save_api_key_btn",
                    width="stretch",
                )
            with btn_clear_col:
                st.button(
                    t("sidebar_api_clear_btn"),
                    icon=":material/backspace:",
                    on_click=_clear_gemini_key_cb,
                    key="sidebar_clear_api_key_btn",
                    width="stretch",
                    disabled=not bool(st.session_state.get("gemini_api_key")),
                )

            if st.session_state.pop("_gemini_key_saved_flash", False):
                st.toast(t("sidebar_api_saved_toast"), icon=":material/key:")
            if st.session_state.pop("_gemini_key_cleared_flash", False):
                st.toast(t("sidebar_api_cleared_toast"), icon=":material/backspace:")

            # Language-scoped Gemini model selector synced across Tabs 1–3
            current_choice = st.session_state.get("gemini_model_choice", DEFAULT_TIER1_MODEL)
            if current_choice not in GEMINI_MODEL_OPTIONS:
                current_choice = (
                    active_model_now if active_model_now in SUPPORTED_GEMINI_MODELS else "custom"
                )
                st.session_state["gemini_model_choice"] = current_choice
            model_widget_key = f"sidebar_gemini_model_choice_{lang}"
            if (
                model_widget_key not in st.session_state
                or st.session_state[model_widget_key] not in GEMINI_MODEL_OPTIONS
            ):
                st.session_state[model_widget_key] = current_choice

            chosen_opt = st.selectbox(
                t("sidebar_api_model_label"),
                options=list(GEMINI_MODEL_OPTIONS),
                format_func=lambda opt: t(GEMINI_MODEL_LABEL_KEYS[opt]),
                key=model_widget_key,
                on_change=_on_gemini_model_choice_change_cb,
                args=(model_widget_key, lang),
            )
            if chosen_opt not in GEMINI_MODEL_OPTIONS:
                chosen_opt = current_choice
            st.session_state["gemini_model_choice"] = chosen_opt

            if chosen_opt == "custom":
                custom_id = st.text_input(
                    t("sidebar_api_model_custom_label"),
                    placeholder=t("sidebar_api_model_custom_placeholder"),
                    key="gemini_custom_model_id",
                    on_change=_on_gemini_custom_model_change_cb,
                ).strip()
                resolved_model = custom_id or DEFAULT_TIER1_MODEL
            else:
                resolved_model = chosen_opt

            st.session_state["gemini_model"] = resolved_model
            st.session_state["tier1_model"] = resolved_model

            with popover_banner_slot:
                if api_key_now:
                    st.info(
                        t("sidebar_api_saved_toast"),
                        icon=":material/key:",
                    )
                else:
                    st.info(
                        t("sidebar_api_popover_offline_banner"),
                        icon=":material/offline_bolt:",
                    )

            st.markdown(t("sidebar_api_quota_guide"))

            st.divider()

            # Optional Per-User OpenAlex API Key (Tab 1 Live Search)
            st.markdown(f"**{t('sidebar_api_openalex_section')}**")
            st.caption(t("sidebar_api_openalex_help"))
            st.link_button(
                t("sidebar_api_openalex_get_free_key"),
                OPENALEX_API_KEY_URL,
                icon=":material/open_in_new:",
                width="stretch",
            )

            st.session_state.setdefault("sidebar_openalex_key_input", openalex_key_now)
            entered_openalex_key = st.text_input(
                t("sidebar_api_openalex_input_label"),
                type="password",
                placeholder=t("sidebar_api_openalex_input_placeholder"),
                key="sidebar_openalex_key_input",
                on_change=_on_openalex_key_input_change_cb,
            )
            cleaned_openalex = (entered_openalex_key or "").strip()
            if cleaned_openalex != openalex_key_now:
                st.session_state["openalex_api_key"] = cleaned_openalex
                openalex_key_now = cleaned_openalex

            oa_save_col, oa_clear_col = st.columns(2)
            with oa_save_col:
                st.button(
                    t("sidebar_api_save_btn"),
                    type="primary",
                    icon=":material/save:",
                    on_click=_save_openalex_key_cb,
                    key="sidebar_save_openalex_key_btn",
                    width="stretch",
                )
            with oa_clear_col:
                st.button(
                    t("sidebar_api_clear_btn"),
                    icon=":material/backspace:",
                    on_click=_clear_openalex_key_cb,
                    key="sidebar_clear_openalex_key_btn",
                    width="stretch",
                    disabled=not bool(st.session_state.get("openalex_api_key")),
                )

            if st.session_state.pop("_openalex_key_saved_flash", False):
                st.toast(t("sidebar_api_openalex_saved_toast"), icon=":material/key:")
            if st.session_state.pop("_openalex_key_cleared_flash", False):
                st.toast(t("sidebar_api_openalex_cleared_toast"), icon=":material/backspace:")

            if openalex_key_now:
                st.caption(f":material/check_circle: {t('sidebar_api_openalex_saved_toast')}")

            st.divider()
            st.caption(f":material/lock: {t('sidebar_api_security_notice')}")

        final_api_key = (st.session_state.get("gemini_api_key") or "").strip()
        final_openalex_key = (st.session_state.get("openalex_api_key") or "").strip()
        final_model = st.session_state.get("gemini_model", DEFAULT_TIER1_MODEL)
        if final_api_key and final_openalex_key:
            st.caption(
                f":material/key: {t('sidebar_api_status_live_with_openalex', model=final_model)}"
            )
        elif final_api_key:
            st.caption(f":material/key: {t('sidebar_api_status_live', model=final_model)}")
        elif final_openalex_key:
            st.caption(f":material/key: {t('sidebar_api_status_offline_with_openalex')}")
        else:
            st.caption(f":material/offline_bolt: {t('sidebar_api_status_offline')}")

        # 5. Editable Practical-Cell Benchmark Thresholds Expander
        active_profile = _render_benchmark_expander(selected_track, lang)

        # Keep all Tab 2 audit reports (demo & uploaded PDFs) synchronized when track/thresholds change
        existing_audits = st.session_state.get("reality_audits") or []
        if existing_audits:
            synced_audits = sync_audits_to_profile(
                existing_audits,
                active_track=selected_track,
                benchmark_profile=active_profile,
            )
            st.session_state["reality_audits"] = synced_audits
            demo_examples = st.session_state.get("demo_fulltext_examples") or []
            if demo_examples:
                synced_by_id = {r.audit_id: r for r in synced_audits}
                for ex in demo_examples:
                    if ex.audit_report.audit_id in synced_by_id:
                        ex.audit_report = synced_by_id[ex.audit_report.audit_id]

        st.divider()

        # 6. Compact Workspace Summary (reserved slot populated after the active tab renders)
        summary_slot = st.container()

    return lang, selected_mode, selected_track, active_profile, summary_slot


def _populate_sidebar_summary(slot: Any, lang: str) -> None:
    """Populate the reserved sidebar Workspace Summary KPIs after the active tab renders."""
    def t(key: str, **kwargs: object) -> str:
        return get_text(key, lang, **kwargs)

    lit_count = len(st.session_state.get("lit_entries") or [])
    sl_count = len(st.session_state.get("lit_shortlist_ids") or set())
    audited_count = len(st.session_state.get("reality_audits") or [])
    patent_summary = st.session_state.get("patent_summary")
    patent_fam_count = (
        patent_summary.unique_family_count if patent_summary is not None else 0
    )
    with slot:
        st.caption(f"**{t('sidebar_workspace_summary')}**")
        m1, m2 = st.columns(2)
        m1.metric(t("sidebar_metric_papers"), f"{lit_count}")
        m2.metric(t("sidebar_metric_shortlisted"), f"{sl_count}")
        m3, m4 = st.columns(2)
        m3.metric(t("sidebar_metric_audited"), f"{audited_count}")
        m4.metric(t("sidebar_metric_patents"), f"{patent_fam_count}")


def _populate_header_badges(
    slot: Any,
    *,
    lang: str,
    workspace_mode: str,
    active_track: TechTrack,
) -> None:
    """Populate the top-header context strip after the active tab renders so counts never lag."""
    def t(key: str, **kwargs: object) -> str:
        return get_text(key, lang, **kwargs)

    mode_badge = (
        f":blue-badge[{t('sidebar_demo_badge')}: {t(MODE_LABEL_KEYS[workspace_mode])}]"
        if workspace_mode in (DEMO_QSE_ID, DEMO_SSB_ID)
        else f":violet-badge[{t('sidebar_custom_badge')}]"
    )
    track_badge = f":green-badge[{t(TRACK_LABEL_KEYS[active_track])}]"
    sl_count = len(st.session_state.get("lit_shortlist_ids") or set())
    sl_badge = f":orange-badge[{t('common_shortlisted')}: {sl_count}]"
    with slot:
        st.markdown(f"{mode_badge} &nbsp; {track_badge} &nbsp; {sl_badge}")


def _render_benchmark_expander(
    track: TechTrack,
    lang: str,
) -> BenchmarkThresholdProfile:
    """Render track-aware editable Practical-Cell Benchmark Thresholds with Pydantic validation."""
    def t(key: str, **kwargs: object) -> str:
        return get_text(key, lang, **kwargs)

    profile = get_active_benchmark_profile(track)
    applicable = set(get_applicable_metrics(track))

    # Pre-seed per-track widget keys before instantiating inputs
    for field_name in BENCHMARK_FIELD_NAMES:
        wkey = f"bench_{track.value}_{field_name}"
        if wkey not in st.session_state:
            st.session_state[wkey] = float(getattr(profile, field_name))

    with persistent_expander(
        t("sidebar_benchmarks_header"),
        key="sidebar_benchmarks_expander",
        icon=":material/tune:",
    ):
        st.caption(t("sidebar_benchmarks_caption"))
        st.caption(t("sidebar_benchmarks_guide"))

        overrides: Dict[str, float] = {}

        if "areal_loading" in applicable:
            overrides["areal_loading_practical_min"] = st.number_input(
                t("bench_areal_practical"),
                min_value=0.1,
                max_value=20.0,
                step=0.2,
                help=t(BENCHMARK_FIELD_HELP_KEYS["areal_loading_practical_min"]),
                key=f"bench_{track.value}_areal_loading_practical_min",
            )
            overrides["areal_loading_borderline_min"] = st.number_input(
                t("bench_areal_borderline"),
                min_value=0.1,
                max_value=20.0,
                step=0.2,
                help=t(BENCHMARK_FIELD_HELP_KEYS["areal_loading_borderline_min"]),
                key=f"bench_{track.value}_areal_loading_borderline_min",
            )

        if "np_ratio" in applicable:
            overrides["np_ratio_practical_max"] = st.number_input(
                t("bench_np_practical"),
                min_value=0.5,
                max_value=20.0,
                step=0.25,
                help=t(BENCHMARK_FIELD_HELP_KEYS["np_ratio_practical_max"]),
                key=f"bench_{track.value}_np_ratio_practical_max",
            )
            overrides["np_ratio_borderline_max"] = st.number_input(
                t("bench_np_borderline"),
                min_value=0.5,
                max_value=30.0,
                step=0.5,
                help=t(BENCHMARK_FIELD_HELP_KEYS["np_ratio_borderline_max"]),
                key=f"bench_{track.value}_np_ratio_borderline_max",
            )
            overrides["li_thickness_practical_max_um"] = st.number_input(
                t("bench_li_practical"),
                min_value=5.0,
                max_value=500.0,
                step=5.0,
                help=t(BENCHMARK_FIELD_HELP_KEYS["li_thickness_practical_max_um"]),
                key=f"bench_{track.value}_li_thickness_practical_max_um",
            )
            overrides["li_thickness_borderline_max_um"] = st.number_input(
                t("bench_li_borderline"),
                min_value=5.0,
                max_value=500.0,
                step=10.0,
                help=t(BENCHMARK_FIELD_HELP_KEYS["li_thickness_borderline_max_um"]),
                key=f"bench_{track.value}_li_thickness_borderline_max_um",
            )

        if "ec_ratio" in applicable:
            overrides["ec_ratio_practical_max_g_Ah"] = st.number_input(
                t("bench_ec_practical"),
                min_value=0.5,
                max_value=20.0,
                step=0.25,
                help=t(BENCHMARK_FIELD_HELP_KEYS["ec_ratio_practical_max_g_Ah"]),
                key=f"bench_{track.value}_ec_ratio_practical_max_g_Ah",
            )
            overrides["ec_ratio_borderline_max_g_Ah"] = st.number_input(
                t("bench_ec_borderline"),
                min_value=0.5,
                max_value=30.0,
                step=0.5,
                help=t(BENCHMARK_FIELD_HELP_KEYS["ec_ratio_borderline_max_g_Ah"]),
                key=f"bench_{track.value}_ec_ratio_borderline_max_g_Ah",
            )

        if "liquid_plasticizer" in applicable:
            overrides["plasticizer_practical_max_wt_pct"] = st.number_input(
                t("bench_plasticizer_practical"),
                min_value=0.0,
                max_value=100.0,
                step=2.0,
                help=t(BENCHMARK_FIELD_HELP_KEYS["plasticizer_practical_max_wt_pct"]),
                key=f"bench_{track.value}_plasticizer_practical_max_wt_pct",
            )
            overrides["plasticizer_borderline_max_wt_pct"] = st.number_input(
                t("bench_plasticizer_borderline"),
                min_value=0.0,
                max_value=100.0,
                step=2.0,
                help=t(BENCHMARK_FIELD_HELP_KEYS["plasticizer_borderline_max_wt_pct"]),
                key=f"bench_{track.value}_plasticizer_borderline_max_wt_pct",
            )

        if "stack_pressure" in applicable:
            overrides["stack_pressure_practical_max_MPa"] = st.number_input(
                t("bench_pressure_practical"),
                min_value=0.0,
                max_value=100.0,
                step=0.5,
                help=t(BENCHMARK_FIELD_HELP_KEYS["stack_pressure_practical_max_MPa"]),
                key=f"bench_{track.value}_stack_pressure_practical_max_MPa",
            )
            overrides["stack_pressure_borderline_max_MPa"] = st.number_input(
                t("bench_pressure_borderline"),
                min_value=0.0,
                max_value=200.0,
                step=1.0,
                help=t(BENCHMARK_FIELD_HELP_KEYS["stack_pressure_borderline_max_MPa"]),
                key=f"bench_{track.value}_stack_pressure_borderline_max_MPa",
            )

        if "separator_thickness" in applicable:
            overrides["separator_thickness_practical_max_um"] = st.number_input(
                t("bench_sep_practical"),
                min_value=5.0,
                max_value=500.0,
                step=5.0,
                help=t(BENCHMARK_FIELD_HELP_KEYS["separator_thickness_practical_max_um"]),
                key=f"bench_{track.value}_separator_thickness_practical_max_um",
            )
            overrides["separator_thickness_borderline_max_um"] = st.number_input(
                t("bench_sep_borderline"),
                min_value=5.0,
                max_value=500.0,
                step=10.0,
                help=t(BENCHMARK_FIELD_HELP_KEYS["separator_thickness_borderline_max_um"]),
                key=f"bench_{track.value}_separator_thickness_borderline_max_um",
            )

        if "operating_temp" in applicable:
            overrides["operating_temp_practical_max_C"] = st.number_input(
                t("bench_temp_practical"),
                min_value=-40.0,
                max_value=100.0,
                step=5.0,
                help=t(BENCHMARK_FIELD_HELP_KEYS["operating_temp_practical_max_C"]),
                key=f"bench_{track.value}_operating_temp_practical_max_C",
            )
            overrides["operating_temp_borderline_max_C"] = st.number_input(
                t("bench_temp_borderline"),
                min_value=-20.0,
                max_value=120.0,
                step=5.0,
                help=t(BENCHMARK_FIELD_HELP_KEYS["operating_temp_borderline_max_C"]),
                key=f"bench_{track.value}_operating_temp_borderline_max_C",
            )
            overrides["operating_temp_elevated_gap_min_C"] = st.number_input(
                t("bench_temp_gap"),
                min_value=0.0,
                max_value=150.0,
                step=5.0,
                help=t(BENCHMARK_FIELD_HELP_KEYS["operating_temp_elevated_gap_min_C"]),
                key=f"bench_{track.value}_operating_temp_elevated_gap_min_C",
            )

        bench_warnings = _collect_benchmark_warnings(overrides, lang)
        if bench_warnings:
            for msg in bench_warnings:
                st.warning(msg, icon=":material/warning:")
        else:
            try:
                validated = get_benchmark_profile(track, overrides=overrides)
                st.session_state["benchmark_profiles"][track.value] = validated
                profile = validated
            except (ValidationError, ValueError):
                st.warning(t("sidebar_benchmarks_invalid"), icon=":material/warning:")

        st.button(
            t("sidebar_benchmarks_reset"),
            icon=":material/restart_alt:",
            on_click=_reset_benchmarks_cb,
            args=(track.value,),
            key=f"sidebar_bench_reset_btn_{track.value}",
            width="stretch",
        )
        if st.session_state.pop("_bench_reset_flash", False):
            st.caption(f":material/check: {t('sidebar_benchmarks_reset_toast')}")

    return profile


# =============================================================================
# Main Application Entrypoint
# =============================================================================


def main() -> None:
    """Run the Li-Scout 4-tab Streamlit application."""
    st.set_page_config(
        page_title="Li-Scout",
        page_icon=":material/battery_charging_full:",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    init_session_state()
    inject_global_styles()

    lang, workspace_mode, active_track, benchmark_profile, summary_slot = _render_sidebar()

    def t(key: str, **kwargs: object) -> str:
        return get_text(key, lang, **kwargs)

    # Top Header & Active Context Strip (badge slot populated after active tab settles)
    st.title(t("app_title"))
    st.caption(t("app_subtitle"))
    header_badges_slot = st.container()

    # Top-Level 4-Tab Router (preserves active tab index across language switches
    # with a stable `element_id` by seeding `st.session_state[tab_key]` instead of
    # mutating `default=` on every tab change)
    tab_labels: Tuple[str, ...] = tuple(t(k) for k in TAB_LABEL_KEYS)
    active_tab_idx = int(st.session_state.get("active_tab_idx", 0))
    if not (0 <= active_tab_idx < len(tab_labels)):
        active_tab_idx = 0
        st.session_state["active_tab_idx"] = 0

    tab_widget_key = f"main_tabs_{lang}"
    if (
        tab_widget_key not in st.session_state
        or st.session_state[tab_widget_key] not in tab_labels
    ):
        st.session_state[tab_widget_key] = tab_labels[active_tab_idx]

    tab1, tab2, tab3, tab4 = st.tabs(
        list(tab_labels),
        key=tab_widget_key,
        on_change=_on_tab_change_cb,
        args=(lang, tab_labels),
    )

    for idx, tab_container in enumerate((tab1, tab2, tab3, tab4)):
        if tab_container.open:
            st.session_state["active_tab_idx"] = idx
            break

    # Auto-pause Tab 1 Auto-Sweep whenever the user navigates away from Tab 1
    if not tab1.open and st.session_state.get("lit_sweep_active", False):
        pause_active_sweep()

    gemini_api_key = (st.session_state.get("gemini_api_key") or "").strip()
    openalex_api_key = (st.session_state.get("openalex_api_key") or "").strip()
    gemini_model = (
        st.session_state.get("gemini_model")
        or st.session_state.get("tier1_model")
        or DEFAULT_TIER1_MODEL
    )

    if tab1.open:
        with tab1:
            render_literature_tab(
                lang=lang,
                active_track=active_track,
                gemini_api_key=gemini_api_key,
                tier1_model=gemini_model,
                openalex_api_key=openalex_api_key,
            )

    if tab2.open:
        with tab2:
            render_reality_audit_tab(
                lang=lang,
                active_track=active_track,
                benchmark_profile=benchmark_profile,
                gemini_api_key=gemini_api_key,
                gemini_model=gemini_model,
            )

    if tab3.open:
        with tab3:
            render_patents_tab(
                lang=lang,
                active_track=active_track,
                gemini_api_key=gemini_api_key,
                gemini_model=gemini_model,
            )

    if tab4.open:
        with tab4:
            render_brief_tab(
                lang=lang,
                active_track=active_track,
                benchmark_profile=benchmark_profile,
                hydrate_demo_fn=hydrate_demo_workspace,
            )

    # Populate header Shortlist badge and sidebar Workspace Summary with post-tab state
    _populate_header_badges(
        header_badges_slot,
        lang=lang,
        workspace_mode=workspace_mode,
        active_track=active_track,
    )
    _populate_sidebar_summary(summary_slot, lang)


if __name__ == "__main__":
    main()
