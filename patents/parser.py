"""
Patent Export Parser & IPC/CPC Preset Filter for Li-Scout (Tab 3 Backend).

Zero-Expiry Ingestion supporting:
- Lens.org CSV exports (global CN/JP/KR/US/EP/WO, `;;` delimiters, PatCite NPL counts,
  Simple Family Size & Simple Family Members canonical ID derivation)
- Lens.org JSON exports (both flat dicts and nested Lens Patent API `{"data": [...]}` payloads)
- Google Patents CSV exports (automatically skipping `search URL:` preamble lines,
  normalizing hyphenated IDs like `US-20230318012-A1`, preserving commas inside corporate names)
- Google Patents JSON exports (BigQuery / custom list or wrapped dict payloads)
- Targeted Li-ion IPC/CPC normalization & preset filtering across:
  H01M 10/052, H01M 10/0562, H01M 10/0565, H01M 10/0567, H01M 10/0568, H01M 10/0569
"""

from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from models import (
    PatentRecord,
    TechTrack,
    coerce_optional_int,
    coerce_optional_str,
)
from scouting.domain_config import IPC_CPC_PRESETS

PatentInputSource = Union[Path, str, bytes, bytearray, io.IOBase, List[Dict[str, Any]], Dict[str, Any]]

# =============================================================================
# Regexes & Constants
# =============================================================================

_PUB_CLEAN_RE = re.compile(r"[\s/\-_,]+")
_LENS_PATENT_BASE_URL = "https://www.lens.org/lens/patent/"
_LENS_ID_URL_RE = re.compile(
    r"^https?://(?:www\.)?lens\.org/(?:lens/patent/)?(\d{3}-\d{3}-\d{3}-\d{3}-\d{2}[\dX])(?:/[^?#]*)?(?:[?#].*)?$",
    re.IGNORECASE,
)
_LENS_PUB_URL_RE = re.compile(
    r"^https?://(?:www\.)?lens\.org/lens/patent/([A-Z]{2}_[A-Z0-9_]+)(?:/[^?#]*)?(?:[?#].*)?$",
    re.IGNORECASE,
)
_LENS_JURIS_RE = re.compile(r"^[A-Z]{2}$")
_LENS_KIND_RE = re.compile(r"^[A-Z]\d?$")
_COMPACT_PUB_PARTS_RE = re.compile(r"^([A-Z]{2})([A-Z]{0,2}\d{4,})([A-Z]\d?)?$")
_COMPACT_DOC_AND_KIND_RE = re.compile(r"^([A-Z]{0,2}\d{4,})([A-Z]\d?)?$")
_US_PREGRANT_DOC_RE = re.compile(r"^(20\d{2})(\d{7})$")
_WO_DOC_RE = re.compile(r"^(19[789]\d|20\d{2})(\d{5,7})$")
_IPC_CPC_RE = re.compile(
    r"^\s*([A-Ha-h]\d{2}[A-Za-z])\s*(\d+)\s*/\s*(\d+)",
)
_IPC_CPC_VERSION_SUFFIX_RE = re.compile(r"(?:\s*\([^)]*\)|\s*:\s*\d+|\s+\d{8}.*)$")
_YEAR_RE = re.compile(r"\b(19[789]\d|20\d{2}|2100)\b")

# Legal suffixes that frequently follow a comma inside a single company name
_CORPORATE_COMMA_SUFFIX_RE = re.compile(
    r"^\s*(?:ltd\.?|limited|inc\.?|incorporated|corp\.?|corporation|co\.?|company|"
    r"llc|l\.l\.c\.?|llp|l\.p\.?|gmbh|ag|k\.k\.?|s\.a\.?|s\.p\.a\.?|s\.r\.l\.?|"
    r"b\.v\.?|n\.v\.?|plc|pte\.?|kabushiki\s+kaisha|aktiengesellschaft|"
    r"co\.?\s*,?\s*ltd\.?)\b",
    re.IGNORECASE,
)

_LENS_CSV_MARKERS = frozenset(
    {
        "lens id",
        "display key",
        "simple family size",
        "simple family members",
        "cpc classifications",
        "ipcr classifications",
        "npl citation count",
        "cited by patent count",
        "jurisdiction",
    }
)

_GOOGLE_PATENTS_CSV_MARKERS = frozenset(
    {
        "result link",
        "inventor/author",
        "filing/creation date",
        "representative figure link",
        "priority date",
        "grant date",
    }
)


# =============================================================================
# Publication Number, Date & IPC/CPC Normalization Helpers
# =============================================================================


def normalize_publication_number(raw: Any) -> Optional[str]:
    """
    Normalize patent publication numbers into a compact canonical form.

    Examples:
    - 'US 2024/0047751 A1' -> 'US20240047751A1'
    - 'US-20230318012-A1'  -> 'US20230318012A1'
    - 'cn 115207312 a'     -> 'CN115207312A'
    """
    s = coerce_optional_str(raw)
    if s is None:
        return None
    cleaned = _PUB_CLEAN_RE.sub("", s).upper()
    return cleaned or None


def normalize_ipc_cpc_code(raw: Any) -> Optional[str]:
    """
    Normalize IPC/CPC classification symbols into standard '<SUBCLASS> <GROUP>/<SUBGROUP>' format.

    Examples:
    - 'H01M10/0565'               -> 'H01M 10/0565'
    - 'h01m  10/0562 (2010.01)'   -> 'H01M 10/0562'
    - 'H01M 10/0525:20130101'     -> 'H01M 10/0525'
    """
    s = coerce_optional_str(raw)
    if s is None:
        return None
    stripped = _IPC_CPC_VERSION_SUFFIX_RE.sub("", s).strip()
    if not stripped:
        return None
    m = _IPC_CPC_RE.match(stripped)
    if m:
        subclass, main_group, sub_group = m.group(1).upper(), m.group(2), m.group(3)
        return f"{subclass} {main_group}/{sub_group}"
    return re.sub(r"\s+", " ", stripped).upper()


def _extract_year(raw: Any) -> Optional[int]:
    """Extract a 4-digit year (1970-2100) from date strings, integers, or ISO timestamps."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if 1970 <= raw <= 2100 else None
    s = coerce_optional_str(raw)
    if s is None:
        return None
    # Handle compact YYYYMMDD first
    if re.fullmatch(r"\d{8}", s):
        yr = int(s[:4])
        return yr if 1970 <= yr <= 2100 else None
    m = _YEAR_RE.search(s)
    if m:
        yr = int(m.group(1))
        return yr if 1970 <= yr <= 2100 else None
    parsed = coerce_optional_int(s)
    if parsed is not None and 1970 <= parsed <= 2100:
        return parsed
    return None


def _split_multi_semicolon(raw: Any) -> List[str]:
    """Split Lens-style multi-value strings on `;;`, `;`, `|`, or newlines (preserving commas)."""
    if raw is None or isinstance(raw, bool):
        return []
    if isinstance(raw, (list, tuple, set)):
        items = list(raw)
    else:
        s = coerce_optional_str(raw)
        if s is None:
            return []
        items = re.split(r";;|;|\||\r?\n", s)

    out: List[str] = []
    seen: set[str] = set()
    for item in items:
        cleaned = coerce_optional_str(item)
        if cleaned is not None and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _split_gp_assignees(raw: Any) -> List[str]:
    """
    Split Google Patents assignee strings while preserving commas before corporate suffixes
    such as 'LG Energy Solution, Ltd.' or 'Contemporary Amperex Technology Co., Limited'.
    """
    if raw is None or isinstance(raw, bool):
        return []
    if isinstance(raw, (list, tuple, set)):
        out: List[str] = []
        seen: set[str] = set()
        for item in raw:
            for piece in _split_gp_assignees(item):
                if piece not in seen:
                    seen.add(piece)
                    out.append(piece)
        return out

    s = coerce_optional_str(raw)
    if s is None:
        return []

    # If explicit strong delimiters exist, use them directly
    if any(sep in s for sep in (";;", ";", "|", "\n")):
        return _split_multi_semicolon(s)

    if "," not in s:
        return [s]

    # Re-join comma-separated segments when the trailing segment starts with a legal suffix
    raw_parts = [p.strip() for p in s.split(",") if p.strip()]
    merged: List[str] = []
    for part in raw_parts:
        if merged and _CORPORATE_COMMA_SUFFIX_RE.match(part):
            merged[-1] = f"{merged[-1]}, {part}"
        else:
            merged.append(part)

    out = []
    seen = set()
    for item in merged:
        cleaned = coerce_optional_str(item)
        if cleaned is not None and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _split_gp_inventors(raw: Any) -> List[str]:
    """
    Split Google Patents inventor strings cleanly.

    Handles:
    - Semicolon / pipe / newline separated lists ('Min-Su Kim; Ji-Hoon Park')
    - Comma-separated 'First Last, First2 Last2' lists
    - Comma-separated 'Last, First, Last2, First2' lists ('Kim, Min-Su, Park, Ji-Hoon')
    """
    if raw is None or isinstance(raw, bool):
        return []
    if isinstance(raw, (list, tuple, set)):
        out: List[str] = []
        seen: set[str] = set()
        for item in raw:
            cleaned = coerce_optional_str(item)
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                out.append(cleaned)
        return out

    s = coerce_optional_str(raw)
    if s is None:
        return []

    if any(sep in s for sep in (";;", ";", "|", "\n")):
        return _split_multi_semicolon(s)

    if "," not in s:
        return [s]

    parts = [p.strip() for p in s.split(",") if p.strip()]
    if len(parts) == 2 and " " not in parts[0] and len(parts[1].split()) <= 3:
        # Single "Last, First [Middle]" inventor
        return [f"{parts[0]}, {parts[1]}"]

    # Detect alternating "Last, First [Middle], Last2, First2 [Middle2]" pattern
    # (even number of parts where surname slots are single non-initial tokens and
    # given-name slots contain 1-3 tokens, e.g., "Kim, Min Su, Park, Ji Hoon")
    if (
        len(parts) >= 4
        and len(parts) % 2 == 0
        and all(" " not in parts[i] and len(parts[i].rstrip(".")) >= 2 for i in range(0, len(parts), 2))
        and all(1 <= len(parts[i].split()) <= 3 for i in range(1, len(parts), 2))
    ):
        paired = [f"{parts[i]}, {parts[i + 1]}" for i in range(0, len(parts), 2)]
        return list(dict.fromkeys(paired))

    return list(dict.fromkeys(parts))


def _parse_code_list(raw: Any) -> List[str]:
    """Split and normalize a list/string of IPC or CPC codes."""
    if raw is None or isinstance(raw, bool):
        return []
    if isinstance(raw, (list, tuple, set)):
        raw_tokens: List[str] = []
        for elem in raw:
            if isinstance(elem, dict):
                sym = elem.get("symbol") or elem.get("code") or elem.get("value")
                if sym:
                    raw_tokens.append(str(sym))
            elif elem is not None:
                raw_tokens.append(str(elem))
    else:
        s = coerce_optional_str(raw)
        if s is None:
            return []
        raw_tokens = re.split(r";;|;|,|\||\r?\n", s)

    normalized: List[str] = []
    seen: set[str] = set()
    for tok in raw_tokens:
        code = normalize_ipc_cpc_code(tok)
        if code is not None and code not in seen:
            seen.add(code)
            normalized.append(code)
    return normalized


def is_lens_id_patent_url(url: Optional[str]) -> bool:
    """
    Return True if `url` is a legacy Lens.org 15-character Lens-ID patent URL
    (`https://lens.org/NNN-NNN-NNN-NNN-NN[NX]` or
    `https://www.lens.org/lens/patent/NNN-NNN-NNN-NNN-NN[NX]`).
    """
    s = coerce_optional_str(url)
    if not s:
        return False
    return bool(_LENS_ID_URL_RE.match(s))


def _format_lens_doc_segment(jurisdiction: str, raw_doc_number: str) -> Optional[str]:
    """
    Format the document-number segment for a Lens.org publication-number patent URL.

    Replaces slashes, spaces, and hyphens with `_`, and inserts `_` after the 4-digit year
    for compact US pre-grant publications (`20250357535` -> `2025_0357535`) and WO/PCT
    publications (`2023008970` -> `2023_008970`) where Lens.org requires the year separator.
    """
    cleaned = re.sub(r"[\s/\-]+", "_", raw_doc_number.strip().upper())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned or not re.fullmatch(r"[A-Z0-9_]+", cleaned):
        return None
    if "_" not in cleaned:
        if jurisdiction == "US":
            m = _US_PREGRANT_DOC_RE.match(cleaned)
            if m:
                return f"{m.group(1)}_{m.group(2)}"
        elif jurisdiction == "WO":
            m = _WO_DOC_RE.match(cleaned)
            if m:
                return f"{m.group(1)}_{m.group(2)}"
    return cleaned


def _parse_separated_pub_identifier(
    raw: str,
    *,
    kind_hint: Optional[str] = None,
) -> Optional[Tuple[str, str, Optional[str]]]:
    """
    Parse a delimiter-separated publication identifier such as
    `'US 2025/0357535 A1'`, `'WO 2023/008970 A1'`, `'HU E071924 T2'`,
    `'US-20230318012-A1'`, or `'US_11735767_B2'` into `(jurisdiction, doc_segment, kind)`.
    """
    tokens = [tok for tok in re.split(r"[\s\-_]+", raw.strip().upper()) if tok]
    if len(tokens) < 2 or not _LENS_JURIS_RE.match(tokens[0]):
        return None

    juris = tokens[0]
    hint_kind = kind_hint.strip().upper() if kind_hint and _LENS_KIND_RE.match(kind_hint.strip().upper()) else None

    if len(tokens) >= 3 and _LENS_KIND_RE.match(tokens[-1]):
        raw_doc = "_".join(tokens[1:-1])
        kind = tokens[-1]
    elif len(tokens) == 2 and hint_kind:
        raw_doc = tokens[1]
        kind = hint_kind
    elif len(tokens) == 2 and "/" not in tokens[1]:
        m_dk = _COMPACT_DOC_AND_KIND_RE.match(tokens[1])
        if m_dk:
            raw_doc = m_dk.group(1)
            kind = m_dk.group(2)
        else:
            raw_doc = tokens[1]
            kind = None
    else:
        raw_doc = "_".join(tokens[1:])
        kind = hint_kind

    doc_seg = _format_lens_doc_segment(juris, raw_doc)
    if not doc_seg:
        return None
    return juris, doc_seg, kind


def build_lens_patent_url(
    pub_number: Optional[str] = None,
    *,
    display_key: Optional[str] = None,
    jurisdiction: Optional[str] = None,
    doc_number: Optional[str] = None,
    kind: Optional[str] = None,
) -> Optional[str]:
    """
    Build a direct Lens.org publication-number patent URL in the working
    `https://www.lens.org/lens/patent/<JURIS>_<DOCNUM>_<KIND>` format.

    Accepts any combination of:
    - Lens CSV `Display Key` (e.g. `'US 11735767 B2'`, `'US 2025/0357535 A1'`,
      `'WO 2023/008970 A1'`, `'HU E071924 T2'`)
    - Lens API JSON fields (`jurisdiction`, `doc_number`, `kind`)
    - Compact or hyphenated publication numbers (`'US11735767B2'`, `'US20250357535A1'`,
      `'WO2023008970A1'`, `'US-20230318012-A1'`)

    Returns `None` when no valid publication identifier can be parsed.
    """
    clean_juris = coerce_optional_str(jurisdiction)
    clean_juris = clean_juris.upper() if clean_juris and _LENS_JURIS_RE.match(clean_juris.upper()) else None
    clean_kind = coerce_optional_str(kind)
    clean_kind = clean_kind.upper() if clean_kind and _LENS_KIND_RE.match(clean_kind.upper()) else None
    clean_doc = coerce_optional_str(doc_number)
    clean_dk = coerce_optional_str(display_key)
    clean_raw_pub = coerce_optional_str(pub_number)

    parsed: Optional[Tuple[str, str, Optional[str]]] = None

    # 1. Delimiter-separated Display Key (preserves slashes/letter prefixes explicitly)
    if clean_dk:
        parsed = _parse_separated_pub_identifier(clean_dk, kind_hint=clean_kind)

    # 2. Explicit structured Lens JSON / CSV fields (`jurisdiction` + `doc_number` + `kind`)
    if parsed is None and clean_juris and clean_doc:
        doc_candidate = clean_doc.strip().upper()
        if doc_candidate.startswith(clean_juris) and len(doc_candidate) > len(clean_juris) + 3:
            remainder = doc_candidate[len(clean_juris) :].lstrip(" _-/")
            if remainder and (remainder[0].isdigit() or _COMPACT_DOC_AND_KIND_RE.match(remainder)):
                doc_candidate = remainder
        if clean_kind is None and "/" not in doc_candidate and "_" not in doc_candidate:
            m_dk = _COMPACT_DOC_AND_KIND_RE.match(doc_candidate)
            if m_dk:
                doc_candidate, clean_kind = m_dk.group(1), m_dk.group(2)
        doc_seg = _format_lens_doc_segment(clean_juris, doc_candidate)
        if doc_seg:
            parsed = (clean_juris, doc_seg, clean_kind)

    # 3. Delimiter-separated `pub_number` (e.g. `'US 2025/0357535 A1'` or `'US-20230318012-A1'`)
    if parsed is None and clean_raw_pub and re.search(r"[\s/\-_]", clean_raw_pub):
        parsed = _parse_separated_pub_identifier(clean_raw_pub, kind_hint=clean_kind)

    # 4. Compact normalized publication number (e.g. `'US11735767B2'`, `'US20250357535A1'`, `'HUE071924T2'`)
    if parsed is None:
        compact = normalize_publication_number(clean_raw_pub or clean_dk)
        if compact:
            m = _COMPACT_PUB_PARTS_RE.match(compact)
            if m:
                j, d, k = m.group(1), m.group(2), m.group(3) or clean_kind
                doc_seg = _format_lens_doc_segment(j, d)
                if doc_seg:
                    parsed = (j, doc_seg, k)

    if parsed is None:
        return None

    j, doc_seg, k = parsed
    slug = f"{j}_{doc_seg}_{k}" if k else f"{j}_{doc_seg}"
    return f"{_LENS_PATENT_BASE_URL}{slug}"


def normalize_lens_patent_url(
    raw_url: Optional[str],
    *,
    pub_number: Optional[str] = None,
    display_key: Optional[str] = None,
    jurisdiction: Optional[str] = None,
    doc_number: Optional[str] = None,
    kind: Optional[str] = None,
) -> Optional[str]:
    """
    Upgrade legacy Lens.org Lens-ID URLs (`https://lens.org/<15-char-id>` or
    `https://www.lens.org/lens/patent/<15-char-id>`) and canonicalize Lens.org
    publication-number URLs into `https://www.lens.org/lens/patent/<JURIS>_<DOCNUM>_<KIND>`.

    Non-Lens URLs (such as Google Patents `https://patents.google.com/patent/...`) are
    preserved untouched. Lens search URLs (`?q=` / `/search/`) are upgraded to a direct
    publication URL when a valid identifier is supplied, or dropped (`None`) otherwise.
    """
    url = coerce_optional_str(raw_url)
    if not url:
        return None
    low = url.lower()

    if "lens.org/" not in low:
        return url

    # Legacy 15-char Lens-ID links or search URLs -> upgrade via publication identifier
    if is_lens_id_patent_url(url) or "?q=" in low or "/search/" in low:
        return build_lens_patent_url(
            pub_number,
            display_key=display_key,
            jurisdiction=jurisdiction,
            doc_number=doc_number,
            kind=kind,
        )

    # Already a publication-number Lens URL -> canonicalize host/format
    m_pub = _LENS_PUB_URL_RE.match(url)
    if m_pub:
        canonical = build_lens_patent_url(m_pub.group(1))
        return canonical or f"{_LENS_PATENT_BASE_URL}{m_pub.group(1).upper()}"

    return build_lens_patent_url(
        pub_number,
        display_key=display_key,
        jurisdiction=jurisdiction,
        doc_number=doc_number,
        kind=kind,
    )


def _build_default_patent_url(
    pub_number: str,
    *,
    source_format: str,
    display_key: Optional[str] = None,
    jurisdiction: Optional[str] = None,
    doc_number: Optional[str] = None,
    kind: Optional[str] = None,
    lens_id: Optional[str] = None,
) -> str:
    """Build a clickable fallback URL for Lens.org or Google Patents."""
    _ = lens_id  # Legacy Lens-ID URLs redirect to the homepage; always prefer publication-number URLs
    if source_format == "lens":
        lens_url = build_lens_patent_url(
            pub_number,
            display_key=display_key,
            jurisdiction=jurisdiction,
            doc_number=doc_number,
            kind=kind,
        )
        if lens_url:
            return lens_url
    return f"https://patents.google.com/patent/{pub_number}/en"


def _normalize_family_members(
    family_members_raw: Sequence[str],
    own_pub_number: str,
) -> List[str]:
    """Return sorted unique normalized family member publication/ID tokens including own_pub_number."""
    normalized_members: List[str] = []
    seen: set[str] = set()
    for raw_member in [*family_members_raw, own_pub_number]:
        norm = normalize_publication_number(raw_member)
        if norm and norm not in seen:
            seen.add(norm)
            normalized_members.append(norm)
    normalized_members.sort()
    return normalized_members


def _derive_simple_family_id(
    explicit_family_id: Optional[str],
    family_members_raw: Sequence[str],
    own_pub_number: str,
) -> Tuple[str, int]:
    """
    Determine a deterministic canonical Simple Family ID and minimum observed family size.

    When an export (such as Lens.org CSV/JSON) provides `Simple Family Members` without an
    explicit `Simple Family ID`, all members share the same member set; sorting the normalized
    member publication numbers produces an identical canonical `FAM:<first_member>` ID for
    every row belonging to that family.
    """
    normalized_members = _normalize_family_members(family_members_raw, own_pub_number)

    observed_count = max(1, len(normalized_members))
    cleaned_explicit = coerce_optional_str(explicit_family_id)
    if cleaned_explicit is not None:
        return cleaned_explicit, observed_count

    if len(normalized_members) > 1:
        return f"FAM:{normalized_members[0]}", observed_count
    return own_pub_number, observed_count


# =============================================================================
# IPC / CPC Preset Filtering
# =============================================================================


def get_presets_for_track(track: TechTrack | str) -> List[str]:
    """Return the targeted IPC/CPC preset codes mapped to a given TechTrack."""
    resolved = TechTrack.coerce(track)
    return [
        code
        for code, preset in IPC_CPC_PRESETS.items()
        if resolved in preset.tracks
    ]


def match_ipc_cpc_presets(
    codes: Sequence[str],
    preset_codes: Optional[Sequence[str]] = None,
) -> List[str]:
    """
    Match a sequence of raw or normalized IPC/CPC codes against targeted Li-ion presets.

    Supports hierarchical prefix matching (e.g., `H01M 10/0525` matches `H01M 10/052`)
    while preventing cross-branch false matches.
    """
    raw_presets = list(IPC_CPC_PRESETS.keys()) if preset_codes is None else list(preset_codes)
    norm_presets: List[str] = []
    for p in raw_presets:
        np = normalize_ipc_cpc_code(p)
        if np and np not in norm_presets:
            norm_presets.append(np)

    norm_codes = [c for c in (normalize_ipc_cpc_code(raw) for raw in codes) if c is not None]
    if not norm_codes or not norm_presets:
        return []

    matched: List[str] = []
    for preset in norm_presets:
        if any(code == preset or code.startswith(preset) for code in norm_codes):
            matched.append(preset)
    return matched


def filter_patents_by_ipc_cpc(
    records: Sequence[PatentRecord],
    *,
    preset_codes: Optional[Sequence[str]] = None,
    track: Optional[Union[TechTrack, str]] = None,
    include_unclassified: bool = False,
) -> List[PatentRecord]:
    """
    Filter normalized PatentRecords to those matching the specified IPC/CPC presets or track.

    Defaults to all 6 targeted Li-ion presets (`H01M 10/052`, `0562`, `0565`, `0567`, `0568`, `0569`).
    """
    if preset_codes is not None:
        active_presets = list(preset_codes)
    elif track is not None:
        active_presets = get_presets_for_track(track)
    else:
        active_presets = list(IPC_CPC_PRESETS.keys())

    if not active_presets:
        return list(records)

    filtered: List[PatentRecord] = []
    for record in records:
        all_codes = [*record.cpc_codes, *record.ipc_codes]
        if not all_codes:
            if include_unclassified:
                filtered.append(record)
            continue
        if match_ipc_cpc_presets(all_codes, active_presets):
            filtered.append(record)
    return filtered


# =============================================================================
# Input Loading & Source Format Auto-Detection
# =============================================================================


def _read_source_text(source: PatentInputSource) -> Tuple[Optional[str], Optional[Any], Optional[str]]:
    """
    Read a Path, raw str, bytes, IO stream, or pre-parsed JSON structure.

    Returns `(text_or_none, parsed_json_or_none, detected_filename)`.
    """
    if isinstance(source, (list, dict)):
        return None, source, None

    if isinstance(source, Path):
        return source.read_text(encoding="utf-8-sig", errors="replace"), None, source.name

    if isinstance(source, (bytes, bytearray)):
        return bytes(source).decode("utf-8-sig", errors="replace"), None, None

    if isinstance(source, io.IOBase) or hasattr(source, "read"):
        fname = getattr(source, "name", None)
        pos = None
        if hasattr(source, "tell") and hasattr(source, "seek"):
            try:
                pos = source.tell()
            except Exception:
                pos = None
        data = source.read()
        if pos is not None:
            try:
                source.seek(pos)
            except Exception:
                pass
        if isinstance(data, (bytes, bytearray)):
            return bytes(data).decode("utf-8-sig", errors="replace"), None, fname
        return str(data).lstrip("\ufeff"), None, fname

    if isinstance(source, str):
        stripped = source.strip()
        # Treat as file path only if it looks like a short single-line existing path
        if stripped and "\n" not in stripped and "\r" not in stripped and len(stripped) <= 260:
            try:
                candidate = Path(stripped)
                if candidate.is_file():
                    return candidate.read_text(encoding="utf-8-sig", errors="replace"), None, candidate.name
            except OSError:
                pass
        return source.lstrip("\ufeff"), None, None

    raise TypeError(f"Unsupported patent input source type: {type(source).__name__}")


def _looks_like_json(text: str) -> bool:
    s = text.lstrip()
    return s.startswith("{") or s.startswith("[")


def _extract_csv_header_tokens(text: str) -> set[str]:
    """Inspect the first few non-empty lines to collect lowercase CSV header names."""
    lines = [ln for ln in text.splitlines() if ln.strip()][:5]
    headers: set[str] = set()
    for line in lines:
        try:
            row = next(csv.reader([line]))
        except Exception:
            continue
        lowered = {cell.strip().lower() for cell in row if cell.strip()}
        if len(lowered) >= 3 and not line.strip().lower().startswith("search url"):
            headers.update(lowered)
            break
    return headers


def detect_patent_source_format(
    source: PatentInputSource,
    *,
    filename: Optional[str] = None,
) -> str:
    """
    Auto-detect whether an export comes from Lens.org (`'lens'`) or Google Patents (`'google_patents'`).
    """
    text, parsed_obj, inferred_name = _read_source_text(source)
    fname = (filename or inferred_name or "").lower()

    if parsed_obj is None and text is not None and _looks_like_json(text):
        try:
            parsed_obj = json.loads(text)
        except json.JSONDecodeError:
            parsed_obj = None

    if parsed_obj is not None:
        sample_items: List[Dict[str, Any]] = []
        if isinstance(parsed_obj, dict):
            if "data" in parsed_obj and isinstance(parsed_obj["data"], list):
                sample_items = [x for x in parsed_obj["data"] if isinstance(x, dict)]
            elif "results" in parsed_obj and isinstance(parsed_obj["results"], list):
                sample_items = [x for x in parsed_obj["results"] if isinstance(x, dict)]
            elif "patents" in parsed_obj and isinstance(parsed_obj["patents"], list):
                sample_items = [x for x in parsed_obj["patents"] if isinstance(x, dict)]
            else:
                sample_items = [parsed_obj]
        elif isinstance(parsed_obj, list):
            sample_items = [x for x in parsed_obj if isinstance(x, dict)]

        if sample_items:
            keys_low = {str(k).strip().lower() for k in sample_items[0].keys()}
            if {"lens_id", "lens id", "biblio", "display key", "simple family members"} & keys_low:
                return "lens"
            if {
                "assignee_harmonized",
                "inventor_harmonized",
                "result link",
                "inventor/author",
                "family_id",
            } & keys_low:
                return "google_patents"
            if isinstance(parsed_obj, dict) and "data" in parsed_obj and "total" in parsed_obj:
                return "lens"
        if "lens" in fname:
            return "lens"
        return "google_patents"

    if text is not None:
        first_non_empty = next((ln.strip().lower() for ln in text.splitlines() if ln.strip()), "")
        if first_non_empty.startswith("search url"):
            return "google_patents"
        headers = _extract_csv_header_tokens(text)
        lens_hits = len(headers & _LENS_CSV_MARKERS)
        gp_hits = len(headers & _GOOGLE_PATENTS_CSV_MARKERS)
        if lens_hits > gp_hits:
            return "lens"
        if gp_hits > lens_hits:
            return "google_patents"
        if "lens" in fname:
            return "lens"
        if "google" in fname or "gp_" in fname:
            return "google_patents"

    return "lens"


# =============================================================================
# Exact Publication-Number Deduplication (Within an Export)
# =============================================================================


def _merge_duplicate_publications(records: Sequence[PatentRecord]) -> List[PatentRecord]:
    """
    Merge exact duplicate publication_number entries while keeping the richest metadata.
    Preserves insertion order of first appearance.
    """
    by_pub: Dict[str, PatentRecord] = {}
    for rec in records:
        key = rec.publication_number
        if key not in by_pub:
            by_pub[key] = rec
            continue

        existing = by_pub[key]
        best_title = rec.title if len(rec.title) > len(existing.title) else existing.title
        best_abstract = (
            rec.abstract
            if rec.abstract and (not existing.abstract or len(rec.abstract) > len(existing.abstract))
            else existing.abstract
        )
        merged_assignees = list(dict.fromkeys([*existing.raw_assignees, *rec.raw_assignees]))
        merged_secondary = list(dict.fromkeys([*existing.secondary_assignees, *rec.secondary_assignees]))
        merged_inventors = list(dict.fromkeys([*existing.inventors, *rec.inventors]))
        merged_ipcs = list(dict.fromkeys([*existing.ipc_codes, *rec.ipc_codes]))
        merged_cpcs = list(dict.fromkeys([*existing.cpc_codes, *rec.cpc_codes]))
        merged_members = sorted(
            {
                m
                for m in (
                    normalize_publication_number(x)
                    for x in [
                        existing.publication_number,
                        rec.publication_number,
                        *existing.member_pub_numbers,
                        *rec.member_pub_numbers,
                    ]
                )
                if m
            }
        )

        # Prefer non-trivial explicit family ID over self-fallback
        family_id = existing.simple_family_id
        if (family_id is None or family_id == existing.publication_number) and rec.simple_family_id:
            family_id = rec.simple_family_id

        best_url = (
            normalize_lens_patent_url(
                existing.patent_url,
                pub_number=existing.publication_number,
                jurisdiction=existing.jurisdiction,
            )
            or normalize_lens_patent_url(
                rec.patent_url,
                pub_number=rec.publication_number,
                jurisdiction=rec.jurisdiction,
            )
        )

        by_pub[key] = existing.model_copy(
            update={
                "title": best_title,
                "abstract": best_abstract,
                "jurisdiction": existing.jurisdiction or rec.jurisdiction,
                "filing_year": existing.filing_year or rec.filing_year,
                "publication_year": existing.publication_year or rec.publication_year,
                "priority_year": existing.priority_year or rec.priority_year,
                "simple_family_id": family_id,
                "simple_family_size": max(existing.simple_family_size, rec.simple_family_size),
                "member_pub_numbers": merged_members,
                "raw_assignees": merged_assignees,
                "secondary_assignees": merged_secondary,
                "inventors": merged_inventors,
                "ipc_codes": merged_ipcs,
                "cpc_codes": merged_cpcs,
                "npl_citations_count": max(existing.npl_citations_count, rec.npl_citations_count),
                "forward_citations_count": max(
                    existing.forward_citations_count, rec.forward_citations_count
                ),
                "legal_status": existing.legal_status or rec.legal_status,
                "patent_url": best_url,
            }
        )
    return list(by_pub.values())


_PUB_NUMBER_TOKEN_RE = re.compile(r"^[A-Z]{2}\d+[A-Z0-9]*$")


def consolidate_simple_families(records: Sequence[PatentRecord]) -> List[PatentRecord]:
    """
    Consolidate Simple Family IDs across mixed Lens.org and Google Patents exports using
    Union-Find over overlapping `simple_family_id`, `publication_number`, and
    `member_pub_numbers` tokens, deduplicating exact duplicate publication numbers.
    """
    deduped = _merge_duplicate_publications(records)
    if len(deduped) <= 1:
        return deduped

    n = len(deduped)
    parent = list(range(n))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    fam_owner: Dict[str, int] = {}
    pub_owner: Dict[str, int] = {}

    for idx, rec in enumerate(deduped):
        fam_key = (rec.simple_family_id or rec.publication_number).strip().upper()
        if fam_key in fam_owner:
            _union(idx, fam_owner[fam_key])
        else:
            fam_owner[fam_key] = idx

        member_tokens = set(rec.member_pub_numbers)
        own_pub = normalize_publication_number(rec.publication_number)
        if own_pub:
            member_tokens.add(own_pub)
        if fam_key.startswith("FAM:") and _PUB_NUMBER_TOKEN_RE.match(fam_key[4:]):
            member_tokens.add(fam_key[4:])

        for tok in member_tokens:
            norm_tok = normalize_publication_number(tok)
            if not norm_tok:
                continue
            if norm_tok in pub_owner:
                _union(idx, pub_owner[norm_tok])
            else:
                pub_owner[norm_tok] = idx

    components: Dict[int, List[int]] = {}
    for idx in range(n):
        components.setdefault(_find(idx), []).append(idx)

    updated = list(deduped)
    for idxs in components.values():
        if len(idxs) <= 1:
            continue
        fam_keys = [
            (deduped[i].simple_family_id or deduped[i].publication_number).strip().upper()
            for i in idxs
        ]
        distinct_fams = sorted(set(fam_keys))
        if len(distinct_fams) == 1:
            canonical_fam = distinct_fams[0]
        else:
            fam_prefixed = [k for k in distinct_fams if k.startswith("FAM:")]
            non_self = [
                (deduped[i].simple_family_id or "").strip().upper()
                for i in idxs
                if deduped[i].simple_family_id
                and deduped[i].simple_family_id.strip().upper() != deduped[i].publication_number.upper()
            ]
            if fam_prefixed:
                canonical_fam = fam_prefixed[0]
            elif non_self:
                canonical_fam = sorted(set(non_self))[0]
            else:
                canonical_fam = distinct_fams[0]

        merged_members = sorted(
            {
                tok
                for i in idxs
                for tok in (
                    normalize_publication_number(x)
                    for x in [deduped[i].publication_number, *deduped[i].member_pub_numbers]
                )
                if tok
            }
        )
        observed_pubs = {deduped[i].publication_number for i in idxs}
        unified_size = max(len(observed_pubs), *(deduped[i].simple_family_size for i in idxs))
        for i in idxs:
            updated[i] = deduped[i].model_copy(
                update={
                    "simple_family_id": canonical_fam,
                    "simple_family_size": unified_size,
                    "member_pub_numbers": merged_members,
                }
            )
    return updated


# =============================================================================
# Case-Insensitive Dict Helper
# =============================================================================


def _row_get(row_lower: Dict[str, Any], *aliases: str) -> Any:
    """Fetch the first non-empty value matching any case-insensitive column alias."""
    for alias in aliases:
        val = row_lower.get(alias.lower())
        if val is None:
            continue
        if isinstance(val, str) and not val.strip():
            continue
        if isinstance(val, (list, dict)) and len(val) == 0:
            continue
        return val
    return None


# =============================================================================
# Lens.org CSV & JSON Parsers
# =============================================================================


def _parse_lens_flat_row(row: Dict[str, Any]) -> Optional[PatentRecord]:
    """Normalize a single flat Lens.org CSV or flat-JSON row into a PatentRecord."""
    row_low = {str(k).strip().lower(): v for k, v in row.items() if k is not None}

    raw_display_key = coerce_optional_str(_row_get(row_low, "display key", "display_key"))
    raw_doc_num = coerce_optional_str(_row_get(row_low, "doc_number", "document number"))
    raw_kind = coerce_optional_str(_row_get(row_low, "kind"))
    raw_juris = coerce_optional_str(_row_get(row_low, "jurisdiction", "country", "country_code"))

    raw_pub = _row_get(
        row_low,
        "display key",
        "display_key",
        "publication number",
        "publication_number",
        "pub_number",
        "doc_key",
        "id",
    )
    if raw_pub is None and raw_juris and raw_doc_num:
        raw_pub = f"{raw_juris}{raw_doc_num}{raw_kind or ''}"
    pub_number = normalize_publication_number(raw_pub)
    if not pub_number:
        return None

    title = coerce_optional_str(_row_get(row_low, "title", "invention title", "invention_title"))
    if not title:
        title = f"Untitled Patent ({pub_number})"

    abstract = coerce_optional_str(_row_get(row_low, "abstract"))
    jurisdiction = raw_juris
    lens_id = coerce_optional_str(_row_get(row_low, "lens id", "lens_id"))

    pub_year = _extract_year(_row_get(row_low, "publication year", "publication_year", "publication date", "date_published"))
    filing_year = _extract_year(_row_get(row_low, "application date", "filing date", "filing_year", "filing_date"))
    priority_year = _extract_year(
        _row_get(row_low, "earliest priority date", "priority date", "priority_year", "priority_date")
    )

    # Prefer Applicants; fallback to Owners if Applicants is blank
    assignees = _split_multi_semicolon(_row_get(row_low, "applicants", "applicant", "assignee", "assignees"))
    owners = _split_multi_semicolon(_row_get(row_low, "owners", "owner"))
    if not assignees and owners:
        assignees = owners

    inventors = _split_multi_semicolon(_row_get(row_low, "inventors", "inventor"))
    cpc_codes = _parse_code_list(_row_get(row_low, "cpc classifications", "cpc", "cpc_codes"))
    ipc_codes = _parse_code_list(_row_get(row_low, "ipcr classifications", "ipc classifications", "ipc", "ipc_codes"))

    family_members = _split_multi_semicolon(
        _row_get(row_low, "simple family members", "simple_family_members", "family members")
    )
    explicit_family_id = coerce_optional_str(
        _row_get(row_low, "simple family id", "simple_family_id", "family id", "family_id")
    )
    normalized_members = _normalize_family_members(family_members, pub_number)
    family_id, observed_size = _derive_simple_family_id(explicit_family_id, family_members, pub_number)
    reported_size = coerce_optional_int(_row_get(row_low, "simple family size", "simple_family_size", "family_size"))
    family_size = max(1, reported_size or 1, observed_size)

    npl_count = coerce_optional_int(
        _row_get(row_low, "npl citation count", "npl_citations_count", "npl_count", "npl resolved citation count")
    ) or 0
    fwd_count = coerce_optional_int(
        _row_get(row_low, "cited by patent count", "forward_citations_count", "cited_by_count")
    ) or 0
    legal_status = coerce_optional_str(_row_get(row_low, "legal status", "legal_status", "patent_status"))
    raw_url = coerce_optional_str(_row_get(row_low, "url", "patent_url", "result link"))
    patent_url = normalize_lens_patent_url(
        raw_url,
        pub_number=pub_number,
        display_key=raw_display_key or coerce_optional_str(raw_pub),
        jurisdiction=jurisdiction,
        doc_number=raw_doc_num,
        kind=raw_kind,
    ) or _build_default_patent_url(
        pub_number,
        source_format="lens",
        display_key=raw_display_key or coerce_optional_str(raw_pub),
        jurisdiction=jurisdiction,
        doc_number=raw_doc_num,
        kind=raw_kind,
        lens_id=lens_id,
    )

    return PatentRecord(
        publication_number=pub_number,
        title=title,
        abstract=abstract,
        jurisdiction=jurisdiction,
        filing_year=filing_year,
        publication_year=pub_year,
        priority_year=priority_year,
        simple_family_id=family_id,
        simple_family_size=family_size,
        member_pub_numbers=normalized_members,
        raw_assignees=assignees,
        inventors=inventors,
        ipc_codes=ipc_codes,
        cpc_codes=cpc_codes,
        npl_citations_count=max(0, npl_count),
        forward_citations_count=max(0, fwd_count),
        legal_status=legal_status,
        patent_url=patent_url,
        source_format="lens",
    )


def _extract_lens_multilang_text(field: Any) -> Optional[str]:
    """Extract preferred English text from Lens nested multilingual arrays."""
    if field is None:
        return None
    if isinstance(field, str):
        return coerce_optional_str(field)
    if isinstance(field, dict):
        return coerce_optional_str(field.get("text") or field.get("value"))
    if isinstance(field, list):
        # Prefer English entry first
        for entry in field:
            if isinstance(entry, dict) and str(entry.get("lang", "")).lower().startswith("en"):
                txt = coerce_optional_str(entry.get("text"))
                if txt:
                    return txt
        for entry in field:
            if isinstance(entry, dict):
                txt = coerce_optional_str(entry.get("text"))
                if txt:
                    return txt
            elif isinstance(entry, str):
                txt = coerce_optional_str(entry)
                if txt:
                    return txt
    return None


def _extract_lens_party_names(entries: Any) -> List[str]:
    """Extract deduplicated applicant/inventor names from Lens API `parties` arrays."""
    if not isinstance(entries, list):
        return _split_multi_semicolon(entries)
    names: List[str] = []
    seen: set[str] = set()
    for item in entries:
        val: Optional[str] = None
        if isinstance(item, str):
            val = coerce_optional_str(item)
        elif isinstance(item, dict):
            ext = item.get("extracted_name")
            if isinstance(ext, dict):
                val = coerce_optional_str(ext.get("value"))
            elif isinstance(ext, str):
                val = coerce_optional_str(ext)
            if not val:
                val = coerce_optional_str(item.get("name") or item.get("value"))
        if val and val not in seen:
            seen.add(val)
            names.append(val)
    return names


def _parse_lens_nested_item(item: Dict[str, Any]) -> Optional[PatentRecord]:
    """Normalize a nested Lens Patent API JSON object (`biblio`, `families`, etc.)."""
    jurisdiction = coerce_optional_str(item.get("jurisdiction"))
    doc_number = coerce_optional_str(item.get("doc_number"))
    kind = coerce_optional_str(item.get("kind")) or ""
    raw_pub = item.get("display_key") or item.get("publication_number")
    if not raw_pub and jurisdiction and doc_number:
        raw_pub = f"{jurisdiction}{doc_number}{kind}"
    pub_number = normalize_publication_number(raw_pub)
    if not pub_number:
        return None

    biblio = item.get("biblio") if isinstance(item.get("biblio"), dict) else {}
    parties = biblio.get("parties") if isinstance(biblio.get("parties"), dict) else {}

    title = (
        _extract_lens_multilang_text(biblio.get("invention_title"))
        or _extract_lens_multilang_text(item.get("title"))
        or f"Untitled Patent ({pub_number})"
    )
    abstract = _extract_lens_multilang_text(item.get("abstract")) or _extract_lens_multilang_text(
        biblio.get("abstract")
    )

    pub_year = _extract_year(item.get("date_published") or item.get("publication_year"))
    app_ref = biblio.get("application_reference") if isinstance(biblio.get("application_reference"), dict) else {}
    filing_year = _extract_year(app_ref.get("date"))

    priority_claims = biblio.get("priority_claims") if isinstance(biblio.get("priority_claims"), dict) else {}
    earliest_claim = (
        priority_claims.get("earliest_claim")
        if isinstance(priority_claims.get("earliest_claim"), dict)
        else {}
    )
    priority_year = _extract_year(earliest_claim.get("date"))
    if priority_year is None and isinstance(priority_claims.get("claims"), list):
        years = [_extract_year(c.get("date")) for c in priority_claims["claims"] if isinstance(c, dict)]
        valid_years = [y for y in years if y is not None]
        if valid_years:
            priority_year = min(valid_years)

    assignees = _extract_lens_party_names(parties.get("applicants"))
    if not assignees:
        assignees = _extract_lens_party_names(parties.get("owners_all") or parties.get("owners"))
    inventors = _extract_lens_party_names(parties.get("inventors"))

    cpc_block = biblio.get("classifications_cpc")
    cpc_raw = cpc_block.get("classifications") if isinstance(cpc_block, dict) else cpc_block
    cpc_codes = _parse_code_list(cpc_raw)

    ipcr_block = biblio.get("classifications_ipcr")
    ipcr_raw = ipcr_block.get("classifications") if isinstance(ipcr_block, dict) else ipcr_block
    ipc_codes = _parse_code_list(ipcr_raw)

    # Simple family members
    families = item.get("families") if isinstance(item.get("families"), dict) else {}
    simple_fam = families.get("simple_family") if isinstance(families.get("simple_family"), dict) else {}
    member_pubs: List[str] = []
    for member in simple_fam.get("members", []) or []:
        if isinstance(member, dict):
            doc_id = member.get("document_id") if isinstance(member.get("document_id"), dict) else member
            mj = coerce_optional_str(doc_id.get("jurisdiction"))
            md = coerce_optional_str(doc_id.get("doc_number"))
            mk = coerce_optional_str(doc_id.get("kind")) or ""
            if mj and md:
                member_pubs.append(f"{mj}{md}{mk}")
        elif isinstance(member, str):
            member_pubs.append(member)

    explicit_fam_id = coerce_optional_str(simple_fam.get("id") or simple_fam.get("family_id"))
    normalized_members = _normalize_family_members(member_pubs, pub_number)
    family_id, observed_size = _derive_simple_family_id(explicit_fam_id, member_pubs, pub_number)
    reported_size = coerce_optional_int(simple_fam.get("size"))
    family_size = max(1, reported_size or 1, observed_size)

    refs_cited = biblio.get("references_cited") if isinstance(biblio.get("references_cited"), dict) else {}
    cited_by = biblio.get("cited_by") if isinstance(biblio.get("cited_by"), dict) else {}
    npl_count = coerce_optional_int(refs_cited.get("npl_count")) or 0
    fwd_count = coerce_optional_int(cited_by.get("patent_count")) or 0

    legal_block = item.get("legal_status")
    legal_status = (
        coerce_optional_str(legal_block.get("patent_status"))
        if isinstance(legal_block, dict)
        else coerce_optional_str(legal_block)
    )
    lens_id = coerce_optional_str(item.get("lens_id"))
    raw_display_key = coerce_optional_str(item.get("display_key"))
    raw_url = coerce_optional_str(item.get("url"))
    patent_url = normalize_lens_patent_url(
        raw_url,
        pub_number=pub_number,
        display_key=raw_display_key,
        jurisdiction=jurisdiction,
        doc_number=doc_number,
        kind=kind or None,
    ) or _build_default_patent_url(
        pub_number,
        source_format="lens",
        display_key=raw_display_key,
        jurisdiction=jurisdiction,
        doc_number=doc_number,
        kind=kind or None,
        lens_id=lens_id,
    )

    return PatentRecord(
        publication_number=pub_number,
        title=title,
        abstract=abstract,
        jurisdiction=jurisdiction,
        filing_year=filing_year,
        publication_year=pub_year,
        priority_year=priority_year,
        simple_family_id=family_id,
        simple_family_size=family_size,
        member_pub_numbers=normalized_members,
        raw_assignees=assignees,
        inventors=inventors,
        ipc_codes=ipc_codes,
        cpc_codes=cpc_codes,
        npl_citations_count=max(0, npl_count),
        forward_citations_count=max(0, fwd_count),
        legal_status=legal_status,
        patent_url=patent_url,
        source_format="lens",
    )


def parse_lens_csv(source: PatentInputSource) -> List[PatentRecord]:
    """Parse a Lens.org CSV export (Path, raw CSV string, bytes, or stream) into PatentRecords."""
    text, _, _ = _read_source_text(source)
    if not text or not text.strip():
        return []

    reader = csv.DictReader(io.StringIO(text))
    records: List[PatentRecord] = []
    for row in reader:
        if not row or not any(str(v or "").strip() for v in row.values()):
            continue
        rec = _parse_lens_flat_row(row)
        if rec is not None:
            records.append(rec)
    return _merge_duplicate_publications(records)


def _extract_json_items(parsed: Any, wrapper_keys: Tuple[str, ...]) -> List[Any]:
    """Extract record items from a JSON payload without falling back on empty wrapper lists."""
    if isinstance(parsed, list):
        return parsed
    if isinstance(parsed, dict):
        for key in wrapper_keys:
            if key in parsed and parsed[key] is not None:
                val = parsed[key]
                return val if isinstance(val, list) else []
        return [parsed]
    return []


def parse_lens_json(source: PatentInputSource) -> List[PatentRecord]:
    """Parse a Lens.org JSON export (nested Lens API payload or flat list of dicts)."""
    text, parsed, _ = _read_source_text(source)
    if parsed is None:
        if not text or not text.strip():
            return []
        parsed = json.loads(text)

    items = _extract_json_items(parsed, ("data", "results", "patents"))
    if not items:
        return []

    records: List[PatentRecord] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if "biblio" in item or "families" in item:
            rec = _parse_lens_nested_item(item)
        else:
            rec = _parse_lens_flat_row(item)
        if rec is not None:
            records.append(rec)
    return _merge_duplicate_publications(records)


# =============================================================================
# Google Patents CSV & JSON Parsers
# =============================================================================


def _strip_google_patents_preamble(text: str) -> str:
    """
    Strip leading Google Patents metadata preamble lines such as
    `search URL:,https://patents.google.com/...` before the CSV header row.
    """
    lines = text.splitlines()
    start_idx = 0
    for idx, line in enumerate(lines[:5]):
        stripped = line.strip()
        if not stripped:
            start_idx = idx + 1
            continue
        low = stripped.lower()
        if low.startswith("search url") or low.startswith("url:,"):
            start_idx = idx + 1
            continue
        break
    return "\n".join(lines[start_idx:])


def _parse_google_patents_row(row: Dict[str, Any]) -> Optional[PatentRecord]:
    """Normalize a single Google Patents CSV or JSON row into a PatentRecord."""
    row_low = {str(k).strip().lower(): v for k, v in row.items() if k is not None}

    raw_pub = _row_get(
        row_low,
        "id",
        "publication_number",
        "publication number",
        "patent_number",
        "pub_number",
        "display key",
    )
    pub_number = normalize_publication_number(raw_pub)
    if not pub_number:
        return None

    title = coerce_optional_str(_row_get(row_low, "title", "title_localized", "invention_title"))
    if not title:
        title = f"Untitled Patent ({pub_number})"

    abstract = coerce_optional_str(_row_get(row_low, "abstract", "abstract_localized"))
    jurisdiction = coerce_optional_str(_row_get(row_low, "country_code", "jurisdiction", "country"))

    priority_year = _extract_year(_row_get(row_low, "priority date", "priority_date", "priority_year"))
    filing_year = _extract_year(
        _row_get(row_low, "filing/creation date", "filing date", "filing_date", "filing_year", "application date")
    )
    pub_year = _extract_year(
        _row_get(row_low, "publication date", "publication_date", "publication_year", "grant date")
    )

    assignees = _split_gp_assignees(
        _row_get(row_low, "assignee_harmonized", "assignee", "assignees", "current_assignee", "applicants")
    )
    inventors = _split_gp_inventors(
        _row_get(row_low, "inventor_harmonized", "inventor/author", "inventors", "inventor")
    )

    cpc_codes = _parse_code_list(_row_get(row_low, "cpc", "cpcs", "cpc_codes", "cpc classifications"))
    ipc_codes = _parse_code_list(_row_get(row_low, "ipc", "ipcs", "ipc_codes", "ipc classifications"))

    family_members = _split_multi_semicolon(_row_get(row_low, "family_members", "simple_family_members"))
    explicit_family_id = coerce_optional_str(
        _row_get(row_low, "family id", "family_id", "simple_family_id", "simple family id")
    )
    normalized_members = _normalize_family_members(family_members, pub_number)
    family_id, observed_size = _derive_simple_family_id(explicit_family_id, family_members, pub_number)
    reported_size = coerce_optional_int(_row_get(row_low, "family_size", "simple_family_size"))
    family_size = max(1, reported_size or 1, observed_size)

    npl_count = coerce_optional_int(_row_get(row_low, "npl_citations", "npl_citations_count", "npl_count")) or 0
    fwd_count = coerce_optional_int(
        _row_get(row_low, "cited_by_count", "forward_citations", "forward_citations_count")
    ) or 0
    legal_status = coerce_optional_str(_row_get(row_low, "legal_status", "status"))
    raw_url = coerce_optional_str(_row_get(row_low, "result link", "url", "patent_url"))
    patent_url = normalize_lens_patent_url(
        raw_url,
        pub_number=pub_number,
        display_key=coerce_optional_str(raw_pub),
        jurisdiction=jurisdiction,
    ) or _build_default_patent_url(
        pub_number,
        source_format="google_patents",
        display_key=coerce_optional_str(raw_pub),
        jurisdiction=jurisdiction,
    )

    return PatentRecord(
        publication_number=pub_number,
        title=title,
        abstract=abstract,
        jurisdiction=jurisdiction,
        filing_year=filing_year,
        publication_year=pub_year,
        priority_year=priority_year,
        simple_family_id=family_id,
        simple_family_size=family_size,
        member_pub_numbers=normalized_members,
        raw_assignees=assignees,
        inventors=inventors,
        ipc_codes=ipc_codes,
        cpc_codes=cpc_codes,
        npl_citations_count=max(0, npl_count),
        forward_citations_count=max(0, fwd_count),
        legal_status=legal_status,
        patent_url=patent_url,
        source_format="google_patents",
    )


def parse_google_patents_csv(source: PatentInputSource) -> List[PatentRecord]:
    """Parse a Google Patents CSV export into normalized PatentRecords."""
    text, _, _ = _read_source_text(source)
    if not text or not text.strip():
        return []

    cleaned_csv = _strip_google_patents_preamble(text)
    if not cleaned_csv.strip():
        return []

    reader = csv.DictReader(io.StringIO(cleaned_csv))
    records: List[PatentRecord] = []
    for row in reader:
        if not row or not any(str(v or "").strip() for v in row.values()):
            continue
        rec = _parse_google_patents_row(row)
        if rec is not None:
            records.append(rec)
    return _merge_duplicate_publications(records)


def parse_google_patents_json(source: PatentInputSource) -> List[PatentRecord]:
    """Parse a Google Patents JSON export (list of dicts or wrapped dict) into PatentRecords."""
    text, parsed, _ = _read_source_text(source)
    if parsed is None:
        if not text or not text.strip():
            return []
        parsed = json.loads(text)

    items = _extract_json_items(parsed, ("results", "patents", "data"))
    if not items:
        return []

    records: List[PatentRecord] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        rec = _parse_google_patents_row(item)
        if rec is not None:
            records.append(rec)
    return _merge_duplicate_publications(records)


# =============================================================================
# Unified Auto-Detecting Entry Point
# =============================================================================


def parse_patents(
    source: PatentInputSource,
    *,
    source_format: str = "auto",
    filename: Optional[str] = None,
    preset_codes: Optional[Sequence[str]] = None,
    track: Optional[Union[TechTrack, str]] = None,
    include_unclassified: bool = False,
) -> List[PatentRecord]:
    """
    Auto-detect and normalize a Lens.org or Google Patents CSV/JSON export into PatentRecords,
    optionally applying IPC/CPC preset or TechTrack filters.
    """
    text, parsed_obj, inferred_name = _read_source_text(source)
    effective_name = filename or inferred_name

    resolved_format = source_format.strip().lower() if source_format else "auto"
    if resolved_format in ("auto", ""):
        resolved_format = detect_patent_source_format(
            parsed_obj if parsed_obj is not None else (text or ""),
            filename=effective_name,
        )

    is_json = parsed_obj is not None or (text is not None and _looks_like_json(text))
    payload: PatentInputSource = parsed_obj if parsed_obj is not None else (text or "")

    if resolved_format == "lens":
        records = parse_lens_json(payload) if is_json else parse_lens_csv(payload)
    elif resolved_format in ("google_patents", "google", "gp"):
        records = parse_google_patents_json(payload) if is_json else parse_google_patents_csv(payload)
    else:
        raise ValueError(
            f"Unsupported source_format={source_format!r}; expected 'auto', 'lens', or 'google_patents'."
        )

    if preset_codes is not None or track is not None:
        records = filter_patents_by_ipc_cpc(
            records,
            preset_codes=preset_codes,
            track=track,
            include_unclassified=include_unclassified,
        )
    return records
