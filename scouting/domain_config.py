"""
Declarative Domain Configuration for Li-Scout (Tabs 1–3 Backend).

Provides the single source of truth for:
- Modern Gemini model selections, batch size presets (5 / 10 / 15), and RPM pacing defaults
- Compact Tier 1 abstract triage JSON schema & prompt builders (omitting unmentioned fields)
- Tier 2 verbatim-grounded full-text experimental extraction prompts (Zero-Fabrication rule)
- Targeted Li-ion IPC/CPC patent classification presets (H01M 10/052 – 0569)
- Literature-cited practical-cell benchmark threshold profiles (QSE/LMB, SSB, Conventional Li-Ion)
- Canonical Li-ion frontier chemistry taxonomy used by offline heuristic fallbacks
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from models import BenchmarkThresholdProfile, PaperRecord, TechTrack


# =============================================================================
# Gemini Models, Batching & Pacing Defaults
# =============================================================================

DEFAULT_TIER1_MODEL: str = "gemini-3.5-flash-lite"
FALLBACK_TIER1_MODEL: str = "gemini-3.1-flash-lite"
DEFAULT_TIER2_MODEL: str = "gemini-4-hydrogen"

SUPPORTED_GEMINI_MODELS: Tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-4-hydrogen",
)

SUPPORTED_TIER1_MODELS: Tuple[str, ...] = SUPPORTED_GEMINI_MODELS

ALLOWED_BATCH_SIZES: Tuple[int, ...] = (5, 10, 15)
DEFAULT_BATCH_SIZE: int = 10
SPLIT_RETRY_BATCH_SIZE: int = 5

BATCH_SIZE_LABELS: Dict[int, str] = {
    5: "5 (Max Precision)",
    10: "10 (Balanced)",
    15: "15 (Fast)",
}

# Proactive ~4.5s spacing keeps free-tier traffic safely under ~13.3 RPM
DEFAULT_MIN_REQUEST_INTERVAL_SEC: float = 4.5
DEFAULT_CHUNK_BATCHES: int = 5
DEFAULT_MIN_ABSTRACT_CHARS: int = 20
DEFAULT_TRANSIENT_MAX_RETRIES: int = 3
DEFAULT_TRANSIENT_BACKOFF_BASE_SEC: float = 2.0
DEFAULT_TRANSIENT_BACKOFF_MAX_SEC: float = 8.0


def build_tier1_generation_config(model_name: str) -> Dict[str, Any]:
    """
    Build modern Gemini Interactions API `generation_config` for fast Tier 1 triage.

    - Omits deprecated `temperature` / `top_p` / `top_k` on newer Gemini models.
    - Uses lightweight thinking while respecting per-model `thinking_level` limits:
      * Flash-Lite / Gemini 3.x models: `"minimal"`
      * Gemini 4 models (where `"minimal"` is rejected): `"low"`
      * Gemma models: `{}` (no `thinking_level` parameter)
    """
    normalized = (model_name or "").strip().lower()
    if normalized.startswith("models/"):
        normalized = normalized[len("models/") :]
    if not normalized or normalized.startswith("gemma"):
        return {}
    if normalized.startswith("gemini-4"):
        return {"thinking_level": "low"}
    if "flash-lite" in normalized or normalized.startswith("gemini-3"):
        return {"thinking_level": "minimal"}
    return {"thinking_level": "low"}


def normalize_batch_size(batch_size: Optional[int]) -> int:
    """Validate and normalize Tier 1 batch size to one of (5, 10, 15)."""
    if batch_size is None:
        return DEFAULT_BATCH_SIZE
    try:
        parsed = int(batch_size)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Invalid batch_size {batch_size!r}; expected one of {ALLOWED_BATCH_SIZES}."
        ) from exc
    if parsed not in ALLOWED_BATCH_SIZES:
        raise ValueError(
            f"Unsupported batch_size={parsed}; allowed values are {ALLOWED_BATCH_SIZES}."
        )
    return parsed


# =============================================================================
# Compact Tier 1 Abstract Triage Schema & Prompt Builders
# =============================================================================

TIER1_SYSTEM_INSTRUCTION: str = (
    "You are an expert lithium-ion and next-generation battery technology scouting analyst.\n"
    "Your job is high-throughput Tier 1 abstract triage across frontier battery papers "
    "(quasi-solid/gel-polymer electrolytes, sulfide/halide/oxide solid-state electrolytes, "
    "advanced cathodes, Si/C and Li-metal anodes, and functional liquid electrolytes).\n\n"
    "STRICT ZERO-CLUTTER & ZERO-FABRICATION RULES:\n"
    "1. Extract ONLY facts explicitly stated in the paper title or abstract.\n"
    "2. OMIT any unmentioned optional field from the JSON object (or set it to null). "
    "NEVER write placeholder strings such as 'Not Reported', 'N/A', 'None', 'Unknown', or 'Unspecified'.\n"
    "3. Return one entry per input paper with the exact matching 'paper_index' (0-based integer) "
    "and 'paper_id'. Do NOT drop, merge, or duplicate papers.\n"
    "4. Keep field values crisp and scannable (concise technical terms, <= 180 chars for headline_claim).\n"
    "5. Score 'relevance_score' on a 0.0 to 10.0 scale reflecting technical relevance to the target "
    "scouting topic and practical engineering signal."
)

# Compact JSON Schema for Gemini Interactions API response_format.
# Optional fields are deliberately omitted from `required` so the model omits unmentioned fields.
TIER1_BATCH_RESPONSE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "description": "One compact extraction object per input paper in exact batch order.",
            "items": {
                "type": "object",
                "properties": {
                    "paper_index": {
                        "type": "integer",
                        "description": "0-based index of the paper in the input batch.",
                    },
                    "paper_id": {
                        "type": "string",
                        "description": "Exact paper_id from the input batch.",
                    },
                    "electrolyte_or_tech_class": {
                        "type": "string",
                        "description": "Electrolyte chemistry or primary battery technology class (omit if unmentioned).",
                    },
                    "cathode_material": {
                        "type": "string",
                        "description": "Cathode active material such as NCM811, LFP, NCA, LCO (omit if unmentioned).",
                    },
                    "anode_material": {
                        "type": "string",
                        "description": "Anode material such as Li metal, Si/C, Graphite, Anode-free (omit if unmentioned).",
                    },
                    "target_bottleneck": {
                        "type": "string",
                        "description": "Primary failure mode or engineering bottleneck targeted (omit if unmentioned).",
                    },
                    "scale_signal": {
                        "type": "string",
                        "description": "Cell format or scale signal such as Ah pouch, coin cell, symmetric cell (omit if unmentioned).",
                    },
                    "headline_claim": {
                        "type": "string",
                        "description": "One concise sentence summarizing the key quantitative claim (omit if unmentioned).",
                    },
                    "relevance_score": {
                        "type": "number",
                        "description": "Relevance to the scouting topic from 0.0 to 10.0.",
                    },
                },
                "required": ["paper_index", "paper_id", "relevance_score"],
            },
        }
    },
    "required": ["items"],
}


def build_tier1_batch_prompt(
    papers: Sequence[PaperRecord],
    *,
    topic: Optional[str] = None,
    track: Optional[TechTrack] = None,
    max_abstract_chars: int = 1800,
) -> str:
    """
    Build a compact Tier 1 batch extraction prompt for a slice of papers.

    Instructs the model to return a JSON object `{"items": [...]}` with exactly
    `len(papers)` entries and to omit unmentioned fields rather than outputting
    'Not Reported'.
    """
    topic_line = f"Target Scouting Topic: {topic.strip()}\n" if topic and topic.strip() else ""
    track_line = f"Active Technology Track: {track.value}\n" if track is not None else ""

    paper_blocks: List[str] = []
    for idx, paper in enumerate(papers):
        raw_abs = (paper.abstract or "").strip()
        if len(raw_abs) > max_abstract_chars:
            raw_abs = raw_abs[:max_abstract_chars].rstrip() + "..."
        year_str = f" ({paper.year})" if paper.year else ""
        venue_str = f" | Venue: {paper.venue}" if paper.venue else ""
        paper_blocks.append(
            f"[{idx}] paper_id={paper.paper_id}{year_str}{venue_str}\n"
            f"Title: {paper.title}\n"
            f"Abstract: {raw_abs}"
        )

    joined_papers = "\n\n".join(paper_blocks)
    return (
        f"{topic_line}"
        f"{track_line}"
        f"Analyze the following {len(papers)} battery research abstracts.\n"
        f"Return ONLY valid JSON matching: {{\"items\": [ ... ]}} with EXACTLY {len(papers)} objects "
        f"(one per paper_index 0..{len(papers) - 1}).\n"
        "Fields per object:\n"
        "- paper_index (int, required)\n"
        "- paper_id (string, required)\n"
        "- relevance_score (float 0.0-10.0, required)\n"
        "- Optional fields (OMIT the key completely if not explicitly stated; NEVER write 'Not Reported' or 'N/A'):\n"
        "  electrolyte_or_tech_class, cathode_material, anode_material, "
        "target_bottleneck, scale_signal, headline_claim\n\n"
        f"PAPERS:\n{joined_papers}"
    )


# =============================================================================
# Tier 2 Full-Text Verbatim Experimental Extraction Schema & Prompts
# =============================================================================

TIER2_SYSTEM_INSTRUCTION: str = (
    "You are an expert battery cell engineering auditor performing a Tier 2 Practical Reality Audit "
    "on a full-text scientific manuscript.\n"
    "ZERO-FABRICATION & VERBATIM-GROUNDING MANDATE:\n"
    "1. Extract ONLY experimental cell assembly and testing parameters explicitly reported in the text or tables.\n"
    "2. If a parameter is omitted in the manuscript, set it to null — NEVER guess, infer, or back-calculate "
    "(first-principles N/P and E/C back-calculations are performed deterministically downstream).\n"
    "3. For every non-null extracted numeric parameter or cell format, include an exact verbatim quote "
    "copied character-for-character from the manuscript in `evidence_quotes` with `field_name`, `quote`, "
    "and optional `page_number`/`section`.\n"
    "4. NEVER fabricate quotes or write placeholder strings like 'Not Reported', 'N/A', or 'Unknown'."
)

TIER2_RESPONSE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "document_title": {"type": "string"},
        "electrolyte_system": {"type": ["string", "null"]},
        "cathode_material": {"type": ["string", "null"]},
        "anode_material": {"type": ["string", "null"]},
        "areal_loading_mAh_cm2": {"type": ["number", "null"]},
        "cathode_active_mass_loading_mg_cm2": {"type": ["number", "null"]},
        "electrode_diameter_mm": {"type": ["number", "null"]},
        "reported_np_ratio": {"type": ["number", "null"]},
        "li_foil_thickness_um": {"type": ["number", "null"]},
        "anode_free": {"type": "boolean"},
        "reported_ec_ratio_g_Ah": {"type": ["number", "null"]},
        "reported_ec_ratio_uL_mAh": {"type": ["number", "null"]},
        "electrolyte_volume_uL": {"type": ["number", "null"]},
        "electrolyte_density_g_mL": {"type": ["number", "null"]},
        "liquid_plasticizer_wt_pct": {"type": ["number", "null"]},
        "stack_pressure_MPa": {"type": ["number", "null"]},
        "electrolyte_separator_thickness_um": {"type": ["number", "null"]},
        "operating_temp_C": {"type": ["number", "null"]},
        "cold_test_temp_C": {"type": ["number", "null"]},
        "cell_format": {"type": ["string", "null"]},
        "cell_capacity_mAh": {"type": ["number", "null"]},
        "cycle_life_count": {"type": ["integer", "null"]},
        "capacity_retention_pct": {"type": ["number", "null"]},
        "coulombic_efficiency_pct": {"type": ["number", "null"]},
        "ionic_conductivity_mS_cm": {"type": ["number", "null"]},
        "evidence_quotes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "field_name": {"type": "string"},
                    "quote": {"type": "string"},
                    "page_number": {"type": ["integer", "null"]},
                    "section": {"type": ["string", "null"]},
                },
                "required": ["field_name", "quote"],
            },
        },
        "extraction_notes": {"type": ["string", "null"]},
    },
    "required": ["document_title", "evidence_quotes"],
}


def build_tier2_extraction_prompt(
    *,
    track: TechTrack = TechTrack.QSE_LMB,
    manuscript_text: str = "",
) -> str:
    """Build the Tier 2 verbatim-grounded experimental metrics extraction prompt."""
    body_section = f"\n\nMANUSCRIPT TEXT:\n{manuscript_text}\n" if manuscript_text else ""
    return (
        f"Active Track: {track.value}\n"
        "Extract experimental full-cell assembly and testing parameters into a single JSON object with keys:\n"
        "- document_title, electrolyte_system, cathode_material, anode_material\n"
        "- areal_loading_mAh_cm2, cathode_active_mass_loading_mg_cm2, electrode_diameter_mm\n"
        "- reported_np_ratio, li_foil_thickness_um, anode_free\n"
        "- reported_ec_ratio_g_Ah, reported_ec_ratio_uL_mAh, electrolyte_volume_uL, "
        "electrolyte_density_g_mL, liquid_plasticizer_wt_pct\n"
        "- stack_pressure_MPa, electrolyte_separator_thickness_um, operating_temp_C, "
        "cold_test_temp_C, cell_format, cell_capacity_mAh\n"
        "- cycle_life_count, capacity_retention_pct, coulombic_efficiency_pct, ionic_conductivity_mS_cm\n"
        "- evidence_quotes: [{\"field_name\": str, \"quote\": str, \"page_number\": int|null, \"section\": str|null}]\n"
        "- extraction_notes\n\n"
        "STRICT ZERO-FABRICATION RULES:\n"
        "- Set any unmentioned field to null (do NOT calculate N/P or E/C if not explicitly stated).\n"
        "- Every non-null quantitative parameter MUST have a matching verbatim quote copied directly "
        "from the manuscript text in `evidence_quotes`."
        f"{body_section}"
    )


# =============================================================================
# Targeted Li-Ion IPC / CPC Patent Presets (Tab 3)
# =============================================================================


@dataclass(frozen=True)
class PatentClassPreset:
    """Targeted IPC/CPC classification preset for Li-ion technology scouting."""

    code: str
    label_en: str
    label_zh: str
    label_zh_hk: str
    tracks: Tuple[TechTrack, ...]

    def get_label(self, lang: str = "en") -> str:
        """Return localized preset label for `'en'`, `'zh'`, or `'zh-HK'`."""
        norm = (lang or "en").strip().lower().replace("_", "-")
        if norm == "zh-hk":
            return self.label_zh_hk or self.label_zh or self.label_en
        if norm.startswith("zh"):
            return self.label_zh or self.label_en
        return self.label_en


IPC_CPC_PRESETS: Dict[str, PatentClassPreset] = {
    "H01M 10/052": PatentClassPreset(
        code="H01M 10/052",
        label_en="Li-ion & Li-metal secondary batteries",
        label_zh="锂离子与锂金属二次电池",
        label_zh_hk="鋰離子與鋰金屬二次電池",
        tracks=(TechTrack.QSE_LMB, TechTrack.SSB, TechTrack.CONVENTIONAL_LI),
    ),
    "H01M 10/0562": PatentClassPreset(
        code="H01M 10/0562",
        label_en="Solid electrolytes (sulfide / halide / oxide)",
        label_zh="固态电解质（硫化物 / 卤化物 / 氧化物）",
        label_zh_hk="固態電解質（硫化物 / 鹵化物 / 氧化物）",
        tracks=(TechTrack.SSB,),
    ),
    "H01M 10/0565": PatentClassPreset(
        code="H01M 10/0565",
        label_en="Polymeric & gel-polymer electrolytes (QSE)",
        label_zh="聚合物与凝胶聚合物电解质（QSE）",
        label_zh_hk="聚合物與凝膠聚合物電解質（QSE）",
        tracks=(TechTrack.QSE_LMB,),
    ),
    "H01M 10/0567": PatentClassPreset(
        code="H01M 10/0567",
        label_en="Electrolyte additives",
        label_zh="电解质添加剂",
        label_zh_hk="電解質添加劑",
        tracks=(TechTrack.QSE_LMB, TechTrack.CONVENTIONAL_LI),
    ),
    "H01M 10/0568": PatentClassPreset(
        code="H01M 10/0568",
        label_en="Lithium salts & solutes",
        label_zh="锂盐与溶质",
        label_zh_hk="鋰鹽與溶質",
        tracks=(TechTrack.QSE_LMB, TechTrack.CONVENTIONAL_LI),
    ),
    "H01M 10/0569": PatentClassPreset(
        code="H01M 10/0569",
        label_en="Non-aqueous solvents",
        label_zh="非水溶剂",
        label_zh_hk="非水溶劑",
        tracks=(TechTrack.QSE_LMB, TechTrack.CONVENTIONAL_LI),
    ),
}


# =============================================================================
# Literature-Cited Practical-Cell Benchmark Profiles (Tab 2 & Sidebar)
# =============================================================================

BENCHMARK_CITATIONS: Dict[str, str] = {
    "areal_loading": "Battery500; Liu et al. (Nat. Energy 2019); Randau et al. (Nat. Energy 2020)",
    "np_ratio": "Battery500; Liu et al. (Nat. Energy 2019)",
    "ec_ratio": "Battery500; Liu et al. (Nat. Energy 2019)",
    "liquid_plasticizer": "Industrial semi-solid / gel-polymer electrolyte benchmarks",
    "stack_pressure": "Janek & Zeier (Nat. Energy 2023); Randau et al. (Nat. Energy 2020)",
    "separator_thickness": "Randau et al. (Nat. Energy 2020)",
    "operating_temp": "Standard EV / ESS room-temperature operation benchmark",
    "cell_format": "Commercial multi-layer pouch scale-up readiness",
}

TRACK_APPLICABLE_METRICS: Dict[TechTrack, Tuple[str, ...]] = {
    TechTrack.QSE_LMB: (
        "areal_loading",
        "np_ratio",
        "ec_ratio",
        "liquid_plasticizer",
        "separator_thickness",
        "operating_temp",
        "cell_format",
    ),
    TechTrack.SSB: (
        "areal_loading",
        "np_ratio",
        "stack_pressure",
        "separator_thickness",
        "operating_temp",
        "cell_format",
    ),
    TechTrack.CONVENTIONAL_LI: (
        "areal_loading",
        "ec_ratio",
        "operating_temp",
        "cell_format",
    ),
}


def get_default_benchmark_profile(track: TechTrack | str = TechTrack.QSE_LMB) -> BenchmarkThresholdProfile:
    """
    Return the literature-cited default BenchmarkThresholdProfile for the given track.
    All values remain user-editable in the UI and validated by Pydantic v2.
    """
    resolved = TechTrack.coerce(track)
    if resolved == TechTrack.SSB:
        return BenchmarkThresholdProfile(
            track=TechTrack.SSB,
            areal_loading_practical_min=3.0,
            areal_loading_borderline_min=2.0,
            np_ratio_practical_max=2.5,
            np_ratio_borderline_max=5.0,
            li_thickness_practical_max_um=50.0,
            li_thickness_borderline_max_um=100.0,
            stack_pressure_practical_max_MPa=2.0,
            stack_pressure_borderline_max_MPa=10.0,
            separator_thickness_practical_max_um=50.0,
            separator_thickness_borderline_max_um=100.0,
            operating_temp_practical_max_C=30.0,
            operating_temp_borderline_max_C=50.0,
            operating_temp_elevated_gap_min_C=55.0,
            default_electrolyte_density_g_mL=1.2,
        )
    if resolved == TechTrack.CONVENTIONAL_LI:
        return BenchmarkThresholdProfile(
            track=TechTrack.CONVENTIONAL_LI,
            areal_loading_practical_min=3.0,
            areal_loading_borderline_min=2.0,
            ec_ratio_practical_max_g_Ah=3.0,
            ec_ratio_borderline_max_g_Ah=5.0,
            operating_temp_practical_max_C=30.0,
            operating_temp_borderline_max_C=50.0,
            operating_temp_elevated_gap_min_C=55.0,
            default_electrolyte_density_g_mL=1.2,
        )
    # Default: QSE / LMB
    return BenchmarkThresholdProfile(
        track=TechTrack.QSE_LMB,
        areal_loading_practical_min=3.0,
        areal_loading_borderline_min=2.0,
        np_ratio_practical_max=2.5,
        np_ratio_borderline_max=5.0,
        li_thickness_practical_max_um=50.0,
        li_thickness_borderline_max_um=100.0,
        ec_ratio_practical_max_g_Ah=3.0,
        ec_ratio_borderline_max_g_Ah=5.0,
        plasticizer_practical_max_wt_pct=20.0,
        plasticizer_borderline_max_wt_pct=40.0,
        separator_thickness_practical_max_um=50.0,
        separator_thickness_borderline_max_um=100.0,
        operating_temp_practical_max_C=30.0,
        operating_temp_borderline_max_C=50.0,
        operating_temp_elevated_gap_min_C=55.0,
        default_electrolyte_density_g_mL=1.2,
    )


# =============================================================================
# Canonical Li-Ion Frontier Taxonomy (For Prompting & Offline Heuristics)
# =============================================================================

# Ordered from most specific to most general; tuple of (canonical_label, regex_pattern)
ELECTROLYTE_TECH_PATTERNS: Tuple[Tuple[str, str], ...] = (
    (
        "In-situ Gel-Polymer Electrolyte (QSE)",
        r"\b(?:in[- ]?situ\s+(?:polymeriz\w*\s+)?gel[- ]?polymer|in[- ]?situ\s+quasi[- ]?solid|"
        r"in[- ]?situ\s+gpe|in[- ]?situ\s+qse)\b",
    ),
    (
        "Gel-Polymer / Quasi-Solid Electrolyte (QSE)",
        r"\b(?:gel[- ]?polymer\s+electrolyte|quasi[- ]?solid[- ]?(?:state\s+)?electrolyte|"
        r"semi[- ]?solid\s+electrolyte|polymer\s+gel\s+electrolyte|\bgpe\b|\bqse\b)\b",
    ),
    (
        "Sulfide All-Solid-State Electrolyte (SSB)",
        r"\b(?:sulfide\s+(?:solid|all[- ]?solid)[- ]?(?:state\s+)?electrolyte|argyrodite|"
        r"li6ps5cl|li6ps5br|li6ps5x|lpscl|lgps|li10gep2s12|li7p3s11|li3ps4|thiophosphate)\b",
    ),
    (
        "Halide All-Solid-State Electrolyte (SSB)",
        r"\b(?:halide\s+(?:solid|all[- ]?solid)[- ]?(?:state\s+)?electrolyte|"
        r"li3incl6|li3ycl6|li3ybr6|li2zrcl6|li3sccl6|oxyhalide\s+solid\s+electrolyte)\b",
    ),
    (
        "Oxide / Garnet Solid Electrolyte (SSB)",
        r"\b(?:oxide\s+solid\s+electrolyte|garnet\s+(?:solid\s+)?electrolyte|"
        r"llzo|li7la3zr2o12|latp|lagp|llto|perovskite\s+solid\s+electrolyte)\b",
    ),
    (
        "Composite Solid-State Electrolyte",
        r"\b(?:composite\s+(?:solid|polymer)[- ]?(?:state\s+)?electrolyte|"
        r"organic[- ]inorganic\s+composite\s+electrolyte|\bcse\b)\b",
    ),
    (
        "Solid Polymer Electrolyte (SPE)",
        r"\b(?:solid\s+polymer\s+electrolyte|peo[- ]based\s+solid\s+electrolyte|\bspe\b)\b",
    ),
    (
        "Localized High-Concentration Electrolyte (LHCE)",
        r"\b(?:localized\s+high[- ]?concentration\s+electrolyte|\blhce\b)\b",
    ),
    (
        "Weakly Solvating Electrolyte (WSE)",
        r"\b(?:weakly\s+solvating\s+electrolyte|\bwse\b)\b",
    ),
    (
        "Fluorinated Liquid Electrolyte",
        r"\b(?:fluorinated\s+(?:liquid\s+|ether\s+|carbonate\s+)?electrolyte|"
        r"all[- ]fluorinated\s+electrolyte)\b",
    ),
    (
        "All-Solid-State Electrolyte (SSB)",
        r"\b(?:all[- ]?solid[- ]?state\s+(?:lithium|li[- ]?(?:ion|metal))?\s*(?:batter\w*|electrolyte)|"
        r"\bassb\b|\basslb\b)\b",
    ),
    (
        "Liquid Carbonate Electrolyte",
        r"\b(?:carbonate[- ]based\s+electrolyte|liquid\s+carbonate\s+electrolyte|ec/dmc|ec/emc|ec/dec)\b",
    ),
)

CATHODE_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ("NCM811", r"\b(?:ncm\s*811|nmc\s*811|lini0\.8co0\.1mn0\.1o2)\b"),
    ("NCM622", r"\b(?:ncm\s*622|nmc\s*622|lini0\.6co0\.2mn0\.2o2)\b"),
    ("NCM523", r"\b(?:ncm\s*523|nmc\s*523|nmc\s*532|ncm\s*532)\b"),
    ("NCM90 / High-Ni NCM", r"\b(?:ncm\s*9\d\d|nmc\s*9\d\d|ni[- ]?rich\s+(?:layered\s+)?(?:ncm|nmc|cathode)|high[- ]?nickel\s+cathode)\b"),
    ("NCM / NMC", r"\b(?:ncm|nmc|lini[a-z0-9.]+co[a-z0-9.]+mn[a-z0-9.]+o2)\b"),
    ("NCA", r"\b(?:nca|lini0\.8co0\.15al0\.05o2)\b"),
    ("LMFP", r"\b(?:lmfp|limn[0-9.]*fe[0-9.]*po4)\b"),
    ("LiFePO4 (LFP)", r"\b(?:lifepo4|\blfp\b)\b"),
    ("LiCoO2 (LCO)", r"\b(?:licoo2|\blco\b)\b"),
    ("LNMO (High-Voltage Spinel)", r"\b(?:lnmo|lini0\.5mn1\.5o4)\b"),
    ("Li-rich Mn-rich (LMR)", r"\b(?:li[- ]?rich\s+(?:mn[- ]?rich|manganese[- ]?rich|layered)\s+cathode|\blmr\b)\b"),
    ("Sulfur (Li-S)", r"\b(?:li[- ]?s\s+batter\w*|lithium[- ]?sulfur|sulfur\s+cathode)\b"),
)

ANODE_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ("Anode-free (Cu)", r"\b(?:anode[- ]?free|li[- ]?free\s+anode|zero[- ]excess\s+li)\b"),
    ("Li-In Alloy", r"\b(?:li[- ]?in\s+alloy|li[- ]?in\s+anode|lithium[- ]indium)\b"),
    ("Li Metal", r"\b(?:li[- ]?metal\s+(?:anode|batter\w*|foil|pouch)|lithium[- ]?metal\s+(?:anode|batter\w*|foil|pouch)|\|\|\s*li\b|\bli\s*\|\|)\b"),
    ("Si/C Composite", r"\b(?:si/c|si@c|silicon[- ]?carbon\s+anode|silicon[- ]graphite)\b"),
    ("SiOx", r"\b(?:siox|silicon\s+oxide\s+anode)\b"),
    ("Silicon", r"\b(?:silicon\s+anode|si\s+anode|micro[- ]?silicon\s+anode)\b"),
    ("Graphite", r"\b(?:graphite\s+anode|natural\s+graphite|artificial\s+graphite)\b"),
    ("Li4Ti5O12 (LTO)", r"\b(?:li4ti5o12|\blto\b\s+anode)\b"),
)

BOTTLENECK_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ("Li dendrite suppression", r"\b(?:dendrit\w*|mossy\s+li|dead\s+li(?:thium)?)\b"),
    ("Low-temperature / sub-zero kinetics", r"\b(?:sub[- ]?zero|low[- ]?temperature|wide[- ]?temperature|-[23456]\d\s*°?\s*c|cold\s+temperature)\b"),
    ("Thermal safety / non-flammability", r"\b(?:thermal\s+runaway|non[- ]?flammab\w*|flame[- ]?retard\w*|fire[- ]?safety|thermal\s+safety|nail\s+penetration)\b"),
    ("Low stack pressure operation", r"\b(?:stack\s+pressure|low[- ]?pressure|external\s+pressure|zero[- ]?pressure|mpa)\b"),
    ("High-voltage cathode stability", r"\b(?:high[- ]?voltage|4\.[45678]\s*v|cei\b|cathode[- ]electrolyte\s+interphase|oxidation\s+stability)\b"),
    ("Interfacial stability (SEI/CEI)", r"\b(?:interfacial\s+(?:resistance|stability|impedance|contact)|solid\s+electrolyte\s+interphase|\bsei\b)\b"),
    ("Ionic conductivity / Li+ transport", r"\b(?:ionic\s+conductivity|transference\s+number|desolvation|li\+?\s+transport)\b"),
    ("Fast charging", r"\b(?:fast[- ]?charg\w*|high[- ]?rate\s+capab\w*)\b"),
    ("Lean electrolyte / practical pouch", r"\b(?:lean\s+electrolyte|low\s+n/p|practical\s+pouch|high\s+areal\s+loading)\b"),
)

SCALE_SIGNAL_PATTERNS: Tuple[Tuple[str, str], ...] = (
    (
        "Ah-level / multi-layer pouch cell",
        r"\b(?:multi[- ]?layer\s+pouch|ah[- ]?(?:level|scale|class)\s+pouch|\d+(?:\.\d+)?\s*ah\s+pouch)\b",
    ),
    (
        "Single-layer pouch cell",
        r"\b(?:single[- ]?layer\s+pouch|monolayer\s+pouch)\b",
    ),
    (
        "Pouch cell",
        r"\b(?:pouch\s+cell|pouch[- ]?type\s+cell|soft[- ]?pack\s+cell)\b",
    ),
    (
        "Cylindrical / prismatic cell",
        r"\b(?:cylindrical\s+cell|prismatic\s+cell|18650|21700|4680)\b",
    ),
    (
        "Coin full cell",
        r"\b(?:coin\s+(?:full\s+)?cell|cr2032|cr2025|full\s+cell)\b",
    ),
    (
        "Symmetric / half cell",
        r"\b(?:symmetric\s+cell|li\|\|li|li\|li|half[- ]?cell|li\|\|cu)\b",
    ),
)
