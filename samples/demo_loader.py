"""
Offline Demo Bundle Loader for Li-Scout (100% Zero-API-Key Ready).

Loads and validates the two built-in offline demo tracks:
- Primary Flagship (`demo_qse`): Quasi-Solid / In-Situ Gel-Polymer Electrolytes (QSE)
- Secondary Frontier (`demo_ssb`): Sulfide & Halide All-Solid-State Electrolytes (SSB)

Each bundle provides:
- Curated Tab 1 literature abstracts, global lab/PI/country metadata, and compact Tier 1 extractions
- Pre-audited Tab 2 full-text practical-cell examples (re-audited deterministically against
  default or user-edited `BenchmarkThresholdProfile` thresholds)
- Real Lens.org Tab 3 patent CSV exports (`H01M 10/0565` for QSE, `H01M 10/0562` for SSB)
  with real Simple Family duplicates, assignee variants, and real Tab 1 PI/institution crossovers
- Published independent Claim 1 samples extracted from real US patents and analyzed offline
- Tab 4 Scenario Match scores, 3-stage Go/No-Go validation roadmap, and export-ready
  `ScoutingBriefPayload`
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from pydantic import BaseModel, Field

from localization import get_text
from models import (
    BenchmarkThresholdProfile,
    Claim1ReviewCard,
    ExtractedExperimentalMetrics,
    LiteratureScoutEntry,
    PatentLandscapeSummary,
    PatentRecord,
    RealityAuditReport,
    ScenarioMatchScore,
    ScoutingBriefPayload,
    SearchQueryConfig,
    TechTrack,
    ValidationRoadmap,
)
from patents.analyzer import analyze_claim1_heuristic, analyze_patent_landscape
from patents.parser import parse_patents
from scouting.reality_audit import audit_manuscript, get_benchmark_profile
from validation.scenario_planner import build_scouting_brief_payload

SAMPLES_DIR: Path = Path(__file__).resolve().parent

DEMO_QSE_ID: str = "demo_qse"
DEMO_SSB_ID: str = "demo_ssb"
AVAILABLE_DEMO_BUNDLES: Tuple[str, ...] = (DEMO_QSE_ID, DEMO_SSB_ID)

_BUNDLE_ALIASES: Dict[str, str] = {
    "demo_qse": DEMO_QSE_ID,
    "qse": DEMO_QSE_ID,
    "qse_lmb": DEMO_QSE_ID,
    "gel": DEMO_QSE_ID,
    "gel_polymer": DEMO_QSE_ID,
    "quasi_solid": DEMO_QSE_ID,
    "demo_ssb": DEMO_SSB_ID,
    "ssb": DEMO_SSB_ID,
    "assb": DEMO_SSB_ID,
    "solid_state": DEMO_SSB_ID,
    "sulfide": DEMO_SSB_ID,
    "halide": DEMO_SSB_ID,
}


# =============================================================================
# Typed Demo Bundle Data Contracts
# =============================================================================


def _pick_localized_field(
    lang: str,
    *,
    en: str,
    zh: str,
    zh_hk: Optional[str] = None,
) -> str:
    """Resolve a localized metadata string for `'en'`, `'zh'`, or `'zh-HK'`."""
    norm = (lang or "en").strip().lower().replace("_", "-")
    if norm == "zh-hk":
        return zh_hk or zh or en
    if norm.startswith("zh"):
        return zh or en
    return en


class DemoBundleMeta(BaseModel):
    """Metadata describing an offline Demo Mode track."""

    bundle_id: str = Field(min_length=1)
    track: TechTrack
    is_primary: bool = False
    title_en: str = Field(min_length=1)
    title_zh: str = Field(min_length=1)
    title_zh_hk: str = ""
    topic_en: str = Field(min_length=1)
    topic_zh: str = Field(min_length=1)
    topic_zh_hk: str = ""
    description_en: str = ""
    description_zh: str = ""
    description_zh_hk: str = ""
    default_query: SearchQueryConfig
    default_ipc_presets: List[str] = Field(default_factory=list)
    files: Dict[str, str] = Field(default_factory=dict)

    def get_title(self, lang: str = "en") -> str:
        return _pick_localized_field(
            lang, en=self.title_en, zh=self.title_zh, zh_hk=self.title_zh_hk
        )

    def get_topic(self, lang: str = "en") -> str:
        return _pick_localized_field(
            lang, en=self.topic_en, zh=self.topic_zh, zh_hk=self.topic_zh_hk
        )

    def get_description(self, lang: str = "en") -> str:
        return _pick_localized_field(
            lang,
            en=self.description_en,
            zh=self.description_zh,
            zh_hk=self.description_zh_hk,
        )


class DemoFullTextExample(BaseModel):
    """Curated Tab 2 full-text practical example paired with its deterministic audit report."""

    example_id: str = Field(min_length=1)
    paper_id: Optional[str] = None
    archetype: str = Field(min_length=1)
    label_en: str = Field(min_length=1)
    label_zh: str = Field(min_length=1)
    label_zh_hk: str = ""
    metrics: ExtractedExperimentalMetrics
    audit_report: RealityAuditReport

    def get_label(self, lang: str = "en") -> str:
        return _pick_localized_field(
            lang, en=self.label_en, zh=self.label_zh, zh_hk=self.label_zh_hk
        )


class DemoClaim1Sample(BaseModel):
    """Curated Tab 3 independent Claim 1 text paired with its offline review card."""

    sample_id: str = Field(min_length=1)
    patent_number: str = Field(min_length=1)
    assignee: str = Field(min_length=1)
    title: str = Field(min_length=1)
    claim_text: str = Field(min_length=1)
    review_card: Claim1ReviewCard


class DemoBundle(BaseModel):
    """Complete, validated cross-tab offline Demo Mode bundle for Tabs 1–4."""

    meta: DemoBundleMeta
    literature_entries: List[LiteratureScoutEntry] = Field(default_factory=list)
    shortlisted_entries: List[LiteratureScoutEntry] = Field(default_factory=list)
    fulltext_examples: List[DemoFullTextExample] = Field(default_factory=list)
    reality_audits: List[RealityAuditReport] = Field(default_factory=list)
    patent_records: List[PatentRecord] = Field(default_factory=list)
    patent_summary: PatentLandscapeSummary
    claim1_samples: List[DemoClaim1Sample] = Field(default_factory=list)
    scenario_matches: List[ScenarioMatchScore] = Field(default_factory=list)
    validation_roadmap: ValidationRoadmap
    brief_payload: ScoutingBriefPayload


# =============================================================================
# Path Resolution & Metadata Helpers
# =============================================================================


def resolve_demo_bundle_id(bundle_or_track: Union[str, TechTrack]) -> str:
    """Resolve a bundle ID, alias, or TechTrack into `'demo_qse'` or `'demo_ssb'`."""
    if isinstance(bundle_or_track, TechTrack):
        if bundle_or_track == TechTrack.QSE_LMB:
            return DEMO_QSE_ID
        if bundle_or_track == TechTrack.SSB:
            return DEMO_SSB_ID
        raise ValueError(
            f"No built-in offline demo bundle for track {bundle_or_track.value!r}; "
            f"available bundles: {AVAILABLE_DEMO_BUNDLES}."
        )
    key = str(bundle_or_track or "").strip().lower().replace("-", "_").replace(" ", "_")
    resolved = _BUNDLE_ALIASES.get(key)
    if resolved is None:
        raise ValueError(
            f"Unknown demo bundle {bundle_or_track!r}; expected one of {AVAILABLE_DEMO_BUNDLES}."
        )
    return resolved


def get_demo_bundle_dir(
    bundle_id: Union[str, TechTrack],
    *,
    samples_root: Optional[Path] = None,
) -> Path:
    """Return the filesystem directory for the requested demo bundle."""
    resolved_id = resolve_demo_bundle_id(bundle_id)
    root = Path(samples_root) if samples_root is not None else SAMPLES_DIR
    bundle_dir = root / resolved_id
    if not bundle_dir.is_dir():
        raise FileNotFoundError(f"Demo bundle directory not found: {bundle_dir}")
    return bundle_dir


def _read_json_file(path: Path) -> Any:
    if not path.is_file():
        raise FileNotFoundError(f"Expected demo bundle file not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def load_demo_meta(
    bundle_id: Union[str, TechTrack],
    *,
    samples_root: Optional[Path] = None,
) -> DemoBundleMeta:
    """Load and validate `bundle_meta.json` for a demo bundle."""
    bundle_dir = get_demo_bundle_dir(bundle_id, samples_root=samples_root)
    raw = _read_json_file(bundle_dir / "bundle_meta.json")
    return DemoBundleMeta.model_validate(raw)


def list_demo_bundles(*, samples_root: Optional[Path] = None) -> List[DemoBundleMeta]:
    """Return metadata for all built-in offline demo tracks (Primary QSE first, SSB second)."""
    return [load_demo_meta(bid, samples_root=samples_root) for bid in AVAILABLE_DEMO_BUNDLES]


# =============================================================================
# Granular Tab Loaders (Standalone-Capable)
# =============================================================================


def load_demo_literature(
    bundle_id: Union[str, TechTrack],
    *,
    samples_root: Optional[Path] = None,
) -> List[LiteratureScoutEntry]:
    """Load curated Tab 1 literature abstracts, lab/PI metadata, and Tier 1 triage records."""
    meta = load_demo_meta(bundle_id, samples_root=samples_root)
    bundle_dir = get_demo_bundle_dir(meta.bundle_id, samples_root=samples_root)
    rel_name = meta.files.get("literature", "literature.json")
    raw_items = _read_json_file(bundle_dir / rel_name)
    if not isinstance(raw_items, list):
        raise ValueError(f"Expected JSON list in {bundle_dir / rel_name}")
    return [LiteratureScoutEntry.model_validate(item) for item in raw_items]


def load_demo_fulltext_examples(
    bundle_id: Union[str, TechTrack],
    *,
    benchmark_profile: Optional[BenchmarkThresholdProfile] = None,
    samples_root: Optional[Path] = None,
) -> List[DemoFullTextExample]:
    """
    Load curated Tab 2 full-text practical examples and run deterministic `audit_manuscript`
    against the track's default (or user-edited) `BenchmarkThresholdProfile`.
    """
    meta = load_demo_meta(bundle_id, samples_root=samples_root)
    bundle_dir = get_demo_bundle_dir(meta.bundle_id, samples_root=samples_root)
    rel_name = meta.files.get("fulltext_examples", "fulltext_examples.json")
    raw_items = _read_json_file(bundle_dir / rel_name)
    if not isinstance(raw_items, list):
        raise ValueError(f"Expected JSON list in {bundle_dir / rel_name}")

    active_profile = (
        benchmark_profile.model_copy(update={"track": meta.track})
        if benchmark_profile is not None
        else get_benchmark_profile(meta.track)
    )

    examples: List[DemoFullTextExample] = []
    for item in raw_items:
        metrics = ExtractedExperimentalMetrics.model_validate(item["metrics"])
        report = audit_manuscript(metrics, track=meta.track, profile=active_profile)
        examples.append(
            DemoFullTextExample(
                example_id=item["example_id"],
                paper_id=item.get("paper_id") or metrics.paper_id,
                archetype=item["archetype"],
                label_en=item["label_en"],
                label_zh=item["label_zh"],
                label_zh_hk=item.get("label_zh_hk", ""),
                metrics=metrics,
                audit_report=report,
            )
        )
    return examples


def load_demo_patent_csv_path(
    bundle_id: Union[str, TechTrack],
    *,
    source_format: str = "lens",
    samples_root: Optional[Path] = None,
) -> Path:
    """Return the path to the bundled real Lens.org patent CSV for a demo bundle."""
    meta = load_demo_meta(bundle_id, samples_root=samples_root)
    bundle_dir = get_demo_bundle_dir(meta.bundle_id, samples_root=samples_root)
    fmt = (source_format or "lens").strip().lower()
    if fmt == "lens":
        rel_name = meta.files.get("patents_lens_csv", "patents_lens.csv")
    else:
        raise ValueError(
            f"Unsupported demo patent source_format={source_format!r}; "
            "offline demo bundles ship real Lens.org CSVs ('lens')."
        )
    path = bundle_dir / rel_name
    if not path.is_file():
        raise FileNotFoundError(f"Demo patent CSV not found: {path}")
    return path


def load_demo_patents(
    bundle_id: Union[str, TechTrack],
    *,
    source_format: str = "lens",
    filter_by_presets: bool = False,
    samples_root: Optional[Path] = None,
) -> List[PatentRecord]:
    """Parse bundled Lens.org or Google Patents CSV into normalized `PatentRecord` objects."""
    meta = load_demo_meta(bundle_id, samples_root=samples_root)
    csv_path = load_demo_patent_csv_path(
        meta.bundle_id,
        source_format=source_format,
        samples_root=samples_root,
    )
    presets = meta.default_ipc_presets if filter_by_presets else None
    return parse_patents(csv_path, source_format="auto", preset_codes=presets)


def load_demo_claim1_samples(
    bundle_id: Union[str, TechTrack],
    *,
    samples_root: Optional[Path] = None,
) -> List[DemoClaim1Sample]:
    """Load curated Claim 1 samples and generate offline `Claim1ReviewCard` breakdowns."""
    meta = load_demo_meta(bundle_id, samples_root=samples_root)
    bundle_dir = get_demo_bundle_dir(meta.bundle_id, samples_root=samples_root)
    rel_name = meta.files.get("claim1_samples", "claim1_samples.json")
    raw_items = _read_json_file(bundle_dir / rel_name)
    if not isinstance(raw_items, list):
        raise ValueError(f"Expected JSON list in {bundle_dir / rel_name}")

    samples: List[DemoClaim1Sample] = []
    for item in raw_items:
        card = analyze_claim1_heuristic(
            item["claim_text"],
            patent_number=item.get("patent_number"),
            assignee=item.get("assignee"),
        )
        samples.append(
            DemoClaim1Sample(
                sample_id=item["sample_id"],
                patent_number=item["patent_number"],
                assignee=item["assignee"],
                title=item["title"],
                claim_text=item["claim_text"],
                review_card=card,
            )
        )
    return samples


def load_demo_patent_landscape(
    bundle_id: Union[str, TechTrack],
    *,
    source_format: str = "lens",
    papers: Optional[Sequence[LiteratureScoutEntry]] = None,
    filter_by_presets: bool = False,
    include_claim_reviews: bool = True,
    samples_root: Optional[Path] = None,
) -> PatentLandscapeSummary:
    """
    Run the full offline Tab 3 patent intelligence pipeline on a demo bundle
    (Simple Family deduplication, rapidfuzz assignee normalization, white-space matrix,
    Tab 1 PI/institution crossover matching, and Claim 1 review cards).
    """
    meta = load_demo_meta(bundle_id, samples_root=samples_root)
    records = load_demo_patents(
        meta.bundle_id,
        source_format=source_format,
        filter_by_presets=filter_by_presets,
        samples_root=samples_root,
    )
    paper_list = (
        list(papers)
        if papers is not None
        else load_demo_literature(meta.bundle_id, samples_root=samples_root)
    )
    claim_cards = (
        [s.review_card for s in load_demo_claim1_samples(meta.bundle_id, samples_root=samples_root)]
        if include_claim_reviews
        else []
    )
    return analyze_patent_landscape(
        records,
        papers=paper_list,
        ipc_presets=meta.default_ipc_presets if filter_by_presets else None,
        claim_reviews=claim_cards,
    )


# =============================================================================
# All-in-One Cross-Tab Demo Bundle Loader
# =============================================================================


def load_demo_bundle(
    bundle_id: Union[str, TechTrack] = DEMO_QSE_ID,
    *,
    lang: str = "en",
    benchmark_profile: Optional[BenchmarkThresholdProfile] = None,
    patent_source: str = "lens",
    samples_root: Optional[Path] = None,
) -> DemoBundle:
    """
    Load a complete, self-consistent offline Demo Mode bundle spanning Tabs 1–4.

    Requires zero network access and zero API keys.
    """
    meta = load_demo_meta(bundle_id, samples_root=samples_root)
    literature = load_demo_literature(meta.bundle_id, samples_root=samples_root)
    shortlisted = [entry for entry in literature if entry.shortlisted or entry.paper.shortlisted]
    if not shortlisted:
        shortlisted = literature[:4]

    fulltext_examples = load_demo_fulltext_examples(
        meta.bundle_id,
        benchmark_profile=benchmark_profile,
        samples_root=samples_root,
    )
    audits = [ex.audit_report for ex in fulltext_examples]

    patent_records = load_demo_patents(
        meta.bundle_id,
        source_format=patent_source,
        filter_by_presets=False,
        samples_root=samples_root,
    )
    claim1_samples = load_demo_claim1_samples(meta.bundle_id, samples_root=samples_root)
    patent_summary = analyze_patent_landscape(
        patent_records,
        papers=literature,
        claim_reviews=[s.review_card for s in claim1_samples],
    )

    brief_payload = build_scouting_brief_payload(
        technology_topic=meta.get_topic(lang),
        track=meta.track,
        brief_title=get_text("demo_brief_title", lang, title=meta.get_title(lang)),
        shortlisted_papers=shortlisted,
        reality_audits=audits,
        patent_summary=patent_summary,
        language=lang,
        metadata={
            "demo_bundle_id": meta.bundle_id,
            "patent_source": patent_source,
            "offline_demo": True,
        },
    )

    return DemoBundle(
        meta=meta,
        literature_entries=literature,
        shortlisted_entries=shortlisted,
        fulltext_examples=fulltext_examples,
        reality_audits=audits,
        patent_records=patent_records,
        patent_summary=patent_summary,
        claim1_samples=claim1_samples,
        scenario_matches=brief_payload.scenario_matches,
        validation_roadmap=brief_payload.validation_roadmap,
        brief_payload=brief_payload,
    )
