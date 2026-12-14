"""
Patent Intelligence & IP-Analyst Engine for Li-Scout (Tab 3 Backend).

Provides:
- `rapidfuzz` (MIT) primary assignee normalization & dynamic fuzzy clustering
  (with a deterministic pure-Python `difflib` fallback when `rapidfuzz` is unavailable)
- 4-bucket assignee categorization:
  * Battery Cell Makers (`AssigneeCategory.CELL_MAKER`)
  * Auto OEMs (`AssigneeCategory.AUTO_OEM`)
  * Universities / Institutes (`AssigneeCategory.UNIVERSITY_INSTITUTE`)
  * Startups / Material Suppliers (`AssigneeCategory.MATERIAL_STARTUP`)
- Simple Family deduplication + deterministic representative selection + family-size ranking
- Assignee x CPC sub-technology white-space matrix & opportunity ranking on unique families
- Tab 1 PI & institution-to-patent fuzzy crossover matcher (handling name inversions,
  initials, and rejecting shared-surname-only false positives)
- Claim 1 structured breakdown helper supporting both direct text paste and patent PDF
  upload (via `scouting.pdf_reader.read_pdf`), with deterministic offline IP heuristics
  and optional Gemini LLM enhancement
- End-to-end `analyze_patent_landscape` orchestrator returning `PatentLandscapeSummary`
"""

from __future__ import annotations

import difflib
from functools import lru_cache
import io
import json
import logging
import re
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from models import (
    AssigneeCategory,
    Claim1ReviewCard,
    LiteratureScoutEntry,
    PaperRecord,
    PaperToPatentMatch,
    PatentFamilySummary,
    PatentLandscapeSummary,
    PatentRecord,
    coerce_optional_str,
)
from patents.parser import (
    build_lens_patent_url,
    filter_patents_by_ipc_cpc,
    match_ipc_cpc_presets,
    normalize_ipc_cpc_code,
    normalize_lens_patent_url,
    normalize_publication_number,
)
from scouting.domain_config import (
    DEFAULT_TIER2_MODEL,
    DEFAULT_TRANSIENT_BACKOFF_BASE_SEC,
    DEFAULT_TRANSIENT_MAX_RETRIES,
    IPC_CPC_PRESETS,
)
from scouting.extractor import (
    FatalAPIError,
    HardQuotaError,
    _format_fatal_api_error,
    _inspect_empty_interaction,
    _is_rate_or_quota_429,
    is_fatal_api_error,
    is_hard_quota_error,
    is_transient_rate_error,
    redact_api_keys,
)
from scouting.pdf_reader import read_pdf

logger = logging.getLogger(__name__)


# =============================================================================
# Lazy Optional Dependency Loaders (rapidfuzz primary + pure-Python fallback)
# =============================================================================


_RAPIDFUZZ_UNSET = object()
_RAPIDFUZZ_MODULE_CACHE: Any = _RAPIDFUZZ_UNSET


def _import_rapidfuzz() -> Any:
    """Lazily import `rapidfuzz` once and cache the lookup (MIT primary fuzzy matching engine)."""
    global _RAPIDFUZZ_MODULE_CACHE
    if _RAPIDFUZZ_MODULE_CACHE is _RAPIDFUZZ_UNSET:
        try:
            import rapidfuzz  # type: ignore[import-not-found]

            _RAPIDFUZZ_MODULE_CACHE = rapidfuzz
        except ImportError:
            _RAPIDFUZZ_MODULE_CACHE = None
    return _RAPIDFUZZ_MODULE_CACHE


def _import_google_genai() -> Tuple[Any, Any]:
    """Lazily import `google.genai` only when LLM Claim 1 analysis is explicitly enabled."""
    try:
        from google import genai as google_genai
        from google.genai import types as google_genai_types

        return google_genai, google_genai_types
    except ImportError:  # pragma: no cover
        return None, None


def get_fuzzy_backend() -> str:
    """Return `'rapidfuzz'` when rapidfuzz is available, else `'difflib_fallback'`."""
    return "rapidfuzz" if _import_rapidfuzz() is not None else "difflib_fallback"


def _fuzzy_ratio(a: str, b: str) -> float:
    """Compute [0..100] string similarity using rapidfuzz.fuzz.ratio or difflib fallback."""
    if not a or not b:
        return 0.0
    rf = _import_rapidfuzz()
    if rf is not None:
        return float(rf.fuzz.ratio(a, b))
    return round(difflib.SequenceMatcher(None, a, b).ratio() * 100.0, 2)


def _fuzzy_token_sort_ratio(a: str, b: str) -> float:
    """Compute [0..100] token-order-insensitive similarity via rapidfuzz or fallback."""
    if not a or not b:
        return 0.0
    rf = _import_rapidfuzz()
    if rf is not None:
        return float(rf.fuzz.token_sort_ratio(a, b))
    sa = " ".join(sorted(a.split()))
    sb = " ".join(sorted(b.split()))
    return round(difflib.SequenceMatcher(None, sa, sb).ratio() * 100.0, 2)


def _fuzzy_token_set_ratio(a: str, b: str) -> float:
    """Compute [0..100] token-set similarity via rapidfuzz or fallback."""
    if not a or not b:
        return 0.0
    rf = _import_rapidfuzz()
    if rf is not None:
        return float(rf.fuzz.token_set_ratio(a, b))
    set_a = set(a.split())
    set_b = set(b.split())
    inter = sorted(set_a & set_b)
    diff_ab = sorted(set_a - set_b)
    diff_ba = sorted(set_b - set_a)
    t0 = " ".join(inter)
    t1 = " ".join(inter + diff_ab).strip()
    t2 = " ".join(inter + diff_ba).strip()
    candidates = [
        difflib.SequenceMatcher(None, t0, t1).ratio() if t0 else 0.0,
        difflib.SequenceMatcher(None, t0, t2).ratio() if t0 else 0.0,
        difflib.SequenceMatcher(None, t1, t2).ratio(),
    ]
    return round(max(candidates) * 100.0, 2)


# =============================================================================
# Assignee Normalization, Canonical Aliases & 4-Bucket Categorization
# =============================================================================

_PREFIX_BOILERPLATE_RE = re.compile(
    r"^(?:the\s+)?(?:board\s+of\s+trustees\s+of\s+(?:the\s+)?|"
    r"the\s+regents\s+of\s+(?:the\s+)?|regents\s+of\s+(?:the\s+)?|"
    r"trustees\s+of\s+(?:the\s+)?|president\s+and\s+fellows\s+of\s+(?:the\s+)?|"
    r"research\s+foundation\s+of\s+(?:the\s+)?)",
    re.IGNORECASE,
)

_LEGAL_SUFFIX_TOKENS = frozenset(
    {
        "co",
        "company",
        "corp",
        "corporation",
        "inc",
        "incorporated",
        "ltd",
        "limited",
        "llc",
        "llp",
        "lp",
        "gmbh",
        "ag",
        "kk",
        "kabushiki",
        "kaisha",
        "sa",
        "spa",
        "srl",
        "bv",
        "nv",
        "plc",
        "pte",
        "holdings",
        "holding",
        "group",
        "operating",
    }
)

_ORG_ABBREV_MAP: Dict[str, str] = {
    "univ": "university",
    "inst": "institute",
    "tech": "technology",
    "intl": "international",
    "natl": "national",
    "lab": "laboratory",
    "labs": "laboratories",
    "chem": "chemical",
    "elec": "electric",
    "mat": "materials",
}

# Canonical Li-ion battery patent assignee registry:
# canonical_name -> (AssigneeCategory, tuple of known raw/cleaned aliases)
_CANONICAL_ASSIGNEE_REGISTRY: Dict[str, Tuple[AssigneeCategory, Tuple[str, ...]]] = {
    # --- Battery Cell Makers ---
    "CATL": (
        AssigneeCategory.CELL_MAKER,
        (
            "catl",
            "contemporary amperex technology",
            "contemporary amperex",
            "ningde contemporary amperex technology",
            "宁德时代",
            "宁德时代新能源科技股份有限公司",
        ),
    ),
    "BYD": (
        AssigneeCategory.CELL_MAKER,
        (
            "byd",
            "byd company",
            "byd auto",
            "findreams battery",
            "findreams",
            "fudi battery",
            "比亚迪",
            "弗迪电池",
        ),
    ),
    "LG Energy Solution": (
        AssigneeCategory.CELL_MAKER,
        (
            "lg energy solution",
            "lges",
            "lg chem",
            "lg chemical",
            "lg energy",
            "lg new energy",
        ),
    ),
    "Samsung SDI": (
        AssigneeCategory.CELL_MAKER,
        (
            "samsung sdi",
            "samsung sdi battery",
            "samsung electronics sdi",
        ),
    ),
    "Panasonic": (
        AssigneeCategory.CELL_MAKER,
        (
            "panasonic",
            "panasonic energy",
            "panasonic holdings",
            "panasonic intellectual property management",
            "panasonic ip man",
            "panasonic ip management",
            "sanyo electric",
            "prime planet energy solutions",
            "ppes",
        ),
    ),
    "SK On": (
        AssigneeCategory.CELL_MAKER,
        (
            "sk on",
            "sk innovation",
            "sk battery",
        ),
    ),
    "CALB": (
        AssigneeCategory.CELL_MAKER,
        (
            "calb",
            "china aviation lithium battery",
            "中创新航",
        ),
    ),
    "Gotion High-Tech": (
        AssigneeCategory.CELL_MAKER,
        (
            "gotion",
            "gotion high tech",
            "guoxuan high tech",
            "hefei guoxuan high tech power energy",
            "国轩高科",
        ),
    ),
    "EVE Energy": (
        AssigneeCategory.CELL_MAKER,
        (
            "eve energy",
            "eve power",
            "huizhou eve energy",
            "亿纬锂能",
        ),
    ),
    "SVOLT": (
        AssigneeCategory.CELL_MAKER,
        (
            "svolt",
            "svolt energy technology",
            "fengchao energy",
            "fengchao energy technology",
            "fengchao energy technology wuxi",
            "蜂巢能源",
        ),
    ),
    "Sunwoda": (
        AssigneeCategory.CELL_MAKER,
        (
            "sunwoda",
            "sunwoda electronic",
            "sunwoda evb",
            "欣旺达",
        ),
    ),
    "Envision AESC": (
        AssigneeCategory.CELL_MAKER,
        (
            "envision aesc",
            "aesc",
            "aesc japan",
            "envision aesc japan",
            "automotive energy supply",
            "远景动力",
        ),
    ),
    "Farasis Energy": (
        AssigneeCategory.CELL_MAKER,
        (
            "farasis",
            "farasis energy",
            "孚能科技",
        ),
    ),
    "ATL": (
        AssigneeCategory.CELL_MAKER,
        (
            "amperex technology",
            "atl",
            "dongguan amperex technology",
            "ningde amperex",
            "ningde amperex technology",
        ),
    ),
    "Northvolt": (
        AssigneeCategory.CELL_MAKER,
        ("northvolt", "northvolt ab", "northvolt labs"),
    ),
    "Lishen": (
        AssigneeCategory.CELL_MAKER,
        ("lishen", "tianjin lishen battery", "力神"),
    ),
    "Murata Manufacturing": (
        AssigneeCategory.CELL_MAKER,
        ("murata manufacturing", "murata"),
    ),
    # --- Auto OEMs ---
    "Toyota": (
        AssigneeCategory.AUTO_OEM,
        (
            "toyota",
            "toyota motor",
            "toyota jidosha",
            "toyota jidosha kabushiki kaisha",
            "toyota central r d labs",
            "丰田",
        ),
    ),
    "Honda": (
        AssigneeCategory.AUTO_OEM,
        ("honda", "honda motor", "honda giken kogyo"),
    ),
    "Nissan": (
        AssigneeCategory.AUTO_OEM,
        ("nissan", "nissan motor", "nissan jidosha"),
    ),
    "Hyundai Motor": (
        AssigneeCategory.AUTO_OEM,
        ("hyundai motor", "hyundai", "kia", "kia motors"),
    ),
    "Tesla": (
        AssigneeCategory.AUTO_OEM,
        ("tesla", "tesla motors", "maxwell technologies"),
    ),
    "Volkswagen": (
        AssigneeCategory.AUTO_OEM,
        ("volkswagen", "vw", "powerco", "powerco se"),
    ),
    "BMW": (
        AssigneeCategory.AUTO_OEM,
        ("bmw", "bayerische motoren werke"),
    ),
    "Mercedes-Benz": (
        AssigneeCategory.AUTO_OEM,
        ("mercedes benz", "daimler", "daimler ag"),
    ),
    "Ford": (
        AssigneeCategory.AUTO_OEM,
        ("ford", "ford global technologies", "ford motor"),
    ),
    "General Motors": (
        AssigneeCategory.AUTO_OEM,
        ("general motors", "gm global technology operations"),
    ),
    "Stellantis": (
        AssigneeCategory.AUTO_OEM,
        ("stellantis", "psa automobiles", "fiat chrysler"),
    ),
    "NIO": (
        AssigneeCategory.AUTO_OEM,
        ("nio", "nio nextev", "蔚来"),
    ),
    "Geely": (
        AssigneeCategory.AUTO_OEM,
        ("geely", "zhejiang geely", "zeekr", "吉利"),
    ),
    "GAC Group": (
        AssigneeCategory.AUTO_OEM,
        ("gac", "guangzhou automobile", "gac aion", "广汽"),
    ),
    "SAIC Motor": (
        AssigneeCategory.AUTO_OEM,
        ("saic", "saic motor", "上汽"),
    ),
    "China FAW": (
        AssigneeCategory.AUTO_OEM,
        (
            "china faw",
            "china faw group",
            "faw",
            "faw group",
            "first automobile works",
            "中国一汽",
            "一汽集团",
        ),
    ),
    "Rivian": (
        AssigneeCategory.AUTO_OEM,
        ("rivian", "rivian ip"),
    ),
    # --- Universities / Institutes ---
    "Stanford University": (
        AssigneeCategory.UNIVERSITY_INSTITUTE,
        (
            "stanford university",
            "leland stanford junior university",
            "stanford",
        ),
    ),
    "Tsinghua University": (
        AssigneeCategory.UNIVERSITY_INSTITUTE,
        (
            "tsinghua university",
            "tsinghua",
            "清华大学",
        ),
    ),
    "MIT": (
        AssigneeCategory.UNIVERSITY_INSTITUTE,
        (
            "mit",
            "massachusetts institute of technology",
        ),
    ),
    "Chinese Academy of Sciences": (
        AssigneeCategory.UNIVERSITY_INSTITUTE,
        (
            "chinese academy of sciences",
            "institute of physics chinese academy of sciences",
            "institute of chemistry chinese academy of sciences",
            "dalian institute of chemical physics",
            "dalian institute of chemical physics cas",
            "ningbo institute of materials technology and engineering",
            "ningbo institute materials technology eng cas",
            "qingdao institute of bioenergy and bioprocess technology",
            "qingdao institute bioenergy bioprocess technology cas",
            "shanghai institute of ceramics",
            "institute of metal research chinese academy of sciences",
            "中国科学院",
            "中科院",
        ),
    ),
    "CNRS": (
        AssigneeCategory.UNIVERSITY_INSTITUTE,
        (
            "cnrs",
            "centre national de la recherche scientifique",
            "centre nat rech scient",
        ),
    ),
    "Peking University": (
        AssigneeCategory.UNIVERSITY_INSTITUTE,
        ("peking university", "北京大学"),
    ),
    "University of California": (
        AssigneeCategory.UNIVERSITY_INSTITUTE,
        ("university of california", "uc san diego", "uc berkeley", "ucla"),
    ),
    "Zhejiang University": (
        AssigneeCategory.UNIVERSITY_INSTITUTE,
        ("zhejiang university", "浙江大学"),
    ),
    "USTC": (
        AssigneeCategory.UNIVERSITY_INSTITUTE,
        ("university of science and technology of china", "ustc", "中国科学技术大学"),
    ),
    "Central South University": (
        AssigneeCategory.UNIVERSITY_INSTITUTE,
        ("central south university", "中南大学"),
    ),
    "Beijing Institute of Technology": (
        AssigneeCategory.UNIVERSITY_INSTITUTE,
        ("beijing institute of technology", "北京理工大学"),
    ),
    "KAIST": (
        AssigneeCategory.UNIVERSITY_INSTITUTE,
        ("kaist", "korea advanced institute of science and technology"),
    ),
    "KIST": (
        AssigneeCategory.UNIVERSITY_INSTITUTE,
        ("kist", "korea institute of science and technology"),
    ),
    "AIST": (
        AssigneeCategory.UNIVERSITY_INSTITUTE,
        ("aist", "national institute of advanced industrial science and technology"),
    ),
    "NIMS": (
        AssigneeCategory.UNIVERSITY_INSTITUTE,
        ("nims", "national institute for materials science"),
    ),
    "Argonne National Laboratory": (
        AssigneeCategory.UNIVERSITY_INSTITUTE,
        ("argonne national laboratory", "uchicago argonne"),
    ),
    "Oak Ridge National Laboratory": (
        AssigneeCategory.UNIVERSITY_INSTITUTE,
        ("oak ridge national laboratory", "ut battelle"),
    ),
    "University of Maryland": (
        AssigneeCategory.UNIVERSITY_INSTITUTE,
        ("university of maryland",),
    ),
    "University of Texas at Austin": (
        AssigneeCategory.UNIVERSITY_INSTITUTE,
        ("university of texas", "university of texas at austin", "board of regents university of texas system"),
    ),
    # --- Startups / Material Suppliers ---
    "QuantumScape": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("quantumscape", "quantumscape battery"),
    ),
    "Solid Power": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("solid power", "solid power battery"),
    ),
    "Factorial Energy": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("factorial", "factorial energy"),
    ),
    "ProLogium": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("prologium", "prologium technology", "辉能"),
    ),
    "WeLion": (
        AssigneeCategory.MATERIAL_STARTUP,
        (
            "welion",
            "beijing welion new energy technology",
            "beijing welion",
            "welion new energy",
            "卫蓝新能源",
        ),
    ),
    "QingTao Energy": (
        AssigneeCategory.MATERIAL_STARTUP,
        (
            "qingtao",
            "qingtao energy",
            "qingtao kunshan energy development",
            "suzhou qingtao",
            "suzhou qingtao new energy technology",
            "qingtao new energy technology",
            "清陶能源",
        ),
    ),
    "Ganfeng Lithium": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("ganfeng", "ganfeng lithium", "ganfeng lidian", "赣锋锂业"),
    ),
    "SES AI": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("ses ai", "solidenergy systems", "ses holdings"),
    ),
    "Sila Nanotechnologies": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("sila nanotechnologies", "sila nano"),
    ),
    "Group14 Technologies": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("group14", "group14 technologies"),
    ),
    "24M Technologies": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("24m technologies", "24m"),
    ),
    "Blue Solutions": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("blue solutions", "bollore"),
    ),
    "Sepion Technologies": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("sepion", "sepion technologies"),
    ),
    "Cuberg": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("cuberg",),
    ),
    "Tinci Materials": (
        AssigneeCategory.MATERIAL_STARTUP,
        (
            "tinci",
            "tinci materials",
            "guangzhou tinci materials technology",
            "guangzhou tinci",
            "天赐材料",
        ),
    ),
    "Capchem": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("capchem", "shenzhen capchem technology", "新宙邦"),
    ),
    "Do-Fluoride": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("do fluoride", "do fluoride new materials", "多氟多"),
    ),
    "BASF": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("basf", "basf se"),
    ),
    "Umicore": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("umicore",),
    ),
    "Idemitsu Kosan": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("idemitsu", "idemitsu kosan"),
    ),
    "Mitsui Kinzoku": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("mitsui kinzoku", "mitsui mining smelting"),
    ),
    "Mitsubishi Chemical": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("mitsubishi chemical",),
    ),
    "Sumitomo Chemical": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("sumitomo chemical",),
    ),
    "Asahi Kasei": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("asahi kasei",),
    ),
    "Toray Industries": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("toray", "toray industries"),
    ),
    "Soulbrain": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("soulbrain",),
    ),
    "Arkema": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("arkema", "arkema france"),
    ),
    "Syensqo": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("syensqo", "solvay"),
    ),
    "3M": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("3m", "3m innovative properties"),
    ),
    "Semcorp": (
        AssigneeCategory.MATERIAL_STARTUP,
        ("semcorp", "yunnan energy new material", "恩捷"),
    ),
}


def _strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def _clean_org_key(name: str, *, strip_legal: bool = True, singularize: bool = False) -> str:
    """Normalize an organization name into a clean lowercase token key for exact/fuzzy matching."""
    cleaned = _strip_accents(name).lower().strip()
    cleaned = _PREFIX_BOILERPLATE_RE.sub("", cleaned)
    # Keep CJK characters and alphanumerics; turn punctuation into spaces
    cleaned = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", cleaned)
    tokens = [tok for tok in cleaned.split() if tok]
    expanded = [_ORG_ABBREV_MAP.get(tok, tok) for tok in tokens]
    if strip_legal:
        expanded = [tok for tok in expanded if tok not in _LEGAL_SUFFIX_TOKENS]
    if singularize:
        expanded = [
            tok[:-1] if len(tok) > 4 and tok.endswith("s") and not tok.endswith("ss") else tok
            for tok in expanded
        ]
    return " ".join(expanded).strip()


# Precompute lookup index from cleaned alias key -> (canonical_name, AssigneeCategory)
_EXACT_ALIAS_INDEX: Dict[str, Tuple[str, AssigneeCategory]] = {}
_FUZZY_ALIAS_CANDIDATES: List[Tuple[str, str, AssigneeCategory]] = []

for _canon, (_cat, _aliases) in _CANONICAL_ASSIGNEE_REGISTRY.items():
    for _raw_alias in (_canon, *_aliases):
        _key = _clean_org_key(_raw_alias, strip_legal=True)
        if _key:
            _EXACT_ALIAS_INDEX[_key] = (_canon, _cat)
            if len(_key) >= 5:
                _FUZZY_ALIAS_CANDIDATES.append((_key, _canon, _cat))


_UNIVERSITY_KEYWORDS_RE = re.compile(
    r"(?:\b(?:university|univ\.?|institute|inst\.?|college|academy|academia\s+sinica|"
    r"laboratory|national\s+lab|research\s+(?:center|centre|foundation|institute)|"
    r"council\s+scient\w*\s+ind\w*\s+res\w*|csir|iner\s+aec|iucf[- ]?hyu|"
    r"centre\s+nat\w*\s+rech\w*\s+scient\w*|fraunhofer|cnrs|max\s+planck|helmholtz|"
    r"polytechnic|school\s+of|faculty\s+of)\b|大学|研究所|研究院|科学院|学院)",
    re.IGNORECASE,
)
_CAS_INSTITUTE_RE = re.compile(
    r"\b(?:institute|laboratory|research|center|centre)\b.*\bcas\b|"
    r"\bcas\b.*\b(?:institute|laboratory|research)\b"
)
_AUTO_OEM_KEYWORDS_RE = re.compile(
    r"(?:\b(?:automotive|automaker|motor\s+company|motors?\s+corp|vehicle\s+tech|"
    r"mobility\s+motors)\b|汽车)",
    re.IGNORECASE,
)
_CELL_MAKER_KEYWORDS_RE = re.compile(
    r"(?:\b(?:battery\s+cell|power\s+battery|gigafactory|lithium\s+battery\s+co)\b|动力电池)",
    re.IGNORECASE,
)
_MATERIAL_STARTUP_KEYWORDS_RE = re.compile(
    r"(?:\b(?:materials?|chemical|electrolyte|solid[- ]?state|battery|energy|lithium|"
    r"polymer|nano\w*|labs?|technolog\w*|inc\.?|corp\.?|ltd\.?|limited|llc|gmbh|ag|"
    r"k\.k\.?|s\.a\.?|co\.?)\b|新能源|材料|科技)",
    re.IGNORECASE,
)


def categorize_assignee(name: str) -> AssigneeCategory:
    """
    Classify an assignee into one of the 4 Li-Scout IP categories
    (Cell Maker, Auto OEM, University/Institute, Startup/Material Supplier) or Other.
    """
    cleaned = coerce_optional_str(name)
    if cleaned is None or cleaned.lower() == "unknown":
        return AssigneeCategory.OTHER

    key = _clean_org_key(cleaned, strip_legal=True)
    if key in _EXACT_ALIAS_INDEX:
        return _EXACT_ALIAS_INDEX[key][1]

    if _UNIVERSITY_KEYWORDS_RE.search(cleaned):
        return AssigneeCategory.UNIVERSITY_INSTITUTE
    if _AUTO_OEM_KEYWORDS_RE.search(cleaned):
        return AssigneeCategory.AUTO_OEM
    if _CELL_MAKER_KEYWORDS_RE.search(cleaned):
        return AssigneeCategory.CELL_MAKER
    if _MATERIAL_STARTUP_KEYWORDS_RE.search(cleaned):
        return AssigneeCategory.MATERIAL_STARTUP
    return AssigneeCategory.OTHER


_DISPLAY_TOKEN_OVERRIDES: Dict[str, str] = {
    "LLC": "LLC",
    "LLP": "LLP",
    "LP": "LP",
    "AG": "AG",
    "SA": "SA",
    "SAS": "SAS",
    "BV": "BV",
    "NV": "NV",
    "GMBH": "GmbH",
    "USA": "USA",
    "UK": "UK",
    "EV": "EV",
    "AI": "AI",
    "AGC": "AGC",
    "AMG": "AMG",
    "CAS": "CAS",
    "IP": "IP",
    "CNRS": "CNRS",
    "CSIR": "CSIR",
    "INER": "INER",
    "AEC": "AEC",
    "IUCF": "IUCF",
    "HYU": "HYU",
    "FAW": "FAW",
    "UESTC": "UESTC",
    "SK": "SK",
    "POSCO": "POSCO",
    "JK": "JK",
}


def _format_display_token(word: str, *, is_first: bool) -> str:
    core = word.rstrip(".,;:")
    punct = word[len(core) :]
    if core in _DISPLAY_TOKEN_OVERRIDES:
        return _DISPLAY_TOKEN_OVERRIDES[core] + punct
    if "-" in core:
        rebuilt = "-".join(
            _DISPLAY_TOKEN_OVERRIDES.get(seg, seg.capitalize()) if seg else ""
            for seg in core.split("-")
        )
        return rebuilt + punct
    if not is_first and core in {"OF", "FOR", "AND", "THE", "IN", "AT"}:
        return core.lower() + punct
    return core.capitalize() + punct


def _format_display_org_name(raw_name: str) -> str:
    """Clean whitespace and convert ALL-CAPS unrecognized names into readable title case."""
    s = re.sub(r"\s+", " ", raw_name).strip()
    if not s:
        return "Unknown"
    # Only title-case pure ASCII uppercase strings (preserve acronyms <= 4 chars)
    if s.isupper() and len(s) > 4:
        words = s.split(" ")
        formatted = [
            _format_display_token(w, is_first=(idx == 0))
            for idx, w in enumerate(words)
        ]
        return " ".join(formatted)
    return s


@lru_cache(maxsize=4096)
def _normalize_assignee_cached(cleaned_raw: str, fuzzy_threshold: float) -> Tuple[str, AssigneeCategory]:
    """Cached core implementation of `normalize_assignee` when `extra_aliases` is None."""
    key = _clean_org_key(cleaned_raw, strip_legal=True)
    if not key:
        return "Unknown", AssigneeCategory.OTHER

    # Exact match on canonical registry
    if key in _EXACT_ALIAS_INDEX:
        return _EXACT_ALIAS_INDEX[key]

    # Merge Chinese Academy of Sciences sub-institutes carrying explicit CAS designation
    if _CAS_INSTITUTE_RE.search(key):
        return "Chinese Academy of Sciences", AssigneeCategory.UNIVERSITY_INSTITUTE

    # Fuzzy match via rapidfuzz (primary) / difflib fallback against canonical registry
    best_score = 0.0
    best_match: Optional[Tuple[str, AssigneeCategory]] = None
    if len(key) >= 5:
        for alias_key, canon, cat in _FUZZY_ALIAS_CANDIDATES:
            if _academic_distinctive_conflict(key, alias_key):
                continue
            score = _fuzzy_token_sort_ratio(key, alias_key)
            if score > best_score:
                best_score = score
                best_match = (canon, cat)
        if best_match is not None and best_score >= fuzzy_threshold:
            return best_match

    # Unrecognized organization: clean display name & heuristic categorization
    display = _format_display_org_name(cleaned_raw)
    return display, categorize_assignee(cleaned_raw)


def normalize_assignee(
    raw_name: Optional[str],
    *,
    extra_aliases: Optional[Dict[str, Tuple[str, AssigneeCategory]]] = None,
    fuzzy_threshold: float = 84.0,
) -> Tuple[str, AssigneeCategory]:
    """
    Normalize a raw patent applicant/assignee string using canonical alias lookup
    and `rapidfuzz` fuzzy matching, returning `(canonical_name, AssigneeCategory)`.
    """
    cleaned_raw = coerce_optional_str(raw_name)
    if cleaned_raw is None:
        return "Unknown", AssigneeCategory.OTHER

    # User-provided extra aliases take precedence (bypass cache)
    if extra_aliases:
        key = _clean_org_key(cleaned_raw, strip_legal=True)
        if not key:
            return "Unknown", AssigneeCategory.OTHER
        for alias_raw, target in extra_aliases.items():
            if _clean_org_key(alias_raw, strip_legal=True) == key:
                return target

    return _normalize_assignee_cached(cleaned_raw, float(fuzzy_threshold))


_ACADEMIC_GENERIC_TOKENS = frozenset(
    {
        "university",
        "institute",
        "college",
        "academy",
        "school",
        "faculty",
        "polytechnic",
        "technology",
        "science",
        "sciences",
        "research",
        "center",
        "centre",
        "foundation",
        "laboratory",
        "laboratories",
        "national",
        "of",
        "and",
        "the",
        "for",
        "in",
        "at",
    }
)
_ACADEMIC_TRIGGER_TOKENS = frozenset(
    {"university", "institute", "college", "academy", "polytechnic", "laboratory", "laboratories"}
)


def _distinctive_academic_key(clean_key: str) -> Optional[str]:
    """Return non-generic distinctive tokens when `clean_key` contains an academic institution word."""
    tokens = clean_key.split()
    if not any(tok in _ACADEMIC_TRIGGER_TOKENS for tok in tokens):
        return None
    distinctive = [tok for tok in tokens if tok not in _ACADEMIC_GENERIC_TOKENS]
    return " ".join(distinctive).strip() or None


def _academic_distinctive_conflict(key_a: str, key_b: str, *, min_distinctive_sim: float = 82.0) -> bool:
    """
    Return True when two academic/institute keys share generic boilerplate (e.g.
    'harbin institute of technology' vs 'beijing institute of technology') while their
    distinctive place/name tokens clearly refer to different institutions.
    """
    dist_a = _distinctive_academic_key(key_a)
    dist_b = _distinctive_academic_key(key_b)
    if not dist_a or not dist_b:
        return False
    if dist_a == dist_b:
        return False
    # Allow subset containment only when the shorter distinctive name is substantial (e.g. 'california' in 'california san diego')
    toks_a = set(dist_a.split())
    toks_b = set(dist_b.split())
    if (toks_a.issubset(toks_b) or toks_b.issubset(toks_a)) and min(len(dist_a), len(dist_b)) >= 6:
        return False
    return _fuzzy_token_sort_ratio(dist_a, dist_b) < min_distinctive_sim


def _is_canonical_assignee(name: str) -> bool:
    return name in _CANONICAL_ASSIGNEE_REGISTRY


_TRUNCATED_TRAILING_STOPWORDS = frozenset(
    {"or", "of", "and", "for", "the", "in", "at", "by", "to", "with", "on", "de", "la", "du", "und", "fuer"}
)


def _has_truncated_trailing_stopword(name: str) -> bool:
    """Return True when a dynamic org name ends on a truncated trailing stop-word (e.g., '... Or')."""
    tokens = re.findall(r"[A-Za-z]+", name)
    return bool(tokens) and tokens[-1].lower() in _TRUNCATED_TRAILING_STOPWORDS


def cluster_and_normalize_assignees(
    records: Sequence[PatentRecord],
    *,
    extra_aliases: Optional[Dict[str, Tuple[str, AssigneeCategory]]] = None,
    fuzzy_threshold: float = 84.0,
) -> List[PatentRecord]:
    """
    Normalize and categorize primary and secondary/co-assignees across a batch of PatentRecords.

    Applies:
    1. Canonical registry + `rapidfuzz` matching (`normalize_assignee`).
    2. Dynamic `rapidfuzz` clustering of unrecognized company name variants
       (with `_academic_distinctive_conflict` guarding against merging distinct universities
       and trailing stop-word penalties on truncated display names).
    3. Preservation of deduplicated normalized `secondary_assignees` for co-assigned patents.
    """
    # Preliminary normalization for primary + secondary raw assignees
    prelim_primary: List[Tuple[PatentRecord, str, AssigneeCategory, bool]] = []
    prelim_secondaries: List[List[Tuple[str, AssigneeCategory, bool]]] = []

    for rec in records:
        raw_primary = rec.raw_assignees[0] if rec.raw_assignees else rec.normalized_assignee
        canon, cat = normalize_assignee(
            raw_primary,
            extra_aliases=extra_aliases,
            fuzzy_threshold=fuzzy_threshold,
        )
        prelim_primary.append((rec, canon, cat, _is_canonical_assignee(canon) or canon == "Unknown"))

        sec_list: List[Tuple[str, AssigneeCategory, bool]] = []
        raw_sec_inputs = list(rec.raw_assignees[1:]) if len(rec.raw_assignees) > 1 else list(rec.secondary_assignees)
        for raw_sec in raw_sec_inputs:
            s_canon, s_cat = normalize_assignee(
                raw_sec,
                extra_aliases=extra_aliases,
                fuzzy_threshold=fuzzy_threshold,
            )
            if s_canon == "Unknown":
                continue
            sec_list.append((s_canon, s_cat, _is_canonical_assignee(s_canon)))
        prelim_secondaries.append(sec_list)

    # Dynamic fuzzy clustering for non-canonical assignees (both primary and secondary)
    clusters: List[Dict[str, Any]] = []
    primary_cluster_idx: Dict[int, int] = {}
    secondary_cluster_idx: Dict[Tuple[int, int], int] = {}

    def _assign_cluster(display_name: str, cat: AssigneeCategory) -> Optional[int]:
        cluster_key = _clean_org_key(display_name, strip_legal=True, singularize=True)
        org_key = _clean_org_key(display_name, strip_legal=True, singularize=False)
        if not cluster_key:
            return None

        matched_cidx: Optional[int] = None
        best_score = 0.0
        for cidx, cluster in enumerate(clusters):
            if _academic_distinctive_conflict(org_key, cluster["org_key"]):
                continue
            score = _fuzzy_token_sort_ratio(cluster_key, cluster["key"])
            if score >= fuzzy_threshold and score > best_score:
                best_score = score
                matched_cidx = cidx

        if matched_cidx is None:
            matched_cidx = len(clusters)
            clusters.append(
                {
                    "key": cluster_key,
                    "org_key": org_key,
                    "names": [display_name],
                    "categories": [cat],
                }
            )
        else:
            clusters[matched_cidx]["names"].append(display_name)
            clusters[matched_cidx]["categories"].append(cat)
        return matched_cidx

    for idx, (_, display_name, cat, is_canonical) in enumerate(prelim_primary):
        if not is_canonical:
            cidx = _assign_cluster(display_name, cat)
            if cidx is not None:
                primary_cluster_idx[idx] = cidx

    for idx, sec_list in enumerate(prelim_secondaries):
        for s_idx, (display_name, cat, is_canonical) in enumerate(sec_list):
            if not is_canonical:
                cidx = _assign_cluster(display_name, cat)
                if cidx is not None:
                    secondary_cluster_idx[(idx, s_idx)] = cidx

    # Pick cleanest representative display name & consensus category per dynamic cluster
    cluster_resolved: Dict[int, Tuple[str, AssigneeCategory]] = {}
    for cidx, cluster in enumerate(clusters):
        name_counts = Counter(cluster["names"])
        # Penalize truncated trailing stop-words ('Or', 'Of', 'And'), then prefer frequent, mixed-case, shorter form
        best_name = min(
            name_counts.keys(),
            key=lambda n: (
                _has_truncated_trailing_stopword(n),
                -name_counts[n],
                n.isupper(),
                len(n),
                n,
            ),
        )
        cat_counts = Counter(cluster["categories"])
        best_cat = cat_counts.most_common(1)[0][0]
        cluster_resolved[cidx] = (best_name, best_cat)

    normalized_records: List[PatentRecord] = []
    for idx, (rec, canon, cat, is_canonical) in enumerate(prelim_primary):
        if not is_canonical and idx in primary_cluster_idx:
            canon, cat = cluster_resolved[primary_cluster_idx[idx]]

        resolved_secondaries: List[str] = []
        seen_sec: set[str] = {canon}
        for s_idx, (s_canon, _s_cat, s_is_canonical) in enumerate(prelim_secondaries[idx]):
            if not s_is_canonical and (idx, s_idx) in secondary_cluster_idx:
                s_canon, _ = cluster_resolved[secondary_cluster_idx[(idx, s_idx)]]
            if s_canon and s_canon != "Unknown" and s_canon not in seen_sec:
                seen_sec.add(s_canon)
                resolved_secondaries.append(s_canon)

        normalized_records.append(
            rec.model_copy(
                update={
                    "normalized_assignee": canon,
                    "secondary_assignees": resolved_secondaries,
                    "assignee_category": cat,
                }
            )
        )
    return normalized_records


# =============================================================================
# Simple Family Deduplication & Family-Size Ranking
# =============================================================================

_JURISDICTION_PRIORITY: Dict[str, int] = {
    "US": 6,
    "WO": 5,
    "EP": 4,
    "CN": 3,
    "JP": 2,
    "KR": 1,
}


def _representative_sort_key(rec: PatentRecord) -> Tuple[int, int, int, int, str]:
    """Deterministic ranking for picking the representative publication of a Simple Family."""
    juris_rank = _JURISDICTION_PRIORITY.get((rec.jurisdiction or "").upper(), 0)
    is_granted = 1 if re.search(r"B[12]?$", rec.publication_number) else 0
    has_abstract = 1 if rec.abstract else 0
    title_len = len(rec.title)
    return (-juris_rank, -is_granted, -has_abstract, -title_len, rec.publication_number)


def rank_families_by_size(
    families: Sequence[PatentFamilySummary],
    *,
    top_n: Optional[int] = None,
) -> List[PatentFamilySummary]:
    """Rank deduplicated patent families by descending family size (commercial value signal)."""
    ranked = sorted(
        families,
        key=lambda fam: (
            -fam.family_size,
            -len(fam.jurisdictions),
            -(fam.earliest_year or 0),
            fam.family_id,
        ),
    )
    if top_n is not None:
        return ranked[: max(0, top_n)]
    return ranked


_PUB_NUMBER_TOKEN_RE = re.compile(r"^[A-Z]{2}\d+[A-Z0-9]*$")


def _group_records_by_simple_family(
    working: Sequence[PatentRecord],
    *,
    consolidate_cross_export: bool = True,
) -> Dict[str, List[PatentRecord]]:
    """
    Group PatentRecords into Simple Families.

    When `consolidate_cross_export=True`, applies Union-Find over shared
    `simple_family_id`, `publication_number`, and `member_pub_numbers` tokens so
    overlapping Lens.org and Google Patents exports consolidate into one family.
    """
    if not consolidate_cross_export or len(working) <= 1:
        grouped: Dict[str, List[PatentRecord]] = defaultdict(list)
        for rec in working:
            fam_key = (rec.simple_family_id or rec.publication_number).strip().upper()
            grouped[fam_key].append(rec)
        return grouped

    n = len(working)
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

    for idx, rec in enumerate(working):
        fam_key = (rec.simple_family_id or rec.publication_number).strip().upper()
        if fam_key in fam_owner:
            _union(idx, fam_owner[fam_key])
        else:
            fam_owner[fam_key] = idx

        tokens: set[str] = set()
        own_pub = normalize_publication_number(rec.publication_number)
        if own_pub:
            tokens.add(own_pub)
        for raw_mem in rec.member_pub_numbers:
            norm_mem = normalize_publication_number(raw_mem)
            if norm_mem:
                tokens.add(norm_mem)
        if fam_key.startswith("FAM:") and _PUB_NUMBER_TOKEN_RE.match(fam_key[4:]):
            tokens.add(fam_key[4:])

        for tok in tokens:
            if tok in pub_owner:
                _union(idx, pub_owner[tok])
            else:
                pub_owner[tok] = idx

    components: Dict[int, List[PatentRecord]] = defaultdict(list)
    for idx, rec in enumerate(working):
        components[_find(idx)].append(rec)

    grouped_out: Dict[str, List[PatentRecord]] = {}
    for members in components.values():
        fam_keys = [
            (m.simple_family_id or m.publication_number).strip().upper()
            for m in members
        ]
        distinct_fams = sorted(set(fam_keys))
        if len(distinct_fams) == 1:
            canonical_fam = distinct_fams[0]
        else:
            fam_prefixed = [k for k in distinct_fams if k.startswith("FAM:")]
            non_self = [
                (m.simple_family_id or "").strip().upper()
                for m in members
                if m.simple_family_id
                and m.simple_family_id.strip().upper() != m.publication_number.upper()
            ]
            if fam_prefixed:
                canonical_fam = fam_prefixed[0]
            elif non_self:
                canonical_fam = sorted(set(non_self))[0]
            else:
                canonical_fam = distinct_fams[0]
        grouped_out[canonical_fam] = members
    return grouped_out


def deduplicate_simple_families(
    records: Sequence[PatentRecord],
    *,
    auto_normalize_assignees: bool = True,
    consolidate_cross_export: bool = True,
) -> List[PatentFamilySummary]:
    """
    Deduplicate raw patent publications into unique inventions grouped by `simple_family_id`
    (with cross-export Union-Find consolidation across overlapping publication numbers and
    `member_pub_numbers`), returning `PatentFamilySummary` entries ranked by descending
    Simple Family size.
    """
    if not records:
        return []

    working = list(records)
    if auto_normalize_assignees and any(r.normalized_assignee is None for r in working):
        working = cluster_and_normalize_assignees(working)

    grouped = _group_records_by_simple_family(
        working,
        consolidate_cross_export=consolidate_cross_export,
    )

    summaries: List[PatentFamilySummary] = []
    for fam_id, members in grouped.items():
        ordered_members = sorted(members, key=_representative_sort_key)
        rep = ordered_members[0]

        member_pubs = sorted({m.publication_number for m in members})
        family_size = max(len(member_pubs), *(m.simple_family_size for m in members))

        jurisdictions = sorted(
            {
                (m.jurisdiction or m.publication_number[:2]).upper()
                for m in members
                if (m.jurisdiction or (len(m.publication_number) >= 2 and m.publication_number[:2].isalpha()))
            }
        )

        # Earliest year: prefer priority_year, then filing_year, then publication_year
        priority_years = [m.priority_year for m in members if m.priority_year is not None]
        filing_years = [m.filing_year for m in members if m.filing_year is not None]
        pub_years = [m.publication_year for m in members if m.publication_year is not None]
        if priority_years:
            earliest_year: Optional[int] = min(priority_years)
        elif filing_years:
            earliest_year = min(filing_years)
        elif pub_years:
            earliest_year = min(pub_years)
        else:
            earliest_year = None

        # Consensus normalized assignee & category
        assignee_votes = [
            (m.normalized_assignee, m.assignee_category)
            for m in members
            if m.normalized_assignee and m.normalized_assignee != "Unknown"
        ]
        if assignee_votes:
            top_assignee, top_category = Counter(assignee_votes).most_common(1)[0][0]
        else:
            top_assignee = rep.normalized_assignee or "Unknown"
            top_category = rep.assignee_category

        # Normalized secondary / co-assignees across all family members
        secondary_assignees: List[str] = []
        seen_assignees: set[str] = {top_assignee}
        for m in ordered_members:
            if m.normalized_assignee and m.normalized_assignee != "Unknown" and m.normalized_assignee not in seen_assignees:
                seen_assignees.add(m.normalized_assignee)
                secondary_assignees.append(m.normalized_assignee)
            if m.secondary_assignees:
                for sec in m.secondary_assignees:
                    if sec and sec != "Unknown" and sec not in seen_assignees:
                        seen_assignees.add(sec)
                        secondary_assignees.append(sec)
            elif len(m.raw_assignees) > 1:
                for raw_sec in m.raw_assignees[1:]:
                    sec_canon, _ = normalize_assignee(raw_sec)
                    if sec_canon and sec_canon != "Unknown" and sec_canon not in seen_assignees:
                        seen_assignees.add(sec_canon)
                        secondary_assignees.append(sec_canon)

        # Union of normalized CPC & IPC codes across family members
        all_codes: List[str] = []
        seen_codes: set[str] = set()
        for m in members:
            for code in [*m.cpc_codes, *m.ipc_codes]:
                norm = normalize_ipc_cpc_code(code)
                if norm and norm not in seen_codes:
                    seen_codes.add(norm)
                    all_codes.append(norm)
        all_codes.sort()

        # Deduplicated inventors preserving first appearance
        inventors: List[str] = []
        seen_inv: set[str] = set()
        for m in ordered_members:
            for inv in m.inventors:
                inv_key = re.sub(r"\s+", " ", inv.strip()).lower()
                if inv_key and inv_key not in seen_inv:
                    seen_inv.add(inv_key)
                    inventors.append(inv.strip())

        upgraded_url = normalize_lens_patent_url(
            rep.patent_url,
            pub_number=rep.publication_number,
            jurisdiction=rep.jurisdiction,
        )
        if upgraded_url:
            patent_url = upgraded_url
        elif rep.source_format == "lens":
            patent_url = (
                build_lens_patent_url(rep.publication_number, jurisdiction=rep.jurisdiction)
                or f"https://patents.google.com/patent/{rep.publication_number}/en"
            )
        else:
            patent_url = f"https://patents.google.com/patent/{rep.publication_number}/en"

        summaries.append(
            PatentFamilySummary(
                family_id=fam_id,
                representative_pub_number=rep.publication_number,
                title=rep.title,
                earliest_year=earliest_year,
                family_size=family_size,
                jurisdictions=jurisdictions,
                normalized_assignee=top_assignee,
                secondary_assignees=secondary_assignees,
                assignee_category=top_category,
                cpc_subclasses=all_codes,
                member_pub_numbers=member_pubs,
                inventors=inventors,
                patent_url=patent_url,
            )
        )

    return rank_families_by_size(summaries)


# =============================================================================
# Assignee x CPC Sub-Technology White-Space Matrix
# =============================================================================


def build_whitespace_matrix(
    families: Sequence[PatentFamilySummary],
    *,
    preset_codes: Optional[Sequence[str]] = None,
    top_n_assignees: Optional[int] = None,
    exclude_unknown: bool = True,
) -> Dict[str, Dict[str, int]]:
    """
    Build an Assignee x CPC sub-technology matrix counting **unique patent families**
    per `(normalized_assignee, cpc_preset)`.

    Defaults to the 6 targeted Li-ion IPC/CPC presets (`H01M 10/052`, `0562`, `0565`,
    `0567`, `0568`, `0569`).
    """
    raw_cols = list(IPC_CPC_PRESETS.keys()) if preset_codes is None else list(preset_codes)
    columns: List[str] = []
    for c in raw_cols:
        norm = normalize_ipc_cpc_code(c)
        if norm and norm not in columns:
            columns.append(norm)

    if not families or not columns:
        return {}

    counts_by_assignee: Dict[str, Dict[str, int]] = {}
    family_totals: Counter[str] = Counter()

    for fam in families:
        assignee = fam.normalized_assignee or "Unknown"
        if exclude_unknown and assignee == "Unknown":
            continue
        if assignee not in counts_by_assignee:
            counts_by_assignee[assignee] = {col: 0 for col in columns}
        family_totals[assignee] += 1

        matched_cols = match_ipc_cpc_presets(fam.cpc_subclasses, columns)
        for col in matched_cols:
            counts_by_assignee[assignee][col] += 1

    ordered_assignees = sorted(
        counts_by_assignee.keys(),
        key=lambda name: (-family_totals[name], -sum(counts_by_assignee[name].values()), name),
    )
    if top_n_assignees is not None:
        ordered_assignees = ordered_assignees[: max(0, top_n_assignees)]

    return {assignee: counts_by_assignee[assignee] for assignee in ordered_assignees}


def identify_whitespace_opportunities(
    matrix: Dict[str, Dict[str, int]],
) -> List[Dict[str, Any]]:
    """
    Rank CPC sub-technology columns from least crowded to most crowded to highlight
    IP white-space opportunities across the analyzed assignee matrix.
    """
    if not matrix:
        return []

    all_cols: List[str] = []
    for row in matrix.values():
        for col in row.keys():
            if col not in all_cols:
                all_cols.append(col)

    opportunities: List[Dict[str, Any]] = []
    total_assignees = len(matrix)
    for col in all_cols:
        total_families = sum(row.get(col, 0) for row in matrix.values())
        active_assignees = [name for name, row in matrix.items() if row.get(col, 0) > 0]
        absent_assignees = [name for name, row in matrix.items() if row.get(col, 0) == 0]
        preset_meta = IPC_CPC_PRESETS.get(col)
        opportunities.append(
            {
                "cpc_code": col,
                "label_en": preset_meta.label_en if preset_meta else col,
                "label_zh": preset_meta.label_zh if preset_meta else col,
                "label_zh_hk": preset_meta.label_zh_hk if preset_meta else col,
                "total_families": total_families,
                "active_assignee_count": len(active_assignees),
                "coverage_pct": round((len(active_assignees) / total_assignees) * 100.0, 1)
                if total_assignees
                else 0.0,
                "top_assignees": sorted(
                    active_assignees,
                    key=lambda n: (-matrix[n].get(col, 0), n),
                )[:3],
                "absent_assignees": absent_assignees,
            }
        )

    opportunities.sort(key=lambda item: (item["total_families"], item["active_assignee_count"], item["cpc_code"]))
    return opportunities


# =============================================================================
# Tab 1 PI & Institution-to-Patent Crossover Matcher
# =============================================================================


def _tokenize_person_name(name: str) -> List[str]:
    """Normalize a person's name into lowercase accent-free alphabetic tokens."""
    cleaned = _strip_accents(name).lower()
    cleaned = re.sub(r"[^a-z\s]+", " ", cleaned)
    return [tok for tok in cleaned.split() if tok]


_PATRONYMIC_SUFFIXES = ("ovich", "evich", "ovna", "evna")


def _extract_person_name_splits(
    name: str,
    *,
    allow_surname_first: bool,
) -> List[Tuple[str, List[str]]]:
    """
    Parse a person name into candidate `(surname, given_tokens)` splits.

    - Comma format (`"LAST, FIRST [MIDDLE]"`): unambiguously `surname = left`, `given = right`.
    - Space-separated format: `("First [Middle] Last")` -> `(tokens[-1], tokens[:-1])`, plus
      inverted `("LAST FIRST [Middle]")` -> `(tokens[0], tokens[1:])` when `allow_surname_first=True`.
    """
    if "," in name:
        left, right = name.split(",", 1)
        left_toks = _tokenize_person_name(left)
        right_toks = _tokenize_person_name(right)
        if left_toks and right_toks:
            return [(" ".join(left_toks), right_toks)]
        return []

    toks = _tokenize_person_name(name)
    if len(toks) < 2:
        return []

    splits: List[Tuple[str, List[str]]] = [(toks[-1], toks[:-1])]
    if allow_surname_first:
        inv = (toks[0], toks[1:])
        if inv not in splits:
            splits.append(inv)
    return splits


def _score_given_name_tokens(given_a: List[str], given_b: List[str]) -> float:
    """
    Score given-name compatibility [0..100] assuming exact non-initial surname alignment.

    - Exact token multiset match -> 100.0
    - Hyphen/spacing fusion (`Min Su` <-> `Minsu`) -> 98.0
    - One-sided subset match ONLY when all unmatched extra tokens are 1-letter middle
      initials (e.g., `Raphaële J. Clément` <-> `CLEMENT, RAPHAELE`) OR a single trailing
      Slavic/Central-Asian patronymic (`-ovich/-evich/-ovna/-evna`) -> 95.0
    - Given-name 1-letter initial match (`Y.` <-> `Yi`) -> 92.0
    - Otherwise require high similarity (`>= 88.0`) on full remaining given tokens of length >= 5.
    """
    if not given_a or not given_b:
        return 0.0

    if sorted(given_a) == sorted(given_b):
        return 100.0

    fused_a = "".join(given_a)
    fused_b = "".join(given_b)
    if fused_a == fused_b:
        return 98.0

    cnt_a = Counter(given_a)
    cnt_b = Counter(given_b)
    shared = cnt_a & cnt_b
    rem_a = list((cnt_a - shared).elements())
    rem_b = list((cnt_b - shared).elements())

    if shared:
        if not rem_a or not rem_b:
            extra = rem_a or rem_b
            # Allow 1-letter middle initial(s) (e.g., "Raphaële J. Clément" <-> "CLEMENT, RAPHAELE")
            if all(len(tok) == 1 for tok in extra):
                return 95.0
            # Allow trailing Slavic/Central-Asian patronymic when leading given name matches exactly
            if (
                len(extra) == 1
                and given_a[0] == given_b[0]
                and len(given_a[0]) >= 4
                and len(extra[0]) >= 7
                and extra[0].endswith(_PATRONYMIC_SUFFIXES)
            ):
                return 95.0
            # Reject East Asian 2- vs 3-character false positives (e.g., "Wei" vs "Wei-Ping", "Jun" vs "Jun-Tao")
            return 0.0

        # Remaining unmatched given/middle tokens on both sides: check middle-initial match
        if len(rem_a) == 1 and len(rem_a[0]) == 1 and any(tok.startswith(rem_a[0]) for tok in rem_b):
            return 92.0
        if len(rem_b) == 1 and len(rem_b[0]) == 1 and any(tok.startswith(rem_b[0]) for tok in rem_a):
            return 92.0

        rem_str_a = " ".join(sorted(rem_a))
        rem_str_b = " ".join(sorted(rem_b))
        rem_fused_a = "".join(rem_a)
        rem_fused_b = "".join(rem_b)
        if min(len(rem_fused_a), len(rem_fused_b)) < 5:
            return 0.0
        given_sim = max(
            _fuzzy_ratio(rem_str_a, rem_str_b),
            _fuzzy_ratio(rem_fused_a, rem_fused_b),
        )
        return round(0.4 * 100.0 + 0.6 * given_sim, 2) if given_sim >= 88.0 else 0.0

    # No exact shared given token: allow 1-letter given initial against full leading given name
    if len(given_a) == 1 and len(given_a[0]) == 1 and given_b[0].startswith(given_a[0]):
        return 92.0
    if len(given_b) == 1 and len(given_b[0]) == 1 and given_a[0].startswith(given_b[0]):
        return 92.0

    # Both sides have full distinct given names -> require strong similarity on non-short names
    if min(len(fused_a), len(fused_b)) < 5:
        return 0.0
    given_sim = max(
        _fuzzy_ratio(" ".join(given_a), " ".join(given_b)),
        _fuzzy_ratio(fused_a, fused_b),
    )
    if given_sim < 88.0:
        return 0.0
    return round(0.4 * 100.0 + 0.6 * given_sim, 2)


def _score_person_name_match(paper_name: str, patent_name: str) -> float:
    """
    Score similarity [0..100] between an academic PI name (e.g., 'Yi Cui', 'Y. Cui',
    'Qiang Zhang') and a patent inventor name (e.g., 'CUI, YI', 'ZHANG QIANG').

    Requires exact non-initial surname alignment across both `"First Last"` and
    `"LAST, FIRST"` orders, rejecting shared-surname/distinct-given false positives
    (e.g., 'Wei Zhang' vs 'ZHANG, WEI-PING', 'Jun Li' vs 'LI, JUN-TAO'),
    distinct-surname lookalikes ('David Chen' vs 'DAVID CHENG'), and initial-only
    surname abbreviations ('Wei Zhang' vs 'WEI Z.').
    """
    tokens_a = _tokenize_person_name(paper_name)
    tokens_b = _tokenize_person_name(patent_name)
    if len(tokens_a) < 2 or len(tokens_b) < 2:
        # Refuse single-token surname-only matching to avoid massive false positives
        return 0.0

    has_initial = any(len(t) == 1 for t in tokens_a) or any(len(t) == 1 for t in tokens_b)
    # Academic paper names without commas follow "First [Middle] Last" unless ALL-CAPS;
    # patent names without commas may be either "FIRST LAST" or "LAST FIRST".
    # When a 1-letter initial is present, keep mixed-case names in standard "First Last"
    # order so "Wei Zhang" <-> "WEI Z." never flips "Wei" into a surname.
    allow_inv_a = paper_name.isupper() and "," not in paper_name
    allow_inv_b = ("," not in patent_name) and (patent_name.isupper() or not has_initial)

    splits_a = _extract_person_name_splits(paper_name, allow_surname_first=allow_inv_a)
    splits_b = _extract_person_name_splits(patent_name, allow_surname_first=allow_inv_b)

    # Support multi-word surnames written with a comma (e.g. "VAN DER BERG, MARIA" <-> "Maria Van Der Berg")
    for sur_toks_src, other_raw, target_splits in (
        (splits_b, paper_name, splits_a),
        (splits_a, patent_name, splits_b),
    ):
        if "," in other_raw:
            continue
        other_toks = _tokenize_person_name(other_raw)
        for sur_str, _ in sur_toks_src:
            sur_parts = sur_str.split()
            k = len(sur_parts)
            if k >= 2 and len(other_toks) > k:
                if other_toks[-k:] == sur_parts:
                    cand = (sur_str, other_toks[:-k])
                    if cand not in target_splits:
                        target_splits.append(cand)
                elif other_raw.isupper() and other_toks[:k] == sur_parts:
                    cand = (sur_str, other_toks[k:])
                    if cand not in target_splits:
                        target_splits.append(cand)

    best_score = 0.0
    for sur_a, given_a in splits_a:
        if len(sur_a.replace(" ", "")) < 2:
            # Disallow initial-only surname matching
            continue
        for sur_b, given_b in splits_b:
            if len(sur_b.replace(" ", "")) < 2:
                continue
            if sur_a != sur_b:
                # Require exact surname alignment
                continue
            score = _score_given_name_tokens(given_a, given_b)
            if score > best_score:
                best_score = score
    return best_score


def _score_institution_match(paper_institution: str, patent_assignee: str) -> float:
    """Score similarity [0..100] between a Tab 1 institution and a Tab 3 patent assignee."""
    if not paper_institution or not patent_assignee or patent_assignee == "Unknown":
        return 0.0

    canon_inst, _ = normalize_assignee(paper_institution)
    canon_pat, _ = normalize_assignee(patent_assignee)
    if canon_inst != "Unknown" and canon_inst == canon_pat:
        return 100.0

    key_inst = _clean_org_key(paper_institution, strip_legal=True)
    key_pat = _clean_org_key(patent_assignee, strip_legal=True)
    if not key_inst or not key_pat:
        return 0.0
    if key_inst == key_pat:
        return 100.0

    if len(key_inst) <= 4 or len(key_pat) <= 4:
        return 0.0

    if _academic_distinctive_conflict(key_inst, key_pat):
        return 0.0

    return round(_fuzzy_token_sort_ratio(key_inst, key_pat), 2)


def match_papers_to_patents(
    papers: Sequence[Union[PaperRecord, LiteratureScoutEntry]],
    patents: Sequence[Union[PatentFamilySummary, PatentRecord]],
    *,
    pi_threshold: float = 85.0,
    institution_threshold: float = 82.0,
    include_all_authors: bool = False,
) -> List[PaperToPatentMatch]:
    """
    Fuzzy-match Tab 1 PIs (`last_author_pi`) and institutions against Tab 3 patent
    inventors and normalized assignees.

    Returns deduplicated `PaperToPatentMatch` records sorted by descending `fuzzy_score`.
    """
    if not papers or not patents:
        return []

    # Normalize patent input to PatentFamilySummary list
    families: List[PatentFamilySummary] = []
    raw_records: List[PatentRecord] = []
    for item in patents:
        if isinstance(item, PatentFamilySummary):
            families.append(item)
        elif isinstance(item, PatentRecord):
            raw_records.append(item)
    if raw_records:
        families.extend(deduplicate_simple_families(raw_records))

    if not families:
        return []

    # Unwrap LiteratureScoutEntry -> PaperRecord
    paper_records: List[PaperRecord] = [
        p.paper if isinstance(p, LiteratureScoutEntry) else p for p in papers
    ]

    best_matches: Dict[Tuple[str, str, str], Tuple[PaperToPatentMatch, int]] = {}

    for paper in paper_records:
        candidate_pis: List[str] = []
        if paper.last_author_pi:
            candidate_pis.append(paper.last_author_pi)
        if include_all_authors:
            for author in paper.authors:
                if author not in candidate_pis:
                    candidate_pis.append(author)

        for fam in families:
            # 1. PI -> Patent Inventor crossover
            best_pi_score = 0.0
            best_pi_name: Optional[str] = None
            for pi_name in candidate_pis:
                for inventor in fam.inventors:
                    score = _score_person_name_match(pi_name, inventor)
                    if score > best_pi_score:
                        best_pi_score = score
                        best_pi_name = pi_name

            if best_pi_name is not None and best_pi_score >= pi_threshold:
                dedup_key = (paper.paper_id, fam.family_id, "inventor_pi")
                match_obj = PaperToPatentMatch(
                    paper_id=paper.paper_id,
                    paper_title=paper.title,
                    matched_pi_or_institution=best_pi_name,
                    patent_family_id=fam.family_id,
                    patent_pub_number=fam.representative_pub_number,
                    patent_assignee=fam.normalized_assignee,
                    match_type="inventor_pi",
                    fuzzy_score=min(100.0, round(best_pi_score, 2)),
                )
                prev = best_matches.get(dedup_key)
                if prev is None or match_obj.fuzzy_score > prev[0].fuzzy_score:
                    best_matches[dedup_key] = (match_obj, fam.family_size)

            # 2. Institution -> Patent Assignee (primary + secondary co-assignees) crossover
            candidate_assignees: List[str] = []
            if fam.normalized_assignee and fam.normalized_assignee != "Unknown":
                candidate_assignees.append(fam.normalized_assignee)
            for co_ass in fam.secondary_assignees:
                if co_ass and co_ass != "Unknown" and co_ass not in candidate_assignees:
                    candidate_assignees.append(co_ass)

            best_inst_score = 0.0
            best_inst_name: Optional[str] = None
            best_matched_assignee: str = fam.normalized_assignee
            for inst in paper.institutions:
                for pat_ass in candidate_assignees:
                    score = _score_institution_match(inst, pat_ass)
                    if score > best_inst_score:
                        best_inst_score = score
                        best_inst_name = inst
                        best_matched_assignee = pat_ass

            if best_inst_name is not None and best_inst_score >= institution_threshold:
                dedup_key = (paper.paper_id, fam.family_id, "institution_assignee")
                match_obj = PaperToPatentMatch(
                    paper_id=paper.paper_id,
                    paper_title=paper.title,
                    matched_pi_or_institution=best_inst_name,
                    patent_family_id=fam.family_id,
                    patent_pub_number=fam.representative_pub_number,
                    patent_assignee=best_matched_assignee,
                    match_type="institution_assignee",
                    fuzzy_score=min(100.0, round(best_inst_score, 2)),
                )
                prev = best_matches.get(dedup_key)
                if prev is None or match_obj.fuzzy_score > prev[0].fuzzy_score:
                    best_matches[dedup_key] = (match_obj, fam.family_size)

    ranked = sorted(
        best_matches.values(),
        key=lambda pair: (-pair[0].fuzzy_score, -pair[1], pair[0].paper_id, pair[0].patent_family_id),
    )
    return [pair[0] for pair in ranked]


# =============================================================================
# Claim 1 Extraction (Text & PDF) and Structured Breakdown Helper
# =============================================================================

_CLAIMS_HEADER_RE = re.compile(
    r"(?:^|\n)\s*(?:what\s+is\s+claimed\s+is\s*:?|we\s+claim\s*:?|i\s+claim\s*:?|"
    r"claims?\s*:?|the\s+invention\s+claimed\s+is\s*:?)\s*(?:\n|$)",
    re.IGNORECASE,
)
_CLAIM1_START_RE = re.compile(
    r"(?:^|\n)\s*(?:claim\s+)?1\s*[.)]\s+(?=[A-Z])",
    re.IGNORECASE,
)
_CLAIM1_LEAD_RE = re.compile(r"^\s*(?:claim\s+)?1\s*[.)]\s+", re.IGNORECASE)
_CLAIM2_START_RE = re.compile(
    r"(?:^|\n)\s*(?:claim\s+)?2\s*[.)]\s+(?:the\b|a\b|an\b|method\b|process\b|battery\b|"
    r"secondary\b|solid\b|lithium\b|use\b|electrolyte\b|electrode\b|cell\b|composition\b|"
    r"device\b|system\b|separator\b|membrane\b|cathode\b|anode\b|polymer\b|composite\b|"
    r"electrochemical\b|apparatus\b|vehicle\b)",
    re.IGNORECASE,
)
_CLAIM2_MARKER_RE = re.compile(
    r"(?:^|\n)\s*(?P<claim_kw>claim\s+)?2\s*(?P<delim>[.)])\s+",
    re.IGNORECASE,
)
_CLAIM2_DEPENDENT_PHRASE_RE = re.compile(
    r"\b(?:according\s+to|of|as\s+(?:claimed|defined|set\s+forth|recited)\s+in|"
    r"in\s+accordance\s+with|as\s+in)\s+claim\s+1\b",
    re.IGNORECASE,
)
_CLAIM2_STARTER_WORD_RE = re.compile(
    r"^(?:the|a|an|method|process|battery|secondary|solid|lithium|use|"
    r"electrolyte|electrode|cell|composition|device|system|separator|"
    r"membrane|cathode|anode|polymer|composite|electrochemical|apparatus|vehicle)\b",
    re.IGNORECASE,
)
_SUBITEM_1_PAREN_RE = re.compile(r"(?:^|\n|[:;,\s])1\s*\)\s+")
_NEXT_NUMBERED_ITEM_RE = re.compile(r"\n\s*(?:claim\s+)?\d+\s*[.)]\s+", re.IGNORECASE)

_PDF_PUB_NUMBER_RE = re.compile(
    r"(?:\(\s*10\s*\)\s*(?:Pub\.?\s*No\.?|Patent\s*No\.?)\s*[:.]?\s*|"
    r"Publication\s*(?:Number|No\.?)\s*[:.]?\s*)"
    r"([A-Z]{2}\s*[\d/\-]+\s*[A-Z]\d?)",
    re.IGNORECASE,
)
_PDF_STANDALONE_PUB_RE = re.compile(
    r"\b((?:US|WO|EP|CN|JP|KR)\s*\d{4}[\s/\-]?\d{5,8}\s*[A-Z]\d?|"
    r"(?:US|EP|CN)\s*\d{7,11}\s*[A-Z]\d?)\b"
)
_PDF_ASSIGNEE_RE = re.compile(
    r"(?:\(\s*(?:71|73)\s*\)\s*(?:Applicant|Assignee)s?\s*[:.]?\s*|"
    r"(?:Applicant|Assignee)\s*[:.]?\s*)([^\n]{3,120})",
    re.IGNORECASE,
)

# Shared numeric & Unicode-superscript unit regex building blocks for Claim 1 heuristics
_SCI_EXP = r"(?:\^\s*[-−+]?\s*\d+|[⁻−⁺+]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+|[-−+]\d+)"
_NUM_TOKEN = (
    rf"(?:"
    rf"\d+(?:\.\d+)?\s*[×xX*·•⋅]\s*10\s*{_SCI_EXP}"
    rf"|10\s*(?:\^\s*[-−+]?\s*\d+|[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)"
    rf"|\d+(?:\.\d+)?[eE][-+]?\d+"
    rf"|\d+(?:\.\d+)?"
    rf")"
)
_SUP_NEG1 = r"(?:[⁻−\-–]\s*|\^\s*[−\-–]\s*)[¹1](?![\d⁰¹²³⁴⁵⁶⁷⁸⁹])"
_SUP_NEG2 = r"(?:[⁻−\-–]\s*|\^\s*[−\-–]\s*)[²2](?![\d⁰¹²³⁴⁵⁶⁷⁸⁹])"
_SUP_NEG3 = r"(?:[⁻−\-–]\s*|\^\s*[−\-–]\s*)[³3](?![\d⁰¹²³⁴⁵⁶⁷⁸⁹])"
_PER_CM1 = rf"(?:/\s*cm(?![A-Za-z\d⁰¹²³⁴⁵⁶⁷⁸⁹])|[\s·•⋅]*cm\s*{_SUP_NEG1})"
_PER_CM2 = rf"(?:/\s*cm\s*[²2](?![\d⁰¹²³⁴⁵⁶⁷⁸⁹])|[\s·•⋅]*cm\s*{_SUP_NEG2})"
_PER_CM3 = rf"(?:/\s*cm\s*[³3](?![\d⁰¹²³⁴⁵⁶⁷⁸⁹])|[\s·•⋅]*cm\s*{_SUP_NEG3})"
_PER_G1 = rf"(?:/\s*g(?![A-Za-z])|[\s·•⋅]+g\s*{_SUP_NEG1})"
_PER_AH1 = rf"(?:/\s*Ah(?![A-Za-z])|[\s·•⋅]+Ah\s*{_SUP_NEG1})"
_PER_MAH1 = rf"(?:/\s*mAh(?![A-Za-z])|[\s·•⋅]+mAh\s*{_SUP_NEG1})"
_PER_L1 = rf"(?:/\s*L(?![A-Za-z])|[\s·•⋅]+L\s*{_SUP_NEG1})"
_PER_KG1 = rf"(?:/\s*kg(?![A-Za-z])|[\s·•⋅]+kg\s*{_SUP_NEG1})"

_CLAIM_UNIT_COMMON = (
    rf"wt\.?\s*%|vol\.?\s*%|mol\.?\s*%|at\.?\s*%|%"
    rf"|mol{_PER_L1}|M\b"
    rf"|mAh{_PER_CM2}|mA{_PER_CM2}|mg{_PER_CM2}|g{_PER_CM3}"
    rf"|mAh{_PER_G1}|g{_PER_AH1}|[µμu]L{_PER_MAH1}|Wh{_PER_KG1}|Wh{_PER_L1}"
    rf"|mS{_PER_CM1}|[µμu]S{_PER_CM1}|S{_PER_CM1}|siemens(?:\s+per\s+centimet(?:er|re)|/\s*cm)"
    rf"|µm|μm|um|nm|mm|cm"
    rf"|°\s*C|℃|\bC\b|MPa|GPa|kPa|V\b|hours?|hrs?|h\b|min|kDa|Da"
)
_CLAIM_UNIT_STANDALONE = (
    rf"wt\.?\s*%|vol\.?\s*%|mol\.?\s*%|at\.?\s*%"
    rf"|M\s+Li\w+|mol{_PER_L1}"
    rf"|mAh{_PER_CM2}|mA{_PER_CM2}|mg{_PER_CM2}|g{_PER_CM3}"
    rf"|mAh{_PER_G1}|g{_PER_AH1}|[µμu]L{_PER_MAH1}|Wh{_PER_KG1}|Wh{_PER_L1}"
    rf"|mS{_PER_CM1}|[µμu]S{_PER_CM1}|S{_PER_CM1}|siemens(?:\s+per\s+centimet(?:er|re)|/\s*cm)"
    rf"|µm|μm|um|nm|mm|MPa|GPa|kPa|°\s*C|℃|hours?|hrs?"
)
_UNIT_END_BOUNDARY = r"(?![A-Za-z0-9_⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺])"
_SIGNED_START = r"(?:(?<=[\s(,;:])[-−]|(?<=^)[-−])?"

_NUMERICAL_RANGE_PATTERNS: Tuple[re.Pattern[str], ...] = (
    # "5 wt% to 25 wt%", "3.5 mAh/cm² to 5.0 mAh/cm²", "1×10⁻⁴ S/cm to 1×10⁻¹ S/cm", "-40 °C to 60 °C"
    re.compile(
        rf"(?<![A-Za-z0-9_.]){_SIGNED_START}{_NUM_TOKEN}\s*(?:{_CLAIM_UNIT_COMMON})?"
        rf"\s*(?:to|[-–—~])\s*[-−]?{_NUM_TOKEN}\s*(?:{_CLAIM_UNIT_COMMON}){_UNIT_END_BOUNDARY}",
        re.IGNORECASE,
    ),
    # Volume/mass ratios: "1:3 to 1:5", "ratio of 1:2 to 1:10"
    re.compile(
        r"\b\d+(?:\.\d+)?\s*:\s*\d+(?:\.\d+)?(?:\s*(?:to|-|–)\s*\d+(?:\.\d+)?\s*:\s*\d+(?:\.\d+)?)?\b"
    ),
    # Bounds: "at least 1×10⁻³ S/cm", "at least 20 mg cm⁻²", ">= 1.5 mA/cm²", "below 30 um"
    re.compile(
        rf"(?:(?:\b(?:at\s+least|at\s+most|greater\s+than|more\s+than|less\s+than|above|below|under|over|"
        rf"not\s+(?:exceeding|more\s+than|less\s+than))\b)|(?:<=|>=|≤|≥|<|>))\s*[-−]?{_NUM_TOKEN}\s*"
        rf"(?:{_CLAIM_UNIT_COMMON}|cycles?){_UNIT_END_BOUNDARY}",
        re.IGNORECASE,
    ),
    # Standalone quantified parameters: "1.2 M LiFSI", "1×10⁻³ S/cm", "4.2 mAh/cm²", "2.5 mS cm⁻¹", "70 °C"
    re.compile(
        rf"(?<![A-Za-z0-9_.]){_SIGNED_START}{_NUM_TOKEN}\s*(?:{_CLAIM_UNIT_STANDALONE}){_UNIT_END_BOUNDARY}",
        re.IGNORECASE,
    ),
)

_COMPOSITION_TOKEN_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("Polymer matrix / network", re.compile(r"\b(?:poly\([^)]+\)\s*\w*|polyacrylate|pegda|pvdf[- ]?hfp|peo|pan|pmma|ptfe|pvd[fc]|polymer\s+(?:network|matrix|host|backbone)|gel\s+polymer|binder)\b", re.IGNORECASE)),
    ("Lithium salt", re.compile(r"\b(?:litfsi|lifsi|lipf6|lidfob|libob|liclo4|libf4|lino3|lithium\s+salt)\b", re.IGNORECASE)),
    ("Solid electrolyte / ceramic", re.compile(r"\b(?:li6ps5cl|li6ps5br|li6ps5x|argyrodite|lgps|li10gep2s12|li3ps4|li7p3s11|li3incl6|li3ycl6|llzo|li7la3zr2o12|latp|lagp|sulfide\s+solid\s+electrolyte|halide\s+solid\s+electrolyte|garnet)\b", re.IGNORECASE)),
    ("Solvent / plasticizer", re.compile(r"\b(?:fec|femc|dfec|tte|btfe|hfe|dme|dol|ec|dmc|emc|dec|pc|fluorinated\s+(?:carbonate|ether|solvent)\w*|non[- ]?aqueous\s+[\w\s-]*solvent|plasticizer)\b", re.IGNORECASE)),
    ("Functional additive", re.compile(r"\b(?:vc|vinylene\s+carbonate|phosphate\s+additive|flame[- ]?retardant\s+[\w\s-]*additive|additive)\b", re.IGNORECASE)),
    ("Electrode / cell architecture", re.compile(r"\b(?:lithium\s+metal\s+anode|lithium\s+anode|anode\s+comprising\s+lithium|si/c|silicon\s+anode|ncm\d*|lfp|cathode|anode)\b", re.IGNORECASE)),
)

# Transitional phrase classifiers (applied on whitespace-normalized claim text so multiline
# Markush phrasing like "selected from the group\nconsisting of ..." is cleanly excluded)
_CLOSED_TRANSITION_RE = re.compile(
    r"(?<!\bgroup\s)(?<!\bgroups\s)\bconsisting\s+of\b",
    re.IGNORECASE,
)
_SEMI_CLOSED_TRANSITION_RE = re.compile(
    r"(?<!\bgroup\s)(?<!\bgroups\s)\bconsisting\s+essentially\s+of\b",
    re.IGNORECASE,
)
_OPEN_TRANSITION_RE = re.compile(r"\bcomprising\b", re.IGNORECASE)
_OPEN_COLON_TRANSITION_RE = re.compile(r"\bcomprising\s*:", re.IGNORECASE)

_CLAUSE_CHAR = r"(?:[^.;]|\.(?=\d))"

_PROCESS_LIMITATION_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("In-situ polymerization step", re.compile(rf"\bin[- ]?situ\s+(?:thermal\s+|uv\s+|photo[- ]?)?polymeriz\w*(?:{_CLAUSE_CHAR}{{0,75}})", re.IGNORECASE)),
    ("Crosslinked polymer network structure", re.compile(rf"\bcross[- ]?link(?:ed|ing)\b{_CLAUSE_CHAR}{{0,65}}", re.IGNORECASE)),
    ("Dry-process / roll-to-roll calendering", re.compile(rf"\b(?:dry[- ]?process|roll[- ]?to[- ]?roll|calender(?:ed|ing)|fibrillat(?:ed|ing))\b{_CLAUSE_CHAR}{{0,75}}", re.IGNORECASE)),
    ("Thermal curing / sintering / pressing", re.compile(rf"\b(?:thermal\s+(?:polymerization|curing|annealing)|sinter(?:ed|ing)|cold[- ]?press(?:ed|ing)|hot[- ]?press(?:ed|ing))\b{_CLAUSE_CHAR}{{0,75}}", re.IGNORECASE)),
    ("Free-standing / bilayer / coated membrane", re.compile(rf"\b(?:free[- ]?standing|bilayer|multilayer|core[- ]?shell|coated\s+separator|electrolyte\s+membrane)\b{_CLAUSE_CHAR}{{0,65}}", re.IGNORECASE)),
)

_PERFORMANCE_CLAIM_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(
        rf"(?:exhibit(?:s|ing)?|has|having|with|achiev(?:es?|ing)|provid(?:es?|ing))\s+"
        rf"{_CLAUSE_CHAR}{{0,120}}\bionic\s+conductivity\b{_CLAUSE_CHAR}{{0,140}}",
        re.IGNORECASE,
    ),
    re.compile(rf"\bionic\s+conductivity\b{_CLAUSE_CHAR}{{0,140}}", re.IGNORECASE),
    re.compile(rf"\bdendrite[- ]?free\b{_CLAUSE_CHAR}{{0,140}}", re.IGNORECASE),
    re.compile(
        rf"(?:achiev(?:es?|ing)|retains?|over)\s+{_CLAUSE_CHAR}{{0,80}}"
        rf"\b(?:cycles?|capacity\s+retention|coulombic\s+efficiency)\b{_CLAUSE_CHAR}{{0,120}}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b(?:non[- ]?flammable|flame[- ]?retardant|thermal\s+runaway|high\s+safety)\b{_CLAUSE_CHAR}{{0,120}}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b(?:low\s+interfacial\s+resistance|high[- ]?voltage\s+stability|sub[- ]?zero|-\d+\s*°?\s*C)\b{_CLAUSE_CHAR}{{0,120}}",
        re.IGNORECASE,
    ),
)

_SUBCLAUSE_SPLIT_RE = re.compile(
    r",\s+(?:wherein|whereby|while|and\s+(?:achieves?|retains?|exhibits?|provides?|"
    r"demonstrates?|maintains?|has|having))\b",
    re.IGNORECASE,
)
_EXCERPT_TRAILING_STOPWORDS = frozenset(
    {
        "of",
        "at",
        "to",
        "in",
        "on",
        "by",
        "for",
        "per",
        "from",
        "with",
        "and",
        "or",
        "the",
        "a",
        "an",
        "as",
        "is",
        "are",
        "that",
        "which",
        "than",
        "under",
        "across",
        "having",
        "exhibiting",
    }
)
_WORD_BOUNDARY_PUNCT = frozenset(",.;:)]}")

_ENUM_CLAUSE_RE = re.compile(
    r"(?:^|\n|;)\s*\([a-z0-9]+\)\s*([^\n;]+)",
    re.IGNORECASE,
)


def _classify_claim_transitions(claim_text: str) -> Tuple[bool, bool, bool]:
    """
    Classify Claim 1's primary transitional phrase into
    `(is_closed_ended, is_semi_closed, has_comprising)`.

    Excludes standard Markush phrasing (`"selected from the group consisting of ..."`)
    and respects `"comprising"` as the primary open-ended preamble transition when it
    precedes any sub-element `"consisting [essentially] of"` clause or leads `"comprising:"`.
    """
    norm = re.sub(r"\s+", " ", claim_text).strip()
    m_open = _OPEN_TRANSITION_RE.search(norm)
    m_semi = _SEMI_CLOSED_TRANSITION_RE.search(norm)
    m_closed = _CLOSED_TRANSITION_RE.search(norm)
    has_comprising = m_open is not None
    open_colon_preamble = bool(_OPEN_COLON_TRANSITION_RE.search(norm))

    def _is_primary_over_open(match: Optional[re.Match[str]]) -> bool:
        if match is None:
            return False
        if m_open is None:
            return True
        if open_colon_preamble:
            m_open_colon = _OPEN_COLON_TRANSITION_RE.search(norm)
            # Only closed/semi-closed if its transition explicitly precedes a colon before `comprising:`
            if m_open_colon is not None and match.start() < m_open_colon.start():
                between = norm[match.end() : m_open_colon.start()]
                if ":" in between:
                    return True
            return False
        return match.start() < m_open.start()

    is_closed_ended = _is_primary_over_open(m_closed)
    is_semi_closed = (not is_closed_ended) and _is_primary_over_open(m_semi)
    return is_closed_ended, is_semi_closed, has_comprising


def _trim_claim_excerpt(
    norm_text: str,
    match: re.Match[str],
    *,
    max_chars: int = 160,
    split_subclauses: bool = True,
) -> str:
    """
    Cleanly trim a matched claim excerpt at word or clause boundaries so words
    are never sliced mid-token (e.g., preventing `"...Siemens per cent"`).
    """
    start = match.start()
    end = match.end()

    # If the regex cap ended mid-word, complete the current token (if short) or step back to whitespace
    if (
        0 < end < len(norm_text)
        and not norm_text[end - 1].isspace()
        and norm_text[end - 1] not in _WORD_BOUNDARY_PUNCT
        and not norm_text[end].isspace()
        and norm_text[end] not in _WORD_BOUNDARY_PUNCT
    ):
        ext = end
        while ext < len(norm_text) and not norm_text[ext].isspace() and norm_text[ext] not in _WORD_BOUNDARY_PUNCT:
            ext += 1
        if ext - end <= 24:
            end = ext
        else:
            last_space = norm_text.rfind(" ", start, end)
            if last_space > start:
                end = last_space

    snippet = norm_text[start:end].strip()
    was_truncated = end < len(norm_text) and norm_text[end] not in ".;"

    if split_subclauses:
        sub_m = _SUBCLAUSE_SPLIT_RE.search(snippet)
        if sub_m and sub_m.start() >= 15:
            snippet = snippet[: sub_m.start()].strip()
            was_truncated = False

    if len(snippet) > max_chars:
        was_truncated = True
        window = snippet[: max_chars + 1]
        comma_pos = window.rfind(", ")
        if comma_pos >= max_chars // 2:
            snippet = window[:comma_pos].strip()
        else:
            space_pos = window.rfind(" ")
            if space_pos > 0:
                snippet = window[:space_pos].strip()
            else:
                snippet = snippet[:max_chars].strip()

    if was_truncated:
        # Strip dangling trailing prepositions/articles/conjunctions left by length cap
        tokens = snippet.split()
        while len(tokens) > 2 and tokens[-1].rstrip(",;:-").lower() in _EXCERPT_TRAILING_STOPWORDS:
            tokens.pop()
        snippet = " ".join(tokens)

    return snippet.rstrip(",;:- ").strip()


def _find_claim2_start(claim_body: str) -> Optional[int]:
    """
    Locate the character offset of Claim 2 inside `claim_body`, using dependent-claim
    phrasing (`according to claim 1`, `of claim 1`, ...) and broader battery patent noun
    starters while ignoring internal `2)` sub-items when `1)` appeared inside Claim 1.
    """
    lead_match = _CLAIM1_LEAD_RE.match(claim_body)
    lead_end = lead_match.end() if lead_match else 0
    min_offset = lead_end + 10 if lead_match else 20

    for m in _CLAIM2_MARKER_RE.finditer(claim_body):
        if m.start() <= min_offset:
            continue

        tail = claim_body[m.end() :]
        # Restrict dependent-claim check to the candidate item itself (never bleed into a later line's Claim 2)
        next_item = _NEXT_NUMBERED_ITEM_RE.search(tail)
        clause_end = min(260, next_item.start()) if next_item else 260
        clause_window = tail[:clause_end]

        is_dependent_claim2 = bool(_CLAIM2_DEPENDENT_PHRASE_RE.search(clause_window))
        has_starter_word = bool(_CLAIM2_STARTER_WORD_RE.match(tail))
        has_claim_kw = bool(m.group("claim_kw"))

        if not (is_dependent_claim2 or has_starter_word or has_claim_kw):
            continue

        # Do not truncate Claim 1 at internal sub-item "2)" when "1)" appeared in Claim 1
        if (
            m.group("delim") == ")"
            and not has_claim_kw
            and not is_dependent_claim2
            and _SUBITEM_1_PAREN_RE.search(claim_body[lead_end : m.start()])
        ):
            continue

        return m.start()
    return None


def extract_claim1_from_text(full_text: str) -> str:
    """
    Locate and extract independent Claim 1 from a pasted claim snippet or full patent text,
    stopping cleanly before Claim 2.
    """
    text = (full_text or "").strip()
    if not text:
        raise ValueError("Claim 1 input text is empty.")

    # Narrow to text after a formal Claims header when present
    search_region = text
    header_matches = list(_CLAIMS_HEADER_RE.finditer(text))
    if header_matches:
        search_region = text[header_matches[-1].end() :].strip()

    # Locate start of Claim 1
    m1 = _CLAIM1_START_RE.search(search_region)
    if m1:
        claim_body = search_region[m1.start() :].strip()
    else:
        claim_body = search_region

    # Stop at Claim 2 if present
    c2_start = _find_claim2_start(claim_body)
    if c2_start is not None:
        claim_body = claim_body[:c2_start].strip()

    return claim_body


def _extract_pdf_patent_metadata(raw_text: str) -> Tuple[Optional[str], Optional[str]]:
    """Extract patent publication number and normalized assignee from a patent PDF cover page."""
    head = raw_text[:4000]
    pub_number: Optional[str] = None
    m_pub = _PDF_PUB_NUMBER_RE.search(head) or _PDF_STANDALONE_PUB_RE.search(head)
    if m_pub:
        pub_number = normalize_publication_number(m_pub.group(1))

    assignee: Optional[str] = None
    m_ass = _PDF_ASSIGNEE_RE.search(head)
    if m_ass:
        raw_ass = m_ass.group(1).strip().rstrip(";.")
        if raw_ass:
            canon, _ = normalize_assignee(raw_ass)
            assignee = canon if canon != "Unknown" else raw_ass
    return pub_number, assignee


def analyze_claim1_heuristic(
    claim_text: str,
    *,
    patent_number: Optional[str] = None,
    assignee: Optional[str] = None,
) -> Claim1ReviewCard:
    """
    Deterministic offline IP breakdown of independent Claim 1.
    Extracts composition bounds, numerical ranges, process/structural limitations,
    unverified performance claims, actionable white-space angles, and FTO risk level.
    """
    extracted_claim = extract_claim1_from_text(claim_text)
    normalized_pub = normalize_publication_number(patent_number) if patent_number else None
    normalized_assignee_str: Optional[str] = None
    if assignee:
        canon, _ = normalize_assignee(assignee)
        normalized_assignee_str = canon if canon != "Unknown" else coerce_optional_str(assignee)

    # 1. Core composition bounds
    composition_bounds: List[str] = []
    seen_comp: set[str] = set()

    for m in _ENUM_CLAUSE_RE.finditer(extracted_claim):
        clause = re.sub(r"\s+", " ", m.group(1)).strip().rstrip(".;,")
        if clause and clause.lower() not in seen_comp:
            seen_comp.add(clause.lower())
            composition_bounds.append(clause)

    for label, pat in _COMPOSITION_TOKEN_PATTERNS:
        hits = []
        for m in pat.finditer(extracted_claim):
            tok = re.sub(r"\s+", " ", m.group(0)).strip()
            if tok.lower() not in {h.lower() for h in hits}:
                hits.append(tok)
        if hits:
            entry = f"{label}: {', '.join(hits[:4])}"
            if entry.lower() not in seen_comp:
                seen_comp.add(entry.lower())
                composition_bounds.append(entry)

    # 2. Numerical ranges claimed
    numerical_ranges: List[str] = []
    seen_ranges: set[str] = set()
    for pat in _NUMERICAL_RANGE_PATTERNS:
        for m in pat.finditer(extracted_claim):
            span_text = re.sub(r"\s+", " ", m.group(0)).strip()
            key = span_text.lower()
            if not span_text or key in seen_ranges:
                continue
            # Avoid adding a shorter substring already covered by a wider range hit
            if any(key in existing for existing in seen_ranges):
                continue
            seen_ranges.add(key)
            numerical_ranges.append(span_text)

    # 3. Primary transitional phrase classification & process/structural limitations
    norm_claim = re.sub(r"\s+", " ", extracted_claim).strip()
    is_closed_ended, is_semi_closed, has_comprising = _classify_claim_transitions(norm_claim)

    process_limitations: List[str] = []
    seen_proc: set[str] = set()
    if is_closed_ended:
        entry = "Closed-ended transition ('consisting of')"
        seen_proc.add(entry.lower())
        process_limitations.append(entry)
    elif is_semi_closed:
        entry = "Semi-closed transition ('consisting essentially of')"
        seen_proc.add(entry.lower())
        process_limitations.append(entry)

    for label, pat in _PROCESS_LIMITATION_PATTERNS:
        m = pat.search(norm_claim)
        if m:
            snippet = _trim_claim_excerpt(norm_claim, m, max_chars=110, split_subclauses=False)
            entry = f"{label}: {snippet}" if snippet and snippet.lower() not in label.lower() else label
            if entry.lower() not in seen_proc:
                seen_proc.add(entry.lower())
                process_limitations.append(entry)

    # 4. Unverified performance / functional claims
    unverified_perf: List[str] = []
    seen_perf: set[str] = set()
    for pat in _PERFORMANCE_CLAIM_PATTERNS:
        for m in pat.finditer(norm_claim):
            snippet = _trim_claim_excerpt(norm_claim, m, max_chars=160, split_subclauses=True)
            key = snippet.lower()
            if snippet and key not in seen_perf and not any(key in prev for prev in seen_perf):
                seen_perf.add(key)
                unverified_perf.append(snippet)

    # 5. Deterministic risk level & whitespace opportunities
    whitespace: List[str] = []
    if is_closed_ended:
        whitespace.append(
            "Closed-ended 'consisting of' transition: adding an unclaimed functional component "
            "(e.g., ceramic filler, co-salt, or interphase additive) typically avoids literal infringement."
        )
    if numerical_ranges:
        whitespace.append(
            f"Bounded numerical ranges ({len(numerical_ranges)} quantitative constraints): "
            "evaluate formulations or thicknesses operating cleanly outside the claimed windows."
        )
    if any("in-situ" in p.lower() or "thermal" in p.lower() for p in process_limitations):
        whitespace.append(
            "Process-bound curing limitation: explore alternative curing routes (e.g., UV/room-temperature "
            "curing or ex-situ prefabricated membranes) to step outside process limitations."
        )
    if any("dry-process" in p.lower() or "calendering" in p.lower() for p in process_limitations):
        whitespace.append(
            "Dry-process / binder limitation: wet slurry casting or alternative non-PTFE binders "
            "offer a direct manufacturing design-around."
        )
    if any("lithium salt" in c.lower() for c in composition_bounds):
        whitespace.append(
            "Salt-system specificity: substituting an unclaimed lithium salt (e.g., LiFSI vs. LiTFSI/LiDFOB) "
            "or dual-salt ratio may open FTO white space."
        )
    if unverified_perf:
        whitespace.append(
            "Functional performance language lacks disclosed practical-cell constraints (areal loading, N/P, E/C, stack pressure): "
            "verify experimental reproducibility under practical pouch conditions in Tab 2/Tab 4."
        )
    if not whitespace:
        whitespace.append(
            "Broad independent claim with minimal numerical or process bounds: conduct prior-art invalidity "
            "check and inspect dependent claims (Claims 2+) to locate narrower commercial embodiments."
        )

    # FTO risk heuristic
    if is_closed_ended or (len(numerical_ranges) >= 4 and len(process_limitations) >= 2 and is_semi_closed):
        risk_level = "low"
    elif has_comprising and len(numerical_ranges) == 0 and len(process_limitations) == 0:
        risk_level = "high"
    elif len(numerical_ranges) <= 1 and len(composition_bounds) <= 2 and has_comprising:
        risk_level = "high"
    elif len(numerical_ranges) >= 4 and len(process_limitations) >= 3:
        risk_level = "low"
    else:
        risk_level = "medium"

    if risk_level == "low":
        n_bounds = len(numerical_ranges)
        n_proc = len(process_limitations)
        notes = (
            f"Narrow Claim 1 ({n_bounds} numerical {'bound' if n_bounds == 1 else 'bounds'}, "
            f"{n_proc} structural/process {'constraint' if n_proc == 1 else 'constraints'}"
            + (", closed-ended 'consisting of'" if is_closed_ended else "")
            + "). Strong design-around feasibility via component substitution or out-of-range formulation."
        )
    elif risk_level == "high":
        notes = (
            "Broad open-ended 'comprising' Claim 1 with sparse numerical or process limitations. "
            "High FTO risk — review prosecution history, dependent claims, and prior art before development."
        )
    else:
        n_comp = len(composition_bounds)
        n_ranges = len(numerical_ranges)
        notes = (
            f"Moderate Claim 1 breadth bounded by {n_comp} composition {'element' if n_comp == 1 else 'elements'} and "
            f"{n_ranges} numerical {'range' if n_ranges == 1 else 'ranges'}. Design-around should target mandatory components "
            "or curing/thickness boundaries."
        )

    return Claim1ReviewCard(
        patent_number=normalized_pub,
        assignee=normalized_assignee_str,
        raw_claim_text=extracted_claim,
        core_composition_bounds=composition_bounds,
        numerical_ranges_claimed=numerical_ranges,
        process_or_structural_limitations=process_limitations,
        whitespace_opportunities=whitespace,
        unverified_performance_claims=unverified_perf,
        design_around_notes=notes,
        risk_level=risk_level,
    )


CLAIM1_SYSTEM_INSTRUCTION: str = (
    "You are an expert lithium-ion battery patent attorney and technical scouting analyst.\n"
    "Analyze independent Claim 1 and return ONLY valid JSON with keys:\n"
    "- core_composition_bounds: list[str]\n"
    "- numerical_ranges_claimed: list[str]\n"
    "- process_or_structural_limitations: list[str]\n"
    "- whitespace_opportunities: list[str]\n"
    "- unverified_performance_claims: list[str]\n"
    "- design_around_notes: str\n"
    "- risk_level: 'low' | 'medium' | 'high'\n"
    "Ground every bound strictly in the provided Claim 1 text."
)

_FENCE_JSON_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)


class Claim1Analyzer:
    """
    Claim 1 structured breakdown analyzer supporting deterministic offline heuristics
    and optional Gemini LLM enhancement (with automatic fallback to heuristics on error).
    """

    def __init__(
        self,
        *,
        use_llm: bool = False,
        api_key: Optional[str] = None,
        model: str = DEFAULT_TIER2_MODEL,
        llm_callable: Optional[Callable[[str, str], str]] = None,
        genai_client: Optional[Any] = None,
        max_transient_retries: int = DEFAULT_TRANSIENT_MAX_RETRIES,
        transient_backoff_base_sec: float = DEFAULT_TRANSIENT_BACKOFF_BASE_SEC,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.use_llm = use_llm
        self.api_key = api_key
        self.model = model
        self._llm_callable = llm_callable
        self._genai_client = genai_client
        self.max_transient_retries = max(0, int(max_transient_retries))
        self.transient_backoff_base_sec = max(0.0, float(transient_backoff_base_sec))
        self._sleeper = sleeper
        self.last_analysis_method: str = "heuristic"
        self.last_fallback_reason: Optional[str] = None
        self.last_llm_requests_used: int = 0

    def _invoke_gemini_once(self, client: Any, genai_types: Any, prompt: str) -> str:
        """
        Execute a single Gemini Claim 1 request via Interactions API (`google-genai >= 3.x`)
        with `store=False` and `response_mime_type="application/json"`, falling back to
        `models.generate_content` ONLY on non-quota/non-fatal/non-rate `interactions.create` failures.
        """
        if hasattr(client, "interactions") and hasattr(client.interactions, "create"):
            try:
                interaction = client.interactions.create(
                    model=self.model,
                    input=prompt,
                    system_instruction=CLAIM1_SYSTEM_INSTRUCTION,
                    response_mime_type="application/json",
                    generation_config={"temperature": 0.1},
                    store=False,
                )
                output_text = getattr(interaction, "output_text", None)
                if isinstance(output_text, str) and output_text.strip():
                    return output_text
                steps = getattr(interaction, "steps", None) or []
                collected: List[str] = []
                for step in steps:
                    if getattr(step, "type", None) == "model_output":
                        for part in getattr(step, "content", None) or []:
                            txt = getattr(part, "text", None)
                            if isinstance(txt, str) and txt:
                                collected.append(txt)
                if collected:
                    return "\n".join(collected)
                # Empty response from Interactions call: inspect status & errors so auth/quota/server
                # failures stop or classify accurately without double-calling generate_content.
                reason, is_api_err = _inspect_empty_interaction(
                    interaction,
                    extra_secrets=(self.api_key,),
                )
                if is_api_err:
                    raise RuntimeError(reason)
                return ""
            except Exception as inter_err:
                if (
                    is_fatal_api_error(inter_err)
                    or is_hard_quota_error(inter_err)
                    or is_transient_rate_error(inter_err)
                    or _is_rate_or_quota_429(inter_err)
                ):
                    raise
                if not (hasattr(client, "models") and hasattr(client.models, "generate_content")):
                    raise
                logger.warning(
                    "Claim 1 Interactions API call failed (%s); falling back to models.generate_content.",
                    redact_api_keys(str(inter_err), extra_secrets=(self.api_key,)),
                )

        if hasattr(client, "models") and hasattr(client.models, "generate_content"):
            cfg: Any
            if genai_types is not None and hasattr(genai_types, "GenerateContentConfig"):
                cfg = genai_types.GenerateContentConfig(
                    system_instruction=CLAIM1_SYSTEM_INSTRUCTION,
                    temperature=0.1,
                    response_mime_type="application/json",
                )
            else:
                cfg = {
                    "system_instruction": CLAIM1_SYSTEM_INSTRUCTION,
                    "temperature": 0.1,
                    "response_mime_type": "application/json",
                }
            resp = client.models.generate_content(model=self.model, contents=prompt, config=cfg)
            return str(getattr(resp, "text", "") or "")

        raise RuntimeError(
            "Configured genai_client exposes neither interactions.create nor models.generate_content."
        )

    def _call_llm(self, claim_text: str) -> str:
        prompt = (
            "Break down the following patent independent Claim 1 into structured JSON "
            "(core_composition_bounds, numerical_ranges_claimed, process_or_structural_limitations, "
            "whitespace_opportunities, unverified_performance_claims, design_around_notes, risk_level):\n\n"
            f"{claim_text}"
        )
        self.last_llm_requests_used = 0
        if self._llm_callable is not None:
            self.last_llm_requests_used = 1
            try:
                return self._llm_callable(prompt, CLAIM1_SYSTEM_INSTRUCTION)
            except Exception as exc:
                if is_fatal_api_error(exc):
                    raise FatalAPIError(
                        _format_fatal_api_error(
                            exc,
                            model_name=self.model,
                            extra_secrets=(self.api_key,),
                        )
                    ) from exc
                raise

        genai_mod, genai_types = _import_google_genai()
        client = self._genai_client
        if client is None:
            if genai_mod is None:
                raise RuntimeError("google-genai SDK is not installed")
            try:
                client = genai_mod.Client(api_key=self.api_key) if self.api_key else genai_mod.Client()
            except Exception as exc:
                if is_fatal_api_error(exc):
                    raise FatalAPIError(
                        _format_fatal_api_error(
                            exc,
                            model_name=self.model,
                            extra_secrets=(self.api_key,),
                        )
                    ) from exc
                raise

        for attempt in range(self.max_transient_retries + 1):
            self.last_llm_requests_used += 1
            try:
                return self._invoke_gemini_once(client, genai_types, prompt)
            except Exception as exc:
                if is_fatal_api_error(exc):
                    raise FatalAPIError(
                        _format_fatal_api_error(
                            exc,
                            model_name=self.model,
                            extra_secrets=(self.api_key,),
                        )
                    ) from exc

                if is_hard_quota_error(exc):
                    raise HardQuotaError(
                        redact_api_keys(str(exc), extra_secrets=(self.api_key,))
                    ) from exc

                if is_transient_rate_error(exc) or _is_rate_or_quota_429(exc):
                    if attempt < self.max_transient_retries:
                        backoff = self.transient_backoff_base_sec * (2 ** attempt)
                        logger.warning(
                            "Transient Claim 1 Gemini 429/503 error on attempt %d/%d (%s). "
                            "Backing off %.1fs...",
                            attempt + 1,
                            self.max_transient_retries + 1,
                            redact_api_keys(str(exc), extra_secrets=(self.api_key,)),
                            backoff,
                        )
                        if backoff > 0.0:
                            self._sleeper(backoff)
                        continue
                    if _is_rate_or_quota_429(exc):
                        raise HardQuotaError(
                            redact_api_keys(
                                f"Persistent 429 / quota exhaustion after {attempt + 1} attempts: {exc}",
                                extra_secrets=(self.api_key,),
                            )
                        ) from exc
                raise

        raise RuntimeError("Unexpected Claim 1 LLM retry loop termination.")  # pragma: no cover

    def analyze_text(
        self,
        claim_text: str,
        *,
        patent_number: Optional[str] = None,
        assignee: Optional[str] = None,
    ) -> Claim1ReviewCard:
        extracted_claim = extract_claim1_from_text(claim_text)
        normalized_pub = normalize_publication_number(patent_number) if patent_number else None
        normalized_ass: Optional[str] = None
        if assignee:
            canon, _ = normalize_assignee(assignee)
            normalized_ass = canon if canon != "Unknown" else coerce_optional_str(assignee)

        self.last_analysis_method = "heuristic"
        self.last_fallback_reason = None

        if self.use_llm and (self._llm_callable is not None or self._genai_client is not None or self.api_key):
            try:
                raw_resp = self._call_llm(extracted_claim)
                m = _FENCE_JSON_RE.search(raw_resp)
                json_str = m.group(1) if m else raw_resp.strip()
                data = json.loads(json_str)
                if not isinstance(data, dict):
                    raise ValueError("Claim 1 LLM response is not a JSON object.")
                self.last_analysis_method = "gemini"
                return Claim1ReviewCard(
                    patent_number=normalized_pub,
                    assignee=normalized_ass,
                    raw_claim_text=extracted_claim,
                    core_composition_bounds=list(data.get("core_composition_bounds") or []),
                    numerical_ranges_claimed=list(data.get("numerical_ranges_claimed") or []),
                    process_or_structural_limitations=list(
                        data.get("process_or_structural_limitations") or []
                    ),
                    whitespace_opportunities=list(data.get("whitespace_opportunities") or []),
                    unverified_performance_claims=list(
                        data.get("unverified_performance_claims") or []
                    ),
                    design_around_notes=coerce_optional_str(data.get("design_around_notes")),
                    risk_level=data.get("risk_level") or "medium",
                )
            except FatalAPIError:
                raise
            except Exception as exc:
                safe_err = redact_api_keys(str(exc), extra_secrets=(self.api_key,))
                logger.warning("Claim 1 LLM breakdown failed; falling back to heuristic: %s", safe_err)
                self.last_analysis_method = "heuristic_fallback"
                self.last_fallback_reason = safe_err

        return analyze_claim1_heuristic(
            extracted_claim,
            patent_number=normalized_pub,
            assignee=normalized_ass,
        )

    def analyze_pdf(
        self,
        source: Union[Path, str, bytes, bytearray, io.IOBase],
        *,
        patent_number: Optional[str] = None,
        assignee: Optional[str] = None,
        filename: Optional[str] = None,
    ) -> Claim1ReviewCard:
        parsed = read_pdf(source, source_filename=filename, strip_references=False)
        full_text = parsed.raw_text or parsed.text
        detected_pub, detected_assignee = _extract_pdf_patent_metadata(full_text)
        return self.analyze_text(
            full_text,
            patent_number=patent_number or detected_pub,
            assignee=assignee or detected_assignee,
        )


def analyze_claim1(
    claim_text: str,
    *,
    patent_number: Optional[str] = None,
    assignee: Optional[str] = None,
    use_llm: bool = False,
    api_key: Optional[str] = None,
    llm_callable: Optional[Callable[[str, str], str]] = None,
) -> Claim1ReviewCard:
    """Convenience helper to analyze pasted Claim 1 text into a Claim1ReviewCard."""
    analyzer = Claim1Analyzer(use_llm=use_llm, api_key=api_key, llm_callable=llm_callable)
    return analyzer.analyze_text(claim_text, patent_number=patent_number, assignee=assignee)


def analyze_claim1_from_pdf(
    source: Union[Path, str, bytes, bytearray, io.IOBase],
    *,
    patent_number: Optional[str] = None,
    assignee: Optional[str] = None,
    filename: Optional[str] = None,
    use_llm: bool = False,
    api_key: Optional[str] = None,
    llm_callable: Optional[Callable[[str, str], str]] = None,
) -> Claim1ReviewCard:
    """Convenience helper to extract and analyze Claim 1 directly from a patent PDF."""
    analyzer = Claim1Analyzer(use_llm=use_llm, api_key=api_key, llm_callable=llm_callable)
    return analyzer.analyze_pdf(
        source,
        patent_number=patent_number,
        assignee=assignee,
        filename=filename,
    )


# =============================================================================
# End-to-End Tab 3 PatentLandscapeSummary Orchestrator
# =============================================================================


def analyze_patent_landscape(
    records: Sequence[PatentRecord],
    *,
    papers: Optional[Sequence[Union[PaperRecord, LiteratureScoutEntry]]] = None,
    ipc_presets: Optional[Sequence[str]] = None,
    claim_reviews: Optional[Sequence[Claim1ReviewCard]] = None,
    top_n_assignees: Optional[int] = 15,
    fuzzy_threshold: float = 84.0,
    pi_threshold: float = 85.0,
    institution_threshold: float = 82.0,
) -> PatentLandscapeSummary:
    """
    Run the complete Tab 3 Patent Landscape Intelligence pipeline:
    1. Optional IPC/CPC preset filtering
    2. `rapidfuzz` assignee normalization & categorization
    3. Simple Family deduplication & family-size ranking
    4. Unique families by year & assignee category distribution
    5. Assignee x CPC white-space matrix
    6. Optional Tab 1 PI / institution-to-patent crossover matching
    7. Attach Claim 1 review cards -> validated `PatentLandscapeSummary`
    """
    working = list(records)
    if ipc_presets is not None:
        working = filter_patents_by_ipc_cpc(working, preset_codes=ipc_presets)

    normalized = cluster_and_normalize_assignees(working, fuzzy_threshold=fuzzy_threshold)
    families = deduplicate_simple_families(normalized, auto_normalize_assignees=False)

    year_counts: Counter[int] = Counter()
    category_counts: Counter[str] = Counter()
    for fam in families:
        if fam.earliest_year is not None:
            year_counts[fam.earliest_year] += 1
        category_counts[fam.assignee_category.value] += 1

    families_by_year = dict(sorted(year_counts.items()))
    assignee_category_counts = dict(category_counts)

    whitespace_matrix = build_whitespace_matrix(
        families,
        preset_codes=ipc_presets if ipc_presets is not None else list(IPC_CPC_PRESETS.keys()),
        top_n_assignees=top_n_assignees,
    )

    crossovers: List[PaperToPatentMatch] = []
    if papers:
        crossovers = match_papers_to_patents(
            papers,
            families,
            pi_threshold=pi_threshold,
            institution_threshold=institution_threshold,
        )

    return PatentLandscapeSummary(
        total_raw_records=len(normalized),
        unique_family_count=len(families),
        families=families,
        families_by_year=families_by_year,
        assignee_category_counts=assignee_category_counts,
        whitespace_matrix=whitespace_matrix,
        paper_patent_crossovers=crossovers,
        claim_reviews=list(claim_reviews) if claim_reviews else [],
    )
