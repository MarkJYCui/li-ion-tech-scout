"""
Presentation-Layer Unicode Chemical Formula & Electrochemistry Unit Formatter for Li-Scout.

Formats plain-ASCII chemical formulas, ions, and electrochemistry units into
publication-grade Unicode subscripts and superscripts across Tabs 1–4 UI displays
and `.docx` / `.xlsx` / `.html` exports:
  - Chemical formulas: LiFePO4 -> LiFePO₄, Li(Ni0.6Co0.2Mn0.2)O2 -> Li(Ni₀.₆Co₀.₂Mn₀.₂)O₂,
    Li6PS5Cl -> Li₆PS₅Cl, LiPF6 -> LiPF₆, Li10GeP2S12 -> Li₁₀GeP₂S₁₂, Li4Ti5O12 -> Li₄Ti₅O₁₂
  - Ions & charges: Li+ -> Li⁺, Mg2+ -> Mg²⁺, PF6- -> PF₆⁻, TFSI- -> TFSI⁻, PS4 3- -> PS₄³⁻
  - Electrochemistry units & powers of 10: mAh/cm2 -> mAh/cm², mA cm-2 -> mA cm⁻²,
    mS cm-1 -> mS cm⁻¹, Wh kg-1 -> Wh kg⁻¹, g/cm3 -> g/cm³, 8.2 × 10-4 -> 8.2 × 10⁻⁴

Strictly protects (never modifies):
  - Commercial battery shorthand & cell formats: NCM622, NCM811, NMC811, NCA88, CR2032, 18650, 21700, 4680, Battery500
  - IPC / CPC patent classification codes: H01M 10/0565, H01M 10/0562, H01M 10/052
  - Patent publication numbers, family IDs, OpenAlex IDs: US11735767B2, US 11735767 B2, CN118983502A, FAM:..., W4415358371
  - URLs, DOIs, email addresses, filenames, and dates: https://..., 10.1038/s41586-023-06653-w, s41467-025-64356-4.pdf, 2023-08-22
  - LLM model IDs: gemini-3.5-flash-lite, gemini-3.1-flash-lite, gemini-4-hydrogen
  - Stage / Gate / Tab labels & organic R-groups: S1, S2, S3, G1.1, Tab 1, R1, R2
  - Raw patent Claim 1 text stays untouched while Verbatim Evidence Quotes are formatted strictly at presentation layers (preserving raw quotes for backend PDF grounding verification)
"""

from __future__ import annotations

import re
from typing import Any, FrozenSet, List, Optional, Sequence, Tuple

import pandas as pd

# =============================================================================
# Unicode Translation Tables & Periodic Table Elements
# =============================================================================

_SUB_TRANS = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")
_SUP_TRANS = str.maketrans("0123456789+-−–", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁻")

# Complete IUPAC periodic table element symbols (case-sensitive)
_ELEMENTS_2: FrozenSet[str] = frozenset(
    {
        "He", "Li", "Be", "Ne", "Na", "Mg", "Al", "Si", "Cl", "Ar",
        "Ca", "Sc", "Ti", "Cr", "Mn", "Fe", "Co", "Ni", "Cu", "Zn",
        "Ga", "Ge", "As", "Se", "Br", "Kr", "Rb", "Sr", "Zr", "Nb",
        "Mo", "Tc", "Ru", "Rh", "Pd", "Ag", "Cd", "In", "Sn", "Sb",
        "Te", "Xe", "Cs", "Ba", "La", "Ce", "Pr", "Nd", "Pm", "Sm",
        "Eu", "Gd", "Tb", "Dy", "Ho", "Er", "Tm", "Yb", "Lu", "Hf",
        "Ta", "Re", "Os", "Ir", "Pt", "Au", "Hg", "Tl", "Pb", "Bi",
        "Po", "At", "Rn", "Fr", "Ra", "Ac", "Th", "Pa", "Np", "Pu",
        "Am", "Cm", "Bk", "Cf", "Es", "Fm", "Md", "No", "Lr", "Rf",
        "Db", "Sg", "Bh", "Hs", "Mt", "Ds", "Rg", "Cn", "Nh", "Fl",
        "Mc", "Lv", "Ts", "Og",
    }
)

_ELEMENTS_1: FrozenSet[str] = frozenset(
    {"H", "B", "C", "N", "O", "F", "P", "S", "K", "V", "Y", "I", "W", "U"}
)

# Safe single-element molecular formulas (prevents false positives like S1/S2/S3, C1, V2, No1, In2)
_SAFE_SINGLE_ELEMENT_FORMULAS: FrozenSet[str] = frozenset(
    {"H2", "O2", "O3", "N2", "F2", "Cl2", "Br2", "I2", "S8", "P4", "C60"}
)

# Parenthesized ligands/anions allowed inside chemical formulas (e.g., Mg(TFSI)2, Zn(OTf)2)
_KNOWN_LIGANDS: FrozenSet[str] = frozenset(
    {"TFSI", "FSI", "OTf", "BOB", "DFOB", "ODFB", "BETI", "FAP", "acac", "ox"}
)

# Explicit non-chemical acronyms that could otherwise look like multi-element tokens
_NON_CHEMICAL_ACRONYMS: FrozenSet[str] = frozenset(
    {
        "B2B", "P2P", "C2C", "B2C", "D2C", "F2F", "H2H", "S2S", "W2W",
        "V2G", "V2H", "V2L", "V2X", "C2X", "N2N", "I2C", "H264", "H265",
        "US2", "CN2", "IN2", "VC2", "PC2",
    }
)

# =============================================================================
# Pass 1: Protected Span Masking Patterns (Highest Priority — Never Mutated)
# =============================================================================

_PROTECTED_PATTERNS: Tuple[re.Pattern[str], ...] = (
    # 1. URLs & email addresses
    re.compile(r"https?://[^\s<>)\]]+", re.IGNORECASE),
    re.compile(r"\bwww\.[^\s<>)\]]+", re.IGNORECASE),
    re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    # 2. DOIs (with or without doi: prefix)
    re.compile(r"\bdoi:\s*10\.\d{4,9}/[^\s,;)\]]+", re.IGNORECASE),
    re.compile(r"\b10\.\d{4,9}/[^\s,;)\]]+"),
    # 3. IPC / CPC patent classification codes (e.g., H01M 10/0565, H01M10/0562, C01B 25/14, Y10S 429/00, Y02E 60/10)
    re.compile(r"\b[A-HY]\d{2}[A-Z]\s*\d{1,4}/\d{2,6}\b"),
    # 4. Patent family IDs, publication/application numbers, OpenAlex Work/Source IDs
    re.compile(r"\bFAM:[A-Za-z0-9_.-]+\b"),
    re.compile(
        r"\b(?:US|CN|EP|JP|KR|WO|DE|GB|FR|TW|CA|AU|ES|HU|PL|IN|RU|BR)"
        r"(?:[\s/-]?(?:\d{4}/\d{5,9}|\d{1,3}(?:,\d{3}){2,}|\d{5,14}))"
        r"[\s-]?[A-Z]\d?\b"
    ),
    re.compile(r"\bPCT/[A-Z]{2}\d{4}/\d{5,7}\b"),
    re.compile(r"\b[WS]\d{7,12}\b"),
    # 4b. Dates (ISO, slash/dot numeric dates, year-month, and named-month dates)
    re.compile(r"\b(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4})\b"),
    re.compile(
        r"\b(?:"
        r"\d{1,2}\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+\d{2,4}"
        r"|(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+\d{1,2}(?:st|nd|rd|th)?(?:,\s*\d{2,4})?"
        r"|\d{4}[-/](?:0?[1-9]|1[0-2])"
        r")\b",
        re.IGNORECASE,
    ),
    # 5. LLM model IDs (e.g., gemini-3.5-flash-lite, gemini-4-hydrogen, gpt-4o, claude-3.5-sonnet)
    re.compile(
        r"\b(?:gemini|gpt|claude|llama|qwen|mistral|deepseek|o1|o3|o4)-[A-Za-z0-9._-]+\b",
        re.IGNORECASE,
    ),
    # 6. Filenames with common extensions (e.g., s41467-025-64356-4.pdf)
    re.compile(
        r"\b[A-Za-z0-9][A-Za-z0-9._-]*\.(?:pdf|csv|json|docx|xlsx|html|py|md|txt|xml|zip|png|jpg)\b",
        re.IGNORECASE,
    ),
    # 7. Commercial battery shorthand, cell formats & trade designations
    re.compile(
        r"\b(?:NCM|NMC|NCA|NCMA|LFP|LMFP|LCO|LMO|LTO|LNMO|LMR|LLZO|LLZTO|LATP|LAGP|"
        r"LPSCl|LPSC|LZC|LiTFSI|LiFSI|LiDFOB|LiBOB|LiODFB|CR|LR|BR|PR|INR|IFR|ICR|IMR)"
        r"\d{2,6}[A-Za-z]?\b"
    ),
    re.compile(r"\b(?:Battery500|18650|21700|4680|26650|14500|32700)\b"),
    # 8. Polymer / separator / membrane / commercial material codes with numeric grades
    re.compile(
        r"\b(?:Celgard|Nafion|PEGDA|PEGDMA|PEO|PVDF|PTFE|PAN|PMMA|Super\s*P|Ketjenblack)"
        r"[-\s]?\d{2,6}\b",
        re.IGNORECASE,
    ),
    # 9. Stage / Gate / Tab / Tier / Claim / Formula / Figure / Table / Page identifiers
    re.compile(
        r"\b(?:G[1-9]\.\d+|S[1-3]|Tab\s+[1-4]|Stage\s+[1-3]|Tier\s+[1-3]|"
        r"Claim\s+\d+|Formula\s+\d+|Fig\.?\s*\d+[A-Za-z]?|Table\s+\d+|Page\s+\d+)\b"
    ),
    # 10. Non-chemical acronyms
    re.compile(r"\b(?:" + "|".join(sorted(_NON_CHEMICAL_ACRONYMS)) + r")\b"),
)

# =============================================================================
# Pass 2: Ions & Polyatomic Charges
# =============================================================================

# Polyatomic anions with multi-charge or explicit minus (must run before generic formula pass)
_POLYATOMIC_ION_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?P<formula>PS4|P2S6|P2S7|SO4|SO3|CO3|PO4|PF6|BF4|ClO4|AsF6|SbF6|NO3|CF3SO3|TFSI|FSI|DFOB|BOB|OTf|OH|SCN|CN)"
    r"(?:"
    r"\s*(?P<mag>[234])(?P<msign>[-−–])"
    r"|(?P<ssign>[-−–])"
    r")"
    r"(?![A-Za-z0-9])"
)

# Single-charge & multivalent battery cations (case-sensitive).
# Note: V requires an explicit oxidation digit (2-5) so voltage notation like "4.5 V+" is never superscripted.
# K+ additionally checks for non-numeric context at replacement time so "100 K+ cycles" stays untouched.
_CATION_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?:"
    r"(?P<sym>Li|Na|K|Ag|Cu|Mg|Ca|Zn|Fe|Ni|Mn|Co|Al|Ti|Zr|La|In|Sc|Ge|Sn|Rb|Cs|Cr|Nb|Ta|H|Y)"
    r"(?P<mag>[23456]?)"
    r"|(?P<vsym>V)(?P<vmag>[2345])"
    r")\+"
    r"(?![A-Za-z0-9+])"
)
_PRECEDING_NUMERIC_CTX_RE = re.compile(r"\d\s+$")

# Spaced "Li + conductivity / transport / ion" from OpenAlex/PDF abstracts
_SPACED_LI_PLUS_RE = re.compile(
    r"(?<![A-Za-z0-9])Li\s+\+(?=\s+(?:conductiv|transport|ion|diffus|migrat|flux|transfer|desolv|solvat|plat|strip|intercal|insert|mobilit|conduction))",
    re.IGNORECASE,
)

# Halide / oxide / sulfide monoatomic anions ONLY with explicit Unicode minus or followed by ion/anion
_HALIDE_ANION_UNICODE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?P<sym>F|Cl|Br|I)−(?![A-Za-z0-9])"
)
_HALIDE_ANION_CTX_RE = re.compile(
    r"(?<![A-Za-z0-9])(?P<sym>F|Cl|Br|I)[-–](?=\s+(?:ion|ions|anion|anions|transport|migration|conductivity)\b)"
)
_CHALCOGEN_DIANION_RE = re.compile(
    r"(?<![A-Za-z0-9])(?P<sym>O|S)2(?P<sign>−|[-–](?=\s+(?:ion|ions|anion|anions)\b))"
)

# =============================================================================
# Pass 3: Electrochemistry Units & Powers of 10 (Superscripts)
# =============================================================================

# Slash units with positive area/volume exponents (e.g., mAh/cm2, mA h/cm2, mg/cm2, g/cm3, m2/g)
_SLASH_AREA_UNIT_RE = re.compile(
    r"(?P<prefix>mA\s?h|mA|uA|µA|μA|A\s?h|A|mg|ug|µg|μg|g|mW|Wh|W|kW|J|mJ|mol|mmol|Ω|Ohm)/"
    r"(?P<base>cm|mm|m)\^?(?P<exp>[23])(?![A-Za-z0-9])"
)

# Standalone positive area/volume units in clear numeric or electrochemistry contexts (e.g., 200 cm2, Ω cm2, Ohm cm2, m2/g)
_STANDALONE_AREA_UNIT_RE = re.compile(
    r"(?:(?<=\d)|(?<=\d\s)|(?<=[⁰¹²³⁴⁵⁶⁷⁸⁹]\s)|(?<=Ω\s)|(?<=Ohm\s)|(?<=ohm\s)|(?<=·)|(?<=·\s)|(?<=\()|(?<=/))"
    r"(?P<base>cm|mm|m)\^?(?P<exp>[23])"
    r"(?=(?:\s|/|\)|,|;|\.|$|s[-−–^]))"
)

# Leading cm2/cm3/mm2/mm3 at the very start of a truncated snippet (e.g., "cm2, an areal capacity...")
# or m2/g / cm2/s unit prefixes without a preceding digit
_LEADING_AREA_UNIT_RE = re.compile(
    r"(?:(?<=^)(?P<lead_base>cm|mm)|(?<![A-Za-z0-9])(?P<slash_base>cm|mm|m)(?=\^?[23]/(?:g|kg|s|h|L|mL)\b))"
    r"\^?(?P<exp>[23])"
    r"(?=(?:\s|/|\)|,|;|\.|$|s[-−–^]))"
)

# Negative-exponent SI & electrochemistry units (e.g., cm-2, cm -2, cm−1, cm–2, g-1, kg-1, Ah-1, s-1, L-1, mol-1)
_NEG_CM_UNIT_RE = re.compile(
    r"(?<![A-Za-z])(?P<base>cm|mm|m)(?:\s*\^|\s)?(?P<sign>[-−–])(?P<exp>[123])(?![A-Za-z0-9])"
)

# Units like g-1, kg-1, Ah-1, mAh-1, mol-1, s-1, h-1, K-1, L-1 (requires unit context for single-letter bases)
_NEG_MULTI_UNIT_RE = re.compile(
    r"(?<![A-Za-z])(?P<base>kg|mAh|Ah|mol)(?:\s*\^|\s)?(?P<sign>[-−–])(?P<exp>[123])(?![A-Za-z0-9])"
)

_NEG_SINGLE_UNIT_RE = re.compile(
    r"(?:(?<=mAh\s)|(?<=mA h\s)|(?<=mA\s)|(?<=Wh\s)|(?<=W h\s)|(?<=mW\s)|(?<=kW\s)|(?<=mg\s)|(?<=mL\s)|"
    r"(?<=cm²\s)|(?<=cm2\s)|(?<=m²\s)|(?<=m2\s)|(?<=mV\s)|(?<=mol\s)|(?<=mol⁻¹\s)|"
    r"(?<=S\s)|(?<=F\s)|(?<=J\s)|(?<=W\s)|(?<=V\s)|(?<=A\s)|(?<=g\s)|(?<=·)|(?<=·\s))"
    r"(?P<base>g|s|h|L|K)(?:\s*\^|\s)?(?P<sign>[-−–])(?P<exp>[123])(?![A-Za-z0-9])"
)

# Scientific notation powers of 10:
# 1a) Explicit caret syntax (e.g., 10^-4, 10^−4, 1×10^-3, 1.2 x 10^-4)
_SCI_CARET_RE = re.compile(
    r"(?P<lead>(?:(?:\d\s*[xX]|[×·*])\s*10|(?<![A-Za-z0-9.])10))\^(?P<csign>[+-−–]?)(?P<cexp>\d{1,2})(?![A-Za-z0-9])"
)
# 1b) Explicit multiplication operator + 10±N (e.g., 8.2 × 10-4, 8.2 × 10−4, 2.2 × 10–4, 1×10-3, 1.2 x 10-4).
# Requires a digit before x/X so English words ending in 'x' (e.g. "approx 10-20 °C", "redox 10-20 mS/cm") never match.
_SCI_MULT_RE = re.compile(
    r"(?P<lead>(?:\d\s*[xX]|[×·*])\s*10)(?P<sign>[+-−–])(?P<exp>\d{1,2})(?![A-Za-z0-9])"
)
# 2) Paired conductivity/diffusivity ranges like "10-8 to 10-5 S/cm" or "10−8 to 10−5 S/cm"
_SCI_PAIRED_RANGE_RE = re.compile(
    r"(?<![A-Za-z0-9.])10[-−–](?P<e1>\d{1,2})(?P<mid>\s+(?:to|~|–|—|-)\s+)10[-−–](?P<e2>\d{1,2})"
    r"(?=\s*(?:S|mS|µS|μS|cm|Ω|Torr|Pa|bar)\b)"
)
# 3) Bare 10-N before scientific units: restricted to single-digit exponents (1-9) and excluding mS/cm
# so ascending numeric ranges (e.g., "10-20 mS/cm", "10-50 Pa", "10-12 Pa", "10−20 °C") are never corrupted.
_SCI_BEFORE_UNIT_RE = re.compile(
    r"(?<![A-Za-z0-9.])10[-−–](?P<exp>[1-9])(?=\s*(?:S/cm|S\s*cm|cm²/s|cm2/s|cm²\s*s|cm2\s*s|Torr|Pa)\b)"
)

# =============================================================================
# Pass 4: Strict Chemical Formula Token Parser (Subscripts)
# =============================================================================

_COUNT_RE = re.compile(r"\d+(?:\.\d+|/\d+)?")
# Splits text into candidate chemical tokens while keeping parentheses, brackets, and fractional stoichiometries (e.g. LiNi1/3Co1/3Mn1/3O2) intact
_TOKEN_SPLIT_RE = re.compile(r"([A-Za-z0-9()\[\].]+(?:/\d+[A-Za-z0-9()\[\].]*)*)")
_TRAILING_CITATION_BRACKET_RE = re.compile(r"\[\d+\]$")
_GREEK_PREFIX_RE = re.compile(r"^[αβγδλ]-")


def _to_sub(digits: str) -> str:
    """Convert ASCII digits in a stoichiometry string to Unicode subscripts (keeping '.')."""
    return digits.translate(_SUB_TRANS)


def _to_sup(text: str) -> str:
    """Convert ASCII digits and +/- signs to Unicode superscripts."""
    return text.translate(_SUP_TRANS)


def _is_valid_stoichiometry(num_str: str) -> bool:
    """
    Validate that a stoichiometry string is chemically plausible:
    - Decimals like '0.6', '0.33', '1.3', '5.5' are valid.
    - Fractions like '1/3', '2/3', '1/2', '5/6' are valid (non-integer ratios < 100).
    - Leading-zero integers like '01', '0565' are rejected (IPC/patent codes).
    - Integers >= 100 are rejected (prevents commercial codes like 622, 811, 2032, 500).
    """
    if "/" in num_str:
        num_part, den_part = num_str.split("/", 1)
        if not num_part or not den_part:
            return False
        if num_part.startswith("0") or den_part.startswith("0"):
            return False
        num_val = int(num_part)
        den_val = int(den_part)
        return 1 <= num_val < 100 and 2 <= den_val < 100 and (num_val % den_val != 0)
    if "." in num_str:
        int_part, frac_part = num_str.split(".", 1)
        if not int_part or not frac_part:
            return False
        if len(int_part) > 1 and int_part.startswith("0"):
            return False
        return float(num_str) < 100.0
    if num_str.startswith("0"):
        return False
    return 1 <= int(num_str) < 100


def _parse_chemical_segment(
    segment: str,
    *,
    allow_variable_suffix: bool = True,
) -> Optional[Tuple[str, int, bool]]:
    """
    Recursively parse a candidate chemical formula segment into:
        `(formatted_unicode_str, element_count, has_digit)`
    Returns `None` if ANY character cannot be strictly accounted for as valid
    IUPAC chemical elements, valid stoichiometry counts, or balanced chemical groups.
    """
    n = len(segment)
    if n == 0:
        return None

    out: List[str] = []
    idx = 0
    elem_count = 0
    has_digit = False

    while idx < n:
        ch = segment[idx]

        # Parenthesized or bracketed chemical group: e.g., (Ni0.6Co0.2Mn0.2), [Ni0.5Mn1.5], (PO4)3, [Fe(CN)6], (TFSI)2
        if ch in ("(", "["):
            open_ch = ch
            close_ch = ")" if ch == "(" else "]"
            depth = 0
            close_idx = -1
            for j in range(idx, n):
                if segment[j] == open_ch:
                    depth += 1
                elif segment[j] == close_ch:
                    depth -= 1
                    if depth == 0:
                        close_idx = j
                        break
            if close_idx <= idx + 1:
                return None
            inner = segment[idx + 1 : close_idx]
            if inner in _KNOWN_LIGANDS:
                inner_fmt = inner
                inner_elems = 2  # polyatomic ligand counts as multi-element group
                inner_has_digit = False
            else:
                parsed_inner = _parse_chemical_segment(
                    inner, allow_variable_suffix=allow_variable_suffix
                )
                if parsed_inner is None:
                    return None
                inner_fmt, inner_elems, inner_has_digit = parsed_inner

            idx = close_idx + 1
            elem_count += inner_elems
            has_digit = has_digit or inner_has_digit

            # Optional stoichiometry immediately after closing ')' or ']'
            m_cnt = _COUNT_RE.match(segment, idx)
            if m_cnt:
                num_str = m_cnt.group(0)
                if not _is_valid_stoichiometry(num_str):
                    return None
                out.append(f"{open_ch}{inner_fmt}{close_ch}{_to_sub(num_str)}")
                idx = m_cnt.end()
                has_digit = True
            else:
                out.append(f"{open_ch}{inner_fmt}{close_ch}")
            continue

        if ch in (")", "]"):
            return None

        # Element symbol (case-sensitive: try 2-letter IUPAC element first, then 1-letter)
        sym: Optional[str] = None
        if idx + 2 <= n and segment[idx : idx + 2] in _ELEMENTS_2:
            sym = segment[idx : idx + 2]
            idx += 2
        elif ch in _ELEMENTS_1:
            sym = ch
            idx += 1
        else:
            return None

        elem_count += 1
        out.append(sym)

        # Optional numeric stoichiometry right after element
        m_cnt = _COUNT_RE.match(segment, idx)
        if m_cnt:
            num_str = m_cnt.group(0)
            if not _is_valid_stoichiometry(num_str):
                return None
            out.append(_to_sub(num_str))
            idx = m_cnt.end()
            has_digit = True
        elif allow_variable_suffix and idx < n and segment[idx] in ("x", "y", "z"):
            # Allow variable stoichiometry letters (e.g., LixZryP2S6, LiMgSx, Lix[Ni0.5Mn1.5]O4)
            # only if followed by another uppercase element, group delimiter, or end-of-segment
            if idx + 1 == n or segment[idx + 1].isupper() or segment[idx + 1] in "()[]":
                out.append(segment[idx])
                idx += 1

    return ("".join(out), elem_count, has_digit)


def _outer_delimiter_wraps_all(text: str, open_ch: str, close_ch: str) -> bool:
    """Return True if `text` starts with `open_ch`, ends with `close_ch`, and that pair wraps the entire string."""
    if not (text.startswith(open_ch) and text.endswith(close_ch)):
        return False
    depth = 0
    for i, c in enumerate(text):
        if c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0 and i < len(text) - 1:
                return False
    return depth == 0


def _format_formula_token(token: str) -> str:
    """Format one alphanumeric/parenthesized/bracketed token if and only if it is a valid chemical formula."""
    if not any("0" <= c <= "9" for c in token):
        return token
    if token in _NON_CHEMICAL_ACRONYMS:
        return token

    # Strip trailing sentence period first (e.g., "(LiFePO4)." -> "(LiFePO4)" + ".")
    trail_dot = ""
    core = token
    while core.endswith("."):
        trail_dot = "." + trail_dot
        core = core[:-1]

    # Strip trailing numeric citation brackets (e.g., "LiFePO4[1]" -> "LiFePO4" + "[1]")
    trail_cite = ""
    while True:
        m_cite = _TRAILING_CITATION_BRACKET_RE.search(core)
        if not m_cite:
            break
        trail_cite = m_cite.group(0) + trail_cite
        core = core[: m_cite.start()]

    # Strip unbalanced outer parentheses or brackets wrapping part of a phrase (e.g., "(70Li2S", "LiCoO2]")
    lead_wrap = ""
    trail_wrap = ""
    changed = True
    while changed and core:
        changed = False
        if core.startswith("(") and core.count("(") > core.count(")"):
            lead_wrap += "("
            core = core[1:]
            changed = True
        elif core.startswith("[") and core.count("[") > core.count("]"):
            lead_wrap += "["
            core = core[1:]
            changed = True
        elif core.endswith(")") and core.count(")") > core.count("("):
            trail_wrap = ")" + trail_wrap
            core = core[:-1]
            changed = True
        elif core.endswith("]") and core.count("]") > core.count("["):
            trail_wrap = "]" + trail_wrap
            core = core[:-1]
            changed = True

    # Unwrap balanced outer (...) or [...] that wrap the entire token (e.g., "(LiFePO4)", "[LiFePO4]")
    for open_ch, close_ch in (("(", ")"), ("[", "]")):
        if _outer_delimiter_wraps_all(core, open_ch, close_ch):
            inner_fmt = _format_formula_token(core[1:-1])
            return f"{lead_wrap}{open_ch}{inner_fmt}{close_ch}{trail_wrap}{trail_cite}{trail_dot}"

    if not core or not any("0" <= c <= "9" for c in core):
        return token
    if core in _NON_CHEMICAL_ACRONYMS:
        return token

    # Optional leading stoichiometry prefix (e.g., "70Li2S", "30P2S5", "0.5Li2MnO3", "2H2O").
    # Kept normal-size while the chemical formula remainder is validated and subscripted.
    lead_stoich = ""
    m_lead = _COUNT_RE.match(core)
    if m_lead and m_lead.end() < len(core):
        candidate_prefix = m_lead.group(0)
        remainder = core[m_lead.end() :]
        if (
            _is_valid_stoichiometry(candidate_prefix)
            and (remainder[0].isupper() or remainder[0] in "([")
            and remainder not in _NON_CHEMICAL_ACRONYMS
            and any("0" <= c <= "9" for c in remainder)
        ):
            lead_stoich = candidate_prefix
            core = remainder

    # Single-element whitelist check (e.g., H2, O2, N2, S8)
    if core in _SAFE_SINGLE_ELEMENT_FORMULAS:
        parsed = _parse_chemical_segment(core, allow_variable_suffix=False)
        if parsed is not None:
            return f"{lead_wrap}{lead_stoich}{parsed[0]}{trail_wrap}{trail_cite}{trail_dot}"

    parsed = _parse_chemical_segment(core, allow_variable_suffix=True)
    if parsed is None:
        if "/" in token:
            return "/".join(_format_formula_token(part) for part in token.split("/"))
        return token

    formatted, elem_count, has_digit = parsed
    if not has_digit:
        return token

    # Require >= 2 distinct element positions unless explicitly in _SAFE_SINGLE_ELEMENT_FORMULAS
    if elem_count < 2:
        if "/" in token:
            return "/".join(_format_formula_token(part) for part in token.split("/"))
        return token

    return f"{lead_wrap}{lead_stoich}{formatted}{trail_wrap}{trail_cite}{trail_dot}"


def _format_polyatomic_ion_match(match: re.Match[str]) -> str:
    raw_formula = match.group("formula")
    mag = match.group("mag") or ""
    sign = match.group("msign") or match.group("ssign") or "-"
    # Format subscripts inside the formula part (except organic acronyms like TFSI/FSI/DFOB/BOB/OTf)
    if raw_formula in _KNOWN_LIGANDS or not any(c.isdigit() for c in raw_formula):
        base = raw_formula
    else:
        parsed = _parse_chemical_segment(raw_formula, allow_variable_suffix=False)
        base = parsed[0] if parsed is not None else raw_formula
    charge = _to_sup(f"{mag}{sign}")
    return f"{base}{charge}"


# =============================================================================
# Public API
# =============================================================================


def format_chem_text(text: Optional[str]) -> str:
    """
    Format plain-ASCII chemical formulas, ions, and electrochemistry units into
    Unicode subscripts/superscripts for presentation layers (UI & exports).

    - Idempotent: `format_chem_text(format_chem_text(s)) == format_chem_text(s)`.
    - Strictly protects commercial shorthand (`NCM622`, `NCM811`, `CR2032`),
      IPC/CPC codes (`H01M 10/0565`), patent IDs, URLs/DOIs, dates, model IDs, and filenames.
    - Used strictly at presentation layers (including Verbatim Evidence Quote displays/exports)
      so stored backend quote strings remain unmodified for PDF grounding verification.
    """
    if text is None:
        return ""
    raw = str(text)
    if not raw:
        return ""

    # Pass 1: Mask protected spans using PUA sentinels (zero ASCII letters -> never match chem tokens)
    placeholders: List[str] = []

    def _mask(match: re.Match[str]) -> str:
        idx = len(placeholders)
        placeholders.append(match.group(0))
        return f"\uE000{idx}\uE001"

    working = raw
    for pat in _PROTECTED_PATTERNS:
        working = pat.sub(_mask, working)

    # Pass 2: Format ions & charges (masking results so Pass 4 won't alter them)
    def _mask_formatted(val: str) -> str:
        idx = len(placeholders)
        placeholders.append(val)
        return f"\uE000{idx}\uE001"

    working = _SPACED_LI_PLUS_RE.sub(lambda _: _mask_formatted("Li⁺"), working)
    working = _POLYATOMIC_ION_RE.sub(
        lambda m: _mask_formatted(_format_polyatomic_ion_match(m)),
        working,
    )
    def _replace_cation(match: re.Match[str]) -> str:
        sym = match.group("sym") or match.group("vsym")
        mag = match.group("mag") if match.group("sym") else match.group("vmag")
        # Protect numeric contexts like "100 K+ cycles" or "300 K+ operation"
        if sym == "K" and not mag and _PRECEDING_NUMERIC_CTX_RE.search(match.string[: match.start()]):
            return match.group(0)
        return _mask_formatted(f"{sym}{_to_sup((mag or '') + '+')}")

    working = _CATION_RE.sub(_replace_cation, working)
    working = _HALIDE_ANION_UNICODE_RE.sub(
        lambda m: _mask_formatted(f"{m.group('sym')}⁻"),
        working,
    )
    working = _HALIDE_ANION_CTX_RE.sub(
        lambda m: _mask_formatted(f"{m.group('sym')}⁻"),
        working,
    )
    working = _CHALCOGEN_DIANION_RE.sub(
        lambda m: _mask_formatted(f"{m.group('sym')}²⁻"),
        working,
    )

    # Pass 3: Format electrochemistry units & scientific notation powers of 10
    working = _SCI_CARET_RE.sub(
        lambda m: f"{m.group('lead')}{_to_sup((m.group('csign') or '') + m.group('cexp'))}",
        working,
    )
    working = _SCI_MULT_RE.sub(
        lambda m: f"{m.group('lead')}{_to_sup(m.group('sign') + m.group('exp'))}",
        working,
    )
    working = _SCI_PAIRED_RANGE_RE.sub(
        lambda m: f"10{_to_sup('-' + m.group('e1'))}{m.group('mid')}10{_to_sup('-' + m.group('e2'))}",
        working,
    )
    working = _SCI_BEFORE_UNIT_RE.sub(
        lambda m: f"10{_to_sup('-' + m.group('exp'))}",
        working,
    )

    working = _SLASH_AREA_UNIT_RE.sub(
        lambda m: f"{m.group('prefix')}/{m.group('base')}{_to_sup(m.group('exp'))}",
        working,
    )
    working = _STANDALONE_AREA_UNIT_RE.sub(
        lambda m: f"{m.group('base')}{_to_sup(m.group('exp'))}",
        working,
    )
    working = _LEADING_AREA_UNIT_RE.sub(
        lambda m: f"{m.group('lead_base') or m.group('slash_base')}{_to_sup(m.group('exp'))}",
        working,
    )
    working = _NEG_CM_UNIT_RE.sub(
        lambda m: f"{m.group('base')}{_to_sup('-' + m.group('exp'))}",
        working,
    )
    working = _NEG_MULTI_UNIT_RE.sub(
        lambda m: f"{m.group('base')}{_to_sup('-' + m.group('exp'))}",
        working,
    )
    working = _NEG_SINGLE_UNIT_RE.sub(
        lambda m: f"{m.group('base')}{_to_sup('-' + m.group('exp'))}",
        working,
    )

    # Pass 4: Strict chemical formula subscripting on remaining unmasked tokens
    working = _TOKEN_SPLIT_RE.sub(lambda m: _format_formula_token(m.group(1)), working)

    # Pass 5: Restore masked spans in reverse order (safe if nested)
    for idx in range(len(placeholders) - 1, -1, -1):
        working = working.replace(f"\uE000{idx}\uE001", placeholders[idx])

    return working


def format_chem_optional(text: Optional[str]) -> Optional[str]:
    """Format an optional string, preserving `None`."""
    if text is None:
        return None
    return format_chem_text(text)


def format_chem_value(value: Any) -> Any:
    """Format string values while preserving numbers, booleans, and `None` untouched."""
    if isinstance(value, str):
        return format_chem_text(value)
    return value


def format_chem_dataframe(
    df: pd.DataFrame,
    *,
    exclude_columns: Sequence[str] = (),
) -> pd.DataFrame:
    """Return a copy of `df` with string cells formatted, skipping excluded/URL/ID columns."""
    if df is None or df.empty:
        return df
    excluded = set(exclude_columns)
    out = df.copy()
    for col in out.columns:
        if col in excluded:
            continue
        if out[col].dtype == object or pd.api.types.is_string_dtype(out[col]):
            out[col] = out[col].map(lambda v: format_chem_text(v) if isinstance(v, str) else v)
    return out
