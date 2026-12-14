"""
Unit tests, real-backend (`rapidfuzz` + `pdfplumber`) integration tests,
and headless `AppTest` UI verification for `ui/tab_patents.py` and its
`app.py` integration (Tasks T11a & T14l).
"""

from __future__ import annotations

import ast
import io
import json
from pathlib import Path
from typing import Sequence

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

import app as app_module
from localization import get_text, missing_keys
from models import AssigneeCategory, Claim1ReviewCard, PatentLandscapeSummary, TechTrack
from patents.analyzer import get_fuzzy_backend
from patents.parser import is_lens_id_patent_url
from samples.demo_loader import (
    DEMO_QSE_ID,
    DEMO_SSB_ID,
    load_demo_bundle,
    load_demo_claim1_samples,
    load_demo_patent_csv_path,
)
from ui import tab_patents
from ui.tab_patents import (
    _build_whitespace_visual_pieces,
    _cached_analyze_patent_landscape,
    analyze_claim1_input,
    build_assignee_categories_echarts_option,
    build_crossover_dataframe,
    build_families_by_year_echarts_option,
    build_families_explorer_dataframe,
    build_patent_analysis_signature,
    build_patent_chart_alts,
    build_patent_links,
    build_top_assignees_dataframe,
    build_whitespace_heatmap_echarts_option,
    build_whitespace_opportunities_dataframe,
    compute_patent_portfolio_kpis,
    compute_whitespace_heatmap_height,
    format_claim1_card_option_label,
    format_claim_engine_label,
    format_fuzzy_backend_label,
    format_ipc_preset_label,
    format_risk_badge,
    format_risk_short_label,
    format_truncated_chem_title,
    get_cached_patent_landscape,
    get_localized_category_label,
    localize_assignee_display,
    parse_uploaded_patent_files,
)
from ui.widgets import TABLE_DOUBLE_CLICK_HINT_EN, format_markdown_blockquote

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
            f"6 0 obj\n<< /Title ({_pdf_escape(title)}) >>\nendobj\n".encode(
                "latin-1", errors="ignore"
            )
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
# 1. Import Smoke, Bilingual Parity, Badges & Links Tests
# =============================================================================


class TestTab3SmokeAndHelpers:
    def test_imports_bilingual_parity_and_real_rapidfuzz(self) -> None:
        assert callable(tab_patents.render_patents_tab)
        assert callable(app_module.main)
        assert missing_keys() == {}
        assert get_fuzzy_backend() == "rapidfuzz"

        # U-12 & U-15: Verify zero plotly imports and explicit key=/alt= on all charts & dataframes
        tab3_src = Path(tab_patents.__file__).read_text(encoding="utf-8")
        tree = ast.parse(tab3_src)
        imported_modules = set()
        chart_calls = 0
        df_calls = 0
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_modules.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.add(node.module.split(".")[0])
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("echarts_chart", "dataframe")
            ):
                kw_names = {kw.arg for kw in node.keywords if kw.arg}
                assert "key" in kw_names, f"Missing key= on st.{node.func.attr} at line {node.lineno}"
                assert "alt" in kw_names, f"Missing alt= on st.{node.func.attr} at line {node.lineno}"
                if node.func.attr == "echarts_chart":
                    chart_calls += 1
                else:
                    df_calls += 1
        assert "plotly" not in imported_modules
        assert "plotly_chart" not in tab3_src
        assert chart_calls == 3
        assert df_calls == 4

    def test_u13_zh_claim1_labels_and_u16_chem_truncation_and_blockquote(self) -> None:
        # U-13: Blank patent/assignee & risk levels fully localized in ZH (zero EN leaks)
        blank_high = Claim1ReviewCard(
            patent_number=None,
            assignee=None,
            raw_claim_text="1. A solid electrolyte membrane...",
            risk_level="high",
        )
        blank_med = blank_high.model_copy(update={"risk_level": "medium"})
        blank_low = blank_high.model_copy(update={"risk_level": "low"})

        zh_high = format_claim1_card_option_label(blank_high, "zh")
        zh_med = format_claim1_card_option_label(blank_med, "zh")
        zh_low = format_claim1_card_option_label(blank_low, "zh")

        assert "自定义权利要求" in zh_high
        assert "未指定专利权人" in zh_high
        assert "[高]" in zh_high
        assert "[中]" in zh_med
        assert "[低]" in zh_low
        for label in (zh_high, zh_med, zh_low):
            assert "Custom Claim" not in label
            assert "Unspecified Assignee" not in label
            assert "[HIGH]" not in label
            assert "[MEDIUM]" not in label
            assert "[LOW]" not in label

        zh_hk_high = format_claim1_card_option_label(blank_high, "zh-HK")
        assert "自訂權利要求" in zh_hk_high
        assert "未指定專利權人" in zh_hk_high
        assert "[高]" in zh_hk_high

        assert format_risk_short_label("high", "en") == "HIGH"
        assert format_risk_short_label("medium", "en") == "MEDIUM"
        assert format_risk_short_label("low", "en") == "LOW"
        assert localize_assignee_display("Unknown", "zh") == "未知"
        assert localize_assignee_display("", "zh") == "未知"
        assert localize_assignee_display("Unknown", "zh-HK") == "未知"
        assert localize_assignee_display("Unknown", "en") == "Unknown"
        assert localize_assignee_display("CATL", "zh") == "CATL"

        # U-16: Chemical formatting runs BEFORE word-boundary truncation with "…"
        long_title = (
            "Quasi-solid lithium battery with Li6PS5Cl argyrodite and LiPF6 carbonate "
            "electrolyte operating at 4.5 mAh/cm2"
        )
        truncated = format_truncated_chem_title(long_title, max_chars=52)
        assert "Li₆PS₅Cl" in truncated
        assert truncated.endswith("…")
        assert len(truncated) <= 53
        # Short title is formatted cleanly without trailing ellipsis
        short_formatted = format_truncated_chem_title("LiFePO4 cathode with LiPF6", max_chars=60)
        assert short_formatted == "LiFePO₄ cathode with LiPF₆"
        assert not short_formatted.endswith("…")

        # U-16: Multi-paragraph Claim 1 with $, *, _, numbered list safely blockquoted
        raw_claim = (
            "1. A battery costing $100/kWh with *crosslinked* _gel_ electrolyte.\n\n"
            "2. Wherein cost is < $80/kWh."
        )
        bq = format_markdown_blockquote(raw_claim)
        lines = bq.splitlines()
        assert len(lines) == 3
        assert all(line.startswith(">") for line in lines)
        assert r"\$100" in bq
        assert r"\$80" in bq
        assert r"\*crosslinked\*" in bq
        assert r"\_gel\_" in bq
        assert r"1\. " in lines[0]
        assert r"2\. " in lines[2]

    def test_badges_links_and_plain_language_labels(self) -> None:
        # 1. Legacy Lens.org Lens-ID URL is automatically upgraded to publication-number URL
        gp_url, lens_url = build_patent_links(
            "US 2023/0123456 A1",
            "https://lens.org/059-980-542-194-725",
        )
        assert gp_url == "https://patents.google.com/patent/US20230123456A1/en"
        assert lens_url == "https://www.lens.org/lens/patent/US_2023_0123456_A1"

        # 2. Google Patents record links directly to both GP and Lens publication-number URL
        gp_url2, lens_url2 = build_patent_links(
            "US20230123456A1",
            "https://patents.google.com/patent/US20230123456A1/en",
        )
        assert gp_url2 == "https://patents.google.com/patent/US20230123456A1/en"
        assert lens_url2 == "https://www.lens.org/lens/patent/US_2023_0123456_A1"

        # 3. Standalone publication number (e.g., Claim 1 Review Card) builds both direct URLs
        gp_url3, lens_url3 = build_patent_links("US11735767B2", None)
        assert gp_url3 == "https://patents.google.com/patent/US11735767B2/en"
        assert lens_url3 == "https://www.lens.org/lens/patent/US_11735767_B2"

        # 4. Missing publication ID & missing/search/legacy-ID URL returns (None, None)
        empty_gp, empty_lens = build_patent_links("", None)
        assert empty_gp is None
        assert empty_lens is None
        _, bare_search_lens = build_patent_links(
            "",
            "https://www.lens.org/lens/search/patent/list?q=US11735767B2",
        )
        assert bare_search_lens is None
        _, bare_legacy_lens = build_patent_links("", "https://lens.org/059-980-542-194-725")
        assert bare_legacy_lens is None

        # 5. Non-direct search URL with valid publication ID upgrades to direct document URL
        search_gp, search_lens = build_patent_links(
            "US11735767B2",
            "https://www.lens.org/lens/search/patent/list?q=US11735767B2",
        )
        assert search_gp == "https://patents.google.com/patent/US11735767B2/en"
        assert search_lens == "https://www.lens.org/lens/patent/US_11735767_B2"

        for lang in ("en", "zh", "zh-HK"):
            for level in ("high", "medium", "low"):
                badge = format_risk_badge(level, lang)
                assert "-badge[" in badge
                assert ":material/" in badge
            for cat in AssigneeCategory:
                assert get_localized_category_label(cat, lang)
            assert "H01M 10/0565" in format_ipc_preset_label("H01M 10/0565", lang)
            assert "RapidFuzz" in format_fuzzy_backend_label("rapidfuzz", lang)
            fb_label = format_claim_engine_label("heuristic_fallback", "gemini-3.5-flash-lite", lang)
            assert "heuristic_fallback" not in fb_label

        # Verify finalized Tab 3 IPC/CPC patent category labels across en / zh / zh-HK
        assert format_ipc_preset_label("H01M 10/052", "zh") == "H01M 10/052 · 锂离子与锂金属二次电池"
        assert format_ipc_preset_label("H01M 10/052", "zh-HK") == "H01M 10/052 · 鋰離子與鋰金屬二次電池"
        assert (
            format_ipc_preset_label("H01M 10/0562", "zh")
            == "H01M 10/0562 · 固态电解质（硫化物 / 卤化物 / 氧化物）"
        )
        assert (
            format_ipc_preset_label("H01M 10/0562", "zh-HK")
            == "H01M 10/0562 · 固態電解質（硫化物 / 鹵化物 / 氧化物）"
        )
        assert (
            format_ipc_preset_label("H01M 10/0565", "zh")
            == "H01M 10/0565 · 聚合物与凝胶聚合物电解质（QSE）"
        )
        assert (
            format_ipc_preset_label("H01M 10/0565", "zh-HK")
            == "H01M 10/0565 · 聚合物與凝膠聚合物電解質（QSE）"
        )
        assert format_ipc_preset_label("H01M 10/0567", "zh") == "H01M 10/0567 · 电解质添加剂"
        assert format_ipc_preset_label("H01M 10/0567", "zh-HK") == "H01M 10/0567 · 電解質添加劑"
        assert format_ipc_preset_label("H01M 10/0568", "zh") == "H01M 10/0568 · 锂盐与溶质"
        assert format_ipc_preset_label("H01M 10/0568", "zh-HK") == "H01M 10/0568 · 鋰鹽與溶質"
        assert format_ipc_preset_label("H01M 10/0569", "zh") == "H01M 10/0569 · 非水溶剂"
        assert format_ipc_preset_label("H01M 10/0569", "zh-HK") == "H01M 10/0569 · 非水溶劑"


# =============================================================================
# 2. Pure ECharts Option Builders, Caching, DataFrames & Real-Backend Pipeline
# =============================================================================


class TestTab3ChartsAndDataFrames:
    @pytest.mark.parametrize("bundle_id", [DEMO_QSE_ID, DEMO_SSB_ID])
    @pytest.mark.parametrize("lang", ["en", "zh", "zh-HK"])
    def test_echarts_options_dynamic_alts_and_tables_render_cleanly(
        self, bundle_id: str, lang: str
    ) -> None:
        bundle = load_demo_bundle(bundle_id, lang=lang)
        summary = bundle.patent_summary

        kpis = compute_patent_portfolio_kpis(
            summary, tab1_paper_count=len(bundle.literature_entries)
        )
        assert kpis.unique_families > 0
        assert kpis.raw_records >= kpis.unique_families
        assert kpis.normalized_assignees > 0
        assert kpis.max_family_size >= 2
        assert kpis.crossover_count >= 1

        # Chart 1: Unique Patent Families per Year (ECharts bar + cumulative line)
        spec_year = build_families_by_year_echarts_option(summary, lang=lang)
        assert isinstance(spec_year, dict)
        assert isinstance(spec_year["dataset"]["source"], pd.DataFrame)
        year_df = spec_year["dataset"]["source"]
        assert list(year_df.columns) == ["year", "families", "cumulative"]
        assert len(year_df) == len(summary.families_by_year)
        assert year_df["year"].map(type).eq(str).all()
        assert int(year_df["cumulative"].iloc[-1]) == sum(summary.families_by_year.values())
        assert [s["type"] for s in spec_year["series"]] == ["bar", "line"]
        assert len(spec_year["yAxis"]) == 2
        assert spec_year["yAxis"][0]["minInterval"] == 1
        assert spec_year["yAxis"][1]["splitLine"]["show"] is False

        # Chart 2: Assignee Organization Categories (ECharts horizontal bar)
        spec_cat = build_assignee_categories_echarts_option(summary, lang=lang)
        assert isinstance(spec_cat, dict)
        assert isinstance(spec_cat["dataset"]["source"], pd.DataFrame)
        cat_df = spec_cat["dataset"]["source"]
        assert list(cat_df.columns) == ["category", "families", "share_pct", "count_label"]
        assert int(cat_df["families"].sum()) == summary.unique_family_count
        assert len(spec_cat["series"]) == 1
        assert spec_cat["series"][0]["type"] == "bar"
        assert spec_cat["series"][0]["colorBy"] == "data"
        assert spec_cat["series"][0]["label"]["formatter"] == "{@count_label}"

        # Chart 3: Assignee x CPC White-Space Heatmap (ECharts theme-adaptive visualMap)
        spec_heat = build_whitespace_heatmap_echarts_option(summary, lang=lang)
        assert isinstance(spec_heat, dict)
        assert isinstance(spec_heat["dataset"]["source"], pd.DataFrame)
        heat_df = spec_heat["dataset"]["source"]
        assert list(heat_df.columns) == ["cpc_code", "assignee", "families", "cpc_desc"]
        assert len(spec_heat["yAxis"]["data"]) == len(summary.whitespace_matrix)
        assert spec_heat["series"][0]["type"] == "heatmap"
        assert spec_heat["series"][0]["label"]["show"] is True
        assert spec_heat["visualMap"]["type"] == "piecewise"
        assert spec_heat["visualMap"]["dimension"] == 2
        pieces = spec_heat["visualMap"]["pieces"]
        assert pieces[0]["value"] == 0
        assert pieces[0]["color"].startswith("rgba(")
        # Ensure zero hardcoded #F8FAFC near-white zero-cell fill anywhere in spec
        spec_json = json.dumps(
            {k: v for k, v in spec_heat.items() if k != "dataset"}, ensure_ascii=False
        )
        assert "#F8FAFC" not in spec_json.upper()
        assert compute_whitespace_heatmap_height(summary) >= 340

        # U-15: Dynamic takeaway-oriented alt strings without chart-type prefixes
        alts = build_patent_chart_alts(summary, lang=lang)
        assert set(alts.keys()) == {"families_by_year", "assignee_categories", "whitespace_heatmap"}
        for alt_text in alts.values():
            low = alt_text.lower()
            assert alt_text.strip()
            assert not low.startswith(("bar chart", "horizontal bar", "heatmap", "line chart"))
            assert any(ch.isdigit() for ch in alt_text)

        top_df = build_top_assignees_dataframe(summary.families, lang=lang)
        assert len(top_df) == kpis.normalized_assignees

        opps_df = build_whitespace_opportunities_dataframe(summary.whitespace_matrix, lang=lang)
        assert len(opps_df) >= 1
        desc_col = get_text("tab3_col_cpc_desc", lang)
        heat_descs = set(heat_df["cpc_desc"])
        opps_descs = set(opps_df[desc_col])
        if lang == "zh-HK":
            assert "固態電解質（硫化物 / 鹵化物 / 氧化物）" in heat_descs
            assert "聚合物與凝膠聚合物電解質（QSE）" in opps_descs
            assert "固态电解质（硫化物 / 卤化物 / 氧化物）" not in heat_descs
        elif lang == "zh":
            assert "固态电解质（硫化物 / 卤化物 / 氧化物）" in heat_descs
            assert "聚合物与凝胶聚合物电解质（QSE）" in opps_descs

        fam_df = build_families_explorer_dataframe(summary.families, lang=lang)
        assert len(fam_df) == summary.unique_family_count
        assert fam_df["Google Patents"].str.startswith("https://patents.google.com/patent/").all()
        assert fam_df["Lens.org"].str.startswith("https://www.lens.org/lens/patent/").all()
        assert not fam_df["Lens.org"].map(is_lens_id_patent_url).any()
        assert not fam_df["Google Patents"].str.contains(r"\?q=", regex=True).any()
        assert not fam_df["Lens.org"].str.contains(r"\?q=|/search/", regex=True).any()

        # Filter by category & search query
        cat_filtered = build_families_explorer_dataframe(
            summary.families,
            lang=lang,
            category_filter=AssigneeCategory.CELL_MAKER.value,
        )
        assert len(cat_filtered) > 0
        assert len(cat_filtered) <= len(fam_df)

        cross_df = build_crossover_dataframe(
            summary.paper_patent_crossovers,
            summary.families,
            lang=lang,
        )
        assert len(cross_df) == len(summary.paper_patent_crossovers)
        assert cross_df["Google Patents"].str.startswith("https://patents.google.com/patent/").all()
        assert cross_df["Lens.org"].str.startswith("https://www.lens.org/lens/patent/").all()
        assert not cross_df["Lens.org"].map(is_lens_id_patent_url).any()

    def test_whitespace_heatmap_dynamic_pieces_scale_cleanly_for_high_counts(self) -> None:
        # Verify dynamic piecewise buckets cover [0..max_val] contiguously with <=5 items
        for max_val in (0, 1, 2, 3, 4, 5, 12, 25, 45):
            pieces = _build_whitespace_visual_pieces(max_val)
            assert 1 <= len(pieces) <= 5
            assert pieces[0]["value"] == 0
            covered = set()
            for p in pieces:
                assert p["color"].startswith("rgba(")
                if "value" in p:
                    assert p["value"] not in covered
                    covered.add(p["value"])
                else:
                    for v in range(p["min"], p["max"] + 1):
                        assert v not in covered
                        covered.add(v)
            assert covered == set(range(0, max_val + 1))

        # High-volume matrix (>15 families/cell) builds cleanly with dynamic visualMap
        big_summary = PatentLandscapeSummary(
            whitespace_matrix={
                "Example Cell Corp": {"H01M 10/0562": 45, "H01M 10/0565": 0},
                "Sample Auto OEM": {"H01M 10/0562": 18, "H01M 10/0565": 6},
            }
        )
        spec = build_whitespace_heatmap_echarts_option(big_summary, lang="en")
        assert spec is not None
        assert len(spec["visualMap"]["pieces"]) == 5

    def test_u10_cached_patent_landscape_signature_and_memoization(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bundle = load_demo_bundle(DEMO_QSE_ID, lang="en")
        records = bundle.patent_records
        papers = bundle.literature_entries[:4]
        claims = [s.review_card for s in bundle.claim1_samples]

        # Signature is order-independent on ipc_presets and sensitive to every input axis
        sig_base = build_patent_analysis_signature(
            records,
            papers=papers,
            ipc_presets=["H01M 10/0565", "H01M 10/0567"],
            claim_reviews=claims,
            top_n_assignees=12,
        )
        sig_reordered = build_patent_analysis_signature(
            records,
            papers=papers,
            ipc_presets=["H01M 10/0567", "H01M 10/0565"],
            claim_reviews=claims,
            top_n_assignees=12,
        )
        assert sig_base == sig_reordered
        assert sig_base != build_patent_analysis_signature(
            records, papers=papers, ipc_presets=["H01M 10/0565"], claim_reviews=claims, top_n_assignees=12
        )
        assert sig_base != build_patent_analysis_signature(
            records, papers=None, ipc_presets=["H01M 10/0565", "H01M 10/0567"], claim_reviews=claims, top_n_assignees=12
        )
        assert sig_base != build_patent_analysis_signature(
            records, papers=papers, ipc_presets=["H01M 10/0565", "H01M 10/0567"], claim_reviews=[], top_n_assignees=12
        )
        assert sig_base != build_patent_analysis_signature(
            records, papers=papers, ipc_presets=["H01M 10/0565", "H01M 10/0567"], claim_reviews=claims, top_n_assignees=8
        )

        # Verify cache memoization: repeated identical calls invoke analyze_patent_landscape ONCE
        _cached_analyze_patent_landscape.clear()
        real_analyze = tab_patents.analyze_patent_landscape
        call_count = {"n": 0}

        def _counting_analyze(*args, **kwargs):
            call_count["n"] += 1
            return real_analyze(*args, **kwargs)

        monkeypatch.setattr(tab_patents, "analyze_patent_landscape", _counting_analyze)
        s1 = get_cached_patent_landscape(
            records, papers=papers, ipc_presets=["H01M 10/0565"], claim_reviews=claims, top_n_assignees=10
        )
        s2 = get_cached_patent_landscape(
            records, papers=papers, ipc_presets=["H01M 10/0565"], claim_reviews=claims, top_n_assignees=10
        )
        assert call_count["n"] == 1
        assert s1.unique_family_count == s2.unique_family_count

        # Changing top_n invalidates cache and runs once more
        get_cached_patent_landscape(
            records, papers=papers, ipc_presets=["H01M 10/0565"], claim_reviews=claims, top_n_assignees=6
        )
        assert call_count["n"] == 2
        _cached_analyze_patent_landscape.clear()

    def test_uploaded_lens_and_isolated_google_csv_plus_pdfplumber_claim1(self) -> None:
        lens_path = load_demo_patent_csv_path(DEMO_QSE_ID, source_format="lens")
        # Isolated Google Patents CSV upload fixture strictly inside tests/
        gp_fixture_bytes = (
            "search URL: https://patents.google.com/?q=gel+polymer+electrolyte\n"
            "id,title,assignee,inventor/author,priority date,filing/creation date,publication date,grant date,result link,representative figure link\n"
            'US-20250009999-A1,"Fixture Gel Polymer Electrolyte","Sample Corp.","Doe, Jane",2024-01-01,2024-06-01,2025-01-01,,https://patents.google.com/patent/US20250009999A1/en,\n'
        ).encode("utf-8")

        records, errors = parse_uploaded_patent_files(
            [
                (lens_path.name, lens_path.read_bytes()),
                ("google_fixture.csv", gp_fixture_bytes),
            ],
            source_format="auto",
        )
        assert errors == []
        assert len(records) >= 101
        assert any(r.source_format == "google_patents" for r in records)
        assert any(r.source_format == "lens" for r in records)

        # Real unmocked pdfplumber extraction of Claim 1 from a patent PDF
        patent_pdf = _make_minimal_pdf_bytes(
            [
                "(10) Pub. No.: US 2025/0044110 A1",
                "(71) Applicant: Contemporary Amperex Technology Co., Limited",
                "What is claimed is:",
                "1. A quasi-solid lithium metal battery comprising a cathode, a lithium anode, "
                "and an in-situ thermally polymerized gel polymer electrolyte having a thickness "
                "of 15 um to 30 um containing 12 wt% to 20 wt% fluorinated carbonate plasticizer "
                "and 1.2 M LiFSI salt exhibiting an ionic conductivity of at least 1.4 mS/cm.",
                "2. The battery of claim 1, wherein the cathode is NCM811.",
            ],
            title="US20250044110A1",
        )
        card, method, fallback_reason = analyze_claim1_input(
            pdf_bytes=patent_pdf,
            pdf_filename="US20250044110A1.pdf",
            gemini_api_key="",
        )
        assert method == "heuristic"
        assert fallback_reason is None
        assert card.patent_number == "US20250044110A1"
        assert card.assignee == "CATL"
        assert any("15 um to 30 um" in r for r in card.numerical_ranges_claimed)
        assert any("12 wt% to 20 wt%" in r for r in card.numerical_ranges_claimed)
        assert "The battery of claim 1" not in card.raw_claim_text


# =============================================================================
# 3. Headless Streamlit AppTest UI Verification for Tab 3
# =============================================================================


def _tab3_harness_script(
    lang: str,
    track_value: str,
    load_demo: bool,
) -> None:
    import streamlit as st

    from models import TechTrack
    from samples.demo_loader import DEMO_QSE_ID, DEMO_SSB_ID, load_demo_bundle
    from ui.tab_patents import render_patents_tab

    st.session_state.setdefault("lang", lang)
    track = TechTrack.coerce(track_value)

    if load_demo and not st.session_state.get("_t3_harness_seeded"):
        bid = DEMO_SSB_ID if track == TechTrack.SSB else DEMO_QSE_ID
        bundle = load_demo_bundle(bid, lang=st.session_state["lang"])
        st.session_state["lit_entries"] = list(bundle.literature_entries)
        st.session_state["lit_shortlist_ids"] = {
            e.paper.paper_id
            for e in bundle.literature_entries
            if e.shortlisted or e.paper.shortlisted
        }
        st.session_state["patent_records"] = list(bundle.patent_records)
        st.session_state["patent_summary"] = bundle.patent_summary
        st.session_state["claim1_samples"] = list(bundle.claim1_samples)
        st.session_state["claim1_reviews"] = [s.review_card for s in bundle.claim1_samples]
        st.session_state["_t3_harness_seeded"] = True

    render_patents_tab(
        lang=st.session_state["lang"],
        active_track=track,
        gemini_api_key="",
    )


class TestTab3AppTestUI:
    def test_standalone_csv_upload_single_analysis_ipc_pills_and_claim1_flow(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        lens_path = load_demo_patent_csv_path(DEMO_QSE_ID, source_format="lens")

        _cached_analyze_patent_landscape.clear()
        real_analyze = tab_patents.analyze_patent_landscape
        analyze_calls = {"n": 0}

        def _spy_analyze(*args, **kwargs):
            analyze_calls["n"] += 1
            return real_analyze(*args, **kwargs)

        monkeypatch.setattr(tab_patents, "analyze_patent_landscape", _spy_analyze)

        # Start 100% standalone with zero papers and zero patents
        at = AppTest.from_function(
            _tab3_harness_script,
            args=("en", TechTrack.QSE_LMB.value, False),
        ).run(timeout=15)
        assert not at.exception
        assert len(at.session_state["patent_records"]) == 0
        assert len(at.info) >= 1
        assert analyze_calls["n"] == 0

        # Upload Lens.org CSV directly and click Parse & Analyze Patents
        at.file_uploader(key="t3_file_uploader").upload(
            lens_path.name, lens_path.read_bytes()
        )
        at.run(timeout=15)
        assert not at.exception

        at.button(key="t3_ingest_btn").click().run(timeout=15)
        assert not at.exception
        # U-10: CSV ingestion runs analyze_patent_landscape ONCE (eliminated duplicate call)
        assert analyze_calls["n"] == 1
        assert len(at.session_state["patent_records"]) >= 20
        assert at.session_state["patent_summary"] is not None
        total_fams = at.session_state["patent_summary"].unique_family_count
        assert total_fams >= 10
        assert len(at.success) >= 1

        # U-12: Verify all 3 ECharts rendered and zero Plotly charts exist
        assert len(at.echarts_chart) == 3
        assert len(at.get("plotly_chart")) == 0

        # U-10: Search / category filter reruns hit cache (zero additional analyze calls)
        at.text_input(key="t3_family_search").set_value("electrolyte").run(timeout=15)
        assert not at.exception
        assert analyze_calls["n"] == 1

        # Filter by IPC/CPC preset chip H01M 10/0567 (Electrolyte additives)
        at.pills(key="t3_ipc_presets_en").set_value(["H01M 10/0567"]).run(timeout=15)
        assert not at.exception
        assert at.session_state["t3_ipc_presets"] == ["H01M 10/0567"]
        filtered_fams = at.session_state["patent_summary"].unique_family_count
        assert 0 < filtered_fams <= total_fams
        assert analyze_calls["n"] == 2

        # Clear IPC filter back to unfiltered (hits cached unfiltered signature!)
        at.button(key="t3_ipc_clear_btn").click().run(timeout=15)
        assert not at.exception
        assert at.session_state["t3_ipc_presets"] == []
        assert at.session_state["patent_summary"].unique_family_count == total_fams
        assert analyze_calls["n"] == 2

        # Paste custom independent Claim 1 text and analyze
        at.text_input(key="t3_claim1_pub_input").set_value("US20250112233A1")
        at.text_input(key="t3_claim1_assignee_input").set_value("Contemporary Amperex Technology Co., Limited")
        at.text_area(key="t3_claim1_text_input").set_value(
            "1. A lithium metal battery comprising a cathode, a lithium metal anode, and an "
            "in-situ crosslinked gel polymer electrolyte membrane of 15 um to 25 um thickness "
            "containing 10 wt% to 18 wt% fluorinated solvent and 1.5 M LiFSI salt."
        )
        at.button(key="t3_claim1_analyze_btn").click().run(timeout=15)
        assert not at.exception
        assert len(at.session_state["claim1_reviews"]) == 1
        card = at.session_state["claim1_reviews"][0]
        assert card.patent_number == "US20250112233A1"
        assert card.assignee == "CATL"
        custom_link_urls = [btn.url for btn in at.link_button]
        assert "https://patents.google.com/patent/US20250112233A1/en" in custom_link_urls
        assert "https://www.lens.org/lens/patent/US_2025_0112233_A1" in custom_link_urls

        # Clear patents + load Demo SSB button: custom user card preserved alongside SSB demo cards
        at.button(key="t3_clear_patents_btn").click().run(timeout=15)
        assert not at.exception
        assert len(at.session_state["patent_records"]) == 0

        at.button(key="t3_load_demo_ssb_btn").click().run(timeout=15)
        assert not at.exception
        assert len(at.session_state["patent_records"]) >= 20
        assert at.session_state["patent_summary"].unique_family_count >= 10
        pub_nums = {c.patent_number for c in at.session_state["claim1_reviews"]}
        assert "US20250112233A1" in pub_nums
        ssb_demo_pubs = {s.review_card.patent_number for s in load_demo_claim1_samples(DEMO_SSB_ID)}
        assert ssb_demo_pubs.issubset(pub_nums)
        _cached_analyze_patent_landscape.clear()

    def test_u06_demo_qse_to_ssb_replaces_demo_claim1_cards_cleanly(self) -> None:
        qse_pubs = {s.review_card.patent_number for s in load_demo_claim1_samples(DEMO_QSE_ID)}
        ssb_pubs = {s.review_card.patent_number for s in load_demo_claim1_samples(DEMO_SSB_ID)}
        assert qse_pubs.isdisjoint(ssb_pubs)

        # Boot with Demo QSE seeded
        at = AppTest.from_function(
            _tab3_harness_script,
            args=("en", TechTrack.QSE_LMB.value, True),
        ).run(timeout=15)
        assert not at.exception
        initial_pubs = {c.patent_number for c in at.session_state["claim1_reviews"]}
        assert initial_pubs == qse_pubs

        # Switch to Demo SSB via Tab 3 button: QSE Claim 1 cards must be fully replaced by SSB cards
        at.button(key="t3_load_demo_ssb_btn").click().run(timeout=15)
        assert not at.exception
        after_ssb_pubs = {c.patent_number for c in at.session_state["claim1_reviews"]}
        assert after_ssb_pubs == ssb_pubs
        assert after_ssb_pubs.isdisjoint(qse_pubs)
        assert {c.patent_number for c in at.session_state["patent_summary"].claim_reviews} == ssb_pubs

        # Add a custom user card, then switch Demo SSB -> Demo QSE: SSB replaced, custom preserved
        at.text_input(key="t3_claim1_pub_input").set_value("US20259998888A1")
        at.text_input(key="t3_claim1_assignee_input").set_value("Example Battery Labs")
        at.text_area(key="t3_claim1_text_input").set_value(
            "1. A lithium metal cell comprising a solid separator of 20 um thickness."
        )
        at.button(key="t3_claim1_analyze_btn").click().run(timeout=15)
        assert not at.exception

        at.button(key="t3_load_demo_qse_btn").click().run(timeout=15)
        assert not at.exception
        after_qse_pubs = {c.patent_number for c in at.session_state["claim1_reviews"]}
        assert qse_pubs.issubset(after_qse_pubs)
        assert "US20259998888A1" in after_qse_pubs
        assert after_qse_pubs.isdisjoint(ssb_pubs)

        # Clear cards syncs immediately to patent_summary.claim_reviews
        at.button(key="t3_claim1_clear_btn").click().run(timeout=15)
        assert not at.exception
        assert at.session_state["claim1_reviews"] == []
        assert at.session_state["patent_summary"].claim_reviews == []

    def test_demo_qse_crossovers_zh_labels_and_lazy_expander(self) -> None:
        at = AppTest.from_function(
            _tab3_harness_script,
            args=("en", TechTrack.QSE_LMB.value, True),
        ).run(timeout=15)
        assert not at.exception
        summary = at.session_state["patent_summary"]
        assert summary is not None
        assert len(summary.paper_patent_crossovers) >= 2
        assert len(at.echarts_chart) == 3
        assert len(at.get("plotly_chart")) == 0
        # U-10: Collapsed t3_top_assignees_expander defers its dataframe until opened (3 rendered)
        assert len(at.dataframe) == 3

        # Verify rendered Tab 3 tables (Families Explorer + Crossovers) and Claim 1 link buttons
        # all use working publication-number Lens.org URLs
        lens_tables = [df.value for df in at.dataframe if "Lens.org" in df.value.columns]
        assert len(lens_tables) == 2
        fam_table, cross_table = lens_tables
        assert len(fam_table) == summary.unique_family_count
        assert fam_table["Lens.org"].str.startswith("https://www.lens.org/lens/patent/").all()
        assert not fam_table["Lens.org"].map(is_lens_id_patent_url).any()

        assert len(cross_table) == len(summary.paper_patent_crossovers)
        assert cross_table["Lens.org"].str.startswith("https://www.lens.org/lens/patent/").all()
        assert not cross_table["Lens.org"].map(is_lens_id_patent_url).any()

        link_urls = [btn.url for btn in at.link_button]
        assert "https://www.lens.org/lens/patent/US_11735767_B2" in link_urls
        assert not any(is_lens_id_patent_url(u) for u in link_urls)

        # Switch to second QSE Claim 1 card (CATL US20250357535A1) and check slash-to-underscore URL
        at.selectbox(key="t3_claim1_selected_idx_en").select(1).run(timeout=15)
        assert not at.exception
        link_urls_catl = [btn.url for btn in at.link_button]
        assert "https://www.lens.org/lens/patent/US_2025_0357535_A1" in link_urls_catl

        # Switch back to first card before continuing
        at.selectbox(key="t3_claim1_selected_idx_en").select(0).run(timeout=15)

        # Apply IPC filter + category filter, then switch to 简体中文
        at.pills(key="t3_ipc_presets_en").set_value(["H01M 10/0565"]).run(timeout=15)
        at.selectbox(key="t3_category_filter_en").select(AssigneeCategory.CELL_MAKER.value).run(
            timeout=15
        )
        assert not at.exception

        # Seed a custom card with blank pub & blank assignee to verify U-13 ZH fallback header
        at.session_state["claim1_reviews"] = [
            Claim1ReviewCard(
                patent_number=None,
                assignee=None,
                raw_claim_text="1. A solid-state cell costing $100/kWh.\n\n2. Second clause.",
                risk_level="high",
            )
        ]
        at.session_state["t3_claim1_selected_idx"] = 0
        at.session_state["t3_claim1_selected_idx_zh"] = 0
        at.session_state["lang"] = "zh"
        at.run(timeout=15)
        assert not at.exception
        assert "专利全景与论文专利关联情报" in at.subheader[0].value
        assert at.pills(key="t3_ipc_presets_zh").value == ["H01M 10/0565"]
        assert at.selectbox(key="t3_category_filter_zh").value == AssigneeCategory.CELL_MAKER.value
        assert len(at.echarts_chart) == 3
        assert len(at.get("plotly_chart")) == 0

        # U-13: Verify ZH fallback title renders without leaking English "Claim 1 Review"
        all_md = "\n".join(el.value for el in at.markdown)
        assert "权利要求 1 审阅" in all_md
        assert "Claim 1 Review" not in all_md

        # Switch to Hong Kong Traditional Chinese (zh-HK) and verify Tab 3 header, pills, and Claim 1 card
        at.session_state["lang"] = "zh-HK"
        at.run(timeout=15)
        assert not at.exception
        assert "專利全景與論文專利關聯情報" in at.subheader[0].value
        assert at.pills(key="t3_ipc_presets_zh-HK").value == ["H01M 10/0565"]
        assert at.selectbox(key="t3_category_filter_zh-HK").value == AssigneeCategory.CELL_MAKER.value
        all_md_hk = "\n".join(el.value for el in at.markdown)
        assert "權利要求 1 審閱" in all_md_hk
        assert "Claim 1 Review" not in all_md_hk
        assert any(
            get_text("common_table_double_click_hint", "zh-HK") in c.value for c in at.caption
        )

    def test_u02_persist_state_and_u08_sidebar_kpi_sync_in_full_app(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        assert not at.exception
        assert at.session_state["patent_summary"] is not None
        assert at.session_state["patent_summary"].unique_family_count >= 10

        # Sidebar shows 4 metrics including Patent Families
        assert len(at.sidebar.metric) == 4
        assert at.sidebar.metric[3].value == str(
            at.session_state["patent_summary"].unique_family_count
        )

        # Switch to Tab 3 in the full app shell
        tab1_label = get_text("tab_1_literature", "en")
        tab3_label = get_text("tab_3_patents", "en")
        at.session_state["main_tabs_en"] = tab3_label
        at.run(timeout=20)
        assert not at.exception
        assert {c.key for c in at.echarts_chart} == {
            "t3_chart_families_by_year",
            "t3_chart_assignee_categories",
            "t3_chart_whitespace_heatmap",
        }
        assert len(at.get("plotly_chart")) == 0
        assert len(at.dataframe) == 3

        # U-08: Load Demo SSB in Tab 3 -> sidebar KPI updates immediately on the same run
        at.button(key="t3_load_demo_ssb_btn").click().run(timeout=20)
        assert not at.exception
        ssb_fams = at.session_state["patent_summary"].unique_family_count
        assert at.sidebar.metric[3].value == str(ssb_fams)

        # U-08: Apply IPC filter pill -> sidebar KPI reflects filtered family count immediately
        at.pills(key="t3_ipc_presets_en").set_value(["H01M 10/0562"]).run(timeout=20)
        assert not at.exception
        filtered_fams = at.session_state["patent_summary"].unique_family_count
        assert 0 < filtered_fams <= ssb_fams
        assert at.sidebar.metric[3].value == str(filtered_fams)

        # U-02: Enter stateful Tab 3 drafts & filters, switch away to Tab 1, then return to Tab 3
        at.text_input(key="t3_claim1_pub_input").set_value("US20250777888A1")
        at.text_input(key="t3_claim1_assignee_input").set_value("Sample Battery Corp")
        at.text_area(key="t3_claim1_text_input").set_value(
            "1. A solid-state lithium battery comprising a sulfide electrolyte layer."
        )
        at.text_input(key="t3_family_search").set_value("sulfide")
        at.toggle(key="t3_crossover_shortlist_only").set_value(True)
        at.slider(key="t3_heatmap_top_n").set_value(8)
        at.run(timeout=20)
        assert not at.exception

        # Switch away to Tab 1 (Tab 3 widgets unmount)
        at.session_state["main_tabs_en"] = tab1_label
        at.run(timeout=20)
        assert not at.exception

        # Return to Tab 3: all stateful drafts & filters must remain intact!
        at.session_state["main_tabs_en"] = tab3_label
        at.run(timeout=20)
        assert not at.exception
        assert at.text_input(key="t3_claim1_pub_input").value == "US20250777888A1"
        assert at.text_input(key="t3_claim1_assignee_input").value == "Sample Battery Corp"
        assert (
            at.text_area(key="t3_claim1_text_input").value
            == "1. A solid-state lithium battery comprising a sulfide electrolyte layer."
        )
        assert at.text_input(key="t3_family_search").value == "sulfide"
        assert at.toggle(key="t3_crossover_shortlist_only").value is True
        assert at.slider(key="t3_heatmap_top_n").value == 8

    def test_invalid_api_key_stops_tab3_claim1_immediately_without_fallback(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from patents.analyzer import Claim1Analyzer

        bad_key = "AQ.InvalidTab3UiKey1234567890"
        calls = {"n": 0}

        def reject_key(_self, _client, _types, _prompt: str) -> str:
            calls["n"] += 1
            raise RuntimeError(
                f"401 UNAUTHENTICATED: API key not valid ({bad_key})"
            )

        monkeypatch.setattr(Claim1Analyzer, "_invoke_gemini_once", reject_key)

        at = AppTest.from_file(APP_PATH, default_timeout=20).run()
        at.sidebar.selectbox(key="sidebar_workspace_mode_en").select("custom").run()
        at.sidebar.text_input(key="sidebar_gemini_key_input").set_value(bad_key).run()
        at.session_state["main_tabs_en"] = get_text("tab_3_patents", "en")
        at.run()
        assert not at.exception

        at.text_area(key="t3_claim1_text_input").set_value(
            "1. A quasi-solid lithium metal battery comprising a gel polymer electrolyte."
        ).run()
        at.button(key="t3_claim1_analyze_btn").click().run()
        assert not at.exception

        # Stopped immediately — no offline fallback card created, no success banner, clear invalid-key error
        assert calls["n"] == 1
        assert len(at.session_state["claim1_reviews"]) == 0
        assert len(at.success) == 0
        err_blob = "\n".join(e.value for e in at.error)
        assert "not valid" in err_blob.lower()
        assert bad_key not in err_blob

    def test_table_double_click_hint_renders_for_all_four_tab3_tables(self) -> None:
        at = AppTest.from_function(
            _tab3_harness_script,
            args=("en", TechTrack.QSE_LMB.value, True),
        ).run(timeout=15)
        assert not at.exception

        # Default Demo QSE: White-Space Opportunities (expanded), Families Explorer, and Crossovers render (3)
        # while collapsed Top Assignees expander stays lazy (0 until opened)
        assert len(at.dataframe) == 3
        hint_captions = [c.value for c in at.caption if TABLE_DOUBLE_CLICK_HINT_EN in c.value]
        assert len(hint_captions) == 3
        assert all(":material/info:" in h for h in hint_captions)
        assert any(
            TABLE_DOUBLE_CLICK_HINT_EN in c.value
            for c in at.expander(key="t3_whitespace_opps_expander").caption
        )

        # Open Top Assignees expander -> all 4 Tab 3 tables render with 4 hints
        at.session_state["t3_top_assignees_expander"] = True
        at.run(timeout=15)
        assert not at.exception
        assert len(at.dataframe) == 4
        assert sum(1 for c in at.caption if TABLE_DOUBLE_CLICK_HINT_EN in c.value) == 4
        assert any(
            TABLE_DOUBLE_CLICK_HINT_EN in c.value
            for c in at.expander(key="t3_top_assignees_expander").caption
        )

        # Collapsing White-Space Opportunities expander removes both its table and its hint lazily
        at.session_state["t3_whitespace_opps_expander"] = False
        at.run(timeout=15)
        assert not at.exception
        assert len(at.dataframe) == 3
        assert sum(1 for c in at.caption if TABLE_DOUBLE_CLICK_HINT_EN in c.value) == 3

    def test_tab3_expanders_persist_across_track_ipc_tab_and_lang_changes(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=25).run()
        assert not at.exception

        at.session_state["main_tabs_en"] = get_text("tab_3_patents", "en")
        at.run(timeout=25)
        assert not at.exception

        # Initial defaults: whitespace opps open (lazy df rendered), top assignees & raw claim collapsed
        assert at.expander(key="t3_whitespace_opps_expander").proto.expanded is True
        assert len(at.expander(key="t3_whitespace_opps_expander").dataframe) == 1
        assert at.expander(key="t3_top_assignees_expander").proto.expanded is False
        assert len(at.expander(key="t3_top_assignees_expander").dataframe) == 0
        assert at.expander(key="t3_claim1_raw_expander").proto.expanded is False
        assert len(at.expander(key="t3_claim1_raw_expander").markdown) == 0

        # Open top assignees + raw claim 1, and explicitly collapse whitespace opportunities
        at.session_state["t3_top_assignees_expander"] = True
        at.session_state["t3_claim1_raw_expander"] = True
        at.session_state["t3_whitespace_opps_expander"] = False
        at.run(timeout=25)
        assert not at.exception
        assert at.expander(key="t3_top_assignees_expander").proto.expanded is True
        assert len(at.expander(key="t3_top_assignees_expander").dataframe) == 1
        assert at.expander(key="t3_claim1_raw_expander").proto.expanded is True
        assert len(at.expander(key="t3_claim1_raw_expander").markdown) >= 1
        assert at.expander(key="t3_whitespace_opps_expander").proto.expanded is False
        assert len(at.expander(key="t3_whitespace_opps_expander").dataframe) == 0

        # 1. Switch Active Technology Track (QSE -> SSB)
        at.sidebar.selectbox(key="sidebar_active_track_en").select(TechTrack.SSB).run(timeout=25)
        assert not at.exception
        assert at.expander(key="t3_top_assignees_expander").proto.expanded is True
        assert at.expander(key="t3_claim1_raw_expander").proto.expanded is True
        assert at.expander(key="t3_whitespace_opps_expander").proto.expanded is False

        # 2. Apply an IPC preset filter (changes assignee count in t3_top_assignees_expander label)
        top_lbl_before = at.expander(key="t3_top_assignees_expander").label
        at.pills(key="t3_ipc_presets_en").set_value(["H01M 10/0567"]).run(timeout=25)
        assert not at.exception
        assert at.expander(key="t3_top_assignees_expander").label != top_lbl_before
        assert at.expander(key="t3_top_assignees_expander").proto.expanded is True
        assert len(at.expander(key="t3_top_assignees_expander").dataframe) == 1
        assert at.expander(key="t3_claim1_raw_expander").proto.expanded is True
        assert at.expander(key="t3_whitespace_opps_expander").proto.expanded is False

        # 3. Switch Tab 3 -> Tab 1 -> Tab 3
        at.session_state["main_tabs_en"] = get_text("tab_1_literature", "en")
        at.run(timeout=25)
        assert not at.exception
        at.session_state["main_tabs_en"] = get_text("tab_3_patents", "en")
        at.run(timeout=25)
        assert not at.exception
        assert at.expander(key="t3_top_assignees_expander").proto.expanded is True
        assert at.expander(key="t3_claim1_raw_expander").proto.expanded is True
        assert at.expander(key="t3_whitespace_opps_expander").proto.expanded is False
        assert len(at.expander(key="t3_whitespace_opps_expander").dataframe) == 0

        # 4. Toggle EN -> ZH -> EN
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("zh").run(timeout=25)
        assert not at.exception
        assert at.expander(key="t3_top_assignees_expander").proto.expanded is True
        assert at.expander(key="t3_claim1_raw_expander").proto.expanded is True
        assert at.expander(key="t3_whitespace_opps_expander").proto.expanded is False
        at.sidebar.segmented_control(key="sidebar_lang_toggle").set_value("en").run(timeout=25)
        assert not at.exception
        assert at.expander(key="t3_top_assignees_expander").proto.expanded is True
        assert at.expander(key="t3_claim1_raw_expander").proto.expanded is True
        assert at.expander(key="t3_whitespace_opps_expander").proto.expanded is False


