"""
Pure-Python Export Engine for Li-Scout (Tab 4 & Cross-Tab Reporting).

Adapts the self-contained stdlib OpenXML architecture from `zinc-ion-battery-map`
(zero dependency on `python-docx` or `openpyxl`, 100% MIT-compatible):
- Editable Microsoft Word Executive Scouting Briefs (`.docx` via ISO/IEC 29500 WordprocessingML)
- Multi-sheet Microsoft Excel Feasibility Workbooks (`.xlsx` via SpreadsheetML)
- Self-contained Offline Interactive Executive Briefs (`.html` with inline CSS/JS & print layout)
- Standalone Tab 2 Reality Audit comparison exports (`.xlsx` and `.csv`)

All XML outputs strip illegal XML 1.0 control characters and escape entities safely.
Verbatim PDF evidence quotes format chemical formulas, ions, and units at display/export time
while preserving protected identifiers (patent numbers, DOIs, URLs, dates) untouched.
"""

from __future__ import annotations

import csv
import html
import io
import math
import re
import unicodedata
import xml.sax.saxutils as saxutils
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from chem_format import format_chem_text
from models import (
    AssigneeCategory,
    AuditStatus,
    BenchmarkThresholdProfile,
    MetricAuditItem,
    PaperToPatentMatch,
    RealityAuditReport,
    ScoutingBriefPayload,
    TechTrack,
    ValueProvenance,
)
from patents.parser import (
    build_lens_patent_url,
    normalize_lens_patent_url,
    normalize_publication_number,
)
from scouting.reality_audit import (
    PROVENANCE_LABELS,
    STATUS_LABELS,
    summarize_audit_comparison_rows,
)


# =============================================================================
# XML / Sheet Name / Filename / CSV / East-Asian Width Helpers
# =============================================================================

_ILLEGAL_XML_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_INVALID_EXCEL_SHEET_CHARS_RE = re.compile(r"[:\\/?*\[\]]+")
_FILENAME_SLUG_RE = re.compile(r"[^A-Za-z0-9_-]+")
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_COLD_DEMO_PAREN_RE = re.compile(r"\(cold demo:\s*([^)]+)\)")


def _clean_xml_text(value: Any) -> str:
    """Convert value to str and strip characters forbidden in XML 1.0."""
    if value is None:
        return ""
    return _ILLEGAL_XML_CTRL_RE.sub("", str(value))


def _xml_escape(value: Any) -> str:
    """Strip illegal XML control chars and escape &, <, >, quotes."""
    return saxutils.escape(_clean_xml_text(value), {'"': "&quot;", "'": "&apos;"})


def _display_width(value: Any) -> int:
    """
    Compute visual display width for column sizing, weighting East-Asian
    Wide ('W') and Fullwidth ('F') characters as width 2.
    """
    text = _clean_xml_text(value)
    if not text:
        return 0
    max_line = 0
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        w = sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in line)
        if w > max_line:
            max_line = w
    return max_line


def _plural(count: int, singular: str, plural: str) -> str:
    """Format an English count with clean singular/plural grammar."""
    return f"{count} {singular if count == 1 else plural}"


def _sanitize_csv_cell(value: Any) -> Any:
    """Neutralize spreadsheet formula-injection trigger prefixes (=, +, -, @, \\t, \\r)."""
    if value is None or isinstance(value, (int, float, bool)):
        return value
    text = str(value)
    if text and (text[0] in _CSV_FORMULA_PREFIXES or text.lstrip(" ")[:1] in _CSV_FORMULA_PREFIXES):
        return f"'{text}"
    return text


def _sanitize_excel_sheet_name(raw_name: str, used_names: set[str]) -> str:
    """
    Sanitize an Excel worksheet tab name:
    - Strip forbidden chars (: \\ / ? * [ ])
    - Strip leading/trailing apostrophes
    - Enforce Excel's 31-character maximum and case-insensitive uniqueness
    """
    cleaned = _INVALID_EXCEL_SHEET_CHARS_RE.sub("_", _clean_xml_text(raw_name)).strip().strip("'")
    if not cleaned:
        cleaned = "Sheet"
    base = cleaned[:31]
    candidate = base
    suffix_idx = 2
    while candidate.lower() in used_names:
        suffix = f"_{suffix_idx}"
        candidate = f"{base[: 31 - len(suffix)]}{suffix}"
        suffix_idx += 1
    used_names.add(candidate.lower())
    return candidate


def _slugify_filename(text: str, default: str = "li_scout_brief") -> str:
    slug = _FILENAME_SLUG_RE.sub("_", (text or "").strip()).strip("_").lower()
    return (slug[:48] or default)


def _col_index_to_letter(col_idx: int) -> str:
    temp = col_idx
    col_letter = ""
    while temp > 0:
        temp, rem = divmod(temp - 1, 26)
        col_letter = chr(65 + rem) + col_letter
    return col_letter


def _truncate_text(text: str, max_len: int = 88) -> str:
    clean = (text or "").strip()
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 1].rstrip() + "…"


# =============================================================================
# Pure-Python OpenXML Primitives (.xlsx and .docx)
# =============================================================================


def make_multi_sheet_xlsx(sheets_dict: Dict[str, List[List[Any]]]) -> bytes:
    """
    Generate a valid Microsoft Excel `.xlsx` workbook containing multiple worksheets
    using pure Python standard library (`zipfile` + OpenXML SpreadsheetML).
    East-Asian wide/fullwidth characters are weighted as width 2 for column sizing.
    """
    if not sheets_dict:
        sheets_dict = {"Overview": [["Notice"], ["No data available."]]}

    used_names: set[str] = set()
    normalized_sheets: List[Tuple[str, List[List[Any]]]] = [
        (_sanitize_excel_sheet_name(name, used_names), rows)
        for name, rows in sheets_dict.items()
    ]

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        # [Content_Types].xml
        ct = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n',
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n',
            '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n',
            '  <Default Extension="xml" ContentType="application/xml"/>\n',
            '  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>\n',
            '  <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>\n',
        ]
        for idx in range(1, len(normalized_sheets) + 1):
            ct.append(
                f'  <Override PartName="/xl/worksheets/sheet{idx}.xml" '
                f'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>\n'
            )
        ct.append("</Types>")
        z.writestr("[Content_Types].xml", "".join(ct))

        # _rels/.rels
        rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
            '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>\n'
            "</Relationships>"
        )
        z.writestr("_rels/.rels", rels)

        # xl/_rels/workbook.xml.rels
        wb_rels = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n',
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n',
        ]
        for idx in range(1, len(normalized_sheets) + 1):
            wb_rels.append(
                f'  <Relationship Id="rId{idx}" '
                f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                f'Target="worksheets/sheet{idx}.xml"/>\n'
            )
        styles_rid = len(normalized_sheets) + 1
        wb_rels.append(
            f'  <Relationship Id="rId{styles_rid}" '
            f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
            f'Target="styles.xml"/>\n'
        )
        wb_rels.append("</Relationships>")
        z.writestr("xl/_rels/workbook.xml.rels", "".join(wb_rels))

        # xl/styles.xml (style 0 = body, style 1 = bold navy header with white text)
        styles = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">\n'
            '  <fonts count="2">\n'
            '    <font><sz val="11"/><name val="Calibri"/></font>\n'
            '    <font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>\n'
            "  </fonts>\n"
            '  <fills count="3">\n'
            '    <fill><patternFill patternType="none"/></fill>\n'
            '    <fill><patternFill patternType="gray125"/></fill>\n'
            '    <fill><patternFill patternType="solid"><fgColor rgb="FF1E3A5F"/><bgColor indexed="64"/></patternFill></fill>\n'
            "  </fills>\n"
            '  <borders count="2">\n'
            "    <border><left/><right/><top/><bottom/><diagonal/></border>\n"
            '    <border><left style="thin"><color rgb="FFD9E2EC"/></left>'
            '<right style="thin"><color rgb="FFD9E2EC"/></right>'
            '<top style="thin"><color rgb="FFD9E2EC"/></top>'
            '<bottom style="thin"><color rgb="FFD9E2EC"/></bottom><diagonal/></border>\n'
            "  </borders>\n"
            '  <cellStyleXfs count="1">\n'
            '    <xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>\n'
            "  </cellStyleXfs>\n"
            '  <cellXfs count="2">\n'
            '    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1">'
            '<alignment vertical="top" wrapText="1"/></xf>\n'
            '    <xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
            '<alignment vertical="center" wrapText="1"/></xf>\n'
            "  </cellXfs>\n"
            '  <cellStyles count="1">\n'
            '    <cellStyle name="Normal" xfId="0" builtinId="0"/>\n'
            "  </cellStyles>\n"
            '  <dxfs count="0"/>\n'
            "</styleSheet>"
        )
        z.writestr("xl/styles.xml", styles)

        # xl/workbook.xml
        wb = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n',
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">\n',
            "  <sheets>\n",
        ]
        for idx, (sname, _) in enumerate(normalized_sheets, 1):
            wb.append(f'    <sheet name="{_xml_escape(sname)}" sheetId="{idx}" r:id="rId{idx}"/>\n')
        wb.append("  </sheets>\n</workbook>")
        z.writestr("xl/workbook.xml", "".join(wb))

        # Worksheets
        for idx, (_, rows) in enumerate(normalized_sheets, 1):
            max_cols = max((len(r) for r in rows), default=1)
            col_widths: List[float] = [14.0] * max_cols
            for row in rows:
                for c_i, val in enumerate(row):
                    disp_w = _display_width(val)
                    col_widths[c_i] = min(60.0, max(col_widths[c_i], min(disp_w + 4, 56)))

            sheet_xml = [
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n',
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">\n',
                "  <cols>\n",
            ]
            for c_i, width in enumerate(col_widths, 1):
                sheet_xml.append(f'    <col min="{c_i}" max="{c_i}" width="{width:.1f}" customWidth="1"/>\n')
            sheet_xml.append("  </cols>\n  <sheetData>\n")

            for r_idx, row in enumerate(rows, 1):
                sheet_xml.append(f'    <row r="{r_idx}">\n')
                style_attr = ' s="1"' if r_idx == 1 else ' s="0"'
                for c_idx, val in enumerate(row, 1):
                    cell_ref = f"{_col_index_to_letter(c_idx)}{r_idx}"
                    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
                        sheet_xml.append(f'      <c r="{cell_ref}"{style_attr}><v>{val}</v></c>\n')
                    else:
                        if isinstance(val, float) and not math.isfinite(val):
                            text_val = "N/A"
                        elif isinstance(val, bool):
                            text_val = "Yes" if val else "No"
                        else:
                            text_val = _clean_xml_text(val)
                        escaped = _xml_escape(text_val)
                        sheet_xml.append(
                            f'      <c r="{cell_ref}"{style_attr} t="inlineStr">'
                            f'<is><t xml:space="preserve">{escaped}</t></is></c>\n'
                        )
                sheet_xml.append("    </row>\n")

            sheet_xml.append("  </sheetData>\n</worksheet>")
            z.writestr(f"xl/worksheets/sheet{idx}.xml", "".join(sheet_xml))

    return buffer.getvalue()


_DOCX_FONT_XML = '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Microsoft YaHei"/>'
_DOCX_FONT_XML_HK = '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Microsoft JhengHei"/>'
_DOCX_PAGE_W_DXA = 12240  # US Letter 8.5 in
_DOCX_PAGE_H_DXA = 15840  # US Letter 11.0 in
_DOCX_MARGIN_DXA = 936    # 0.65 in balanced compact executive margins
_DOCX_CONTENT_W_DXA = _DOCX_PAGE_W_DXA - (2 * _DOCX_MARGIN_DXA)  # 10368 dxa (7.2 in)


def _docx_font_xml(lang: str = "en") -> str:
    """Select East-Asian font (`Microsoft JhengHei` for `zh-HK`, `Microsoft YaHei` otherwise)."""
    return _DOCX_FONT_XML_HK if _norm_lang(lang) == "zh-HK" else _DOCX_FONT_XML


def _docx_run_xml(text: Any, rpr_xml: str) -> str:
    """Emit a WordprocessingML <w:r> converting embedded newlines into <w:br/>."""
    cleaned = _clean_xml_text(text).replace("\r\n", "\n").replace("\r", "\n")
    parts = cleaned.split("\n")
    inner = "<w:br/>".join(f'<w:t xml:space="preserve">{_xml_escape(part)}</w:t>' for part in parts)
    return f"<w:r><w:rPr>{rpr_xml}</w:rPr>{inner}</w:r>"


def _compute_docx_col_widths(
    rows: Sequence[Sequence[Any]],
    total_width_dxa: int = _DOCX_CONTENT_W_DXA,
) -> List[int]:
    """
    Compute proportional `<w:tblGrid>` column widths (in twips/dxa) summing exactly
    to `total_width_dxa`, weighted with East-Asian display widths.
    """
    num_cols = max((len(r) for r in rows), default=0)
    if num_cols <= 0:
        return []
    if num_cols == 1:
        return [total_width_dxa]

    col_scores: List[float] = []
    for c_i in range(num_cols):
        header_w = _display_width(rows[0][c_i]) if c_i < len(rows[0]) else 4
        body_ws = [_display_width(r[c_i]) for r in rows[1:] if c_i < len(r)]
        if body_ws:
            # Blend median/p85-like weight with header width so long quotes get generous width
            # without collapsing compact numeric/status columns.
            sorted_ws = sorted(min(w, 90) for w in body_ws)
            rep_body_w = sorted_ws[min(len(sorted_ws) - 1, int(len(sorted_ws) * 0.75))]
            eff_w = max(min(header_w, 28), rep_body_w)
        else:
            eff_w = min(header_w, 40)
        col_scores.append(max(eff_w, 4) ** 0.72)

    min_col_w = min(680, total_width_dxa // num_cols)
    score_sum = sum(col_scores) or 1.0
    widths = [max(min_col_w, int(round(total_width_dxa * (s / score_sum)))) for s in col_scores]

    # Adjust rounding/floor deltas so sum(widths) == total_width_dxa exactly
    diff = total_width_dxa - sum(widths)
    if diff != 0:
        # Sort column indices descending by width so wide columns absorb delta cleanly
        order = sorted(range(num_cols), key=lambda i: widths[i], reverse=True)
        if diff > 0:
            widths[order[0]] += diff
        else:
            remaining = -diff
            for idx in order:
                reducible = max(0, widths[idx] - min_col_w)
                take = min(reducible, remaining)
                widths[idx] -= take
                remaining -= take
                if remaining == 0:
                    break
            if remaining > 0:
                widths[order[0]] = max(240, widths[order[0]] - remaining)
    return widths


def make_docx(
    title: str,
    sections: List[Tuple[str, Any]],
    *,
    subtitle: Optional[str] = None,
    metadata_line: Optional[str] = None,
    lang: str = "en",
) -> bytes:
    """
    Generate a valid ISO/IEC 29500 Microsoft Word `.docx` document using pure Python stdlib.

    Includes `<w:tblGrid>` explicit column widths, `<w:tblHeader/>` repeating headers,
    `<w:cantSplit/>` on table rows, `<w:keepNext/>` on headings, `<w:sectPr>` page setup,
    and `<w:br/>` for embedded newlines.

    Supported `sections` tuples:
      - `('heading', text)`
      - `('subheading', text)` or `('heading2', text)`
      - `('paragraph', text)`
      - `('bullet', text)`
      - `('callout', text)`
      - `('table', list_of_rows)` where `list_of_rows` is `List[List[Any]]`
    """
    font_xml = _docx_font_xml(lang)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        content_types = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
            '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
            '  <Default Extension="xml" ContentType="application/xml"/>\n'
            '  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>\n'
            "</Types>"
        )
        z.writestr("[Content_Types].xml", content_types)

        rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
            '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>\n'
            "</Relationships>"
        )
        z.writestr("_rels/.rels", rels)

        doc_xml = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n',
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">\n',
            "<w:body>\n",
        ]

        # Title block
        title_rpr = f'{font_xml}<w:b/><w:sz w:val="30"/><w:color w:val="0F172A"/>'
        doc_xml.append(
            "<w:p><w:pPr><w:keepNext/>"
            '<w:pBdr><w:bottom w:val="single" w:sz="12" w:space="4" w:color="1E3A5F"/></w:pBdr>'
            '<w:spacing w:before="40" w:after="60"/><w:jc w:val="left"/></w:pPr>'
            f"{_docx_run_xml(title, title_rpr)}</w:p>\n"
        )
        if subtitle:
            sub_rpr = f'{font_xml}<w:i/><w:sz w:val="20"/><w:color w:val="334155"/>'
            doc_xml.append(
                '<w:p><w:pPr><w:keepNext/><w:spacing w:before="20" w:after="20"/></w:pPr>'
                f"{_docx_run_xml(subtitle, sub_rpr)}</w:p>\n"
            )
        if metadata_line:
            meta_rpr = f'{font_xml}<w:sz w:val="17"/><w:color w:val="64748B"/>'
            doc_xml.append(
                '<w:p><w:pPr><w:spacing w:before="10" w:after="100"/></w:pPr>'
                f"{_docx_run_xml(metadata_line, meta_rpr)}</w:p>\n"
            )

        for sec_type, sec_val in sections:
            if sec_type == "heading":
                h_rpr = f'{font_xml}<w:b/><w:sz w:val="23"/><w:color w:val="1E3A5F"/>'
                doc_xml.append(
                    "<w:p><w:pPr><w:keepNext/>"
                    '<w:pBdr><w:bottom w:val="single" w:sz="4" w:space="2" w:color="CBD5E1"/></w:pBdr>'
                    '<w:spacing w:before="140" w:after="60"/></w:pPr>'
                    f"{_docx_run_xml(sec_val, h_rpr)}</w:p>\n"
                )
            elif sec_type in ("subheading", "heading2"):
                sh_rpr = f'{font_xml}<w:b/><w:sz w:val="19"/><w:color w:val="1E40AF"/>'
                doc_xml.append(
                    '<w:p><w:pPr><w:keepNext/><w:spacing w:before="90" w:after="40"/></w:pPr>'
                    f"{_docx_run_xml(sec_val, sh_rpr)}</w:p>\n"
                )
            elif sec_type == "paragraph":
                p_rpr = f'{font_xml}<w:sz w:val="18"/><w:color w:val="1E293B"/>'
                doc_xml.append(
                    '<w:p><w:pPr><w:spacing w:before="20" w:after="60"/></w:pPr>'
                    f"{_docx_run_xml(sec_val, p_rpr)}</w:p>\n"
                )
            elif sec_type == "callout":
                c_rpr = f'{font_xml}<w:b/><w:sz w:val="19"/><w:color w:val="1E3A8A"/>'
                doc_xml.append(
                    "<w:p><w:pPr>"
                    '<w:pBdr><w:left w:val="single" w:sz="18" w:space="8" w:color="1D4ED8"/></w:pBdr>'
                    '<w:shd w:val="clear" w:color="auto" w:fill="EFF6FF"/>'
                    '<w:spacing w:before="40" w:after="80"/>'
                    '<w:ind w:left="120" w:right="120"/></w:pPr>'
                    f"{_docx_run_xml(sec_val, c_rpr)}</w:p>\n"
                )
            elif sec_type == "bullet":
                b_mark_rpr = f'{font_xml}<w:b/><w:sz w:val="18"/><w:color w:val="1E3A5F"/>'
                b_txt_rpr = f'{font_xml}<w:sz w:val="18"/><w:color w:val="1E293B"/>'
                doc_xml.append(
                    '<w:p><w:pPr><w:spacing w:before="15" w:after="35"/><w:ind w:left="300" w:hanging="150"/></w:pPr>'
                    f'<w:r><w:rPr>{b_mark_rpr}</w:rPr><w:t xml:space="preserve">• </w:t></w:r>'
                    f"{_docx_run_xml(sec_val, b_txt_rpr)}</w:p>\n"
                )
            elif sec_type == "table":
                rows = sec_val or []
                if not rows:
                    continue
                col_widths = _compute_docx_col_widths(rows, _DOCX_CONTENT_W_DXA)
                num_cols = len(col_widths)
                if num_cols == 0:
                    continue
                grid_xml = "".join(f'<w:gridCol w:w="{w}"/>' for w in col_widths)
                doc_xml.append(
                    "<w:tbl><w:tblPr>"
                    f'<w:tblW w:w="{_DOCX_CONTENT_W_DXA}" w:type="dxa"/>'
                    "<w:tblBorders>"
                    '<w:top w:val="single" w:sz="6" w:space="0" w:color="1E3A5F"/>'
                    '<w:bottom w:val="single" w:sz="6" w:space="0" w:color="1E3A5F"/>'
                    '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
                    '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/>'
                    "</w:tblBorders>"
                    '<w:tblLayout w:type="fixed"/>'
                    "</w:tblPr>\n"
                    f"<w:tblGrid>{grid_xml}</w:tblGrid>\n"
                )
                for r_i, row in enumerate(rows):
                    is_h = r_i == 0
                    tr_pr = (
                        "<w:trPr><w:cantSplit/><w:tblHeader/></w:trPr>"
                        if is_h
                        else "<w:trPr><w:cantSplit/></w:trPr>"
                    )
                    doc_xml.append(f"<w:tr>{tr_pr}\n")
                    padded_row = list(row) + [""] * max(0, num_cols - len(row))
                    for c_i, cell in enumerate(padded_row[:num_cols]):
                        col_w = col_widths[c_i]
                        if is_h:
                            bg_xml = '<w:shd w:val="clear" w:color="auto" w:fill="1E3A5F"/>'
                            rpr_xml = f'{font_xml}<w:b/><w:sz w:val="16"/><w:color w:val="FFFFFF"/>'
                        else:
                            bg_xml = (
                                '<w:shd w:val="clear" w:color="auto" w:fill="F8FAFC"/>'
                                if r_i % 2 == 0
                                else ""
                            )
                            rpr_xml = f'{font_xml}<w:sz w:val="16"/><w:color w:val="0F172A"/>'
                        doc_xml.append(
                            f'<w:tc><w:tcPr><w:tcW w:w="{col_w}" w:type="dxa"/>{bg_xml}'
                            '<w:tcMar><w:top w:w="40" w:type="dxa"/><w:bottom w:w="40" w:type="dxa"/>'
                            '<w:left w:w="70" w:type="dxa"/><w:right w:w="70" w:type="dxa"/></w:tcMar></w:tcPr>'
                            '<w:p><w:pPr><w:spacing w:before="0" w:after="0"/></w:pPr>'
                            f"{_docx_run_xml(cell, rpr_xml)}</w:p>"
                            "</w:tc>\n"
                        )
                    doc_xml.append("</w:tr>\n")
                doc_xml.append("</w:tbl>\n")

        doc_xml.append(
            "<w:sectPr>"
            f'<w:pgSz w:w="{_DOCX_PAGE_W_DXA}" w:h="{_DOCX_PAGE_H_DXA}"/>'
            f'<w:pgMar w:top="{_DOCX_MARGIN_DXA}" w:right="{_DOCX_MARGIN_DXA}" '
            f'w:bottom="{_DOCX_MARGIN_DXA}" w:left="{_DOCX_MARGIN_DXA}" '
            'w:header="540" w:footer="540" w:gutter="0"/>'
            "</w:sectPr>\n"
        )
        doc_xml.append("</w:body></w:document>")
        z.writestr("word/document.xml", "".join(doc_xml))

    return buffer.getvalue()


# =============================================================================
# Complete Trilingual Labels & Canonical Glossary Helpers (EN / ZH / ZH-HK)
# =============================================================================

_BRIEF_LABELS: Dict[str, Dict[str, str]] = {
    "en": {
        "subtitle": "Li-Ion Frontier Tech Scouting & Practical-Cell Feasibility Platform",
        "sec_exec": "1. Executive Summary & Decision Dashboard",
        "sec_lit": "2. Frontier Literature & Global Lab Radar (Tab 1)",
        "sec_audit": "3. Full-Text Practical Reality Audit (Tab 2)",
        "sec_patents": "4. Patent Landscape, White-Space & Claim 1 Review (Tab 3)",
        "sec_scenarios": "5. Industrial Application Scenario Fit Matrix (Tab 4)",
        "sec_roadmap": "6. 3-Stage Coin-to-Pouch Go/No-Go Validation Roadmap (Tab 4)",
        "decision_prefix": "Overall Recommendation",
        "pending_roadmap_rec": "Pending Roadmap Review",
        "no_papers": "No shortlisted literature entries included in this brief.",
        "no_audits": "No full-text practical reality audits included in this brief.",
        "no_patents": "No patent landscape dataset included in this brief.",
        "no_scenarios": "No application scenario matches calculated yet.",
        "no_roadmap": "No staged validation gates generated yet.",
        "print_btn": "Print / Save as PDF",
        "all_stages": "All Stages",
        "stage_prefix": "Stage",
        "all_statuses": "All Statuses",
        "quotes_toggle": "Show Verbatim Evidence Quotes",
        # Hero metadata & navigation
        "meta_topic": "Topic",
        "meta_track": "Track",
        "meta_generated": "Generated",
        "nav_exec": "Summary",
        "nav_lit": "Literature",
        "nav_audit": "Reality Audit",
        "nav_patents": "Patents",
        "nav_scenarios": "Scenarios",
        "nav_roadmap": "Validation Gates",
        # HTML KPI cards
        "kpi_papers": "Shortlisted Papers",
        "kpi_readiness": "Mean Practical Readiness",
        "kpi_gaps_omits": "Lab-Gaps / Omissions",
        "kpi_families": "Unique Patent Families",
        "kpi_top_scenario": "Top Scenario Match",
        # Short status labels
        "status_short_practical": "Practical",
        "status_short_borderline": "Borderline",
        "status_short_omitted": "Omitted",
        "status_short_lab_gap": "Lab-Gap",
        "audit_filter_aria": "Audit Status Filter",
        "stage_filter_aria": "Validation Stage Filter",
        # Subheadings & inline labels
        "readiness_label": "Readiness",
        "target_label": "Target",
        "formula_label": "Formula",
        "quote_label": "Quote",
        "all_benchmarks_met": "All audited benchmarks met",
        "abstract_triaged": "Abstract screened",
        "leading_labs": "Leading Research Labs",
        "countries": "Countries",
        "pending_pdf": "Pending full-text PDF upload",
        "crossovers_heading": "Paper-to-Patent PI / Institution Crossovers",
        "claim1_heading": "Independent Claim 1 Breakdown & IP Risk Review",
        "claim1_html_heading": "Independent Claim 1 Breakdown & IP Review",
        "heatmap_heading_prefix": "Assignee",
        "heatmap_heading_suffix": "CPC Sub-Technology White-Space Matrix",
        "heatmap_corner": "Assignee \\ CPC",
        "risk_label": "Risk",
        "bounds_label": "Bounds",
        "ranges_label": "Numerical Ranges",
        "whitespace_label": "White-Space",
        "design_around_label": "Design-Around",
        "unverified_label": "Unverified Claims",
        "unverified_short": "Unverified",
        "see_raw_claim1": "See raw Claim 1 text",
        "review_pending": "Review pending",
        "none_label": "None",
        "na_label": "N/A",
        "unknown_label": "Unknown",
        "strengths_label": "Strengths",
        "blockers_label": "Blockers",
        "next_action_label": "Next Action",
        "baseline_gate": "Baseline gate",
        "baseline_short": "Baseline",
        # Table headers (.docx & .html)
        "th_kpi_dim": "KPI Dimension",
        "th_summary_val": "Summary Value",
        "th_signal": "Signal / Interpretation",
        "th_year": "Year",
        "th_paper_title": "Paper Title",
        "th_paper_venue": "Paper & Venue",
        "th_pi_inst_full": "Last-Author PI / Institution",
        "th_pi_inst": "PI / Institution",
        "th_venue": "Venue",
        "th_tech_claim": "Tech Class & Headline Claim",
        "th_tech_class": "Tech Class",
        "th_headline_claim": "Headline Claim",
        "th_rel": "Rel.",
        "th_ref": "Ref",
        "th_manuscript": "Audited Manuscript",
        "th_readiness": "Readiness",
        "th_flags": "Flagged Gaps / Omissions",
        "th_metric": "Metric",
        "th_value": "Value",
        "th_status": "Status",
        "th_provenance": "Provenance",
        "th_evidence_compact_docx": "Formula / Verbatim Evidence",
        "th_evidence_html": "Benchmark, Formula & Evidence",
        "compact_evidence_heading": "Key Audited Metrics, Derived Calculations & Verbatim Evidence",
        "th_rep_pub_full": "Representative Pub #",
        "th_rep_pub": "Rep. Pub #",
        "th_assignee_full": "Normalized Assignee",
        "th_assignee": "Assignee",
        "th_category": "Category",
        "th_family_size": "Family Size",
        "th_cpc_full": "CPC Subclasses",
        "th_cpc": "CPC",
        "th_title": "Title",
        "th_claim_pat": "Patent # / Assignee",
        "th_claim_bounds": "Claimed Bounds & Ranges",
        "th_claim_notes": "White-Space / Design-Around & Unverified Claims",
        "th_scenario": "Application Scenario",
        "th_fit_score": "Fit Score",
        "th_fit_level": "Fit Level",
        "th_strengths": "Key Strengths",
        "th_blockers": "Key Blockers",
        "th_next_action": "Recommended Next Action",
        "th_gate": "Gate",
        "th_stage": "Stage",
        "th_objective": "Test Objective",
        "th_target_metric": "Target Metric",
        "th_go": "Go Criterion",
        "th_nogo": "No-Go Trigger",
        "th_linked_docx": "Linked Gap / IP Flag",
        "th_linked_html": "Linked Tab 2/3 Gap",
        "th_weeks": "Weeks",
        "th_wks": "Wks",
        # KPI dimension row labels (.docx)
        "dim_track": "Technology Track",
        "dim_lit": "Shortlisted Literature (Tab 1)",
        "dim_lit_sig": "Abstract-screened frontier papers",
        "dim_audit": "Full-Text Reality Audits (Tab 2)",
        "dim_patents": "Patent Intelligence (Tab 3)",
        "dim_scenario": "Top Application Scenario (Tab 4)",
    },
    "zh": {
        "subtitle": "锂离子前沿技术探索与实用化电芯可行性平台",
        "sec_exec": "1. 执行摘要与决策看板",
        "sec_lit": "2. 前沿文献与全球实验室雷达（标签页 1）",
        "sec_audit": "3. 全文实用化条件审计（标签页 2）",
        "sec_patents": "4. 专利全景、技术空白区与权利要求 1 审查（标签页 3）",
        "sec_scenarios": "5. 产业应用场景适配矩阵（标签页 4）",
        "sec_roadmap": "6. 三阶段扣式到软包 Go/No-Go 验证路线图（标签页 4）",
        "decision_prefix": "总体建议",
        "pending_roadmap_rec": "待路线图评审",
        "no_papers": "本简报未包含任何入围文献条目。",
        "no_audits": "本简报未包含任何全文实用化条件审计。",
        "no_patents": "本简报未包含任何专利全景数据集。",
        "no_scenarios": "尚未计算任何应用场景匹配结果。",
        "no_roadmap": "尚未生成任何分阶段验证关卡。",
        "print_btn": "打印 / 另存为 PDF",
        "all_stages": "全部阶段",
        "stage_prefix": "阶段",
        "all_statuses": "全部状态",
        "quotes_toggle": "显示原文证据引文",
        # Hero metadata & navigation
        "meta_topic": "主题",
        "meta_track": "技术路线",
        "meta_generated": "生成时间",
        "nav_exec": "摘要",
        "nav_lit": "文献",
        "nav_audit": "实用化审计",
        "nav_patents": "专利",
        "nav_scenarios": "应用场景",
        "nav_roadmap": "验证关卡",
        # HTML KPI cards
        "kpi_papers": "入围论文数",
        "kpi_readiness": "平均实用化就绪度",
        "kpi_gaps_omits": "产业差距 / 未报道",
        "kpi_families": "独立专利同族数",
        "kpi_top_scenario": "最佳场景匹配",
        # Short status labels
        "status_short_practical": "达标",
        "status_short_borderline": "临界",
        "status_short_omitted": "未报道",
        "status_short_lab_gap": "产业差距",
        "audit_filter_aria": "审计状态筛选",
        "stage_filter_aria": "验证阶段筛选",
        # Subheadings & inline labels
        "readiness_label": "就绪度",
        "target_label": "目标",
        "formula_label": "公式",
        "quote_label": "引文",
        "all_benchmarks_met": "所有审计基准均已达标",
        "abstract_triaged": "仅经摘要筛选",
        "leading_labs": "领先研究实验室",
        "countries": "国家/地区",
        "pending_pdf": "待上传全文 PDF",
        "crossovers_heading": "论文与专利关联（PI / 机构）",
        "claim1_heading": "独立权利要求 1 拆解与知识产权风险评估",
        "claim1_html_heading": "独立权利要求 1 拆解与知识产权审查",
        "heatmap_heading_prefix": "专利权人",
        "heatmap_heading_suffix": "CPC 子技术空白区矩阵",
        "heatmap_corner": "专利权人 \\ CPC",
        "risk_label": "风险",
        "bounds_label": "边界",
        "ranges_label": "数值范围",
        "whitespace_label": "技术空白区",
        "design_around_label": "规避设计",
        "unverified_label": "未验证主张",
        "unverified_short": "未验证",
        "see_raw_claim1": "查看权利要求 1 原文",
        "review_pending": "待审查",
        "none_label": "无",
        "na_label": "不适用",
        "unknown_label": "未知",
        "strengths_label": "优势",
        "blockers_label": "障碍",
        "next_action_label": "下一步行动",
        "baseline_gate": "基准关卡",
        "baseline_short": "基准",
        # Table headers (.docx & .html)
        "th_kpi_dim": "KPI 维度",
        "th_summary_val": "汇总值",
        "th_signal": "信号 / 解读",
        "th_year": "年份",
        "th_paper_title": "论文标题",
        "th_paper_venue": "论文与期刊",
        "th_pi_inst_full": "末位作者 PI / 机构",
        "th_pi_inst": "PI / 机构",
        "th_venue": "期刊/会议",
        "th_tech_claim": "技术类别与核心主张",
        "th_tech_class": "技术类别",
        "th_headline_claim": "核心主张",
        "th_rel": "相关度",
        "th_ref": "编号",
        "th_manuscript": "已审计稿件",
        "th_readiness": "就绪度",
        "th_flags": "标记差距 / 未报道",
        "th_metric": "指标",
        "th_value": "数值",
        "th_status": "状态",
        "th_provenance": "数据来源",
        "th_evidence_compact_docx": "公式 / 原文证据",
        "th_evidence_html": "基准、公式与证据",
        "compact_evidence_heading": "关键审计指标、反算结果与原文证据",
        "th_rep_pub_full": "代表性公开号",
        "th_rep_pub": "代表公开号",
        "th_assignee_full": "规范化专利权人",
        "th_assignee": "专利权人",
        "th_category": "类别",
        "th_family_size": "同族成员数",
        "th_cpc_full": "CPC 小类",
        "th_cpc": "CPC",
        "th_title": "标题",
        "th_claim_pat": "专利号 / 专利权人",
        "th_claim_bounds": "权利要求边界与范围",
        "th_claim_notes": "技术空白区 / 规避设计与未验证主张",
        "th_scenario": "产业应用场景",
        "th_fit_score": "适配度评分",
        "th_fit_level": "适配评级",
        "th_strengths": "主要优势",
        "th_blockers": "主要障碍",
        "th_next_action": "建议下一步行动",
        "th_gate": "关卡",
        "th_stage": "阶段",
        "th_objective": "测试目标",
        "th_target_metric": "目标指标",
        "th_go": "Go 判定标准",
        "th_nogo": "No-Go 触发条件",
        "th_linked_docx": "关联差距 / 知识产权标记",
        "th_linked_html": "关联标签页 2/3 差距",
        "th_weeks": "周数",
        "th_wks": "周",
        # KPI dimension row labels (.docx)
        "dim_track": "技术路线",
        "dim_lit": "入围文献（标签页 1）",
        "dim_lit_sig": "经摘要筛选的前沿论文",
        "dim_audit": "全文实用化条件审计（标签页 2）",
        "dim_patents": "专利情报（标签页 3）",
        "dim_scenario": "首选产业应用场景（标签页 4）",
    },
    "zh-HK": {
        "subtitle": "鋰離子前沿技術探索與實用化電芯可行性平台",
        "sec_exec": "1. 執行摘要與決策儀表板",
        "sec_lit": "2. 前沿文獻與全球實驗室雷達（分頁 1）",
        "sec_audit": "3. 全文實用化條件審計（分頁 2）",
        "sec_patents": "4. 專利全景、技術空白區與權利要求 1 審查（分頁 3）",
        "sec_scenarios": "5. 產業應用場景適配矩陣（分頁 4）",
        "sec_roadmap": "6. 三階段鈕扣到軟包 Go/No-Go 驗證路線圖（分頁 4）",
        "decision_prefix": "總體建議",
        "pending_roadmap_rec": "待路線圖評審",
        "no_papers": "本簡報未包含任何入圍文獻條目。",
        "no_audits": "本簡報未包含任何全文實用化條件審計。",
        "no_patents": "本簡報未包含任何專利全景數據集。",
        "no_scenarios": "尚未計算任何應用場景匹配結果。",
        "no_roadmap": "尚未生成任何分階段驗證關卡。",
        "print_btn": "列印 / 另存為 PDF",
        "all_stages": "全部階段",
        "stage_prefix": "階段",
        "all_statuses": "全部狀態",
        "quotes_toggle": "顯示原文證據引文",
        # Hero metadata & navigation
        "meta_topic": "主題",
        "meta_track": "技術路線",
        "meta_generated": "生成時間",
        "nav_exec": "摘要",
        "nav_lit": "文獻",
        "nav_audit": "實用化審計",
        "nav_patents": "專利",
        "nav_scenarios": "應用場景",
        "nav_roadmap": "驗證關卡",
        # HTML KPI cards
        "kpi_papers": "入圍論文數",
        "kpi_readiness": "平均實用化就緒度",
        "kpi_gaps_omits": "產業差距 / 未報道",
        "kpi_families": "獨立專利同族數",
        "kpi_top_scenario": "最佳場景匹配",
        # Short status labels
        "status_short_practical": "達標",
        "status_short_borderline": "臨界",
        "status_short_omitted": "未報道",
        "status_short_lab_gap": "產業差距",
        "audit_filter_aria": "審計狀態篩選",
        "stage_filter_aria": "驗證階段篩選",
        # Subheadings & inline labels
        "readiness_label": "就緒度",
        "target_label": "目標",
        "formula_label": "公式",
        "quote_label": "引文",
        "all_benchmarks_met": "所有審計基準均已達標",
        "abstract_triaged": "僅經摘要篩選",
        "leading_labs": "領先研究實驗室",
        "countries": "國家/地區",
        "pending_pdf": "待上載全文 PDF",
        "crossovers_heading": "論文與專利關聯（PI / 機構）",
        "claim1_heading": "獨立權利要求 1 拆解與知識產權風險評估",
        "claim1_html_heading": "獨立權利要求 1 拆解與知識產權審查",
        "heatmap_heading_prefix": "專利權人",
        "heatmap_heading_suffix": "CPC 子技術空白區矩陣",
        "heatmap_corner": "專利權人 \\ CPC",
        "risk_label": "風險",
        "bounds_label": "邊界",
        "ranges_label": "數值範圍",
        "whitespace_label": "技術空白區",
        "design_around_label": "迴避設計",
        "unverified_label": "未驗證主張",
        "unverified_short": "未驗證",
        "see_raw_claim1": "查看權利要求 1 原文",
        "review_pending": "待審查",
        "none_label": "無",
        "na_label": "不適用",
        "unknown_label": "未知",
        "strengths_label": "優勢",
        "blockers_label": "障礙",
        "next_action_label": "下一步行動",
        "baseline_gate": "基準關卡",
        "baseline_short": "基準",
        # Table headers (.docx & .html)
        "th_kpi_dim": "KPI 維度",
        "th_summary_val": "彙總值",
        "th_signal": "訊號 / 解讀",
        "th_year": "年份",
        "th_paper_title": "論文標題",
        "th_paper_venue": "論文與期刊",
        "th_pi_inst_full": "末位作者 PI / 機構",
        "th_pi_inst": "PI / 機構",
        "th_venue": "期刊/會議",
        "th_tech_claim": "技術類別與核心主張",
        "th_tech_class": "技術類別",
        "th_headline_claim": "核心主張",
        "th_rel": "相關度",
        "th_ref": "編號",
        "th_manuscript": "已審計稿件",
        "th_readiness": "就緒度",
        "th_flags": "標記差距 / 未報道",
        "th_metric": "指標",
        "th_value": "數值",
        "th_status": "狀態",
        "th_provenance": "數據來源",
        "th_evidence_compact_docx": "公式 / 原文證據",
        "th_evidence_html": "基準、公式與證據",
        "compact_evidence_heading": "關鍵審計指標、反算結果與原文證據",
        "th_rep_pub_full": "代表性公開號",
        "th_rep_pub": "代表公開號",
        "th_assignee_full": "規範化專利權人",
        "th_assignee": "專利權人",
        "th_category": "類別",
        "th_family_size": "同族成員數",
        "th_cpc_full": "CPC 小類",
        "th_cpc": "CPC",
        "th_title": "標題",
        "th_claim_pat": "專利號 / 專利權人",
        "th_claim_bounds": "權利要求邊界與範圍",
        "th_claim_notes": "技術空白區 / 迴避設計與未驗證主張",
        "th_scenario": "產業應用場景",
        "th_fit_score": "適配度評分",
        "th_fit_level": "適配評級",
        "th_strengths": "主要優勢",
        "th_blockers": "主要障礙",
        "th_next_action": "建議下一步行動",
        "th_gate": "關卡",
        "th_stage": "階段",
        "th_objective": "測試目標",
        "th_target_metric": "目標指標",
        "th_go": "Go 判定標準",
        "th_nogo": "No-Go 觸發條件",
        "th_linked_docx": "關聯差距 / 知識產權標記",
        "th_linked_html": "關聯分頁 2/3 差距",
        "th_weeks": "週數",
        "th_wks": "週",
        # KPI dimension row labels (.docx)
        "dim_track": "技術路線",
        "dim_lit": "入圍文獻（分頁 1）",
        "dim_lit_sig": "經摘要篩選的前沿論文",
        "dim_audit": "全文實用化條件審計（分頁 2）",
        "dim_patents": "專利情報（分頁 3）",
        "dim_scenario": "首選產業應用場景（分頁 4）",
    },
}

_STATUS_LABELS_ZH: Dict[AuditStatus, str] = {
    AuditStatus.PRACTICAL: "实用化 / 达标",
    AuditStatus.BORDERLINE: "临界 / 需关注",
    AuditStatus.OMITTED: "全文未报道",
    AuditStatus.LAB_GAP: "实验室与产业差距",
    AuditStatus.NOT_APPLICABLE: "不适用于本技术路线",
}

_STATUS_LABELS_ZH_HK: Dict[AuditStatus, str] = {
    AuditStatus.PRACTICAL: "實用化 / 達標",
    AuditStatus.BORDERLINE: "臨界 / 須關注",
    AuditStatus.OMITTED: "全文未報道",
    AuditStatus.LAB_GAP: "實驗室與產業差距",
    AuditStatus.NOT_APPLICABLE: "不適用於本技術路線",
}

_STATUS_LABELS_BY_LANG: Dict[str, Dict[AuditStatus, str]] = {
    "zh": _STATUS_LABELS_ZH,
    "zh-HK": _STATUS_LABELS_ZH_HK,
}

_PROVENANCE_LABELS_ZH: Dict[ValueProvenance, str] = {
    ValueProvenance.DIRECTLY_REPORTED: "文献直接报道",
    ValueProvenance.DERIVED_FIRST_PRINCIPLES: "按参数反算",
    ValueProvenance.OMITTED: "全文未报道",
}

_PROVENANCE_LABELS_ZH_HK: Dict[ValueProvenance, str] = {
    ValueProvenance.DIRECTLY_REPORTED: "文獻直接報道",
    ValueProvenance.DERIVED_FIRST_PRINCIPLES: "按參數反算",
    ValueProvenance.OMITTED: "全文未報道",
}

_PROVENANCE_LABELS_BY_LANG: Dict[str, Dict[ValueProvenance, str]] = {
    "zh": _PROVENANCE_LABELS_ZH,
    "zh-HK": _PROVENANCE_LABELS_ZH_HK,
}

_METRIC_LABELS_ZH: Dict[str, str] = {
    "areal_loading": "正极面容量",
    "np_ratio": "N/P 比 / 锂箔厚度",
    "ec_ratio": "注液系数（E/C）",
    "ec_ratio_implied": "注液系数（E/C，隐含交叉校验）",
    "liquid_plasticizer": "液态增塑剂含量",
    "stack_pressure": "堆叠压力",
    "separator_thickness": "电解质 / 隔膜厚度",
    "operating_temp": "工作温度",
    "cell_format": "电芯形态",
}

_METRIC_LABELS_ZH_HK: Dict[str, str] = {
    "areal_loading": "正極面容量",
    "np_ratio": "N/P 比 / 鋰箔厚度",
    "ec_ratio": "注液係數（E/C）",
    "ec_ratio_implied": "注液係數（E/C，隱含交叉校驗）",
    "liquid_plasticizer": "液態增塑劑含量",
    "stack_pressure": "堆疊壓力",
    "separator_thickness": "電解質 / 隔膜厚度",
    "operating_temp": "工作溫度",
    "cell_format": "電芯形態",
}

_METRIC_LABELS_BY_LANG: Dict[str, Dict[str, str]] = {
    "zh": _METRIC_LABELS_ZH,
    "zh-HK": _METRIC_LABELS_ZH_HK,
}

_TRACK_LABELS_ZH: Dict[TechTrack, str] = {
    TechTrack.QSE_LMB: "QSE / 凝胶聚合物与锂金属（LMB）",
    TechTrack.SSB: "全固态电池（SSB）",
    TechTrack.CONVENTIONAL_LI: "常规液态锂离子电池",
}

_TRACK_LABELS_ZH_HK: Dict[TechTrack, str] = {
    TechTrack.QSE_LMB: "QSE / 凝膠聚合物與鋰金屬（LMB）",
    TechTrack.SSB: "全固態電池（SSB）",
    TechTrack.CONVENTIONAL_LI: "常規液態鋰離子電池",
}

_TRACK_LABELS_BY_LANG: Dict[str, Dict[TechTrack, str]] = {
    "zh": _TRACK_LABELS_ZH,
    "zh-HK": _TRACK_LABELS_ZH_HK,
}

_ASSIGNEE_CATEGORY_LABELS: Dict[str, Dict[str, str]] = {
    "en": {
        AssigneeCategory.CELL_MAKER.value: "Cell Maker",
        AssigneeCategory.AUTO_OEM.value: "Auto OEM",
        AssigneeCategory.UNIVERSITY_INSTITUTE.value: "University / Institute",
        AssigneeCategory.MATERIAL_STARTUP.value: "Material / Startup",
        AssigneeCategory.OTHER.value: "Other",
    },
    "zh": {
        AssigneeCategory.CELL_MAKER.value: "电芯制造商",
        AssigneeCategory.AUTO_OEM.value: "汽车 OEM",
        AssigneeCategory.UNIVERSITY_INSTITUTE.value: "高校 / 科研院所",
        AssigneeCategory.MATERIAL_STARTUP.value: "材料企业 / 初创公司",
        AssigneeCategory.OTHER.value: "其他",
    },
    "zh-HK": {
        AssigneeCategory.CELL_MAKER.value: "電芯製造商",
        AssigneeCategory.AUTO_OEM.value: "汽車 OEM",
        AssigneeCategory.UNIVERSITY_INSTITUTE.value: "大學 / 科研機構",
        AssigneeCategory.MATERIAL_STARTUP.value: "材料企業 / 初創公司",
        AssigneeCategory.OTHER.value: "其他",
    },
}

_FIT_LEVEL_LABELS: Dict[str, Dict[str, str]] = {
    "en": {
        "strong": "Strong",
        "moderate": "Moderate",
        "weak": "Weak",
        "not_recommended": "Not Recommended",
    },
    "zh": {
        "strong": "强",
        "moderate": "中等",
        "weak": "弱",
        "not_recommended": "不推荐",
    },
    "zh-HK": {
        "strong": "強",
        "moderate": "中等",
        "weak": "弱",
        "not_recommended": "不推薦",
    },
}

_RISK_LEVEL_LABELS: Dict[str, Dict[str, str]] = {
    "en": {"high": "HIGH", "medium": "MEDIUM", "low": "LOW"},
    "zh": {"high": "高", "medium": "中", "low": "低"},
    "zh-HK": {"high": "高", "medium": "中", "low": "低"},
}

_MATCH_TYPE_LABELS: Dict[str, Dict[str, str]] = {
    "en": {
        "inventor_pi": "PI ↔ Inventor",
        "institution_assignee": "Institution ↔ Assignee",
    },
    "zh": {
        "inventor_pi": "PI ↔ 发明人",
        "institution_assignee": "机构 ↔ 专利权人",
    },
    "zh-HK": {
        "inventor_pi": "PI ↔ 發明人",
        "institution_assignee": "機構 ↔ 專利權人",
    },
}

_XLSX_SHEET_NAMES: Dict[str, Tuple[str, str, str, str, str, str]] = {
    "en": (
        "1_Executive_Overview",
        "2_Shortlisted_Literature",
        "3_Reality_Audit",
        "4_Patent_Landscape",
        "5_Scenario_Matrix",
        "6_Validation_Roadmap",
    ),
    "zh": (
        "1_执行摘要",
        "2_入围文献",
        "3_实用化条件审计",
        "4_专利全景",
        "5_场景矩阵",
        "6_验证路线图",
    ),
    "zh-HK": (
        "1_執行摘要",
        "2_入圍文獻",
        "3_實用化條件審計",
        "4_專利全景",
        "5_場景矩陣",
        "6_驗證路線圖",
    ),
}

_XLSX_HEADERS: Dict[str, Dict[str, List[str]]] = {
    "en": {
        "overview": ["Field", "Value", "Notes"],
        "literature": [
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
        "audit": [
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
        "patents": [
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
        "scenarios": [
            "Scenario Key",
            "Application Scenario",
            "Fit Score (0-100)",
            "Fit Level",
            "Key Strengths",
            "Key Blockers",
            "Recommended Next Action",
        ],
        "roadmap": [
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
    },
    "zh": {
        "overview": ["字段", "值", "备注"],
        "literature": [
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
        "audit": [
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
        "patents": [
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
        "scenarios": [
            "场景标识",
            "产业应用场景",
            "适配度评分（0-100）",
            "适配评级",
            "主要优势",
            "主要障碍",
            "建议下一步行动",
        ],
        "roadmap": [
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
    },
    "zh-HK": {
        "overview": ["欄位", "值", "備註"],
        "literature": [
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
        "audit": [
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
        "patents": [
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
        "scenarios": [
            "場景識別碼",
            "產業應用場景",
            "適配度評分（0-100）",
            "適配評級",
            "主要優勢",
            "主要障礙",
            "建議下一步行動",
        ],
        "roadmap": [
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
    },
}

_XLSX_OVERVIEW_META: Dict[str, Dict[str, Tuple[str, str]]] = {
    "en": {
        "brief_title": ("Brief Title", "Li-Scout Executive Scouting Brief"),
        "topic": ("Technology Topic", "Primary scouted Li-ion frontier technology"),
        "track": ("Active Track", "Benchmark profile governing Tab 2 practical audit"),
        "language": ("Language", "Report localization"),
        "generated_at": ("Generated At", "UTC timestamp"),
        "recommendation": ("Overall Recommendation", "Synthesized from Tabs 2–4 readiness and IP risk"),
        "papers": ("Shortlisted Literature Papers", "Tab 1 candidates"),
        "audits": ("Audited Full-Text Manuscripts", "Tab 2 deep experimental audits"),
        "readiness": ("Mean Practical Readiness Score", "0–100 deterministic scorecard average"),
        "gaps": ("Total Confirmed Lab-Gaps", "Flagged metrics failing industrial thresholds"),
        "omissions": ("Total Full-Text Omissions", "Transparency flags for unreported parameters"),
        "families": ("Unique Patent Families", "Deduplicated by Simple Family ID"),
        "high_risk": ("High-Risk Claim 1 Alerts", "Independent Claim 1 FTO overlap risk"),
        "top_scenario": ("Top Matched Scenario", ""),
        "summary": ("Executive Summary", "Cross-tab synthesis"),
    },
    "zh": {
        "brief_title": ("简报标题", "Li-Scout 前沿技术评估简报"),
        "topic": ("技术主题", "主要探索的锂离子前沿技术"),
        "track": ("当前技术路线", "用于标签页 2 实用化审计的基准配置"),
        "language": ("语言", "报告本地化"),
        "generated_at": ("生成时间", "UTC 时间戳"),
        "recommendation": ("总体建议", "综合标签页 2–4 的就绪度与知识产权风险"),
        "papers": ("入围文献数量", "标签页 1 候选条目"),
        "audits": ("已审计全文稿件数", "标签页 2 深度实验审计"),
        "readiness": ("平均实用化就绪度评分", "0–100 确定性评分卡平均值"),
        "gaps": ("已确认产业差距总数", "未达产业阈值而被标记的指标"),
        "omissions": ("全文未报道总数", "针对未报道参数的透明度标记"),
        "families": ("独立专利同族数", "按简单同族 ID 去重"),
        "high_risk": ("高风险权利要求 1 预警", "独立权利要求 1 的 FTO 重叠风险"),
        "top_scenario": ("最佳匹配场景", ""),
        "summary": ("执行摘要", "跨标签页综合"),
    },
    "zh-HK": {
        "brief_title": ("簡報標題", "Li-Scout 前沿技術評估簡報"),
        "topic": ("技術主題", "主要探索的鋰離子前沿技術"),
        "track": ("當前技術路線", "用於分頁 2 實用化審計的基準配置"),
        "language": ("語言", "報告本地化"),
        "generated_at": ("生成時間", "UTC 時間戳"),
        "recommendation": ("總體建議", "綜合分頁 2–4 的就緒度與知識產權風險"),
        "papers": ("入圍文獻數量", "分頁 1 候選條目"),
        "audits": ("已審計全文稿件數", "分頁 2 深度實驗審計"),
        "readiness": ("平均實用化就緒度評分", "0–100 確定性評分卡平均值"),
        "gaps": ("已確認產業差距總數", "未達產業門檻而被標記的指標"),
        "omissions": ("全文未報道總數", "針對未報道參數的透明度標記"),
        "families": ("獨立專利同族數", "按簡單同族 ID 去重"),
        "high_risk": ("高風險權利要求 1 預警", "獨立權利要求 1 的 FTO 重疊風險"),
        "top_scenario": ("最佳匹配場景", ""),
        "summary": ("執行摘要", "跨分頁綜合"),
    },
}

_XLSX_PATENT_RECORD_TYPES: Dict[str, Dict[str, str]] = {
    "en": {
        "family": "Patent Family",
        "crossover": "PI-Patent Crossover",
        "claim1": "Claim 1 Review",
        "info": "Info",
    },
    "zh": {
        "family": "专利同族",
        "crossover": "PI 与专利关联",
        "claim1": "权利要求 1 审查",
        "info": "提示",
    },
    "zh-HK": {
        "family": "專利同族",
        "crossover": "PI 與專利關聯",
        "claim1": "權利要求 1 審查",
        "info": "提示",
    },
}


def _norm_lang(lang: str) -> str:
    low = str(lang or "").strip().lower().replace("_", "-")
    if low in ("zh-hk", "zh-hant", "zh-hant-hk") or low.startswith(("zh-hk-", "zh-hant-")):
        return "zh-HK"
    if low.startswith("zh"):
        return "zh"
    return "en"


def _colon(lang: str) -> str:
    return "：" if _norm_lang(lang) in ("zh", "zh-HK") else ": "


def _lbl(key: str, lang: str) -> str:
    norm = _norm_lang(lang)
    table = _BRIEF_LABELS.get(norm, _BRIEF_LABELS["en"])
    return table.get(key, _BRIEF_LABELS["en"].get(key, key))


def _status_label(status: AuditStatus, lang: str) -> str:
    norm = _norm_lang(lang)
    mapping = _STATUS_LABELS_BY_LANG.get(norm)
    if mapping is not None:
        return mapping.get(status, status.value)
    return STATUS_LABELS.get(status, status.value)


def _provenance_label(provenance: ValueProvenance, lang: str) -> str:
    norm = _norm_lang(lang)
    mapping = _PROVENANCE_LABELS_BY_LANG.get(norm)
    if mapping is not None:
        return mapping.get(provenance, provenance.value)
    return PROVENANCE_LABELS.get(provenance, provenance.value)


def _format_track(track: TechTrack, lang: str) -> str:
    norm = _norm_lang(lang)
    mapping = _TRACK_LABELS_BY_LANG.get(norm)
    if mapping is not None:
        return mapping.get(track, track.value)
    return track.value.upper()


def _format_category(cat: AssigneeCategory | str, lang: str) -> str:
    norm = _norm_lang(lang)
    key = cat.value if isinstance(cat, AssigneeCategory) else str(cat)
    mapping = _ASSIGNEE_CATEGORY_LABELS.get(norm, _ASSIGNEE_CATEGORY_LABELS["en"])
    return mapping.get(key, key.replace("_", " ").title())


def _format_fit_level(fit_level: str, lang: str) -> str:
    norm = _norm_lang(lang)
    mapping = _FIT_LEVEL_LABELS.get(norm, _FIT_LEVEL_LABELS["en"])
    return mapping.get((fit_level or "").strip().lower(), fit_level.replace("_", " ").title())


def _format_risk_level(risk_level: str, lang: str) -> str:
    norm = _norm_lang(lang)
    mapping = _RISK_LEVEL_LABELS.get(norm, _RISK_LEVEL_LABELS["en"])
    return mapping.get((risk_level or "").strip().lower(), (risk_level or "").upper())


def _format_match_type(match_type: str, lang: str) -> str:
    norm = _norm_lang(lang)
    mapping = _MATCH_TYPE_LABELS.get(norm, _MATCH_TYPE_LABELS["en"])
    return mapping.get(match_type, match_type)


def _localize_metric_label(item: MetricAuditItem, lang: str) -> str:
    norm = _norm_lang(lang)
    mapping = _METRIC_LABELS_BY_LANG.get(norm)
    if mapping is not None:
        return mapping.get(item.metric_key, item.metric_label)
    return item.metric_label


def _localize_value_display(item: MetricAuditItem, lang: str) -> str:
    """
    Format audited metric value for display:
    - Always returns '—' for `Omitted in Full Text` rows (eliminating 3x repetition).
    - Localizes cell format names & derived annotations when `lang` is `'zh'` or `'zh-HK'`.
    """
    if item.status == AuditStatus.OMITTED:
        return "—"
    raw = item.value_display or "—"
    norm = _norm_lang(lang)
    if norm == "en":
        return format_chem_text(raw)

    is_hk = norm == "zh-HK"
    txt = raw
    if is_hk:
        replacements = (
            ("Omitted in Full Text", "全文未報道"),
            ("Anode-free (N/P = 0)", "無負極（N/P = 0）"),
            ("; Derived (First-Principles))", "；按參數反算）"),
            (" (Derived (First-Principles))", "（按參數反算）"),
            ("; Derived (First-Principles)", "；按參數反算"),
            ("Derived (First-Principles)", "按參數反算"),
            ("Multi-layer / Ah Pouch", "多層 / Ah 軟包"),
            ("Cylindrical / Prismatic", "圓柱 / 方形"),
            ("Single-layer Pouch", "單層軟包"),
            ("Coin Full Cell", "鈕扣全電池"),
            ("Symmetric / Half Cell", "對稱 / 半電池"),
            (" (wide-temp)", "（寬溫）"),
            ("(wide-temp)", "（寬溫）"),
            (" (cold demo)", "（低溫演示）"),
            ("(cold demo)", "（低溫演示）"),
            (" to ", " 至 "),
        )
        cold_demo_repl = r"（低溫演示：\1）"
    else:
        replacements = (
            ("Omitted in Full Text", "全文未报道"),
            ("Anode-free (N/P = 0)", "无负极（N/P = 0）"),
            ("; Derived (First-Principles))", "；按参数反算）"),
            (" (Derived (First-Principles))", "（按参数反算）"),
            ("; Derived (First-Principles)", "；按参数反算"),
            ("Derived (First-Principles)", "按参数反算"),
            ("Multi-layer / Ah Pouch", "多层 / Ah 软包"),
            ("Cylindrical / Prismatic", "圆柱 / 方形"),
            ("Single-layer Pouch", "单层软包"),
            ("Coin Full Cell", "扣式全电池"),
            ("Symmetric / Half Cell", "对称 / 半电池"),
            (" (wide-temp)", "（宽温）"),
            ("(wide-temp)", "（宽温）"),
            (" (cold demo)", "（低温演示）"),
            ("(cold demo)", "（低温演示）"),
            (" to ", " 至 "),
        )
        cold_demo_repl = r"（低温演示：\1）"
    for src, dst in replacements:
        txt = txt.replace(src, dst)
    txt = _COLD_DEMO_PAREN_RE.sub(cold_demo_repl, txt).replace(" （", "（")
    if "）" in txt and " (" in txt:
        txt = txt.replace(" (", "（")
    return format_chem_text(txt)


def _localize_provenance_cell(item: MetricAuditItem, lang: str) -> str:
    """Return '—' on Omitted rows, otherwise the localized provenance label."""
    if item.status == AuditStatus.OMITTED or item.provenance == ValueProvenance.OMITTED:
        return "—"
    return _provenance_label(item.provenance, lang)


def _localize_target_benchmark(
    item: MetricAuditItem,
    profile: Optional[BenchmarkThresholdProfile],
    lang: str,
) -> str:
    norm = _norm_lang(lang)
    if norm == "en":
        return format_chem_text(item.target_benchmark)
    if profile is not None:
        is_hk = norm == "zh-HK"
        borderline = "臨界" if is_hk else "临界"
        key = item.metric_key
        if key == "areal_loading":
            return (
                f"≥ {profile.areal_loading_practical_min:g} mAh/cm²"
                f"（{borderline} {profile.areal_loading_borderline_min:g}–{profile.areal_loading_practical_min:g}）"
            )
        if key == "np_ratio":
            anode_free = "無負極" if is_hk else "无负极"
            return (
                f"N/P ≤ {profile.np_ratio_practical_max:g}"
                f"（或 Li ≤ {profile.li_thickness_practical_max_um:g} µm / {anode_free}）"
            )
        if key in ("ec_ratio", "ec_ratio_implied"):
            return (
                f"≤ {profile.ec_ratio_practical_max_g_Ah:g} g/Ah"
                f"（{borderline} {profile.ec_ratio_practical_max_g_Ah:g}–{profile.ec_ratio_borderline_max_g_Ah:g}）"
            )
        if key == "liquid_plasticizer":
            return (
                f"≤ {profile.plasticizer_practical_max_wt_pct:g} wt%"
                f"（{borderline} {profile.plasticizer_practical_max_wt_pct:g}–{profile.plasticizer_borderline_max_wt_pct:g}）"
            )
        if key == "stack_pressure":
            return (
                f"≤ {profile.stack_pressure_practical_max_MPa:g} MPa"
                f"（{borderline} {profile.stack_pressure_practical_max_MPa:g}–{profile.stack_pressure_borderline_max_MPa:g}）"
            )
        if key == "separator_thickness":
            return (
                f"≤ {profile.separator_thickness_practical_max_um:g} µm"
                f"（{borderline} {profile.separator_thickness_practical_max_um:g}–{profile.separator_thickness_borderline_max_um:g}）"
            )
        if key == "operating_temp":
            if is_hk:
                return (
                    f"≤ {profile.operating_temp_practical_max_C:g} °C"
                    f"（室溫 / ≤ −20 °C 低溫演示；臨界 ≤ {profile.operating_temp_borderline_max_C:g} °C；"
                    f"僅高溫差距 ≥ {profile.operating_temp_elevated_gap_min_C:g} °C）"
                )
            return (
                f"≤ {profile.operating_temp_practical_max_C:g} °C"
                f"（室温 / ≤ −20 °C 低温演示；临界 ≤ {profile.operating_temp_borderline_max_C:g} °C；"
                f"仅高温差距 ≥ {profile.operating_temp_elevated_gap_min_C:g} °C）"
            )
        if key == "cell_format":
            return "多層 / Ah 軟包或圓柱/方形" if is_hk else "多层 / Ah 软包或圆柱/方形"
    return format_chem_text(item.target_benchmark)


def _format_audit_flags_summary(rep: RealityAuditReport, lang: str) -> str:
    norm = _norm_lang(lang)
    if norm == "en":
        flags = [format_chem_text(f) for f in [*rep.key_gaps[:2], *rep.key_omissions[:2]]]
        return "; ".join(flags) if flags else _lbl("all_benchmarks_met", norm)

    flags_cjk: List[str] = []
    gap_items = [it for it in rep.scorecard if it.status == AuditStatus.LAB_GAP][:2]
    omit_items = [it for it in rep.scorecard if it.status == AuditStatus.OMITTED][:2]
    gap_tag = "已確認產業差距" if norm == "zh-HK" else "已确认产业差距"
    omitted_tag = "全文未報道" if norm == "zh-HK" else "全文未报道"
    for it in gap_items:
        flags_cjk.append(
            f"{_localize_metric_label(it, norm)}：{_localize_value_display(it, norm)}（{gap_tag}）"
        )
    for it in omit_items:
        flags_cjk.append(f"{_localize_metric_label(it, norm)}：{omitted_tag}")
    return "；".join(flags_cjk) if flags_cjk else _lbl("all_benchmarks_met", norm)


def _aggregate_crossovers(
    crossovers: Sequence[PaperToPatentMatch],
    limit: int = 8,
) -> List[Dict[str, Any]]:
    """
    Deduplicate and aggregate paper-to-patent crossovers by
    `(matched_pi_or_institution, patent_pub_number)`, preserving representative
    paper titles and counting distinct linked papers.
    """
    grouped: Dict[Tuple[str, str], Dict[str, Any]] = {}
    ordered_keys: List[Tuple[str, str]] = []

    for xo in crossovers:
        key = (
            (xo.matched_pi_or_institution or "").strip().lower(),
            (xo.patent_pub_number or "").strip().upper(),
        )
        paper_uid = (xo.paper_id or xo.paper_title or "").strip().lower()
        clean_title = (xo.paper_title or "").strip()

        if key not in grouped:
            ordered_keys.append(key)
            grouped[key] = {
                "matched_entity": xo.matched_pi_or_institution,
                "patent_assignee": xo.patent_assignee,
                "patent_pub_number": xo.patent_pub_number,
                "match_type": xo.match_type,
                "fuzzy_score": float(xo.fuzzy_score),
                "paper_uids": set(),
                "paper_titles": [],
            }

        entry = grouped[key]
        if float(xo.fuzzy_score) > entry["fuzzy_score"]:
            entry["fuzzy_score"] = float(xo.fuzzy_score)
        if xo.match_type == "inventor_pi":
            entry["match_type"] = "inventor_pi"
        if paper_uid:
            entry["paper_uids"].add(paper_uid)
        if clean_title and clean_title not in entry["paper_titles"]:
            entry["paper_titles"].append(clean_title)

    results: List[Dict[str, Any]] = []
    for key in ordered_keys[:limit]:
        entry = grouped[key]
        paper_count = max(len(entry["paper_uids"]), len(entry["paper_titles"]), 1)
        results.append(
            {
                "matched_entity": entry["matched_entity"],
                "patent_assignee": entry["patent_assignee"],
                "patent_pub_number": entry["patent_pub_number"],
                "match_type": entry["match_type"],
                "fuzzy_score": entry["fuzzy_score"],
                "paper_count": paper_count,
                "paper_titles": entry["paper_titles"],
            }
        )
    return results


def _format_crossover_plain(agg: Dict[str, Any], lang: str) -> str:
    """Format an aggregated crossover entry as plain text for `.docx` bullets."""
    norm = _norm_lang(lang)
    entity = agg["matched_entity"]
    assignee = agg["patent_assignee"]
    pub = agg["patent_pub_number"]
    score = agg["fuzzy_score"]
    match_lbl = _format_match_type(agg["match_type"], norm)
    n_papers = agg["paper_count"]
    lead_title = format_chem_text(_truncate_text(agg["paper_titles"][0], 84)) if agg["paper_titles"] else ""

    if norm == "zh-HK":
        if n_papers == 1 and lead_title:
            paper_part = f"；1 篇論文：「{lead_title}」"
        elif n_papers > 1 and lead_title:
            paper_part = f"；{n_papers} 篇論文，例如「{lead_title}」"
        else:
            paper_part = f"；{n_papers} 篇論文"
        return f"{entity} → {assignee}（{pub}，評分 {score:.1f}%，{match_lbl}{paper_part}）"

    if norm == "zh":
        if n_papers == 1 and lead_title:
            paper_part = f"；1 篇论文：“{lead_title}”"
        elif n_papers > 1 and lead_title:
            paper_part = f"；{n_papers} 篇论文，例如“{lead_title}”"
        else:
            paper_part = f"；{n_papers} 篇论文"
        return f"{entity} → {assignee}（{pub}，评分 {score:.1f}%，{match_lbl}{paper_part}）"

    if n_papers == 1 and lead_title:
        paper_part = f'; 1 paper: "{lead_title}"'
    elif n_papers > 1 and lead_title:
        paper_part = f'; {n_papers} papers, e.g., "{lead_title}"'
    else:
        paper_part = f"; {_plural(n_papers, 'paper', 'papers')}"
    return f"{entity} → {assignee} ({pub}, score {score:.1f}%, {match_lbl}{paper_part})"


def _brief_kpis(payload: ScoutingBriefPayload, lang: str) -> Dict[str, Any]:
    norm = _norm_lang(lang)
    avg_readiness = (
        round(
            sum(r.overall_readiness_score for r in payload.reality_audits) / len(payload.reality_audits),
            1,
        )
        if payload.reality_audits
        else None
    )
    total_gaps = sum(r.lab_gap_count for r in payload.reality_audits)
    total_omissions = sum(r.omitted_count for r in payload.reality_audits)
    unique_fams = payload.patent_summary.unique_family_count if payload.patent_summary else 0
    high_risk_claims = (
        sum(1 for c in payload.patent_summary.claim_reviews if c.risk_level == "high")
        if payload.patent_summary
        else 0
    )
    top_scenario = payload.scenario_matches[0] if payload.scenario_matches else None
    recommendation = (
        payload.validation_roadmap.overall_recommendation
        if payload.validation_roadmap is not None
        else _lbl("pending_roadmap_rec", norm)
    )
    gate_count = len(payload.validation_roadmap.all_gates()) if payload.validation_roadmap else 0
    return {
        "paper_count": len(payload.shortlisted_papers),
        "audit_count": len(payload.reality_audits),
        "avg_readiness": avg_readiness,
        "total_gaps": total_gaps,
        "total_omissions": total_omissions,
        "unique_families": unique_fams,
        "high_risk_claims": high_risk_claims,
        "top_scenario": top_scenario,
        "recommendation": recommendation,
        "gate_count": gate_count,
    }


# =============================================================================
# 1. Executive Scouting Brief -> Editable .docx
# =============================================================================


def generate_scouting_brief_docx(payload: ScoutingBriefPayload) -> bytes:
    """
    Generate a compact, editable 2–4 page Frontier Tech & Patent Executive Scouting Brief
    in ISO/IEC 29500 `.docx` format bundling Tabs 1–4.
    """
    lang = _norm_lang(payload.language)
    colon = _colon(lang)
    kpis = _brief_kpis(payload, lang)
    gen_ts = payload.generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    track_disp = _format_track(payload.track, lang)

    meta_line = (
        f"{_lbl('meta_topic', lang)}{colon}{format_chem_text(payload.technology_topic)} | "
        f"{_lbl('meta_track', lang)}{colon}{track_disp} | "
        f"{_lbl('meta_generated', lang)}{colon}{gen_ts}"
    )

    sections: List[Tuple[str, Any]] = []

    # 1. Executive Summary
    sections.append(("heading", _lbl("sec_exec", lang)))
    sections.append(
        ("callout", f"{_lbl('decision_prefix', lang)}{colon}{format_chem_text(kpis['recommendation'])}")
    )
    if payload.executive_summary:
        sections.append(("paragraph", format_chem_text(payload.executive_summary)))

    top_sc = kpis["top_scenario"]
    if top_sc:
        fit_disp = _format_fit_level(top_sc.fit_level, lang)
        top_sc_disp = (
            f"{top_sc.scenario_label}（{top_sc.fit_score:.1f}/100，{fit_disp}）"
            if lang in ("zh", "zh-HK")
            else f"{top_sc.scenario_label} ({top_sc.fit_score:.1f}/100, {fit_disp})"
        )
    else:
        top_sc_disp = _lbl("na_label", lang)

    if lang == "zh-HK":
        audit_signal = (
            f"平均就緒度 {kpis['avg_readiness']:.1f}/100 | "
            f"{kpis['total_gaps']} 項產業差距 | {kpis['total_omissions']} 項未報道"
            if kpis["avg_readiness"] is not None
            else _lbl("pending_pdf", lang)
        )
        patent_val = f"{kpis['unique_families']} 個獨立專利同族"
        patent_sig = f"{kpis['high_risk_claims']} 項高風險權利要求 1 預警"
        gate_sig = f"{kpis['gate_count']} 個分階段 Go/No-Go 關卡"
        lit_val: Any = f"{kpis['paper_count']} 篇"
        audit_val: Any = f"{kpis['audit_count']} 篇"
    elif lang == "zh":
        audit_signal = (
            f"平均就绪度 {kpis['avg_readiness']:.1f}/100 | "
            f"{kpis['total_gaps']} 项产业差距 | {kpis['total_omissions']} 项未报道"
            if kpis["avg_readiness"] is not None
            else _lbl("pending_pdf", lang)
        )
        patent_val = f"{kpis['unique_families']} 个独立专利同族"
        patent_sig = f"{kpis['high_risk_claims']} 项高风险权利要求 1 预警"
        gate_sig = f"{kpis['gate_count']} 个分阶段 Go/No-Go 关卡"
        lit_val = f"{kpis['paper_count']} 篇"
        audit_val = f"{kpis['audit_count']} 篇"
    else:
        audit_signal = (
            f"Mean Readiness {kpis['avg_readiness']:.1f}/100 | "
            f"{_plural(kpis['total_gaps'], 'Lab-Gap', 'Lab-Gaps')} | "
            f"{_plural(kpis['total_omissions'], 'Omission', 'Omissions')}"
            if kpis["avg_readiness"] is not None
            else _lbl("pending_pdf", lang)
        )
        patent_val = _plural(kpis["unique_families"], "Unique Family", "Unique Families")
        patent_sig = _plural(kpis["high_risk_claims"], "High-Risk Claim 1 Alert", "High-Risk Claim 1 Alerts")
        gate_sig = _plural(kpis["gate_count"], "Staged Go/No-Go Gate", "Staged Go/No-Go Gates")
        lit_val = kpis["paper_count"]
        audit_val = kpis["audit_count"]

    kpi_table = [
        [_lbl("th_kpi_dim", lang), _lbl("th_summary_val", lang), _lbl("th_signal", lang)],
        [_lbl("dim_track", lang), track_disp, format_chem_text(payload.technology_topic)],
        [_lbl("dim_lit", lang), lit_val, _lbl("dim_lit_sig", lang)],
        [_lbl("dim_audit", lang), audit_val, audit_signal],
        [_lbl("dim_patents", lang), patent_val, patent_sig],
        [_lbl("dim_scenario", lang), top_sc_disp, gate_sig],
    ]
    sections.append(("table", kpi_table))

    # 2. Frontier Literature & Global Lab Radar
    sections.append(("heading", _lbl("sec_lit", lang)))
    if payload.shortlisted_papers:
        inst_counts: Dict[str, int] = {}
        country_counts: Dict[str, int] = {}
        lit_rows: List[List[Any]] = [
            [
                _lbl("th_year", lang),
                _lbl("th_paper_title", lang),
                _lbl("th_pi_inst_full", lang),
                _lbl("th_venue", lang),
                _lbl("th_tech_claim", lang),
                _lbl("th_rel", lang),
            ]
        ]
        for entry in payload.shortlisted_papers:
            p = entry.paper
            for inst in p.institutions:
                inst_counts[inst] = inst_counts.get(inst, 0) + 1
            for country in p.countries:
                country_counts[country] = country_counts.get(country, 0) + 1

            pi_inst = p.last_author_pi or (p.authors[-1] if p.authors else _lbl("na_label", lang))
            if p.institutions:
                pi_inst = f"{pi_inst} ({p.institutions[0]})"
            claim_parts: List[str] = []
            rel_str = "—"
            if entry.extraction:
                if entry.extraction.electrolyte_or_tech_class:
                    claim_parts.append(format_chem_text(entry.extraction.electrolyte_or_tech_class))
                if entry.extraction.headline_claim:
                    claim_parts.append(format_chem_text(entry.extraction.headline_claim))
                rel_str = f"{entry.extraction.relevance_score:.1f}"
            lit_rows.append(
                [
                    p.year or "—",
                    format_chem_text(p.title),
                    pi_inst,
                    p.venue or "—",
                    " — ".join(claim_parts) if claim_parts else _lbl("abstract_triaged", lang),
                    rel_str,
                ]
            )
        if inst_counts or country_counts:
            joiner = "、" if lang in ("zh", "zh-HK") else ", "
            top_insts = joiner.join(
                f"{k} ({v})" for k, v in sorted(inst_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:4]
            )
            top_countries = joiner.join(
                f"{k} ({v})" for k, v in sorted(country_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
            )
            sections.append(
                (
                    "bullet",
                    f"{_lbl('leading_labs', lang)}{colon}{top_insts or _lbl('na_label', lang)} | "
                    f"{_lbl('countries', lang)}{colon}{top_countries or _lbl('na_label', lang)}",
                )
            )
        sections.append(("table", lit_rows))
    else:
        sections.append(("paragraph", _lbl("no_papers", lang)))

    # 3. Full-Text Practical Reality Audit (Executive Scorecard Summary + Compact Consolidated Evidence)
    sections.append(("heading", _lbl("sec_audit", lang)))
    if payload.reality_audits:
        summary_rows: List[List[Any]] = [
            [
                _lbl("th_ref", lang),
                _lbl("th_manuscript", lang),
                _lbl("th_readiness", lang),
                _lbl("status_short_practical", lang),
                _lbl("status_short_borderline", lang),
                _lbl("status_short_omitted", lang),
                _lbl("status_short_lab_gap", lang),
                _lbl("th_flags", lang),
            ]
        ]
        evidence_rows: List[List[Any]] = [
            [
                _lbl("th_ref", lang),
                _lbl("th_metric", lang),
                _lbl("th_value", lang),
                _lbl("th_status", lang),
                _lbl("th_provenance", lang),
                _lbl("th_evidence_compact_docx", lang),
            ]
        ]
        multi_audit = len(payload.reality_audits) >= 3
        for idx_rep, rep in enumerate(payload.reality_audits, start=1):
            ref_id = f"A{idx_rep}"
            summary_rows.append(
                [
                    ref_id,
                    format_chem_text(rep.document_title),
                    f"{rep.overall_readiness_score:.1f}/100",
                    rep.practical_count,
                    rep.borderline_count,
                    rep.omitted_count,
                    rep.lab_gap_count,
                    _format_audit_flags_summary(rep, lang),
                ]
            )
            unquoted_omits_added = 0
            for item in rep.scorecard:
                has_evidence = bool(item.verbatim_quote) or (item.derived_calculation is not None)
                is_omitted = item.status == AuditStatus.OMITTED
                if multi_audit and is_omitted and not has_evidence:
                    # Keep brief compact (~2–4 pages): show at most 1 unquoted omitted row per paper
                    # in the consolidated evidence table (all omissions are summarized in Table 3A & .xlsx)
                    if unquoted_omits_added >= 1:
                        continue
                    unquoted_omits_added += 1

                detail_parts: List[str] = []
                if item.derived_calculation is not None:
                    detail_parts.append(
                        f"{_lbl('formula_label', lang)}{colon}{format_chem_text(item.derived_calculation.formula_display)}"
                    )
                if item.verbatim_quote:
                    formatted_quote = " | ".join(
                        format_chem_text(part) for part in item.verbatim_quote.split(" | ")
                    )
                    if lang == "zh-HK":
                        detail_parts.append(f"{_lbl('quote_label', lang)}：「{formatted_quote}」")
                    elif lang == "zh":
                        detail_parts.append(f"{_lbl('quote_label', lang)}：“{formatted_quote}”")
                    else:
                        detail_parts.append(f'{_lbl("quote_label", lang)}: "{formatted_quote}"')
                if not detail_parts:
                    target_str = _localize_target_benchmark(item, rep.benchmark_profile, lang)
                    detail_parts.append(f"{_lbl('target_label', lang)}{colon}{target_str}")

                evidence_rows.append(
                    [
                        ref_id,
                        _localize_metric_label(item, lang),
                        _localize_value_display(item, lang),
                        _status_label(item.status, lang),
                        _localize_provenance_cell(item, lang),
                        " | ".join(detail_parts),
                    ]
                )
        sections.append(("table", summary_rows))
        if len(evidence_rows) > 1:
            sections.append(("subheading", _lbl("compact_evidence_heading", lang)))
            sections.append(("table", evidence_rows))
    else:
        sections.append(("paragraph", _lbl("no_audits", lang)))

    # 4. Patent Landscape & Claim 1 Review
    sections.append(("heading", _lbl("sec_patents", lang)))
    ps = payload.patent_summary
    if ps is not None and (ps.families or ps.claim_reviews or ps.paper_patent_crossovers):
        cat_sep = "、" if lang in ("zh", "zh-HK") else ", "
        cat_summary = cat_sep.join(
            f"{_format_category(k, lang)}{colon}{v}"
            for k, v in sorted(ps.assignee_category_counts.items(), key=lambda kv: (-kv[1], kv[0]))
            if v > 0
        )
        if lang == "zh-HK":
            scope_bullet = (
                f"專利數據範圍：{ps.total_raw_records} 條原始專利公開記錄去重後為 "
                f"{ps.unique_family_count} 個簡單同族。構成明細：{cat_summary or _lbl('na_label', lang)}。"
            )
        elif lang == "zh":
            scope_bullet = (
                f"专利数据范围：{ps.total_raw_records} 条原始专利公开记录去重后为 "
                f"{ps.unique_family_count} 个简单同族。构成明细：{cat_summary or _lbl('na_label', lang)}。"
            )
        else:
            scope_bullet = (
                f"Corpus Scope: {_plural(ps.total_raw_records, 'raw patent publication', 'raw patent publications')} "
                f"deduplicated to {_plural(ps.unique_family_count, 'Simple Family', 'Simple Families')}. "
                f"Breakdown: {cat_summary or _lbl('na_label', lang)}."
            )
        sections.append(("bullet", scope_bullet))

        if ps.families:
            fam_rows: List[List[Any]] = [
                [
                    _lbl("th_rep_pub_full", lang),
                    _lbl("th_assignee_full", lang),
                    _lbl("th_category", lang),
                    _lbl("th_year", lang),
                    _lbl("th_family_size", lang),
                    _lbl("th_cpc_full", lang),
                    _lbl("th_title", lang),
                ]
            ]
            for fam in ps.families[:8]:
                fam_rows.append(
                    [
                        fam.representative_pub_number,
                        fam.normalized_assignee,
                        _format_category(fam.assignee_category, lang),
                        fam.earliest_year or "—",
                        fam.family_size,
                        ", ".join(fam.cpc_subclasses[:3]),
                        format_chem_text(fam.title),
                    ]
                )
            sections.append(("table", fam_rows))

        if ps.paper_patent_crossovers:
            sections.append(("subheading", _lbl("crossovers_heading", lang)))
            for agg in _aggregate_crossovers(ps.paper_patent_crossovers, limit=6):
                sections.append(("bullet", _format_crossover_plain(agg, lang)))

        if ps.claim_reviews:
            sections.append(("subheading", _lbl("claim1_heading", lang)))
            claim_rows: List[List[Any]] = [
                [
                    _lbl("th_claim_pat", lang),
                    _lbl("risk_label", lang),
                    _lbl("th_claim_bounds", lang),
                    _lbl("th_claim_notes", lang),
                ]
            ]
            item_sep = "；" if lang in ("zh", "zh-HK") else "; "
            for card in ps.claim_reviews:
                bounds = item_sep.join(
                    format_chem_text(b)
                    for b in [*card.core_composition_bounds[:3], *card.numerical_ranges_claimed[:3]]
                )
                notes_parts: List[str] = []
                if card.whitespace_opportunities:
                    notes_parts.append(
                        f"{_lbl('whitespace_label', lang)}{colon}"
                        f"{item_sep.join(format_chem_text(w) for w in card.whitespace_opportunities[:2])}"
                    )
                if card.design_around_notes:
                    notes_parts.append(
                        f"{_lbl('design_around_label', lang)}{colon}{format_chem_text(card.design_around_notes)}"
                    )
                if card.unverified_performance_claims:
                    notes_parts.append(
                        f"{_lbl('unverified_short', lang)}{colon}"
                        f"{item_sep.join(format_chem_text(u) for u in card.unverified_performance_claims[:2])}"
                    )
                claim_rows.append(
                    [
                        f"{card.patent_number or _lbl('na_label', lang)} ({card.assignee or _lbl('unknown_label', lang)})",
                        _format_risk_level(card.risk_level, lang),
                        bounds or _lbl("see_raw_claim1", lang),
                        " | ".join(notes_parts) or _lbl("review_pending", lang),
                    ]
                )
            sections.append(("table", claim_rows))
    else:
        sections.append(("paragraph", _lbl("no_patents", lang)))

    # 5. Application Scenario Fit Matrix
    sections.append(("heading", _lbl("sec_scenarios", lang)))
    if payload.scenario_matches:
        sc_sep = "；" if lang in ("zh", "zh-HK") else "; "
        sc_table: List[List[Any]] = [
            [
                _lbl("th_scenario", lang),
                _lbl("th_fit_score", lang),
                _lbl("th_fit_level", lang),
                _lbl("th_strengths", lang),
                _lbl("th_blockers", lang),
                _lbl("th_next_action", lang),
            ]
        ]
        for sm in payload.scenario_matches:
            sc_table.append(
                [
                    sm.scenario_label,
                    f"{sm.fit_score:.1f}/100",
                    _format_fit_level(sm.fit_level, lang),
                    sc_sep.join(format_chem_text(s) for s in sm.strengths[:2]) or "—",
                    sc_sep.join(format_chem_text(b) for b in sm.blockers[:2]) or "—",
                    format_chem_text(sm.recommended_next_action) if sm.recommended_next_action else "—",
                ]
            )
        sections.append(("table", sc_table))
    else:
        sections.append(("paragraph", _lbl("no_scenarios", lang)))

    # 6. 3-Stage Go/No-Go Validation Roadmap
    sections.append(("heading", _lbl("sec_roadmap", lang)))
    if payload.validation_roadmap is not None and payload.validation_roadmap.all_gates():
        rm_rows: List[List[Any]] = [
            [
                _lbl("th_gate", lang),
                _lbl("th_stage", lang),
                _lbl("th_objective", lang),
                _lbl("th_target_metric", lang),
                _lbl("th_go", lang),
                _lbl("th_nogo", lang),
                _lbl("th_linked_docx", lang),
                _lbl("th_weeks", lang),
            ]
        ]
        for gate in payload.validation_roadmap.all_gates():
            stage_str = f"S{gate.stage_number}"
            rm_rows.append(
                [
                    gate.gate_id,
                    stage_str,
                    format_chem_text(gate.test_objective),
                    format_chem_text(gate.target_metric),
                    format_chem_text(gate.go_criterion),
                    format_chem_text(gate.no_go_trigger),
                    format_chem_text(gate.linked_gap_or_omission)
                    if gate.linked_gap_or_omission
                    else _lbl("baseline_gate", lang),
                    gate.estimated_duration_weeks or "—",
                ]
            )
        sections.append(("table", rm_rows))
    else:
        sections.append(("paragraph", _lbl("no_roadmap", lang)))

    return make_docx(
        format_chem_text(payload.brief_title),
        sections,
        subtitle=_lbl("subtitle", lang),
        metadata_line=meta_line,
        lang=lang,
    )


# =============================================================================
# 2. Executive Scouting Brief -> Multi-Sheet .xlsx Workbook
# =============================================================================


def generate_scouting_brief_xlsx(payload: ScoutingBriefPayload) -> bytes:
    """
    Generate a localized 6-sheet Microsoft Excel `.xlsx` Feasibility & Scouting Workbook
    matching `payload.language` (`en`, `zh`, or `zh-HK`).
    """
    lang = _norm_lang(payload.language)
    colon = _colon(lang)
    kpis = _brief_kpis(payload, lang)
    gen_ts = payload.generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    top_sc = kpis["top_scenario"]

    s_exec, s_lit, s_audit, s_pat, s_scen, s_road = _XLSX_SHEET_NAMES[lang]
    hdrs = _XLSX_HEADERS[lang]
    ov_meta = _XLSX_OVERVIEW_META[lang]
    rec_types = _XLSX_PATENT_RECORD_TYPES[lang]
    na_str = _lbl("na_label", lang)
    lang_disp = (
        "繁體中文（香港）"
        if lang == "zh-HK"
        else ("简体中文" if lang == "zh" else payload.language)
    )

    if top_sc:
        fit_disp = _format_fit_level(top_sc.fit_level, lang)
        if lang == "zh-HK":
            top_sc_note = f"適配度評分 {top_sc.fit_score:.1f}/100（{fit_disp}）"
        elif lang == "zh":
            top_sc_note = f"适配度评分 {top_sc.fit_score:.1f}/100（{fit_disp}）"
        else:
            top_sc_note = f"Fit Score {top_sc.fit_score:.1f}/100 ({top_sc.fit_level})"
    else:
        top_sc_note = ""

    # Sheet 1: Executive Overview
    overview_rows: List[List[Any]] = [
        hdrs["overview"],
        [ov_meta["brief_title"][0], format_chem_text(payload.brief_title), ov_meta["brief_title"][1]],
        [ov_meta["topic"][0], format_chem_text(payload.technology_topic), ov_meta["topic"][1]],
        [ov_meta["track"][0], _format_track(payload.track, lang), ov_meta["track"][1]],
        [ov_meta["language"][0], lang_disp, ov_meta["language"][1]],
        [ov_meta["generated_at"][0], gen_ts, ov_meta["generated_at"][1]],
        [ov_meta["recommendation"][0], format_chem_text(kpis["recommendation"]), ov_meta["recommendation"][1]],
        [ov_meta["papers"][0], kpis["paper_count"], ov_meta["papers"][1]],
        [ov_meta["audits"][0], kpis["audit_count"], ov_meta["audits"][1]],
        [
            ov_meta["readiness"][0],
            kpis["avg_readiness"] if kpis["avg_readiness"] is not None else na_str,
            ov_meta["readiness"][1],
        ],
        [ov_meta["gaps"][0], kpis["total_gaps"], ov_meta["gaps"][1]],
        [ov_meta["omissions"][0], kpis["total_omissions"], ov_meta["omissions"][1]],
        [ov_meta["families"][0], kpis["unique_families"], ov_meta["families"][1]],
        [ov_meta["high_risk"][0], kpis["high_risk_claims"], ov_meta["high_risk"][1]],
        [
            ov_meta["top_scenario"][0],
            top_sc.scenario_label if top_sc else na_str,
            top_sc_note,
        ],
        [
            ov_meta["summary"][0],
            format_chem_text(payload.executive_summary) if payload.executive_summary else na_str,
            ov_meta["summary"][1],
        ],
    ]

    # Sheet 2: Shortlisted Literature
    lit_rows: List[List[Any]] = [hdrs["literature"]]
    if payload.shortlisted_papers:
        for entry in payload.shortlisted_papers:
            p = entry.paper
            ext = entry.extraction
            lit_rows.append(
                [
                    p.paper_id,
                    p.year if p.year is not None else "",
                    format_chem_text(p.title),
                    p.last_author_pi or "",
                    "; ".join(p.institutions),
                    "; ".join(p.countries),
                    p.venue or "",
                    p.citation_count,
                    format_chem_text(ext.electrolyte_or_tech_class) if ext and ext.electrolyte_or_tech_class else "",
                    format_chem_text(ext.cathode_material) if ext and ext.cathode_material else "",
                    format_chem_text(ext.anode_material) if ext and ext.anode_material else "",
                    format_chem_text(ext.scale_signal) if ext and ext.scale_signal else "",
                    format_chem_text(ext.headline_claim) if ext and ext.headline_claim else "",
                    round(ext.relevance_score, 2) if ext else "",
                    p.doi or "",
                    p.open_access_pdf_url or "",
                ]
            )
    else:
        lit_rows.append(["—", "", _lbl("no_papers", lang), "", "", "", "", 0, "", "", "", "", "", "", "", ""])

    # Sheet 3: Reality Audit
    audit_rows: List[List[Any]] = [hdrs["audit"]]
    if payload.reality_audits:
        for rep in payload.reality_audits:
            track_cell = _format_track(rep.track, lang) if lang in ("zh", "zh-HK") else rep.track.value
            for item in rep.scorecard:
                audit_rows.append(
                    [
                        rep.audit_id,
                        format_chem_text(rep.document_title),
                        track_cell,
                        rep.overall_readiness_score,
                        _localize_metric_label(item, lang),
                        _localize_value_display(item, lang),
                        _status_label(item.status, lang),
                        _localize_provenance_cell(item, lang),
                        _localize_target_benchmark(item, rep.benchmark_profile, lang),
                        format_chem_text(item.derived_calculation.formula_display) if item.derived_calculation else "",
                        " | ".join(
                            format_chem_text(part) for part in item.verbatim_quote.split(" | ")
                        )
                        if item.verbatim_quote
                        else "",
                        item.cited_source,
                    ]
                )
    else:
        track_empty = _format_track(payload.track, lang) if lang in ("zh", "zh-HK") else payload.track.value
        audit_rows.append(["—", _lbl("no_audits", lang), track_empty, "", "", "", "", "", "", "", "", ""])

    # Sheet 4: Patent Landscape
    patent_rows: List[List[Any]] = [hdrs["patents"]]
    ps = payload.patent_summary
    item_sep = "；" if lang in ("zh", "zh-HK") else "; "

    def _resolve_export_patent_url(
        pub_number: Optional[str],
        raw_url: Optional[str] = None,
    ) -> str:
        upgraded = normalize_lens_patent_url(raw_url, pub_number=pub_number)
        if upgraded:
            return upgraded
        return build_lens_patent_url(pub_number) or ""

    if ps is not None and (ps.families or ps.claim_reviews or ps.paper_patent_crossovers):
        fam_by_id = {fam.family_id: fam for fam in ps.families}
        fam_by_pub: Dict[str, Any] = {}
        for fam in ps.families:
            norm_rep = normalize_publication_number(fam.representative_pub_number)
            if norm_rep:
                fam_by_pub[norm_rep] = fam
            cat_cell = _format_category(fam.assignee_category, lang) if lang in ("zh", "zh-HK") else fam.assignee_category.value
            patent_rows.append(
                [
                    rec_types["family"],
                    fam.representative_pub_number,
                    fam.normalized_assignee,
                    cat_cell,
                    fam.earliest_year if fam.earliest_year is not None else "",
                    fam.family_size,
                    f"{', '.join(fam.jurisdictions)} | {', '.join(fam.cpc_subclasses)}",
                    format_chem_text(fam.title),
                    _resolve_export_patent_url(fam.representative_pub_number, fam.patent_url),
                ]
            )
        for xo in ps.paper_patent_crossovers:
            match_cell = _format_match_type(xo.match_type, lang) if lang in ("zh", "zh-HK") else xo.match_type
            if lang == "zh-HK":
                xo_note = f"PI / 機構：{xo.matched_pi_or_institution} | 論文：{format_chem_text(xo.paper_title)}"
            elif lang == "zh":
                xo_note = f"PI / 机构：{xo.matched_pi_or_institution} | 论文：{format_chem_text(xo.paper_title)}"
            else:
                xo_note = f"PI/Inst: {xo.matched_pi_or_institution} | Paper: {format_chem_text(xo.paper_title)}"
            norm_xo_pub = normalize_publication_number(xo.patent_pub_number)
            matched_fam = fam_by_id.get(xo.patent_family_id) or (
                fam_by_pub.get(norm_xo_pub) if norm_xo_pub else None
            )
            matched_xo_url = (
                matched_fam.patent_url
                if (
                    matched_fam is not None
                    and normalize_publication_number(matched_fam.representative_pub_number)
                    == norm_xo_pub
                )
                else None
            )
            patent_rows.append(
                [
                    rec_types["crossover"],
                    xo.patent_pub_number,
                    xo.patent_assignee,
                    match_cell,
                    "",
                    round(xo.fuzzy_score, 1),
                    xo.patent_family_id,
                    xo_note,
                    _resolve_export_patent_url(xo.patent_pub_number, matched_xo_url),
                ]
            )
        for card in ps.claim_reviews:
            claim_note = (
                f"{_lbl('bounds_label', lang)}{colon}{item_sep.join(format_chem_text(b) for b in card.core_composition_bounds)} | "
                f"{_lbl('whitespace_label', lang)}{colon}{item_sep.join(format_chem_text(w) for w in card.whitespace_opportunities)} | "
                f"{_lbl('design_around_label', lang)}{colon}{format_chem_text(card.design_around_notes) if card.design_around_notes else na_str}"
            )
            norm_card_pub = normalize_publication_number(card.patent_number) if card.patent_number else None
            matched_card_fam = fam_by_pub.get(norm_card_pub) if norm_card_pub else None
            card_url = (
                _resolve_export_patent_url(
                    card.patent_number,
                    matched_card_fam.patent_url if matched_card_fam is not None else None,
                )
                if card.patent_number
                else ""
            )
            claim1_fallback = (
                "權利要求 1"
                if lang == "zh-HK"
                else ("权利要求 1" if lang == "zh" else "Claim 1")
            )
            patent_rows.append(
                [
                    rec_types["claim1"],
                    card.patent_number or claim1_fallback,
                    card.assignee or _lbl("unknown_label", lang),
                    f"{_lbl('risk_label', lang)}{colon}{_format_risk_level(card.risk_level, lang)}",
                    "",
                    "",
                    item_sep.join(format_chem_text(r) for r in card.numerical_ranges_claimed),
                    claim_note,
                    card_url,
                ]
            )
    else:
        patent_rows.append([rec_types["info"], "—", _lbl("no_patents", lang), "", "", "", "", "", ""])

    # Sheet 5: Scenario Matrix
    scenario_rows: List[List[Any]] = [hdrs["scenarios"]]
    if payload.scenario_matches:
        for sm in payload.scenario_matches:
            fit_cell = _format_fit_level(sm.fit_level, lang) if lang in ("zh", "zh-HK") else sm.fit_level
            scenario_rows.append(
                [
                    sm.scenario.value,
                    sm.scenario_label,
                    sm.fit_score,
                    fit_cell,
                    item_sep.join(format_chem_text(s) for s in sm.strengths),
                    item_sep.join(format_chem_text(b) for b in sm.blockers),
                    format_chem_text(sm.recommended_next_action) if sm.recommended_next_action else "",
                ]
            )
    else:
        scenario_rows.append(["—", _lbl("no_scenarios", lang), "", "", "", "", ""])

    # Sheet 6: Validation Roadmap
    roadmap_rows: List[List[Any]] = [hdrs["roadmap"]]
    if payload.validation_roadmap is not None and payload.validation_roadmap.all_gates():
        for gate in payload.validation_roadmap.all_gates():
            roadmap_rows.append(
                [
                    gate.gate_id,
                    gate.stage_number,
                    gate.stage_name,
                    format_chem_text(gate.test_objective),
                    format_chem_text(gate.target_metric),
                    format_chem_text(gate.go_criterion),
                    format_chem_text(gate.no_go_trigger),
                    format_chem_text(gate.linked_gap_or_omission) if gate.linked_gap_or_omission else "",
                    gate.estimated_duration_weeks if gate.estimated_duration_weeks is not None else "",
                ]
            )
    else:
        roadmap_rows.append(["—", "", "", _lbl("no_roadmap", lang), "", "", "", "", ""])

    return make_multi_sheet_xlsx(
        {
            s_exec: overview_rows,
            s_lit: lit_rows,
            s_audit: audit_rows,
            s_pat: patent_rows,
            s_scen: scenario_rows,
            s_road: roadmap_rows,
        }
    )


# =============================================================================
# 3. Executive Scouting Brief -> Standalone Interactive .html
# =============================================================================


def _esc(val: Any) -> str:
    return html.escape(_clean_xml_text(val), quote=True)


def _esc_chem(val: Any) -> str:
    """Format chemistry/electrochemistry Unicode subscripts & superscripts, then HTML-escape."""
    return html.escape(_clean_xml_text(format_chem_text(str(val) if val is not None else "")), quote=True)


def _status_badge_class(status: AuditStatus) -> str:
    return {
        AuditStatus.PRACTICAL: "badge-pass",
        AuditStatus.BORDERLINE: "badge-warn",
        AuditStatus.OMITTED: "badge-omit",
        AuditStatus.LAB_GAP: "badge-gap",
        AuditStatus.NOT_APPLICABLE: "badge-na",
    }.get(status, "badge-na")


def _fit_bar_color(fit_level: str) -> str:
    return {
        "strong": "#15803d",
        "moderate": "#1d4ed8",
        "weak": "#d97706",
        "not_recommended": "#b91c1c",
    }.get(fit_level, "#475569")


def generate_scouting_brief_html(payload: ScoutingBriefPayload) -> str:
    """
    Generate a self-contained, offline-ready interactive HTML5 Executive Scouting Brief
    with embedded CSS, print-to-PDF layout, inline bar visualizations, Assignee x CPC
    white-space heatmap, and client-side interactive filters (zero external CDN calls).
    """
    lang = _norm_lang(payload.language)
    colon = _colon(lang)
    kpis = _brief_kpis(payload, lang)
    gen_ts = payload.generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    top_sc = kpis["top_scenario"]
    na_str = _lbl("na_label", lang)
    item_sep = "；" if lang in ("zh", "zh-HK") else "; "

    # Build Tab 1 Literature HTML
    if payload.shortlisted_papers:
        lit_trs: List[str] = []
        for entry in payload.shortlisted_papers:
            p = entry.paper
            ext = entry.extraction
            pi_str = p.last_author_pi or (p.authors[-1] if p.authors else "—")
            inst_str = ", ".join(p.institutions[:2])
            claim_str = ext.headline_claim if ext and ext.headline_claim else "—"
            tech_str = ext.electrolyte_or_tech_class if ext and ext.electrolyte_or_tech_class else "—"
            rel_str = f"{ext.relevance_score:.1f}" if ext else "—"
            lit_trs.append(
                f"<tr>"
                f"<td>{_esc(p.year or '—')}</td>"
                f"<td><strong>{_esc_chem(p.title)}</strong><div class='subtext'>{_esc(p.venue or '')}</div></td>"
                f"<td>{_esc(pi_str)}<div class='subtext'>{_esc(inst_str)}</div></td>"
                f"<td>{_esc_chem(tech_str)}</td>"
                f"<td>{_esc_chem(claim_str)}</td>"
                f"<td class='num'>{_esc(rel_str)}</td>"
                f"</tr>"
            )
        lit_html = (
            "<table><thead><tr>"
            f"<th>{_esc(_lbl('th_year', lang))}</th>"
            f"<th>{_esc(_lbl('th_paper_venue', lang))}</th>"
            f"<th>{_esc(_lbl('th_pi_inst', lang))}</th>"
            f"<th>{_esc(_lbl('th_tech_class', lang))}</th>"
            f"<th>{_esc(_lbl('th_headline_claim', lang))}</th>"
            f"<th>{_esc(_lbl('th_rel', lang))}</th>"
            "</tr></thead><tbody>" + "".join(lit_trs) + "</tbody></table>"
        )
    else:
        lit_html = f"<p class='muted'>{_esc(_lbl('no_papers', lang))}</p>"

    # Build Tab 2 Reality Audit HTML (filterable by AuditStatus)
    if payload.reality_audits:
        audit_blocks: List[str] = []
        for rep in payload.reality_audits:
            rows_html: List[str] = []
            for item in rep.scorecard:
                badge_cls = _status_badge_class(item.status)
                status_text = _status_label(item.status, lang)
                val_text = _localize_value_display(item, lang)
                if item.status == AuditStatus.OMITTED or item.provenance == ValueProvenance.OMITTED:
                    prov_cell = "—"
                else:
                    prov_text = _provenance_label(item.provenance, lang)
                    prov_cell = (
                        f"<span class='chip chip-derived'>{_esc(prov_text)}</span>"
                        if item.provenance == ValueProvenance.DERIVED_FIRST_PRINCIPLES
                        else f"<span class='chip'>{_esc(prov_text)}</span>"
                    )
                target_str = _localize_target_benchmark(item, rep.benchmark_profile, lang)
                extra_bits: List[str] = [
                    f"<div><strong>{_esc(_lbl('target_label', lang))}{_esc(colon)}</strong>{_esc(target_str)}</div>"
                ]
                if item.derived_calculation is not None:
                    extra_bits.append(
                        f"<div class='formula'><code>{_esc_chem(item.derived_calculation.formula_display)}</code></div>"
                    )
                if item.verbatim_quote:
                    formatted_quote = " | ".join(
                        format_chem_text(part) for part in item.verbatim_quote.split(" | ")
                    )
                    q_open, q_close = ("「", "」") if lang == "zh-HK" else ("&ldquo;", "&rdquo;")
                    extra_bits.append(
                        f"<details class='quote-box'><summary>{_esc(_lbl('quotes_toggle', lang))}</summary>"
                        f"<blockquote>{q_open}{_esc(formatted_quote)}{q_close}</blockquote></details>"
                    )
                rows_html.append(
                    f"<tr class='audit-row' data-status='{_esc(item.status.value)}'>"
                    f"<td><strong>{_esc(_localize_metric_label(item, lang))}</strong></td>"
                    f"<td>{_esc(val_text)}</td>"
                    f"<td><span class='badge {badge_cls}'>{_esc(status_text)}</span></td>"
                    f"<td>{prov_cell}</td>"
                    f"<td>{''.join(extra_bits)}</td>"
                    f"</tr>"
                )
            audit_blocks.append(
                f"<div class='audit-card'>"
                f"<div class='audit-card-head'>"
                f"<h3>{_esc_chem(rep.document_title)}</h3>"
                f"<span class='score-pill'>{_esc(_lbl('readiness_label', lang))} {rep.overall_readiness_score:.1f}/100</span>"
                f"</div>"
                f"<div class='audit-meta'>"
                f"{_esc(_lbl('status_short_practical', lang))}{_esc(colon)}<strong>{rep.practical_count}</strong> &middot; "
                f"{_esc(_lbl('status_short_borderline', lang))}{_esc(colon)}<strong>{rep.borderline_count}</strong> &middot; "
                f"{_esc(_lbl('status_short_omitted', lang))}{_esc(colon)}<strong>{rep.omitted_count}</strong> &middot; "
                f"{_esc(_lbl('status_short_lab_gap', lang))}{_esc(colon)}<strong>{rep.lab_gap_count}</strong>"
                f"</div>"
                f"<table><thead><tr>"
                f"<th>{_esc(_lbl('th_metric', lang))}</th>"
                f"<th>{_esc(_lbl('th_value', lang))}</th>"
                f"<th>{_esc(_lbl('th_status', lang))}</th>"
                f"<th>{_esc(_lbl('th_provenance', lang))}</th>"
                f"<th>{_esc(_lbl('th_evidence_html', lang))}</th>"
                f"</tr></thead><tbody>{''.join(rows_html)}</tbody></table>"
                f"</div>"
            )
        audit_controls = (
            f"<div class='filter-bar' role='group' aria-label='{_esc(_lbl('audit_filter_aria', lang))}'>"
            f"<button class='filter-btn active' onclick=\"filterAudit('all', this)\">{_esc(_lbl('all_statuses', lang))}</button>"
            f"<button class='filter-btn' onclick=\"filterAudit('practical', this)\">{_esc(_lbl('status_short_practical', lang))}</button>"
            f"<button class='filter-btn' onclick=\"filterAudit('borderline', this)\">{_esc(_lbl('status_short_borderline', lang))}</button>"
            f"<button class='filter-btn' onclick=\"filterAudit('omitted', this)\">{_esc(_lbl('status_short_omitted', lang))}</button>"
            f"<button class='filter-btn' onclick=\"filterAudit('lab_gap', this)\">{_esc(_lbl('status_short_lab_gap', lang))}</button>"
            "</div>"
        )
        audit_html = audit_controls + "".join(audit_blocks)
    else:
        audit_html = f"<p class='muted'>{_esc(_lbl('no_audits', lang))}</p>"

    # Build Tab 3 Patent Landscape HTML (Families + Heatmap + Crossovers + Claim 1)
    ps = payload.patent_summary
    if ps is not None and (ps.families or ps.claim_reviews or ps.paper_patent_crossovers or ps.whitespace_matrix):
        if lang == "zh-HK":
            scope_p = (
                f"<p>從 <strong>{ps.total_raw_records}</strong> 條原始公開記錄去重得到 "
                f"<strong>{ps.unique_family_count}</strong> 個簡單同族。</p>"
            )
        elif lang == "zh":
            scope_p = (
                f"<p>从 <strong>{ps.total_raw_records}</strong> 条原始公开记录去重得到 "
                f"<strong>{ps.unique_family_count}</strong> 个简单同族。</p>"
            )
        else:
            fam_word = "Simple Patent Family" if ps.unique_family_count == 1 else "Simple Patent Families"
            rec_word = "raw publication record" if ps.total_raw_records == 1 else "raw publication records"
            scope_p = (
                f"<p>Deduplicated <strong>{ps.unique_family_count}</strong> {fam_word} "
                f"from <strong>{ps.total_raw_records}</strong> {rec_word}.</p>"
            )
        patent_parts: List[str] = [scope_p]

        if ps.families:
            fam_trs = [
                f"<tr><td><strong>{_esc(f.representative_pub_number)}</strong></td>"
                f"<td>{_esc(f.normalized_assignee)}</td>"
                f"<td>{_esc(_format_category(f.assignee_category, lang))}</td>"
                f"<td>{_esc(f.earliest_year or '—')}</td>"
                f"<td class='num'>{f.family_size}</td>"
                f"<td>{_esc(', '.join(f.cpc_subclasses[:3]))}</td>"
                f"<td>{_esc_chem(f.title)}</td></tr>"
                for f in ps.families[:15]
            ]
            patent_parts.append(
                "<table><thead><tr>"
                f"<th>{_esc(_lbl('th_rep_pub', lang))}</th>"
                f"<th>{_esc(_lbl('th_assignee', lang))}</th>"
                f"<th>{_esc(_lbl('th_category', lang))}</th>"
                f"<th>{_esc(_lbl('th_year', lang))}</th>"
                f"<th>{_esc(_lbl('th_family_size', lang))}</th>"
                f"<th>{_esc(_lbl('th_cpc', lang))}</th>"
                f"<th>{_esc(_lbl('th_title', lang))}</th>"
                "</tr></thead><tbody>" + "".join(fam_trs) + "</tbody></table>"
            )
        if ps.whitespace_matrix:
            cpc_cols = sorted({cpc for row in ps.whitespace_matrix.values() for cpc in row.keys()})
            max_cell = max((cnt for row in ps.whitespace_matrix.values() for cnt in row.values()), default=1) or 1
            hm_head = f"<th>{_esc(_lbl('heatmap_corner', lang))}</th>" + "".join(
                f"<th>{_esc(c)}</th>" for c in cpc_cols
            )
            hm_rows: List[str] = []
            for assignee, counts in list(ps.whitespace_matrix.items())[:10]:
                tds = [f"<td><strong>{_esc(assignee)}</strong></td>"]
                for cpc in cpc_cols:
                    val = counts.get(cpc, 0)
                    alpha = 0.08 + 0.62 * (val / max_cell) if val > 0 else 0.0
                    bg = f"rgba(29, 78, 216, {alpha:.2f})" if val > 0 else "#f8fafc"
                    fg = "#ffffff" if val > 0 and (val / max_cell) > 0.6 else "#0f172a"
                    tds.append(f"<td class='num' style='background:{bg};color:{fg};'>{val}</td>")
                hm_rows.append("<tr>" + "".join(tds) + "</tr>")
            patent_parts.append(
                f"<h3>{_esc(_lbl('heatmap_heading_prefix', lang))} &times; {_esc(_lbl('heatmap_heading_suffix', lang))}</h3>"
                f"<table><thead><tr>{hm_head}</tr></thead><tbody>{''.join(hm_rows)}</tbody></table>"
            )
        if ps.paper_patent_crossovers:
            xo_lis: List[str] = []
            for agg in _aggregate_crossovers(ps.paper_patent_crossovers, limit=15):
                n_papers = agg["paper_count"]
                lead_title = _truncate_text(agg["paper_titles"][0], 84) if agg["paper_titles"] else ""
                match_lbl = _format_match_type(agg["match_type"], lang)
                if lang == "zh-HK":
                    if n_papers == 1 and lead_title:
                        paper_html = f"；1 篇論文：「{_esc_chem(lead_title)}」"
                    elif n_papers > 1 and lead_title:
                        paper_html = f"；{n_papers} 篇論文，例如「{_esc_chem(lead_title)}」"
                    else:
                        paper_html = f"；{n_papers} 篇論文"
                    xo_lis.append(
                        f"<li><strong>{_esc(agg['matched_entity'])}</strong> &rarr; "
                        f"{_esc(agg['patent_assignee'])}（<code>{_esc(agg['patent_pub_number'])}</code>，"
                        f"評分 {agg['fuzzy_score']:.1f}%，{_esc(match_lbl)}{paper_html}）</li>"
                    )
                elif lang == "zh":
                    if n_papers == 1 and lead_title:
                        paper_html = f"；1 篇论文：“{_esc_chem(lead_title)}”"
                    elif n_papers > 1 and lead_title:
                        paper_html = f"；{n_papers} 篇论文，例如“{_esc_chem(lead_title)}”"
                    else:
                        paper_html = f"；{n_papers} 篇论文"
                    xo_lis.append(
                        f"<li><strong>{_esc(agg['matched_entity'])}</strong> &rarr; "
                        f"{_esc(agg['patent_assignee'])}（<code>{_esc(agg['patent_pub_number'])}</code>，"
                        f"评分 {agg['fuzzy_score']:.1f}%，{_esc(match_lbl)}{paper_html}）</li>"
                    )
                else:
                    if n_papers == 1 and lead_title:
                        paper_html = f"; 1 paper: &ldquo;{_esc_chem(lead_title)}&rdquo;"
                    elif n_papers > 1 and lead_title:
                        paper_html = f"; {n_papers} papers, e.g., &ldquo;{_esc_chem(lead_title)}&rdquo;"
                    else:
                        paper_html = f"; {_esc(_plural(n_papers, 'paper', 'papers'))}"
                    xo_lis.append(
                        f"<li><strong>{_esc(agg['matched_entity'])}</strong> &rarr; "
                        f"{_esc(agg['patent_assignee'])} (<code>{_esc(agg['patent_pub_number'])}</code>, "
                        f"score {agg['fuzzy_score']:.1f}%, {_esc(match_lbl)}{paper_html})</li>"
                    )
            patent_parts.append(f"<h3>{_esc(_lbl('crossovers_heading', lang))}</h3><ul>{''.join(xo_lis)}</ul>")
        if ps.claim_reviews:
            claim_cards_html: List[str] = []
            for card in ps.claim_reviews:
                risk_cls = (
                    "badge-gap"
                    if card.risk_level == "high"
                    else ("badge-warn" if card.risk_level == "medium" else "badge-pass")
                )
                claim_title_default = (
                    "權利要求 1"
                    if lang == "zh-HK"
                    else ("权利要求 1" if lang == "zh" else "Claim 1")
                )
                claim_cards_html.append(
                    f"<div class='claim-card'>"
                    f"<div class='audit-card-head'><h4>{_esc(card.patent_number or claim_title_default)} — {_esc(card.assignee or _lbl('unknown_label', lang))}</h4>"
                    f"<span class='badge {risk_cls}'>{_esc(_lbl('risk_label', lang))}{_esc(colon)}{_esc(_format_risk_level(card.risk_level, lang))}</span></div>"
                    f"<p><strong>{_esc(_lbl('bounds_label', lang))}{_esc(colon)}</strong>{_esc_chem(item_sep.join(card.core_composition_bounds) or na_str)}</p>"
                    f"<p><strong>{_esc(_lbl('ranges_label', lang))}{_esc(colon)}</strong>{_esc_chem(item_sep.join(card.numerical_ranges_claimed) or na_str)}</p>"
                    f"<p><strong>{_esc(_lbl('whitespace_label', lang))}{_esc(colon)}</strong>{_esc_chem(item_sep.join(card.whitespace_opportunities) or na_str)}</p>"
                    f"<p><strong>{_esc(_lbl('design_around_label', lang))}{_esc(colon)}</strong>{_esc_chem(card.design_around_notes or na_str)}</p>"
                    f"<p><strong>{_esc(_lbl('unverified_label', lang))}{_esc(colon)}</strong>{_esc_chem(item_sep.join(card.unverified_performance_claims) or _lbl('none_label', lang))}</p>"
                    f"</div>"
                )
            patent_parts.append(f"<h3>{_esc(_lbl('claim1_html_heading', lang))}</h3>" + "".join(claim_cards_html))
        patent_html = "".join(patent_parts)
    else:
        patent_html = f"<p class='muted'>{_esc(_lbl('no_patents', lang))}</p>"

    # Build Tab 4 Scenario Fit HTML with inline visual bar charts
    if payload.scenario_matches:
        sc_cards: List[str] = []
        for sm in payload.scenario_matches:
            bar_color = _fit_bar_color(sm.fit_level)
            strengths_li = "".join(f"<li>{_esc_chem(s)}</li>" for s in sm.strengths) or "<li>—</li>"
            blockers_li = "".join(f"<li>{_esc_chem(b)}</li>" for b in sm.blockers) or "<li>—</li>"
            sc_cards.append(
                f"<div class='scenario-card'>"
                f"<div class='scenario-head'>"
                f"<h3>{_esc(sm.scenario_label)}</h3>"
                f"<span class='score-pill' style='background:{bar_color};'>{sm.fit_score:.1f}/100 &middot; {_esc(_format_fit_level(sm.fit_level, lang))}</span>"
                f"</div>"
                f"<div class='bar-track'><div class='bar-fill' style='width:{sm.fit_score:.1f}%;background:{bar_color};'></div></div>"
                f"<div class='two-col'>"
                f"<div><strong>{_esc(_lbl('strengths_label', lang))}</strong><ul>{strengths_li}</ul></div>"
                f"<div><strong>{_esc(_lbl('blockers_label', lang))}</strong><ul>{blockers_li}</ul></div>"
                f"</div>"
                f"<p class='next-action'><strong>{_esc(_lbl('next_action_label', lang))}{_esc(colon)}</strong>{_esc_chem(sm.recommended_next_action or '—')}</p>"
                f"</div>"
            )
        scenario_html = "<div class='scenario-grid'>" + "".join(sc_cards) + "</div>"
    else:
        scenario_html = f"<p class='muted'>{_esc(_lbl('no_scenarios', lang))}</p>"

    # Build Tab 4 3-Stage Go/No-Go Roadmap HTML (interactive stage filter)
    if payload.validation_roadmap is not None and payload.validation_roadmap.all_gates():
        rm_trs: List[str] = []
        for g in payload.validation_roadmap.all_gates():
            stage_pill_txt = f"S{g.stage_number}"
            rm_trs.append(
                f"<tr class='gate-row' data-stage='{g.stage_number}'>"
                f"<td><strong>{_esc(g.gate_id)}</strong></td>"
                f"<td><span class='stage-pill stage-{g.stage_number}'>{_esc(stage_pill_txt)}</span></td>"
                f"<td>{_esc_chem(g.test_objective)}</td>"
                f"<td>{_esc_chem(g.target_metric)}</td>"
                f"<td>{_esc_chem(g.go_criterion)}</td>"
                f"<td>{_esc_chem(g.no_go_trigger)}</td>"
                f"<td>{_esc_chem(g.linked_gap_or_omission or _lbl('baseline_short', lang))}</td>"
                f"<td class='num'>{_esc(g.estimated_duration_weeks or '—')}</td>"
                f"</tr>"
            )
        stage_prefix = _esc(_lbl("stage_prefix", lang))
        roadmap_html = (
            f"<div class='filter-bar' role='group' aria-label='{_esc(_lbl('stage_filter_aria', lang))}'>"
            f"<button class='filter-btn active' onclick=\"filterStage('all', this)\">{_esc(_lbl('all_stages', lang))}</button>"
            f"<button class='filter-btn' onclick=\"filterStage('1', this)\">{stage_prefix} 1</button>"
            f"<button class='filter-btn' onclick=\"filterStage('2', this)\">{stage_prefix} 2</button>"
            f"<button class='filter-btn' onclick=\"filterStage('3', this)\">{stage_prefix} 3</button>"
            "</div>"
            "<table><thead><tr>"
            f"<th>{_esc(_lbl('th_gate', lang))}</th>"
            f"<th>{_esc(_lbl('th_stage', lang))}</th>"
            f"<th>{_esc(_lbl('th_objective', lang))}</th>"
            f"<th>{_esc(_lbl('th_target_metric', lang))}</th>"
            f"<th>{_esc(_lbl('th_go', lang))}</th>"
            f"<th>{_esc(_lbl('th_nogo', lang))}</th>"
            f"<th>{_esc(_lbl('th_linked_html', lang))}</th>"
            f"<th>{_esc(_lbl('th_wks', lang))}</th>"
            "</tr></thead><tbody>" + "".join(rm_trs) + "</tbody></table>"
        )
    else:
        roadmap_html = f"<p class='muted'>{_esc(_lbl('no_roadmap', lang))}</p>"

    readiness_disp = f"{kpis['avg_readiness']:.1f}/100" if kpis["avg_readiness"] is not None else na_str
    if top_sc:
        top_sc_short = (
            f"{top_sc.scenario_label}（{top_sc.fit_score:.0f}）"
            if lang in ("zh", "zh-HK")
            else f"{top_sc.scenario_label} ({top_sc.fit_score:.0f})"
        )
    else:
        top_sc_short = na_str
    html_lang = "zh-HK" if lang == "zh-HK" else ("zh-CN" if lang == "zh" else "en")
    if lang == "zh-HK":
        body_font_family = (
            '-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang HK", '
            '"Microsoft JhengHei", "Noto Sans HK", "Noto Sans CJK HK", sans-serif'
        )
    else:
        body_font_family = (
            '-apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", sans-serif'
        )
    track_disp = _format_track(payload.track, lang)

    return f"""<!DOCTYPE html>
<html lang="{html_lang}">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{_esc_chem(payload.brief_title)}</title>
<style>
  :root {{
    --navy: #0f172a; --brand: #1e3a5f; --accent: #1d4ed8; --bg: #f8fafc;
    --card: #ffffff; --border: #e2e8f0; --muted: #64748b;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; font-family: {body_font_family};
    color: var(--navy); background: var(--bg); line-height: 1.55;
  }}
  .container {{ max-width: 1120px; margin: 0 auto; padding: 24px 20px 60px; }}
  header.hero {{
    background: linear-gradient(135deg, #0f172a 0%, #1e3a5f 100%);
    color: #fff; border-radius: 12px; padding: 26px 28px; margin-bottom: 22px;
  }}
  header.hero h1 {{ margin: 0 0 6px; font-size: 1.65rem; }}
  header.hero .meta {{ color: #cbd5e1; font-size: 0.9rem; }}
  .toolbar {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 14px; align-items: center; }}
  .toolbar a, .toolbar button {{
    background: rgba(255,255,255,0.14); color: #fff; border: 1px solid rgba(255,255,255,0.28);
    border-radius: 6px; padding: 6px 12px; font-size: 0.85rem; text-decoration: none; cursor: pointer;
  }}
  .toolbar button:hover, .toolbar a:hover {{ background: rgba(255,255,255,0.25); }}
  .callout {{
    background: #eff6ff; border-left: 4px solid #1d4ed8; color: #1e3a8a;
    padding: 12px 16px; border-radius: 6px; font-weight: 600; margin: 14px 0;
  }}
  .kpi-grid {{
    display: grid; grid-template-columns: repeat(auto-fit, minmax(185px, 1fr)); gap: 12px; margin: 16px 0 24px;
  }}
  .kpi {{
    background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px;
  }}
  .kpi .k-label {{ font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); }}
  .kpi .k-val {{ font-size: 1.35rem; font-weight: 700; color: var(--brand); margin-top: 4px; }}
  section.panel {{
    background: var(--card); border: 1px solid var(--border); border-radius: 10px;
    padding: 20px 22px; margin-bottom: 20px;
  }}
  section.panel h2 {{
    margin: 0 0 12px; font-size: 1.2rem; color: var(--brand);
    border-bottom: 2px solid #e2e8f0; padding-bottom: 6px;
  }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.88rem; margin: 10px 0 14px; }}
  th, td {{ border: 1px solid var(--border); padding: 8px 10px; text-align: left; vertical-align: top; }}
  th {{ background: #1e3a5f; color: #fff; font-weight: 600; }}
  tbody tr:nth-child(even) {{ background: #f8fafc; }}
  td.num {{ text-align: right; white-space: nowrap; }}
  .subtext {{ color: var(--muted); font-size: 0.8rem; margin-top: 2px; }}
  .muted {{ color: var(--muted); font-style: italic; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.78rem; font-weight: 600; }}
  .badge-pass {{ background: #dcfce7; color: #166534; }}
  .badge-warn {{ background: #fef3c7; color: #92400e; }}
  .badge-omit {{ background: #ffedd5; color: #9a3412; }}
  .badge-gap {{ background: #fee2e2; color: #991b1b; }}
  .badge-na {{ background: #e2e8f0; color: #475569; }}
  .chip {{ display: inline-block; padding: 2px 7px; border-radius: 4px; font-size: 0.76rem; background: #f1f5f9; color: #334155; }}
  .chip-derived {{ background: #dbeafe; color: #1e40af; font-weight: 600; }}
  .formula code {{ background: #f1f5f9; padding: 2px 5px; border-radius: 4px; font-size: 0.8rem; }}
  .quote-box summary {{ cursor: pointer; color: var(--accent); font-size: 0.8rem; margin-top: 4px; }}
  .quote-box blockquote {{ margin: 4px 0 0; padding: 6px 10px; background: #f8fafc; border-left: 3px solid #94a3b8; font-size: 0.82rem; }}
  .audit-card, .claim-card, .scenario-card {{
    border: 1px solid var(--border); border-radius: 8px; padding: 14px 16px; margin-bottom: 14px; background: #fff;
  }}
  .audit-card-head, .scenario-head {{ display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }}
  .audit-card-head h3, .audit-card-head h4, .scenario-head h3 {{ margin: 0; font-size: 1rem; }}
  .audit-meta {{ color: var(--muted); font-size: 0.84rem; margin: 6px 0 8px; }}
  .score-pill {{ background: #1e3a5f; color: #fff; padding: 3px 10px; border-radius: 999px; font-size: 0.8rem; font-weight: 600; }}
  .scenario-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); gap: 14px; }}
  .bar-track {{ height: 10px; background: #e2e8f0; border-radius: 999px; overflow: hidden; margin: 10px 0 12px; }}
  .bar-fill {{ height: 100%; border-radius: 999px; }}
  .two-col {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; font-size: 0.86rem; }}
  .two-col ul {{ margin: 4px 0 0; padding-left: 18px; }}
  .next-action {{ margin: 10px 0 0; padding-top: 8px; border-top: 1px dashed var(--border); font-size: 0.85rem; }}
  .filter-bar {{ display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 12px; }}
  .filter-btn {{
    background: #f1f5f9; border: 1px solid #cbd5e1; color: #1e293b; border-radius: 6px;
    padding: 5px 11px; font-size: 0.82rem; cursor: pointer;
  }}
  .filter-btn.active {{ background: #1e3a5f; color: #fff; border-color: #1e3a5f; }}
  .stage-pill {{ display: inline-block; padding: 2px 8px; border-radius: 6px; font-weight: 700; font-size: 0.78rem; color: #fff; }}
  .stage-1 {{ background: #2563eb; }}
  .stage-2 {{ background: #7c3aed; }}
  .stage-3 {{ background: #0f766e; }}
  @media print {{
    * {{ -webkit-print-color-adjust: exact; print-color-adjust: exact; }}
    body {{ background: #fff; }}
    .toolbar, .filter-bar {{ display: none !important; }}
    section.panel {{ box-shadow: none; }}
    .kpi, .audit-card, .claim-card, .scenario-card, tr {{ break-inside: avoid; page-break-inside: avoid; }}
    thead {{ display: table-header-group; }}
  }}
</style>
</head>
<body>
<div class="container">
  <header class="hero">
    <h1>{_esc_chem(payload.brief_title)}</h1>
    <div class="meta">
      {_esc(_lbl("subtitle", lang))} &middot; {_esc(_lbl("meta_track", lang))}{_esc(colon)}<strong>{_esc(track_disp)}</strong> &middot;
      {_esc(_lbl("meta_generated", lang))}{_esc(colon)}{_esc(gen_ts)}
    </div>
    <nav class="toolbar">
      <a href="#exec">{_esc(_lbl("nav_exec", lang))}</a>
      <a href="#literature">{_esc(_lbl("nav_lit", lang))}</a>
      <a href="#audit">{_esc(_lbl("nav_audit", lang))}</a>
      <a href="#patents">{_esc(_lbl("nav_patents", lang))}</a>
      <a href="#scenarios">{_esc(_lbl("nav_scenarios", lang))}</a>
      <a href="#roadmap">{_esc(_lbl("nav_roadmap", lang))}</a>
      <button type="button" onclick="window.print()">{_esc(_lbl("print_btn", lang))}</button>
    </nav>
  </header>

  <section id="exec" class="panel">
    <h2>{_esc(_lbl("sec_exec", lang))}</h2>
    <div class="callout">{_esc(_lbl("decision_prefix", lang))}{_esc(colon)}{_esc_chem(kpis["recommendation"])}</div>
    <p>{_esc_chem(payload.executive_summary)}</p>
    <div class="kpi-grid">
      <div class="kpi"><div class="k-label">{_esc(_lbl("kpi_papers", lang))}</div><div class="k-val">{kpis["paper_count"]}</div></div>
      <div class="kpi"><div class="k-label">{_esc(_lbl("kpi_readiness", lang))}</div><div class="k-val">{_esc(readiness_disp)}</div></div>
      <div class="kpi"><div class="k-label">{_esc(_lbl("kpi_gaps_omits", lang))}</div><div class="k-val">{kpis["total_gaps"]} / {kpis["total_omissions"]}</div></div>
      <div class="kpi"><div class="k-label">{_esc(_lbl("kpi_families", lang))}</div><div class="k-val">{kpis["unique_families"]}</div></div>
      <div class="kpi"><div class="k-label">{_esc(_lbl("kpi_top_scenario", lang))}</div><div class="k-val" style="font-size:1.0rem;">{_esc(top_sc_short)}</div></div>
    </div>
  </section>

  <section id="literature" class="panel">
    <h2>{_esc(_lbl("sec_lit", lang))}</h2>
    {lit_html}
  </section>

  <section id="audit" class="panel">
    <h2>{_esc(_lbl("sec_audit", lang))}</h2>
    {audit_html}
  </section>

  <section id="patents" class="panel">
    <h2>{_esc(_lbl("sec_patents", lang))}</h2>
    {patent_html}
  </section>

  <section id="scenarios" class="panel">
    <h2>{_esc(_lbl("sec_scenarios", lang))}</h2>
    {scenario_html}
  </section>

  <section id="roadmap" class="panel">
    <h2>{_esc(_lbl("sec_roadmap", lang))}</h2>
    {roadmap_html}
  </section>
</div>
<script>
function _setActiveBtn(btn) {{
  if (!btn || !btn.parentElement) return;
  btn.parentElement.querySelectorAll('.filter-btn').forEach(function(b) {{
    b.classList.remove('active');
  }});
  btn.classList.add('active');
}}
function filterStage(stage, btn) {{
  _setActiveBtn(btn);
  document.querySelectorAll('tr.gate-row').forEach(function(row) {{
    row.style.display = (stage === 'all' || row.getAttribute('data-stage') === stage) ? '' : 'none';
  }});
}}
function filterAudit(status, btn) {{
  _setActiveBtn(btn);
  document.querySelectorAll('tr.audit-row').forEach(function(row) {{
    row.style.display = (status === 'all' || row.getAttribute('data-status') === status) ? '' : 'none';
  }});
}}
</script>
</body>
</html>
"""


# =============================================================================
# 4. Standalone Tab 2 Audit Comparison Exports & All-in-One Brief Bundle
# =============================================================================


def generate_audit_comparison_csv(reports: Sequence[RealityAuditReport]) -> str:
    """
    Export Tab 2 side-by-side practical reality audit comparison table as CSV
    with spreadsheet formula-injection neutralization on text cells.
    """
    rows = summarize_audit_comparison_rows(reports)
    output = io.StringIO()
    if not rows:
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(["audit_id", "document_title", "track", "overall_readiness_score"])
        return output.getvalue()

    headers: List[str] = []
    seen: set[str] = set()
    for row in rows:
        for k in row.keys():
            if k not in seen:
                seen.add(k)
                headers.append(k)

    writer = csv.DictWriter(output, fieldnames=headers, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        safe_row = {k: _sanitize_csv_cell(v) for k, v in row.items()}
        writer.writerow(safe_row)
    return output.getvalue()


def generate_audit_comparison_xlsx(
    reports: Sequence[RealityAuditReport],
    lang: str = "en",
) -> bytes:
    """Export Tab 2 side-by-side practical reality audit comparison table as `.xlsx`."""
    norm = _norm_lang(lang)
    sheet_name = (
        "實用化審計對比"
        if norm == "zh-HK"
        else ("实用化审计对比" if norm == "zh" else "Reality_Audit_Comparison")
    )
    dict_rows = summarize_audit_comparison_rows(reports)
    if not dict_rows:
        notice_hdr = "提示" if norm in ("zh", "zh-HK") else "Notice"
        notice_msg = (
            "暫無可用的實用化審計報告。"
            if norm == "zh-HK"
            else ("暂无可用的实用化审计报告。" if norm == "zh" else "No reality audit reports available.")
        )
        return make_multi_sheet_xlsx({sheet_name: [[notice_hdr], [notice_msg]]})

    headers: List[str] = []
    seen: set[str] = set()
    for row in dict_rows:
        for k in row.keys():
            if k not in seen:
                seen.add(k)
                headers.append(k)

    _RAW_AUDIT_COLS = {"audit_id", "paper_id", "track"}
    sheet_rows: List[List[Any]] = [headers]
    for row in dict_rows:
        formatted_row: List[Any] = []
        for h in headers:
            val = row.get(h, "")
            if isinstance(val, str) and h not in _RAW_AUDIT_COLS:
                formatted_row.append(format_chem_text(val))
            else:
                formatted_row.append(val)
        sheet_rows.append(formatted_row)

    return make_multi_sheet_xlsx({sheet_name: sheet_rows})


def export_scouting_brief_bundle(payload: ScoutingBriefPayload) -> Dict[str, Any]:
    """
    1-click convenience generator producing all three Executive Scouting Brief
    formats (`.docx`, `.xlsx`, `.html`) together with sanitized download filenames.
    """
    slug = _slugify_filename(payload.technology_topic, default="li_scout_brief")
    return {
        "docx": generate_scouting_brief_docx(payload),
        "xlsx": generate_scouting_brief_xlsx(payload),
        "html": generate_scouting_brief_html(payload),
        "filenames": {
            "docx": f"{slug}_scouting_brief.docx",
            "xlsx": f"{slug}_feasibility_workbook.xlsx",
            "html": f"{slug}_interactive_brief.html",
        },
    }
