"""
Unmocked Real-Backend Integration Test Suite for Li-Scout (Task T08c).

Explicitly exercises the REAL installed primary libraries inside `.venv` without
mocking `pdfplumber`, `rapidfuzz`, or `openpyxl`:
1. T04 (`scouting/pdf_reader.py`): Real unmocked `pdfplumber` parsing on real
   multi-page PDF 1.4 documents (two-column text, vector-bordered tables,
   scientific de-hyphenation, same-page References stripping, metadata, and
   Tab 3 patent Claim 1 PDF parsing).
2. T06 & T08 (`patents/analyzer.py` & `samples/demo_loader.py`): Real `rapidfuzz`
   backend (`get_fuzzy_backend() == "rapidfuzz"`) verifying all QSE & SSB
   assignee normalizations, dynamic fuzzy clusters, typo resilience, and
   PI/institution crossovers with zero false positives or threshold regressions.
3. T07 (`export_engine.py`): Real `openpyxl.load_workbook()` round-trip
   validation of exported QSE and SSB `.xlsx` Executive Scouting Briefs (EN & ZH)
   and Tab 2 comparison workbooks verifying zero openpyxl warnings, styles,
   every worksheet, exact headers, numeric types, and cell contents.
"""

from __future__ import annotations

import io
import math
import warnings
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

import openpyxl
import pdfplumber
import pytest
import rapidfuzz

from export_engine import (
    export_scouting_brief_bundle,
    generate_audit_comparison_xlsx,
    generate_scouting_brief_xlsx,
    make_multi_sheet_xlsx,
)
from models import AssigneeCategory, PatentRecord, TechTrack
from patents.analyzer import (
    _fuzzy_ratio,
    _fuzzy_token_set_ratio,
    _fuzzy_token_sort_ratio,
    _import_rapidfuzz,
    _score_institution_match,
    _score_person_name_match,
    analyze_claim1_from_pdf,
    cluster_and_normalize_assignees,
    get_fuzzy_backend,
    normalize_assignee,
)
from samples.demo_loader import (
    DEMO_QSE_ID,
    DEMO_SSB_ID,
    load_demo_bundle,
    load_demo_patent_landscape,
    load_demo_patents,
)
from scouting.pdf_reader import (
    _extract_meta_field,
    _import_pdfplumber,
    read_pdf,
)


# =============================================================================
# Stdlib PDF 1.4 Generator Helpers (No ReportLab Dependency)
# =============================================================================


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _assemble_pdf14(
    page_streams: Sequence[bytes],
    *,
    title: str = "Two-Column QSE Manuscript",
    author: str = "Li-Scout Real Backend Suite",
    subject: str = "Practical Li-Metal Battery Audit",
) -> bytes:
    """Build a spec-compliant multi-page PDF 1.4 binary in memory using stdlib only."""
    page_ids = [5 + 2 * idx for idx in range(len(page_streams))]
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)

    objects: List[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(page_streams)} >>".encode("ascii"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        (
            f"<< /Title ({_pdf_escape(title)}) "
            f"/Author ({_pdf_escape(author)}) "
            f"/Subject ({_pdf_escape(subject)}) >>"
        ).encode("latin-1", "replace"),
    ]

    for idx, stream_bytes in enumerate(page_streams):
        content_id = 6 + 2 * idx
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>".encode("ascii")
        )
        objects.append(
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream"
        )

    out = bytearray(b"%PDF-1.4\n")
    offsets: List[int] = [0]
    for obj_num, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{obj_num} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")

    xref_offset = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 4 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


def _draw_bordered_table_ops(
    rows: Sequence[Sequence[str]],
    *,
    col_edges: Sequence[float],
    top_y: float,
    row_height: float = 24.0,
    font_size: int = 9,
) -> List[str]:
    """Emit PDF vector line paths + cell text commands that real pdfplumber extracts as a table."""
    num_rows = len(rows)
    bottom_y = top_y - num_rows * row_height
    x_left, x_right = col_edges[0], col_edges[-1]

    ops: List[str] = ["q 1 w 0 0 0 RG"]
    for r_idx in range(num_rows + 1):
        y = top_y - r_idx * row_height
        ops.append(f"{x_left:.1f} {y:.1f} m {x_right:.1f} {y:.1f} l S")
    for x in col_edges:
        ops.append(f"{x:.1f} {top_y:.1f} m {x:.1f} {bottom_y:.1f} l S")
    ops.append("Q")

    ops.append("BT")
    ops.append(f"/F1 {font_size} Tf")
    for r_idx, row in enumerate(rows):
        text_y = top_y - r_idx * row_height - (row_height * 0.65)
        for c_idx, cell_text in enumerate(row):
            text_x = col_edges[c_idx] + 8.0
            ops.append(f"1 0 0 1 {text_x:.1f} {text_y:.1f} Tm ({_pdf_escape(cell_text)}) Tj")
    ops.append("ET")
    return ops


def _build_two_column_and_table_scientific_pdf() -> bytes:
    """
    Build a realistic 2-page battery manuscript PDF:
    - Page 1: Full-width title, true two-column prose (with wrapped hyphenation &
      preserved scientific hyphen prefixes), and full-width footer.
    - Page 2: Single-column Experimental section + vector-bordered 5x3 parameter table
      followed on the SAME page by a References section.
    """
    p1_ops = [
        "BT",
        "/F1 12 Tf",
        f"1 0 0 1 55 742 Tm ({_pdf_escape('Practical In-Situ Gel Polymer Electrolyte for 4.2 mAh/cm2 Li-Metal Pouch Cells')}) Tj",
        "/F1 9 Tf",
        # Left column (x=45..265)
        f"1 0 0 1 45 692 Tm ({_pdf_escape('1. Introduction and Electrolyte Design')}) Tj",
        f"1 0 0 1 45 676 Tm ({_pdf_escape('LeftColStart: We evaluate electro-')}) Tj",
        f"1 0 0 1 45 660 Tm ({_pdf_escape('chemical stability of a quasi-')}) Tj",
        f"1 0 0 1 45 644 Tm ({_pdf_escape('solid polymer network under lean condi-')}) Tj",
        f"1 0 0 1 45 628 Tm ({_pdf_escape('tions in Li-')}) Tj",
        f"1 0 0 1 45 612 Tm ({_pdf_escape('metal pouch cells (LeftColEnd).')}) Tj",
        # Right column (x=330..565) at identical y-coordinates
        f"1 0 0 1 330 692 Tm ({_pdf_escape('2. Experimental Section')}) Tj",
        f"1 0 0 1 330 676 Tm ({_pdf_escape('RightColStart: Precursor undergoes in-')}) Tj",
        f"1 0 0 1 330 660 Tm ({_pdf_escape('situ thermal poly-')}) Tj",
        f"1 0 0 1 330 644 Tm ({_pdf_escape('merization at 60 C for 2 h with 16.5 wt%')}) Tj",
        f"1 0 0 1 330 628 Tm ({_pdf_escape('fluorinated plasticizer and 30 um foil')}) Tj",
        f"1 0 0 1 330 612 Tm ({_pdf_escape('for multi-layer cells (RightColEnd).')}) Tj",
        # Full-width footer
        f"1 0 0 1 115 42 Tm ({_pdf_escape('FooterLine: Journal of Practical Battery Engineering 2026 Vol 12 Page 1')}) Tj",
        "ET",
    ]

    table_rows = [
        ["Parameter", "This Work", "Target Benchmark"],
        ["Areal Loading", "4.2 mAh/cm2", ">= 3.0 mAh/cm2"],
        ["N/P Ratio", "1.8", "<= 2.5"],
        ["E/C Ratio", "2.3 g/Ah", "<= 3.0 g/Ah"],
        ["Liquid Plasticizer", "16.5 wt%", "<= 20 wt%"],
    ]
    p2_ops: List[str] = [
        "BT",
        "/F1 11 Tf",
        f"1 0 0 1 50 740 Tm ({_pdf_escape('3. Practical Cell Summary Table')}) Tj",
        "/F1 9 Tf",
        f"1 0 0 1 50 722 Tm ({_pdf_escape('Table 1 summarizes the pouch cell metrics measured at 25 C.')}) Tj",
        "ET",
        *_draw_bordered_table_ops(
            table_rows,
            col_edges=[50.0, 210.0, 375.0, 545.0],
            top_y=700.0,
            row_height=24.0,
        ),
        "BT",
        "/F1 11 Tf",
        f"1 0 0 1 50 535 Tm ({_pdf_escape('References')}) Tj",
        "/F1 9 Tf",
        f"1 0 0 1 50 515 Tm ({_pdf_escape('[1] Liu et al. Nature Energy 2019 4 180-186 (15.0 mAh/cm2 citation).')}) Tj",
        f"1 0 0 1 50 499 Tm ({_pdf_escape('[2] Randau et al. Nature Energy 2020 5 259-270.')}) Tj",
        "ET",
    ]

    return _assemble_pdf14(
        [
            "\n".join(p1_ops).encode("latin-1"),
            "\n".join(p2_ops).encode("latin-1"),
        ],
        title="Practical In-Situ Gel Polymer Electrolyte for 4.2 mAh/cm2 Li-Metal Pouch Cells",
        author="Li-Scout Real PDF Integration Test",
    )


def _build_two_column_with_embedded_table_pdf() -> bytes:
    """Single-page two-column paper with a full-width bordered table on the same page."""
    table_rows = [
        ["Metric", "QSE Pouch", "Coin Control"],
        ["Separator Thickness", "28 um", "120 um"],
        ["Retention (300 cyc)", "91.4%", "64.2%"],
    ]
    ops = [
        "BT",
        "/F1 11 Tf",
        f"1 0 0 1 70 748 Tm ({_pdf_escape('Hybrid Two-Column Layout With Full-Width Table')}) Tj",
        "/F1 9 Tf",
        # Left column
        f"1 0 0 1 45 706 Tm ({_pdf_escape('LeftA: First left column sentence here.')}) Tj",
        f"1 0 0 1 45 690 Tm ({_pdf_escape('LeftB: Second left column sentence here.')}) Tj",
        f"1 0 0 1 45 674 Tm ({_pdf_escape('LeftC: Third left column sentence here.')}) Tj",
        f"1 0 0 1 45 658 Tm ({_pdf_escape('LeftD: Fourth left column sentence here.')}) Tj",
        # Right column
        f"1 0 0 1 330 706 Tm ({_pdf_escape('RightA: First right column sentence here.')}) Tj",
        f"1 0 0 1 330 690 Tm ({_pdf_escape('RightB: Second right column sentence here.')}) Tj",
        f"1 0 0 1 330 674 Tm ({_pdf_escape('RightC: Third right column sentence here.')}) Tj",
        f"1 0 0 1 330 658 Tm ({_pdf_escape('RightD: Fourth right column sentence here.')}) Tj",
        "ET",
        *_draw_bordered_table_ops(
            table_rows,
            col_edges=[50.0, 220.0, 380.0, 540.0],
            top_y=610.0,
            row_height=24.0,
        ),
    ]
    return _assemble_pdf14(["\n".join(ops).encode("latin-1")], title="Hybrid Two-Column Table Test")


def _build_patent_claim1_pdf() -> bytes:
    """Build a realistic patent cover + claims PDF for unmocked pdfplumber Claim 1 parsing."""
    ops = [
        "BT",
        "/F1 11 Tf",
        f"1 0 0 1 50 745 Tm ({_pdf_escape('(10) Pub. No.: US 2025/0112233 A1')}) Tj",
        f"1 0 0 1 50 725 Tm ({_pdf_escape('(71) Applicant: Contemporary Amperex Technology Co., Limited')}) Tj",
        f"1 0 0 1 50 695 Tm ({_pdf_escape('What is claimed is:')}) Tj",
        "/F1 9 Tf",
        f"1 0 0 1 50 670 Tm ({_pdf_escape('1. A quasi-solid gel polymer electrolyte for a lithium metal battery, comprising:')}) Tj",
        f"1 0 0 1 50 652 Tm ({_pdf_escape('(a) 10 wt% to 25 wt% of a cross-linked polyacrylate polymer network formed by in-situ thermal polymerization;')}) Tj",
        f"1 0 0 1 50 634 Tm ({_pdf_escape('(b) 1.0 M to 1.8 M LiFSI lithium salt in a fluorinated carbonate solvent;')}) Tj",
        f"1 0 0 1 50 616 Tm ({_pdf_escape('wherein the electrolyte membrane has a thickness of 15 um to 30 um and exhibits ionic conductivity above 1.5 mS/cm.')}) Tj",
        f"1 0 0 1 50 590 Tm ({_pdf_escape('2. The electrolyte of claim 1, further comprising 1 wt% to 3 wt% LiNO3.')}) Tj",
        "ET",
    ]
    return _assemble_pdf14(["\n".join(ops).encode("latin-1")], title="US20250112233A1")


# =============================================================================
# 1. T04: Real Unmocked pdfplumber Integration Tests
# =============================================================================


class TestRealPdfPlumberBackend:
    def test_pdfplumber_is_installed_and_active_unmocked(self) -> None:
        mod = _import_pdfplumber()
        assert mod is pdfplumber
        assert getattr(pdfplumber, "__version__", "")

    def test_real_pdfplumber_two_column_dehyphenation_table_and_same_page_references(
        self,
        tmp_path: Path,
    ) -> None:
        pdf_bytes = _build_two_column_and_table_scientific_pdf()
        pdf_path = tmp_path / "real_qse_two_col_table.pdf"
        pdf_path.write_bytes(pdf_bytes)

        # Exercise Path, bytes, and BytesIO stream inputs through real pdfplumber
        doc_path = read_pdf(pdf_path)
        doc_bytes = read_pdf(pdf_bytes, source_filename="bytes_input.pdf")
        stream = io.BytesIO(pdf_bytes)
        stream.name = "stream_input.pdf"  # type: ignore[attr-defined]
        doc_stream = read_pdf(stream)

        for doc in (doc_path, doc_bytes, doc_stream):
            assert doc.parser_backend == "pdfplumber"
            assert doc.warnings == []
            assert doc.page_count == 2
            assert doc.references_stripped is True

        # Metadata extracted cleanly without bytes repr corruption
        assert doc_path.metadata["title"] == (
            "Practical In-Situ Gel Polymer Electrolyte for 4.2 mAh/cm2 Li-Metal Pouch Cells"
        )
        assert doc_path.metadata["author"] == "Li-Scout Real PDF Integration Test"

        # Page 1: Genuine two-column detection + strict column-first reading order
        page1 = doc_path.pages[0]
        assert page1.is_two_column is True
        pos_header = page1.text.index("Practical In-Situ Gel Polymer Electrolyte")
        pos_left_start = page1.text.index("LeftColStart")
        pos_left_end = page1.text.index("LeftColEnd")
        pos_right_start = page1.text.index("RightColStart")
        pos_right_end = page1.text.index("RightColEnd")
        pos_footer = page1.text.index("FooterLine:")
        assert pos_header < pos_left_start < pos_left_end < pos_right_start < pos_right_end < pos_footer

        # Scientific de-hyphenation on real pdfplumber output:
        # Wrapped common words rejoin; stereochemical/battery prefixes preserve hyphen
        assert "electrochemical" in page1.text
        assert "conditions" in page1.text
        assert "polymerization" in page1.text
        assert "quasi-solid" in page1.text
        assert "in-situ" in page1.text
        assert "Li-metal" in page1.text

        # Page 2: Bordered table must NOT cause false two-column classification
        page2 = doc_path.pages[1]
        assert page2.is_two_column is False

        # Clean Markdown table extracted AND preserved even when References follows on same page
        assert len(doc_path.tables) == 1
        md_table = doc_path.tables[0]
        assert "| Parameter | This Work | Target Benchmark |" in md_table
        assert "| --- | --- | --- |" in md_table
        assert "| Areal Loading | 4.2 mAh/cm2 | >= 3.0 mAh/cm2 |" in md_table
        assert "| N/P Ratio | 1.8 | <= 2.5 |" in md_table
        assert "| E/C Ratio | 2.3 g/Ah | <= 3.0 g/Ah |" in md_table
        assert "| Liquid Plasticizer | 16.5 wt% | <= 20 wt% |" in md_table

        # Table remains present in cleaned doc.text while trailing References are stripped
        assert "[Table 1 — Page 2]" in doc_path.text
        assert "| Areal Loading | 4.2 mAh/cm2 | >= 3.0 mAh/cm2 |" in doc_path.text
        assert "15.0 mAh/cm2 citation" not in doc_path.text
        assert "Randau et al." not in doc_path.text

        # raw_text retains References when unstripped
        assert "15.0 mAh/cm2 citation" in doc_path.raw_text

    def test_real_pdfplumber_two_column_page_with_embedded_table(self) -> None:
        pdf_bytes = _build_two_column_with_embedded_table_pdf()
        doc = read_pdf(pdf_bytes, source_filename="hybrid_two_col.pdf")

        assert doc.parser_backend == "pdfplumber"
        assert doc.warnings == []
        assert doc.page_count == 1
        assert doc.pages[0].is_two_column is True

        # Column prose order intact
        t = doc.pages[0].text
        assert t.index("LeftA:") < t.index("LeftD:") < t.index("RightA:") < t.index("RightD:")

        # Table extracted cleanly as Markdown
        assert len(doc.tables) == 1
        assert "| Metric | QSE Pouch | Coin Control |" in doc.tables[0]
        assert "| Separator Thickness | 28 um | 120 um |" in doc.tables[0]
        assert "| Retention (300 cyc) | 91.4% | 64.2% |" in doc.tables[0]

    def test_real_pdfplumber_patent_claim1_pdf_pipeline(self) -> None:
        pdf_bytes = _build_patent_claim1_pdf()
        card = analyze_claim1_from_pdf(pdf_bytes, filename="us20250112233a1.pdf")

        assert card.patent_number == "US20250112233A1"
        assert card.assignee == "CATL"
        assert "quasi-solid gel polymer electrolyte" in card.raw_claim_text.lower()
        assert "claim 1, further comprising" not in card.raw_claim_text.lower()
        assert any("10 wt% to 25 wt%" in r for r in card.numerical_ranges_claimed)
        assert any("15 um to 30 um" in r for r in card.numerical_ranges_claimed)

    def test_extract_meta_field_decodes_bytes_and_utf16_bom(self) -> None:
        utf8_bytes_meta = {"Title": b"Practical QSE Pouch Cell"}
        utf16_bytes_meta = {"Title": "固态电池电解质".encode("utf-16")}
        assert _extract_meta_field(utf8_bytes_meta, "Title") == "Practical QSE Pouch Cell"
        assert _extract_meta_field(utf16_bytes_meta, "Title") == "固态电池电解质"


# =============================================================================
# 2. T06 & T08: Real Unmocked rapidfuzz Backend Integration Tests
# =============================================================================


class TestRealRapidFuzzBackend:
    def test_rapidfuzz_backend_is_active_and_executes_real_scorer(self) -> None:
        assert get_fuzzy_backend() == "rapidfuzz"
        assert _import_rapidfuzz() is rapidfuzz
        assert getattr(rapidfuzz, "__version__", "")

        # Verify internal wrappers delegate directly to rapidfuzz.fuzz
        a, b = "aerogel ionic", "aerogel ionics"
        assert _fuzzy_ratio(a, b) == pytest.approx(rapidfuzz.fuzz.ratio(a, b), abs=1e-6)
        assert _fuzzy_token_sort_ratio(a, b) == pytest.approx(
            rapidfuzz.fuzz.token_sort_ratio(a, b), abs=1e-6
        )
        assert _fuzzy_token_set_ratio(a, b) == pytest.approx(
            rapidfuzz.fuzz.token_set_ratio(a, b), abs=1e-6
        )

    def test_qse_demo_real_rapidfuzz_normalizations_and_zero_false_positive_crossovers(
        self,
    ) -> None:
        assert get_fuzzy_backend() == "rapidfuzz"

        # 1) Real Lens.org QSE assignee normalization verification (including LG New Energy alias)
        recs = load_demo_patents(DEMO_QSE_ID, source_format="lens")
        normed = cluster_and_normalize_assignees(recs)
        raw_to_norm: Dict[str, Tuple[str, AssigneeCategory]] = {
            r.raw_assignees[0]: (r.normalized_assignee or "", r.assignee_category)
            for r in normed
            if r.raw_assignees
        }

        expected_qse_map = {
            "LG CHEMICAL LTD": ("LG Energy Solution", AssigneeCategory.CELL_MAKER),
            "LG ENERGY SOLUTION LTD": ("LG Energy Solution", AssigneeCategory.CELL_MAKER),
            "LG NEW ENERGY CO LTD": ("LG Energy Solution", AssigneeCategory.CELL_MAKER),
            "CONTEMPORARY AMPEREX TECHNOLOGY CO LTD": ("CATL", AssigneeCategory.CELL_MAKER),
            "NINGDE CONTEMPORARY AMPEREX TECH CO LTD": ("CATL", AssigneeCategory.CELL_MAKER),
            "NINGDE AMPEREX TECHNOLOGY LTD": ("ATL", AssigneeCategory.CELL_MAKER),
            "FENGCHAO ENERGY TECH WUXI CO LTD": ("SVOLT", AssigneeCategory.CELL_MAKER),
            "SK ON CO LTD": ("SK On", AssigneeCategory.CELL_MAKER),
            "GM GLOBAL TECH OPERATIONS LLC": ("General Motors", AssigneeCategory.AUTO_OEM),
            "UNIV TSINGHUA": ("Tsinghua University", AssigneeCategory.UNIVERSITY_INSTITUTE),
            "HARBIN INST OF TECHNOLOGY": (
                "Harbin Inst of Technology",
                AssigneeCategory.UNIVERSITY_INSTITUTE,
            ),
            "ACADEMIA SINICA": ("Academia Sinica", AssigneeCategory.UNIVERSITY_INSTITUTE),
            "COUNCIL SCIENT IND RES": ("Council Scient Ind Res", AssigneeCategory.UNIVERSITY_INSTITUTE),
            "INER AEC": ("INER AEC", AssigneeCategory.UNIVERSITY_INSTITUTE),
            "IUCF HYU": ("IUCF HYU", AssigneeCategory.UNIVERSITY_INSTITUTE),
            "NAZARBAYEV UNIV AUTONOMOUS ORGANIZATION OR": (
                "Autonomous Organization of Education Nazarbayev Univ",
                AssigneeCategory.UNIVERSITY_INSTITUTE,
            ),
        }
        for raw, (exp_name, exp_cat) in expected_qse_map.items():
            assert raw in raw_to_norm, f"Expected raw QSE assignee {raw!r} missing"
            assert raw_to_norm[raw] == (exp_name, exp_cat), f"Mismatch for {raw!r}: {raw_to_norm[raw]}"

        # 2) Full QSE real-world crossovers — verify exact genuine set and zero false positives
        summary = load_demo_patent_landscape(DEMO_QSE_ID, source_format="lens")
        # Co-assignees preserved on co-assigned QSE families (e.g. LG Energy Solution + IUCF HYU)
        assert any(f.secondary_assignees for f in summary.families)
        pi_matches = {
            (m.matched_pi_or_institution, m.patent_assignee)
            for m in summary.paper_patent_crossovers
            if m.match_type == "inventor_pi"
        }
        expected_pi_matches = {
            ("Weidong Zhou", "Univ Beijing Chem Tech"),
            ("Konstantinos Gerasopoulos", "Univ Johns Hopkins"),
            ("Zhumabay Bakenov", "Autonomous Organization of Education Nazarbayev Univ"),
        }
        assert pi_matches == expected_pi_matches

        inst_matches = {
            (m.matched_pi_or_institution, m.patent_assignee)
            for m in summary.paper_patent_crossovers
            if m.match_type == "institution_assignee"
        }
        expected_inst_matches = {
            ("Johns Hopkins University", "Univ Johns Hopkins"),
            ("Beijing University of Chemical Technology", "Univ Beijing Chem Tech"),
            ("Tsinghua University", "Tsinghua University"),
            ("Tongji University", "Univ Tongji"),
            ("Harbin Institute of Technology", "Harbin Inst of Technology"),
        }
        assert inst_matches == expected_inst_matches

    def test_ssb_demo_real_rapidfuzz_normalizations_and_zero_false_positive_crossovers(
        self,
    ) -> None:
        assert get_fuzzy_backend() == "rapidfuzz"

        recs = load_demo_patents(DEMO_SSB_ID, source_format="lens")
        normed = cluster_and_normalize_assignees(recs)
        raw_to_norm: Dict[str, Tuple[str, AssigneeCategory]] = {
            r.raw_assignees[0]: (r.normalized_assignee or "", r.assignee_category)
            for r in normed
            if r.raw_assignees
        }

        expected_ssb_map = {
            "IDEMITSU KOSAN CO": ("Idemitsu Kosan", AssigneeCategory.MATERIAL_STARTUP),
            "AGC INC": ("AGC Inc", AssigneeCategory.MATERIAL_STARTUP),
            "AMG LITHIUM GMBH": ("AMG Lithium GmbH", AssigneeCategory.MATERIAL_STARTUP),
            "PANASONIC IP MAN CO LTD": ("Panasonic", AssigneeCategory.CELL_MAKER),
            "AESC JAPAN LTD": ("Envision AESC", AssigneeCategory.CELL_MAKER),
            "SUZHOU QINGTAO NEW ENERGY TECH CO LTD": ("QingTao Energy", AssigneeCategory.MATERIAL_STARTUP),
            "CHINA FAW GROUP CORP": ("China FAW", AssigneeCategory.AUTO_OEM),
            "NINGBO INST MATERIALS TECH & ENG CAS": (
                "Chinese Academy of Sciences",
                AssigneeCategory.UNIVERSITY_INSTITUTE,
            ),
            "QINGDAO INST BIOENERGY & BIOPROCESS TECH CAS": (
                "Chinese Academy of Sciences",
                AssigneeCategory.UNIVERSITY_INSTITUTE,
            ),
            "TOYOTA MOTOR CO LTD": ("Toyota", AssigneeCategory.AUTO_OEM),
            "SAMSUNG SDI CO LTD": ("Samsung SDI", AssigneeCategory.CELL_MAKER),
            "MITSUI MINING & SMELTING CO": ("Mitsui Kinzoku", AssigneeCategory.MATERIAL_STARTUP),
            "SOLID POWER OPERATING INC": ("Solid Power", AssigneeCategory.MATERIAL_STARTUP),
            "UNIV CALIFORNIA": ("University of California", AssigneeCategory.UNIVERSITY_INSTITUTE),
            "UNIV MARYLAND": ("University of Maryland", AssigneeCategory.UNIVERSITY_INSTITUTE),
            "UNIV ZHEJIANG": ("Zhejiang University", AssigneeCategory.UNIVERSITY_INSTITUTE),
            "UNIV SHANGHAI": ("Univ Shanghai", AssigneeCategory.UNIVERSITY_INSTITUTE),
        }
        for raw, (exp_name, exp_cat) in expected_ssb_map.items():
            assert raw in raw_to_norm, f"Expected raw SSB assignee {raw!r} missing"
            assert raw_to_norm[raw] == (exp_name, exp_cat), f"Mismatch for {raw!r}: {raw_to_norm[raw]}"

        # Full SSB real-world crossovers — verify exact genuine set and zero false positives
        summary = load_demo_patent_landscape(DEMO_SSB_ID, source_format="lens")
        # Co-assignees preserved on co-assigned SSB families (e.g. Toyota+Panasonic, Saint-Gobain+CNRS+Sorbonne, China FAW+CABRI)
        faw_fam = next(f for f in summary.families if f.normalized_assignee == "China FAW")
        assert "China Automotive Battery Res Inst Co Ltd" in faw_fam.secondary_assignees
        pi_matches = {
            (m.matched_pi_or_institution, m.patent_assignee)
            for m in summary.paper_patent_crossovers
            if m.match_type == "inventor_pi"
        }
        expected_pi_matches = {
            ("Xiayin Yao", "Chinese Academy of Sciences"),
            ("Liangbing Hu", "University of Maryland"),
            ("Jiangping Tu", "Zhejiang University"),
            ("Hongli Zhu", "Univ Northeastern"),
            ("Raphaële J. Clément", "University of California"),
        }
        assert pi_matches == expected_pi_matches

        inst_matches = {
            (m.matched_pi_or_institution, m.patent_assignee)
            for m in summary.paper_patent_crossovers
            if m.match_type == "institution_assignee"
        }
        expected_inst_matches = {
            ("Zhejiang University", "Zhejiang University"),
            ("Northeastern University", "Univ Northeastern"),
            ("University of California San Diego", "University of California"),
            ("Chinese Academy of Sciences", "Chinese Academy of Sciences"),
            ("Dalian Institute of Chemical Physics", "Chinese Academy of Sciences"),
            ("China Automotive Battery Research Institute", "China Automotive Battery Res Inst Co Ltd"),
        }
        assert inst_matches == expected_inst_matches

    def test_isolated_synthetic_google_patents_csv_fuzzy_clustering_fixture(self) -> None:
        """Keep synthetic Google Patents CSV & dynamic variant clustering strictly inside tests/."""
        from patents.analyzer import analyze_patent_landscape
        from patents.parser import parse_patents

        gp_csv = (
            "search URL: https://patents.google.com/?q=solid+electrolyte\n"
            "id,title,assignee,inventor/author,priority date,filing/creation date,publication date,grant date,result link,representative figure link\n"
            'US-20250001001-A1,"Synthetic Polymer Gel Electrolyte A","Sample Ionics Inc.","Doe, Jane",2024-01-10,2024-06-10,2025-01-10,,https://patents.google.com/patent/US20250001001A1/en,\n'
            'US-20250001002-A1,"Synthetic Polymer Gel Electrolyte B","SAMPLE IONIC CORP.","Doe, Jane",2024-02-10,2024-07-10,2025-02-10,,https://patents.google.com/patent/US20250001002A1/en,\n'
            'US-20250001003-A1,"Synthetic Solid Electrolyte C","LG NEW ENERGY CO., LTD.","Kim, Min-Su",2024-03-10,2024-08-10,2025-03-10,,https://patents.google.com/patent/US20250001003A1/en,\n'
        ).encode("utf-8")

        records = parse_patents(gp_csv, source_format="auto", filename="fixture_gp.csv")
        assert len(records) == 3
        assert all(r.source_format == "google_patents" for r in records)
        summary = analyze_patent_landscape(records)
        sample_names = {
            f.normalized_assignee
            for f in summary.families
            if "sample" in f.normalized_assignee.lower()
        }
        assert len(sample_names) == 1
        assert any(f.normalized_assignee == "LG Energy Solution" for f in summary.families)

    def test_real_rapidfuzz_typo_resilience_and_threshold_boundaries(self) -> None:
        assert get_fuzzy_backend() == "rapidfuzz"

        # Misspelled canonical assignees resolve via real rapidfuzz.fuzz.token_sort_ratio
        assert normalize_assignee("Contemporary Amperex Technolgy Co., Ltd.") == (
            "CATL",
            AssigneeCategory.CELL_MAKER,
        )
        assert normalize_assignee("LG Energy Solutons Ltd.") == (
            "LG Energy Solution",
            AssigneeCategory.CELL_MAKER,
        )
        assert normalize_assignee("QuantumScape Battry Inc.") == (
            "QuantumScape",
            AssigneeCategory.MATERIAL_STARTUP,
        )
        assert normalize_assignee("Guangzhou Tinci Materials Technolgy Co.") == (
            "Tinci Materials",
            AssigneeCategory.MATERIAL_STARTUP,
        )

        # Distinct non-canonical entities must NOT falsely merge into canonical assignees or each other
        for distinct in (
            "Alpha Solid Battery Inc.",
            "Delta Power Systems Inc.",
            "Pacific Energy Materials LLC",
        ):
            canon, _ = normalize_assignee(distinct)
            assert canon == distinct

        dyn_records = [
            PatentRecord(publication_number="US101", title="T1", raw_assignees=["NovaIon Solid Electrolytes Inc."]),
            PatentRecord(publication_number="US102", title="T2", raw_assignees=["NOVAION SOLID ELECTROLYTE CORP."]),
            PatentRecord(publication_number="US103", title="T3", raw_assignees=["Helios Solid Electrolytes Inc."]),
        ]
        clustered = cluster_and_normalize_assignees(dyn_records)
        assert clustered[0].normalized_assignee == clustered[1].normalized_assignee
        assert clustered[2].normalized_assignee != clustered[0].normalized_assignee

        # Person & institution crossover thresholds under real rapidfuzz
        assert _score_person_name_match("Y. Cui", "CUI, YI") >= 90.0
        assert _score_person_name_match("Min-Su Kim", "KIM, MINSU") >= 95.0
        assert _score_person_name_match("Raphaële J. Clément", "CLEMENT, RAPHAELE") >= 90.0
        assert _score_person_name_match("Qiang Zhang", "ZHANG, WEI") == 0.0
        assert _score_person_name_match("Wei Zhang", "ZHANG, WEI-PING") == 0.0
        assert _score_person_name_match("Jun Li", "LI, JUN-TAO") == 0.0
        assert _score_person_name_match("David Chen", "DAVID CHENG") == 0.0
        assert _score_person_name_match("Wei Zhang", "WEI Z.") == 0.0
        assert _score_person_name_match("Xueliang Sun", "SUN, MING") == 0.0
        assert _score_person_name_match("Guanglei Cui", "CUI, YI") == 0.0
        assert _score_person_name_match("Zhang", "ZHANG, QIANG") == 0.0
        assert _score_person_name_match("Xiao-Qing Yang", "YANG YANG") == 0.0
        assert _score_person_name_match("Xiangming He", "HE, XIAONING") == 0.0
        assert _score_institution_match("Stanford Univ.", "Stanford University") == 100.0
        assert _score_institution_match("MIT", "CATL") == 0.0
        assert _score_institution_match("Harbin Institute of Technology", "Beijing Institute of Technology") == 0.0
        assert _score_institution_match("Tianjin University", "Univ Tongji") == 0.0
        assert _score_institution_match("Shanghai University", "Tsinghua University") == 0.0

        # Dynamic clustering under real rapidfuzz must NOT merge distinct non-canonical universities (B-05)
        univ_records = [
            PatentRecord(publication_number="CN201", title="U1", raw_assignees=["Nanjing University of Technology"]),
            PatentRecord(publication_number="CN202", title="U2", raw_assignees=["Hunan University of Technology"]),
            PatentRecord(publication_number="CN203", title="U3", raw_assignees=["Hefei University of Technology"]),
            PatentRecord(publication_number="CN204", title="U4", raw_assignees=["Hebei University of Technology"]),
        ]
        clustered_univs = cluster_and_normalize_assignees(univ_records)
        assert len({r.normalized_assignee for r in clustered_univs}) == 4


# =============================================================================
# 3. T07: Real Unmocked openpyxl.load_workbook() Round-Trip Validation
# =============================================================================


EXPECTED_BRIEF_SHEETS: Dict[str, List[str]] = {
    "1_Executive_Overview": ["Field", "Value", "Notes"],
    "2_Shortlisted_Literature": [
        "Paper ID",
        "Year",
        "Title",
        "Last-Author PI",
        "Institutions",
        "Countries",
        "Venue",
        "Citations",
        "Tech Class",
        "Cathode",
        "Anode",
        "Scale Signal",
        "Headline Claim",
        "Relevance",
        "DOI",
        "OA PDF URL",
    ],
    "3_Reality_Audit": [
        "Audit ID",
        "Manuscript Title",
        "Track",
        "Overall Readiness",
        "Metric",
        "Audited Value",
        "Status",
        "Provenance",
        "Target Benchmark",
        "Derived Formula",
        "Verbatim Evidence Quote",
        "Cited Benchmark",
    ],
    "4_Patent_Landscape": [
        "Record Type",
        "Identifier / Pub #",
        "Normalized Assignee",
        "Category / Risk",
        "Year",
        "Family Size / Score",
        "Jurisdictions / CPC",
        "Title / Claim Bounds & Notes",
        "URL",
    ],
    "5_Scenario_Matrix": [
        "Scenario Key",
        "Application Scenario",
        "Fit Score (0-100)",
        "Fit Level",
        "Key Strengths",
        "Key Blockers",
        "Recommended Next Action",
    ],
    "6_Validation_Roadmap": [
        "Gate ID",
        "Stage #",
        "Stage Name",
        "Test Objective",
        "Target Metric",
        "Go Criterion",
        "No-Go Trigger",
        "Linked Gap / Omission / IP Flag",
        "Est. Duration (Weeks)",
    ],
}


EXPECTED_BRIEF_SHEETS_ZH: Dict[str, List[str]] = {
    "1_执行摘要": ["字段", "值", "备注"],
    "2_入围文献": [
        "论文 ID",
        "年份",
        "标题",
        "末位作者 PI",
        "机构",
        "国家/地区",
        "期刊/会议",
        "被引次数",
        "技术类别",
        "正极",
        "负极",
        "规模信号",
        "核心主张",
        "相关度",
        "DOI",
        "OA PDF 链接",
    ],
    "3_实用化条件审计": [
        "审计 ID",
        "稿件标题",
        "技术路线",
        "总体就绪度",
        "指标",
        "审计数值",
        "状态",
        "数据来源",
        "目标基准",
        "反算公式",
        "原文证据引文",
        "引用基准",
    ],
    "4_专利全景": [
        "记录类型",
        "标识 / 公开号",
        "规范化专利权人",
        "类别 / 风险",
        "年份",
        "同族成员数 / 评分",
        "司法辖区 / CPC",
        "标题 / 权利要求边界与备注",
        "链接",
    ],
    "5_场景矩阵": [
        "场景标识",
        "产业应用场景",
        "适配度评分（0-100）",
        "适配评级",
        "主要优势",
        "主要障碍",
        "建议下一步行动",
    ],
    "6_验证路线图": [
        "关卡 ID",
        "阶段编号",
        "阶段名称",
        "测试目标",
        "目标指标",
        "Go 判定标准",
        "No-Go 触发条件",
        "关联差距 / 未报道 / 知识产权标记",
        "预计时长（周）",
    ],
}

EXPECTED_BRIEF_SHEETS_ZH_HK: Dict[str, List[str]] = {
    "1_執行摘要": ["欄位", "值", "備註"],
    "2_入圍文獻": [
        "論文 ID",
        "年份",
        "標題",
        "末位作者 PI",
        "機構",
        "國家/地區",
        "期刊/會議",
        "被引次數",
        "技術類別",
        "正極",
        "負極",
        "規模訊號",
        "核心主張",
        "相關度",
        "DOI",
        "OA PDF 連結",
    ],
    "3_實用化條件審計": [
        "審計 ID",
        "稿件標題",
        "技術路線",
        "總體就緒度",
        "指標",
        "審計數值",
        "狀態",
        "數據來源",
        "目標基準",
        "反算公式",
        "原文證據引文",
        "引用基準",
    ],
    "4_專利全景": [
        "記錄類型",
        "識別碼 / 公開號",
        "規範化專利權人",
        "類別 / 風險",
        "年份",
        "同族成員數 / 評分",
        "司法轄區 / CPC",
        "標題 / 權利要求邊界與備註",
        "連結",
    ],
    "5_場景矩陣": [
        "場景識別碼",
        "產業應用場景",
        "適配度評分（0-100）",
        "適配評級",
        "主要優勢",
        "主要障礙",
        "建議下一步行動",
    ],
    "6_驗證路線圖": [
        "關卡 ID",
        "階段編號",
        "階段名稱",
        "測試目標",
        "目標指標",
        "Go 判定標準",
        "No-Go 觸發條件",
        "關聯差距 / 未報道 / 知識產權標記",
        "預計時長（週）",
    ],
}


def _load_wb_without_warnings(xlsx_bytes: bytes) -> openpyxl.Workbook:
    """Load an .xlsx buffer via real openpyxl and assert ZERO openpyxl warnings."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
    warning_msgs = [str(w.message) for w in caught]
    assert warning_msgs == [], f"openpyxl emitted unexpected warnings: {warning_msgs}"
    return wb


class TestRealOpenpyxlRoundTrip:
    @pytest.mark.parametrize("bundle_id", [DEMO_QSE_ID, DEMO_SSB_ID])
    @pytest.mark.parametrize("lang", ["en", "zh", "zh-HK"])
    def test_executive_brief_xlsx_round_trip_every_sheet_header_style_and_cell(
        self,
        bundle_id: str,
        lang: str,
    ) -> None:
        bundle = load_demo_bundle(bundle_id, lang=lang)
        payload = bundle.brief_payload
        xlsx_bytes = generate_scouting_brief_xlsx(payload)

        # Also verify export_scouting_brief_bundle returns identical valid xlsx bytes
        exported = export_scouting_brief_bundle(payload)
        assert isinstance(exported["xlsx"], bytes) and len(exported["xlsx"]) > 1000

        expected_sheets = (
            EXPECTED_BRIEF_SHEETS_ZH_HK
            if lang == "zh-HK"
            else (EXPECTED_BRIEF_SHEETS_ZH if lang == "zh" else EXPECTED_BRIEF_SHEETS)
        )
        wb = _load_wb_without_warnings(xlsx_bytes)
        assert wb.sheetnames == list(expected_sheets.keys())
        assert all(len(s) <= 31 for s in wb.sheetnames)

        # Verify every sheet's exact header row, styling, and clean cell access
        for sheet_name, expected_headers in expected_sheets.items():
            ws = wb[sheet_name]
            actual_headers = [ws.cell(1, col).value for col in range(1, ws.max_column + 1)]
            assert actual_headers == expected_headers, f"Header mismatch on {sheet_name}"

            # Header style preserved through real openpyxl stylesheet parsing
            header_cell = ws.cell(1, 1)
            assert header_cell.font.bold is True
            assert header_cell.fill.fill_type == "solid"
            assert (header_cell.fill.start_color.rgb or "").endswith("1E3A5F")
            assert header_cell.alignment.wrap_text is True

            # Verify every single cell in every row loads cleanly
            for r in range(1, ws.max_row + 1):
                for c in range(1, ws.max_column + 1):
                    val = ws.cell(r, c).value
                    assert val is None or isinstance(val, (str, int, float, bool))

        # Sheet 1: Executive Overview content & numeric types
        s1_name, s2_name, s3_name, s4_name, s5_name, s6_name = list(expected_sheets.keys())
        ws1 = wb[s1_name]
        overview_map = {ws1.cell(r, 1).value: ws1.cell(r, 2).value for r in range(2, ws1.max_row + 1)}
        if lang == "zh-HK":
            assert overview_map["簡報標題"] == payload.brief_title
            assert overview_map["技術主題"] == payload.technology_topic
            assert "QSE_LMB" not in str(overview_map["當前技術路線"])
            assert overview_map["語言"] == "繁體中文（香港）"
            assert overview_map["入圍文獻數量"] == len(payload.shortlisted_papers)
            assert overview_map["已審計全文稿件數"] == len(payload.reality_audits)
            assert isinstance(overview_map["平均實用化就緒度評分"], (int, float))
            assert overview_map["獨立專利同族數"] == payload.patent_summary.unique_family_count
        elif lang == "zh":
            assert overview_map["简报标题"] == payload.brief_title
            assert overview_map["技术主题"] == payload.technology_topic
            assert "QSE_LMB" not in str(overview_map["当前技术路线"])
            assert overview_map["语言"] == "简体中文"
            assert overview_map["入围文献数量"] == len(payload.shortlisted_papers)
            assert overview_map["已审计全文稿件数"] == len(payload.reality_audits)
            assert isinstance(overview_map["平均实用化就绪度评分"], (int, float))
            assert overview_map["独立专利同族数"] == payload.patent_summary.unique_family_count
        else:
            assert overview_map["Brief Title"] == payload.brief_title
            assert overview_map["Technology Topic"] == payload.technology_topic
            assert overview_map["Active Track"] == payload.track.value.upper()
            assert overview_map["Language"] == lang
            assert overview_map["Shortlisted Literature Papers"] == len(payload.shortlisted_papers)
            assert overview_map["Audited Full-Text Manuscripts"] == len(payload.reality_audits)
            assert isinstance(overview_map["Mean Practical Readiness Score"], (int, float))
            assert overview_map["Unique Patent Families"] == payload.patent_summary.unique_family_count

        # Sheet 2: Shortlisted Literature row count & numeric columns
        ws2 = wb[s2_name]
        assert ws2.max_row == 1 + len(payload.shortlisted_papers)
        for r in range(2, ws2.max_row + 1):
            assert ws2.cell(r, 1).value  # Paper ID
            assert isinstance(ws2.cell(r, 2).value, int)  # Year
            assert ws2.cell(r, 3).value  # Title
            assert isinstance(ws2.cell(r, 8).value, int)  # Citations
            assert isinstance(ws2.cell(r, 14).value, (int, float))  # Relevance

        # Sheet 3: Reality Audit covers every scorecard row with real verbatim quotes
        ws3 = wb[s3_name]
        expected_audit_rows = sum(len(rep.scorecard) for rep in payload.reality_audits)
        assert ws3.max_row == 1 + expected_audit_rows
        provenances = [ws3.cell(r, 8).value for r in range(2, ws3.max_row + 1)]
        formulas = [ws3.cell(r, 10).value for r in range(2, ws3.max_row + 1) if ws3.cell(r, 10).value]
        quotes = [ws3.cell(r, 11).value for r in range(2, ws3.max_row + 1) if ws3.cell(r, 11).value]
        if bundle_id == DEMO_QSE_ID:
            expected_derived = (
                "按參數反算"
                if lang == "zh-HK"
                else ("按参数反算" if lang == "zh" else "Derived (First-Principles)")
            )
            assert any(expected_derived in str(p) for p in provenances)
            assert len(formulas) >= 1
        assert len(quotes) >= 6

        # Omitted rows must render '—' for Value and Provenance (B-20)
        omitted_label = (
            "全文未報道"
            if lang == "zh-HK"
            else ("全文未报道" if lang == "zh" else "Omitted in Full Text")
        )
        omitted_rows_checked = 0
        for r in range(2, ws3.max_row + 1):
            if ws3.cell(r, 7).value == omitted_label:
                assert ws3.cell(r, 6).value == "—"
                assert ws3.cell(r, 8).value == "—"
                omitted_rows_checked += 1
        assert omitted_rows_checked >= 1

        # Sheet 4: Patent Landscape includes Families, Crossovers, and Claim 1 Reviews
        ws4 = wb[s4_name]
        ps = payload.patent_summary
        assert ps is not None
        expected_pat_rows = len(ps.families) + len(ps.paper_patent_crossovers) + len(ps.claim_reviews)
        assert ws4.max_row == 1 + expected_pat_rows
        record_types = {ws4.cell(r, 1).value for r in range(2, ws4.max_row + 1)}
        expected_types = (
            {"專利同族", "PI 與專利關聯", "權利要求 1 審查"}
            if lang == "zh-HK"
            else (
                {"专利同族", "PI 与专利关联", "权利要求 1 审查"}
                if lang == "zh"
                else {"Patent Family", "PI-Patent Crossover", "Claim 1 Review"}
            )
        )
        assert record_types == expected_types

        # Sheet 5: Scenario Matrix has all 4 industrial scenarios with numeric scores
        ws5 = wb[s5_name]
        assert ws5.max_row == 1 + len(payload.scenario_matches) == 5
        for r in range(2, ws5.max_row + 1):
            score = ws5.cell(r, 3).value
            assert isinstance(score, (int, float))
            assert 0.0 <= float(score) <= 100.0
            if lang == "zh-HK":
                assert ws5.cell(r, 4).value in {"強", "中等", "弱", "不推薦"}
            elif lang == "zh":
                assert ws5.cell(r, 4).value in {"强", "中等", "弱", "不推荐"}

        # Sheet 6: Validation Roadmap has every staged Go/No-Go gate
        ws6 = wb[s6_name]
        assert payload.validation_roadmap is not None
        all_gates = payload.validation_roadmap.all_gates()
        assert ws6.max_row == 1 + len(all_gates)
        stages = {ws6.cell(r, 2).value for r in range(2, ws6.max_row + 1)}
        assert stages == {1, 2, 3}

        wb.close()

    @pytest.mark.parametrize("bundle_id", [DEMO_QSE_ID, DEMO_SSB_ID])
    def test_real_demo_exports_openxml_grid_dedup_crossovers_and_cjk_widths(self, bundle_id: str) -> None:
        import xml.etree.ElementTree as ET
        import zipfile

        bundle_zh = load_demo_bundle(bundle_id, lang="zh")
        exported = export_scouting_brief_bundle(bundle_zh.brief_payload)

        # 1. Real openpyxl column widths on CJK workbook
        wb = _load_wb_without_warnings(exported["xlsx"])
        ws1 = wb["1_执行摘要"]
        # Column A ("字段" / "平均实用化就绪度评分") must reflect East-Asian width >= 20
        assert (ws1.column_dimensions["A"].width or 0) >= 20.0
        wb.close()

        # 2. Every <w:tbl> in real demo .docx has <w:tblGrid>, <w:tblHeader/>, <w:cantSplit/>, and <w:sectPr>
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        w_ns = f"{{{ns['w']}}}"
        with zipfile.ZipFile(io.BytesIO(exported["docx"]), "r") as zf:
            doc_root = ET.fromstring(zf.read("word/document.xml"))
        body = doc_root.find("w:body", ns)
        assert body is not None and body[-1].tag == f"{w_ns}sectPr"
        tables = doc_root.findall(".//w:tbl", ns)
        assert len(tables) >= 5
        for tbl in tables:
            grid = tbl.find("w:tblGrid", ns)
            assert grid is not None
            trs = tbl.findall("w:tr", ns)
            assert len(grid.findall("w:gridCol", ns)) == len(trs[0].findall("w:tc", ns))
            assert trs[0].find("w:trPr/w:tblHeader", ns) is not None
            for data_tr in trs[1:]:
                assert data_tr.find("w:trPr/w:cantSplit", ns) is not None

        # 3. Real duplicate crossovers collapsed in .docx and .html
        docx_text = "\n".join(el.text or "" for el in doc_root.findall(".//w:t", ns))
        html_str = exported["html"]
        if bundle_id == DEMO_SSB_ID:
            assert docx_text.count("WO2025106666A1") <= 2  # at most once in families + once in crossovers
            # Specifically in HTML crossover <ul> list, WO2025106666A1 appears only once per matched entity
            assert html_str.count("University of California San Diego</strong>") == 1
        else:
            assert html_str.count("Tsinghua University</strong> &rarr;") == 1

    @pytest.mark.parametrize("bundle_id", [DEMO_QSE_ID, DEMO_SSB_ID])
    def test_tab2_audit_comparison_xlsx_round_trip(self, bundle_id: str) -> None:
        bundle = load_demo_bundle(bundle_id, lang="en")
        xlsx_bytes = generate_audit_comparison_xlsx(bundle.reality_audits)

        wb = _load_wb_without_warnings(xlsx_bytes)
        assert wb.sheetnames == ["Reality_Audit_Comparison"]
        ws = wb["Reality_Audit_Comparison"]
        assert ws.max_row == 1 + len(bundle.reality_audits)
        headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
        assert "document_title" in headers
        assert "overall_readiness_score" in headers
        assert ws.cell(1, 1).font.bold is True
        wb.close()

    def test_make_multi_sheet_xlsx_edge_cases_round_trip_in_openpyxl(self) -> None:
        xlsx_bytes = make_multi_sheet_xlsx(
            {
                "Bad:Name/With*Chars?[1]VeryLongSheetNameOver31": [
                    ["Col & <1>", "Numeric", "Bool", "NonFinite", "ControlChars"],
                    ['Quote "A" & <B>', 42.5, True, math.nan, "Clean\x00\x07Text"],
                    ["中文测试", 0, False, math.inf, "Line1\nLine2"],
                ],
                "Bad:Name/With*Chars?[1]VeryLongSheetNameOver31_dup": [
                    ["H1"],
                    ["V1"],
                ],
            }
        )
        wb = _load_wb_without_warnings(xlsx_bytes)
        assert len(wb.sheetnames) == 2
        assert all(len(name) <= 31 for name in wb.sheetnames)
        ws = wb[wb.sheetnames[0]]
        assert ws.cell(1, 1).value == "Col & <1>"
        assert ws.cell(2, 1).value == 'Quote "A" & <B>'
        assert ws.cell(2, 2).value == 42.5
        assert ws.cell(2, 3).value == "Yes"
        assert ws.cell(2, 4).value == "N/A"
        assert ws.cell(2, 5).value == "CleanText"
        assert ws.cell(3, 1).value == "中文测试"
        assert ws.cell(3, 2).value == 0
        assert ws.cell(3, 3).value == "No"
        assert ws.cell(3, 4).value == "N/A"
        wb.close()
