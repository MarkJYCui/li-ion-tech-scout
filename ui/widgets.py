"""
Shared language-aware Streamlit widget, badge, and Markdown-escaping helpers for Li-Scout.

Provides:
- `lang_selectbox`: Language-scoped `st.selectbox` synced to a canonical key.
- `lang_segmented_control`: Language-scoped single-select `st.segmented_control`
  synced to a canonical key with deselect protection.
- `lang_pills_multi`: Language-scoped multi-select `st.pills` synced to a
  canonical key.
- `escape_badge_text`: Escape square brackets for Streamlit `:color-badge[...]`
  Markdown pills.
- `escape_markdown_text`: Escape `$` (KaTeX) and inline Markdown metacharacters
  in untrusted text rendered via `st.markdown` or alert banners.
- `format_markdown_blockquote`: Escape `$` / Markdown and prefix every line with
  `> ` so multi-paragraph quotes and claims stay cleanly inside a blockquote.
- `render_table_double_click_hint`: Render a consistent localized caption directly
  above interactive `st.dataframe` / `st.data_editor` tables explaining cell expansion.
- `persistent_expander`: Stateful `st.expander` whose open/closed state persists
  across dynamic label updates, upstream reruns, tab switches, and language toggles.

Scoping each formatted widget's key by `lang` (`f"{canonical_key}_{lang}"`)
forces Streamlit to remount fresh translated option labels immediately on
`EN <-> 简体中文` toggles while keeping one language-independent canonical value
in `st.session_state[canonical_key]`.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Literal, Optional, Sequence, TypeVar

import streamlit as st

from localization import SUPPORTED_LANGUAGES, get_text

T = TypeVar("T")
LabelVisibility = Literal["visible", "hidden", "collapsed"]
PersistStateOption = Optional[Literal["page", "session"]]

_UNSET: Any = object()
_MARKDOWN_ESCAPE_RE = re.compile(r"([\\$*_`~\[\]<>#|])")
_ORDERED_LIST_LINE_RE = re.compile(r"^(\s*\d+)\.(\s+)")
_UNORDERED_LIST_LINE_RE = re.compile(r"^(\s*)([-+])(\s+)")

TABLE_DOUBLE_CLICK_HINT_KEY: str = "common_table_double_click_hint"
TABLE_DOUBLE_CLICK_HINT_EN: str = get_text(TABLE_DOUBLE_CLICK_HINT_KEY, "en")


def render_table_double_click_hint(lang: Optional[str] = None) -> None:
    """Render a short localized caption directly above interactive tables explaining cell expansion."""
    resolved_lang = lang if lang is not None else st.session_state.get("lang", "en")
    st.caption(f":material/info: {get_text(TABLE_DOUBLE_CLICK_HINT_KEY, resolved_lang)}")


def escape_badge_text(text: Any) -> str:
    """Escape square brackets and `$` so Streamlit `:color-badge[...]` syntax stays valid."""
    return str(text).replace("\\", r"\\").replace("$", r"\$").replace("[", r"\[").replace("]", r"\]")


def escape_markdown_text(text: Any) -> str:
    """
    Escape `$` (preventing unintended KaTeX math mode) and inline Markdown
    metacharacters so untrusted literature/patent text renders literally inside
    `st.markdown()` and alert banners.
    """
    raw = str(text)
    if not raw:
        return ""
    return _MARKDOWN_ESCAPE_RE.sub(r"\\\1", raw)


def format_markdown_blockquote(text: Any, *, lead_markdown: str = "") -> str:
    """
    Safely format potentially multi-line untrusted text as a Markdown blockquote.

    Escapes `$` (KaTeX) and Markdown syntax on every line, neutralizes line-leading
    list markers (`1.`, `- `, `+ `), and prefixes every line with `> `.
    """
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = raw.split("\n")
    formatted_lines: List[str] = []
    for idx, line in enumerate(raw_lines):
        escaped = escape_markdown_text(line)
        escaped = _ORDERED_LIST_LINE_RE.sub(r"\1\\.\2", escaped)
        escaped = _UNORDERED_LIST_LINE_RE.sub(r"\1\\\2\3", escaped)
        if idx == 0 and lead_markdown:
            formatted_lines.append(f"> {lead_markdown}{escaped}")
        else:
            formatted_lines.append(f"> {escaped}" if escaped else ">")
    return "\n".join(formatted_lines)


def _resolve_default(options: Sequence[T], default: Any) -> T:
    if not options:
        raise ValueError("options must contain at least one element")
    if default is _UNSET:
        return options[0]
    if default in options:
        return default
    return options[0]


def lang_selectbox(
    label: str,
    options: Sequence[T],
    *,
    canonical_key: str,
    lang: str,
    format_func: Callable[[Any], str] = str,
    default: Any = _UNSET,
    disabled: bool = False,
    help: Optional[str] = None,
    label_visibility: LabelVisibility = "visible",
    width: Literal["stretch"] | int = "stretch",
    persist_state: PersistStateOption = None,
    extra_on_change: Optional[Callable[[], None]] = None,
) -> T:
    """
    Render a language-safe `st.selectbox` whose widget key is scoped by `lang`
    while synchronizing a language-independent `canonical_key` in session state.
    """
    opts = list(options)
    fallback = _resolve_default(opts, default)

    current_val = st.session_state.get(canonical_key, fallback)
    if current_val not in opts:
        current_val = fallback
        st.session_state[canonical_key] = current_val

    widget_key = f"{canonical_key}_{lang}"
    if widget_key not in st.session_state or st.session_state[widget_key] not in opts:
        st.session_state[widget_key] = current_val

    def _sync_cb() -> None:
        val = st.session_state.get(widget_key)
        if val in opts:
            st.session_state[canonical_key] = val
            for other_lang in SUPPORTED_LANGUAGES:
                if other_lang != lang:
                    st.session_state[f"{canonical_key}_{other_lang}"] = val
        if callable(extra_on_change):
            extra_on_change()

    selected = st.selectbox(
        label,
        options=opts,
        format_func=format_func,
        key=widget_key,
        on_change=_sync_cb,
        disabled=disabled,
        help=help,
        label_visibility=label_visibility,
        width=width,
        persist_state=persist_state,
    )
    resolved: T = selected if selected in opts else current_val
    st.session_state[canonical_key] = resolved
    for other_lang in SUPPORTED_LANGUAGES:
        if other_lang != lang:
            st.session_state[f"{canonical_key}_{other_lang}"] = resolved
    return resolved


def lang_segmented_control(
    label: str,
    options: Sequence[T],
    *,
    canonical_key: str,
    lang: str,
    format_func: Callable[[Any], str] = str,
    default: Any = _UNSET,
    disabled: bool = False,
    help: Optional[str] = None,
    label_visibility: LabelVisibility = "visible",
    width: Literal["content", "stretch"] | int = "content",
    wrap: Optional[bool] = None,
    persist_state: PersistStateOption = None,
    extra_on_change: Optional[Callable[[], None]] = None,
) -> T:
    """
    Render a language-safe single-select `st.segmented_control` scoped by `lang`
    with canonical session-state sync and guard against accidental deselection.
    """
    opts = list(options)
    fallback = _resolve_default(opts, default)

    current_val = st.session_state.get(canonical_key, fallback)
    if current_val not in opts:
        current_val = fallback
        st.session_state[canonical_key] = current_val

    widget_key = f"{canonical_key}_{lang}"
    if widget_key not in st.session_state or st.session_state[widget_key] not in opts:
        st.session_state[widget_key] = current_val

    def _sync_cb() -> None:
        val = st.session_state.get(widget_key)
        if val in opts:
            st.session_state[canonical_key] = val
            for other_lang in SUPPORTED_LANGUAGES:
                if other_lang != lang:
                    st.session_state[f"{canonical_key}_{other_lang}"] = val
        else:
            st.session_state[widget_key] = st.session_state.get(canonical_key, fallback)
        if callable(extra_on_change):
            extra_on_change()

    selected = st.segmented_control(
        label,
        options=opts,
        selection_mode="single",
        format_func=format_func,
        key=widget_key,
        on_change=_sync_cb,
        disabled=disabled,
        help=help,
        label_visibility=label_visibility,
        width=width,
        wrap=wrap,
        persist_state=persist_state,
    )
    resolved: T = selected if selected in opts else current_val
    st.session_state[canonical_key] = resolved
    for other_lang in SUPPORTED_LANGUAGES:
        if other_lang != lang:
            st.session_state[f"{canonical_key}_{other_lang}"] = resolved
    return resolved


def lang_pills_multi(
    label: str,
    options: Sequence[T],
    *,
    canonical_key: str,
    lang: str,
    format_func: Callable[[Any], str] = str,
    default: Optional[Sequence[T]] = None,
    disabled: bool = False,
    help: Optional[str] = None,
    label_visibility: LabelVisibility = "visible",
    width: Literal["content", "stretch"] | int = "content",
    wrap: Optional[bool] = True,
    persist_state: PersistStateOption = None,
    extra_on_change: Optional[Callable[[], None]] = None,
) -> List[T]:
    """
    Render a language-safe multi-select `st.pills` control scoped by `lang`
    while synchronizing a canonical list value in session state.
    """
    opts = list(options)
    if canonical_key not in st.session_state:
        initial = [v for v in (default or ()) if v in opts]
        st.session_state[canonical_key] = initial
    else:
        raw_current = st.session_state.get(canonical_key) or []
        st.session_state[canonical_key] = [v for v in raw_current if v in opts]

    current_vals: List[T] = list(st.session_state[canonical_key])
    widget_key = f"{canonical_key}_{lang}"
    if widget_key not in st.session_state:
        st.session_state[widget_key] = list(current_vals)
    else:
        existing_w = st.session_state.get(widget_key) or []
        if any(v not in opts for v in existing_w):
            st.session_state[widget_key] = [v for v in existing_w if v in opts]

    def _sync_cb() -> None:
        val = list(st.session_state.get(widget_key) or [])
        cleaned = [v for v in val if v in opts]
        st.session_state[canonical_key] = cleaned
        for other_lang in SUPPORTED_LANGUAGES:
            if other_lang != lang:
                st.session_state[f"{canonical_key}_{other_lang}"] = list(cleaned)
        if callable(extra_on_change):
            extra_on_change()

    selected = st.pills(
        label,
        options=opts,
        selection_mode="multi",
        format_func=format_func,
        key=widget_key,
        on_change=_sync_cb,
        disabled=disabled,
        help=help,
        label_visibility=label_visibility,
        width=width,
        wrap=wrap,
        persist_state=persist_state,
    )
    cleaned_sel: List[T] = [v for v in (selected or []) if v in opts]
    st.session_state[canonical_key] = cleaned_sel
    for other_lang in SUPPORTED_LANGUAGES:
        if other_lang != lang:
            st.session_state[f"{canonical_key}_{other_lang}"] = list(cleaned_sel)
    return cleaned_sel


def persistent_expander(
    label: str,
    *,
    key: str,
    default_expanded: bool = False,
    icon: Optional[str] = None,
    type: Literal["default", "compact", "step"] = "default",
    width: Literal["stretch"] | int = "stretch",
) -> Any:
    """
    Render a stateful `st.expander` whose open/closed state persists across:
    - Dynamic `label` changes (e.g., active track switches, quote/count updates, EN <-> ZH),
    - Conditional tab unmounting (`if tabN.open:`), and
    - Upstream widget reruns, while respecting both user clicks and programmatic
      `st.session_state[key] = True/False` updates.

    Passing a constant `expanded=False` avoids `element_id` churn when callers pass
    dynamic `default_expanded` expressions, while `st.session_state[key]` controls
    the exact rendered open/closed state cleanly with zero Streamlit warnings.
    """
    store: Dict[str, bool] = st.session_state.setdefault("_persisted_expanders", {})
    labels: Dict[str, str] = st.session_state.setdefault("_persisted_expander_labels", {})

    if key in st.session_state:
        store[key] = bool(st.session_state[key])
    elif key not in store:
        store[key] = bool(default_expanded)

    target = bool(store[key])
    label_changed = labels.get(key) != label
    labels[key] = label

    def _on_toggle() -> None:
        if key in st.session_state:
            st.session_state.setdefault("_persisted_expanders", {})[key] = bool(
                st.session_state[key]
            )

    if (key not in st.session_state) or label_changed:
        st.session_state[key] = target

    return st.expander(
        label,
        expanded=False,
        key=key,
        icon=icon,
        type=type,
        width=width,
        on_change=_on_toggle,
    )
