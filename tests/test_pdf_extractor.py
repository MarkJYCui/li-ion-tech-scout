"""
TDD unit tests for scouting/pdf_reader.py and Tier 2 full-text experimental
extraction in scouting/extractor.py (Tab 2 Backend).

Covers:
- PaperQA2-style unicode cleaning (control chars, zero-width marks, ligatures, lone surrogates)
- Scientific de-hyphenation across line breaks (preserving chemical/battery hyphenated prefixes)
- Trailing reference / bibliography / acknowledgements stripping without mid-sentence false positives
- Markdown table formatting for pdfplumber table extraction
- Two-column layout detection and reading-order preservation in pdfplumber primary path
- Table-aware extraction in pdfplumber primary path
- Automatic pypdf fallback when pdfplumber is missing, fails, or yields empty text
- Multi-input PDF loading (Path, bytes, BytesIO / UploadedFile) + max_pages + metadata
- Priority experimental/methods + table context selection for long manuscripts
- Verbatim quote verification & Zero-Fabrication guardrail enforcement
- Tier 2 JSON parsing (including page inference, hallucinated-value dropping, numeric-mismatch dropping)
- Deterministic offline Tier 2 heuristic extractor for QSE, SSB, and sparse manuscripts
- Tier2FullTextExtractor end-to-end (Interactions API, generate_content fallback, pacing,
  transient 429/503 retries, hard RPD stop, heuristic fallback, and PDF-to-metrics pipeline)
"""

from __future__ import annotations

import io
import json
import types
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest

from models import CellFormat, ExtractedExperimentalMetrics, TechTrack
from scouting.domain_config import (
    TIER2_RESPONSE_SCHEMA,
    TIER2_SYSTEM_INSTRUCTION,
    build_tier2_extraction_prompt,
)
from scouting.extractor import (
    HardQuotaError,
    Tier2ExtractionResult,
    Tier2FullTextExtractor,
    Tier2ParseError,
    extract_tier2_heuristic,
    parse_tier2_response,
    verify_verbatim_quote,
)
from scouting.pdf_reader import (
    ParsedPDFDocument,
    ParsedPage,
    clean_invalid_unicode,
    dehyphenate_scientific_text,
    extract_text_from_pdf,
    format_table_as_markdown,
    read_pdf,
    select_tier2_context,
    strip_references_section,
)


# =============================================================================
# Test Fixtures & Synthetic PDF / Mock Helpers
# =============================================================================


class FakeClock:
    """Deterministic monotonic clock + sleeper for pacing and backoff tests."""

    def __init__(self, start: float = 10.0) -> None:
        self.now: float = start
        self.sleeps: List[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        assert seconds >= 0.0
        self.sleeps.append(seconds)
        self.now += seconds


def _pdf_escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
    )


def _build_real_pdf_bytes(
    pages_lines: List[List[str]],
    *,
    title: str = "In-Situ Gel Polymer Electrolyte for Practical Li-Metal Pouch Cells",
    author: str = "Li-Scout Test Lab",
) -> bytes:
    """Generate a spec-compliant multi-page PDF 1.4 in memory using only stdlib."""
    objects: List[bytes] = []
    page_ids = [5 + 2 * idx for idx in range(len(pages_lines))]
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)

    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages_lines)} >>".encode("ascii"))
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    objects.append(
        f"<< /Title ({_pdf_escape(title)}) /Author ({_pdf_escape(author)}) >>".encode("latin-1", "replace")
    )

    for idx, lines in enumerate(pages_lines):
        page_id = 5 + 2 * idx
        content_id = page_id + 1
        stream_cmds = ["BT", "/F1 10 Tf"]
        y = 750
        for line in lines:
            stream_cmds.append(f"1 0 0 1 50 {y} Tm ({_pdf_escape(line)}) Tj")
            y -= 15
        stream_cmds.append("ET")
        stream_bytes = "\n".join(stream_cmds).encode("latin-1", "replace")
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


class _FakePlumberPage:
    """Minimal mock mimicking a pdfplumber Page with words, tables, and text."""

    def __init__(
        self,
        *,
        width: float = 600.0,
        height: float = 800.0,
        words: Optional[List[Dict[str, Any]]] = None,
        text: str = "",
        tables: Optional[List[List[List[Optional[str]]]]] = None,
    ) -> None:
        self.width = width
        self.height = height
        self._words = words if words is not None else []
        self._text = text
        self._tables = tables if tables is not None else []

    def extract_words(self, **kwargs: Any) -> List[Dict[str, Any]]:
        return list(self._words)

    def extract_text(self, **kwargs: Any) -> str:
        return self._text

    def extract_tables(self, **kwargs: Any) -> List[List[List[Optional[str]]]]:
        return list(self._tables)


class _FakePlumberPDF:
    """Context manager mimicking pdfplumber.open(...)."""

    def __init__(self, pages: List[_FakePlumberPage], metadata: Optional[Dict[str, Any]] = None) -> None:
        self.pages = pages
        self.metadata = metadata or {}

    def __enter__(self) -> "_FakePlumberPDF":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


def _make_fake_pdfplumber_module(
    pages: List[_FakePlumberPage],
    metadata: Optional[Dict[str, Any]] = None,
    raise_on_open: Optional[Exception] = None,
) -> types.SimpleNamespace:
    def _open(source: Any) -> _FakePlumberPDF:
        if raise_on_open is not None:
            raise raise_on_open
        return _FakePlumberPDF(pages=pages, metadata=metadata)

    return types.SimpleNamespace(open=_open)


SAMPLE_QSE_MANUSCRIPT = """\
[Page 1]
In-Situ Cross-Linked Gel-Polymer Electrolyte for Wide-Temperature NCM811 Li-Metal Pouch Cells

Abstract
We report an in-situ polymerized fluorinated gel-polymer quasi-solid electrolyte (QSE) containing 18 wt% liquid plasticizer for practical NCM811 || Li metal pouch cells. The QSE membrane exhibits an ionic conductivity of 2.4 mS cm-1 at 25 °C and operates reliably down to -40 °C.

[Page 2]
Experimental Section
Cathodes were prepared with NCM811 active material at a cathode mass loading of 20.5 mg cm-2, corresponding to an areal loading of 3.8 mAh cm-2. Circular electrodes with a diameter of 12 mm were punched for coin screening, while a 1.2 Ah multi-layer pouch cell was assembled using 40 µm Li foil anode and a 28 µm QSE separator membrane. In coin cells, 55 µL of precursor electrolyte (density 1.24 g/mL) was injected prior to thermal polymerization.

[Page 3]
Electrochemical Performance
| Parameter | Value |
| --- | --- |
| Cell Format | Multi-layer pouch cell (1.2 Ah) |
| Operating Temperature | 25 °C |
| Cold Test Temperature | -40 °C |
| Cycle Life | 350 cycles |
| Capacity Retention | 88.5% |
| Average Coulombic Efficiency | 99.6% |

The NCM811 || Li multi-layer pouch cell retained 88.5% capacity after 350 cycles at 25 °C with an average Coulombic efficiency of 99.6%.
"""


SAMPLE_SSB_MANUSCRIPT = """\
[Page 1]
Low-Pressure Halide-Sulfide All-Solid-State Battery Using Li6PS5Cl Argyrodite Electrolyte

Experimental Methods
All-solid-state cells were fabricated with an anode-free Cu current collector paired with an NCM811 composite cathode (areal capacity of 4.2 mAh/cm2) and a 35 μm Li6PS5Cl solid electrolyte layer. The reported N/P ratio was 0.0 (anode-free configuration). Cells were cycled at a stack pressure of 1.5 MPa at 30 °C in a single-layer pouch cell (240 mAh). The cell achieved 84.0% capacity retention over 250 cycles with an ionic conductivity of 3.6 mS/cm.
"""


# =============================================================================
# Part A: scouting/pdf_reader.py Tests
# =============================================================================


class TestPDFTextCleaning:
    def test_clean_invalid_unicode_strips_control_zero_width_ligatures_and_surrogates(self) -> None:
        dirty = (
            "In\u200b-situ \ufb01lm\x00 with \ufb02uorinated\u00ad QSE\ufeff "
            "at\u00a025\x07 °C, 40 µm Li\u207a foil, 3.8 mAh cm\u22122 (\ud800bad)"
        )
        cleaned = clean_invalid_unicode(dirty)

        assert "\x00" not in cleaned
        assert "\x07" not in cleaned
        assert "\u200b" not in cleaned
        assert "\ufeff" not in cleaned
        assert "\u00ad" not in cleaned
        assert "\ud800" not in cleaned
        assert "film" in cleaned
        assert "fluorinated" in cleaned
        assert "25 °C" in cleaned
        assert "40 µm" in cleaned
        assert "Li⁺" in cleaned
        assert "cm−2" in cleaned

    def test_dehyphenate_scientific_text_rejoins_wrapped_words_and_preserves_chemical_prefixes(self) -> None:
        raw = (
            "The elec-\ntrolyte undergoes poly-\r\nmerization with D-\nsorbitol and "
            "in-\nsitu quasi-\nsolid Li-\nmetal anode-\nfree multi-\nlayer sub-\nzero cells."
        )
        fixed = dehyphenate_scientific_text(raw)

        assert "electrolyte" in fixed
        assert "polymerization" in fixed
        assert "D-sorbitol" in fixed
        assert "in-situ" in fixed
        assert "quasi-solid" in fixed
        assert "Li-metal" in fixed
        assert "anode-free" in fixed
        assert "multi-layer" in fixed
        assert "sub-zero" in fixed

    def test_b16_dehyphenate_preserves_numeric_ranges_and_unit_exponents(self) -> None:
        raw = (
            "Cells operated across 20-\n30 °C and 0.5-\n1.0 MPa over 3.5-\n4.2 V "
            "at 3.8 mAh cm-\n2 with an elec-\ntrolyte film."
        )
        fixed = dehyphenate_scientific_text(raw)

        assert "20-\n30 °C" in fixed
        assert "0.5-\n1.0 MPa" in fixed
        assert "3.5-\n4.2 V" in fixed
        assert "cm-\n2" in fixed
        assert "2030" not in fixed
        assert "0.51.0" not in fixed
        assert "3.54.2" not in fixed
        assert "cm2" not in fixed
        assert "electrolyte" in fixed

    def test_strip_references_section_removes_trailing_bibliography_but_keeps_mid_sentence_mentions(self) -> None:
        body = (
            "1. Introduction\n"
            "As reported in previous references, high areal loading of 3.8 mAh cm-2 is required.\n"
            "2. Experimental\n"
            "Li foil thickness was 40 um and stack pressure was 1.5 MPa.\n"
        )
        tail = (
            "\nReferences\n"
            "[1] Liu, J. et al. Pathways for practical high-energy long-cycling lithium metal batteries. "
            "Nature Energy 4, 180-186 (2019). Loading 10 mAh cm-2.\n"
            "[2] Randau, S. et al. Nature Energy 5, 259-270 (2020).\n"
        )
        stripped = strip_references_section(body + tail)

        assert "As reported in previous references" in stripped
        assert "Li foil thickness was 40 um" in stripped
        assert "Pathways for practical" not in stripped
        assert "Loading 10 mAh cm-2" not in stripped

    @pytest.mark.parametrize(
        "heading",
        [
            "REFERENCES",
            "5. References",
            "Bibliography",
            "Notes and references",
            "Acknowledgements",
            "Acknowledgments",
        ],
    )
    def test_strip_references_section_handles_common_academic_headings(self, heading: str) -> None:
        text = (
            "Results Section\n"
            "Electrolyte volume was 50 uL.\n\n"
            f"{heading}\n"
            "We thank the National Science Foundation. [1] Doe et al. 2024.\n"
        )
        stripped = strip_references_section(text)
        assert "Electrolyte volume was 50 uL." in stripped
        assert "Doe et al. 2024" not in stripped

    def test_strip_references_section_preserves_post_references_nature_methods(self) -> None:
        nature_doc = (
            "Main Text\n"
            "High-energy NCM811 || Li pouch cell demonstrated 400 cycles.\n\n"
            "References\n"
            "[1] Cited ref with 12.0 mAh cm-2 loading.\n"
            "[2] Another ref.\n\n"
            "Methods\n"
            "Cathode areal loading was 3.9 mAh cm-2 with 35 um Li foil.\n\n"
            "Acknowledgements\n"
            "Funded by Grant 12345.\n"
        )
        stripped = strip_references_section(nature_doc)
        assert "400 cycles" in stripped
        assert "3.9 mAh cm-2" in stripped
        assert "12.0 mAh cm-2" not in stripped
        assert "Grant 12345" not in stripped

    def test_b16_strip_references_preserves_page_marker_before_post_references_methods(self) -> None:
        nature_doc = (
            "[Page 5]\n"
            "Main Text\n"
            "High-energy NCM811 || Li pouch cell demonstrated 400 cycles.\n\n"
            "References\n"
            "[1] Cited ref with 12.0 mAh cm-2 loading.\n\n"
            "[Page 6]\n"
            "[20] Another ref on page 6.\n\n"
            "[Page 7]\n"
            "Methods\n"
            "Cathode areal loading was 3.9 mAh cm-2 with 35 um Li foil.\n\n"
            "[Page 8]\n"
            "Acknowledgements\n"
            "Funded by Grant 12345.\n"
        )
        stripped = strip_references_section(nature_doc)
        assert "[Page 7]\nMethods" in stripped
        assert "3.9 mAh cm-2" in stripped
        assert "12.0 mAh cm-2" not in stripped
        assert "Another ref on page 6" not in stripped
        assert "Grant 12345" not in stripped

        # Verify downstream page inference resolves Methods quote to page 7 (not page 5)
        payload = {
            "document_title": "Nature Methods Page Test",
            "areal_loading_mAh_cm2": 3.9,
            "evidence_quotes": [
                {
                    "field_name": "areal_loading_mAh_cm2",
                    "quote": "Cathode areal loading was 3.9 mAh cm-2",
                }
            ],
        }
        metrics = parse_tier2_response(
            json.dumps(payload),
            source_text=stripped,
            document_title="Nature Methods Page Test",
        )
        assert metrics.areal_loading_mAh_cm2 == pytest.approx(3.9)
        assert metrics.evidence_quotes[0].page_number == 7

    def test_b02_strip_references_handles_nature_online_content_and_runin_acknowledgements(self) -> None:
        nature_article = (
            "[Page 6]\n"
            "Main Text\n"
            "The ASSLB achieved 7.64 mAh cm-2 at low stack pressure.\n\n"
            "Online content\n"
            "Any methods, additional references, Nature Portfolio reporting summaries are available online.\n"
            "1. Kasemchainan, J. et al. Anode-free multi-layer pouch battery. Nature Mater. 18, 1105 (2019).\n\n"
            "[Page 8]\n"
            "Methods\n"
            "Composite cathodes were prepared with 3.8 mAh cm-2 areal loading.\n\n"
            "[Page 9]\n"
            "Acknowledgements This work was supported by DOE award DE-AC05-76RL01830.\n"
        )
        stripped = strip_references_section(nature_article)
        assert "7.64 mAh cm-2" in stripped
        assert "[Page 8]\nMethods" in stripped
        assert "3.8 mAh cm-2" in stripped
        assert "Kasemchainan" not in stripped
        assert "Anode-free multi-layer pouch" not in stripped
        assert "DE-AC05-76RL01830" not in stripped


class TestTableFormattingAndPDFPlumberPrimary:
    def test_format_table_as_markdown_cleanly_formats_and_skips_degenerate_tables(self) -> None:
        table = [
            ["Parameter", "QSE Cell", "Control"],
            ["Areal loading\n(mAh/cm2)", "3.8", "1.2"],
            ["Li foil (µm)", "40", None],
        ]
        md = format_table_as_markdown(table)
        assert "| Parameter | QSE Cell | Control |" in md
        assert "| --- | --- | --- |" in md
        assert "| Areal loading (mAh/cm2) | 3.8 | 1.2 |" in md
        assert "| Li foil (µm) | 40 |  |" in md

        assert format_table_as_markdown([]) == ""
        assert format_table_as_markdown([["OnlyOneCell"]]) == ""

    def test_pdfplumber_two_column_reading_order_and_table_extraction(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Full-width title spanning both columns, followed by interleaved left & right column words
        words = [
            # Full-width header at top=40
            {"text": "Practical", "x0": 90.0, "x1": 180.0, "top": 40.0, "bottom": 55.0},
            {"text": "QSE", "x0": 260.0, "x1": 340.0, "top": 40.0, "bottom": 55.0},
            {"text": "Manuscript", "x0": 410.0, "x1": 510.0, "top": 40.0, "bottom": 55.0},
            # Left column lines (x0 in 50..240)
            {"text": "LeftCol", "x0": 50.0, "x1": 100.0, "top": 100.0, "bottom": 112.0},
            {"text": "line", "x0": 110.0, "x1": 140.0, "top": 100.0, "bottom": 112.0},
            {"text": "one", "x0": 150.0, "x1": 180.0, "top": 100.0, "bottom": 112.0},
            {"text": "LeftCol", "x0": 50.0, "x1": 100.0, "top": 120.0, "bottom": 132.0},
            {"text": "line", "x0": 110.0, "x1": 140.0, "top": 120.0, "bottom": 132.0},
            {"text": "two", "x0": 150.0, "x1": 180.0, "top": 120.0, "bottom": 132.0},
            {"text": "LeftCol", "x0": 50.0, "x1": 100.0, "top": 140.0, "bottom": 152.0},
            {"text": "line", "x0": 110.0, "x1": 140.0, "top": 140.0, "bottom": 152.0},
            {"text": "three", "x0": 150.0, "x1": 195.0, "top": 140.0, "bottom": 152.0},
            {"text": "LeftCol", "x0": 50.0, "x1": 100.0, "top": 160.0, "bottom": 172.0},
            {"text": "line", "x0": 110.0, "x1": 140.0, "top": 160.0, "bottom": 172.0},
            {"text": "four", "x0": 150.0, "x1": 185.0, "top": 160.0, "bottom": 172.0},
            # Right column lines (x0 in 330..530) at identical vertical positions
            {"text": "RightCol", "x0": 330.0, "x1": 390.0, "top": 100.0, "bottom": 112.0},
            {"text": "line", "x0": 400.0, "x1": 430.0, "top": 100.0, "bottom": 112.0},
            {"text": "alpha", "x0": 440.0, "x1": 480.0, "top": 100.0, "bottom": 112.0},
            {"text": "RightCol", "x0": 330.0, "x1": 390.0, "top": 120.0, "bottom": 132.0},
            {"text": "line", "x0": 400.0, "x1": 430.0, "top": 120.0, "bottom": 132.0},
            {"text": "beta", "x0": 440.0, "x1": 475.0, "top": 120.0, "bottom": 132.0},
            {"text": "RightCol", "x0": 330.0, "x1": 390.0, "top": 140.0, "bottom": 152.0},
            {"text": "line", "x0": 400.0, "x1": 430.0, "top": 140.0, "bottom": 152.0},
            {"text": "gamma", "x0": 440.0, "x1": 490.0, "top": 140.0, "bottom": 152.0},
            {"text": "RightCol", "x0": 330.0, "x1": 390.0, "top": 160.0, "bottom": 172.0},
            {"text": "line", "x0": 400.0, "x1": 430.0, "top": 160.0, "bottom": 172.0},
            {"text": "delta", "x0": 440.0, "x1": 485.0, "top": 160.0, "bottom": 172.0},
        ]
        table = [
            ["Metric", "Reported"],
            ["Areal loading", "4.1 mAh/cm2"],
            ["E/C ratio", "2.6 g/Ah"],
        ]
        fake_mod = _make_fake_pdfplumber_module(
            pages=[_FakePlumberPage(width=600.0, height=800.0, words=words, tables=[table])],
            metadata={"Title": "Practical QSE Manuscript", "Author": "Test Lab"},
        )
        monkeypatch.setattr("scouting.pdf_reader._import_pdfplumber", lambda: fake_mod)

        doc = read_pdf(b"%PDF-1.4 dummy bytes", source_filename="two_col.pdf")

        assert isinstance(doc, ParsedPDFDocument)
        assert doc.parser_backend == "pdfplumber"
        assert doc.page_count == 1
        assert doc.pages[0].is_two_column is True
        assert doc.metadata.get("title") == "Practical QSE Manuscript"
        # Reading order: header -> all left column lines -> all right column lines
        pos_header = doc.text.index("Practical QSE Manuscript")
        pos_left_1 = doc.text.index("LeftCol line one")
        pos_left_4 = doc.text.index("LeftCol line four")
        pos_right_1 = doc.text.index("RightCol line alpha")
        pos_right_4 = doc.text.index("RightCol line delta")
        assert pos_header < pos_left_1 < pos_left_4 < pos_right_1 < pos_right_4
        # Table formatted as Markdown is preserved in both doc.tables and doc.text
        assert len(doc.tables) == 1
        assert "| Areal loading | 4.1 mAh/cm2 |" in doc.tables[0]
        assert "| E/C ratio | 2.6 g/Ah |" in doc.text

    def test_b02_nature_narrow_shifted_gutter_detection_and_references_isolation(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Realistic Nature Communications geometry: W=595.3, left col x=39.7..294.8,
        # right col x=306.1..555.6 -> 11.3 pt gutter centered at 300.45 (> mid_x=297.64).
        words = [
            # Full-width article title at top=40
            {"text": "Nature", "x0": 39.7, "x1": 90.0, "top": 40.0, "bottom": 52.0},
            {"text": "Solid-State", "x0": 265.0, "x1": 335.0, "top": 40.0, "bottom": 52.0},
            {"text": "Electrolyte", "x0": 345.0, "x1": 420.0, "top": 40.0, "bottom": 52.0},
            # Left column (x0=39.7 .. x1=294.8) — right edge crosses old mid_x=297.64 minus half_gap!
            {"text": "LeftOne", "x0": 39.7, "x1": 160.0, "top": 100.0, "bottom": 109.0},
            {"text": "cathode", "x0": 165.0, "x1": 294.8, "top": 100.0, "bottom": 109.0},
            {"text": "LeftTwo", "x0": 39.7, "x1": 160.0, "top": 112.0, "bottom": 121.0},
            {"text": "loading", "x0": 165.0, "x1": 294.8, "top": 112.0, "bottom": 121.0},
            {"text": "LeftThree", "x0": 39.7, "x1": 160.0, "top": 124.0, "bottom": 133.0},
            {"text": "practical", "x0": 165.0, "x1": 294.8, "top": 124.0, "bottom": 133.0},
            {"text": "LeftFour", "x0": 39.7, "x1": 160.0, "top": 136.0, "bottom": 145.0},
            {"text": "pouch", "x0": 165.0, "x1": 294.8, "top": 136.0, "bottom": 145.0},
            # Right column (x0=306.1 .. x1=555.6) — includes standalone References heading
            {"text": "RightOne", "x0": 306.1, "x1": 420.0, "top": 100.0, "bottom": 109.0},
            {"text": "cycling", "x0": 425.0, "x1": 555.6, "top": 100.0, "bottom": 109.0},
            {"text": "References", "x0": 306.1, "x1": 365.0, "top": 112.0, "bottom": 121.0},
            {"text": "1.", "x0": 306.1, "x1": 315.0, "top": 124.0, "bottom": 133.0},
            {"text": "CitedPaper", "x0": 318.0, "x1": 420.0, "top": 124.0, "bottom": 133.0},
            {"text": "anode-free", "x0": 425.0, "x1": 555.6, "top": 124.0, "bottom": 133.0},
            {"text": "2.", "x0": 306.1, "x1": 315.0, "top": 136.0, "bottom": 145.0},
            {"text": "SecondCitation", "x0": 318.0, "x1": 555.6, "top": 136.0, "bottom": 145.0},
        ]
        # Native fallback text simulates old buggy cross-column merge
        buggy_native = "LeftTwo loading References\nLeftThree practical 1. CitedPaper anode-free"
        fake_mod = _make_fake_pdfplumber_module(
            pages=[_FakePlumberPage(width=595.3, height=790.9, words=words, text=buggy_native)],
        )
        monkeypatch.setattr("scouting.pdf_reader._import_pdfplumber", lambda: fake_mod)

        doc = read_pdf(b"%PDF-1.4 dummy", source_filename="nature_narrow_gutter.pdf")

        assert doc.pages[0].is_two_column is True
        assert doc.references_stripped is True
        assert "LeftOne cathode" in doc.text
        assert "LeftFour pouch" in doc.text
        assert "RightOne cycling" in doc.text
        # Column order preserved and post-References citations cleanly stripped
        assert doc.text.index("LeftFour pouch") < doc.text.index("RightOne cycling")
        assert "CitedPaper" not in doc.text
        assert "anode-free" not in doc.text

    def test_b02_filters_rotated_chars_tunes_x_tolerance_and_keeps_subscripts_inline(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        recorded_kwargs: List[Dict[str, Any]] = []
        filter_called = {"called": False}

        class _FilterablePlumberPage(_FakePlumberPage):
            def filter(self, fn: Any) -> "_FilterablePlumberPage":
                filter_called["called"] = True
                # Verify filter drops rotated char objects (upright=False) and keeps upright & non-char
                assert fn({"object_type": "char", "text": "y", "upright": False}) is False
                assert fn({"object_type": "char", "text": "A", "upright": True}) is True
                assert fn({"object_type": "line"}) is True
                kept_words = [w for w in self._words if w.get("upright", True) is not False]
                return _FilterablePlumberPage(
                    width=self.width,
                    height=self.height,
                    words=kept_words,
                    text=self._text,
                    tables=self._tables,
                )

            def extract_words(self, **kwargs: Any) -> List[Dict[str, Any]]:
                recorded_kwargs.append(dict(kwargs))
                return list(self._words)

        words = [
            # Rotated vertical figure-axis text (upright=False) that MUST be discarded
            {"text": "160", "x0": 20.0, "x1": 28.0, "top": 100.0, "bottom": 115.0, "upright": False},
            {"text": "yticapac", "x0": 20.0, "x1": 28.0, "top": 116.0, "bottom": 150.0, "upright": False},
            # Left column with chemical formula subscripts (top shifted +4.3 pt > 4.0) & superscripts
            {"text": "Garnet", "x0": 40.0, "x1": 75.0, "top": 100.0, "bottom": 109.3, "upright": True},
            {"text": "Li", "x0": 78.0, "x1": 86.0, "top": 100.0, "bottom": 109.3, "upright": True},
            {"text": "7", "x0": 86.0, "x1": 89.0, "top": 104.3, "bottom": 109.8, "upright": True},
            {"text": "La", "x0": 89.0, "x1": 99.0, "top": 100.0, "bottom": 109.3, "upright": True},
            {"text": "3", "x0": 99.0, "x1": 102.0, "top": 104.3, "bottom": 109.8, "upright": True},
            {"text": "Zr", "x0": 102.0, "x1": 111.0, "top": 100.0, "bottom": 109.3, "upright": True},
            {"text": "2", "x0": 111.0, "x1": 114.0, "top": 104.3, "bottom": 109.8, "upright": True},
            {"text": "O", "x0": 114.0, "x1": 121.0, "top": 100.0, "bottom": 109.3, "upright": True},
            {"text": "12", "x0": 121.0, "x1": 127.0, "top": 104.3, "bottom": 109.8, "upright": True},
            {"text": "pellet", "x0": 130.0, "x1": 290.0, "top": 100.0, "bottom": 109.3, "upright": True},
            # Line 2 left: superscripts (Li+ and mS cm-1)
            {"text": "Fast", "x0": 40.0, "x1": 62.0, "top": 112.0, "bottom": 121.3, "upright": True},
            {"text": "Li", "x0": 65.0, "x1": 72.0, "top": 112.0, "bottom": 121.3, "upright": True},
            {"text": "+", "x0": 71.8, "x1": 74.8, "top": 110.1, "bottom": 116.1, "upright": True},
            {"text": "1.5", "x0": 78.0, "x1": 92.0, "top": 112.0, "bottom": 121.3, "upright": True},
            {"text": "mS", "x0": 95.0, "x1": 108.0, "top": 112.0, "bottom": 121.3, "upright": True},
            {"text": "cm", "x0": 110.0, "x1": 122.0, "top": 112.0, "bottom": 121.3, "upright": True},
            {"text": "−1", "x0": 122.0, "x1": 128.0, "top": 110.2, "bottom": 116.2, "upright": True},
            {"text": "at25C", "x0": 132.0, "x1": 290.0, "top": 112.0, "bottom": 121.3, "upright": True},
            {"text": "LeftLineThree", "x0": 40.0, "x1": 290.0, "top": 124.0, "bottom": 133.3, "upright": True},
            # Right column (offset slightly or aligned across 12 pt gutter at 294..306)
            {"text": "RightLineOne", "x0": 306.0, "x1": 550.0, "top": 100.0, "bottom": 109.3, "upright": True},
            {"text": "RightLineTwo", "x0": 306.0, "x1": 550.0, "top": 112.0, "bottom": 121.3, "upright": True},
            {"text": "RightLineThree", "x0": 306.0, "x1": 550.0, "top": 124.0, "bottom": 133.3, "upright": True},
        ]
        page = _FilterablePlumberPage(width=595.3, height=790.9, words=words)
        fake_mod = _make_fake_pdfplumber_module(pages=[page])
        monkeypatch.setattr("scouting.pdf_reader._import_pdfplumber", lambda: fake_mod)

        doc = read_pdf(b"%PDF-1.4 dummy", source_filename="nature_formulas.pdf")

        assert filter_called["called"] is True
        assert recorded_kwargs, "extract_words must be called"
        xt = recorded_kwargs[0].get("x_tolerance")
        assert xt is not None and 1.0 <= float(xt) <= 1.5
        assert "yticapac" not in doc.text
        assert "160" not in doc.text
        assert "Garnet Li7La3Zr2O12 pellet" in doc.text
        assert "Fast Li+ 1.5 mS cm−1" in doc.text
        assert doc.pages[0].is_two_column is True


class TestPyPDFFallbackAndRealPDFIO:
    def test_pypdf_fallback_reads_real_pdf_path_bytes_stream_and_strips_references(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        pdf_bytes = _build_real_pdf_bytes(
            [
                [
                    "In-Situ Gel Polymer Electrolyte for Practical Li-Metal Cells",
                    "Experimental Section",
                    "The NCM811 cathode areal loading was 3.6 mAh cm-2 with 50 um Li foil.",
                    "Electrolyte volume was 60 uL in a 12 mm diameter CR2032 coin full cell.",
                ],
                [
                    "Results and Discussion",
                    "The cell retained 91.2% capacity after 300 cycles at 25 C.",
                    "References",
                    "[1] Fake Reference Paper with 9.9 mAh cm-2 loading (2022).",
                ],
            ]
        )
        pdf_file = tmp_path / "qse_sample.pdf"
        pdf_file.write_bytes(pdf_bytes)

        # Force pdfplumber to raise so fallback to real pypdf executes
        broken_plumber = _make_fake_pdfplumber_module(
            pages=[],
            raise_on_open=RuntimeError("pdfplumber simulated crash"),
        )
        monkeypatch.setattr("scouting.pdf_reader._import_pdfplumber", lambda: broken_plumber)

        # 1) Path input
        doc_path = read_pdf(pdf_file)
        assert doc_path.parser_backend == "pypdf"
        assert doc_path.page_count == 2
        assert doc_path.references_stripped is True
        assert doc_path.source_filename == "qse_sample.pdf"
        assert doc_path.metadata.get("title") == "In-Situ Gel Polymer Electrolyte for Practical Li-Metal Pouch Cells"
        assert "3.6 mAh cm-2" in doc_path.text
        assert "91.2% capacity" in doc_path.text
        assert "9.9 mAh cm-2" not in doc_path.text
        assert any("pdfplumber" in w.lower() for w in doc_path.warnings)

        # 2) Bytes input with max_pages=1
        doc_bytes = read_pdf(pdf_bytes, max_pages=1, strip_references=False)
        assert doc_bytes.page_count == 1
        assert "3.6 mAh cm-2" in doc_bytes.text
        assert "91.2% capacity" not in doc_bytes.text

        # 3) Stream (UploadedFile-like) input via convenience extract_text_from_pdf
        stream = io.BytesIO(pdf_bytes)
        stream.name = "uploaded_qse.pdf"  # type: ignore[attr-defined]
        text = extract_text_from_pdf(stream)
        assert "3.6 mAh cm-2" in text
        assert "9.9 mAh cm-2" not in text

    def test_select_tier2_context_preserves_experimental_and_tables_when_truncated(self) -> None:
        intro = "[Page 1]\nTitle: High-Loading QSE\n" + ("Background text. " * 250)
        experimental = (
            "\n\n[Page 6]\nExperimental Section\n"
            "Cathode areal loading was 4.0 mAh cm-2 with 40 um Li foil and 15 wt% liquid plasticizer.\n"
        )
        table_block = "\n| Parameter | Value |\n| --- | --- |\n| E/C ratio | 2.5 g/Ah |\n"
        full_text = intro + ("\n\n[Page 3]\nFiller discussion. " * 120) + experimental + table_block

        selected = select_tier2_context(full_text, max_chars=2500)
        assert len(selected) <= 2600
        assert "Title: High-Loading QSE" in selected
        assert "4.0 mAh cm-2" in selected
        assert "2.5 g/Ah" in selected

    def test_b16_select_tier2_context_preserves_numbered_methods_subsections(self) -> None:
        intro = "[Page 1]\nTitle: Numbered Methods Study\n" + ("Introduction filler text. " * 180)
        experimental = (
            "\n\n[Page 4]\n"
            "2. Experimental Section\n"
            "2.1 Materials\n"
            "LiPF6 salt and fluorinated solvents were dried over molecular sieves.\n"
            "2.2 Cell Assembly\n"
            "Cathode areal loading was 4.1 mAh cm-2 paired with 35 um Li foil.\n"
            "2.2.1 Pouch Fabrication\n"
            "Multi-layer pouch cells were injected with 180 uL electrolyte.\n"
            "3. Results and Discussion\n"
            + ("Post-methods discussion filler. " * 200)
        )
        full_text = intro + experimental
        selected = select_tier2_context(full_text, max_chars=2600)

        assert "2. Experimental Section" in selected
        assert "2.1 Materials" in selected
        assert "4.1 mAh cm-2" in selected
        assert "35 um Li foil" in selected
        assert "180 uL electrolyte" in selected

    def test_pdfplumber_empty_text_triggers_pypdf_fallback_and_bad_inputs_raise(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        pdf_bytes = _build_real_pdf_bytes([["Fallback page content: areal loading 3.4 mAh cm-2."]])
        empty_plumber = _make_fake_pdfplumber_module(
            pages=[_FakePlumberPage(words=[], text="", tables=[])],
        )
        monkeypatch.setattr("scouting.pdf_reader._import_pdfplumber", lambda: empty_plumber)

        doc = read_pdf(pdf_bytes)
        assert doc.parser_backend == "pypdf"
        assert "3.4 mAh cm-2" in doc.text
        assert any("empty text" in w.lower() for w in doc.warnings)

        with pytest.raises(FileNotFoundError):
            read_pdf(tmp_path / "missing.pdf")

        with pytest.raises(TypeError):
            read_pdf(12345)  # type: ignore[arg-type]


# =============================================================================
# Part B: Tier 2 Full-Text Experimental Extraction Tests
# =============================================================================


class TestTier2DomainConfigAndQuoteVerification:
    def test_tier2_schema_and_prompt_enforce_zero_fabrication_and_verbatim_quotes(self) -> None:
        assert "properties" in TIER2_RESPONSE_SCHEMA
        props = TIER2_RESPONSE_SCHEMA["properties"]
        for expected_key in (
            "document_title",
            "areal_loading_mAh_cm2",
            "reported_np_ratio",
            "li_foil_thickness_um",
            "reported_ec_ratio_g_Ah",
            "electrolyte_volume_uL",
            "liquid_plasticizer_wt_pct",
            "stack_pressure_MPa",
            "electrolyte_separator_thickness_um",
            "operating_temp_C",
            "cell_format",
            "evidence_quotes",
        ):
            assert expected_key in props

        assert "ZERO-FABRICATION" in TIER2_SYSTEM_INSTRUCTION.upper()
        prompt = build_tier2_extraction_prompt(
            track=TechTrack.SSB,
            manuscript_text="Stack pressure was 1.5 MPa.",
        )
        assert "ssb" in prompt.lower()
        assert "Stack pressure was 1.5 MPa." in prompt
        assert "verbatim" in prompt.lower()

    def test_verify_verbatim_quote_matches_normalized_and_rejects_fabricated(self) -> None:
        source = (
            "The cathode active mass loading was 20.5 mg cm−2 (areal loading of 3.8 mAh/cm2) "
            "paired with a 40 μm Li foil."
        )
        # Exact match
        assert verify_verbatim_quote("areal loading of 3.8 mAh/cm2", source) is True
        # Normalized unicode minus & micro sign & whitespace
        assert verify_verbatim_quote("20.5 mg cm-2   (areal loading of 3.8 mAh/cm2)", source) is True
        assert verify_verbatim_quote("paired with a 40 µm Li foil", source) is True
        # Fabricated / paraphrased quote must fail
        assert verify_verbatim_quote("The reported N/P ratio was 2.0 using 50 um Li", source) is False
        assert verify_verbatim_quote("", source) is False


class TestTier2ResponseParsingAndZeroFabrication:
    def test_parse_tier2_response_accepts_grounded_values_and_infers_page_numbers(self) -> None:
        payload = {
            "document_title": "In-Situ Cross-Linked Gel-Polymer Electrolyte",
            "electrolyte_system": "In-situ fluorinated gel-polymer QSE",
            "cathode_material": "NCM811",
            "anode_material": "Li metal",
            "areal_loading_mAh_cm2": 3.8,
            "cathode_active_mass_loading_mg_cm2": 20.5,
            "electrode_diameter_mm": 12.0,
            "reported_np_ratio": "Not Reported",
            "li_foil_thickness_um": 40.0,
            "electrolyte_volume_uL": 55.0,
            "liquid_plasticizer_wt_pct": 18.0,
            "electrolyte_separator_thickness_um": 28.0,
            "operating_temp_C": 25.0,
            "cold_test_temp_C": -40.0,
            "cell_format": "multi-layer pouch cell",
            "cell_capacity_mAh": 1200.0,
            "cycle_life_count": 350,
            "capacity_retention_pct": 88.5,
            "coulombic_efficiency_pct": 99.6,
            "ionic_conductivity_mS_cm": 2.4,
            "evidence_quotes": [
                {
                    "field_name": "areal_loading_mAh_cm2",
                    "quote": "corresponding to an areal loading of 3.8 mAh cm-2",
                },
                {
                    "field_name": "cathode_active_mass_loading_mg_cm2",
                    "quote": "cathode mass loading of 20.5 mg cm-2",
                },
                {
                    "field_name": "electrode_diameter_mm",
                    "quote": "Circular electrodes with a diameter of 12 mm",
                },
                {
                    "field_name": "li_foil_thickness_um",
                    "quote": "using 40 µm Li foil anode",
                },
                {
                    "field_name": "electrolyte_volume_uL",
                    "quote": "55 µL of precursor electrolyte",
                },
                {
                    "field_name": "liquid_plasticizer_wt_pct",
                    "quote": "containing 18 wt% liquid plasticizer",
                },
                {
                    "field_name": "electrolyte_separator_thickness_um",
                    "quote": "a 28 µm QSE separator membrane",
                },
                {
                    "field_name": "operating_temp_C",
                    "quote": "ionic conductivity of 2.4 mS cm-1 at 25 °C",
                },
                {
                    "field_name": "cold_test_temp_C",
                    "quote": "operates reliably down to -40 °C",
                },
                {
                    "field_name": "cell_format",
                    "quote": "a 1.2 Ah multi-layer pouch cell was assembled",
                },
                {
                    "field_name": "cell_capacity_mAh",
                    "quote": "a 1.2 Ah multi-layer pouch cell was assembled",
                },
                {
                    "field_name": "cycle_life_count",
                    "quote": "retained 88.5% capacity after 350 cycles",
                },
                {
                    "field_name": "capacity_retention_pct",
                    "quote": "retained 88.5% capacity after 350 cycles",
                },
                {
                    "field_name": "coulombic_efficiency_pct",
                    "quote": "average Coulombic efficiency of 99.6%",
                },
                {
                    "field_name": "ionic_conductivity_mS_cm",
                    "quote": "ionic conductivity of 2.4 mS cm-1 at 25 °C",
                },
            ],
        }
        raw_response = f"```json\n{json.dumps(payload)}\n```"

        metrics = parse_tier2_response(
            raw_response,
            source_text=SAMPLE_QSE_MANUSCRIPT,
            document_title="Fallback Title",
            track=TechTrack.QSE_LMB,
            paper_id="W9001",
            source_filename="qse_paper.pdf",
        )

        assert isinstance(metrics, ExtractedExperimentalMetrics)
        assert metrics.paper_id == "W9001"
        assert metrics.source_filename == "qse_paper.pdf"
        assert metrics.areal_loading_mAh_cm2 == 3.8
        assert metrics.reported_np_ratio is None
        assert metrics.li_foil_thickness_um == 40.0
        assert metrics.electrolyte_volume_uL == 55.0
        assert metrics.liquid_plasticizer_wt_pct == 18.0
        assert metrics.cell_format == CellFormat.MULTI_LAYER_POUCH
        assert metrics.cell_capacity_mAh == 1200.0
        assert metrics.cold_test_temp_C == -40.0

        # Page numbers should be inferred automatically from [Page N] markers
        quote_by_field = {q.field_name: q for q in metrics.evidence_quotes}
        assert quote_by_field["liquid_plasticizer_wt_pct"].page_number == 1
        assert quote_by_field["areal_loading_mAh_cm2"].page_number == 2
        assert quote_by_field["cycle_life_count"].page_number == 3

    def test_zero_fabrication_drops_ungrounded_hallucinated_and_numeric_mismatch_fields(self) -> None:
        # Manuscript mentions areal loading 3.8 mAh cm-2 and 40 um Li foil,
        # but NEVER mentions N/P ratio or E/C ratio.
        payload = {
            "document_title": "QSE Test",
            "areal_loading_mAh_cm2": 3.8,
            "li_foil_thickness_um": 99.0,  # Conflicting number vs quote ("40 µm")
            "reported_np_ratio": 2.17,  # Back-calculated / unquoted hallucination
            "reported_ec_ratio_g_Ah": 3.0,  # Backed only by a fabricated quote
            "stack_pressure_MPa": 1.0,  # Completely absent from manuscript
            "evidence_quotes": [
                {
                    "field_name": "areal_loading_mAh_cm2",
                    "quote": "corresponding to an areal loading of 3.8 mAh cm-2",
                },
                {
                    "field_name": "li_foil_thickness_um",
                    "quote": "using 40 µm Li foil anode",
                },
                {
                    "field_name": "reported_ec_ratio_g_Ah",
                    "quote": "The E/C ratio was strictly controlled to 3.0 g/Ah.",
                },
            ],
        }

        metrics = parse_tier2_response(
            json.dumps(payload),
            source_text=SAMPLE_QSE_MANUSCRIPT,
            document_title="QSE Test",
            track=TechTrack.QSE_LMB,
            strict_quote_grounding=True,
        )

        # Grounded field survives
        assert metrics.areal_loading_mAh_cm2 == 3.8
        # Ungrounded / fabricated / conflicting fields MUST be nullified
        assert metrics.reported_np_ratio is None
        assert metrics.reported_ec_ratio_g_Ah is None
        assert metrics.stack_pressure_MPa is None
        assert metrics.li_foil_thickness_um is None
        # Fabricated quote must be removed
        assert all(q.field_name != "reported_ec_ratio_g_Ah" for q in metrics.evidence_quotes)
        # Audit trail in extraction_notes
        assert metrics.extraction_notes is not None
        assert "reported_np_ratio" in metrics.extraction_notes
        assert "reported_ec_ratio_g_Ah" in metrics.extraction_notes
        assert "li_foil_thickness_um" in metrics.extraction_notes

    def test_parse_tier2_response_raises_on_malformed_json(self) -> None:
        with pytest.raises(Tier2ParseError):
            parse_tier2_response(
                "not valid json at all",
                source_text=SAMPLE_QSE_MANUSCRIPT,
                document_title="Broken",
            )


class TestTier2HeuristicExtractor:
    def test_heuristic_extracts_qse_metrics_with_verbatim_quotes_and_zero_fabrication(self) -> None:
        metrics = extract_tier2_heuristic(
            SAMPLE_QSE_MANUSCRIPT,
            document_title="QSE Practical Study",
            track=TechTrack.QSE_LMB,
        )

        assert metrics.electrolyte_system is not None
        assert "gel-polymer" in metrics.electrolyte_system.lower()
        assert metrics.cathode_material == "NCM811"
        assert metrics.anode_material == "Li Metal"
        assert metrics.areal_loading_mAh_cm2 == pytest.approx(3.8)
        assert metrics.cathode_active_mass_loading_mg_cm2 == pytest.approx(20.5)
        assert metrics.electrode_diameter_mm == pytest.approx(12.0)
        assert metrics.li_foil_thickness_um == pytest.approx(40.0)
        assert metrics.electrolyte_volume_uL == pytest.approx(55.0)
        assert metrics.electrolyte_density_g_mL == pytest.approx(1.24)
        assert metrics.liquid_plasticizer_wt_pct == pytest.approx(18.0)
        assert metrics.electrolyte_separator_thickness_um == pytest.approx(28.0)
        assert metrics.operating_temp_C == pytest.approx(25.0)
        assert metrics.cold_test_temp_C == pytest.approx(-40.0)
        assert metrics.cell_format == CellFormat.MULTI_LAYER_POUCH
        assert metrics.cell_capacity_mAh == pytest.approx(1200.0)
        assert metrics.cycle_life_count == 350
        assert metrics.capacity_retention_pct == pytest.approx(88.5)
        assert metrics.coulombic_efficiency_pct == pytest.approx(99.6)
        assert metrics.ionic_conductivity_mS_cm == pytest.approx(2.4)

        # Zero-Fabrication: omitted parameters MUST remain None (never back-calculated)
        assert metrics.reported_np_ratio is None
        assert metrics.reported_ec_ratio_g_Ah is None
        assert metrics.reported_ec_ratio_uL_mAh is None
        assert metrics.stack_pressure_MPa is None

        # Every quote must be genuinely verbatim-present in the manuscript
        assert len(metrics.evidence_quotes) >= 10
        for ev in metrics.evidence_quotes:
            assert verify_verbatim_quote(ev.quote, SAMPLE_QSE_MANUSCRIPT), (
                f"Quote for {ev.field_name} not grounded in source: {ev.quote!r}"
            )

    def test_heuristic_extracts_ssb_anode_free_and_stack_pressure(self) -> None:
        metrics = extract_tier2_heuristic(
            SAMPLE_SSB_MANUSCRIPT,
            document_title="Halide-Sulfide SSB",
            track=TechTrack.SSB,
        )

        assert metrics.track == TechTrack.SSB
        assert metrics.anode_free is True
        assert metrics.reported_np_ratio == pytest.approx(0.0)
        assert metrics.areal_loading_mAh_cm2 == pytest.approx(4.2)
        assert metrics.electrolyte_separator_thickness_um == pytest.approx(35.0)
        assert metrics.stack_pressure_MPa == pytest.approx(1.5)
        assert metrics.operating_temp_C == pytest.approx(30.0)
        assert metrics.cell_format == CellFormat.SINGLE_LAYER_POUCH
        assert metrics.cell_capacity_mAh == pytest.approx(240.0)
        assert metrics.cycle_life_count == 250
        assert metrics.capacity_retention_pct == pytest.approx(84.0)
        assert metrics.ionic_conductivity_mS_cm == pytest.approx(3.6)
        assert metrics.electrolyte_volume_uL is None

    def test_heuristic_sparse_manuscript_never_fabricates_numbers(self) -> None:
        sparse_text = "This review discusses next-generation solid-state battery electrolytes qualitatively."
        metrics = extract_tier2_heuristic(
            sparse_text,
            document_title="Qualitative Review",
            track=TechTrack.SSB,
        )

        assert metrics.areal_loading_mAh_cm2 is None
        assert metrics.reported_np_ratio is None
        assert metrics.li_foil_thickness_um is None
        assert metrics.reported_ec_ratio_g_Ah is None
        assert metrics.electrolyte_volume_uL is None
        assert metrics.stack_pressure_MPa is None
        assert metrics.electrolyte_separator_thickness_um is None
        assert metrics.operating_temp_C is None
        assert metrics.cell_format == CellFormat.UNKNOWN

    def test_heuristic_extracts_explicit_ec_np_ratios_and_ignores_synthesis_oven_temps(self) -> None:
        text = (
            "[Page 1]\n"
            "The composite cathode was dried at 80 °C in a vacuum oven overnight and the gel was polymerized at 65 °C.\n"
            "Full pouch cells were assembled with an N/P ratio of 2.1, an E/C ratio of 2.8 g Ah-1 "
            "(also corresponding to 2.3 µL/mAh), and tested at 25 °C.\n"
        )
        metrics = extract_tier2_heuristic(
            text,
            document_title="Lean Electrolyte Pouch",
            track=TechTrack.QSE_LMB,
        )
        assert metrics.reported_np_ratio == pytest.approx(2.1)
        assert metrics.reported_ec_ratio_g_Ah == pytest.approx(2.8)
        assert metrics.reported_ec_ratio_uL_mAh == pytest.approx(2.3)
        assert metrics.operating_temp_C == pytest.approx(25.0)
        # Ensure oven/polymerization temperatures did not leak into operating_temp_C
        only_oven = "The electrode was dried at 80 °C and sintered at 900 °C."
        m_oven = extract_tier2_heuristic(only_oven, document_title="Synthesis Only")
        assert m_oven.operating_temp_C is None


class TestTier2FullTextExtractorEngine:
    def test_tier2_extractor_with_llm_caller_pacing_and_transient_retry(self) -> None:
        clock = FakeClock(start=50.0)
        attempts = {"count": 0}

        def flaky_llm_caller(prompt: str) -> str:
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("503 Service Unavailable - high demand spike")
            return json.dumps(
                {
                    "document_title": "SSB Paper",
                    "stack_pressure_MPa": 1.5,
                    "areal_loading_mAh_cm2": 4.2,
                    "evidence_quotes": [
                        {
                            "field_name": "stack_pressure_MPa",
                            "quote": "stack pressure of 1.5 MPa",
                        },
                        {
                            "field_name": "areal_loading_mAh_cm2",
                            "quote": "areal capacity of 4.2 mAh/cm2",
                        },
                    ],
                }
            )

        extractor = Tier2FullTextExtractor(
            llm_caller=flaky_llm_caller,
            min_request_interval_sec=4.5,
            max_transient_retries=2,
            transient_backoff_base_sec=2.0,
            clock=clock.time,
            sleeper=clock.sleep,
        )
        metrics = extractor.extract_from_text(
            SAMPLE_SSB_MANUSCRIPT,
            document_title="SSB Paper",
            track=TechTrack.SSB,
        )

        assert attempts["count"] == 2
        assert metrics.stack_pressure_MPa == pytest.approx(1.5)
        assert metrics.areal_loading_mAh_cm2 == pytest.approx(4.2)
        # Backoff (2.0s) + remaining pacer wait (2.5s) should have occurred
        assert 2.0 in clock.sleeps

    def test_tier2_extractor_propagates_hard_rpd_quota_error(self) -> None:
        clock = FakeClock()

        def rpd_exhausted(_prompt: str) -> str:
            raise RuntimeError("429 RESOURCE_EXHAUSTED: GenerateRequestsPerDay limit reached")

        extractor = Tier2FullTextExtractor(
            llm_caller=rpd_exhausted,
            min_request_interval_sec=0.0,
            clock=clock.time,
            sleeper=clock.sleep,
        )
        with pytest.raises(HardQuotaError):
            extractor.extract_from_text(
                SAMPLE_QSE_MANUSCRIPT,
                document_title="QSE Paper",
                track=TechTrack.QSE_LMB,
            )

    def test_tier2_extractor_falls_back_to_heuristic_on_malformed_llm_json(self) -> None:
        clock = FakeClock()
        extractor = Tier2FullTextExtractor(
            llm_caller=lambda _prompt: "Sorry, I cannot output JSON right now.",
            min_request_interval_sec=0.0,
            clock=clock.time,
            sleeper=clock.sleep,
        )
        metrics = extractor.extract_from_text(
            SAMPLE_QSE_MANUSCRIPT,
            document_title="QSE Fallback",
            track=TechTrack.QSE_LMB,
        )
        assert metrics.areal_loading_mAh_cm2 == pytest.approx(3.8)
        assert metrics.li_foil_thickness_um == pytest.approx(40.0)
        assert metrics.extraction_notes is not None
        assert "fallback" in metrics.extraction_notes.lower()

    def test_tier2_gemini_adapter_uses_interactions_api_and_supports_generate_content_fallback(
        self,
    ) -> None:
        valid_json = json.dumps(
            {
                "document_title": "SSB Study",
                "stack_pressure_MPa": 1.5,
                "evidence_quotes": [
                    {"field_name": "stack_pressure_MPa", "quote": "stack pressure of 1.5 MPa"}
                ],
            }
        )

        # 1) Interactions API primary
        interactions_client = MagicMock()
        interactions_client.interactions.create.return_value = MagicMock(output_text=valid_json)

        ext1 = Tier2FullTextExtractor(
            genai_client=interactions_client,
            min_request_interval_sec=0.0,
        )
        m1 = ext1.extract_from_text(
            SAMPLE_SSB_MANUSCRIPT,
            document_title="SSB Study",
            track=TechTrack.SSB,
        )
        assert m1.stack_pressure_MPa == pytest.approx(1.5)
        interactions_client.interactions.create.assert_called_once()
        call_kwargs = interactions_client.interactions.create.call_args.kwargs
        assert call_kwargs["response_format"] == TIER2_RESPONSE_SCHEMA

        # 2) generate_content fallback when interactions is absent
        legacy_client = MagicMock(spec=["models"])
        legacy_client.models = MagicMock()
        legacy_client.models.generate_content.return_value = MagicMock(text=valid_json)

        ext2 = Tier2FullTextExtractor(
            genai_client=legacy_client,
            min_request_interval_sec=0.0,
        )
        m2 = ext2.extract_from_text(
            SAMPLE_SSB_MANUSCRIPT,
            document_title="SSB Study",
            track=TechTrack.SSB,
        )
        assert m2.stack_pressure_MPa == pytest.approx(1.5)
        legacy_client.models.generate_content.assert_called_once()

    def test_tier2_extract_from_pdf_end_to_end_offline_mode(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        pdf_bytes = _build_real_pdf_bytes(
            [
                [
                    "In-Situ Gel Polymer Electrolyte for High-Loading Li-Metal Cells",
                    "Experimental Section",
                    "NCM811 cathodes had an areal loading of 3.7 mAh cm-2 and mass loading of 19.5 mg cm-2.",
                    "A 45 um Li foil anode and 30 um QSE separator with 16 wt% liquid plasticizer were used.",
                    "In CR2032 coin cells (12 mm diameter), 50 uL of electrolyte was added.",
                ],
                [
                    "Electrochemical Testing",
                    "Cells cycled at 25 C retained 90.4% capacity after 400 cycles.",
                    "References",
                    "[1] Cited paper with 8.5 mAh cm-2 loading and 10 um Li foil.",
                ],
            ],
            title="In-Situ Gel Polymer Electrolyte for High-Loading Li-Metal Cells",
        )
        pdf_path = tmp_path / "manuscript_qse.pdf"
        pdf_path.write_bytes(pdf_bytes)

        monkeypatch.setattr("scouting.pdf_reader._import_pdfplumber", lambda: None)

        extractor = Tier2FullTextExtractor()  # Offline heuristic mode (no API key)
        result = extractor.extract_from_pdf(pdf_path, track=TechTrack.QSE_LMB)

        assert isinstance(result, Tier2ExtractionResult)
        assert result.extraction_method == "heuristic"
        assert result.document.parser_backend == "pypdf"
        assert result.document.references_stripped is True
        assert result.metrics.document_title == "In-Situ Gel Polymer Electrolyte for High-Loading Li-Metal Cells"
        assert result.metrics.source_filename == "manuscript_qse.pdf"
        assert result.metrics.areal_loading_mAh_cm2 == pytest.approx(3.7)
        assert result.metrics.cathode_active_mass_loading_mg_cm2 == pytest.approx(19.5)
        assert result.metrics.li_foil_thickness_um == pytest.approx(45.0)
        assert result.metrics.electrolyte_separator_thickness_um == pytest.approx(30.0)
        assert result.metrics.liquid_plasticizer_wt_pct == pytest.approx(16.0)
        assert result.metrics.electrode_diameter_mm == pytest.approx(12.0)
        assert result.metrics.electrolyte_volume_uL == pytest.approx(50.0)
        assert result.metrics.operating_temp_C == pytest.approx(25.0)
        assert result.metrics.cycle_life_count == 400
        assert result.metrics.capacity_retention_pct == pytest.approx(90.4)
        # Ensure reference-section numbers were NOT leaked into extraction
        assert result.metrics.areal_loading_mAh_cm2 != 8.5
        assert result.metrics.reported_np_ratio is None
        assert result.metrics.reported_ec_ratio_g_Ah is None


# =============================================================================
# Part C: B-07, B-08, B-14 (Tier 2), and B-15 Regression Tests
# =============================================================================


class TestB07HeuristicUnicodeAndContextGuards:
    def test_b07_unicode_superscripts_mah_spacing_and_celsius_glyph(self) -> None:
        manuscript = (
            "[Page 1]\n"
            "Experimental Section\n"
            "The NCM811 cathode exhibited a mass loading of 19.2 mg cm⁻² and an areal loading "
            "of 3.8 mA h cm⁻².\n"
            "Pouch cells were assembled with a lean E/C ratio of 2.4 g Ah⁻¹ (2.0 µL mA h⁻¹).\n"
            "The fluorinated gel-polymer electrolyte had a density of 1.25 g cm⁻³ and an ionic "
            "conductivity of 1.4 mS cm⁻¹.\n"
            "Full cells were cycled at 25 ℃. Sub-zero tests operated down to -40 ℃.\n"
        )
        metrics = extract_tier2_heuristic(
            manuscript,
            document_title="Unicode Publisher Format Study",
            track=TechTrack.QSE_LMB,
        )
        assert metrics.areal_loading_mAh_cm2 == pytest.approx(3.8)
        assert metrics.cathode_active_mass_loading_mg_cm2 == pytest.approx(19.2)
        assert metrics.reported_ec_ratio_g_Ah == pytest.approx(2.4)
        assert metrics.reported_ec_ratio_uL_mAh == pytest.approx(2.0)
        assert metrics.electrolyte_density_g_mL == pytest.approx(1.25)
        assert metrics.ionic_conductivity_mS_cm == pytest.approx(1.4)
        assert metrics.operating_temp_C == pytest.approx(25.0)
        assert metrics.cold_test_temp_C == pytest.approx(-40.0)
        for ev in metrics.evidence_quotes:
            assert verify_verbatim_quote(ev.quote, manuscript)

        # Also check standard no-space mAh cm⁻², g mL⁻¹, and table ℃
        manuscript_2 = (
            "[Page 1]\n"
            "Cathode areal loading was 4.1 mAh cm⁻² with E/C ratio of 1.9 µL mAh⁻¹.\n"
            "Precursor electrolyte density was 1.22 g mL⁻¹.\n"
            "| Parameter | Value |\n"
            "| --- | --- |\n"
            "| Cold test temp | -30 ℃ |\n"
            "| Operating temp | 30 ℃ |\n"
        )
        m2 = extract_tier2_heuristic(manuscript_2, document_title="Unicode Variant 2")
        assert m2.areal_loading_mAh_cm2 == pytest.approx(4.1)
        assert m2.reported_ec_ratio_uL_mAh == pytest.approx(1.9)
        assert m2.electrolyte_density_g_mL == pytest.approx(1.22)
        assert m2.cold_test_temp_C == pytest.approx(-30.0)
        assert m2.operating_temp_C == pytest.approx(30.0)

    def test_b07_context_exclusion_guards_block_false_matches_and_keep_valid_ones(self) -> None:
        traps_only = (
            "[Page 1]\n"
            "Experimental Section\n"
            "Precursors were prepared in a glass bottle (20mm in diameter) and tested inside a "
            "custom glass cell (20mm diameter) and a stainless steel reactor (50 mm diameter).\n"
            "The NCM811 cathode exhibited a compacted density of 3.4 g cm⁻³ and a tap density of 2.6 g cm⁻³.\n"
            "The sintered solid electrolyte pellet showed a density of 1.85 g cm⁻³.\n"
            "Solid electrolyte powder was cold-pressed under a uniaxial pressure of 300 MPa into a pellet.\n"
            "Cathodes were calendered under a pressure of 200 MPa and sintered under an applied pressure of 50 MPa.\n"
            "| Parameter | Value |\n"
            "| --- | --- |\n"
            "| LiPF6 molarity | 1.2 |\n"
            "| LiTFSI concentration (M) | 1.0 |\n"
            "| Li anode mass (mg) | 15.0 |\n"
            "| Pellet pressing pressure | 350 MPa |\n"
        )
        m_traps = extract_tier2_heuristic(traps_only, document_title="False Positive Traps", track=TechTrack.SSB)
        assert m_traps.electrode_diameter_mm is None
        assert m_traps.electrolyte_density_g_mL is None
        assert m_traps.stack_pressure_MPa is None
        assert m_traps.li_foil_thickness_um is None

        # Valid counterparts must still extract cleanly
        valid_counterparts = (
            "[Page 1]\n"
            "Circular cathode disks (14 mm diameter) were punched for coin cell assembly.\n"
            "The liquid electrolyte density was 1.23 g cm⁻³.\n"
            "All-solid-state cells were cycled under a stack pressure of 2.0 MPa.\n"
            "| Parameter | Value |\n"
            "| --- | --- |\n"
            "| LiPF6 molarity | 1.2 |\n"
            "| Li foil thickness (µm) | 40 |\n"
        )
        m_valid = extract_tier2_heuristic(valid_counterparts, document_title="Valid Counterparts", track=TechTrack.SSB)
        assert m_valid.electrode_diameter_mm == pytest.approx(14.0)
        assert m_valid.electrolyte_density_g_mL == pytest.approx(1.23)
        assert m_valid.stack_pressure_MPa == pytest.approx(2.0)
        assert m_valid.li_foil_thickness_um == pytest.approx(40.0)


class TestB08Tier2StrictValidationHardening:
    def test_b08_parse_tier2_handles_null_anode_free_and_nonpositive_gt0_floats(self) -> None:
        payload = {
            "document_title": "QSE Null & Zero Test",
            "anode_free": None,
            "areal_loading_mAh_cm2": 3.8,
            "li_foil_thickness_um": 40.0,
            "electrode_diameter_mm": 0,
            "electrolyte_density_g_mL": -0.2,
            "evidence_quotes": [
                {
                    "field_name": "areal_loading_mAh_cm2",
                    "quote": "corresponding to an areal loading of 3.8 mAh cm-2",
                },
                {
                    "field_name": "li_foil_thickness_um",
                    "quote": "using 40 µm Li foil anode",
                },
                {
                    "field_name": "electrode_diameter_mm",
                    "quote": "Circular electrodes with a diameter of 12 mm",
                },
            ],
        }
        metrics = parse_tier2_response(
            json.dumps(payload),
            source_text=SAMPLE_QSE_MANUSCRIPT,
            document_title="QSE Null & Zero Test",
            track=TechTrack.QSE_LMB,
        )
        assert metrics.anode_free is False
        assert metrics.areal_loading_mAh_cm2 == pytest.approx(3.8)
        assert metrics.li_foil_thickness_um == pytest.approx(40.0)
        assert metrics.electrode_diameter_mm is None
        assert metrics.electrolyte_density_g_mL is None
        assert metrics.extraction_notes is not None
        assert "electrode_diameter_mm" in metrics.extraction_notes
        assert "electrolyte_density_g_mL" in metrics.extraction_notes


class TestB14Tier2AccountingAndSchemaFallback:
    def test_b14_tier2_preserves_last_llm_requests_used_and_stops_on_fatal_401_403_404(self) -> None:
        from scouting.extractor import FatalAPIError

        clock = FakeClock()

        # 1) Persistent 503 after retries -> fallback records all 3 attempts
        attempts = {"n": 0}

        def always_503(_prompt: str) -> str:
            attempts["n"] += 1
            raise RuntimeError("503 UNAVAILABLE: overloaded")

        ext_503 = Tier2FullTextExtractor(
            llm_caller=always_503,
            min_request_interval_sec=0.0,
            max_transient_retries=2,
            transient_backoff_base_sec=0.0,
            clock=clock.time,
            sleeper=clock.sleep,
        )
        ext_503.extract_from_text(SAMPLE_QSE_MANUSCRIPT, document_title="503 Test")
        assert attempts["n"] == 3
        assert ext_503.last_extraction_method == "heuristic_fallback"
        assert ext_503.last_llm_requests_used == 3

        # 2) HardQuotaError preserves last_llm_requests_used
        ext_rpd = Tier2FullTextExtractor(
            llm_caller=lambda _p: (_ for _ in ()).throw(
                RuntimeError("429 RESOURCE_EXHAUSTED: limit: 0")
            ),
            min_request_interval_sec=0.0,
            clock=clock.time,
            sleeper=clock.sleep,
        )
        with pytest.raises(HardQuotaError):
            ext_rpd.extract_from_text(SAMPLE_QSE_MANUSCRIPT, document_title="RPD Test")
        assert ext_rpd.last_llm_requests_used == 1

        # 3) Fatal 401/403/404 stops immediately with FatalAPIError (no retry, no generate_content fallback)
        for fatal_msg, code in (
            ("401 UNAUTHENTICATED: API key not valid", "401"),
            ("403 PERMISSION_DENIED: forbidden", "403"),
            ("404 NOT_FOUND: models/bad-model is not found", "404"),
        ):
            client = MagicMock()
            client.interactions.create.side_effect = RuntimeError(fatal_msg)
            ext_fatal = Tier2FullTextExtractor(
                model_name="bad-model",
                genai_client=client,
                min_request_interval_sec=0.0,
                max_transient_retries=2,
                clock=clock.time,
                sleeper=clock.sleep,
            )
            with pytest.raises(FatalAPIError, match=code):
                ext_fatal.extract_from_text(SAMPLE_QSE_MANUSCRIPT, document_title="Fatal Test")
            client.interactions.create.assert_called_once()
            client.models.generate_content.assert_not_called()
            assert ext_fatal.last_llm_requests_used == 1

    def test_b14_tier2_generate_content_schema_validates_with_real_sdk_and_empty_interactions_no_second_call(
        self,
    ) -> None:
        valid_json = json.dumps(
            {
                "document_title": "SSB Study",
                "stack_pressure_MPa": 1.5,
                "evidence_quotes": [
                    {"field_name": "stack_pressure_MPa", "quote": "stack pressure of 1.5 MPa"}
                ],
            }
        )

        # 1) Real GenerateContentConfig must accept converted TIER2_RESPONSE_SCHEMA cleanly
        legacy_client = MagicMock(spec=["models"])
        legacy_client.models = MagicMock()
        legacy_client.models.generate_content.return_value = MagicMock(text=valid_json)

        ext_legacy = Tier2FullTextExtractor(
            genai_client=legacy_client,
            min_request_interval_sec=0.0,
        )
        m = ext_legacy.extract_from_text(SAMPLE_SSB_MANUSCRIPT, document_title="SSB Study", track=TechTrack.SSB)
        assert m.stack_pressure_MPa == pytest.approx(1.5)
        config_arg = legacy_client.models.generate_content.call_args.kwargs["config"]
        schema_passed = (
            config_arg.get("response_schema")
            if isinstance(config_arg, dict)
            else getattr(config_arg, "response_schema", None)
        )
        assert schema_passed is not None
        assert schema_passed["type"] == "object"
        assert schema_passed["properties"]["electrolyte_system"]["nullable"] is True

        # 2) Silent empty interactions.create response MUST NOT invoke models.generate_content
        empty_client = MagicMock()
        empty_client.interactions.create.return_value = MagicMock(output_text="", steps=[])
        empty_client.models.generate_content.return_value = MagicMock(text=valid_json)

        ext_empty = Tier2FullTextExtractor(
            genai_client=empty_client,
            min_request_interval_sec=0.0,
        )
        ext_empty.extract_from_text(SAMPLE_SSB_MANUSCRIPT, document_title="Empty Interactions", track=TechTrack.SSB)
        empty_client.interactions.create.assert_called_once()
        empty_client.models.generate_content.assert_not_called()
        assert ext_empty.last_llm_requests_used == 1
        assert ext_empty.last_extraction_method == "heuristic_fallback"


class TestB15VerbatimGroundingSIAndSciNotation:
    def test_b15_verbatim_grounding_celsius_superscripts_sci_notation_and_si_conversions(self) -> None:
        source = (
            "[Page 1]\n"
            "Experimental Section\n"
            "The QSE exhibited an ionic conductivity of 8.5 × 10⁻⁴ S cm⁻¹ at 25 ℃ "
            "(control sample: 2.5e-4 S/cm, and thin polymer layer 10⁻⁶ S cm⁻¹).\n"
            "Cells used a 0.5 mm thick Li foil, a 0.03 mm QSE separator, 0.5 mL of electrolyte, "
            "a 1.2 cm diameter cathode disk, and a stack pressure of 500 kPa.\n"
            "High-pressure test ran at 0.02 GPa; alternative disk was 12000 µm diameter.\n"
        )
        # Quote match normalization: ℃ <-> °C and superscript digits ⁴..⁹
        assert verify_verbatim_quote("8.5 × 10-4 S cm-1 at 25 °C", source) is True
        assert verify_verbatim_quote("8.5 x 10^-4 S cm-1 at 25 °C", source) is True
        assert verify_verbatim_quote("thin polymer layer 10-6 S cm-1", source) is True

        payload = {
            "document_title": "SI & Sci Notation Study",
            "ionic_conductivity_mS_cm": 0.85,
            "operating_temp_C": 25.0,
            "li_foil_thickness_um": 500.0,
            "electrolyte_separator_thickness_um": 30.0,
            "electrolyte_volume_uL": 500.0,
            "electrode_diameter_mm": 12.0,
            "stack_pressure_MPa": 0.5,
            "evidence_quotes": [
                {
                    "field_name": "ionic_conductivity_mS_cm",
                    "quote": "ionic conductivity of 8.5 × 10-4 S cm-1 at 25 °C",
                },
                {
                    "field_name": "operating_temp_C",
                    "quote": "ionic conductivity of 8.5 × 10-4 S cm-1 at 25 °C",
                },
                {
                    "field_name": "li_foil_thickness_um",
                    "quote": "0.5 mm thick Li foil",
                },
                {
                    "field_name": "electrolyte_separator_thickness_um",
                    "quote": "0.03 mm QSE separator",
                },
                {
                    "field_name": "electrolyte_volume_uL",
                    "quote": "0.5 mL of electrolyte",
                },
                {
                    "field_name": "electrode_diameter_mm",
                    "quote": "1.2 cm diameter cathode disk",
                },
                {
                    "field_name": "stack_pressure_MPa",
                    "quote": "stack pressure of 500 kPa",
                },
            ],
        }
        metrics = parse_tier2_response(
            json.dumps(payload),
            source_text=source,
            document_title="SI & Sci Notation Study",
            strict_quote_grounding=True,
        )
        assert metrics.ionic_conductivity_mS_cm == pytest.approx(0.85)
        assert metrics.operating_temp_C == pytest.approx(25.0)
        assert metrics.li_foil_thickness_um == pytest.approx(500.0)
        assert metrics.electrolyte_separator_thickness_um == pytest.approx(30.0)
        assert metrics.electrolyte_volume_uL == pytest.approx(500.0)
        assert metrics.electrode_diameter_mm == pytest.approx(12.0)
        assert metrics.stack_pressure_MPa == pytest.approx(0.5)

        # Also verify ae-b notation, GPa->MPa, and µm->mm
        payload_2 = {
            "document_title": "SI Variant 2",
            "ionic_conductivity_mS_cm": 0.25,
            "stack_pressure_MPa": 20.0,
            "electrode_diameter_mm": 12.0,
            "evidence_quotes": [
                {"field_name": "ionic_conductivity_mS_cm", "quote": "control sample: 2.5e-4 S/cm"},
                {"field_name": "stack_pressure_MPa", "quote": "High-pressure test ran at 0.02 GPa"},
                {"field_name": "electrode_diameter_mm", "quote": "alternative disk was 12000 µm diameter"},
            ],
        }
        m2 = parse_tier2_response(
            json.dumps(payload_2),
            source_text=source,
            document_title="SI Variant 2",
            strict_quote_grounding=True,
        )
        assert m2.ionic_conductivity_mS_cm == pytest.approx(0.25)
        assert m2.stack_pressure_MPa == pytest.approx(20.0)
        assert m2.electrode_diameter_mm == pytest.approx(12.0)

    def test_b15_zero_fabrication_safety_rejects_wrong_units_and_sci_hallucinations(self) -> None:
        source = (
            "[Page 1]\n"
            "The QSE showed 8.5 × 10⁻⁴ S cm⁻¹ (or 0.85 mS cm⁻¹) and areal loading of 3.8 mAh cm⁻².\n"
            "A 12 mm diameter cathode disk (area 1.13 cm²) was paired with 40 µm Li foil and 55 µL electrolyte "
            "at 1.5 MPa stack pressure.\n"
        )
        # Every single numeric value below is a fabricated or wrong-unit number that MUST be dropped
        bad_payload = {
            "document_title": "Zero Fabrication Safety",
            "ionic_conductivity_mS_cm": 8.5,  # Hallucinated mantissa dropping 10^-4
            "areal_loading_mAh_cm2": 2.0,  # Unit exponent cm⁻² must NOT ground 2.0
            "li_foil_thickness_um": 40000.0,  # 40 µm must NOT be multiplied by 1000 even with 12 mm in quote
            "electrolyte_volume_uL": 55000.0,  # 55 µL has no mL unit
            "stack_pressure_MPa": 0.0015,  # 1.5 MPa has no kPa unit
            "electrode_diameter_mm": 11.3,  # Area 1.13 cm² must NOT convert as linear cm -> 11.3 mm
            "evidence_quotes": [
                {"field_name": "ionic_conductivity_mS_cm", "quote": "8.5 × 10⁻⁴ S cm⁻¹"},
                {"field_name": "areal_loading_mAh_cm2", "quote": "areal loading of 3.8 mAh cm⁻²"},
                {"field_name": "li_foil_thickness_um", "quote": "12 mm diameter cathode disk (area 1.13 cm²) was paired with 40 µm Li foil"},
                {"field_name": "electrolyte_volume_uL", "quote": "55 µL electrolyte"},
                {"field_name": "stack_pressure_MPa", "quote": "1.5 MPa stack pressure"},
                {"field_name": "electrode_diameter_mm", "quote": "area 1.13 cm²"},
            ],
        }
        metrics = parse_tier2_response(
            json.dumps(bad_payload),
            source_text=source,
            document_title="Zero Fabrication Safety",
            strict_quote_grounding=True,
        )
        assert metrics.ionic_conductivity_mS_cm is None
        assert metrics.areal_loading_mAh_cm2 is None
        assert metrics.li_foil_thickness_um is None
        assert metrics.electrolyte_volume_uL is None
        assert metrics.stack_pressure_MPa is None
        assert metrics.electrode_diameter_mm is None


class TestTier2InvalidApiKeyStopsImmediately:
    def test_http_400_api_key_invalid_and_empty_auth_interaction_raise_fatal_without_fallback(
        self,
    ) -> None:
        from scouting.extractor import FatalAPIError

        # 1) HTTP 400 INVALID_ARGUMENT with API_KEY_INVALID stops immediately (no retry, no fallback)
        client_400 = MagicMock()
        client_400.interactions.create.side_effect = RuntimeError(
            "400 INVALID_ARGUMENT: API key not valid. Please pass a valid API key. (API_KEY_INVALID)"
        )
        ext_400 = Tier2FullTextExtractor(
            api_key="AQ.InvalidTier2Key123456789",
            genai_client=client_400,
            min_request_interval_sec=0.0,
            max_transient_retries=2,
        )
        with pytest.raises(FatalAPIError, match="not valid"):
            ext_400.extract_from_text(SAMPLE_QSE_MANUSCRIPT, document_title="Invalid Key 400 Test")
        client_400.interactions.create.assert_called_once()
        client_400.models.generate_content.assert_not_called()

        # 2) Empty interaction with status='failed' & authentication error raises FatalAPIError
        client_empty_auth = MagicMock()
        client_empty_auth.interactions.create.return_value = MagicMock(
            output_text="",
            steps=[],
            status="failed",
            errors=[{"code": "authentication", "message": "Invalid credentials."}],
        )
        ext_empty_auth = Tier2FullTextExtractor(
            api_key="AQ.InvalidTier2Key123456789",
            genai_client=client_empty_auth,
            min_request_interval_sec=0.0,
            max_transient_retries=2,
        )
        with pytest.raises(FatalAPIError, match="not valid"):
            ext_empty_auth.extract_from_text(
                SAMPLE_QSE_MANUSCRIPT,
                document_title="Empty Auth Interaction Test",
            )
        client_empty_auth.interactions.create.assert_called_once()
        client_empty_auth.models.generate_content.assert_not_called()


