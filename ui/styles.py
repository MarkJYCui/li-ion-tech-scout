"""
Minimal, tightly-scoped CSS helpers for the Li-Scout Streamlit Dashboard.

Visual theming (Light/Dark palettes, typography, widget/sidebar borders,
compact padding, and chart/dataframe colors) is configured natively via
`.streamlit/config.toml`. This module keeps only narrow rules that native
theming cannot express—specifically multi-line option wrapping inside
virtualized selectbox dropdowns and SVG legend overflow for Plotly charts.
"""

from __future__ import annotations

import streamlit as st

CUSTOM_CSS = """
<style>
    /* Wrap long translated option labels cleanly inside virtualized selectbox dropdowns */
    ul[data-testid="stSelectboxVirtualDropdown"] {
        max-width: min(92vw, 560px);
    }
    ul[data-testid="stSelectboxVirtualDropdown"] li[role="option"] {
        white-space: normal;
        overflow-wrap: break-word;
        height: auto;
        min-height: 36px;
        padding-top: 6px;
        padding-bottom: 6px;
        line-height: 1.35;
        align-items: flex-start;
    }

    /* Prevent SVG clipPath from truncating long Plotly legend labels */
    .js-plotly-plot .legend .scrollbox,
    .plotly .legend .scrollbox,
    .js-plotly-plot g.legend {
        clip-path: none;
        overflow: visible;
    }
</style>
"""


def inject_global_styles() -> None:
    """Inject minimal tightly-scoped CSS rules into the active Streamlit page."""
    st.html(CUSTOM_CSS)
