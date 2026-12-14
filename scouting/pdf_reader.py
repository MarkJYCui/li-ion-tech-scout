"""
Table-Aware Scientific PDF Reader for Li-Scout (Tab 2 Backend).

License Hygiene (100% MIT / BSD / Apache-2.0 compatible):
- Primary parser: `pdfplumber` (MIT) for two-column layout reading order & table extraction.
- Fallback parser: `pypdf` (BSD) for robust text & metadata extraction when `pdfplumber`
  is unavailable, raises an error, or produces empty text.
- Text cleaning & de-hyphenation patterns inspired by PaperQA2 (Apache-2.0, Copyright FutureHouse).

Features:
- PaperQA2-style unicode cleaning (control chars, zero-width marks, ligatures, lone surrogates)
- Scientific de-hyphenation preserving stereochemical and battery compound prefixes
- Trailing References / Bibliography / Acknowledgements stripping (without mid-sentence false positives)
- Two-column layout detection and reading-order reconstruction in `pdfplumber`
- Markdown table formatting for structured experimental parameter tables
- Priority Experimental / Methods / Table context selection for long manuscripts
"""

from __future__ import annotations

import io
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

logger = logging.getLogger(__name__)


# =============================================================================
# Lazy Optional Dependency Loaders (Testable via Monkeypatch)
# =============================================================================


def _import_pdfplumber() -> Any:
    """Lazily import `pdfplumber` (MIT primary parser)."""
    try:
        import pdfplumber  # type: ignore[import-not-found]

        return pdfplumber
    except ImportError:
        return None


def _import_pypdf() -> Any:
    """Lazily import `pypdf` (BSD fallback parser)."""
    try:
        import pypdf  # type: ignore[import-not-found]

        return pypdf
    except ImportError:
        return None


# =============================================================================
# Structured Parsed PDF Data Containers
# =============================================================================


@dataclass
class ParsedPage:
    """Cleaned text and extracted tables for a single PDF page."""

    page_number: int
    text: str
    tables: List[List[List[str]]] = field(default_factory=list)
    table_markdowns: List[str] = field(default_factory=list)
    is_two_column: bool = False


@dataclass
class ParsedPDFDocument:
    """Complete parsed manuscript output from `read_pdf`."""

    text: str
    raw_text: str
    pages: List[ParsedPage] = field(default_factory=list)
    tables: List[str] = field(default_factory=list)
    page_count: int = 0
    parser_backend: str = "pypdf"
    references_stripped: bool = False
    metadata: Dict[str, Optional[str]] = field(default_factory=dict)
    source_filename: Optional[str] = None
    warnings: List[str] = field(default_factory=list)


# =============================================================================
# PaperQA2-Style Unicode Cleaning, De-hyphenation & Reference Stripping
# =============================================================================

_LIGATURE_TABLE = str.maketrans(
    {
        "\ufb00": "ff",
        "\ufb01": "fi",
        "\ufb02": "fl",
        "\ufb03": "ffi",
        "\ufb04": "ffl",
        "\ufb05": "ft",
        "\ufb06": "st",
    }
)

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff\u00ad]")
_EXOTIC_SPACE_RE = re.compile(r"[\u00a0\u2000-\u200a\u202f\u205f]")
_HYPHEN_WRAP_RE = re.compile(r"\b([A-Za-z]+)-[\t ]*\r?\n[\t ]*([A-Za-z]+)\b")
_PAGE_MARKER_RE = re.compile(r"(?m)^[ \t]*\[Page\s+\d+\][ \t]*$")
_HEADING_NUMBER_RE = re.compile(r"^[ \t]*(\d+(?:\.\d+)*)\.?\s+")

_PDFPLUMBER_X_TOLERANCE: float = 1.1
_PDFPLUMBER_Y_TOLERANCE: float = 3.0

_STEREO_SINGLE_LETTERS = frozenset({"D", "L", "R", "S", "E", "Z", "N", "O", "p", "m", "o"})
_PRESERVED_HYPHEN_PREFIXES = frozenset(
    {
        "in",
        "ex",
        "quasi",
        "semi",
        "all",
        "li",
        "na",
        "zn",
        "si",
        "multi",
        "single",
        "mono",
        "co",
        "non",
        "self",
        "cross",
        "sub",
        "high",
        "low",
        "wide",
        "long",
        "fast",
        "solid",
        "gel",
        "anode",
        "cathode",
        "zero",
        "full",
        "half",
        "room",
        "ultra",
        "micro",
        "nano",
        "pre",
        "post",
        "anti",
        "two",
        "three",
        "first",
        "next",
        "flame",
        "fire",
        "cold",
        "rate",
        "mass",
        "coin",
        "pouch",
        "scale",
        "free",
        "rich",
        "poor",
    }
)

_TRAILING_SECTION_HEADING_RE = re.compile(
    r"(?im)^[ \t]*(?:(?:\d+(?:\.\d+)*|[IVX]+)\.?\s+)?"
    r"(?:(?:References|Bibliography|Literature\s+Cited|Notes\s+and\s+references|"
    r"Online\s+content|Acknowledgements|Acknowledgments)"
    r"(?:[ \t]*:?[ \t]*$|[ \t]+\[1\])|"
    r"(?:Acknowledgements|Acknowledgments)[ \t]+(?:This|We|The|Financial|Funding|Support)\b)"
)

_METHODS_HEADING_RE = re.compile(
    r"(?im)^[ \t]*(?:(?:\d+(?:\.\d+)*|[IVX]+)\.?\s+)?"
    r"(?:Methods|Experimental(?:\s+(?:Section|Methods|Procedures?|Details?))?|"
    r"Materials\s+and\s+Methods|Cell\s+(?:Fabrication|Assembly)|Electrochemical\s+(?:Testing|Measurements?))"
    r"[ \t]*:?[ \t]*$"
)

_PRIORITY_SECTION_HEADING_RE = re.compile(
    r"(?im)^[ \t]*(?:(?:\d+(?:\.\d+)*|[IVX]+)\.?\s+)?"
    r"(?:Experimental(?:\s+(?:Section|Methods|Procedures?|Details?))?|"
    r"Methods|Materials\s+and\s+Methods|Cell\s+(?:Fabrication|Assembly|Preparation)|"
    r"Electrode\s+Preparation|Electrolyte\s+Preparation|"
    r"Electrochemical\s+(?:Testing|Measurements?|Characterization|Performance))"
    r"[ \t]*:?[ \t]*$"
)

_GENERIC_SECTION_HEADING_RE = re.compile(
    r"(?m)^[ \t]*(?:\[Page\s+\d+\]|(?:\d+(?:\.\d+)*|[IVX]+)\.?\s+[A-Z][A-Za-z0-9 ,/\-]{2,60}|"
    r"(?:Abstract|Introduction|Results(?:\s+and\s+Discussion)?|Discussion|Conclusions?|"
    r"Experimental(?:\s+Section)?|Methods|References|Acknowledgements?))[ \t]*:?[ \t]*$"
)

_MARKDOWN_TABLE_BLOCK_RE = re.compile(
    r"(?m)(?:^\|[^\n]+\|\s*\n^\|[ \t:\-|]+\|\s*\n(?:^\|[^\n]+\|\s*\n?)+)"
)


def clean_invalid_unicode(text: str) -> str:
    """
    PaperQA2-style scientific PDF unicode cleaner.

    - Expands standard PDF ligatures (fi, fl, ff, ffi, ffl)
    - Normalizes non-breaking spaces to ASCII spaces
    - Removes non-printable ASCII/C1 control codes (preserving \\n, \\t, \\r)
    - Removes zero-width spaces, BOM, and soft hyphens
    - Strips lone UTF-16 surrogates safely while keeping scientific symbols (µ, °, ±, −, ², ⁺)
    """
    if not text:
        return ""
    cleaned = text.translate(_LIGATURE_TABLE)
    cleaned = _EXOTIC_SPACE_RE.sub(" ", cleaned)
    cleaned = _CONTROL_CHARS_RE.sub("", cleaned)
    cleaned = _ZERO_WIDTH_RE.sub("", cleaned)
    return cleaned.encode("utf-8", "ignore").decode("utf-8", "ignore")


def dehyphenate_scientific_text(text: str) -> str:
    """
    Rejoin words hyphenated across PDF line breaks while preserving genuine
    stereochemical (D-sorbitol, L-proline) and battery hyphenated prefixes
    (in-situ, quasi-solid, Li-metal, anode-free, multi-layer, sub-zero).
    """
    if not text:
        return ""

    def _replace(match: re.Match[str]) -> str:
        left = match.group(1)
        right = match.group(2)
        if left in _STEREO_SINGLE_LETTERS or left.lower() in _PRESERVED_HYPHEN_PREFIXES:
            return f"{left}-{right}"
        return f"{left}{right}"

    return _HYPHEN_WRAP_RE.sub(_replace, text)


def strip_references_section(text: str) -> str:
    """
    Strip trailing References / Bibliography / Acknowledgements sections from
    manuscript text to save ~20–30% tokens and prevent false-positive citation hits.

    Avoids matching the word 'references' mid-sentence. If a Nature-style standalone
    Methods/Experimental section follows References, preserves that section while
    excising the reference block.
    """
    if not text:
        return ""

    matches = list(_TRAILING_SECTION_HEADING_RE.finditer(text))
    if not matches:
        return text

    # Prefer the earliest genuine trailing References/Bibliography/Acknowledgements heading
    first_match = matches[0]
    head = text[: first_match.start()].rstrip()
    tail = text[first_match.end() :]

    # Preserve post-References Methods section (common in Nature Energy / Nature family PDFs)
    methods_match = _METHODS_HEADING_RE.search(tail)
    if methods_match:
        preceding_pages = list(_PAGE_MARKER_RE.finditer(tail[: methods_match.start()]))
        page_prefix = f"{preceding_pages[-1].group(0).strip()}\n" if preceding_pages else ""

        methods_tail = tail[methods_match.start() :]
        # Strip any second References/Acknowledgements after Methods
        second_ref = _TRAILING_SECTION_HEADING_RE.search(methods_tail)
        if second_ref:
            methods_tail = methods_tail[: second_ref.start()].rstrip()
            # Drop any orphan trailing [Page N] marker left immediately before the stripped section
            methods_tail = re.sub(r"(?:\r?\n[ \t]*\[Page\s+\d+\][ \t]*)+$", "", methods_tail).rstrip()
        if methods_tail.strip():
            return f"{head}\n\n{page_prefix}{methods_tail.strip()}".strip()

    return head


# =============================================================================
# Markdown Table Formatting & Two-Column Layout Reconstruction
# =============================================================================


def format_table_as_markdown(table: Sequence[Sequence[Optional[str]]]) -> str:
    """
    Format a 2D table extracted by `pdfplumber` into a clean Markdown pipe table.
    Returns an empty string for empty or degenerate single-cell/single-row tables.
    """
    if not table:
        return ""

    cleaned_rows: List[List[str]] = []
    max_cols = 0
    for raw_row in table:
        if not raw_row:
            continue
        row = []
        for cell in raw_row:
            if cell is None:
                row.append("")
            else:
                cell_str = clean_invalid_unicode(str(cell))
                cell_str = re.sub(r"\s+", " ", cell_str).strip().replace("|", "\\|")
                row.append(cell_str)
        if any(c != "" for c in row):
            cleaned_rows.append(row)
            max_cols = max(max_cols, len(row))

    if len(cleaned_rows) < 2 or max_cols < 2:
        return ""

    normalized_rows = [row + [""] * (max_cols - len(row)) for row in cleaned_rows]
    header = normalized_rows[0]
    separator = ["---"] * max_cols
    body = normalized_rows[1:]

    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(separator) + " |",
    ]
    for row in body:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _word_vertical_bounds(word: Dict[str, Any], default_height: float = 8.0) -> Tuple[float, float]:
    """Return `(top, bottom)` for a pdfplumber word dict, synthesizing a safe height if missing."""
    top = float(word["top"])
    raw_bottom = word.get("bottom")
    if raw_bottom is not None:
        bottom = float(raw_bottom)
        if bottom > top:
            return top, bottom
    return top, top + default_height


def _filter_upright_page(page: Any) -> Any:
    """Return a filtered pdfplumber page excluding rotated non-upright characters."""
    if hasattr(page, "filter"):
        try:
            return page.filter(
                lambda obj: obj.get("object_type") != "char" or obj.get("upright", True)
            )
        except Exception:
            return page
    return page


def _group_words_into_lines(
    words: Sequence[Dict[str, Any]],
    *,
    y_tolerance: float = 4.0,
    min_vertical_overlap_ratio: float = 0.35,
) -> List[List[Dict[str, Any]]]:
    """
    Cluster pdfplumber word boxes into horizontal text lines sorted top-to-bottom.

    Associates subscript and superscript glyphs with their host line via vertical
    overlap against the line's main-body vertical band so chemical formulas and units
    (e.g. `Li7La3Zr2O12`, `mS cm−1`, `Li+`) remain inline instead of splitting onto
    separate trailing lines.
    """
    valid_words = [
        w
        for w in words
        if isinstance(w, dict)
        and str(w.get("text", "")).strip()
        and w.get("x0") is not None
        and w.get("x1") is not None
        and w.get("top") is not None
        and w.get("upright", True) is not False
    ]
    if not valid_words:
        return []

    sorted_words = sorted(valid_words, key=lambda w: (float(w["top"]), float(w["x0"])))
    # Each cluster: (words_list, anchor_top, anchor_bottom, anchor_max_height)
    clusters: List[Tuple[List[Dict[str, Any]], float, float, float]] = []

    for word in sorted_words:
        w_top, w_bottom = _word_vertical_bounds(word)
        w_height = max(w_bottom - w_top, 1.0)

        best_idx: Optional[int] = None
        best_score: float = -1.0

        # Check recent clusters in reverse order (words are sorted by top)
        start_idx = max(0, len(clusters) - 3)
        for idx in range(len(clusters) - 1, start_idx - 1, -1):
            _, a_top, a_bottom, _ = clusters[idx]
            a_height = max(a_bottom - a_top, 1.0)
            overlap = min(w_bottom, a_bottom) - max(w_top, a_top)
            min_h = max(min(w_height, a_height), 1.0)
            overlap_ratio = overlap / min_h

            top_diff = abs(w_top - a_top)
            same_baseline = top_diff <= y_tolerance
            vertical_match = (
                overlap > 0.0
                and overlap_ratio >= min_vertical_overlap_ratio
                and top_diff <= max(a_height, w_height) * 0.85
            )
            if same_baseline or vertical_match:
                score = (
                    overlap_ratio
                    if overlap > 0.0
                    else (1.0 - top_diff / max(y_tolerance + 1.0, 1.0))
                )
                if score > best_score:
                    best_score = score
                    best_idx = idx

        if best_idx is not None:
            c_words, a_top, a_bottom, a_max_h = clusters[best_idx]
            c_words.append(word)
            # Anchor the band to main-body height glyphs so superscripts/subscripts do not drift lines
            if w_height > a_max_h * 1.15:
                clusters[best_idx] = (c_words, w_top, w_bottom, w_height)
            elif w_height >= a_max_h * 0.85:
                main_bounds = [
                    _word_vertical_bounds(cw)
                    for cw in c_words
                    if (_word_vertical_bounds(cw)[1] - _word_vertical_bounds(cw)[0]) >= a_max_h * 0.85
                ]
                if main_bounds:
                    med_top = sorted(t for t, _ in main_bounds)[len(main_bounds) // 2]
                    med_bottom = sorted(b for _, b in main_bounds)[len(main_bounds) // 2]
                    clusters[best_idx] = (c_words, med_top, med_bottom, max(a_max_h, w_height))
        else:
            clusters.append(([word], w_top, w_bottom, w_height))

    clusters.sort(key=lambda item: (item[1], min(float(w["x0"]) for w in item[0])))
    lines: List[List[Dict[str, Any]]] = []
    for c_words, _, _, _ in clusters:
        c_words.sort(key=lambda w: float(w["x0"]))
        lines.append(c_words)
    return lines


def _join_line_words(line: Sequence[Dict[str, Any]]) -> str:
    """
    Join horizontally sorted words on a line, keeping directly touching subscript/superscript
    tokens inline (e.g. `Li7La3Zr2O12`, `mS cm−1`, `Li+`) without spurious spaces.
    """
    if not line:
        return ""
    parts: List[str] = [str(line[0]["text"]).strip()]
    for prev_w, curr_w in zip(line, line[1:]):
        curr_txt = str(curr_w["text"]).strip()
        if not curr_txt:
            continue
        x_gap = float(curr_w["x0"]) - float(prev_w["x1"])
        p_top, p_bot = _word_vertical_bounds(prev_w)
        c_top, c_bot = _word_vertical_bounds(curr_w)
        p_h = p_bot - p_top
        c_h = c_bot - c_top

        # Keep a space between a subscript and a following citation superscript
        is_sub_to_sup = (p_top > c_top + 2.5) and (p_bot > c_bot + 2.5)
        is_script_transition = (
            abs(p_h - c_h) >= 1.5
            or abs(p_top - c_top) >= 1.2
            or abs(p_bot - c_bot) >= 1.2
        )
        if x_gap <= 0.6 and is_script_transition and not is_sub_to_sup:
            parts.append(curr_txt)
        elif x_gap <= 0.15 and not is_sub_to_sup:
            parts.append(curr_txt)
        else:
            parts.append(" " + curr_txt)
    return "".join(parts).strip()


def _detect_two_column_gutter(
    prose_words: Sequence[Dict[str, Any]],
    page_width: float,
) -> Tuple[float, float]:
    """
    Dynamically detect the inter-column gutter center around `0.42–0.58 * page_width`
    with a journal-realistic minimum gap (`max(8.0, page_width * 0.015)`).

    Handles Nature / Nature Communications (~11–18 pt) and slightly shifted gutters
    centered around ~0.504 * page_width.
    """
    gutter_min_gap = max(8.0, page_width * 0.015)
    half_gap = gutter_min_gap / 2.0
    mid_x = page_width / 2.0

    search_min = page_width * 0.42
    search_max = page_width * 0.58
    step = 0.5
    steps = max(1, int(round((search_max - search_min) / step)))
    candidates = [search_min + i * step for i in range(steps + 1)]
    if search_min <= mid_x <= search_max and all(abs(c - mid_x) > 1e-6 for c in candidates):
        candidates.append(mid_x)
        candidates.sort()

    spans = [(float(w["x0"]), float(w["x1"])) for w in prose_words]
    cross_counts = [
        sum(1 for x0, x1 in spans if x0 < (x + half_gap) and x1 > (x - half_gap))
        for x in candidates
    ]
    min_cross = min(cross_counts)

    # Locate the widest contiguous low-crossing valley (<= min_cross + 1)
    threshold = min_cross + 1
    best_start = 0
    best_end = 0
    best_len = -1
    i = 0
    n = len(candidates)
    while i < n:
        if cross_counts[i] <= threshold:
            j = i
            while j + 1 < n and cross_counts[j + 1] <= threshold:
                j += 1
            run_len = j - i
            cand_mid = (candidates[i] + candidates[j]) / 2.0
            best_mid = (candidates[best_start] + candidates[best_end]) / 2.0
            if run_len > best_len or (
                run_len == best_len and abs(cand_mid - mid_x) < abs(best_mid - mid_x)
            ):
                best_len = run_len
                best_start = i
                best_end = j
            i = j + 1
        else:
            i += 1

    strict_in_run = [
        candidates[k]
        for k in range(best_start, best_end + 1)
        if cross_counts[k] == min_cross
    ]
    run_width = candidates[best_end] - candidates[best_start]
    if strict_in_run and run_width <= max(gutter_min_gap, 16.0):
        gutter_x = (strict_in_run[0] + strict_in_run[-1]) / 2.0
    else:
        gutter_x = (candidates[best_start] + candidates[best_end]) / 2.0
    return gutter_x, gutter_min_gap


def _word_in_bboxes(
    word: Dict[str, Any],
    bboxes: Sequence[Tuple[float, float, float, float]],
    *,
    margin: float = 1.5,
) -> bool:
    """Return True if a pdfplumber word center lies inside any detected table bbox."""
    if not bboxes:
        return False
    x0 = float(word.get("x0", 0.0))
    x1 = float(word.get("x1", 0.0))
    top = float(word.get("top", 0.0))
    bottom = float(word.get("bottom", top))
    cx = (x0 + x1) / 2.0
    cy = (top + bottom) / 2.0
    for bx0, btop, bx1, bbottom in bboxes:
        if (bx0 - margin) <= cx <= (bx1 + margin) and (btop - margin) <= cy <= (bbottom + margin):
            return True
    return False


def _extract_pdfplumber_page_text_with_columns(
    page: Any,
    *,
    table_bboxes: Sequence[Tuple[float, float, float, float]] = (),
) -> Tuple[str, bool]:
    """
    Extract text from a `pdfplumber` page with automatic two-column layout detection
    and column-first reading order reconstruction (header -> left col -> right col -> footer).

    Filters rotated non-upright figure-axis characters, dynamically locates narrow journal
    gutters (e.g. Nature / Nature Communications ~11–18 pt), tunes `x_tolerance` to avoid
    glued words, and keeps subscript/superscript glyphs aligned with their host lines.
    """
    page_width = float(getattr(page, "width", 0.0) or 0.0)
    upright_page = _filter_upright_page(page)

    words: List[Dict[str, Any]] = []
    if hasattr(upright_page, "extract_words"):
        try:
            words = (
                upright_page.extract_words(
                    x_tolerance=_PDFPLUMBER_X_TOLERANCE,
                    y_tolerance=_PDFPLUMBER_Y_TOLERANCE,
                )
                or []
            )
        except TypeError:
            words = upright_page.extract_words() or []
        except Exception:
            words = []

    upright_words = [
        w
        for w in words
        if isinstance(w, dict)
        and str(w.get("text", "")).strip()
        and w.get("x0") is not None
        and w.get("x1") is not None
        and w.get("top") is not None
        and w.get("upright", True) is not False
    ]
    prose_words = (
        [w for w in upright_words if not _word_in_bboxes(w, table_bboxes)]
        if table_bboxes
        else upright_words
    )

    if page_width <= 0.0 or len(prose_words) < 8:
        raw_text = ""
        if hasattr(upright_page, "extract_text"):
            try:
                raw_text = (
                    upright_page.extract_text(
                        x_tolerance=_PDFPLUMBER_X_TOLERANCE,
                        y_tolerance=_PDFPLUMBER_Y_TOLERANCE,
                    )
                    or ""
                )
            except TypeError:
                raw_text = upright_page.extract_text() or ""
        return raw_text, False

    gutter_x, gutter_min_gap = _detect_two_column_gutter(prose_words, page_width)

    # First pass: detect full-width bands using tight baseline rows so offset left/right
    # columns cannot chain together across the gutter.
    tight_rows = _group_words_into_lines(
        prose_words,
        y_tolerance=3.0,
        min_vertical_overlap_ratio=0.95,
    )
    full_width_bands: List[Tuple[float, float]] = []
    for row in tight_rows:
        crosses_gutter = any(
            float(w["x0"]) < (gutter_x - 2.0) and float(w["x1"]) > (gutter_x + 2.0)
            for w in row
        )
        left_w = [w for w in row if ((float(w["x0"]) + float(w["x1"])) / 2.0) < gutter_x]
        right_w = [w for w in row if ((float(w["x0"]) + float(w["x1"])) / 2.0) >= gutter_x]
        is_full_width = crosses_gutter
        if not is_full_width and left_w and right_w:
            max_left_x1 = max(float(w["x1"]) for w in left_w)
            min_right_x0 = min(float(w["x0"]) for w in right_w)
            if (min_right_x0 - max_left_x1) < gutter_min_gap:
                is_full_width = True
        if is_full_width:
            bounds = [_word_vertical_bounds(w) for w in row]
            max_h = max(b - t for t, b in bounds)
            main_bounds = [(t, b) for t, b in bounds if (b - t) >= max_h * 0.75] or bounds
            band_top = min(t for t, _ in main_bounds)
            band_bottom = max(b for _, b in main_bounds)
            full_width_bands.append((band_top, band_bottom))

    # Partition words into disjoint full-width, left-column, and right-column sets before
    # subscript/superscript-aware line grouping so columns never cross-contaminate.
    full_width_words: List[Dict[str, Any]] = []
    left_col_words: List[Dict[str, Any]] = []
    right_col_words: List[Dict[str, Any]] = []

    for word in prose_words:
        w_top, w_bot = _word_vertical_bounds(word)
        w_h = max(w_bot - w_top, 1.0)
        in_full_width = False
        for b_top, b_bot in full_width_bands:
            overlap = min(w_bot, b_bot) - max(w_top, b_top)
            min_h = max(min(w_h, b_bot - b_top), 1.0)
            if overlap > 0.0 and (overlap / min_h) >= 0.35:
                in_full_width = True
                break
        if in_full_width:
            full_width_words.append(word)
        elif ((float(word["x0"]) + float(word["x1"])) / 2.0) < gutter_x:
            left_col_words.append(word)
        else:
            right_col_words.append(word)

    fw_grouped = _group_words_into_lines(full_width_words, y_tolerance=3.5)
    left_grouped = _group_words_into_lines(left_col_words, y_tolerance=3.5)
    right_grouped = _group_words_into_lines(right_col_words, y_tolerance=3.5)

    full_width_lines: List[Tuple[float, str]] = [
        (min(float(w["top"]) for w in ln), _join_line_words(ln)) for ln in fw_grouped
    ]
    left_lines: List[Tuple[float, str]] = [
        (min(float(w["top"]) for w in ln), _join_line_words(ln)) for ln in left_grouped
    ]
    right_lines: List[Tuple[float, str]] = [
        (min(float(w["top"]) for w in ln), _join_line_words(ln)) for ln in right_grouped
    ]

    right_tops = [t for t, _ in right_lines]
    paired_line_count = sum(
        1 for l_top, _ in left_lines if any(abs(l_top - r_top) <= 10.0 for r_top in right_tops)
    )

    is_two_column = len(left_lines) >= 3 and len(right_lines) >= 3 and paired_line_count >= 2
    if not is_two_column:
        native_text = ""
        if hasattr(upright_page, "extract_text"):
            try:
                native_text = (
                    upright_page.extract_text(
                        x_tolerance=_PDFPLUMBER_X_TOLERANCE,
                        y_tolerance=_PDFPLUMBER_Y_TOLERANCE,
                    )
                    or ""
                )
            except TypeError:
                native_text = upright_page.extract_text() or ""
        if native_text.strip():
            return native_text, False
        fallback_lines = _group_words_into_lines(prose_words, y_tolerance=3.5)
        ordered = [_join_line_words(line) for line in fallback_lines]
        return "\n".join(ordered), False

    col_tops = [t for t, _ in left_lines] + [t for t, _ in right_lines]
    min_col_top = min(col_tops)
    max_col_top = max(col_tops)

    top_headers = [txt for t, txt in sorted(full_width_lines) if t < min_col_top]
    mid_or_bottom_full = [txt for t, txt in sorted(full_width_lines) if t >= min_col_top and t <= max_col_top]
    footers = [txt for t, txt in sorted(full_width_lines) if t > max_col_top]

    blocks: List[str] = []
    if top_headers:
        blocks.append("\n".join(top_headers))
    blocks.append("\n".join(txt for _, txt in sorted(left_lines)))
    blocks.append("\n".join(txt for _, txt in sorted(right_lines)))
    if mid_or_bottom_full:
        blocks.append("\n".join(mid_or_bottom_full))
    if footers:
        blocks.append("\n".join(footers))

    return "\n\n".join(b for b in blocks if b.strip()), True


# =============================================================================
# PDF Input Loading & Backend Parsers
# =============================================================================


def _read_source_bytes(
    source: Union[str, os.PathLike[str], bytes, bytearray, Any],
    source_filename: Optional[str] = None,
) -> Tuple[bytes, Optional[str]]:
    """Load raw PDF bytes from a file path, bytes buffer, or stream (e.g. UploadedFile)."""
    resolved_name = source_filename
    if isinstance(source, (str, os.PathLike)):
        path = Path(source)
        if not path.is_file():
            raise FileNotFoundError(f"PDF file not found: {path}")
        if resolved_name is None:
            resolved_name = path.name
        return path.read_bytes(), resolved_name

    if isinstance(source, (bytes, bytearray)):
        return bytes(source), resolved_name

    if hasattr(source, "read"):
        if resolved_name is None:
            raw_name = getattr(source, "name", None)
            if isinstance(raw_name, str) and raw_name.strip():
                resolved_name = os.path.basename(raw_name.strip())
        if hasattr(source, "seek"):
            try:
                source.seek(0)
            except Exception:
                pass
        data = source.read()
        if isinstance(data, bytearray):
            data = bytes(data)
        if not isinstance(data, bytes):
            raise ValueError(f"PDF stream did not return bytes (got {type(data).__name__}).")
        return data, resolved_name

    raise TypeError(f"Unsupported PDF input type: {type(source).__name__}")


def _decode_pdf_meta_value(val: Any) -> str:
    """Decode PDF metadata values safely (handling UTF-16 BOM and UTF-8/latin-1 bytes)."""
    if isinstance(val, (bytes, bytearray)):
        raw = bytes(val)
        if raw.startswith((b"\xfe\xff", b"\xff\xfe")):
            return raw.decode("utf-16", errors="ignore")
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("latin-1", errors="ignore")
    return str(val)


def _extract_meta_field(meta: Any, *keys: str) -> Optional[str]:
    if not meta:
        return None
    for key in keys:
        val = None
        if isinstance(meta, dict):
            val = meta.get(key)
        else:
            val = getattr(meta, key, None)
        if val is not None:
            cleaned = clean_invalid_unicode(_decode_pdf_meta_value(val)).strip()
            if cleaned:
                return cleaned
    return None


def _parse_with_pdfplumber(
    pdf_bytes: bytes,
    *,
    max_pages: Optional[int] = None,
) -> Tuple[List[ParsedPage], Dict[str, Optional[str]]]:
    """Parse PDF pages, two-column layout, and tables using `pdfplumber` (MIT)."""
    pdfplumber = _import_pdfplumber()
    if pdfplumber is None:
        raise ImportError("pdfplumber is not installed.")

    pages_out: List[ParsedPage] = []
    metadata: Dict[str, Optional[str]] = {}

    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        raw_meta = getattr(pdf, "metadata", None) or {}
        metadata = {
            "title": _extract_meta_field(raw_meta, "Title", "/Title", "title"),
            "author": _extract_meta_field(raw_meta, "Author", "/Author", "author"),
            "subject": _extract_meta_field(raw_meta, "Subject", "/Subject", "subject"),
        }
        all_pages = list(getattr(pdf, "pages", []) or [])
        limit = min(len(all_pages), max_pages) if max_pages is not None and max_pages > 0 else len(all_pages)

        for idx in range(limit):
            page = all_pages[idx]

            # Extract tables + bounding boxes first so table cells do not fool 2-column detection
            raw_tables_with_bboxes: List[Tuple[Optional[Tuple[float, float, float, float]], List[List[Optional[str]]]]] = []
            if hasattr(page, "find_tables"):
                try:
                    for tbl_obj in page.find_tables() or []:
                        bbox_raw = getattr(tbl_obj, "bbox", None)
                        bbox: Optional[Tuple[float, float, float, float]] = None
                        if bbox_raw is not None and len(bbox_raw) == 4:
                            bbox = (
                                float(bbox_raw[0]),
                                float(bbox_raw[1]),
                                float(bbox_raw[2]),
                                float(bbox_raw[3]),
                            )
                        rows = tbl_obj.extract() if hasattr(tbl_obj, "extract") else []
                        if rows:
                            raw_tables_with_bboxes.append((bbox, rows))
                except Exception as table_err:
                    logger.debug("pdfplumber find_tables warning on page %d: %s", idx + 1, table_err)
                    raw_tables_with_bboxes = []

            if not raw_tables_with_bboxes and hasattr(page, "extract_tables"):
                try:
                    for rows in page.extract_tables() or []:
                        raw_tables_with_bboxes.append((None, rows))
                except Exception as table_err:
                    logger.debug("pdfplumber table extraction warning on page %d: %s", idx + 1, table_err)

            cleaned_tables: List[List[List[str]]] = []
            table_markdowns: List[str] = []
            table_bboxes: List[Tuple[float, float, float, float]] = []
            for bbox, raw_tbl in raw_tables_with_bboxes:
                md = format_table_as_markdown(raw_tbl)
                if md:
                    table_markdowns.append(md)
                    if bbox is not None:
                        table_bboxes.append(bbox)
                    cleaned_tables.append(
                        [
                            [clean_invalid_unicode(str(c or "")).strip() for c in row]
                            for row in raw_tbl
                            if row
                        ]
                    )

            raw_text, is_two_col = _extract_pdfplumber_page_text_with_columns(
                page,
                table_bboxes=table_bboxes,
            )
            cleaned_text = dehyphenate_scientific_text(clean_invalid_unicode(raw_text)).strip()

            pages_out.append(
                ParsedPage(
                    page_number=idx + 1,
                    text=cleaned_text,
                    tables=cleaned_tables,
                    table_markdowns=table_markdowns,
                    is_two_column=is_two_col,
                )
            )

    return pages_out, metadata


def _parse_with_pypdf(
    pdf_bytes: bytes,
    *,
    max_pages: Optional[int] = None,
) -> Tuple[List[ParsedPage], Dict[str, Optional[str]]]:
    """Parse PDF pages and metadata using `pypdf` (BSD fallback)."""
    pypdf = _import_pypdf()
    if pypdf is None:
        raise ImportError("Neither pdfplumber nor pypdf is installed.")

    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    raw_meta = getattr(reader, "metadata", None) or {}
    metadata = {
        "title": _extract_meta_field(raw_meta, "title", "/Title", "Title"),
        "author": _extract_meta_field(raw_meta, "author", "/Author", "Author"),
        "subject": _extract_meta_field(raw_meta, "subject", "/Subject", "Subject"),
    }

    total_pages = len(reader.pages)
    limit = min(total_pages, max_pages) if max_pages is not None and max_pages > 0 else total_pages

    pages_out: List[ParsedPage] = []
    for idx in range(limit):
        page = reader.pages[idx]
        raw_text = page.extract_text() or ""
        cleaned_text = dehyphenate_scientific_text(clean_invalid_unicode(raw_text)).strip()
        pages_out.append(
            ParsedPage(
                page_number=idx + 1,
                text=cleaned_text,
                tables=[],
                table_markdowns=[],
                is_two_column=False,
            )
        )

    return pages_out, metadata


def _assemble_document_text(
    pages: Sequence[ParsedPage],
    *,
    include_page_markers: bool = True,
) -> Tuple[str, List[str]]:
    """Assemble page text and extracted markdown tables into a unified manuscript string."""
    page_blocks: List[str] = []
    all_tables: List[str] = []

    for page in pages:
        sections: List[str] = []
        if include_page_markers:
            sections.append(f"[Page {page.page_number}]")

        table_blocks: List[str] = []
        for tbl_idx, md_table in enumerate(page.table_markdowns, start=1):
            all_tables.append(md_table)
            table_blocks.append(f"[Table {tbl_idx} — Page {page.page_number}]\n{md_table}")

        # If a page has body text + tables followed by a References/Acknowledgements heading,
        # place extracted tables BEFORE that heading so strip_references_section() preserves them.
        if page.text and table_blocks:
            trailing_match = _TRAILING_SECTION_HEADING_RE.search(page.text)
            if trailing_match and page.text[: trailing_match.start()].strip():
                before_ref = page.text[: trailing_match.start()].rstrip()
                from_ref = page.text[trailing_match.start() :].lstrip()
                sections.append(before_ref)
                sections.extend(table_blocks)
                sections.append(from_ref)
            else:
                sections.append(page.text)
                sections.extend(table_blocks)
        else:
            if page.text:
                sections.append(page.text)
            sections.extend(table_blocks)

        if sections:
            page_blocks.append("\n".join(sections))

    return "\n\n".join(page_blocks).strip(), all_tables


def read_pdf(
    source: Union[str, os.PathLike[str], bytes, bytearray, Any],
    *,
    max_pages: Optional[int] = None,
    strip_references: bool = True,
    include_page_markers: bool = True,
    source_filename: Optional[str] = None,
) -> ParsedPDFDocument:
    """
    Read and clean a scientific PDF using `pdfplumber` (MIT primary, two-column &
    table-aware) with automatic fallback to `pypdf` (BSD).
    """
    pdf_bytes, resolved_name = _read_source_bytes(source, source_filename=source_filename)
    warnings: List[str] = []
    pages: List[ParsedPage] = []
    metadata: Dict[str, Optional[str]] = {}
    backend = "pdfplumber"

    try:
        pages, metadata = _parse_with_pdfplumber(pdf_bytes, max_pages=max_pages)
        has_content = any(p.text or p.table_markdowns for p in pages)
        if not has_content:
            warnings.append("pdfplumber returned empty text; falling back to pypdf.")
            backend = "pypdf"
            pages, metadata = _parse_with_pypdf(pdf_bytes, max_pages=max_pages)
    except Exception as plumber_err:
        warnings.append(f"pdfplumber unavailable or failed ({plumber_err}); falling back to pypdf.")
        backend = "pypdf"
        pages, metadata = _parse_with_pypdf(pdf_bytes, max_pages=max_pages)

    raw_combined, all_tables = _assemble_document_text(
        pages,
        include_page_markers=include_page_markers,
    )

    if strip_references:
        final_text = strip_references_section(raw_combined)
        refs_stripped = len(final_text) < len(raw_combined)
    else:
        final_text = raw_combined
        refs_stripped = False

    return ParsedPDFDocument(
        text=final_text,
        raw_text=raw_combined,
        pages=pages,
        tables=all_tables,
        page_count=len(pages),
        parser_backend=backend,
        references_stripped=refs_stripped,
        metadata=metadata,
        source_filename=resolved_name,
        warnings=warnings,
    )


def extract_text_from_pdf(
    source: Union[str, os.PathLike[str], bytes, bytearray, Any],
    *,
    max_pages: Optional[int] = None,
    strip_references: bool = True,
    include_page_markers: bool = True,
    source_filename: Optional[str] = None,
) -> str:
    """Convenience wrapper returning cleaned, de-hyphenated, reference-stripped PDF text."""
    doc = read_pdf(
        source,
        max_pages=max_pages,
        strip_references=strip_references,
        include_page_markers=include_page_markers,
        source_filename=source_filename,
    )
    return doc.text


# =============================================================================
# Priority Context Selector for Long Manuscripts (Tier 2 Prompt Window)
# =============================================================================


def _extract_heading_number_parts(heading: str) -> Optional[Tuple[str, ...]]:
    """Return dotted numeric prefix parts (e.g. `2.1 Materials` -> `('2', '1')`), if present."""
    match = _HEADING_NUMBER_RE.match(heading.strip())
    if not match:
        return None
    return tuple(match.group(1).split("."))


def _is_subsection_heading(start_heading: str, candidate_heading: str) -> bool:
    """
    Return True if `candidate_heading` is a numbered subsection inside `start_heading`
    (e.g. `2.1 Materials` inside `2. Experimental Section`, or `2.1 Materials` inside
    unnumbered `Experimental Section`).
    """
    cand_parts = _extract_heading_number_parts(candidate_heading)
    if cand_parts is None:
        return False
    start_parts = _extract_heading_number_parts(start_heading)
    if start_parts is None:
        return len(cand_parts) >= 2
    return len(cand_parts) > len(start_parts) and cand_parts[: len(start_parts)] == start_parts


def select_tier2_context(
    doc_or_text: Union[ParsedPDFDocument, str],
    *,
    max_chars: int = 45000,
) -> str:
    """
    Select the highest-value text segments for Tier 2 experimental extraction
    when a manuscript exceeds `max_chars`:
    1. Title / Abstract / Opening context
    2. Experimental / Methods / Cell Assembly / Electrochemical Testing sections
    3. All Markdown tables (so tabular loading/pressure/E/C values are never truncated)
    4. Remaining budget filled with body text
    """
    text = doc_or_text.text if isinstance(doc_or_text, ParsedPDFDocument) else str(doc_or_text or "")
    if len(text) <= max_chars:
        return text

    head_budget = max(400, int(max_chars * 0.28))
    head = text[:head_budget].rstrip()

    selected_blocks: List[str] = [head]
    used_chars = len(head)
    seen_snippets: set[str] = {head}
    extracted_spans: List[Tuple[int, int]] = []

    # 1) Extract priority Experimental / Methods sections
    for match in _PRIORITY_SECTION_HEADING_RE.finditer(text):
        start = match.start()
        if start < head_budget - 100:
            continue
        if any(span_start <= start < span_end for span_start, span_end in extracted_spans):
            continue
        start_heading = match.group(0).strip()
        # Scan for the next major section heading after this priority section
        next_heading = None
        for cand in _GENERIC_SECTION_HEADING_RE.finditer(text, match.end()):
            heading_line = cand.group(0).strip()
            if heading_line.startswith("[Page "):
                continue
            if _PRIORITY_SECTION_HEADING_RE.match(heading_line):
                continue
            if _is_subsection_heading(start_heading, heading_line):
                continue
            next_heading = cand.start()
            break
        end = next_heading if next_heading is not None else min(len(text), start + int(max_chars * 0.45))
        snippet = text[start:end].strip()
        if not snippet or snippet in seen_snippets:
            continue
        remaining = max_chars - used_chars - 20
        if remaining <= 200:
            break
        if len(snippet) > remaining:
            snippet = snippet[:remaining].rstrip()
        selected_blocks.append(snippet)
        seen_snippets.add(snippet)
        extracted_spans.append((start, end))
        used_chars += len(snippet) + 2

    # 2) Ensure Markdown tables anywhere in the manuscript are included
    for tbl_match in _MARKDOWN_TABLE_BLOCK_RE.finditer(text):
        tbl_block = tbl_match.group(0).strip()
        if not tbl_block:
            continue
        if any(tbl_block in existing for existing in selected_blocks):
            continue
        remaining = max_chars - used_chars - 20
        if remaining <= len(tbl_block):
            # If tight on space, reserve room by trimming the tail of head if needed
            if len(tbl_block) < max_chars // 3 and len(selected_blocks[0]) > len(tbl_block) + 300:
                selected_blocks[0] = selected_blocks[0][: -(len(tbl_block) + 40)].rstrip()
                selected_blocks.append(tbl_block)
                used_chars = sum(len(b) + 2 for b in selected_blocks)
            continue
        selected_blocks.append(tbl_block)
        used_chars += len(tbl_block) + 2

    # 3) If significant budget remains, append tail context
    remaining = max_chars - used_chars - 20
    if remaining > 400:
        tail_candidate = text[-remaining:].strip()
        if tail_candidate and not any(tail_candidate in b for b in selected_blocks):
            selected_blocks.append(tail_candidate)

    return "\n\n".join(selected_blocks)
