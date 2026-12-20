"""
TDD unit tests for scouting/search.py (Tab 1 Frontier Literature Search).

Covers:
- OpenAlex inverted-index abstract reconstruction & HTML/JATS cleaning
- OpenAlex filter builders (publication_year range & primary_location.source.id)
- OpenAlex work metadata parsing (institutions, countries, last-author PI, citations, OA PDF URL)
- Server-side journal Source ID resolution (/sources?search=...) with caching & local fallback
- Cursor pagination (per-page=200, cursor=*) and checkpoint cursor resumption
- Session DOI & title deduplication across pages and search calls
- Semantic Scholar batch & Europe PMC REST abstract backfill fallback (including 429 handling)
- Semantic Scholar keyword search fallback when OpenAlex is unavailable
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import MagicMock, patch

import pytest
import requests

from models import PaperRecord, SearchQueryConfig
from scouting.domain_config import DEFAULT_MIN_ABSTRACT_CHARS as TRIAGE_MIN_ABSTRACT_CHARS
from scouting.search import (
    DEFAULT_EPMC_BATCH_SIZE,
    DEFAULT_MAX_EPMC_BACKFILL,
    DEFAULT_MIN_ABSTRACT_CHARS,
    EPMC_SEARCH_FALLBACK_MAX_RESULTS,
    EUROPEPMC_SEARCH_URL,
    OPENALEX_MAX_PAGE_OFFSET,
    OPENALEX_MAX_RETRY_DELAY_SECONDS,
    OPENALEX_SOURCES_URL,
    OPENALEX_WORKS_URL,
    S2_BATCH_MAX_SIZE,
    S2_MAX_RETRY_DELAY_SECONDS,
    SEMANTIC_SCHOLAR_BASE_URL,
    TOP_BATTERY_JOURNALS,
    FrontierSearchClient,
    SearchResult,
    SessionDeduplicator,
    _venue_matches_any_journal,
    build_europepmc_query,
    build_openalex_filter,
    build_year_filter,
    clean_abstract_text,
    clean_title_text,
    extract_oa_pdf_url,
    normalize_title_key,
    parse_europepmc_work,
    parse_openalex_work,
    reconstruct_abstract,
)


@pytest.fixture(autouse=True)
def _clear_search_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep search unit tests isolated from any developer-local API key env vars."""
    for var in ("OPENALEX_API_KEY", "OPENALEX_MAILTO", "SEMANTIC_SCHOLAR_API_KEY"):
        monkeypatch.delenv(var, raising=False)


# =============================================================================
# Test Fixtures & Mock HTTP Helpers
# =============================================================================


def _make_response(
    status_code: int = 200,
    payload: Any = None,
    headers: Optional[Dict[str, str]] = None,
) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.headers = dict(headers) if headers is not None else {}
    resp.json.return_value = payload if payload is not None else {}
    if status_code >= 400:
        err = requests.HTTPError(f"HTTP {status_code}", response=resp)
        resp.raise_for_status.side_effect = err
    else:
        resp.raise_for_status.return_value = None
    return resp


def _sample_openalex_work(
    work_id: str = "https://openalex.org/W4391234567",
    title: str = "In-Situ Gel Polymer Electrolyte for Wide-Temperature Lithium Metal Batteries",
    doi: Optional[str] = "https://doi.org/10.1038/s41560-025-01234-5",
    year: int = 2025,
    citations: int = 87,
    venue: str = "Nature Energy",
    source_id: str = "https://openalex.org/S137773608",
    abstract_inverted_index: Optional[Dict[str, List[int]]] = None,
    best_oa_pdf: Optional[str] = "https://example.org/papers/qse_2025.pdf",
    primary_pdf: Optional[str] = None,
    oa_url: Optional[str] = "https://example.org/oa/qse_2025",
    landing_url: Optional[str] = "https://www.nature.com/articles/s41560-025-01234-5",
) -> Dict[str, Any]:
    if abstract_inverted_index is None:
        words = (
            "Quasi-solid gel polymer electrolytes suppress lithium dendrite growth and enable "
            "high-voltage NCM811 lithium metal pouch cells operating from -40 C to 60 C with "
            "low liquid plasticizer content and sustained capacity retention over 400 cycles. "
            "In-situ thermal polymerization establishes conformal cathode-electrolyte interfaces "
            "with high room-temperature ionic conductivity, practical 3.8 mAh/cm2 areal loading, "
            "lean electrolyte ratio of 2.6 g/Ah, and verified non-flammability under nail tests."
        ).split()
        abstract_inverted_index = {}
        for idx, word in enumerate(words):
            abstract_inverted_index.setdefault(word, []).append(idx)

    return {
        "id": work_id,
        "display_name": title,
        "title": title,
        "doi": doi,
        "publication_year": year,
        "cited_by_count": citations,
        "abstract_inverted_index": abstract_inverted_index,
        "primary_location": {
            "source": {
                "id": source_id,
                "display_name": venue,
            },
            "pdf_url": primary_pdf,
            "landing_page_url": landing_url,
            "is_oa": bool(primary_pdf),
        },
        "best_oa_location": {
            "pdf_url": best_oa_pdf,
            "landing_page_url": landing_url,
            "is_oa": bool(best_oa_pdf),
        },
        "locations": [
            {
                "pdf_url": primary_pdf,
                "is_oa": bool(primary_pdf),
            }
        ],
        "open_access": {
            "is_oa": bool(best_oa_pdf or oa_url),
            "oa_url": oa_url,
        },
        "authorships": [
            {
                "author_position": "first",
                "author": {"id": "https://openalex.org/A1", "display_name": "Wei Zhang"},
                "institutions": [
                    {
                        "id": "https://openalex.org/I1",
                        "display_name": "Tsinghua University",
                        "country_code": "CN",
                    }
                ],
                "countries": ["CN"],
            },
            {
                "author_position": "middle",
                "author": {"id": "https://openalex.org/A2", "display_name": "Sarah Chen"},
                "institutions": [
                    {
                        "id": "https://openalex.org/I2",
                        "display_name": "Massachusetts Institute of Technology",
                        "country_code": "US",
                    },
                    {
                        "id": "https://openalex.org/I1",
                        "display_name": "Tsinghua University",
                        "country_code": "CN",
                    },
                ],
                "countries": ["US", "CN"],
            },
            {
                "author_position": "last",
                "author": {"id": "https://openalex.org/A3", "display_name": "Qiang Zhang"},
                "institutions": [
                    {
                        "id": "https://openalex.org/I1",
                        "display_name": "Tsinghua University",
                        "country_code": "CN",
                    }
                ],
                "countries": ["CN"],
            },
        ],
    }


# =============================================================================
# 1. Pure Helpers: Abstract Reconstruction, Filters & OpenAlex Work Parsing
# =============================================================================


class TestPureSearchHelpers:
    def test_reconstruct_abstract_ordering_and_cleaning(self) -> None:
        inv = {
            "<jats:p>Abstract:": [0],
            "Sulfide": [1, 7],
            "electrolytes": [2],
            "enable": [3],
            "low-pressure": [4],
            "solid-state": [5],
            "batteries.": [6],
            "interfaces</jats:p>": [8],
        }
        reconstructed = reconstruct_abstract(inv)
        assert reconstructed == (
            "Sulfide electrolytes enable low-pressure solid-state batteries. Sulfide interfaces"
        )
        assert reconstruct_abstract(None) is None
        assert reconstruct_abstract({}) is None

    def test_clean_abstract_text_strips_html_and_prefix(self) -> None:
        raw = "  <p><b>ABSTRACT:</b> Li<sub>6</sub>PS<sub>5</sub>Cl &amp; halide coatings.</p>  "
        assert clean_abstract_text(raw) == "Li6PS5Cl & halide coatings."
        assert clean_abstract_text("   ") is None

    def test_clean_title_text_preserves_leading_abstract_word(self) -> None:
        raw = "  <i>Abstract</i> Models for Li<sub>6</sub>PS<sub>5</sub>Cl &amp; Solid Electrolytes  "
        assert clean_title_text(raw) == "Abstract Models for Li6PS5Cl & Solid Electrolytes"
        assert clean_title_text("   ") is None

    def test_parse_openalex_work_preserves_abstract_prefix_in_title(self) -> None:
        work = _sample_openalex_work(
            title="Abstract Interpretation of Solid-State Battery Impedance Spectra"
        )
        paper = parse_openalex_work(work)
        assert paper is not None
        assert paper.title == "Abstract Interpretation of Solid-State Battery Impedance Spectra"

    def test_parse_openalex_work_catches_validation_error_for_pre_1900_year(self) -> None:
        bad_work = _sample_openalex_work(work_id="https://openalex.org/W_OLD", year=1885)
        assert parse_openalex_work(bad_work) is None

    def test_venue_matches_any_journal_rejects_partial_substring_false_matches(self) -> None:
        # "Nature" must NOT match "Nature Energy" or "Nature Communications", and vice versa
        assert _venue_matches_any_journal("Nature Energy", ["Nature"]) is False
        assert _venue_matches_any_journal("Nature Communications", ["Nature"]) is False
        assert _venue_matches_any_journal("Nature", ["Nature Energy"]) is False
        assert _venue_matches_any_journal("Science Advances", ["Science"]) is False
        assert _venue_matches_any_journal("Advanced Materials Interfaces", ["Advanced Materials"]) is False
        # Exact & punctuation/article/city-qualifier matches still succeed
        assert _venue_matches_any_journal("Nature", ["Nature"]) is True
        assert _venue_matches_any_journal("Nature (London)", ["Nature"]) is True
        assert _venue_matches_any_journal("Nature Energy", ["Nature Energy"]) is True
        assert _venue_matches_any_journal(
            "Energy and Environmental Science", ["Energy & Environmental Science"]
        ) is True
        assert _venue_matches_any_journal(
            "The Journal of Physical Chemistry Letters", ["Journal of Physical Chemistry Letters"]
        ) is True
        assert _venue_matches_any_journal(None, ["Nature"]) is False

    def test_build_year_filter_variants(self) -> None:
        assert build_year_filter(2020, 2026) == "publication_year:2020-2026"
        assert build_year_filter(2024, 2024) == "publication_year:2024"
        assert build_year_filter(2021, None) == "publication_year:2021-"
        assert build_year_filter(None, 2025) == "publication_year:-2025"
        assert build_year_filter(None, None) is None
        with pytest.raises(ValueError, match="year_from"):
            build_year_filter(2026, 2020)

    def test_build_openalex_filter_combines_year_and_source_ids(self) -> None:
        f = build_openalex_filter(
            year_from=2020,
            year_to=2026,
            source_ids=["S137773608", "https://openalex.org/S4210172589", "S137773608"],
        )
        assert f == "publication_year:2020-2026,primary_location.source.id:S137773608|S4210172589"
        assert build_openalex_filter() is None

    def test_extract_oa_pdf_url_priority(self) -> None:
        # 1. Prefers best_oa_location.pdf_url
        w1 = _sample_openalex_work(
            best_oa_pdf="https://cdn.example.org/best.pdf",
            primary_pdf="https://cdn.example.org/primary.pdf",
            oa_url="https://cdn.example.org/landing",
        )
        assert extract_oa_pdf_url(w1) == "https://cdn.example.org/best.pdf"

        # 2. Falls back to primary_location.pdf_url
        w2 = _sample_openalex_work(
            best_oa_pdf=None,
            primary_pdf="https://cdn.example.org/primary.pdf",
            oa_url="https://cdn.example.org/landing",
        )
        assert extract_oa_pdf_url(w2) == "https://cdn.example.org/primary.pdf"

        # 3. Falls back to locations[*].pdf_url
        w3 = _sample_openalex_work(best_oa_pdf=None, primary_pdf=None, oa_url="https://cdn.example.org/oa")
        w3["locations"] = [
            {"pdf_url": None, "is_oa": False},
            {"pdf_url": "https://repo.example.org/preprint.pdf", "is_oa": True},
        ]
        assert extract_oa_pdf_url(w3) == "https://repo.example.org/preprint.pdf"

        # 4. Falls back to open_access.oa_url
        w4 = _sample_openalex_work(best_oa_pdf=None, primary_pdf=None, oa_url="https://repo.example.org/oa-page")
        w4["locations"] = []
        assert extract_oa_pdf_url(w4) == "https://repo.example.org/oa-page"

    def test_parse_openalex_work_extracts_lab_metadata_and_pi(self) -> None:
        work = _sample_openalex_work()
        paper = parse_openalex_work(work)
        assert paper is not None
        assert paper.paper_id == "W4391234567"
        assert paper.title.startswith("In-Situ Gel Polymer Electrolyte")
        assert paper.authors == ["Wei Zhang", "Sarah Chen", "Qiang Zhang"]
        assert paper.last_author_pi == "Qiang Zhang"
        assert paper.institutions == ["Tsinghua University", "Massachusetts Institute of Technology"]
        assert paper.countries == ["CN", "US"]
        assert paper.year == 2025
        assert paper.venue == "Nature Energy"
        assert paper.source_id == "S137773608"
        assert paper.doi == "10.1038/s41560-025-01234-5"
        assert paper.citation_count == 87
        assert paper.open_access_pdf_url == "https://example.org/papers/qse_2025.pdf"
        assert paper.landing_page_url == "https://www.nature.com/articles/s41560-025-01234-5"
        assert paper.source_api == "openalex"
        assert paper.abstract is not None and "NCM811" in paper.abstract

    def test_top_battery_journals_constant_nonempty(self) -> None:
        assert "Nature Energy" in TOP_BATTERY_JOURNALS
        assert "Joule" in TOP_BATTERY_JOURNALS
        assert "Electrochimica Acta" in TOP_BATTERY_JOURNALS


# =============================================================================
# 2. Session DOI & Title Deduplication
# =============================================================================


class TestSessionDeduplicator:
    def test_deduplicates_normalized_dois_and_titles(self) -> None:
        dedup = SessionDeduplicator(
            exclude_dois=["https://doi.org/10.1038/S41560-024-00001-X"],
            exclude_titles=["Low-Pressure Sulfide All-Solid-State Battery!"],
        )
        assert normalize_title_key("Low-Pressure Sulfide All-Solid-State Battery!") == (
            "lowpressuresulfideallsolidstatebattery"
        )

        p_dup_doi = PaperRecord(
            paper_id="W1",
            title="Completely Different Title",
            doi="10.1038/s41560-024-00001-x",
        )
        p_dup_title = PaperRecord(
            paper_id="W2",
            title="low pressure sulfide all solid state battery",
            doi="10.1016/j.joule.2025.01.002",
        )
        p_unique = PaperRecord(
            paper_id="W3",
            title="Sub-Zero Poly(DOL) Quasi-Solid Electrolyte",
            doi="10.1016/j.electacta.2026.01.010",
        )
        p_repeat_in_batch = PaperRecord(
            paper_id="W4",
            title="Sub-Zero Poly(DOL) Quasi-Solid Electrolyte.",
            doi=None,
        )

        unique, skipped = dedup.filter_unique([p_dup_doi, p_dup_title, p_unique, p_repeat_in_batch])
        assert [p.paper_id for p in unique] == ["W3"]
        assert skipped == 3


# =============================================================================
# 3. Server-Side Journal Source ID Lookup & Local Fallback
# =============================================================================


class TestJournalSourceResolution:
    def test_resolve_journals_prefers_exact_match_and_caches(self) -> None:
        mock_session = MagicMock(spec=requests.Session)

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            assert url == OPENALEX_SOURCES_URL
            q = (params or {}).get("search", "")
            if q == "Nature Energy":
                return _make_response(
                    200,
                    {
                        "results": [
                            {"id": "https://openalex.org/S999", "display_name": "Nature Energy Reviews"},
                            {"id": "https://openalex.org/S137773608", "display_name": "Nature Energy"},
                        ]
                    },
                )
            if q == "Joule":
                return _make_response(
                    200,
                    {
                        "results": [
                            {"id": "https://openalex.org/S4210172589", "display_name": "Joule"},
                        ]
                    },
                )
            return _make_response(200, {"results": []})

        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(session=mock_session, mailto="scout@example.org")

        res1 = client.resolve_journals(["Nature Energy", "Joule", "Nonexistent Battery Journal"])
        assert res1.resolved == {
            "Nature Energy": "S137773608",
            "Joule": "S4210172589",
        }
        assert res1.unresolved == ["Nonexistent Battery Journal"]
        assert mock_session.get.call_count == 3

        # Second call should hit cache with zero additional HTTP requests
        res2 = client.resolve_journals(["Nature Energy", "Joule"])
        assert res2.resolved == {
            "Nature Energy": "S137773608",
            "Joule": "S4210172589",
        }
        assert mock_session.get.call_count == 3

    def test_search_applies_source_id_and_year_filters_server_side(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        captured_works_params: List[Dict[str, Any]] = []

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            params = params or {}
            if url == OPENALEX_SOURCES_URL:
                if params.get("search") == "Nature Energy":
                    return _make_response(
                        200, {"results": [{"id": "https://openalex.org/S137773608", "display_name": "Nature Energy"}]}
                    )
                if params.get("search") == "Electrochimica Acta":
                    return _make_response(
                        200,
                        {"results": [{"id": "https://openalex.org/S198765", "display_name": "Electrochimica Acta"}]},
                    )
            if url == OPENALEX_WORKS_URL:
                captured_works_params.append(dict(params))
                return _make_response(
                    200,
                    {
                        "meta": {"count": 1, "next_cursor": None},
                        "results": [_sample_openalex_work()],
                    },
                )
            raise AssertionError(f"Unexpected GET {url}")

        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(session=mock_session, mailto="lab@example.edu", openalex_api_key="")

        cfg = SearchQueryConfig(
            keywords="in-situ gel polymer electrolyte",
            journal_filter=["Nature Energy", "Electrochimica Acta"],
            year_from=2020,
            year_to=2026,
            max_papers=50,
        )
        result = client.search_papers(cfg, backfill_abstracts=False)

        assert len(result.papers) == 1
        assert result.next_cursor is None
        assert result.resolved_sources == {
            "Nature Energy": "S137773608",
            "Electrochimica Acta": "S198765",
        }
        assert len(captured_works_params) == 1
        wp = captured_works_params[0]
        assert wp["search"] == "in-situ gel polymer electrolyte"
        assert wp["per-page"] == 50
        assert wp["page"] == 1
        assert "cursor" not in wp
        assert wp["mailto"] == "lab@example.edu"
        assert wp["filter"] == "publication_year:2020-2026,primary_location.source.id:S137773608|S198765"

    def test_local_journal_fallback_when_source_lookup_fails(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        captured_works_params: List[Dict[str, Any]] = []

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            params = params or {}
            if url == OPENALEX_SOURCES_URL:
                return _make_response(200, {"results": []})
            if url == OPENALEX_WORKS_URL:
                captured_works_params.append(dict(params))
                return _make_response(
                    200,
                    {
                        "meta": {"count": 2, "next_cursor": None},
                        "results": [
                            _sample_openalex_work(
                                work_id="https://openalex.org/W10",
                                title="Paper in Target Journal",
                                doi="10.1016/j.electacta.2025.001",
                                venue="Electrochimica Acta",
                            ),
                            _sample_openalex_work(
                                work_id="https://openalex.org/W11",
                                title="Paper in Other Journal",
                                doi="10.1016/j.other.2025.002",
                                venue="Journal of Unrelated Chemistry",
                            ),
                        ],
                    },
                )
            raise AssertionError(f"Unexpected GET {url}")

        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(session=mock_session)

        result = client.search_papers(
            "gel polymer electrolyte",
            journal_filter=["Electrochimica Acta"],
            backfill_abstracts=False,
        )
        assert result.resolved_sources == {}
        assert result.unresolved_journals == ["Electrochimica Acta"]
        assert "filter" not in captured_works_params[0]
        assert [p.paper_id for p in result.papers] == ["W10"]


# =============================================================================
# 4. Cursor Pagination & Cross-Page Session Deduplication
# =============================================================================


class TestCursorPagination:
    def test_cursor_pagination_fetches_multiple_pages_and_deduplicates(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        seen_cursors: List[str] = []
        seen_per_pages: List[int] = []

        page1_works = [
            _sample_openalex_work(
                work_id="https://openalex.org/W101",
                title="Argyrodite Interface Engineering 1",
                doi="10.1038/s41560-025-00101-1",
            ),
            _sample_openalex_work(
                work_id="https://openalex.org/W102",
                title="Argyrodite Interface Engineering 2",
                doi="10.1038/s41560-025-00102-2",
            ),
        ]
        page2_works = [
            # Duplicate of W102 by DOI (different wrapper/case)
            _sample_openalex_work(
                work_id="https://openalex.org/W102_DUP",
                title="Argyrodite Interface Engineering 2 (Preprint)",
                doi="10.1038/S41560-025-00102-2",
            ),
            _sample_openalex_work(
                work_id="https://openalex.org/W103",
                title="Halide Catholyte Composite 3",
                doi="10.1038/s41560-025-00103-3",
            ),
            _sample_openalex_work(
                work_id="https://openalex.org/W104",
                title="Halide Catholyte Composite 4",
                doi="10.1038/s41560-025-00104-4",
            ),
        ]

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            params = params or {}
            assert url == OPENALEX_WORKS_URL
            assert "page" not in params
            assert params.get("api_key") == "test-oa-key"
            seen_per_pages.append(params["per-page"])
            cur = params["cursor"]
            seen_cursors.append(cur)
            if cur == "*":
                return _make_response(
                    200,
                    {"meta": {"count": 420, "next_cursor": "CURSOR_PAGE_2"}, "results": page1_works},
                )
            if cur == "CURSOR_PAGE_2":
                return _make_response(
                    200,
                    {"meta": {"count": 420, "next_cursor": "CURSOR_PAGE_3"}, "results": page2_works},
                )
            raise AssertionError(f"Unexpected cursor {cur}")

        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(session=mock_session, openalex_api_key="test-oa-key")

        result = client.search_papers(
            "argyrodite solid-state electrolyte",
            max_papers=3,
            sort="citations",
            backfill_abstracts=False,
        )

        assert seen_cursors == ["*", "CURSOR_PAGE_2"]
        assert seen_per_pages == [3, 1]
        assert result.total_available == 420
        assert result.next_cursor == "CURSOR_PAGE_3"
        assert result.duplicates_skipped == 1
        assert [p.paper_id for p in result.papers] == ["W101", "W102", "W103"]
        # Overflow paper W104 was not returned and must not be poisoned in the session deduplicator
        assert "10.1038/s41560-025-00104-4" not in client.deduplicator.seen_dois

    def test_fetch_openalex_page_resumes_from_explicit_cursor(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        captured: Dict[str, Any] = {}

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            captured.update(params or {})
            return _make_response(
                200,
                {
                    "meta": {"count": 1000, "next_cursor": "NEXT_CUR_99"},
                    "results": [_sample_openalex_work(work_id="https://openalex.org/W500", doi="10.1002/aenm.500")],
                },
            )

        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(session=mock_session, openalex_api_key="")

        page = client.fetch_openalex_page(
            "quasi-solid electrolyte",
            cursor="SAVED_CUR_42",
            per_page=200,
            sort="date",
            backfill_abstracts=False,
        )
        assert captured["cursor"] == "SAVED_CUR_42"
        assert "page" not in captured
        assert captured["per-page"] == 200
        assert captured["sort"] == "publication_date:desc"
        assert page.next_cursor == "NEXT_CUR_99"
        assert [p.paper_id for p in page.papers] == ["W500"]

    def test_search_papers_keyless_resumes_explicit_non_default_cursor(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        seen_params: List[Dict[str, Any]] = []

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            params = dict(params or {})
            seen_params.append(params)
            return _make_response(
                200,
                {
                    "meta": {"count": 500, "next_cursor": "SAVED_CUR_NEXT"},
                    "results": [
                        _sample_openalex_work(
                            work_id="https://openalex.org/W501",
                            title="Explicit Cursor Resumed Study",
                            doi="10.1002/aenm.501",
                        )
                    ],
                },
            )

        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(session=mock_session, openalex_api_key="")
        result = client.search_papers(
            "quasi-solid electrolyte",
            max_papers=1,
            cursor="SAVED_CUR_42",
            backfill_abstracts=False,
        )
        assert len(seen_params) == 1
        assert seen_params[0]["cursor"] == "SAVED_CUR_42"
        assert "page" not in seen_params[0]
        assert result.next_cursor == "SAVED_CUR_NEXT"
        assert [p.paper_id for p in result.papers] == ["W501"]

    def test_keyless_pagination_duplicate_top_up_uses_constant_per_page_without_cursor(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        captured_calls: List[Dict[str, Any]] = []

        # Build 100 works where items 48, 49, 50 duplicate earlier DOIs on Page 1 -> triggers Page 2 top-up of 3
        page1_works = [
            _sample_openalex_work(
                work_id=f"https://openalex.org/W{i:03d}",
                title=f"Solid-State Lithium Battery Study {i}",
                doi=f"10.1038/s41560-025-{i:04d}",
            )
            for i in range(1, 48)
        ] + [
            _sample_openalex_work(
                work_id=f"https://openalex.org/W_DUP_{j}",
                title=f"Solid-State Lithium Battery Study {j} (Preprint)",
                doi=f"10.1038/S41560-025-{j:04d}",
            )
            for j in (1, 2, 3)
        ]
        page2_works = [
            _sample_openalex_work(
                work_id=f"https://openalex.org/W{i:03d}",
                title=f"Solid-State Lithium Battery Study {i}",
                doi=f"10.1038/s41560-025-{i:04d}",
            )
            for i in range(51, 101)
        ]

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            assert url == OPENALEX_WORKS_URL
            p = dict(params or {})
            captured_calls.append(p)
            assert "cursor" not in p
            assert "api_key" not in p
            page_num = int(p["page"])
            if page_num == 1:
                return _make_response(
                    200,
                    {"meta": {"count": 5000, "page": 1, "per_page": 50}, "results": page1_works},
                )
            if page_num == 2:
                return _make_response(
                    200,
                    {"meta": {"count": 5000, "page": 2, "per_page": 50}, "results": page2_works},
                )
            raise AssertionError(f"Unexpected page {page_num}")

        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(session=mock_session, openalex_api_key="")
        result = client.search_papers(
            "all solid state lithium ion battery",
            year_from=2020,
            year_to=2026,
            require_abstract=True,
            max_papers=50,
            backfill_abstracts=False,
        )

        assert [(c["page"], c["per-page"]) for c in captured_calls] == [(1, 50), (2, 50)]
        assert len(result.papers) == 50
        assert result.papers[0].paper_id == "W001"
        assert result.papers[46].paper_id == "W047"
        assert result.papers[47].paper_id == "W051"
        assert result.papers[49].paper_id == "W053"
        assert result.duplicates_skipped == 3
        assert result.next_cursor is None
        assert result.warnings == []
        # Overflow items from Page 2 (W054..W100) must not be registered in deduplicator
        assert "10.1038/s41560-025-0054" not in client.deduplicator.seen_dois

    def test_keyless_pagination_over_200_papers_keeps_constant_per_page_without_cursor(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        captured_calls: List[Dict[str, Any]] = []

        all_works = [
            _sample_openalex_work(
                work_id=f"https://openalex.org/W{i:04d}",
                title=f"Keyless Multi-Page Paper {i}",
                doi=f"10.1016/j.joule.2025.{i:05d}",
            )
            for i in range(1, 501)
        ]

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            assert url == OPENALEX_WORKS_URL
            p = dict(params or {})
            captured_calls.append(p)
            assert "cursor" not in p
            assert "api_key" not in p
            page_num = int(p["page"])
            pp = int(p["per-page"])
            offset = (page_num - 1) * pp
            batch = all_works[offset : offset + pp]
            return _make_response(
                200,
                {
                    "meta": {"count": len(all_works), "page": page_num, "per_page": pp},
                    "results": batch,
                },
            )

        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(session=mock_session, openalex_api_key="")
        result = client.search_papers("solid electrolyte", max_papers=250, backfill_abstracts=False)

        assert [(c["page"], c["per-page"]) for c in captured_calls] == [(1, 200), (2, 200)]
        assert len(result.papers) == 250
        assert result.papers[0].paper_id == "W0001"
        assert result.papers[199].paper_id == "W0200"
        assert result.papers[200].paper_id == "W0201"
        assert result.papers[249].paper_id == "W0250"
        assert result.next_cursor is None
        assert result.warnings == []
        # Overflow items from Page 2 (W0251..W0400) must not poison deduplicator
        assert "10.1016/j.joule.2025.00251" not in client.deduplicator.seen_dois

    def test_keyless_pagination_respects_10000_result_ceiling(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        requested_pages: List[int] = []

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            assert url == OPENALEX_WORKS_URL
            p = dict(params or {})
            assert "cursor" not in p
            page_num = int(p["page"])
            pp = int(p["per-page"])
            assert page_num * pp <= OPENALEX_MAX_PAGE_OFFSET
            requested_pages.append(page_num)
            offset = (page_num - 1) * pp
            # Return 200 lightweight works per page (using local journal fallback so only 10 match per page)
            batch = [
                _sample_openalex_work(
                    work_id=f"https://openalex.org/W{offset + i:06d}",
                    title=f"Deep Sweep Paper {offset + i}",
                    doi=f"10.1016/j.jpowsour.2025.{offset + i:06d}",
                    venue="Unmatched Journal" if i > 0 else "Target Niche Journal",
                )
                for i in range(pp)
            ]
            return _make_response(
                200,
                {"meta": {"count": 25000, "page": page_num, "per_page": pp}, "results": batch},
            )

        def fake_get_router(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            if url == OPENALEX_SOURCES_URL:
                return _make_response(200, {"results": []})
            return fake_get(url, params=params, **kwargs)

        mock_session.get.side_effect = fake_get_router
        client = FrontierSearchClient(session=mock_session, openalex_api_key="")
        result = client.search_papers(
            "solid electrolyte",
            journal_filter=["Target Niche Journal"],
            max_papers=100,
            per_page=200,
            max_pages=60,
            backfill_abstracts=False,
        )

        # Stops cleanly at page 50 (50 * 200 == 10,000) and never requests page 51
        assert requested_pages == list(range(1, 51))
        assert len(result.papers) == 50
        assert result.next_cursor is None
        assert result.warnings == []

    def test_openalex_401_records_concise_plain_language_warning_without_raw_url(self) -> None:
        # 1. Keyless explicit-cursor search hits HTTP 401 on Page 2: preserves Page 1 and logs readable warning
        mock_session = MagicMock(spec=requests.Session)
        resp_401 = MagicMock(spec=requests.Response)
        resp_401.status_code = 401
        resp_401.headers = {}
        resp_401.json.return_value = {
            "error": "API key required for cursor paging",
            "message": "Paging past the first page with cursor= needs a free API key.",
        }
        giant_url = (
            "https://api.openalex.org/works?search=all+solid+state+lithium+ion+battery"
            "&per-page=3&cursor=IlsxMTQuMjM0NTY3ODkwMTIzNCwgJ2h0dHBzOi8vb3BlbmFsZXgub3JnL1cxMjM0NTY3OCddIg=="
            "&sort=relevance_score:desc&filter=publication_year:2020-2026,has_abstract:true"
        )
        resp_401.raise_for_status.side_effect = requests.HTTPError(
            f"401 Client Error: Unauthorized for url: {giant_url}",
            response=resp_401,
        )

        def fake_get_page2_401(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            cur = (params or {}).get("cursor")
            if cur == "START_CURSOR":
                return _make_response(
                    200,
                    {
                        "meta": {"count": 100, "next_cursor": "PAGE2_CURSOR"},
                        "results": [
                            _sample_openalex_work(
                                work_id="https://openalex.org/W801",
                                title="Page 1 Paper Before 401",
                                doi="10.1038/s41560-025-00801",
                            )
                        ],
                    },
                )
            return resp_401

        mock_session.get.side_effect = fake_get_page2_401
        keyless_client = FrontierSearchClient(session=mock_session, openalex_api_key="")
        res_keyless = keyless_client.search_papers(
            "all solid state lithium ion battery",
            max_papers=5,
            cursor="START_CURSOR",
            backfill_abstracts=False,
        )
        assert [p.paper_id for p in res_keyless.papers] == ["W801"]
        assert res_keyless.search_failed is False
        assert len(res_keyless.warnings) == 1
        warn = res_keyless.warnings[0]
        assert "unauthorized" in warn.lower()
        assert "401" in warn
        assert "OPENALEX_API_KEY" in warn
        assert "https://api.openalex.org/works" not in warn
        assert "IlsxMTQu" not in warn

        # 2. Invalid custom OPENALEX_API_KEY hits HTTP 401 on Page 1: readable warning and no secret leak
        mock_session_keyed = MagicMock(spec=requests.Session)
        secret_key = "oa-super-secret-invalid-key-999"
        resp_401_keyed = MagicMock(spec=requests.Response)
        resp_401_keyed.status_code = 401
        resp_401_keyed.headers = {}
        resp_401_keyed.json.return_value = {"error": "Invalid API key"}
        resp_401_keyed.raise_for_status.side_effect = requests.HTTPError(
            f"401 Client Error: Unauthorized for url: https://api.openalex.org/works?api_key={secret_key}&cursor=*",
            response=resp_401_keyed,
        )
        mock_session_keyed.get.return_value = resp_401_keyed

        keyed_client = FrontierSearchClient(session=mock_session_keyed, openalex_api_key=secret_key)
        res_keyed = keyed_client.search_papers(
            "solid electrolyte",
            max_papers=10,
            backfill_abstracts=False,
            allow_s2_search_fallback=False,
            allow_epmc_search_fallback=False,
        )
        assert res_keyed.papers == []
        assert res_keyed.search_failed is True
        assert res_keyed.next_cursor is None
        assert len(res_keyed.warnings) == 1
        warn_keyed = res_keyed.warnings[0]
        assert "unauthorized" in warn_keyed.lower()
        assert "401" in warn_keyed
        assert "OPENALEX_API_KEY" in warn_keyed
        assert secret_key not in warn_keyed
        assert "https://api.openalex.org/works" not in warn_keyed


# =============================================================================
# 5. Semantic Scholar & Europe PMC Abstract Backfill + Search Fallback
# =============================================================================


class TestAbstractBackfillAndFallback:
    def test_backfill_uses_semantic_scholar_then_europepmc_for_remaining(self) -> None:
        mock_session = MagicMock(spec=requests.Session)

        # Paper 1 already has a full abstract -> should NOT be queried
        w_full = _sample_openalex_work(
            work_id="https://openalex.org/W201",
            title="Full Abstract Paper",
            doi="10.1038/s41560-025-201",
        )
        # Paper 2 missing abstract & OA PDF -> recovered by Semantic Scholar batch
        w_need_s2 = _sample_openalex_work(
            work_id="https://openalex.org/W202",
            title="Missing Abstract Recovered by S2",
            doi="10.1016/j.joule.2025.202",
            abstract_inverted_index={},
            best_oa_pdf=None,
            primary_pdf=None,
            oa_url=None,
        )
        # Paper 3 short abstract -> S2 returns None -> recovered by Europe PMC
        w_need_epmc = _sample_openalex_work(
            work_id="https://openalex.org/W203",
            title="Short Abstract Recovered by Europe PMC",
            doi="10.1039/D5EE00203A",
            abstract_inverted_index={"Brief": [0], "summary.": [1]},
        )

        s2_abstract = (
            "In-situ thermally polymerized fluorinated gel electrolyte enables 4.5 V NCM811||Li pouch "
            "cells at 3.8 mAh/cm2 areal loading and lean E/C of 2.6 g/Ah over 350 cycles at room temperature. "
            "Spectroscopic analysis confirms a fluorinated inorganic-rich solid electrolyte interphase that "
            "suppresses dendritic lithium plating, minimizes transition-metal dissolution, and maintains "
            "88% capacity retention under practical multi-layer pouch cycling conditions without leakage."
        )
        epmc_abstract = (
            "<p>A low-stack-pressure halide-coated Li6PS5Cl composite cathode achieves stable cycling "
            "at 1.5 MPa stack pressure with 35 um solid electrolyte membrane and 4.0 mAh/cm2 loading. "
            "Cryogenic microscopy and impedance spectroscopy demonstrate rapid Li+ transport across "
            "the stabilized cathode interface, delivering 85% retention over 500 cycles at 25 C.</p>"
        )

        captured_s2_ids: List[str] = []
        captured_epmc_queries: List[str] = []

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            params = params or {}
            if url == OPENALEX_WORKS_URL:
                return _make_response(
                    200,
                    {"meta": {"count": 3, "next_cursor": None}, "results": [w_full, w_need_s2, w_need_epmc]},
                )
            if url == EUROPEPMC_SEARCH_URL:
                captured_epmc_queries.append(params.get("query", ""))
                return _make_response(
                    200,
                    {"resultList": {"result": [{"abstractText": epmc_abstract}]}},
                )
            raise AssertionError(f"Unexpected GET {url}")

        def fake_post(url: str, json: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            assert url == f"{SEMANTIC_SCHOLAR_BASE_URL}/paper/batch"
            ids = (json or {}).get("ids", [])
            captured_s2_ids.extend(ids)
            return _make_response(
                200,
                [
                    {
                        "externalIds": {"DOI": "10.1016/j.joule.2025.202"},
                        "abstract": s2_abstract,
                        "openAccessPdf": {"url": "https://s2.example.org/202.pdf"},
                    },
                    None,  # W203 not found in S2
                ],
            )

        mock_session.get.side_effect = fake_get
        mock_session.post.side_effect = fake_post

        client = FrontierSearchClient(session=mock_session, s2_api_key="test-s2-key")
        result = client.search_papers("lithium solid electrolyte", max_papers=10, backfill_abstracts=True)

        assert captured_s2_ids == ["DOI:10.1016/j.joule.2025.202", "DOI:10.1039/d5ee00203a"]
        assert len(captured_epmc_queries) == 1
        assert "10.1039/d5ee00203a" in captured_epmc_queries[0]
        assert result.backfilled_s2_count == 1
        assert result.backfilled_epmc_count == 1

        by_id = {p.paper_id: p for p in result.papers}
        assert by_id["W202"].abstract == s2_abstract
        assert by_id["W202"].open_access_pdf_url == "https://s2.example.org/202.pdf"
        assert by_id["W203"].abstract is not None
        assert "<p>" not in by_id["W203"].abstract
        assert "Li6PS5Cl" in by_id["W203"].abstract

    def test_backfill_gracefully_handles_s2_429_and_uses_europepmc(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        mock_session.post.return_value = _make_response(429, {"message": "Too Many Requests"})
        mock_session.get.return_value = _make_response(
            200,
            {
                "resultList": {
                    "result": [
                        {
                            "abstractText": (
                                "Recovered abstract from Europe PMC describing an in-situ gel polymer "
                                "electrolyte with 18 wt% plasticizer and -40 C operation in NCM811 cells."
                            )
                        }
                    ]
                }
            },
        )

        client = FrontierSearchClient(session=mock_session)
        paper = PaperRecord(
            paper_id="W301",
            title="Cold-Temperature QSE",
            doi="10.1039/D4TA00301X",
            abstract=None,
        )

        warnings: List[str] = []
        with patch("scouting.search.time.sleep"):
            s2_count, epmc_count = client.backfill_missing_abstracts([paper], warnings=warnings)
        assert s2_count == 0
        assert epmc_count == 1
        assert paper.abstract is not None and "Europe PMC" in paper.abstract
        assert mock_session.post.call_count == 4
        assert any("Semantic Scholar" in w and "429" in w for w in warnings)

    def test_semantic_scholar_search_fallback_when_openalex_fails(self) -> None:
        mock_session = MagicMock(spec=requests.Session)

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            if url == OPENALEX_WORKS_URL:
                raise requests.ConnectionError("OpenAlex unreachable")
            if url == f"{SEMANTIC_SCHOLAR_BASE_URL}/paper/search":
                return _make_response(
                    200,
                    {
                        "total": 1,
                        "data": [
                            {
                                "paperId": "s2_abc123",
                                "title": "Fluorinated Gel Electrolyte for Li-Metal Pouch Cells",
                                "abstract": (
                                    "A non-flammable fluorinated gel polymer electrolyte achieves 99.6% "
                                    "Coulombic efficiency and stable cycling under 3.5 mAh/cm2 loading."
                                ),
                                "year": 2025,
                                "venue": "Joule",
                                "citationCount": 31,
                                "authors": [{"name": "Alice Wu"}, {"name": "Bob Li"}],
                                "externalIds": {"DOI": "10.1016/j.joule.2025.099"},
                                "openAccessPdf": {"url": "https://s2.example.org/abc123.pdf"},
                            }
                        ],
                    },
                )
            raise AssertionError(f"Unexpected GET {url}")

        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(session=mock_session)

        result = client.search_papers(
            "fluorinated gel electrolyte",
            year_from=2023,
            year_to=2025,
            max_papers=10,
            backfill_abstracts=False,
        )
        assert result.source_api == "semantic_scholar"
        assert len(result.papers) == 1
        p = result.papers[0]
        assert p.paper_id == "s2_abc123"
        assert p.last_author_pi == "Bob Li"
        assert p.citation_count == 31
        assert p.open_access_pdf_url == "https://s2.example.org/abc123.pdf"
        assert p.source_api == "semantic_scholar"

    def test_polite_pool_headers_and_api_key_params(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        captured_kwargs: Dict[str, Any] = {}

        def fake_get(url: str, **kwargs: Any) -> MagicMock:
            captured_kwargs.update(kwargs)
            return _make_response(200, {"meta": {"count": 0, "next_cursor": None}, "results": []})

        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(
            session=mock_session,
            mailto="researcher@battery.org",
            openalex_api_key="oa-secret-key",
        )
        client.fetch_openalex_page("halide solid electrolyte", backfill_abstracts=False)

        assert captured_kwargs["params"]["mailto"] == "researcher@battery.org"
        assert captured_kwargs["params"]["api_key"] == "oa-secret-key"
        assert "mailto:researcher@battery.org" in captured_kwargs["headers"]["User-Agent"]

    def test_session_dedup_persists_across_calls_until_reset(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        work = _sample_openalex_work(work_id="https://openalex.org/W900", doi="10.1038/s41560-025-00900-1")
        mock_session.get.return_value = _make_response(
            200, {"meta": {"count": 1, "next_cursor": None}, "results": [work]}
        )

        client = FrontierSearchClient(session=mock_session)
        r1 = client.search_papers("solid electrolyte", backfill_abstracts=False)
        assert len(r1.papers) == 1
        assert r1.duplicates_skipped == 0

        # Second call in same session skips already-seen DOI/title
        r2 = client.search_papers("solid electrolyte", backfill_abstracts=False)
        assert len(r2.papers) == 0
        assert r2.duplicates_skipped == 1

        # After reset_session(), paper is returned again
        client.reset_session()
        r3 = client.search_papers("solid electrolyte", backfill_abstracts=False)
        assert len(r3.papers) == 1
        assert r3.duplicates_skipped == 0

    def test_s2_batch_backfill_chunks_over_250_dois(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        chunk_sizes: List[int] = []
        full_s2_abstract = (
            "Comprehensive abstract describing practical lithium metal cell assembly "
            "with high cathode loading 3.5 mAh/cm2, lean electrolyte 2.8 g/Ah, and "
            "stable room-temperature cycling across 300 cycles. Detailed electrochemical "
            "characterization confirms uniform lithium deposition, low interfacial resistance, "
            "and sustained Coulombic efficiency above 99.5% in single-layer and multi-layer "
            "pouch prototypes evaluated under realistic automotive testing protocols."
        )
        assert len(full_s2_abstract) >= DEFAULT_MIN_ABSTRACT_CHARS

        def fake_post(url: str, json: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            ids = (json or {}).get("ids", [])
            chunk_sizes.append(len(ids))
            assert kwargs["headers"]["x-api-key"] == "my-s2-key"
            return _make_response(
                200,
                [
                    {
                        "externalIds": {"DOI": item_id.replace("DOI:", "")},
                        "abstract": full_s2_abstract,
                    }
                    for item_id in ids
                ],
            )

        mock_session.post.side_effect = fake_post
        client = FrontierSearchClient(session=mock_session, s2_api_key="my-s2-key")
        papers = [
            PaperRecord(paper_id=f"W{i}", title=f"Paper {i}", doi=f"10.1016/j.jpowsour.2025.{i:04d}")
            for i in range(265)
        ]

        s2_filled, epmc_filled = client.backfill_missing_abstracts(papers)
        assert S2_BATCH_MAX_SIZE == 250
        assert chunk_sizes == [250, 15]
        assert s2_filled == 265
        assert epmc_filled == 0
        assert mock_session.get.call_count == 0


# =============================================================================
# 6. B-13 Hardening: OpenAlex Retries, Cursor Clamp, Batched/Capped EPMC & Validation
# =============================================================================


class TestSearchHardeningB13:
    def test_fetch_openalex_page_retries_429_with_retry_after_and_5xx_and_timeout(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        good_payload = {
            "meta": {"count": 1, "next_cursor": None},
            "results": [_sample_openalex_work(work_id="https://openalex.org/W777", doi="10.1038/s41560-025-777")],
        }
        mock_session.get.side_effect = [
            _make_response(429, {"message": "rate limited"}, headers={"Retry-After": "1.5"}),
            _make_response(503, {"message": "service unavailable"}),
            requests.ReadTimeout("read timed out"),
            _make_response(200, good_payload),
        ]

        sleeps: List[float] = []
        client = FrontierSearchClient(session=mock_session, max_retries=3, retry_backoff_seconds=0.5)
        with patch("scouting.search.time.sleep", side_effect=sleeps.append):
            page = client.fetch_openalex_page("sulfide electrolyte", backfill_abstracts=False)

        assert [p.paper_id for p in page.papers] == ["W777"]
        assert mock_session.get.call_count == 4
        # Attempt 0: Retry-After=1.5s; Attempt 1: 0.5 * 2^1 = 1.0s; Attempt 2: 0.5 * 2^2 = 2.0s
        assert sleeps == [1.5, 1.0, 2.0]

    def test_fetch_openalex_page_caps_excessive_retry_after_and_bounds_retries(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        mock_session.get.side_effect = [
            _make_response(429, {}, headers={"Retry-After": "3600"}),
            _make_response(502, {}),
            _make_response(504, {}),
        ]

        sleeps: List[float] = []
        client = FrontierSearchClient(session=mock_session, max_retries=2, retry_backoff_seconds=0.5)
        with patch("scouting.search.time.sleep", side_effect=sleeps.append):
            with pytest.raises(requests.HTTPError):
                client.fetch_openalex_page("halide electrolyte", backfill_abstracts=False)

        assert mock_session.get.call_count == 3
        assert sleeps == [OPENALEX_MAX_RETRY_DELAY_SECONDS, 1.0]

    def test_fetch_openalex_page_does_not_retry_non_retryable_4xx(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        mock_session.get.return_value = _make_response(400, {"message": "bad request"})

        client = FrontierSearchClient(session=mock_session, max_retries=3, retry_backoff_seconds=0.5)
        with patch("scouting.search.time.sleep") as mock_sleep:
            with pytest.raises(requests.HTTPError):
                client.fetch_openalex_page("bad query", backfill_abstracts=False)

        assert mock_session.get.call_count == 1
        assert mock_sleep.call_count == 0

    def test_resolve_journal_source_id_retries_transient_429_and_timeout(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        mock_session.get.side_effect = [
            _make_response(429, {}, headers={"Retry-After": "0.25"}),
            requests.ConnectTimeout("connect timeout"),
            _make_response(
                200,
                {"results": [{"id": "https://openalex.org/S137773608", "display_name": "Nature Energy"}]},
            ),
        ]

        sleeps: List[float] = []
        client = FrontierSearchClient(session=mock_session, max_retries=3, retry_backoff_seconds=0.5)
        with patch("scouting.search.time.sleep", side_effect=sleeps.append):
            resolved = client.resolve_journal_source_id("Nature Energy")

        assert resolved == ("S137773608", "Nature Energy")
        assert mock_session.get.call_count == 3
        assert sleeps == [0.25, 1.0]

    def test_search_clamps_per_page_so_cursor_resume_never_drops_papers(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        all_works = [
            _sample_openalex_work(
                work_id=f"https://openalex.org/W{i:03d}",
                title=f"Solid-State Electrolyte Study {i}",
                doi=f"10.1038/s41560-025-{i:04d}",
            )
            for i in range(1, 121)
        ]
        requested_per_pages: List[int] = []

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            params = params or {}
            assert url == OPENALEX_WORKS_URL
            pp = int(params["per-page"])
            requested_per_pages.append(pp)
            cur = params["cursor"]
            offset = 0 if cur == "*" else int(cur.split(":")[1])
            batch = all_works[offset : offset + pp]
            next_offset = offset + len(batch)
            next_cur = f"OFFSET:{next_offset}" if next_offset < len(all_works) else None
            return _make_response(
                200,
                {"meta": {"count": len(all_works), "next_cursor": next_cur}, "results": batch},
            )

        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(session=mock_session, openalex_api_key="test-oa-key")

        # First batch of 50 papers
        r1 = client.search_papers("solid electrolyte", max_papers=50, backfill_abstracts=False)
        assert len(r1.papers) == 50
        assert r1.papers[0].paper_id == "W001"
        assert r1.papers[-1].paper_id == "W050"
        assert r1.next_cursor == "OFFSET:50"

        # Resume from cursor for next 50 papers -> must receive W051..W100 with zero dropped papers
        r2 = client.search_papers(
            "solid electrolyte",
            max_papers=50,
            cursor=r1.next_cursor or "*",
            backfill_abstracts=False,
        )
        assert len(r2.papers) == 50
        assert r2.papers[0].paper_id == "W051"
        assert r2.papers[-1].paper_id == "W100"
        assert requested_per_pages == [50, 50]

    def test_search_keeps_full_per_page_when_local_journal_fallback_is_active(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        captured_per_pages: List[int] = []

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            params = params or {}
            if url == OPENALEX_SOURCES_URL:
                return _make_response(200, {"results": []})
            if url == OPENALEX_WORKS_URL:
                captured_per_pages.append(int(params["per-page"]))
                return _make_response(200, {"meta": {"count": 0, "next_cursor": None}, "results": []})
            raise AssertionError(f"Unexpected GET {url}")

        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(session=mock_session, openalex_api_key="")
        client.search_papers(
            "solid electrolyte",
            journal_filter=["Unresolved Journal Name"],
            max_papers=25,
            backfill_abstracts=False,
        )
        assert captured_per_pages == [200]

    def test_fetch_openalex_page_skips_invalid_work_without_crashing_page(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        mock_session.get.return_value = _make_response(
            200,
            {
                "meta": {"count": 3, "next_cursor": None},
                "results": [
                    _sample_openalex_work(work_id="https://openalex.org/W_OK1", title="Valid Paper 1", doi="10.1000/ok1"),
                    _sample_openalex_work(work_id="https://openalex.org/W_BAD", title="Pre-1900 Paper", year=1875, doi="10.1000/bad"),
                    _sample_openalex_work(work_id="https://openalex.org/W_OK2", title="Valid Paper 2", doi="10.1000/ok2"),
                ],
            },
        )
        client = FrontierSearchClient(session=mock_session)
        page = client.fetch_openalex_page("battery", backfill_abstracts=False)
        assert [p.paper_id for p in page.papers] == ["W_OK1", "W_OK2"]

    def test_europepmc_backfill_is_batched_and_capped_on_s2_429(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        mock_session.post.return_value = _make_response(429, {"message": "Too Many Requests"})

        epmc_queries: List[str] = []

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            assert url == EUROPEPMC_SEARCH_URL
            q = (params or {}).get("query", "")
            epmc_queries.append(q)
            # Extract all quoted DOIs from the batched OR query and return matched abstracts
            import re as _re

            dois_in_query = _re.findall(r'DOI:"([^"]+)"', q)
            return _make_response(
                200,
                {
                    "resultList": {
                        "result": [
                            {
                                "doi": d,
                                "abstractText": (
                                    f"Recovered Europe PMC abstract for {d} detailing high-loading NCM811 "
                                    "lithium metal cells with 4.0 mAh/cm2 areal capacity and lean electrolyte."
                                ),
                            }
                            for d in dois_in_query
                        ]
                    }
                },
            )

        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(
            session=mock_session,
            max_epmc_backfill=25,
            epmc_batch_size=10,
        )
        papers = [
            PaperRecord(
                paper_id=f"W{i:03d}",
                title=f"Paper Missing Abstract {i}",
                doi=f"10.1016/j.jpowsour.2025.{i:04d}",
                abstract=None,
            )
            for i in range(60)
        ]

        warnings: List[str] = []
        with patch("scouting.search.time.sleep"):
            s2_filled, epmc_filled = client.backfill_missing_abstracts(papers, warnings=warnings)
        assert s2_filled == 0
        # Capped at 25 DOIs in batches of 10 -> exactly 3 HTTP GET requests (10 + 10 + 5)
        assert len(epmc_queries) == 3
        assert epmc_filled == 25
        assert all(p.abstract is not None and p.doi in p.abstract for p in papers[:25])
        assert all(p.abstract is None for p in papers[25:])
        assert any("Semantic Scholar" in w and "429" in w for w in warnings)
        assert any("Europe PMC" in w and "25" in w for w in warnings)

    def test_europepmc_backfill_stops_cleanly_on_rate_limit(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        mock_session.post.return_value = _make_response(429, {"message": "Too Many Requests"})
        mock_session.get.return_value = _make_response(429, {"message": "EPMC rate limit"})

        client = FrontierSearchClient(
            session=mock_session,
            max_epmc_backfill=50,
            epmc_batch_size=10,
        )
        papers = [
            PaperRecord(paper_id=f"W{i}", title=f"Paper {i}", doi=f"10.1000/epmc.{i}", abstract=None)
            for i in range(30)
        ]
        with patch("scouting.search.time.sleep"):
            s2_filled, epmc_filled = client.backfill_missing_abstracts(papers)
        assert s2_filled == 0
        assert epmc_filled == 0
        # Should abort after first failed batch instead of hammering Europe PMC
        assert mock_session.get.call_count == 1

    def test_search_papers_surfaces_epmc_cap_warning_in_result_warnings(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        works = [
            _sample_openalex_work(
                work_id=f"https://openalex.org/W{i:03d}",
                title=f"No Abstract Paper {i}",
                doi=f"10.1016/j.electacta.2025.{i:04d}",
                abstract_inverted_index={},
            )
            for i in range(12)
        ]
        mock_session.post.return_value = _make_response(429, {"message": "S2 429"})

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            if url == OPENALEX_WORKS_URL:
                return _make_response(200, {"meta": {"count": 12, "next_cursor": None}, "results": works})
            if url == EUROPEPMC_SEARCH_URL:
                return _make_response(200, {"resultList": {"result": []}})
            raise AssertionError(f"Unexpected GET {url}")

        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(session=mock_session, max_epmc_backfill=5, epmc_batch_size=5)
        with patch("scouting.search.time.sleep"):
            result = client.search_papers("solid electrolyte", max_papers=12, backfill_abstracts=True)
        assert isinstance(result.warnings, list)
        assert any("Semantic Scholar" in w and "429" in w for w in result.warnings)
        assert any("Europe PMC" in w and "5" in w for w in result.warnings)

    def test_s2_batch_backfill_maps_by_requested_doi_when_external_doi_differs(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        mock_session.post.return_value = _make_response(
            200,
            [
                {
                    "externalIds": {"DOI": "10.1038/canonical-alias-doi"},
                    "abstract": (
                        "Recovered abstract via S2 even when S2 canonical DOI differs from requested DOI "
                        "for a high-loading NCM811 pouch cell with 4.2 mAh/cm2 areal capacity over 400 cycles. "
                        "In-situ gel polymerization creates a dense, thermally stable cathode-electrolyte "
                        "interphase while maintaining lean electrolyte conditions below 2.8 g/Ah and high "
                        "ionic conductivity across a wide operating temperature window from -30 C to 60 C."
                    ),
                }
            ],
        )
        client = FrontierSearchClient(session=mock_session)
        paper = PaperRecord(
            paper_id="W_ALIAS",
            title="Alias DOI Paper",
            doi="10.1038/requested-preprint-doi",
            abstract=None,
        )
        s2_filled, epmc_filled = client.backfill_missing_abstracts([paper])
        assert s2_filled == 1
        assert epmc_filled == 0
        assert paper.abstract is not None and "canonical DOI differs" in paper.abstract
        assert mock_session.get.call_count == 0

    def test_search_clamps_second_page_per_page_when_max_papers_exceeds_200(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        requested_per_pages: List[int] = []

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            params = params or {}
            pp = int(params["per-page"])
            requested_per_pages.append(pp)
            cur = params["cursor"]
            offset = 0 if cur == "*" else int(cur.split(":")[1])
            batch = [
                _sample_openalex_work(
                    work_id=f"https://openalex.org/W{offset + i:04d}",
                    title=f"Multi-Page Paper {offset + i}",
                    doi=f"10.1016/j.joule.2025.{offset + i:05d}",
                )
                for i in range(pp)
            ]
            return _make_response(
                200,
                {
                    "meta": {"count": 500, "next_cursor": f"OFFSET:{offset + pp}"},
                    "results": batch,
                },
            )

        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(session=mock_session, openalex_api_key="test-oa-key")
        result = client.search_papers("solid electrolyte", max_papers=250, backfill_abstracts=False)
        assert len(result.papers) == 250
        assert requested_per_pages == [200, 50]
        assert result.next_cursor == "OFFSET:250"

    def test_s2_fallback_preserves_abstract_title_and_skips_invalid_year(self) -> None:
        mock_session = MagicMock(spec=requests.Session)

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            if url == OPENALEX_WORKS_URL:
                raise requests.ConnectionError("OpenAlex down")
            if url == f"{SEMANTIC_SCHOLAR_BASE_URL}/paper/search":
                return _make_response(
                    200,
                    {
                        "total": 2,
                        "data": [
                            {
                                "paperId": "s2_valid",
                                "title": "Abstract Perspectives on Lithium Metal Anodes",
                                "abstract": "Long enough abstract text for testing.",
                                "year": 2025,
                                "venue": "Nature",
                                "citationCount": 10,
                                "authors": [{"name": "Jane Doe"}],
                                "externalIds": {"DOI": "10.1038/s41586-025-0001"},
                            },
                            {
                                "paperId": "s2_bad_year",
                                "title": "Historical Paper",
                                "year": 1850,
                                "venue": "Nature",
                                "citationCount": 1,
                                "authors": [],
                                "externalIds": {},
                            },
                        ],
                    },
                )
            raise AssertionError(f"Unexpected GET {url}")

        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(session=mock_session)
        result = client.search_papers("lithium metal", journal_filter=["Nature"], backfill_abstracts=False)
        assert [p.paper_id for p in result.papers] == ["s2_valid"]
        assert result.papers[0].title == "Abstract Perspectives on Lithium Metal Anodes"


# =============================================================================
# 7. Option 2A & 2C: 400-Char Cutoff, S2 Retries & Warnings, 100/20 EPMC Cap,
#    and `has_abstract:true` Filter
# =============================================================================


class TestAbstractBackfillUpgradesAndFilter:
    def test_400_char_cutoff_upgrades_truncated_teasers_and_preserves_unupgradeable_ones(self) -> None:
        assert DEFAULT_MIN_ABSTRACT_CHARS == 400
        assert TRIAGE_MIN_ABSTRACT_CHARS == 20
        assert S2_BATCH_MAX_SIZE == 250
        assert DEFAULT_MAX_EPMC_BACKFILL == 100
        assert DEFAULT_EPMC_BATCH_SIZE == 20

        rsc_teaser_upgraded = (
            "A fluorinated in-situ gel polymer electrolyte suppresses lithium dendrites and improves "
            "cycling stability in high-voltage NCM811 cells at sub-zero temperatures, showing promise "
            "for safer lithium metal batteries in cold climates."
        )
        rsc_teaser_preserved = (
            "A halide-coated sulfide composite cathode lowers interfacial resistance and stabilizes "
            "solid-state lithium metal cycling under modest stack pressure, offering a simple route "
            "toward durable solid-state pouch cells."
        )
        full_existing = (
            "An all-solid-state sulfide battery incorporating an argyrodite Li6PS5Cl electrolyte membrane "
            "(32 um thick) and a halide-coated NCM811 composite cathode achieves 4.1 mAh/cm2 areal loading "
            "at 1.8 MPa stack pressure. Comprehensive synchrotron imaging and electrochemical impedance "
            "spectroscopy confirm minimal interfacial void formation over 500 cycles at 25 C, delivering "
            "86.4% capacity retention and 99.8% average Coulombic efficiency in practical pouch cells."
        )
        assert 200 <= len(rsc_teaser_upgraded) < 400
        assert 200 <= len(rsc_teaser_preserved) < 400
        assert len(full_existing) >= 400

        fuller_s2_text = (
            "A fluorinated in-situ gel polymer electrolyte is polymerized inside NCM811||Li pouch cells "
            "using a cyclic ether monomer and low-viscosity hydrofluoroether co-solvent at 16 wt% liquid "
            "plasticizer. At 3.9 mAh/cm2 cathode areal loading, N/P ratio 2.1, and lean electrolyte ratio "
            "2.5 g/Ah, the cells deliver 84.5% capacity retention after 420 cycles at 25 C and retain 76% "
            "of room-temperature discharge capacity at -40 C without thermal runaway during nail testing."
        )
        assert len(fuller_s2_text) > 400

        papers = [
            PaperRecord(
                paper_id="W_UPGRADE",
                title="Truncated RSC Teaser Upgraded by S2",
                doi="10.1039/d5ee01001a",
                abstract=rsc_teaser_upgraded,
            ),
            PaperRecord(
                paper_id="W_PRESERVE",
                title="Truncated Teaser Preserved When No Longer Text Exists",
                doi="10.1039/d5ee01002b",
                abstract=rsc_teaser_preserved,
            ),
            PaperRecord(
                paper_id="W_FULL",
                title="Already Full Abstract Paper",
                doi="10.1038/s41560-025-01003-c",
                abstract=full_existing,
            ),
        ]

        mock_session = MagicMock(spec=requests.Session)
        captured_s2_ids: List[str] = []
        captured_epmc_queries: List[str] = []

        def fake_post(url: str, json: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            ids = (json or {}).get("ids", [])
            captured_s2_ids.extend(ids)
            return _make_response(
                200,
                [
                    {"externalIds": {"DOI": "10.1039/d5ee01001a"}, "abstract": fuller_s2_text},
                    # Shorter snippet than existing 220-char teaser -> must NOT overwrite!
                    {"externalIds": {"DOI": "10.1039/d5ee01002b"}, "abstract": "Too short snippet."},
                ],
            )

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            assert url == EUROPEPMC_SEARCH_URL
            captured_epmc_queries.append((params or {}).get("query", ""))
            return _make_response(
                200,
                {"resultList": {"result": [{"doi": "10.1039/d5ee01002b", "abstractText": "Brief note."}]}},
            )

        mock_session.post.side_effect = fake_post
        mock_session.get.side_effect = fake_get

        client = FrontierSearchClient(session=mock_session)
        s2_filled, epmc_filled = client.backfill_missing_abstracts(papers)

        # Only the two <400-char papers are sent to S2; >=400-char W_FULL is untouched
        assert captured_s2_ids == ["DOI:10.1039/d5ee01001a", "DOI:10.1039/d5ee01002b"]
        # Only W_PRESERVE remains <400 chars after S2 and gets checked in Europe PMC
        assert len(captured_epmc_queries) == 1
        assert "10.1039/d5ee01002b" in captured_epmc_queries[0]
        assert "10.1039/d5ee01001a" not in captured_epmc_queries[0]
        assert s2_filled == 1
        assert epmc_filled == 0
        assert papers[0].abstract == fuller_s2_text
        assert papers[1].abstract == rsc_teaser_preserved
        assert len(papers[1].abstract) >= TRIAGE_MIN_ABSTRACT_CHARS
        assert papers[2].abstract == full_existing

    def test_s2_batch_retries_429_5xx_timeout_connection_and_honors_retry_after(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        recovered_abs = (
            "Recovered full abstract after transient Semantic Scholar retries detailing an in-situ "
            "quasi-solid gel polymer electrolyte tested in 4.0 mAh/cm2 NCM811||Li pouch cells with "
            "2.4 g/Ah lean electrolyte, 18 wt% plasticizer, and 88% capacity retention over 350 cycles "
            "at room temperature as well as verified discharge performance down to -30 C. Comprehensive "
            "post-mortem spectroscopy confirms a uniform fluorinated interphase suppressing dendrite growth."
        )
        assert len(recovered_abs) >= DEFAULT_MIN_ABSTRACT_CHARS
        mock_session.post.side_effect = [
            _make_response(429, {"message": "rate limited"}, headers={"Retry-After": "3"}),
            _make_response(503, {"message": "service unavailable"}),
            requests.ReadTimeout("s2 read timeout"),
            _make_response(
                200,
                [{"externalIds": {"DOI": "10.1039/d5ee09999z"}, "abstract": recovered_abs}],
            ),
        ]

        sleeps: List[float] = []
        warnings: List[str] = []
        client = FrontierSearchClient(session=mock_session)
        paper = PaperRecord(paper_id="W_RETRY", title="Retry Test Paper", doi="10.1039/d5ee09999z")

        with patch("scouting.search.time.sleep", side_effect=sleeps.append):
            s2_filled, epmc_filled = client.backfill_missing_abstracts([paper], warnings=warnings)

        assert s2_filled == 1
        assert epmc_filled == 0
        assert paper.abstract == recovered_abs
        assert mock_session.post.call_count == 4
        assert mock_session.get.call_count == 0
        # Attempt 0: Retry-After=3.0s; Attempt 1: 2.0 * 2^1 = 4.0s; Attempt 2: 2.0 * 2^2 = 8.0s
        assert sleeps == [3.0, 4.0, 8.0]
        assert warnings == []

        # Also verify ConnectionError retries cleanly and excessive Retry-After is capped
        mock_session2 = MagicMock(spec=requests.Session)
        mock_session2.post.side_effect = [
            requests.ConnectionError("transient reset"),
            _make_response(429, {}, headers={"Retry-After": "600"}),
            _make_response(
                200,
                [{"externalIds": {"DOI": "10.1039/d5ee09998y"}, "abstract": recovered_abs}],
            ),
        ]
        sleeps2: List[float] = []
        warnings2: List[str] = []
        client2 = FrontierSearchClient(session=mock_session2)
        paper2 = PaperRecord(paper_id="W_CONN", title="Conn Retry Paper", doi="10.1039/d5ee09998y")
        with patch("scouting.search.time.sleep", side_effect=sleeps2.append):
            s2_filled2, epmc_filled2 = client2.backfill_missing_abstracts([paper2], warnings=warnings2)

        assert s2_filled2 == 1
        assert epmc_filled2 == 0
        assert sleeps2 == [2.0, S2_MAX_RETRY_DELAY_SECONDS]
        assert warnings2 == []

    def test_s2_exhausted_retries_and_non_retryable_4xx_report_plain_english_warnings(self) -> None:
        # 1. Persistent 429 exhausts 3 retries with 2 -> 4 -> 8 s backoff and reports warning
        mock_session = MagicMock(spec=requests.Session)
        mock_session.post.return_value = _make_response(429, {"message": "Too Many Requests"})
        mock_session.get.return_value = _make_response(200, {"resultList": {"result": []}})

        sleeps: List[float] = []
        warnings: List[str] = []
        client = FrontierSearchClient(session=mock_session)
        paper = PaperRecord(paper_id="W_429", title="Persistent 429 Paper", doi="10.1016/j.joule.2025.429")

        with patch("scouting.search.time.sleep", side_effect=sleeps.append):
            s2_filled, epmc_filled = client.backfill_missing_abstracts([paper], warnings=warnings)

        assert s2_filled == 0
        assert epmc_filled == 0
        assert mock_session.post.call_count == 4
        assert sleeps == [2.0, 4.0, 8.0]
        assert len(warnings) == 1
        assert "Semantic Scholar" in warnings[0]
        assert "rate-limited" in warnings[0]
        assert "429" in warnings[0]

        # 2. Non-retryable HTTP 403 does not retry and still reports a clear warning
        mock_session_403 = MagicMock(spec=requests.Session)
        mock_session_403.post.return_value = _make_response(403, {"message": "Forbidden"})
        mock_session_403.get.return_value = _make_response(200, {"resultList": {"result": []}})
        sleeps_403: List[float] = []
        warnings_403: List[str] = []
        client_403 = FrontierSearchClient(session=mock_session_403)
        with patch("scouting.search.time.sleep", side_effect=sleeps_403.append):
            client_403.backfill_missing_abstracts([paper], warnings=warnings_403)

        assert mock_session_403.post.call_count == 1
        assert sleeps_403 == []
        assert any("Semantic Scholar" in w and "403" in w for w in warnings_403)

    def test_s2_multi_chunk_preserves_first_chunk_when_second_chunk_fails_after_retries(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        full_abs = (
            "Full recovered Semantic Scholar abstract covering high-loading NCM811 pouch cells "
            "with 4.0 mAh/cm2 cathode areal capacity, 2.5 g/Ah lean electrolyte, and 50 um lithium "
            "metal anode demonstrating 87% capacity retention over 400 cycles at 25 C. Electrochemical "
            "impedance spectroscopy and X-ray photoelectron spectroscopy verify stable cathode-electrolyte "
            "and anode-electrolyte interphases with negligible gas evolution during long-term cycling."
        )
        assert len(full_abs) >= DEFAULT_MIN_ABSTRACT_CHARS

        post_calls = 0

        def fake_post(url: str, json: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            nonlocal post_calls
            post_calls += 1
            ids = (json or {}).get("ids", [])
            if post_calls == 1:
                assert len(ids) == 250
                return _make_response(
                    200,
                    [
                        {"externalIds": {"DOI": item_id.replace("DOI:", "")}, "abstract": full_abs}
                        for item_id in ids
                    ],
                )
            # Chunk 2 fails persistently with HTTP 503
            return _make_response(503, {"message": "Service Unavailable"})

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            assert url == EUROPEPMC_SEARCH_URL
            import re as _re

            dois_in_query = _re.findall(r'DOI:"([^"]+)"', (params or {}).get("query", ""))
            return _make_response(
                200,
                {
                    "resultList": {
                        "result": [
                            {"doi": d, "abstractText": f"Europe PMC fallback abstract for {d}."}
                            for d in dois_in_query
                        ]
                    }
                },
            )

        mock_session.post.side_effect = fake_post
        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(session=mock_session)
        papers = [
            PaperRecord(
                paper_id=f"W_MC_{i:03d}",
                title=f"Multi-Chunk Paper {i}",
                doi=f"10.1016/j.joule.2025.{i:05d}",
                abstract=None,
            )
            for i in range(255)
        ]

        warnings: List[str] = []
        with patch("scouting.search.time.sleep"):
            s2_filled, epmc_filled = client.backfill_missing_abstracts(papers, warnings=warnings)

        # Chunk 1 (250) succeeded on attempt 1; chunk 2 (5) retried 3 times (4 calls) -> 5 total POSTs
        assert post_calls == 5
        assert s2_filled == 250
        assert epmc_filled == 5
        assert all(p.abstract == full_abs for p in papers[:250])
        assert all(p.abstract is not None and "Europe PMC fallback" in p.abstract for p in papers[250:])
        assert any("Semantic Scholar" in w and "503" in w for w in warnings)

    def test_default_epmc_cap_100_dois_in_batches_of_20_surfaces_both_warnings(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        mock_session.post.return_value = _make_response(429, {"message": "S2 rate limit"})

        batch_doi_counts: List[int] = []

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            assert url == EUROPEPMC_SEARCH_URL
            import re as _re

            dois_in_query = _re.findall(r'DOI:"([^"]+)"', (params or {}).get("query", ""))
            batch_doi_counts.append(len(dois_in_query))
            return _make_response(
                200,
                {
                    "resultList": {
                        "result": [
                            {
                                "doi": d,
                                "abstractText": (
                                    f"Recovered Europe PMC abstract for {d} describing a practical "
                                    "lithium metal pouch cell with 3.6 mAh/cm2 areal loading and lean "
                                    "electrolyte cycling stably across 350 cycles at room temperature."
                                ),
                            }
                            for d in dois_in_query
                        ]
                    }
                },
            )

        mock_session.get.side_effect = fake_get
        # Use default client settings: max_epmc_backfill=100, epmc_batch_size=20
        client = FrontierSearchClient(session=mock_session)
        papers = [
            PaperRecord(
                paper_id=f"W{i:03d}",
                title=f"Missing Abstract Paper {i}",
                doi=f"10.1039/d5ta{i:05d}",
                abstract=None,
            )
            for i in range(125)
        ]

        warnings: List[str] = []
        with patch("scouting.search.time.sleep"):
            s2_filled, epmc_filled = client.backfill_missing_abstracts(papers, warnings=warnings)

        assert s2_filled == 0
        assert epmc_filled == 100
        # 100 DOIs / 20 per request = exactly 5 quick requests
        assert batch_doi_counts == [20, 20, 20, 20, 20]
        assert all(p.abstract is not None for p in papers[:100])
        assert all(p.abstract is None for p in papers[100:])
        assert any("Semantic Scholar" in w and "429" in w for w in warnings)
        assert any("Europe PMC" in w and "100" in w and "125" in w for w in warnings)

    def test_require_abstract_filter_for_openalex_and_s2_keyword_fallback(self) -> None:
        # 1. Pure filter builder
        assert build_openalex_filter(has_abstract=True) == "has_abstract:true"
        assert (
            build_openalex_filter(
                year_from=2022,
                year_to=2026,
                source_ids=["S137773608"],
                has_abstract=True,
            )
            == "publication_year:2022-2026,primary_location.source.id:S137773608,has_abstract:true"
        )

        # 2. OpenAlex search_papers passes `has_abstract:true` only when require_abstract=True
        mock_session = MagicMock(spec=requests.Session)
        captured_filters: List[Optional[str]] = []

        def fake_oa_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            captured_filters.append((params or {}).get("filter"))
            return _make_response(
                200,
                {
                    "meta": {"count": 1, "next_cursor": None},
                    "results": [_sample_openalex_work(work_id="https://openalex.org/W_ABS1", doi="10.1000/abs1")],
                },
            )

        mock_session.get.side_effect = fake_oa_get
        client = FrontierSearchClient(session=mock_session)
        client.search_papers(
            SearchQueryConfig(keywords="gel polymer", year_from=2023, year_to=2025, require_abstract=True),
            backfill_abstracts=False,
        )
        client.reset_session()
        client.search_papers(
            SearchQueryConfig(keywords="gel polymer", year_from=2023, year_to=2025, require_abstract=False),
            backfill_abstracts=False,
        )
        assert captured_filters == [
            "publication_year:2023-2025,has_abstract:true",
            "publication_year:2023-2025",
        ]

        # 3. Semantic Scholar keyword fallback filters out blank abstracts when require_abstract=True
        mock_s2_session = MagicMock(spec=requests.Session)

        def fake_fallback_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            if url == OPENALEX_WORKS_URL:
                raise requests.ConnectionError("OpenAlex unreachable")
            if url == f"{SEMANTIC_SCHOLAR_BASE_URL}/paper/search":
                return _make_response(
                    200,
                    {
                        "total": 3,
                        "data": [
                            {
                                "paperId": "s2_with_abs",
                                "title": "Paper With Real Abstract",
                                "abstract": "Fluorinated gel polymer electrolyte enables stable pouch cycling.",
                                "year": 2025,
                                "venue": "Joule",
                                "authors": [{"name": "A. Author"}],
                                "externalIds": {"DOI": "10.1016/j.joule.2025.001"},
                            },
                            {
                                "paperId": "s2_no_abs",
                                "title": "Paywalled Paper Without Abstract",
                                "abstract": None,
                                "year": 2025,
                                "venue": "Joule",
                                "authors": [{"name": "B. Author"}],
                                "externalIds": {"DOI": "10.1016/j.joule.2025.002"},
                            },
                            {
                                "paperId": "s2_blank_abs",
                                "title": "Whitespace Abstract Paper",
                                "abstract": "   ",
                                "year": 2025,
                                "venue": "Joule",
                                "authors": [{"name": "C. Author"}],
                                "externalIds": {"DOI": "10.1016/j.joule.2025.003"},
                            },
                        ],
                    },
                )
            raise AssertionError(f"Unexpected GET {url}")

        mock_s2_session.get.side_effect = fake_fallback_get
        fallback_client = FrontierSearchClient(session=mock_s2_session)

        res_only_abs = fallback_client.search_papers(
            SearchQueryConfig(keywords="gel polymer", require_abstract=True),
            backfill_abstracts=False,
        )
        assert res_only_abs.source_api == "semantic_scholar"
        assert [p.paper_id for p in res_only_abs.papers] == ["s2_with_abs"]

        fallback_client.reset_session()
        res_all = fallback_client.search_papers(
            SearchQueryConfig(keywords="gel polymer", require_abstract=False),
            backfill_abstracts=False,
        )
        assert [p.paper_id for p in res_all.papers] == ["s2_with_abs", "s2_no_abs", "s2_blank_abs"]


# =============================================================================
# 8. Step S1: 3-Tier Literature Search Resilience, `search_failed`, & Key Readiness
# =============================================================================


def _sample_epmc_work(
    *,
    pmcid: Optional[str] = "PMC11234567",
    pmid: Optional[str] = "39123456",
    source: str = "MED",
    record_id: str = "39123456",
    title: str = "In-Situ Gel Polymer Electrolyte for Li<sub>6</sub>PS<sub>5</sub>Cl Batteries",
    doi: Optional[str] = "10.1038/s41560-025-09999-1",
    pub_year: Any = "2025",
    venue: str = "Nature Energy",
    cited_by_count: int = 44,
    abstract_text: Optional[str] = (
        "<p>Abstract: A quasi-solid gel polymer electrolyte suppresses lithium dendrites "
        "in practical high-loading NCM811 pouch cells over 400 cycles.</p>"
    ),
    pdf_url: Optional[str] = "https://europepmc.org/articles/PMC11234567?pdf=render",
    is_open_access: str = "Y",
) -> Dict[str, Any]:
    full_text_urls: List[Dict[str, Any]] = [
        {
            "availability": "Subscription required",
            "availabilityCode": "S",
            "documentStyle": "pdf",
            "site": "Publisher",
            "url": "https://paywalled.example.org/locked.pdf",
        }
    ]
    if pdf_url:
        full_text_urls.append(
            {
                "availability": "Open access",
                "availabilityCode": "OA",
                "documentStyle": "pdf",
                "site": "Europe_PMC",
                "url": pdf_url,
            }
        )
    if doi:
        full_text_urls.append(
            {
                "availability": "Subscription required",
                "availabilityCode": "S",
                "documentStyle": "doi",
                "site": "DOI",
                "url": f"https://doi.org/{doi}",
            }
        )

    item: Dict[str, Any] = {
        "id": record_id,
        "source": source,
        "title": title,
        "doi": doi,
        "pubYear": pub_year,
        "citedByCount": cited_by_count,
        "abstractText": abstract_text,
        "isOpenAccess": is_open_access,
        "journalInfo": {"journal": {"title": venue}, "yearOfPublication": pub_year},
        "authorList": {
            "author": [
                {
                    "fullName": "Lin Chen",
                    "authorAffiliationDetailsList": {
                        "authorAffiliation": [
                            {"affiliation": "Tsinghua University, Beijing, China."}
                        ]
                    },
                },
                {
                    "fullName": "Qiang Zhang",
                    "authorAffiliationDetailsList": {
                        "authorAffiliation": [
                            {"affiliation": "Tsinghua University, Beijing, China."},
                            {"affiliation": "Stanford University, Stanford, CA, USA."},
                        ]
                    },
                },
            ]
        },
        "affiliation": "Tsinghua University, Beijing, China.",
        "fullTextUrlList": {"fullTextUrl": full_text_urls},
    }
    if pmcid is not None:
        item["pmcid"] = pmcid
    if pmid is not None:
        item["pmid"] = pmid
    return item


class TestSearchResilienceStepS1:
    def test_build_europepmc_query_variants(self) -> None:
        assert build_europepmc_query("solid-state lithium battery") == "solid-state lithium battery"
        assert (
            build_europepmc_query("solid-state lithium battery", year_from=2020, year_to=2026)
            == "(solid-state lithium battery) AND PUB_YEAR:[2020 TO 2026]"
        )
        assert (
            build_europepmc_query("gel polymer", year_from=2025, year_to=2025)
            == "(gel polymer) AND PUB_YEAR:[2025 TO 2025]"
        )
        assert (
            build_europepmc_query("gel polymer", year_from=2022, year_to=None)
            == "(gel polymer) AND PUB_YEAR:[2022 TO 2100]"
        )
        assert (
            build_europepmc_query("gel polymer", year_from=None, year_to=2024)
            == "(gel polymer) AND PUB_YEAR:[1900 TO 2024]"
        )
        with pytest.raises(ValueError, match="year_from"):
            build_europepmc_query("battery", year_from=2026, year_to=2020)
        with pytest.raises(ValueError, match="empty"):
            build_europepmc_query("   ")

    def test_parse_europepmc_work_extracts_core_metadata_and_handles_edge_cases(self) -> None:
        work = _sample_epmc_work(
            title="Abstract Modeling of Li<sub>6</sub>PS<sub>5</sub>Cl &amp; Halide Interfaces",
            venue="Energy &amp; Environmental Science",
        )
        paper = parse_europepmc_work(work)
        assert paper is not None
        assert paper.paper_id == "PMC11234567"
        assert paper.title == "Abstract Modeling of Li6PS5Cl & Halide Interfaces"
        assert paper.authors == ["Lin Chen", "Qiang Zhang"]
        assert paper.last_author_pi == "Qiang Zhang"
        assert paper.institutions == [
            "Tsinghua University, Beijing, China",
            "Stanford University, Stanford, CA, USA",
        ]
        assert paper.countries == []
        assert paper.year == 2025
        assert paper.venue == "Energy & Environmental Science"
        assert paper.doi == "10.1038/s41560-025-09999-1"
        assert paper.abstract is not None
        assert not paper.abstract.lower().startswith("abstract")
        assert "<p>" not in paper.abstract
        assert paper.citation_count == 44
        # Ignores subscription-locked PDF ("S") and picks OA PDF ("OA")
        assert paper.open_access_pdf_url == "https://europepmc.org/articles/PMC11234567?pdf=render"
        assert paper.landing_page_url == "https://doi.org/10.1038/s41560-025-09999-1"
        assert paper.source_api == "europe_pmc"

        # Author string fallback, no DOI -> Europe PMC article landing page, PMCID OA PDF fallback
        minimal_oa = {
            "id": "PPR88001",
            "source": "PPR",
            "pmcid": "PMC9988776",
            "title": "Preprint Battery Study",
            "authorString": "Kim J, Park H.",
            "firstPublicationDate": "2024-11-05",
            "journalTitle": "Joule",
            "isOpenAccess": "Y",
            "citedByCount": 7,
        }
        p_min = parse_europepmc_work(minimal_oa)
        assert p_min is not None
        assert p_min.paper_id == "PMC9988776"
        assert p_min.authors == ["Kim J", "Park H"]
        assert p_min.last_author_pi == "Park H"
        assert p_min.year == 2024
        assert p_min.open_access_pdf_url == "https://europepmc.org/articles/PMC9988776?pdf=render"
        assert p_min.landing_page_url == "https://europepmc.org/articles/PMC9988776"

        # Invalid year (< 1900) and missing title are safely skipped
        assert parse_europepmc_work(_sample_epmc_work(pub_year=1875)) is None
        assert parse_europepmc_work({"id": "123", "source": "MED", "title": "   "}) is None

    def test_s2_search_fallback_retries_429_retry_after_and_timeout_then_succeeds(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        s2_responses: List[Any] = [
            _make_response(429, {"message": "Too Many Requests"}, headers={"Retry-After": "2.5"}),
            requests.ReadTimeout("s2 read timeout"),
            _make_response(
                200,
                {
                    "total": 1,
                    "data": [
                        {
                            "paperId": "s2_recovered_1",
                            "title": "Low-Pressure Argyrodite Composite Cathode",
                            "abstract": "Detailed experimental study of sulfide solid-state cells.",
                            "year": 2025,
                            "venue": "Nature Energy",
                            "citationCount": 28,
                            "authors": [{"name": "A. First"}, {"name": "B. PI"}],
                            "externalIds": {"DOI": "10.1038/s41560-025-11111-1"},
                        }
                    ],
                },
            ),
        ]
        s2_calls = 0

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            nonlocal s2_calls
            if url == OPENALEX_WORKS_URL:
                return _make_response(503, {"message": "Anonymous search is paused."})
            if url == f"{SEMANTIC_SCHOLAR_BASE_URL}/paper/search":
                s2_calls += 1
                nxt = s2_responses.pop(0)
                if isinstance(nxt, Exception):
                    raise nxt
                return nxt
            raise AssertionError(f"Unexpected GET {url}")

        mock_session.get.side_effect = fake_get
        sleeps: List[float] = []
        client = FrontierSearchClient(session=mock_session, max_retries=0)
        with patch("scouting.search.time.sleep", side_effect=sleeps.append):
            result = client.search_papers(
                "argyrodite composite cathode",
                max_papers=10,
                backfill_abstracts=False,
            )

        assert s2_calls == 3
        # Attempt 0: Retry-After=2.5s; Attempt 1: 1.0 * 2^1 = 2.0s
        assert sleeps == [2.5, 2.0]
        assert result.source_api == "semantic_scholar"
        assert result.search_failed is False
        assert [p.paper_id for p in result.papers] == ["s2_recovered_1"]
        # OpenAlex 503 warning recorded; no S2 failure warning since S2 recovered
        assert any("OpenAlex" in w and "503" in w for w in result.warnings)
        assert not any("Semantic Scholar" in w for w in result.warnings)

    def test_s2_search_fallback_caps_retry_after_warns_when_exhausted_and_is_backward_compatible(
        self,
    ) -> None:
        mock_session = MagicMock(spec=requests.Session)
        s2_responses: List[Any] = [
            _make_response(429, {"message": "Rate limited"}, headers={"Retry-After": "9999"}),
            requests.ConnectionError("connection reset"),
            _make_response(429, {"message": "Rate limited"}),
        ]
        s2_calls = 0

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            nonlocal s2_calls
            if url == OPENALEX_WORKS_URL:
                return _make_response(503, {"message": "Anonymous search is paused."})
            if url == f"{SEMANTIC_SCHOLAR_BASE_URL}/paper/search":
                s2_calls += 1
                nxt = s2_responses.pop(0)
                if isinstance(nxt, Exception):
                    raise nxt
                return nxt
            raise AssertionError(f"Unexpected GET {url}")

        mock_session.get.side_effect = fake_get
        sleeps: List[float] = []
        client = FrontierSearchClient(session=mock_session, max_retries=0)
        with patch("scouting.search.time.sleep", side_effect=sleeps.append):
            result = client.search_papers(
                "solid-state lithium battery",
                max_papers=10,
                backfill_abstracts=False,
                allow_epmc_search_fallback=False,
            )

        assert s2_calls == 3
        assert sleeps == [S2_MAX_RETRY_DELAY_SECONDS, 2.0]
        assert result.papers == []
        assert result.search_failed is True
        assert result.source_api == "openalex"
        assert any("OpenAlex" in w and "503" in w for w in result.warnings)
        assert any("Semantic Scholar" in w and "429" in w for w in result.warnings)

        # Direct call without optional `warnings` parameter stays backward compatible
        mock_session_403 = MagicMock(spec=requests.Session)
        mock_session_403.get.return_value = _make_response(403, {"message": "Forbidden"})
        client_403 = FrontierSearchClient(session=mock_session_403)
        with patch("scouting.search.time.sleep") as mock_sleep:
            papers, total, dups = client_403._search_semantic_scholar_fallback(
                keywords="battery",
                limit=10,
                year_from=None,
                year_to=None,
                journals=[],
                sort="relevance",
                deduplicate=True,
            )
        assert (papers, total, dups) == ([], 0, 0)
        # Non-retryable 403 does not retry
        assert mock_session_403.get.call_count == 1
        assert mock_sleep.call_count == 0

    def test_europepmc_backup_rescues_when_openalex_503_and_s2_429_with_timeout_retry(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        captured_epmc_params: List[Dict[str, Any]] = []
        epmc_attempts = 0
        s2_attempts = 0

        epmc_work = _sample_epmc_work(
            pmcid="PMC12345001",
            title="Fluorinated Gel Polymer Electrolyte for Wide-Temperature Lithium Metal Batteries",
            doi="10.1038/s41560-025-55555-1",
            pub_year="2025",
            venue="Nature Energy",
            cited_by_count=62,
            pdf_url="https://europepmc.org/articles/PMC12345001?pdf=render",
        )

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            nonlocal epmc_attempts, s2_attempts
            params = dict(params or {})
            if url == OPENALEX_WORKS_URL:
                return _make_response(503, {"message": "Anonymous search is paused."})
            if url == f"{SEMANTIC_SCHOLAR_BASE_URL}/paper/search":
                s2_attempts += 1
                return _make_response(429, {"message": "Too Many Requests"})
            if url == EUROPEPMC_SEARCH_URL:
                epmc_attempts += 1
                captured_epmc_params.append(params)
                if epmc_attempts == 1:
                    raise requests.ReadTimeout("Europe PMC transient timeout")
                return _make_response(
                    200,
                    {
                        "hitCount": 145,
                        "nextCursorMark": "CURSOR_NEXT_1",
                        "resultList": {"result": [epmc_work]},
                    },
                )
            raise AssertionError(f"Unexpected GET {url}")

        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(session=mock_session, max_retries=0)
        with patch("scouting.search.time.sleep"):
            result = client.search_papers(
                "fluorinated gel polymer electrolyte",
                year_from=2022,
                year_to=2026,
                sort="citations",
                max_papers=25,
                backfill_abstracts=False,
            )

        assert s2_attempts == 3
        assert epmc_attempts == 2
        assert len(captured_epmc_params) == 2
        ep = captured_epmc_params[0]
        assert ep["resultType"] == "core"
        assert ep["format"] == "json"
        assert ep["query"] == "(fluorinated gel polymer electrolyte) AND PUB_YEAR:[2022 TO 2026]"
        assert ep["sort"] == "CITED desc"
        assert ep["pageSize"] == 25
        assert ep["cursorMark"] == "*"

        assert result.source_api == "europe_pmc"
        assert result.search_failed is False
        assert result.next_cursor is None
        assert result.total_available == 145
        assert len(result.papers) == 1
        p = result.papers[0]
        assert p.paper_id == "PMC12345001"
        assert p.source_api == "europe_pmc"
        assert p.last_author_pi == "Qiang Zhang"
        assert p.institutions == [
            "Tsinghua University, Beijing, China",
            "Stanford University, Stanford, CA, USA",
        ]
        assert p.year == 2025
        assert p.venue == "Nature Energy"
        assert p.doi == "10.1038/s41560-025-55555-1"
        assert p.citation_count == 62
        assert p.open_access_pdf_url == "https://europepmc.org/articles/PMC12345001?pdf=render"
        assert p.landing_page_url == "https://doi.org/10.1038/s41560-025-55555-1"

        # Warnings include OpenAlex 503, S2 429, and plain-English Europe PMC backup notice
        assert any("OpenAlex" in w and "503" in w for w in result.warnings)
        assert any("Semantic Scholar" in w and "429" in w for w in result.warnings)
        assert any(
            "Europe PMC" in w and "OpenAlex" in w and "country and institution" in w.lower()
            for w in result.warnings
        )

    def test_europepmc_backup_triggers_on_empty_s2_and_applies_filters_sort_paging_and_dedup(
        self,
    ) -> None:
        mock_session = MagicMock(spec=requests.Session)
        captured_epmc_calls: List[Dict[str, Any]] = []

        w_keep_1 = _sample_epmc_work(
            pmcid="PMC20001",
            title="Target Journal Paper With Abstract 1",
            doi="10.1038/s41560-025-20001-1",
            venue="Nature Energy",
        )
        w_no_abs = _sample_epmc_work(
            pmcid="PMC20002",
            title="Target Journal Paper Without Abstract",
            doi="10.1038/s41560-025-20002-2",
            venue="Nature Energy",
            abstract_text="   ",
        )
        w_wrong_journal = _sample_epmc_work(
            pmcid="PMC20003",
            title="Other Journal Paper",
            doi="10.1016/j.other.2025.20003",
            venue="Journal of Unrelated Chemistry",
        )
        # Fill page 1 to full pageSize (100) with wrong-journal fillers so page 2 triggers
        page1_items = [w_keep_1, w_no_abs, w_wrong_journal] + [
            _sample_epmc_work(
                pmcid=f"PMC_FILL_{i}",
                title=f"Filler Study {i}",
                doi=f"10.1016/j.filler.2025.{i:04d}",
                venue="Filler Journal",
            )
            for i in range(EPMC_SEARCH_FALLBACK_MAX_RESULTS - 3)
        ]
        # Page 2 has a duplicate of w_keep_1 plus one valid new paper
        w_dup = _sample_epmc_work(
            pmcid="PMC20001_DUP",
            title="Target Journal Paper With Abstract 1 (Preprint)",
            doi="10.1038/S41560-025-20001-1",
            venue="Nature Energy",
        )
        w_keep_2 = _sample_epmc_work(
            pmcid="PMC20004",
            title="Target Journal Paper With Abstract 2",
            doi="10.1038/s41560-025-20004-4",
            venue="Nature Energy",
        )

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            params = dict(params or {})
            if url == OPENALEX_SOURCES_URL:
                return _make_response(200, {"results": []})
            if url == OPENALEX_WORKS_URL:
                raise requests.ConnectionError("OpenAlex down")
            if url == f"{SEMANTIC_SCHOLAR_BASE_URL}/paper/search":
                return _make_response(200, {"total": 0, "data": []})
            if url == EUROPEPMC_SEARCH_URL:
                captured_epmc_calls.append(params)
                if params.get("cursorMark") == "*":
                    return _make_response(
                        200,
                        {
                            "hitCount": 250,
                            "nextCursorMark": "EPMC_PAGE_2",
                            "resultList": {"result": page1_items},
                        },
                    )
                if params.get("cursorMark") == "EPMC_PAGE_2":
                    return _make_response(
                        200,
                        {
                            "hitCount": 250,
                            "nextCursorMark": "EPMC_PAGE_3",
                            "resultList": {"result": [w_dup, w_keep_2]},
                        },
                    )
            raise AssertionError(f"Unexpected GET {url}")

        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(session=mock_session)
        result = client.search_papers(
            "solid-state electrolyte",
            journal_filter=["Nature Energy"],
            sort="date",
            require_abstract=True,
            max_papers=10,
            backfill_abstracts=False,
        )

        assert [c["cursorMark"] for c in captured_epmc_calls] == ["*", "EPMC_PAGE_2"]
        assert captured_epmc_calls[0]["sort"] == "P_PDATE_D desc"
        assert captured_epmc_calls[0]["pageSize"] == EPMC_SEARCH_FALLBACK_MAX_RESULTS
        assert result.source_api == "europe_pmc"
        assert result.search_failed is False
        assert result.duplicates_skipped == 1
        assert [p.paper_id for p in result.papers] == ["PMC20001", "PMC20004"]
        assert any("Europe PMC" in w and "narrower" in w.lower() for w in result.warnings)

        # Also verify sort="relevance" omits the `sort` parameter
        mock_rel = MagicMock(spec=requests.Session)
        rel_params: List[Dict[str, Any]] = []

        def fake_rel_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            params = dict(params or {})
            if url == OPENALEX_WORKS_URL:
                raise requests.ConnectionError("OpenAlex down")
            if url == EUROPEPMC_SEARCH_URL:
                rel_params.append(params)
                return _make_response(200, {"hitCount": 1, "resultList": {"result": [w_keep_1]}})
            raise AssertionError(f"Unexpected GET {url}")

        mock_rel.get.side_effect = fake_rel_get
        client_rel = FrontierSearchClient(session=mock_rel)
        res_rel = client_rel.search_papers(
            "gel polymer electrolyte",
            sort="relevance",
            max_papers=5,
            backfill_abstracts=False,
            allow_s2_search_fallback=False,
        )
        assert res_rel.source_api == "europe_pmc"
        assert "sort" not in rel_params[0]

    def test_search_failed_flag_distinguishes_total_outage_from_genuine_zero_matches(self) -> None:
        # 1. Genuine 0-match query on OpenAlex -> search_failed=False and no backups invoked
        mock_zero = MagicMock(spec=requests.Session)

        def fake_zero_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            assert url == OPENALEX_WORKS_URL
            return _make_response(200, {"meta": {"count": 0, "next_cursor": None}, "results": []})

        mock_zero.get.side_effect = fake_zero_get
        zero_client = FrontierSearchClient(session=mock_zero)
        res_zero = zero_client.search_papers("nonexistent_xyz_electrolyte_99999", backfill_abstracts=False)
        assert res_zero.papers == []
        assert res_zero.search_failed is False
        assert res_zero.source_api == "openalex"
        assert res_zero.warnings == []

        # 2. All 3 tiers fail (OpenAlex 503, S2 429, Europe PMC timeout x2) -> search_failed=True
        mock_outage = MagicMock(spec=requests.Session)
        epmc_calls = 0

        def fake_outage_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            nonlocal epmc_calls
            if url == OPENALEX_WORKS_URL:
                return _make_response(503, {"message": "Anonymous search is paused."})
            if url == f"{SEMANTIC_SCHOLAR_BASE_URL}/paper/search":
                return _make_response(429, {"message": "Too Many Requests"})
            if url == EUROPEPMC_SEARCH_URL:
                epmc_calls += 1
                raise requests.ReadTimeout("Europe PMC timeout")
            raise AssertionError(f"Unexpected GET {url}")

        mock_outage.get.side_effect = fake_outage_get
        outage_client = FrontierSearchClient(
            session=mock_outage,
            openalex_api_key="session-key-test",
            max_retries=0,
        )
        with patch("scouting.search.time.sleep"):
            res_outage = outage_client.search_papers("solid-state lithium battery", backfill_abstracts=False)

        assert epmc_calls == 2  # initial attempt + 1 bounded retry
        assert res_outage.papers == []
        assert res_outage.search_failed is True
        assert res_outage.next_cursor is None
        assert res_outage.source_api == "openalex"
        assert any("OpenAlex" in w and "503" in w for w in res_outage.warnings)
        assert any("Semantic Scholar" in w and "429" in w for w in res_outage.warnings)
        assert any("Europe PMC" in w and "timed out" in w.lower() for w in res_outage.warnings)

        # Default SearchResult dataclass preserves search_failed=False
        assert SearchResult().search_failed is False

    def test_session_openalex_api_key_override_env_fallback_and_keyless_mode(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _run_probe(
            explicit_key: Optional[str],
        ) -> Tuple[Optional[str], Dict[str, Any], SearchResult]:
            mock_session = MagicMock(spec=requests.Session)
            captured: Dict[str, Any] = {}

            def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
                assert url == OPENALEX_WORKS_URL
                captured.update(params or {})
                return _make_response(
                    200,
                    {
                        "meta": {"count": 1, "next_cursor": "NEXT_CUR_TOKEN"},
                        "results": [_sample_openalex_work(work_id="https://openalex.org/W_KEY1")],
                    },
                )

            mock_session.get.side_effect = fake_get
            client = FrontierSearchClient(session=mock_session, openalex_api_key=explicit_key)
            res = client.search_papers("solid electrolyte", max_papers=1, backfill_abstracts=False)
            return client.openalex_api_key, captured, res

        # 1. Explicit non-empty session key enables keyed cursor paging even with NO env var
        monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
        key1, params1, res1 = _run_probe("  session-key-no-env  ")
        assert key1 == "session-key-no-env"
        assert params1["api_key"] == "session-key-no-env"
        assert params1["cursor"] == "*"
        assert "page" not in params1
        assert res1.next_cursor == "NEXT_CUR_TOKEN"
        assert res1.search_failed is False

        # 2. Explicit non-empty session key overrides OPENALEX_API_KEY env var
        monkeypatch.setenv("OPENALEX_API_KEY", "env-openalex-key")
        key2, params2, res2 = _run_probe("session-override-key")
        assert key2 == "session-override-key"
        assert params2["api_key"] == "session-override-key"
        assert params2["cursor"] == "*"
        assert "page" not in params2
        assert res2.next_cursor == "NEXT_CUR_TOKEN"

        # 3. Passing None falls back cleanly to OPENALEX_API_KEY env var
        key3, params3, res3 = _run_probe(None)
        assert key3 == "env-openalex-key"
        assert params3["api_key"] == "env-openalex-key"
        assert params3["cursor"] == "*"
        assert res3.next_cursor == "NEXT_CUR_TOKEN"

        # 4. Passing "" or whitespace falls back cleanly to OPENALEX_API_KEY env var
        key4, params4, res4 = _run_probe("")
        assert key4 == "env-openalex-key"
        assert params4["api_key"] == "env-openalex-key"
        assert params4["cursor"] == "*"
        assert res4.next_cursor == "NEXT_CUR_TOKEN"

        key4b, params4b, _ = _run_probe("   ")
        assert key4b == "env-openalex-key"
        assert params4b["api_key"] == "env-openalex-key"

        # 5. Passing None or "" when env var is unset uses keyless numbered paging
        monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
        for empty_arg in (None, ""):
            key5, params5, res5 = _run_probe(empty_arg)
            assert key5 is None
            assert "api_key" not in params5
            assert "cursor" not in params5
            assert params5["page"] == 1
            assert res5.next_cursor is None


# =============================================================================
# 9. Incremental Load More & Continuation Pagination, Cross-Batch Dedup & Safety
# =============================================================================


class TestIncrementalContinuationPagination:
    def test_search_result_new_field_defaults(self) -> None:
        sr = SearchResult()
        assert sr.next_page is None
        assert sr.pagination_per_page is None
        assert sr.pagination_mode is None
        assert sr.has_more_results is False
        assert sr.pagination_exhausted_reason is None

    def test_deduplicator_and_search_exclude_paper_ids_dois_and_titles_across_batches(self) -> None:
        dedup = SessionDeduplicator(
            exclude_paper_ids=["https://openalex.org/W1001", "W1002"],
            exclude_dois=["https://doi.org/10.1038/S41560-025-02001"],
            exclude_titles=["Wide-Temperature Fluorinated Gel Electrolyte!"],
        )
        dedup.seed(exclude_paper_ids=["w1003"])

        p_dup_id = PaperRecord(paper_id="W1001", title="Unique Title A", doi=None)
        p_dup_id_case = PaperRecord(paper_id="W1003", title="Unique Title B", doi=None)
        p_dup_doi = PaperRecord(
            paper_id="W2001",
            title="Different Title C",
            doi="10.1038/s41560-025-02001",
        )
        p_dup_title = PaperRecord(
            paper_id="W2002",
            title="wide temperature fluorinated gel electrolyte",
            doi="10.1016/j.joule.2025.99999",
        )
        p_fresh = PaperRecord(
            paper_id="W2003",
            title="Truly New Argyrodite Catholyte Study",
            doi="10.1016/j.joule.2025.88888",
        )

        unique, skipped = dedup.filter_unique([p_dup_id, p_dup_id_case, p_dup_doi, p_dup_title, p_fresh])
        assert [p.paper_id for p in unique] == ["W2003"]
        assert skipped == 4

        # Fresh client (simulating a new Streamlit Load More click) deduplicates via exclude_* kwargs
        mock_session = MagicMock(spec=requests.Session)
        mock_session.get.return_value = _make_response(
            200,
            {
                "meta": {"count": 4, "page": 1, "per_page": 10},
                "results": [
                    _sample_openalex_work(
                        work_id="https://openalex.org/W1001",
                        title="Unrelated Title With Same OpenAlex ID",
                        doi=None,
                    ),
                    _sample_openalex_work(
                        work_id="https://openalex.org/W9002",
                        title="Different Title With Same DOI",
                        doi="https://doi.org/10.1038/S41560-025-02001",
                    ),
                    _sample_openalex_work(
                        work_id="https://openalex.org/W9003",
                        title="Wide Temperature Fluorinated Gel Electrolyte",
                        doi="10.1016/j.other.2025.0001",
                    ),
                    _sample_openalex_work(
                        work_id="https://openalex.org/W9004",
                        title="Brand New Sulfide Interface Paper",
                        doi="10.1016/j.other.2025.0002",
                    ),
                ],
            },
        )
        client = FrontierSearchClient(session=mock_session, openalex_api_key="")
        res = client.search_papers(
            "solid electrolyte",
            max_papers=10,
            exclude_paper_ids=["W1001"],
            exclude_dois=["10.1038/s41560-025-02001"],
            exclude_titles=["Wide-Temperature Fluorinated Gel Electrolyte!"],
            backfill_abstracts=False,
        )
        assert [p.paper_id for p in res.papers] == ["W9004"]
        assert res.duplicates_skipped == 3

    def test_cursor_continuation_tracks_metadata_and_marks_exhausted_when_next_cursor_none(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        seen_params: List[Dict[str, Any]] = []

        all_works = [
            _sample_openalex_work(
                work_id=f"https://openalex.org/W{i:03d}",
                title=f"Cursor Study {i}",
                doi=f"10.1038/s41560-025-{i:04d}",
            )
            for i in range(1, 6)
        ]

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            p = dict(params or {})
            seen_params.append(p)
            cur = p["cursor"]
            pp = int(p["per-page"])
            offset = 0 if cur == "*" else int(cur.split(":")[1])
            batch = all_works[offset : offset + pp]
            nxt = offset + len(batch)
            next_cur = f"CUR:{nxt}" if nxt < len(all_works) else None
            return _make_response(
                200,
                {"meta": {"count": len(all_works), "next_cursor": next_cur}, "results": batch},
            )

        mock_session.get.side_effect = fake_get
        client = FrontierSearchClient(session=mock_session, openalex_api_key="test-oa-key")

        # Initial batch uses SearchQueryConfig.sort automatically
        cfg = SearchQueryConfig(keywords="sulfide electrolyte", max_papers=3, sort="date")
        r1 = client.search_papers(cfg, backfill_abstracts=False)
        assert [p.paper_id for p in r1.papers] == ["W001", "W002", "W003"]
        assert seen_params[0]["sort"] == "publication_date:desc"
        assert r1.pagination_mode == "cursor"
        assert r1.next_cursor == "CUR:3"
        assert r1.next_page is None
        assert r1.has_more_results is True
        assert r1.pagination_exhausted_reason is None

        # Continue from cursor -> fetches final 2 and exhausts cleanly
        r2 = client.search_papers(
            cfg,
            max_papers=3,
            cursor=r1.next_cursor,
            exclude_paper_ids=[p.paper_id for p in r1.papers],
            backfill_abstracts=False,
        )
        assert [p.paper_id for p in r2.papers] == ["W004", "W005"]
        assert r2.pagination_mode == "cursor"
        assert r2.next_cursor is None
        assert r2.next_page is None
        assert r2.has_more_results is False
        assert r2.pagination_exhausted_reason == "exhausted"

    def test_keyless_mid_page_truncation_keeps_same_page_and_captures_tail_without_skipping(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        captured_pages: List[Tuple[int, int]] = []

        # 75 total papers; page size fixed at 50
        all_works = [
            _sample_openalex_work(
                work_id=f"https://openalex.org/W{i:03d}",
                title=f"Mid-Page Paper {i}",
                doi=f"10.1016/j.joule.2025.{i:05d}",
            )
            for i in range(1, 76)
        ]

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            p = dict(params or {})
            assert "cursor" not in p
            page_num = int(p["page"])
            pp = int(p["per-page"])
            captured_pages.append((page_num, pp))
            offset = (page_num - 1) * pp
            batch = all_works[offset : offset + pp]
            return _make_response(
                200,
                {"meta": {"count": len(all_works), "page": page_num, "per_page": pp}, "results": batch},
            )

        mock_session.get.side_effect = fake_get

        # Batch 1: initial fetch of 50 -> consumes all of Page 1 -> next_page=2
        c1 = FrontierSearchClient(session=mock_session, openalex_api_key="")
        r1 = c1.search_papers("gel polymer", max_papers=50, backfill_abstracts=False)
        assert len(r1.papers) == 50
        assert r1.pagination_mode == "page"
        assert r1.next_page == 2
        assert r1.pagination_per_page == 50
        assert r1.has_more_results is True
        assert r1.pagination_exhausted_reason is None

        # Batch 2: request +10 on Page 2 (which has 25 remaining papers: W051..W075)
        # Truncates mid-page on the LAST page -> must keep next_page=2 and has_more_results=True!
        c2 = FrontierSearchClient(session=mock_session, openalex_api_key="")
        r2 = c2.search_papers(
            "gel polymer",
            max_papers=10,
            start_page=r1.next_page,
            pagination_per_page=r1.pagination_per_page,
            exclude_paper_ids=[p.paper_id for p in r1.papers],
            backfill_abstracts=False,
        )
        assert [p.paper_id for p in r2.papers] == [f"W{i:03d}" for i in range(51, 61)]
        assert r2.next_page == 2
        assert r2.pagination_per_page == 50
        assert r2.has_more_results is True
        assert r2.pagination_exhausted_reason is None

        # Batch 3: request +25 starting from next_page=2 -> deduplicates W051..W060, captures tail W061..W075, then exhausts!
        seen_ids = [p.paper_id for p in r1.papers] + [p.paper_id for p in r2.papers]
        c3 = FrontierSearchClient(session=mock_session, openalex_api_key="")
        r3 = c3.search_papers(
            "gel polymer",
            max_papers=25,
            start_page=r2.next_page,
            pagination_per_page=r2.pagination_per_page,
            exclude_paper_ids=seen_ids,
            backfill_abstracts=False,
        )
        assert [p.paper_id for p in r3.papers] == [f"W{i:03d}" for i in range(61, 76)]
        assert r3.duplicates_skipped == 10
        assert r3.next_page is None
        assert r3.has_more_results is False
        assert r3.pagination_exhausted_reason == "exhausted"

        # Combined collection has all 75 papers in exact order with zero skips and zero duplicates
        combined_ids = [p.paper_id for p in (r1.papers + r2.papers + r3.papers)]
        assert combined_ids == [f"W{i:03d}" for i in range(1, 76)]
        assert captured_pages == [(1, 50), (2, 50), (2, 50)]

    def test_keyless_per_page_realignment_50_to_plus_500_without_skips(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        captured_calls: List[Tuple[int, int]] = []

        all_works = [
            _sample_openalex_work(
                work_id=f"https://openalex.org/W{i:04d}",
                title=f"Realign Paper {i}",
                doi=f"10.1038/s41560-025-{i:05d}",
            )
            for i in range(1, 701)
        ]

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            p = dict(params or {})
            assert "cursor" not in p
            page_num = int(p["page"])
            pp = int(p["per-page"])
            captured_calls.append((page_num, pp))
            offset = (page_num - 1) * pp
            batch = all_works[offset : offset + pp]
            return _make_response(
                200,
                {"meta": {"count": len(all_works), "page": page_num, "per_page": pp}, "results": batch},
            )

        mock_session.get.side_effect = fake_get

        # Step 1: initial fetch of 50 -> page 1, per-page=50 -> next_page=2, pagination_per_page=50
        c1 = FrontierSearchClient(session=mock_session, openalex_api_key="")
        r1 = c1.search_papers("solid electrolyte", max_papers=50, backfill_abstracts=False)
        assert len(r1.papers) == 50
        assert r1.next_page == 2
        assert r1.pagination_per_page == 50
        assert r1.has_more_results is True

        # Step 2: Load More +500 -> realigns per-page=200, start_page=(50 // 200) + 1 = 1
        c2 = FrontierSearchClient(session=mock_session, openalex_api_key="")
        r2 = c2.search_papers(
            "solid electrolyte",
            max_papers=500,
            start_page=r1.next_page,
            pagination_per_page=r1.pagination_per_page,
            exclude_paper_ids=[p.paper_id for p in r1.papers],
            backfill_abstracts=False,
        )
        assert len(r2.papers) == 500
        assert r2.papers[0].paper_id == "W0051"
        assert r2.papers[-1].paper_id == "W0550"
        assert r2.duplicates_skipped == 50
        # Stopped mid-page on Page 3 (401..600 -> consumed 401..550, 551..600 remain)
        assert r2.next_page == 3
        assert r2.pagination_per_page == 200
        assert r2.has_more_results is True
        assert captured_calls == [(1, 50), (1, 200), (2, 200), (3, 200)]

        # Step 3: Load More +500 again -> finishes tail 551..600 + 601..700 and exhausts
        c3 = FrontierSearchClient(session=mock_session, openalex_api_key="")
        r3 = c3.search_papers(
            "solid electrolyte",
            max_papers=500,
            start_page=r2.next_page,
            pagination_per_page=r2.pagination_per_page,
            exclude_paper_ids=[p.paper_id for p in (r1.papers + r2.papers)],
            backfill_abstracts=False,
        )
        assert len(r3.papers) == 150
        assert r3.papers[0].paper_id == "W0551"
        assert r3.papers[-1].paper_id == "W0700"
        assert r3.next_page is None
        assert r3.has_more_results is False
        assert r3.pagination_exhausted_reason == "exhausted"

        combined = [p.paper_id for p in (r1.papers + r2.papers + r3.papers)]
        assert combined == [f"W{i:04d}" for i in range(1, 701)]

        # Verify deduplicate=False does NOT realign (keeps prev_per_page=50, start_page=2)
        captured_no_dedup: List[Tuple[int, int]] = []
        mock_no_dedup = MagicMock(spec=requests.Session)

        def fake_get_no_dedup(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            p = dict(params or {})
            page_num = int(p["page"])
            pp = int(p["per-page"])
            captured_no_dedup.append((page_num, pp))
            offset = (page_num - 1) * pp
            batch = all_works[offset : offset + pp]
            return _make_response(
                200,
                {"meta": {"count": len(all_works), "page": page_num, "per_page": pp}, "results": batch},
            )

        mock_no_dedup.get.side_effect = fake_get_no_dedup
        c_nd = FrontierSearchClient(session=mock_no_dedup, openalex_api_key="")
        r_nd = c_nd.search_papers(
            "solid electrolyte",
            max_papers=100,
            start_page=2,
            pagination_per_page=50,
            deduplicate=False,
            backfill_abstracts=False,
        )
        assert captured_no_dedup == [(2, 50), (3, 50)]
        assert r_nd.papers[0].paper_id == "W0051"
        assert r_nd.papers[-1].paper_id == "W0150"
        assert r_nd.pagination_per_page == 50

    def test_keyless_10000_cap_handles_mid_page_50_and_exhaustion(self) -> None:
        mock_session = MagicMock(spec=requests.Session)
        requested_pages: List[int] = []

        def fake_get(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            p = dict(params or {})
            page_num = int(p["page"])
            pp = int(p["per-page"])
            assert page_num * pp <= OPENALEX_MAX_PAGE_OFFSET
            requested_pages.append(page_num)
            offset = (page_num - 1) * pp
            batch = [
                _sample_openalex_work(
                    work_id=f"https://openalex.org/W{offset + i:06d}",
                    title=f"Cap Paper {offset + i}",
                    doi=f"10.1016/j.jpowsour.2025.{offset + i:06d}",
                )
                for i in range(1, pp + 1)
            ]
            return _make_response(
                200,
                {"meta": {"count": 25000, "page": page_num, "per_page": pp}, "results": batch},
            )

        mock_session.get.side_effect = fake_get

        # 1. Mid-page stop on Page 50 (takes 100 of 200) -> keeps next_page=50, has_more_results=True
        c1 = FrontierSearchClient(session=mock_session, openalex_api_key="")
        r1 = c1.search_papers(
            "solid electrolyte",
            max_papers=100,
            start_page=50,
            pagination_per_page=200,
            backfill_abstracts=False,
        )
        assert len(r1.papers) == 100
        assert r1.next_page == 50
        assert r1.has_more_results is True
        assert r1.pagination_exhausted_reason is None

        # 2. Consuming tail of Page 50 hits the 10,000 cap -> keyless_cap_10000, next_page=None
        c2 = FrontierSearchClient(session=mock_session, openalex_api_key="")
        r2 = c2.search_papers(
            "solid electrolyte",
            max_papers=200,
            start_page=r1.next_page,
            pagination_per_page=r1.pagination_per_page,
            exclude_paper_ids=[p.paper_id for p in r1.papers],
            backfill_abstracts=False,
        )
        assert len(r2.papers) == 100
        assert r2.next_page is None
        assert r2.has_more_results is False
        assert r2.pagination_exhausted_reason == "keyless_cap_10000"
        assert requested_pages == [50, 50]

        # 3. Direct request past 10,000 ceiling makes 0 HTTP calls and sets keyless_cap_10000
        c3 = FrontierSearchClient(session=mock_session, openalex_api_key="")
        r3 = c3.search_papers(
            "solid electrolyte",
            max_papers=200,
            start_page=51,
            pagination_per_page=200,
            backfill_abstracts=False,
        )
        assert r3.papers == []
        assert r3.search_failed is False
        assert r3.next_page is None
        assert r3.has_more_results is False
        assert r3.pagination_exhausted_reason == "keyless_cap_10000"
        assert requested_pages == [50, 50]

    def test_continuation_failure_safety_never_falls_back_and_preserves_pointers(self) -> None:
        # 1. Keyless continuation fails on page 0 -> no S2/EPMC fallback, pointers preserved, search_failed=True
        mock_keyless_fail = MagicMock(spec=requests.Session)

        def fail_oa_only(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            if url == OPENALEX_WORKS_URL:
                return _make_response(503, {"message": "Temporary outage"})
            raise AssertionError(f"Continuation must NOT call fallback URL {url}")

        mock_keyless_fail.get.side_effect = fail_oa_only
        c_kf = FrontierSearchClient(session=mock_keyless_fail, openalex_api_key="", max_retries=0)
        r_kf = c_kf.search_papers(
            "solid electrolyte",
            max_papers=500,
            start_page=2,
            pagination_per_page=50,
            backfill_abstracts=False,
        )
        assert r_kf.papers == []
        assert r_kf.search_failed is True
        assert r_kf.source_api == "openalex"
        assert r_kf.pagination_mode == "page"
        # Original incoming pointers preserved even though 50 -> +500 would have realigned
        assert r_kf.next_page == 2
        assert r_kf.pagination_per_page == 50
        assert r_kf.has_more_results is True
        assert r_kf.pagination_exhausted_reason is None
        assert len(r_kf.warnings) == 1

        # 2. Keyless mid-append failure (page 1 succeeds, page 2 fails) -> returns page 1 & preserves next_page=2
        mock_mid_fail = MagicMock(spec=requests.Session)

        def page1_ok_page2_503(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            assert url == OPENALEX_WORKS_URL
            p = dict(params or {})
            page_num = int(p["page"])
            pp = int(p["per-page"])
            if page_num == 1:
                batch = [
                    _sample_openalex_work(
                        work_id=f"https://openalex.org/W{i:04d}",
                        title=f"Mid-Fail Paper {i}",
                        doi=f"10.1038/s41560-025-{i:05d}",
                    )
                    for i in range(1, pp + 1)
                ]
                return _make_response(200, {"meta": {"count": 1000, "page": 1, "per_page": pp}, "results": batch})
            return _make_response(503, {"message": "Page 2 failure"})

        mock_mid_fail.get.side_effect = page1_ok_page2_503
        c_mf = FrontierSearchClient(session=mock_mid_fail, openalex_api_key="", max_retries=0)
        r_mf = c_mf.search_papers(
            "solid electrolyte",
            max_papers=500,
            start_page=2,
            pagination_per_page=50,
            exclude_paper_ids=[f"W{i:04d}" for i in range(1, 51)],
            backfill_abstracts=False,
        )
        assert len(r_mf.papers) == 150
        assert r_mf.search_failed is False
        assert r_mf.next_page == 2
        assert r_mf.pagination_per_page == 200
        assert r_mf.has_more_results is True
        assert r_mf.pagination_exhausted_reason is None
        assert len(r_mf.warnings) == 1

        # 3. Cursor continuation fails on page 0 -> no S2/EPMC fallback, cursor preserved, search_failed=True
        mock_cur_fail = MagicMock(spec=requests.Session)
        mock_cur_fail.get.side_effect = fail_oa_only
        c_cf = FrontierSearchClient(session=mock_cur_fail, openalex_api_key="oa-key", max_retries=0)
        r_cf = c_cf.search_papers(
            "solid electrolyte",
            max_papers=50,
            cursor="SAVED_CUR_77",
            backfill_abstracts=False,
        )
        assert r_cf.papers == []
        assert r_cf.search_failed is True
        assert r_cf.source_api == "openalex"
        assert r_cf.pagination_mode == "cursor"
        assert r_cf.next_cursor == "SAVED_CUR_77"
        assert r_cf.has_more_results is True
        assert r_cf.pagination_exhausted_reason is None

    def test_fallback_apis_mark_fallback_limit_and_no_more_results(self) -> None:
        # 1. Semantic Scholar initial search rescue -> has_more_results=False, pagination_exhausted_reason="fallback_limit"
        mock_s2 = MagicMock(spec=requests.Session)

        def s2_rescue(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            if url == OPENALEX_WORKS_URL:
                raise requests.ConnectionError("OpenAlex down")
            if url == f"{SEMANTIC_SCHOLAR_BASE_URL}/paper/search":
                return _make_response(
                    200,
                    {
                        "total": 500,
                        "data": [
                            {
                                "paperId": "s2_fb_1",
                                "title": "S2 Fallback Rescue Paper",
                                "abstract": "Fluorinated gel polymer electrolyte.",
                                "year": 2025,
                                "venue": "Joule",
                                "authors": [{"name": "A. Author"}],
                                "externalIds": {"DOI": "10.1016/j.joule.2025.901"},
                            }
                        ],
                    },
                )
            raise AssertionError(f"Unexpected GET {url}")

        mock_s2.get.side_effect = s2_rescue
        res_s2 = FrontierSearchClient(session=mock_s2).search_papers(
            "gel polymer",
            max_papers=10,
            backfill_abstracts=False,
        )
        assert res_s2.source_api == "semantic_scholar"
        assert res_s2.search_failed is False
        assert res_s2.has_more_results is False
        assert res_s2.pagination_exhausted_reason == "fallback_limit"
        assert res_s2.pagination_mode is None
        assert res_s2.next_cursor is None
        assert res_s2.next_page is None

        # 2. Europe PMC initial search rescue -> has_more_results=False, pagination_exhausted_reason="fallback_limit"
        mock_epmc = MagicMock(spec=requests.Session)

        def epmc_rescue(url: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> MagicMock:
            if url == OPENALEX_WORKS_URL:
                raise requests.ConnectionError("OpenAlex down")
            if url == EUROPEPMC_SEARCH_URL:
                return _make_response(
                    200,
                    {"hitCount": 250, "resultList": {"result": [_sample_epmc_work()]}},
                )
            raise AssertionError(f"Unexpected GET {url}")

        mock_epmc.get.side_effect = epmc_rescue
        res_epmc = FrontierSearchClient(session=mock_epmc).search_papers(
            "gel polymer",
            max_papers=10,
            backfill_abstracts=False,
            allow_s2_search_fallback=False,
        )
        assert res_epmc.source_api == "europe_pmc"
        assert res_epmc.search_failed is False
        assert res_epmc.has_more_results is False
        assert res_epmc.pagination_exhausted_reason == "fallback_limit"
        assert res_epmc.pagination_mode is None
        assert res_epmc.next_cursor is None
        assert res_epmc.next_page is None



