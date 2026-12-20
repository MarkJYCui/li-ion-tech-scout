"""
TDD unit tests for scouting/domain_config.py and Tier 1 abstract extraction
in scouting/extractor.py (Tab 1 Backend).

Covers:
- Domain configuration defaults, modern Gemini model names, IPC/CPC presets,
  and literature-cited QSE/SSB/Li-ion benchmark profiles
- Compact Tier 1 JSON schema and prompt generation (omitting unmentioned fields
  instead of spamming "Not Reported")
- LLM JSON cleaning, strict batch count/ID validation, and compact serialization
- Configurable batch sizes (5 / 10 / 15, default 10) with automatic split-to-5
  retry on JSON/count mismatch and offline heuristic fallback
- Offline heuristic extraction for QSE, SSB, and sparse abstracts
- Proactive RPM pacing (~4.5s) via injectable clock/sleeper
- Transient 429/503 exponential backoff vs. graceful hard-RPD quota stop
- Empty abstract pre-filtering (0 LLM cost), optional max LLM request budget,
  chunked auto-sweep execution, and stop_check handling
- JSON checkpoint save/load (file, string, bytes) and resume deduplication
- Gemini google-genai SDK adapter compatibility (Interactions API + fallback)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest

from models import (
    LiteratureScoutEntry,
    PaperRecord,
    SearchQueryConfig,
    SweepCheckpoint,
    SweepStatus,
    TechTrack,
    Tier1AbstractExtraction,
)
from scouting.domain_config import (
    ALLOWED_BATCH_SIZES,
    BENCHMARK_CITATIONS,
    DEFAULT_BATCH_SIZE,
    DEFAULT_MIN_REQUEST_INTERVAL_SEC,
    DEFAULT_TIER1_MODEL,
    DEFAULT_TRANSIENT_MAX_RETRIES,
    FALLBACK_TIER1_MODEL,
    IPC_CPC_PRESETS,
    SPLIT_RETRY_BATCH_SIZE,
    SUPPORTED_TIER1_MODELS,
    TIER1_BATCH_RESPONSE_SCHEMA,
    TRACK_APPLICABLE_METRICS,
    build_tier1_batch_prompt,
    build_tier1_generation_config,
    build_tier2_extraction_prompt,
    get_default_benchmark_profile,
    normalize_batch_size,
)
from scouting.extractor import (
    BatchParseError,
    HardQuotaError,
    RequestPacer,
    ServiceOutageError,
    Tier1AbstractExtractor,
    clean_llm_json_output,
    extract_tier1_heuristic,
    get_pending_papers,
    init_sweep_checkpoint,
    is_hard_quota_error,
    is_transient_rate_error,
    load_checkpoint_json,
    parse_tier1_batch_response,
    parse_tier1_batch_response_partial,
    redact_api_keys,
    reset_fallback_papers_for_retry,
    resume_checkpoint,
    save_checkpoint_json,
    score_remaining_with_offline_rules,
    to_compact_extraction_dict,
)


# =============================================================================
# Test Fixtures & Deterministic Helpers
# =============================================================================


class FakeClock:
    """Deterministic monotonic clock + sleeper for testing pacing and backoff."""

    def __init__(self, start: float = 100.0) -> None:
        self.now: float = start
        self.sleeps: List[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        assert seconds >= 0.0
        self.sleeps.append(seconds)
        self.now += seconds

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _make_paper(
    idx: int,
    *,
    title: Optional[str] = None,
    abstract: Optional[str] = None,
    year: int = 2025,
    venue: str = "Nature Energy",
) -> PaperRecord:
    default_title = (
        f"Paper {idx}: In-Situ Gel Polymer Electrolyte for Wide-Temperature NCM811 Li-Metal Pouch Cells"
    )
    default_abs = (
        f"Study {idx} develops an in-situ polymerized gel-polymer quasi-solid electrolyte (QSE) "
        f"suppressing lithium dendrite growth and enabling NCM811 || Li metal pouch cells "
        f"operating at -40 C with 91.5% capacity retention over 400 cycles."
    )
    return PaperRecord(
        paper_id=f"W{1000 + idx}",
        title=title if title is not None else default_title,
        authors=[f"First Author {idx}", f"Prof. PI {idx}"],
        institutions=[f"Institute {idx}"],
        countries=["US"],
        year=year,
        venue=venue,
        doi=f"10.1038/s41560-025-{idx:05d}",
        abstract=abstract if abstract is not None else default_abs,
        citation_count=20 + idx,
    )


def _make_llm_item(
    idx: int,
    paper_id: Optional[str] = None,
    *,
    omit_optional: bool = False,
) -> Dict[str, Any]:
    item: Dict[str, Any] = {
        "paper_index": idx,
        "electrolyte_or_tech_class": "In-situ Gel-Polymer Electrolyte (QSE)",
        "headline_claim": f"Study {idx} retains 91.5% capacity over 400 cycles at -40 C.",
        "relevance_score": 8.6,
    }
    if paper_id is not None:
        item["paper_id"] = paper_id
    if not omit_optional:
        item["cathode_material"] = "NCM811"
        item["anode_material"] = "Li metal"
        item["target_bottleneck"] = "Li dendrite suppression; low-temperature kinetics"
        item["scale_signal"] = "Pouch cell"
    return item


def _make_valid_batch_json(papers: List[PaperRecord], *, wrapper: bool = False) -> str:
    items = [_make_llm_item(i, p.paper_id) for i, p in enumerate(papers)]
    if wrapper:
        return json.dumps({"items": items})
    return json.dumps(items)


# =============================================================================
# 1. Domain Configuration & Compact Tier 1 Schema Tests
# =============================================================================


def test_domain_config_defaults_presets_and_benchmarks() -> None:
    assert DEFAULT_TIER1_MODEL == "gemini-3.5-flash-lite"
    assert FALLBACK_TIER1_MODEL == "gemini-3.1-flash-lite"
    for model in SUPPORTED_TIER1_MODELS:
        assert not model.startswith(("gemini-2.5", "gemini-2.0", "gemini-1.5"))

    assert ALLOWED_BATCH_SIZES == (5, 10, 15)
    assert DEFAULT_BATCH_SIZE == 10
    assert SPLIT_RETRY_BATCH_SIZE == 5
    assert DEFAULT_MIN_REQUEST_INTERVAL_SEC == pytest.approx(4.5)

    # Required IPC/CPC presets from Section 2 Tab 3
    for code in (
        "H01M 10/052",
        "H01M 10/0562",
        "H01M 10/0565",
        "H01M 10/0567",
        "H01M 10/0568",
        "H01M 10/0569",
    ):
        assert code in IPC_CPC_PRESETS

    # Literature-cited benchmark profiles for all 3 tracks
    qse_profile = get_default_benchmark_profile(TechTrack.QSE_LMB)
    ssb_profile = get_default_benchmark_profile(TechTrack.SSB)
    conv_profile = get_default_benchmark_profile(TechTrack.CONVENTIONAL_LI)

    assert qse_profile.track == TechTrack.QSE_LMB
    assert qse_profile.areal_loading_practical_min == pytest.approx(3.0)
    assert qse_profile.np_ratio_practical_max == pytest.approx(2.5)
    assert qse_profile.plasticizer_practical_max_wt_pct == pytest.approx(20.0)
    assert ssb_profile.stack_pressure_practical_max_MPa == pytest.approx(2.0)
    assert ssb_profile.separator_thickness_practical_max_um == pytest.approx(50.0)
    assert conv_profile.ec_ratio_practical_max_g_Ah == pytest.approx(3.0)

    assert "areal_loading" in BENCHMARK_CITATIONS
    assert "stack_pressure" in TRACK_APPLICABLE_METRICS[TechTrack.SSB]
    assert "stack_pressure" not in TRACK_APPLICABLE_METRICS[TechTrack.QSE_LMB]
    assert "liquid_plasticizer" in TRACK_APPLICABLE_METRICS[TechTrack.QSE_LMB]


def test_compact_tier1_prompt_and_schema_omit_unmentioned() -> None:
    papers = [_make_paper(0), _make_paper(1)]
    prompt = build_tier1_batch_prompt(papers, topic="quasi-solid gel polymer electrolyte")

    assert "W1000" in prompt
    assert "W1001" in prompt
    assert "Not Reported" in prompt  # Explicitly instructs NOT to emit "Not Reported"
    assert "omit" in prompt.lower()

    # Schema enforces compact object where optional extraction fields are NOT required
    assert TIER1_BATCH_RESPONSE_SCHEMA["type"] == "object"
    items_schema = TIER1_BATCH_RESPONSE_SCHEMA["properties"]["items"]["items"]
    required_keys = set(items_schema["required"])
    assert "paper_index" in required_keys
    for opt_key in (
        "electrolyte_or_tech_class",
        "cathode_material",
        "anode_material",
        "target_bottleneck",
        "scale_signal",
        "headline_claim",
    ):
        assert opt_key in items_schema["properties"]
        assert opt_key not in required_keys

    # Tier 2 prompt helper is also present and enforces verbatim-quote zero fabrication
    t2_prompt = build_tier2_extraction_prompt(track=TechTrack.SSB)
    assert "verbatim" in t2_prompt.lower()
    assert "stack_pressure" in t2_prompt


def test_normalize_batch_size_accepts_5_10_15_and_rejects_invalid() -> None:
    assert normalize_batch_size(None) == 10
    assert normalize_batch_size(5) == 5
    assert normalize_batch_size(10) == 10
    assert normalize_batch_size(15) == 15
    with pytest.raises(ValueError, match="batch_size"):
        normalize_batch_size(7)
    with pytest.raises(ValueError, match="batch_size"):
        normalize_batch_size(0)


# =============================================================================
# 2. Compact JSON Cleaning, Parsing & Count/ID Validation Tests
# =============================================================================


def test_clean_llm_json_output_strips_markdown_and_noise() -> None:
    fenced = 'Here is the extracted JSON:\n```json\n{"items": [{"paper_index": 0}]}\n```\nDone.'
    cleaned = clean_llm_json_output(fenced)
    assert json.loads(cleaned) == {"items": [{"paper_index": 0}]}

    arr_fenced = '```JSON\n[{"paper_index": 0}]\n```'
    assert json.loads(clean_llm_json_output(arr_fenced)) == [{"paper_index": 0}]


def test_parse_tier1_batch_response_omits_unmentioned_and_strips_not_reported() -> None:
    papers = [_make_paper(0), _make_paper(1)]
    raw_payload = json.dumps(
        {
            "items": [
                {
                    "paper_index": 0,
                    "electrolyte_or_tech_class": "In-situ Gel-Polymer (QSE)",
                    "cathode_material": "Not Reported",
                    "anode_material": "N/A",
                    "scale_signal": "",
                    "headline_claim": "Stable cycling at -40 C.",
                    "relevance_score": "9.2/10",
                },
                {
                    "paper_id": "W1001",
                    "electrolyte_or_tech_class": "Sulfide Argyrodite",
                    "relevance_score": 11.5,  # Should clamp safely to 10.0
                },
            ]
        }
    )

    extracted = parse_tier1_batch_response(raw_payload, papers)
    assert len(extracted) == 2

    e0 = extracted[0]
    assert e0.paper_id == "W1000"
    assert e0.electrolyte_or_tech_class == "In-situ Gel-Polymer (QSE)"
    assert e0.cathode_material is None
    assert e0.anode_material is None
    assert e0.target_bottleneck is None
    assert e0.scale_signal is None
    assert e0.relevance_score == pytest.approx(9.2)
    assert set(e0.reported_fields().keys()) == {"electrolyte_or_tech_class", "headline_claim"}

    compact = to_compact_extraction_dict(e0)
    assert "cathode_material" not in compact
    assert "anode_material" not in compact
    assert "Not Reported" not in json.dumps(compact)

    e1 = extracted[1]
    assert e1.paper_id == "W1001"
    assert e1.relevance_score == pytest.approx(10.0)
    assert e1.reported_fields() == {"electrolyte_or_tech_class": "Sulfide Argyrodite"}


def test_parse_tier1_batch_response_raises_on_malformed_or_count_mismatch() -> None:
    papers = [_make_paper(i) for i in range(3)]

    # Malformed JSON
    with pytest.raises(BatchParseError):
        parse_tier1_batch_response("{bad json", papers)

    # Count mismatch (only 2 of 3 papers returned)
    partial = json.dumps([_make_llm_item(0), _make_llm_item(1)])
    with pytest.raises(BatchParseError, match="mismatch|missing|expected"):
        parse_tier1_batch_response(partial, papers)

    # Duplicate paper index (3 entries, but index 2 missing)
    dup = json.dumps([_make_llm_item(0), _make_llm_item(0), _make_llm_item(1)])
    with pytest.raises(BatchParseError):
        parse_tier1_batch_response(dup, papers)


# =============================================================================
# 3. Configurable Batch Size & Automatic Split-to-5 Retry Tests
# =============================================================================


@pytest.mark.parametrize(
    ("batch_size", "expected_sizes"),
    [
        (5, [5, 5, 5]),
        (10, [10, 5]),
        (15, [15]),
    ],
)
def test_configurable_batch_sizes_5_10_15(batch_size: int, expected_sizes: List[int]) -> None:
    papers = [_make_paper(i) for i in range(15)]
    clock = FakeClock()
    seen_batch_sizes: List[int] = []

    def fake_llm(batch: List[PaperRecord], prompt: str) -> str:
        seen_batch_sizes.append(len(batch))
        return _make_valid_batch_json(batch, wrapper=True)

    extractor = Tier1AbstractExtractor(
        batch_size=batch_size,
        min_request_interval_sec=4.5,
        llm_caller=fake_llm,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    res = extractor.extract_papers(papers, topic="gel polymer electrolyte")

    assert seen_batch_sizes == expected_sizes
    assert len(res.extractions) == 15
    assert res.llm_requests_used == len(expected_sizes)
    assert all(e.extraction_method == "gemini" for e in res.extractions.values())


def test_auto_split_to_5_retry_on_malformed_json_for_batch_10() -> None:
    papers = [_make_paper(i) for i in range(10)]
    clock = FakeClock()
    call_sizes: List[int] = []

    def fake_llm(batch: List[PaperRecord], prompt: str) -> str:
        call_sizes.append(len(batch))
        if len(batch) == 10:
            return '{"items": [truncated malformed json'
        return _make_valid_batch_json(batch, wrapper=True)

    extractor = Tier1AbstractExtractor(
        batch_size=10,
        llm_caller=fake_llm,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    res = extractor.extract_papers(papers, topic="QSE")

    assert call_sizes == [10, 5, 5]
    assert len(res.extractions) == 10
    assert res.llm_requests_used == 3
    assert res.split_retry_count == 1
    assert res.heuristic_fallback_count == 0
    assert all(e.extraction_method == "gemini" for e in res.extractions.values())


def test_partial_batch_rescue_on_count_mismatch_for_batch_15() -> None:
    papers = [_make_paper(i) for i in range(15)]
    clock = FakeClock()
    call_sizes: List[int] = []

    def fake_llm(batch: List[PaperRecord], prompt: str) -> str:
        call_sizes.append(len(batch))
        if len(batch) == 15:
            # Drop 3 papers -> keeps 12 valid Gemini items and retries ONLY the 3 missing papers
            return _make_valid_batch_json(batch[:12], wrapper=False)
        return _make_valid_batch_json(batch, wrapper=True)

    extractor = Tier1AbstractExtractor(
        batch_size=15,
        llm_caller=fake_llm,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    res = extractor.extract_papers(papers)

    assert call_sizes == [15, 3]
    assert len(res.extractions) == 15
    assert res.llm_requests_used == 2
    assert res.split_retry_count == 1
    assert res.heuristic_fallback_count == 0
    assert all(e.extraction_method == "gemini" for e in res.extractions.values())


def test_split_to_5_and_single_paper_retry_ladder_recovers_all_healthy_papers() -> None:
    papers = [_make_paper(i) for i in range(10)]
    clock = FakeClock()
    call_sizes: List[int] = []

    def fake_llm(batch: List[PaperRecord], prompt: str) -> str:
        call_sizes.append(len(batch))
        if len(batch) == 10:
            return "not-json"
        # First 5-paper sub-batch succeeds; second 5-paper sub-batch always fails on W1008 even alone
        if any(p.paper_id == "W1008" for p in batch):
            return "not-json"
        return _make_valid_batch_json(batch, wrapper=True)

    extractor = Tier1AbstractExtractor(
        batch_size=10,
        llm_caller=fake_llm,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    res = extractor.extract_papers(papers, topic="gel polymer")

    assert len(res.extractions) == 10
    assert res.split_retry_count >= 2
    # ONLY the 1 stubborn paper (W1008) falls back; all other 9 papers stay scored by Gemini
    assert res.heuristic_fallback_count == 1
    assert len(res.fallback_reasons) == 1
    assert "invalid json" in res.fallback_reasons[0].lower()

    for i in range(10):
        pid = f"W{1000 + i}"
        ext = res.extractions[pid]
        if pid == "W1008":
            assert ext.extraction_method == "heuristic_fallback"
            assert ext.fallback_reason is not None
            assert ext.electrolyte_or_tech_class is not None
        else:
            assert ext.extraction_method == "gemini"
            assert ext.fallback_reason is None


def test_batch_size_5_failure_walks_retry_ladder_down_to_single_paper_without_infinite_loop() -> None:
    papers = [_make_paper(i) for i in range(5)]
    clock = FakeClock()
    call_sizes: List[int] = []

    def fake_llm(batch: List[PaperRecord], prompt: str) -> str:
        call_sizes.append(len(batch))
        return "broken json"

    extractor = Tier1AbstractExtractor(
        batch_size=5,
        llm_caller=fake_llm,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    res = extractor.extract_papers(papers)

    # Retry ladder: 5 -> [2, 2, 1] -> [1, 1] + [1, 1] = 8 bounded calls, zero infinite recursion
    assert call_sizes == [5, 2, 1, 1, 2, 1, 1, 1]
    assert res.split_retry_count == 3
    assert res.heuristic_fallback_count == 5
    assert all(e.extraction_method == "heuristic_fallback" for e in res.extractions.values())
    assert all(e.fallback_reason for e in res.extractions.values())


# =============================================================================
# 4. Offline Heuristic Extraction Tests
# =============================================================================


def test_offline_heuristic_extraction_qse_ssb_and_sparse_omits_unmentioned() -> None:
    qse_paper = PaperRecord(
        paper_id="W_QSE",
        title="In-Situ Gel Polymer Electrolyte for Sub-Zero High-Voltage Lithium Metal Pouch Cells",
        abstract=(
            "Here we report an in-situ polymerized fluorinated gel-polymer electrolyte enabling "
            "NCM811 || Li metal Ah-level pouch cells operating at -40 C with 92% capacity retention "
            "after 300 cycles by suppressing lithium dendrite growth and improving thermal safety."
        ),
    )
    ssb_paper = PaperRecord(
        paper_id="W_SSB",
        title="Low-Pressure Argyrodite Li6PS5Cl Sulfide All-Solid-State Battery",
        abstract=(
            "An engineered Li6PS5Cl sulfide solid electrolyte paired with a Li-In alloy anode "
            "and NCM622 cathode achieves 4.5 mS/cm ionic conductivity under 1.5 MPa stack pressure "
            "in coin full cells."
        ),
    )
    sparse_paper = PaperRecord(
        paper_id="W_SPARSE",
        title="Electrochemical Impedance Modeling of Porous Electrodes",
        abstract=(
            "We derive a general transmission-line impedance model describing porous electrode "
            "tortuosity across arbitrary frequencies without specifying electrode chemistries."
        ),
    )

    e_qse = extract_tier1_heuristic(qse_paper, topic="gel polymer electrolyte")
    assert e_qse.extraction_method == "heuristic"
    assert "gel" in (e_qse.electrolyte_or_tech_class or "").lower() or "qse" in (e_qse.electrolyte_or_tech_class or "").lower()
    assert e_qse.cathode_material == "NCM811"
    assert "li" in (e_qse.anode_material or "").lower()
    assert e_qse.target_bottleneck is not None
    assert "pouch" in (e_qse.scale_signal or "").lower()
    assert e_qse.headline_claim is not None
    assert e_qse.relevance_score >= 6.0

    e_ssb = extract_tier1_heuristic(ssb_paper, topic="sulfide solid-state battery")
    assert "sulfide" in (e_ssb.electrolyte_or_tech_class or "").lower()
    assert e_ssb.cathode_material == "NCM622"
    assert "li-in" in (e_ssb.anode_material or "").lower()
    assert "pressure" in (e_ssb.target_bottleneck or "").lower()

    e_sparse = extract_tier1_heuristic(sparse_paper, topic="gel polymer electrolyte")
    assert e_sparse.cathode_material is None
    assert e_sparse.anode_material is None
    assert e_sparse.scale_signal is None
    assert "Not Reported" not in json.dumps(to_compact_extraction_dict(e_sparse))


def test_extractor_without_api_key_runs_offline_heuristic_at_zero_llm_cost() -> None:
    papers = [_make_paper(i) for i in range(6)]
    extractor = Tier1AbstractExtractor(api_key=None, batch_size=10)
    res = extractor.extract_papers(papers, topic="gel polymer")

    assert len(res.extractions) == 6
    assert res.llm_requests_used == 0
    assert res.status == SweepStatus.COMPLETED
    assert all(e.extraction_method == "heuristic" for e in res.extractions.values())


# =============================================================================
# 5. Proactive RPM Pacing (~4.5s) Tests
# =============================================================================


def test_proactive_rpm_pacing_sleeps_only_remaining_interval() -> None:
    clock = FakeClock(start=10.0)
    pacer = RequestPacer(min_interval_sec=4.5, clock=clock.time, sleeper=clock.sleep)

    # 1st request -> immediate (0 sleep)
    assert pacer.wait() == pytest.approx(0.0)
    assert clock.sleeps == []

    # Advance 1.0s -> 2nd request must sleep 3.5s
    clock.advance(1.0)
    waited = pacer.wait()
    assert waited == pytest.approx(3.5)
    assert clock.sleeps == [pytest.approx(3.5)]

    # Advance 5.0s (> 4.5s) -> 3rd request sleeps 0.0s
    clock.advance(5.0)
    assert pacer.wait() == pytest.approx(0.0)
    assert len(clock.sleeps) == 1


def test_extractor_enforces_rpm_pacing_across_batches() -> None:
    papers = [_make_paper(i) for i in range(15)]
    clock = FakeClock(start=0.0)

    def fake_llm(batch: List[PaperRecord], prompt: str) -> str:
        # Simulate fast 0.5s LLM response
        clock.advance(0.5)
        return _make_valid_batch_json(batch, wrapper=True)

    extractor = Tier1AbstractExtractor(
        batch_size=5,
        min_request_interval_sec=4.5,
        llm_caller=fake_llm,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    res = extractor.extract_papers(papers)

    assert res.llm_requests_used == 3
    # Batch 1: no sleep; Batch 2: 4.5 - 0.5 = 4.0s; Batch 3: 4.5 - 0.5 = 4.0s
    assert clock.sleeps == [pytest.approx(4.0), pytest.approx(4.0)]


# =============================================================================
# 6. Transient 429/503 Backoff vs. Hard RPD Quota Stop Tests
# =============================================================================


def test_error_classification_transient_vs_hard_rpd() -> None:
    assert is_transient_rate_error(RuntimeError("503 Service Unavailable: high demand"))
    assert is_transient_rate_error(RuntimeError("429 Too Many Requests: RPM limit exceeded"))
    assert is_transient_rate_error(TimeoutError("Request timed out"))
    assert not is_hard_quota_error(RuntimeError("503 Service Unavailable"))
    assert not is_hard_quota_error(RuntimeError("429 Too Many Requests: requests per minute"))

    rpd_err_1 = RuntimeError(
        "429 RESOURCE_EXHAUSTED: Quota exceeded for quota metric "
        "'GenerateRequestsPerDayPerProjectPerModel-FreeTier'"
    )
    rpd_err_2 = RuntimeError("Daily quota limit (RPD) reached for free tier.")
    assert is_hard_quota_error(rpd_err_1)
    assert is_hard_quota_error(rpd_err_2)
    assert is_hard_quota_error(HardQuotaError("daily limit"))


def test_transient_503_and_429_rpm_retry_with_backoff_and_succeed() -> None:
    papers = [_make_paper(i) for i in range(5)]
    clock = FakeClock()
    attempts = 0

    def flaky_llm(batch: List[PaperRecord], prompt: str) -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("503 UNAVAILABLE: The model is overloaded. Please try again.")
        if attempts == 2:
            raise RuntimeError("429 Too Many Requests: Requests per minute (RPM) spike.")
        return _make_valid_batch_json(batch, wrapper=True)

    extractor = Tier1AbstractExtractor(
        batch_size=5,
        min_request_interval_sec=4.5,
        max_transient_retries=2,
        transient_backoff_base_sec=2.0,
        llm_caller=flaky_llm,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    res = extractor.extract_papers(papers)

    assert attempts == 3
    assert res.status == SweepStatus.COMPLETED
    assert len(res.extractions) == 5
    assert all(e.extraction_method == "gemini" for e in res.extractions.values())
    # Backoff sleeps occurred (2.0s then 4.0s, plus pacing >= 4.5s)
    assert any(s >= 2.0 for s in clock.sleeps)
    assert any(s >= 4.0 for s in clock.sleeps)


def test_hard_rpd_quota_triggers_immediate_quota_paused_preserving_progress() -> None:
    papers = [_make_paper(i) for i in range(10)]
    clock = FakeClock()
    calls = 0

    def rpd_llm(batch: List[PaperRecord], prompt: str) -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            return _make_valid_batch_json(batch, wrapper=True)
        raise RuntimeError(
            "429 RESOURCE_EXHAUSTED: Quota exceeded for metric "
            "GenerateRequestsPerDayPerProjectPerModel-FreeTier (per day limit)"
        )

    extractor = Tier1AbstractExtractor(
        batch_size=5,
        max_transient_retries=3,
        llm_caller=rpd_llm,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    query = SearchQueryConfig(keywords="gel polymer", batch_size=5)
    checkpoint = init_sweep_checkpoint(query, papers)
    checkpoint = extractor.run_sweep_chunk(checkpoint, max_batches=5)

    # Stopped immediately on hard RPD without retrying 3 extra times
    assert calls == 2
    assert checkpoint.status == SweepStatus.QUOTA_PAUSED
    assert checkpoint.last_error is not None
    assert "day" in checkpoint.last_error.lower() or "quota" in checkpoint.last_error.lower()
    assert len(checkpoint.processed_paper_ids) == 5
    # First 5 have Gemini extractions; remaining 5 stay untouched (None) ready for resume
    extracted_entries = [e for e in checkpoint.entries if e.extraction is not None]
    pending = get_pending_papers(checkpoint)
    assert len(extracted_entries) == 5
    assert len(pending) == 5
    assert [p.paper_id for p in pending] == [f"W{1000 + i}" for i in range(5, 10)]


def test_persistent_429_exhausting_retries_transitions_to_quota_paused() -> None:
    papers = [_make_paper(i) for i in range(10)]
    clock = FakeClock()
    calls = 0

    def always_429_second_batch(batch: List[PaperRecord], prompt: str) -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            return _make_valid_batch_json(batch, wrapper=True)
        raise RuntimeError("429 RESOURCE_EXHAUSTED: quota limit reached")

    extractor = Tier1AbstractExtractor(
        batch_size=5,
        max_transient_retries=2,
        transient_backoff_base_sec=1.0,
        llm_caller=always_429_second_batch,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    query = SearchQueryConfig(keywords="solid electrolyte", batch_size=5)
    checkpoint = init_sweep_checkpoint(query, papers)
    checkpoint = extractor.run_sweep_chunk(checkpoint, max_batches=5)

    # 1 success + (1 initial + 2 retries) on batch 2 = 4 calls
    assert calls == 4
    assert checkpoint.status == SweepStatus.QUOTA_PAUSED
    assert len(checkpoint.processed_paper_ids) == 5
    assert len(get_pending_papers(checkpoint)) == 5


# =============================================================================
# 7. Empty Abstract Pre-Filtering, Budget & Chunked Sweep Tests
# =============================================================================


def test_empty_abstracts_skipped_at_zero_llm_cost_while_kept_in_entries() -> None:
    papers = [_make_paper(i) for i in range(6)]
    papers.extend(
        [
            PaperRecord(paper_id="W_NO_ABS_1", title="No Abstract Paper 1", abstract=None),
            PaperRecord(paper_id="W_NO_ABS_2", title="No Abstract Paper 2", abstract="   "),
            PaperRecord(paper_id="W_SHORT_ABS", title="Short Stub", abstract="Too short."),
        ]
    )
    sent_ids: List[str] = []

    def fake_llm(batch: List[PaperRecord], prompt: str) -> str:
        sent_ids.extend(p.paper_id for p in batch)
        return _make_valid_batch_json(batch, wrapper=True)

    clock = FakeClock()
    extractor = Tier1AbstractExtractor(
        batch_size=10,
        llm_caller=fake_llm,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    query = SearchQueryConfig(keywords="sulfide electrolyte", batch_size=10)
    checkpoint = init_sweep_checkpoint(query, papers)

    assert checkpoint.total_fetched == 9
    assert checkpoint.total_with_abstract == 6

    checkpoint = extractor.run_sweep_chunk(checkpoint, max_batches=5)
    assert checkpoint.status == SweepStatus.COMPLETED
    assert len(checkpoint.entries) == 9  # All 9 retained for Lab/PI Radar
    assert len(sent_ids) == 6  # Only 6 sent to Gemini
    assert checkpoint.llm_requests_used == 1
    assert "W_NO_ABS_1" not in sent_ids
    assert "W_SHORT_ABS" not in sent_ids


def test_max_llm_request_budget_enforced_cleanly() -> None:
    papers = [_make_paper(i) for i in range(25)]
    clock = FakeClock()
    calls = 0

    def fake_llm(batch: List[PaperRecord], prompt: str) -> str:
        nonlocal calls
        calls += 1
        return _make_valid_batch_json(batch, wrapper=True)

    extractor = Tier1AbstractExtractor(
        batch_size=5,
        llm_caller=fake_llm,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    query = SearchQueryConfig(keywords="gel polymer", batch_size=5, max_llm_requests=2)
    checkpoint = init_sweep_checkpoint(query, papers)
    checkpoint = extractor.run_sweep_chunk(checkpoint, max_batches=5)

    assert calls == 2
    assert checkpoint.llm_requests_used == 2
    assert checkpoint.status == SweepStatus.PAUSED
    assert len(checkpoint.processed_paper_ids) == 10
    assert len(get_pending_papers(checkpoint)) == 15


def test_chunked_auto_sweep_max_batches_and_stop_check() -> None:
    papers = [_make_paper(i) for i in range(25)]
    clock = FakeClock()

    def fake_llm(batch: List[PaperRecord], prompt: str) -> str:
        return _make_valid_batch_json(batch, wrapper=True)

    extractor = Tier1AbstractExtractor(
        batch_size=5,
        llm_caller=fake_llm,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    query = SearchQueryConfig(keywords="halide SSB", batch_size=5)
    checkpoint = init_sweep_checkpoint(query, papers)

    # Chunk 1: 2 batches (10 papers) -> RUNNING
    checkpoint = extractor.run_sweep_chunk(checkpoint, max_batches=2)
    assert checkpoint.status == SweepStatus.RUNNING
    assert len(checkpoint.processed_paper_ids) == 10

    # Chunk 2: stop_check fires after 1 batch -> STOPPED
    batches_seen = 0

    def stop_after_one() -> bool:
        return batches_seen >= 1

    def progress_cb(done_count: int, total_count: int, ckpt: SweepCheckpoint) -> None:
        nonlocal batches_seen
        batches_seen += 1

    checkpoint = extractor.run_sweep_chunk(
        checkpoint,
        max_batches=5,
        stop_check=stop_after_one,
        progress_callback=progress_cb,
    )
    assert checkpoint.status == SweepStatus.STOPPED
    assert len(checkpoint.processed_paper_ids) == 15

    # Resume and finish remaining 10 papers -> COMPLETED
    checkpoint = resume_checkpoint(checkpoint)
    assert checkpoint.status == SweepStatus.RUNNING
    checkpoint = extractor.run_sweep_chunk(checkpoint, max_batches=5)
    assert checkpoint.status == SweepStatus.COMPLETED
    assert len(checkpoint.processed_paper_ids) == 25


# =============================================================================
# 8. JSON Checkpoint Save / Load & Resume Tests
# =============================================================================


def test_checkpoint_save_load_roundtrip_and_invalid_json(tmp_path: Path) -> None:
    papers = [_make_paper(i) for i in range(10)]
    query = SearchQueryConfig(
        keywords="in-situ gel polymer electrolyte",
        journal_filter=["Nature Energy", "Joule"],
        year_from=2022,
        year_to=2026,
        batch_size=5,
        max_llm_requests=20,
    )
    ckpt = init_sweep_checkpoint(query, papers, next_cursor="cursor_page_2")
    ckpt.entries[0].extraction = Tier1AbstractExtraction(
        paper_id=papers[0].paper_id,
        electrolyte_or_tech_class="In-situ Gel-Polymer (QSE)",
        cathode_material="NCM811",
        relevance_score=9.1,
    )
    ckpt.entries[0].shortlisted = True
    ckpt.processed_paper_ids.append(papers[0].paper_id)
    ckpt.llm_requests_used = 1
    ckpt.status = SweepStatus.QUOTA_PAUSED
    ckpt.last_error = "Daily RPD quota reached"

    ckpt_file = tmp_path / "sweep_checkpoint.json"
    json_str = save_checkpoint_json(ckpt, path=ckpt_file)

    assert ckpt_file.exists()
    loaded_from_file = load_checkpoint_json(ckpt_file)
    loaded_from_str = load_checkpoint_json(json_str)
    loaded_from_bytes = load_checkpoint_json(json_str.encode("utf-8"))

    for loaded in (loaded_from_file, loaded_from_str, loaded_from_bytes):
        assert loaded.query.keywords == "in-situ gel polymer electrolyte"
        assert loaded.query.journal_filter == ["Nature Energy", "Joule"]
        assert loaded.next_cursor == "cursor_page_2"
        assert loaded.status == SweepStatus.QUOTA_PAUSED
        assert loaded.llm_requests_used == 1
        assert loaded.processed_paper_ids == [papers[0].paper_id]
        assert loaded.entries[0].shortlisted is True
        assert loaded.entries[0].extraction is not None
        assert loaded.entries[0].extraction.cathode_material == "NCM811"
        assert loaded.entries[0].extraction.anode_material is None
        assert loaded.updated_at is not None

    with pytest.raises(ValueError, match="checkpoint"):
        load_checkpoint_json("{not valid json")


def test_resume_checkpoint_deduplicates_new_papers_and_finishes_remaining() -> None:
    initial_papers = [_make_paper(i) for i in range(10)]
    clock = FakeClock()

    def fake_llm(batch: List[PaperRecord], prompt: str) -> str:
        return _make_valid_batch_json(batch, wrapper=True)

    extractor = Tier1AbstractExtractor(
        batch_size=5,
        llm_caller=fake_llm,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    query = SearchQueryConfig(keywords="gel polymer", batch_size=5)
    ckpt = init_sweep_checkpoint(query, initial_papers)
    # Process first 5 only
    ckpt = extractor.run_sweep_chunk(ckpt, max_batches=1)
    ckpt.status = SweepStatus.QUOTA_PAUSED

    # Simulate saving, reloading, and merging 3 newly fetched papers (1 duplicate W1002 + 2 new)
    serialized = save_checkpoint_json(ckpt)
    reloaded = load_checkpoint_json(serialized)

    new_batch = [_make_paper(2), _make_paper(10), _make_paper(11)]
    resumed = resume_checkpoint(reloaded, new_papers=new_batch, next_cursor=None)

    assert resumed.status == SweepStatus.RUNNING
    assert resumed.total_fetched == 12
    assert len(resumed.entries) == 12
    assert len(get_pending_papers(resumed)) == 7  # W1005..W1009 + W1010..W1011

    sent_ids: List[str] = []

    def tracking_llm(batch: List[PaperRecord], prompt: str) -> str:
        sent_ids.extend(p.paper_id for p in batch)
        return _make_valid_batch_json(batch, wrapper=True)

    extractor_resumed = Tier1AbstractExtractor(
        batch_size=5,
        llm_caller=tracking_llm,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    final_ckpt = extractor_resumed.run_sweep_chunk(resumed, max_batches=5)

    assert final_ckpt.status == SweepStatus.COMPLETED
    assert len(sent_ids) == 7
    assert "W1000" not in sent_ids
    assert "W1002" not in sent_ids
    assert set(sent_ids) == {f"W{1000 + i}" for i in range(5, 12)}
    assert len(final_ckpt.processed_paper_ids) == 12


# =============================================================================
# 9. Gemini google-genai SDK Adapter Tests
# =============================================================================


def test_gemini_client_adapter_uses_interactions_api_and_supports_generate_content_fallback() -> None:
    papers = [_make_paper(0), _make_paper(1)]
    clock = FakeClock()

    # Modern google-genai Interactions API client
    mock_interactions_client = MagicMock()
    mock_interaction_resp = MagicMock()
    mock_interaction_resp.output_text = _make_valid_batch_json(papers, wrapper=True)
    mock_interactions_client.interactions.create.return_value = mock_interaction_resp

    ext_interactions = Tier1AbstractExtractor(
        api_key="dummy-key",
        model_name="gemini-3.5-flash-lite",
        batch_size=10,
        genai_client=mock_interactions_client,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    res1 = ext_interactions.extract_papers(papers)
    assert len(res1.extractions) == 2
    assert all(e.extraction_method == "gemini" for e in res1.extractions.values())
    mock_interactions_client.interactions.create.assert_called_once()
    call_kwargs = mock_interactions_client.interactions.create.call_args.kwargs
    assert call_kwargs["model"] == "gemini-3.5-flash-lite"
    assert call_kwargs["response_mime_type"] == "application/json"
    assert call_kwargs["store"] is False

    # Backwards-compatible google-genai client with only models.generate_content
    mock_legacy_client = MagicMock(spec=["models"])
    mock_legacy_resp = MagicMock()
    mock_legacy_resp.text = _make_valid_batch_json(papers, wrapper=True)
    mock_legacy_client.models.generate_content.return_value = mock_legacy_resp

    ext_legacy = Tier1AbstractExtractor(
        api_key="dummy-key",
        model_name="gemini-3.1-flash-lite",
        batch_size=10,
        genai_client=mock_legacy_client,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    res2 = ext_legacy.extract_papers(papers)
    assert len(res2.extractions) == 2
    assert all(e.extraction_method == "gemini" for e in res2.extractions.values())
    mock_legacy_client.models.generate_content.assert_called_once()


def test_budget_enforced_mid_split_to_5_and_autosave_checkpoint(tmp_path: Path) -> None:
    papers = [_make_paper(i) for i in range(10)]
    clock = FakeClock()
    call_sizes: List[int] = []

    def fake_llm(batch: List[PaperRecord], prompt: str) -> str:
        call_sizes.append(len(batch))
        if len(batch) == 10:
            return "{malformed json"
        return _make_valid_batch_json(batch, wrapper=True)

    extractor = Tier1AbstractExtractor(
        batch_size=10,
        llm_caller=fake_llm,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    autosave_file = tmp_path / "auto_ckpt.json"
    query = SearchQueryConfig(keywords="gel polymer", batch_size=10, max_llm_requests=2)
    ckpt = init_sweep_checkpoint(query, papers)
    ckpt = extractor.run_sweep_chunk(ckpt, max_batches=5, autosave_path=autosave_file)

    # Call 1: batch of 10 fails parse; Call 2: first sub-batch of 5 succeeds; budget=2 stops before 2nd sub-batch
    assert call_sizes == [10, 5]
    assert ckpt.llm_requests_used == 2
    assert ckpt.status == SweepStatus.PAUSED
    assert len(ckpt.processed_paper_ids) == 5
    assert len(get_pending_papers(ckpt)) == 5
    assert autosave_file.exists()

    reloaded = load_checkpoint_json(autosave_file)
    assert reloaded.status == SweepStatus.PAUSED
    assert reloaded.llm_requests_used == 2
    assert len(reloaded.processed_paper_ids) == 5


# =============================================================================
# 10. B-14: Hardened Retry/Budget Accounting, Fatal 401/403/404 & Schema Fallback
# =============================================================================


def test_b14_hard_rpd_patterns_tightened_free_tier_and_limit_zero() -> None:
    # Transient per-minute RPM error mentioning free_tier_requests must NOT trigger hard RPD stop
    rpm_free_tier = RuntimeError(
        "429 RESOURCE_EXHAUSTED: Quota exceeded for metric "
        "generativelanguage.googleapis.com/generate_content_free_tier_requests, "
        "limit: 15 (requests per minute)"
    )
    assert not is_hard_quota_error(rpm_free_tier)
    assert is_transient_rate_error(rpm_free_tier)

    # Daily free_tier_requests variants and explicit limit: 0 MUST trigger hard RPD stop
    rpd_free_tier_daily = RuntimeError(
        "429 RESOURCE_EXHAUSTED: Quota exceeded for metric "
        "generate_content_free_tier_requests_per_day, limit: 20"
    )
    rpd_free_tier_words = RuntimeError(
        "429 RESOURCE_EXHAUSTED: free_tier_requests daily quota cap reached"
    )
    rpd_limit_zero = RuntimeError(
        "429 RESOURCE_EXHAUSTED: Quota exceeded for metric "
        "generate_content_free_tier_requests, limit: 0, model: gemini-3.5-flash-lite"
    )
    non_zero_decimal_limit = RuntimeError(
        "429 RESOURCE_EXHAUSTED: transient rate limit: 0.5 req/s"
    )
    assert is_hard_quota_error(rpd_free_tier_daily)
    assert is_hard_quota_error(rpd_free_tier_words)
    assert is_hard_quota_error(rpd_limit_zero)
    assert not is_hard_quota_error(non_zero_decimal_limit)


def test_b14_preserves_calls_made_on_budget_reached_and_non_quota_exceptions() -> None:
    # Case 1: Budget hit mid-retry after a failed 503 attempt must still count the failed attempt
    papers = [_make_paper(i) for i in range(10)]
    clock = FakeClock()
    calls = 0

    def flaky_then_budget(batch: List[PaperRecord], prompt: str) -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            return _make_valid_batch_json(batch, wrapper=True)
        raise RuntimeError("503 Service Unavailable: transient overload")

    extractor_budget = Tier1AbstractExtractor(
        batch_size=5,
        max_transient_retries=2,
        transient_backoff_base_sec=1.0,
        llm_caller=flaky_then_budget,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    ckpt = init_sweep_checkpoint(
        SearchQueryConfig(keywords="gel polymer", batch_size=5, max_llm_requests=2),
        papers,
    )
    ckpt = extractor_budget.run_sweep_chunk(ckpt, max_batches=5)
    assert calls == 2
    assert ckpt.llm_requests_used == 2
    assert ckpt.status == SweepStatus.PAUSED
    assert len(ckpt.processed_paper_ids) == 5

    # Case 2: Persistent 503 outage exhausting retries pauses cleanly (NO silent batch fallback)
    # while still accurately recording ALL 3 LLM attempts
    calls_503 = 0

    def always_503(batch: List[PaperRecord], prompt: str) -> str:
        nonlocal calls_503
        calls_503 += 1
        raise RuntimeError("503 Service Unavailable: backend overloaded")

    extractor_503 = Tier1AbstractExtractor(
        batch_size=5,
        max_transient_retries=2,
        transient_backoff_base_sec=0.5,
        llm_caller=always_503,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    res_503 = extractor_503.extract_papers(papers[:5], topic="gel polymer")
    assert calls_503 == 3
    assert res_503.llm_requests_used == 3
    assert res_503.status == SweepStatus.PAUSED
    assert res_503.heuristic_fallback_count == 0
    assert len(res_503.extractions) == 0
    assert res_503.last_error is not None and "503" in res_503.last_error


@pytest.mark.parametrize(
    ("error_msg", "expected_code"),
    [
        ("401 UNAUTHENTICATED: API key not valid. Please pass a valid API key.", "401"),
        ("403 PERMISSION_DENIED: Caller does not have permission for this model.", "403"),
        ("404 NOT_FOUND: models/gemini-nonexistent is not found for API version v1beta.", "404"),
    ],
)
def test_b14_fatal_401_403_404_stops_sweep_immediately_with_last_error(
    error_msg: str,
    expected_code: str,
) -> None:
    from scouting.extractor import FatalAPIError, is_fatal_api_error

    err = RuntimeError(error_msg)
    assert is_fatal_api_error(err)
    assert not is_transient_rate_error(err)
    assert not is_hard_quota_error(err)
    assert issubclass(FatalAPIError, RuntimeError)

    papers = [_make_paper(i) for i in range(15)]
    clock = FakeClock()
    calls = 0

    def fatal_second_batch(batch: List[PaperRecord], prompt: str) -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            return _make_valid_batch_json(batch, wrapper=True)
        raise RuntimeError(error_msg)

    extractor = Tier1AbstractExtractor(
        batch_size=5,
        model_name="gemini-nonexistent",
        max_transient_retries=3,
        min_request_interval_sec=4.5,
        llm_caller=fatal_second_batch,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    ckpt = init_sweep_checkpoint(SearchQueryConfig(keywords="sulfide SSB", batch_size=5), papers)
    ckpt = extractor.run_sweep_chunk(ckpt, max_batches=5)

    # Batch 1 succeeded (1 call), batch 2 failed fatally (1 call, 0 retries), batch 3 NEVER attempted
    assert calls == 2
    assert ckpt.llm_requests_used == 2
    assert ckpt.status == SweepStatus.STOPPED
    assert ckpt.last_error is not None
    assert expected_code in ckpt.last_error
    assert len(ckpt.last_error) <= 220
    # First 5 papers preserved; remaining 10 NOT overwritten with heuristic fallback
    assert len(ckpt.processed_paper_ids) == 5
    assert len(get_pending_papers(ckpt)) == 10
    assert extractor.last_heuristic_fallback_count == 0


def test_b14_generate_content_fallback_passes_response_schema_and_empty_interactions_no_second_call() -> None:
    papers = [_make_paper(0), _make_paper(1)]
    clock = FakeClock()

    # 1) generate_content fallback MUST pass response_schema
    legacy_client = MagicMock(spec=["models"])
    legacy_client.models = MagicMock()
    legacy_client.models.generate_content.return_value = MagicMock(
        text=_make_valid_batch_json(papers, wrapper=True)
    )

    ext_legacy = Tier1AbstractExtractor(
        model_name="gemini-3.5-flash-lite",
        batch_size=5,
        genai_client=legacy_client,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    res_legacy = ext_legacy.extract_papers(papers)
    assert len(res_legacy.extractions) == 2
    assert res_legacy.llm_requests_used == 1
    config_arg = legacy_client.models.generate_content.call_args.kwargs["config"]
    schema_passed = (
        config_arg.get("response_schema")
        if isinstance(config_arg, dict)
        else getattr(config_arg, "response_schema", None)
    )
    assert schema_passed is not None
    assert schema_passed["type"] == "object"
    assert "items" in schema_passed["properties"]

    # 2) Silent empty response from interactions.create MUST NOT trigger an unpaced/uncounted
    # generate_content call; it walks the retry ladder (2 -> 1, 1) and captures the real reason
    empty_client = MagicMock()
    empty_client.interactions.create.return_value = MagicMock(output_text="", steps=[])
    empty_client.models.generate_content.return_value = MagicMock(
        text=_make_valid_batch_json(papers, wrapper=True)
    )

    ext_empty = Tier1AbstractExtractor(
        model_name="gemini-3.5-flash-lite",
        batch_size=5,
        genai_client=empty_client,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    res_empty = ext_empty.extract_papers(papers)
    assert empty_client.interactions.create.call_count == 3  # batch of 2 -> single-paper retries for 2 papers
    empty_client.models.generate_content.assert_not_called()
    assert res_empty.llm_requests_used == 3
    assert res_empty.heuristic_fallback_count == 2
    assert res_empty.fallback_reasons and "empty response" in res_empty.fallback_reasons[0].lower()

    # 3) Fatal 401 from interactions.create MUST NOT fall back to models.generate_content
    auth_client = MagicMock()
    auth_client.interactions.create.side_effect = RuntimeError("401 UNAUTHENTICATED: API key not valid")
    ext_auth = Tier1AbstractExtractor(
        model_name="gemini-3.5-flash-lite",
        batch_size=5,
        genai_client=auth_client,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    res_auth = ext_auth.extract_papers(papers)
    auth_client.interactions.create.assert_called_once()
    auth_client.models.generate_content.assert_not_called()
    assert res_auth.status == SweepStatus.STOPPED
    assert res_auth.llm_requests_used == 1
    assert res_auth.last_error is not None and "401" in res_auth.last_error


# =============================================================================
# 11. Phase B Auto-Sweep Hardening: ID-First Matching, Partial Rescue, 500/Net
#     Retries, Outage Pause, Modern Config Hygiene, Pacing & Key Redaction
# =============================================================================


def test_id_first_matching_is_immune_to_one_based_paper_index() -> None:
    papers = [_make_paper(i) for i in range(4)]
    # Gemini mistakenly uses 1-based paper_index (1..4) alongside exact paper_ids
    one_based_items = [
        _make_llm_item(i + 1, p.paper_id) for i, p in enumerate(papers)
    ]
    extracted = parse_tier1_batch_response(json.dumps({"items": one_based_items}), papers)
    assert [e.paper_id for e in extracted] == [p.paper_id for p in papers]
    assert all(e.extraction_method == "gemini" for e in extracted)

    # Also handles unambiguous 1..N paper_index when paper_id is omitted completely
    one_based_no_ids = [_make_llm_item(i + 1, None) for i in range(4)]
    extracted_no_ids = parse_tier1_batch_response(json.dumps({"items": one_based_no_ids}), papers)
    assert [e.paper_id for e in extracted_no_ids] == [p.paper_id for p in papers]


def test_partial_batch_rescue_keeps_valid_items_on_omission_duplicate_and_corruption() -> None:
    papers = [_make_paper(i) for i in range(10)]
    clock = FakeClock()
    seen_batches: List[List[str]] = []

    def flaky_partial_llm(batch: List[PaperRecord], prompt: str) -> str:
        seen_batches.append([p.paper_id for p in batch])
        if len(batch) == 10:
            # Valid for 0..7, duplicate of 0, corrupted non-dict for 8, omitted 9
            items: List[Any] = [_make_llm_item(i, batch[i].paper_id) for i in range(8)]
            items.append(_make_llm_item(0, batch[0].paper_id))  # duplicate
            items.append("corrupted-non-object-entry")  # corrupted
            return json.dumps({"items": items})
        return _make_valid_batch_json(batch, wrapper=True)

    extractor = Tier1AbstractExtractor(
        batch_size=10,
        llm_caller=flaky_partial_llm,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    res = extractor.extract_papers(papers, topic="QSE")

    # Call 1 sent 10; rescued 8 valid Gemini items; Call 2 retried ONLY the 2 missing papers (W1008, W1009)
    assert len(seen_batches) == 2
    assert len(seen_batches[0]) == 10
    assert seen_batches[1] == ["W1008", "W1009"]
    assert res.llm_requests_used == 2
    assert res.heuristic_fallback_count == 0
    assert all(e.extraction_method == "gemini" for e in res.extractions.values())


def test_transient_500_and_connection_errors_retry_3_times_with_bounded_backoff() -> None:
    assert DEFAULT_TRANSIENT_MAX_RETRIES == 3
    assert is_transient_rate_error(RuntimeError("500 INTERNAL: Internal error encountered."))
    assert is_transient_rate_error(RuntimeError("HTTP 500 Internal Server Error"))
    assert is_transient_rate_error(ConnectionResetError("Connection reset by peer"))
    assert is_transient_rate_error(RuntimeError("RemoteProtocolError: Server disconnected without sending a response"))

    papers = [_make_paper(i) for i in range(5)]
    clock = FakeClock()
    attempts = 0

    def flaky_500_and_conn(batch: List[PaperRecord], prompt: str) -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("500 INTERNAL: Internal error encountered.")
        if attempts == 2:
            raise ConnectionResetError("Connection reset by peer")
        if attempts == 3:
            raise TimeoutError("Read timed out")
        return _make_valid_batch_json(batch, wrapper=True)

    extractor = Tier1AbstractExtractor(
        batch_size=5,
        min_request_interval_sec=0.0,  # isolate pure retry backoff sleeps
        llm_caller=flaky_500_and_conn,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    res = extractor.extract_papers(papers)

    assert attempts == 4  # 1 initial + 3 retries
    assert res.status == SweepStatus.COMPLETED
    assert res.heuristic_fallback_count == 0
    assert all(e.extraction_method == "gemini" for e in res.extractions.values())
    assert clock.sleeps == [pytest.approx(2.0), pytest.approx(4.0), pytest.approx(8.0)]


def test_persistent_server_outage_pauses_cleanly_and_leaves_remaining_pending() -> None:
    papers = [_make_paper(i) for i in range(10)]
    clock = FakeClock()
    calls = 0

    def outage_on_second_batch(batch: List[PaperRecord], prompt: str) -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            return _make_valid_batch_json(batch, wrapper=True)
        raise RuntimeError("500 INTERNAL: Internal server error")

    extractor = Tier1AbstractExtractor(
        batch_size=5,
        min_request_interval_sec=0.0,
        max_transient_retries=3,
        transient_backoff_base_sec=1.0,
        llm_caller=outage_on_second_batch,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    ckpt = init_sweep_checkpoint(SearchQueryConfig(keywords="gel polymer", batch_size=5), papers)
    ckpt = extractor.run_sweep_chunk(ckpt, max_batches=5)

    # Batch 1 succeeded (1 call), Batch 2 tried 1 + 3 retries = 4 calls -> total 5 calls
    assert calls == 5
    assert ckpt.llm_requests_used == 5
    assert ckpt.status == SweepStatus.PAUSED
    assert ckpt.last_error is not None and "500" in ckpt.last_error
    # First 5 saved as Gemini; remaining 5 stay pending (NOT overwritten by heuristic_fallback)
    assert len(ckpt.processed_paper_ids) == 5
    assert len(get_pending_papers(ckpt)) == 5
    assert extractor.last_heuristic_fallback_count == 0

    # User optional action: score remaining with offline rules marks them heuristic_fallback
    offline_ckpt, scored_n = score_remaining_with_offline_rules(ckpt)
    assert scored_n == 5
    assert offline_ckpt.status == SweepStatus.COMPLETED
    assert len(get_pending_papers(offline_ckpt)) == 0
    fb_ids = [
        e.paper.paper_id
        for e in offline_ckpt.entries
        if e.extraction is not None and e.extraction.extraction_method == "heuristic_fallback"
    ]
    assert fb_ids == [f"W{1000 + i}" for i in range(5, 10)]

    # One-click Retry helper resets ONLY fallback papers, keeping the 5 Gemini papers untouched
    retry_ckpt, reset_n = reset_fallback_papers_for_retry(offline_ckpt)
    assert reset_n == 5
    assert retry_ckpt.status == SweepStatus.RUNNING
    assert len(retry_ckpt.processed_paper_ids) == 5
    assert [p.paper_id for p in get_pending_papers(retry_ckpt)] == fb_ids


def test_modern_gemini_request_hygiene_and_empty_interaction_status_inspection() -> None:
    assert build_tier1_generation_config("gemini-3.5-flash-lite") == {"thinking_level": "minimal"}
    assert build_tier1_generation_config("gemini-3.1-flash-lite") == {"thinking_level": "minimal"}
    assert build_tier1_generation_config("gemini-4-hydrogen") == {"thinking_level": "low"}
    assert build_tier1_generation_config("gemini-4-neon") == {"thinking_level": "low"}
    assert build_tier1_generation_config("gemma-4-31b-it") == {}

    papers = [_make_paper(0)]
    clock = FakeClock()

    # 1) Gemini 4 Hydrogen omits temperature and sends thinking_level="low"
    client_g4 = MagicMock()
    client_g4.interactions.create.return_value = MagicMock(
        output_text=_make_valid_batch_json(papers, wrapper=True)
    )
    ext_g4 = Tier1AbstractExtractor(
        model_name="gemini-4-hydrogen",
        batch_size=5,
        genai_client=client_g4,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    res_g4 = ext_g4.extract_papers(papers)
    assert len(res_g4.extractions) == 1
    kwargs_g4 = client_g4.interactions.create.call_args.kwargs
    assert kwargs_g4["generation_config"] == {"thinking_level": "low"}
    assert "temperature" not in kwargs_g4["generation_config"]

    # 2) Flash-Lite omits temperature and sends thinking_level="minimal"
    client_lite = MagicMock()
    client_lite.interactions.create.return_value = MagicMock(
        output_text=_make_valid_batch_json(papers, wrapper=True)
    )
    ext_lite = Tier1AbstractExtractor(
        model_name="gemini-3.5-flash-lite",
        batch_size=5,
        genai_client=client_lite,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    ext_lite.extract_papers(papers)
    kwargs_lite = client_lite.interactions.create.call_args.kwargs
    assert kwargs_lite["generation_config"] == {"thinking_level": "minimal"}
    assert "temperature" not in kwargs_lite["generation_config"]

    # 3) Empty output_text inspects interaction.status="incomplete" and captures real reason
    incomplete_client = MagicMock()
    incomplete_client.interactions.create.return_value = MagicMock(
        output_text="",
        steps=[],
        status="incomplete",
        errors=None,
    )
    ext_inc = Tier1AbstractExtractor(
        model_name="gemini-3.5-flash-lite",
        batch_size=5,
        genai_client=incomplete_client,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    res_inc = ext_inc.extract_papers(papers)
    assert res_inc.heuristic_fallback_count == 1
    assert any("incomplete" in r.lower() for r in res_inc.fallback_reasons)
    assert "incomplete" in (res_inc.extractions["W1000"].fallback_reason or "").lower()

    # 4) Empty output_text with status="failed" & INTERNAL error retries then pauses cleanly
    failed_client = MagicMock()
    err_obj = MagicMock(code="INTERNAL", message="500 Internal server error")
    failed_client.interactions.create.return_value = MagicMock(
        output_text="",
        steps=[],
        status="failed",
        errors=[err_obj],
    )
    ext_failed = Tier1AbstractExtractor(
        model_name="gemini-3.5-flash-lite",
        batch_size=5,
        min_request_interval_sec=0.0,
        max_transient_retries=2,
        transient_backoff_base_sec=0.1,
        genai_client=failed_client,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    res_failed = ext_failed.extract_papers(papers)
    assert failed_client.interactions.create.call_count == 3
    assert res_failed.status == SweepStatus.PAUSED
    assert res_failed.heuristic_fallback_count == 0
    assert res_failed.last_error is not None and "500" in res_failed.last_error


def test_cross_chunk_pacer_persistence_and_fallback_reasons_preserved_across_chunks() -> None:
    papers = [_make_paper(i) for i in range(6)]
    clock = FakeClock(start=50.0)

    def chunk_llm(batch: List[PaperRecord], prompt: str) -> str:
        clock.advance(0.5)
        # W1002 is stubborn; all others succeed
        if any(p.paper_id == "W1002" for p in batch):
            return "not-json"
        return _make_valid_batch_json(batch, wrapper=True)

    ckpt = init_sweep_checkpoint(SearchQueryConfig(keywords="QSE", batch_size=5), papers)

    # Chunk 1: processes first 5 papers (W1002 falls back with a real reason)
    ext1 = Tier1AbstractExtractor(
        batch_size=5,
        min_request_interval_sec=4.5,
        llm_caller=chunk_llm,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    ckpt = ext1.run_sweep_chunk(ckpt, max_batches=1)
    assert ckpt.status == SweepStatus.RUNNING
    assert ext1.last_request_ts is not None
    assert len(ckpt.fallback_reasons) == 1
    first_reason = ckpt.fallback_reasons[0]

    # Simulate Streamlit rerun boundary: 0.5s later, new extractor receives persisted last_request_ts
    clock.advance(0.5)
    sleeps_before_chunk2 = len(clock.sleeps)
    ext2 = Tier1AbstractExtractor(
        batch_size=5,
        min_request_interval_sec=4.5,
        initial_last_request_ts=ext1.last_request_ts,
        llm_caller=chunk_llm,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    ckpt = ext2.run_sweep_chunk(ckpt, max_batches=1)
    assert ckpt.status == SweepStatus.COMPLETED
    # Chunk 2 slept the remaining 3.5s (4.5 - 0.5 LLM time - 0.5 rerun gap) before its first request!
    assert len(clock.sleeps) > sleeps_before_chunk2
    assert clock.sleeps[sleeps_before_chunk2] == pytest.approx(3.5)
    # Chunk 1 fallback reason MUST remain preserved after Chunk 2 completes cleanly
    assert first_reason in ckpt.fallback_reasons


def test_api_key_redaction_and_checkpoint_roundtrip_privacy(tmp_path: Path) -> None:
    fake_secret = "AIzaSyFakeTestKey1234567890ABCDEFGHIJ"
    raw_msg = (
        f"Request failed for https://generativelanguage.googleapis.com/v1/interactions"
        f"?key={fake_secret} with token {fake_secret}"
    )
    redacted = redact_api_keys(raw_msg)
    assert fake_secret not in redacted
    assert "AIzaSy" not in redacted
    assert "[REDACTED_API_KEY]" in redacted

    # Even if a server outage error echoes an API key, saved Checkpoint JSON strips it completely
    papers = [_make_paper(0), _make_paper(1)]
    clock = FakeClock()

    def leaky_error_llm(batch: List[PaperRecord], prompt: str) -> str:
        raise RuntimeError(f"Unexpected gateway error while calling ?key={fake_secret} ({fake_secret})")

    ext = Tier1AbstractExtractor(
        api_key=fake_secret,
        batch_size=5,
        min_request_interval_sec=0.0,
        max_transient_retries=0,
        llm_caller=leaky_error_llm,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    ckpt = init_sweep_checkpoint(SearchQueryConfig(keywords="solid-state", batch_size=5), papers)
    ckpt = ext.run_sweep_chunk(ckpt, max_batches=1)
    assert ckpt.status == SweepStatus.PAUSED
    assert ckpt.last_error is not None
    assert fake_secret not in ckpt.last_error

    # Add a fallback paper with a fallback_reason & verify checkpoint round-trip preserves both
    fb_ext = extract_tier1_heuristic(papers[0], topic="solid-state", extraction_method="heuristic_fallback")
    fb_ext.fallback_reason = f"Gemini returned invalid JSON (ref {fake_secret})"
    ckpt.entries[0].extraction = fb_ext
    ckpt.processed_paper_ids = [papers[0].paper_id]
    ckpt.fallback_reasons = [fb_ext.fallback_reason]

    ckpt_path = tmp_path / "privacy_roundtrip.json"
    saved_json = save_checkpoint_json(ckpt, path=ckpt_path)
    assert fake_secret not in saved_json
    assert "AIzaSy" not in saved_json

    reloaded = load_checkpoint_json(ckpt_path)
    assert reloaded.entries[0].extraction is not None
    assert reloaded.entries[0].extraction.extraction_method == "heuristic_fallback"
    assert reloaded.entries[0].extraction.fallback_reason is not None
    assert fake_secret not in reloaded.entries[0].extraction.fallback_reason
    assert "[REDACTED_API_KEY]" in reloaded.entries[0].extraction.fallback_reason
    assert len(reloaded.fallback_reasons) == 1
    assert fake_secret not in reloaded.fallback_reasons[0]


@pytest.mark.parametrize(
    "error_exc",
    [
        RuntimeError("400 INVALID_ARGUMENT: API key not valid. Please pass a valid API key. (API_KEY_INVALID)"),
        RuntimeError("Error code: 401 - {'error': {'code': 'authentication', 'message': 'Invalid credentials.'}}"),
        RuntimeError("403 PERMISSION_DENIED: API_KEY_SERVICE_BLOCKED"),
        UnicodeEncodeError("ascii", "密钥", 0, 2, "ordinal not in range(128) (header 'x-goog-api-key')"),
    ],
)
def test_invalid_api_key_variants_stop_tier1_immediately_without_fallback(
    error_exc: BaseException,
) -> None:
    from scouting.extractor import is_fatal_api_error, is_invalid_api_key_error

    assert is_invalid_api_key_error(error_exc)
    assert is_fatal_api_error(error_exc)

    papers = [_make_paper(i) for i in range(6)]
    clock = FakeClock()
    client = MagicMock()
    client.interactions.create.side_effect = error_exc

    ext = Tier1AbstractExtractor(
        api_key="AQ.InvalidTestKey1234567890",
        batch_size=5,
        max_transient_retries=2,
        min_request_interval_sec=0.0,
        genai_client=client,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    ckpt = init_sweep_checkpoint(SearchQueryConfig(keywords="gel polymer", batch_size=5), papers)
    ckpt = ext.run_sweep_chunk(ckpt, max_batches=3)

    # Stops on first call with 0 retries, 0 generate_content fallback, 0 heuristic fallbacks
    client.interactions.create.assert_called_once()
    client.models.generate_content.assert_not_called()
    assert ckpt.status == SweepStatus.STOPPED
    assert ckpt.last_error is not None
    assert "not valid" in ckpt.last_error.lower()
    assert "AQ.InvalidTestKey" not in ckpt.last_error
    assert len(ckpt.processed_paper_ids) == 0
    assert ext.last_heuristic_fallback_count == 0


def test_aq_prefixed_api_key_redacted_and_client_init_error_never_falls_back_offline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aq_secret = "AQ.Ab8RN6SecretTestKey1234567890"
    redacted = redact_api_keys(f"Auth error for token {aq_secret}")
    assert aq_secret not in redacted
    assert "AQ." not in redacted
    assert "[REDACTED_API_KEY]" in redacted

    class _BrokenGenAI:
        @staticmethod
        def Client(api_key: str | None = None):
            raise RuntimeError("401 UNAUTHENTICATED: API key not valid")

    monkeypatch.setattr(
        "scouting.extractor._import_google_genai",
        lambda: (_BrokenGenAI, None),
    )
    papers = [_make_paper(0), _make_paper(1)]
    ext = Tier1AbstractExtractor(api_key=aq_secret, batch_size=5, min_request_interval_sec=0.0)
    assert ext.has_llm is True
    ckpt = init_sweep_checkpoint(SearchQueryConfig(keywords="solid electrolyte", batch_size=5), papers)
    ckpt = ext.run_sweep_chunk(ckpt, max_batches=1)

    assert ckpt.status == SweepStatus.STOPPED
    assert ckpt.last_error is not None and "not valid" in ckpt.last_error.lower()
    assert len(ckpt.processed_paper_ids) == 0


# =============================================================================
# 12. Incremental Load More Continuation Metadata & Merge Preservation
# =============================================================================


def test_init_sweep_checkpoint_persists_continuation_metadata_roundtrip(tmp_path: Path) -> None:
    papers = [_make_paper(i) for i in range(4)]
    query = SearchQueryConfig(keywords="gel polymer", sort="citations", batch_size=5)
    ckpt = init_sweep_checkpoint(
        query,
        papers,
        next_cursor=None,
        next_page=2,
        pagination_per_page=50,
        pagination_mode="page",
        has_more_results=True,
        pagination_exhausted_reason=None,
        source_api="openalex",
        total_available=420,
    )
    assert ckpt.query.sort == "citations"
    assert ckpt.next_page == 2
    assert ckpt.pagination_per_page == 50
    assert ckpt.pagination_mode == "page"
    assert ckpt.has_more_results is True
    assert ckpt.pagination_exhausted_reason is None
    assert ckpt.source_api == "openalex"
    assert ckpt.total_available == 420

    out_path = tmp_path / "continuation_ckpt.json"
    save_checkpoint_json(ckpt, path=out_path)
    reloaded = load_checkpoint_json(out_path)
    assert reloaded.query.sort == "citations"
    assert reloaded.next_page == 2
    assert reloaded.pagination_per_page == 50
    assert reloaded.pagination_mode == "page"
    assert reloaded.has_more_results is True
    assert reloaded.pagination_exhausted_reason is None
    assert reloaded.source_api == "openalex"
    assert reloaded.total_available == 420


def test_resume_checkpoint_preserves_state_deduplicates_id_doi_title_and_auto_start_false() -> None:
    initial_papers = [_make_paper(i) for i in range(3)]
    query = SearchQueryConfig(keywords="gel polymer", sort="date", batch_size=5)
    ckpt = init_sweep_checkpoint(
        query,
        initial_papers,
        next_page=2,
        pagination_per_page=50,
        pagination_mode="page",
        has_more_results=True,
        source_api="openalex",
        total_available=250,
    )

    # Simulate completed screening with Gemini + heuristic_fallback + shortlist + LLM usage
    ckpt.entries[0].extraction = Tier1AbstractExtraction(
        paper_id=initial_papers[0].paper_id,
        electrolyte_or_tech_class="In-situ Gel-Polymer (QSE)",
        cathode_material="NCM811",
        relevance_score=9.4,
        extraction_method="gemini",
    )
    ckpt.entries[0].shortlisted = True
    ckpt.entries[1].extraction = Tier1AbstractExtraction(
        paper_id=initial_papers[1].paper_id,
        electrolyte_or_tech_class="Sulfide SSB",
        relevance_score=7.2,
        extraction_method="heuristic_fallback",
        fallback_reason="Gemini returned an unreadable response (invalid JSON) for this abstract.",
    )
    ckpt.entries[2].extraction = Tier1AbstractExtraction(
        paper_id=initial_papers[2].paper_id,
        electrolyte_or_tech_class="Halide Composite",
        relevance_score=8.1,
        extraction_method="gemini",
    )
    ckpt.processed_paper_ids = [p.paper_id for p in initial_papers]
    ckpt.llm_requests_used = 4
    ckpt.fallback_reasons = ["Gemini returned an unreadable response (invalid JSON) for this abstract."]
    ckpt.status = SweepStatus.COMPLETED

    # Build append batch containing duplicates by paper_id, DOI, normalized title, intra-batch dup, and 2 new papers
    dup_by_id = PaperRecord(
        paper_id="https://openalex.org/w1000",
        title="Completely Different Title For Same Paper ID",
        doi="10.9999/different.doi.1",
        abstract=initial_papers[0].abstract,
    )
    dup_by_doi = PaperRecord(
        paper_id="W9901",
        title="Completely Different Title For Same DOI",
        doi=f"https://doi.org/{initial_papers[1].doi.upper()}",
        abstract=initial_papers[1].abstract,
    )
    dup_by_title = PaperRecord(
        paper_id="W9902",
        title=initial_papers[2].title.lower().replace(":", " ").replace("-", " "),
        doi="10.9999/different.doi.2",
        abstract=initial_papers[2].abstract,
    )
    new_p1 = _make_paper(10)
    new_p1_intra_dup = PaperRecord(
        paper_id="W9910",
        title=new_p1.title.upper(),
        doi="10.9999/different.doi.3",
        abstract=new_p1.abstract,
    )
    new_p2 = _make_paper(11)

    # Append with auto_start=False -> COMPLETED transitions cleanly to PAUSED while preserving all prior state
    merged = resume_checkpoint(
        ckpt,
        new_papers=[dup_by_id, dup_by_doi, dup_by_title, new_p1, new_p1_intra_dup, new_p2],
        next_page=3,
        pagination_per_page=200,
        has_more_results=True,
        total_available=300,
        auto_start=False,
    )

    assert merged.status == SweepStatus.PAUSED
    assert merged.total_fetched == 5
    assert merged.total_with_abstract == 5
    assert [e.paper.paper_id for e in merged.entries] == ["W1000", "W1001", "W1002", "W1010", "W1011"]

    # Prior extractions, shortlisted flags, processed_paper_ids, llm_requests_used, fallback_reasons preserved
    assert merged.entries[0].shortlisted is True
    assert merged.entries[0].extraction == ckpt.entries[0].extraction
    assert merged.entries[1].extraction == ckpt.entries[1].extraction
    assert merged.entries[2].extraction == ckpt.entries[2].extraction
    assert merged.entries[3].extraction is None
    assert merged.entries[4].extraction is None
    assert merged.processed_paper_ids == ["W1000", "W1001", "W1002"]
    assert merged.llm_requests_used == 4
    assert merged.fallback_reasons == ckpt.fallback_reasons

    # Updated continuation kwargs applied; omitted continuation kwargs preserved via sentinel
    assert merged.next_page == 3
    assert merged.pagination_per_page == 200
    assert merged.pagination_mode == "page"
    assert merged.has_more_results is True
    assert merged.pagination_exhausted_reason is None
    assert merged.source_api == "openalex"
    assert merged.total_available == 300

    # Seamless Step 2 continuation screens ONLY the 2 newly appended papers
    sent_ids: List[str] = []

    def tracking_llm(batch: List[PaperRecord], prompt: str) -> str:
        sent_ids.extend(p.paper_id for p in batch)
        return _make_valid_batch_json(batch, wrapper=True)

    clock = FakeClock()
    ext = Tier1AbstractExtractor(
        batch_size=5,
        llm_caller=tracking_llm,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    finished = ext.run_sweep_chunk(merged, max_batches=5)
    assert sent_ids == ["W1010", "W1011"]
    assert finished.status == SweepStatus.COMPLETED
    assert finished.llm_requests_used == 5
    assert finished.entries[0].shortlisted is True


def test_resume_checkpoint_auto_start_false_idle_and_completed_edges_and_sentinel_preservation() -> None:
    # 1. Unscreened IDLE checkpoint + append with usable abstracts + auto_start=False -> remains IDLE
    query = SearchQueryConfig(keywords="sulfide SSB", batch_size=5)
    idle_ckpt = init_sweep_checkpoint(
        query,
        [_make_paper(0)],
        next_page=2,
        pagination_per_page=50,
        pagination_mode="page",
        has_more_results=True,
        total_available=100,
    )
    appended_idle = resume_checkpoint(
        idle_ckpt,
        new_papers=[_make_paper(1)],
        auto_start=False,
    )
    assert appended_idle.status == SweepStatus.IDLE
    assert appended_idle.total_fetched == 2
    # Sentinel-guarded metadata untouched when omitted
    assert appended_idle.next_page == 2
    assert appended_idle.pagination_per_page == 50
    assert appended_idle.pagination_mode == "page"
    assert appended_idle.has_more_results is True
    assert appended_idle.total_available == 100

    # 2. Default auto_start=True transitions IDLE with pending abstracts -> RUNNING
    started = resume_checkpoint(appended_idle)
    assert started.status == SweepStatus.RUNNING

    # 3. COMPLETED checkpoint + append paper WITHOUT usable abstract + auto_start=False -> stays COMPLETED
    done_ckpt = init_sweep_checkpoint(query, [_make_paper(0)], next_page=2, pagination_mode="page", has_more_results=True)
    done_ckpt.entries[0].extraction = Tier1AbstractExtraction(paper_id="W1000", relevance_score=8.0)
    done_ckpt.processed_paper_ids = ["W1000"]
    done_ckpt.status = SweepStatus.COMPLETED

    no_abs_paper = PaperRecord(paper_id="W2000", title="No Abstract Appended Study", abstract=None)
    still_done = resume_checkpoint(
        done_ckpt,
        new_papers=[no_abs_paper],
        next_page=None,
        has_more_results=False,
        pagination_exhausted_reason="exhausted",
        auto_start=False,
    )
    assert still_done.status == SweepStatus.COMPLETED
    assert still_done.total_fetched == 2
    assert still_done.total_with_abstract == 1
    assert still_done.next_page is None
    assert still_done.has_more_results is False
    assert still_done.pagination_exhausted_reason == "exhausted"

    # 4. Unscreened checkpoint where NO papers have usable abstracts + auto_start=False -> COMPLETED
    empty_abs_ckpt = init_sweep_checkpoint(
        query,
        [PaperRecord(paper_id="W3000", title="Abstractless 1", abstract=None)],
    )
    empty_abs_merged = resume_checkpoint(
        empty_abs_ckpt,
        new_papers=[PaperRecord(paper_id="W3001", title="Abstractless 2", abstract="Too short.")],
        auto_start=False,
    )
    assert empty_abs_merged.status == SweepStatus.COMPLETED
    assert empty_abs_merged.total_fetched == 2
    assert empty_abs_merged.total_with_abstract == 0



