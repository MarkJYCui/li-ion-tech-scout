"""
TDD unit tests for patents/parser.py and patents/analyzer.py (Tab 3 Backend).

Covers:
- Lens.org CSV & JSON normalization (including `;;` multi-value delimiters,
  commas inside legal entity names, Simple Family Members ID derivation,
  nested Lens API JSON format, Display Key normalization, URL generation)
- Google Patents CSV & JSON normalization (including preamble metadata line
  skipping, hyphenated IDs like `US-20230123456-A1`, smart corporate comma
  preservation, BigQuery/export JSON schemas)
- Auto-detection of Lens.org vs. Google Patents across Path, str, bytes, and BytesIO
- IPC/CPC code normalization and preset filtering across all 6 targeted Li-ion
  presets (H01M 10/052, 0562, 0565, 0567, 0568, 0569) and TechTrack mapping
- Simple Family deduplication + representative selection + family-size ranking
- rapidfuzz assignee normalization (both real/mocked rapidfuzz primary path and
  fallback), canonical aliasing, unknown-variant fuzzy clustering, and 4-bucket
  categorization (Cell Makers, Auto OEMs, Universities/Institutes,
  Startups/Material Suppliers)
- Assignee x CPC white-space matrix & opportunity detection on unique families
- Tab 1 PI & institution-to-patent crossover matcher (including name order /
  initial variations and false-positive rejection on shared surnames only)
- Claim 1 structured breakdown from raw text paste and from real Google Patents
  PDF bytes (automatic Claim 1 extraction + deterministic heuristic + optional
  LLM adapter with graceful fallback)
- End-to-end PatentLandscapeSummary orchestration
"""

from __future__ import annotations

import io
import json
import re
import types
from pathlib import Path
from typing import Any, Dict, List

import pytest

from models import (
    AssigneeCategory,
    Claim1ReviewCard,
    LiteratureScoutEntry,
    PaperRecord,
    PaperToPatentMatch,
    PatentFamilySummary,
    PatentLandscapeSummary,
    PatentRecord,
    TechTrack,
)
from patents.analyzer import (
    Claim1Analyzer,
    analyze_claim1,
    analyze_claim1_from_pdf,
    analyze_patent_landscape,
    build_whitespace_matrix,
    categorize_assignee,
    cluster_and_normalize_assignees,
    deduplicate_simple_families,
    extract_claim1_from_text,
    get_fuzzy_backend,
    identify_whitespace_opportunities,
    match_papers_to_patents,
    normalize_assignee,
    rank_families_by_size,
)
from patents.parser import (
    build_lens_patent_url,
    detect_patent_source_format,
    filter_patents_by_ipc_cpc,
    get_presets_for_track,
    is_lens_id_patent_url,
    match_ipc_cpc_presets,
    normalize_ipc_cpc_code,
    normalize_lens_patent_url,
    normalize_publication_number,
    parse_google_patents_csv,
    parse_google_patents_json,
    parse_lens_csv,
    parse_lens_json,
    parse_patents,
)


# =============================================================================
# Synthetic Test Data Fixtures (Realistic Lens.org & Google Patents Exports)
# =============================================================================

LENS_SAMPLE_CSV = """\
Jurisdiction,Kind,Display Key,Lens ID,Publication Date,Publication Year,Application Number,Application Date,Priority Numbers,Earliest Priority Date,Title,Abstract,Applicants,Inventors,Owners,URL,Cites Patent Count,Cited by Patent Count,Simple Family Size,Simple Family Members,CPC Classifications,IPCR Classifications,NPL Citation Count,Legal Status
CN,A,CN 115207312 A,101-202-303-404-505,2022-10-18,2022,CN 202210812345 A,2022-07-12,CN 202210812345 A,2022-07-12,"In-situ polymerized gel polymer electrolyte for lithium metal battery","A quasi-solid gel polymer electrolyte prepared via in-situ thermal polymerization of acrylate monomers with LiTFSI salt.","Contemporary Amperex Technology Co., Limited","ZHANG WEI;; LI MING","Contemporary Amperex Technology Co., Limited",https://www.lens.org/lens/patent/101-202-303-404-505,12,8,4,"CN 115207312 A;; US 2024/0047751 A1;; EP 4280321 A1;; WO 2023/011223 A1","H01M10/0565;; H01M10/052;; H01M10/0568","H01M 10/0565 (2010.01);; H01M 10/052 (2010.01)",5,ACTIVE
US,A1,US 2024/0047751 A1,101-202-303-404-506,2024-02-08,2024,US 18/251234,2023-01-10,CN 202210812345 A,2022-07-12,"In-situ polymerized gel polymer electrolyte for lithium metal battery","A quasi-solid gel polymer electrolyte prepared via in-situ thermal polymerization of acrylate monomers with LiTFSI salt.","CATL","Zhang, Wei;; Li, Ming","Contemporary Amperex Technology Co., Ltd.",https://www.lens.org/lens/patent/101-202-303-404-506,12,3,4,"WO 2023/011223 A1;; CN 115207312 A;; US 2024/0047751 A1;; EP 4280321 A1","H01M 10/0565;; H01M 10/0525","H01M 10/0565",5,PENDING
US,B2,US 11450890 B2,201-202-303-404-600,2022-09-20,2022,US 16/901234,2020-06-15,JP 2019112233 A,2019-06-18,"Sulfide solid electrolyte with high ionic conductivity and all-solid-state battery","An argyrodite-type sulfide solid electrolyte Li6PS5Cl with low interfacial resistance.","TOYOTA JIDOSHA KABUSHIKI KAISHA","SATO KENJI;; TANAKA HIROSHI","Toyota Motor Corporation",https://www.lens.org/lens/patent/201-202-303-404-600,15,24,7,"US 11450890 B2;; JP 2020205123 A;; EP 3754761 A1;; CN 112117488 A","H01M 10/0562;; H01M 10/052","H01M 10/0562",9,ACTIVE
US,A1,US 2023/0299345 A1,301-202-303-404-700,2023-09-21,2023,US 18/112233,2023-03-10,US 63/321456,2022-03-18,"Fluorinated solvent additive for sub-zero quasi-solid lithium metal batteries","A non-aqueous fluorinated solvent and gel polymer network for -40 C operation.","The Board of Trustees of the Leland Stanford Junior University","CUI, YI;; BAO, ZHENAN","",https://www.lens.org/lens/patent/301-202-303-404-700,6,11,3,"US 2023/0299345 A1;; WO 2023/178123 A1;; CN 118001234 A","H01M 10/0569;; H01M 10/0567;; H01M 10/0565","H01M 10/0569",14,PENDING
US,B2,US 11300111 B2,401-202-303-404-800,2022-04-12,2022,US 17/001122,2020-08-22,US 62/890123,2019-08-23,"Garnet ceramic separator for anode-free solid-state lithium battery","Thin dense LLZO solid-state separator under low stack pressure.","QuantumScape Battery, Inc.","HOLME, TIMOTHY;; SINGH, JAGDEEP","QuantumScape Corporation",https://www.lens.org/lens/patent/401-202-303-404-800,9,18,6,"US 11300111 B2;; WO 2021/041234 A1;; EP 4022678 A1","H01M 10/0562;; H01M 10/052","H01M 10/0562",7,ACTIVE
US,A1,US 2021/0111222 A1,501-202-303-404-900,2021-04-15,2021,US 16/888999,2020-02-01,US 62/800111,2019-02-02,"Solar photovoltaic inverter control method","MPPT tracking method for grid-tied solar inverters.","SolarEdge Technologies Ltd.","DOE, JOHN","",https://www.lens.org/lens/patent/501-202-303-404-900,2,1,1,"US 2021/0111222 A1","H02M 7/48","H02M 7/48",0,ACTIVE
"""

GOOGLE_PATENTS_SAMPLE_CSV = """\
search URL:,https://patents.google.com/?q=gel+polymer+electrolyte&cpc=H01M10%2f0565
id,title,assignee,inventor/author,priority date,filing/creation date,publication date,grant date,result link,cpc,family id,abstract
US-20230318012-A1,"Quasi-solid gel polymer electrolyte and secondary battery","LG Energy Solution, Ltd.","Kim, Min-Su, Park, Ji-Hoon",2021-09-01,2022-08-30,2023-10-05,,https://patents.google.com/patent/US20230318012A1/en,"H01M10/0565; H01M10/0567",FAM-LG-001,"Crosslinked gel polymer electrolyte containing fluorinated carbonate additive."
EP-4254567-A1,"Quasi-solid gel polymer electrolyte and secondary battery","LG ENERGY SOLUTION LTD.","Min-Su Kim; Ji-Hoon Park",2021-09-01,2022-08-30,2023-10-04,,https://patents.google.com/patent/EP4254567A1/en,"H01M 10/0565; H01M 10/0567",FAM-LG-001,"Crosslinked gel polymer electrolyte containing fluorinated carbonate additive."
CN-116544512-A,"In-situ solid-state polymer electrolyte with LiDFOB salt","Beijing WeLion New Energy Technology Co., Ltd.","LI HONG; CHEN LIQUAN",2022-01-15,2023-01-10,2023-08-04,,https://patents.google.com/patent/CN116544512A/en,"H01M 10/0565; H01M 10/0568",FAM-WL-002,"In-situ gelled quasi-solid electrolyte for high-safety semi-solid pouch cells."
WO-2024055123-A1,"Low-pressure halide solid electrolyte","Tsinghua Univ.","ZHANG QIANG; HUANG JIAQI",2022-09-12,2023-09-01,2024-03-14,,https://patents.google.com/patent/WO2024055123A1/en,"H01M 10/0562",FAM-THU-003,"Li3InCl6 halide composite solid electrolyte operating below 2 MPa."
"""

LENS_NESTED_JSON_PAYLOAD: Dict[str, Any] = {
    "total": 2,
    "data": [
        {
            "lens_id": "099-888-777-666-555",
            "jurisdiction": "WO",
            "doc_number": "2024112233",
            "kind": "A1",
            "date_published": "2024-05-30",
            "biblio": {
                "invention_title": [
                    {"text": "Solid-state sulfide electrolyte membrane", "lang": "en"}
                ],
                "application_reference": {"date": "2023-11-20", "doc_number": "PCT/KR2023/018001"},
                "priority_claims": {"earliest_claim": {"date": "2022-11-25"}},
                "parties": {
                    "applicants": [
                        {"extracted_name": {"value": "SAMSUNG SDI CO., LTD."}}
                    ],
                    "inventors": [
                        {"extracted_name": {"value": "LEE SANG-HO"}},
                        {"extracted_name": {"value": "CHOI JIN-WOO"}},
                    ],
                },
                "classifications_cpc": {
                    "classifications": [
                        {"symbol": "H01M10/0562"},
                        {"symbol": "H01M10/052"},
                    ]
                },
                "classifications_ipcr": {
                    "classifications": [{"symbol": "H01M 10/0562"}]
                },
                "references_cited": {"npl_count": 6},
                "cited_by": {"patent_count": 4},
            },
            "abstract": [
                {
                    "text": "A thin sulfide solid electrolyte sheet with thickness below 30 um.",
                    "lang": "en",
                }
            ],
            "families": {
                "simple_family": {
                    "size": 5,
                    "members": [
                        {"document_id": {"jurisdiction": "WO", "doc_number": "2024112233", "kind": "A1"}},
                        {"document_id": {"jurisdiction": "KR", "doc_number": "20240078901", "kind": "A"}},
                    ],
                }
            },
            "legal_status": {"patent_status": "PENDING"},
        },
        {
            "lens_id": "099-888-777-666-556",
            "jurisdiction": "KR",
            "doc_number": "20240078901",
            "kind": "A",
            "date_published": "2024-06-03",
            "biblio": {
                "invention_title": [
                    {"text": "Solid-state sulfide electrolyte membrane", "lang": "en"}
                ],
                "application_reference": {"date": "2022-11-25"},
                "parties": {
                    "applicants": [
                        {"extracted_name": {"value": "Samsung SDI"}}
                    ],
                    "inventors": [
                        {"extracted_name": {"value": "Lee, Sang-Ho"}},
                    ],
                },
                "classifications_cpc": {
                    "classifications": [{"symbol": "H01M 10/0562"}]
                },
            },
            "families": {
                "simple_family": {
                    "size": 5,
                    "members": [
                        {"document_id": {"jurisdiction": "KR", "doc_number": "20240078901", "kind": "A"}},
                        {"document_id": {"jurisdiction": "WO", "doc_number": "2024112233", "kind": "A1"}},
                    ],
                }
            },
        },
    ],
}

GOOGLE_PATENTS_JSON_PAYLOAD: List[Dict[str, Any]] = [
    {
        "publication_number": "US-20240099881-A1",
        "title": "Non-flammable localized high-concentration gel electrolyte",
        "abstract": "Fluorinated ether diluent and LiFSI salt polymerized in situ.",
        "assignee_harmonized": ["Guangzhou Tinci Materials Technology Co., Ltd."],
        "inventor_harmonized": ["WANG LEI", "ZHAO MING"],
        "filing_date": "2023-04-11",
        "publication_date": "2024-03-28",
        "priority_date": "2022-04-15",
        "cpc": ["H01M10/0565", "H01M10/0568", "H01M10/0569"],
        "family_id": "88123456",
        "url": "https://patents.google.com/patent/US20240099881A1/en",
    },
    {
        "publication_number": "US-20230411678-A1",
        "title": "Composite polymer-sulfide electrolyte for EV pouch cell",
        "abstract": "Hybrid electrolyte layer combining PVDF-HFP and argyrodite.",
        "assignee": "Tesla, Inc.",
        "inventor/author": "Smith, Alice; Brown, Robert",
        "filing_date": "2022-06-20",
        "publication_date": "2023-12-21",
        "priority_date": "2021-06-25",
        "cpc": "H01M 10/0562; H01M 10/0565",
        "family_id": "88990011",
    },
]

SAMPLE_CLAIM1_TEXT = """\
1. A quasi-solid gel polymer electrolyte for a lithium metal battery, comprising:
(a) 5 wt% to 25 wt% of a crosslinked poly(ethylene glycol) diacrylate polymer network formed by in-situ thermal polymerization at 60 °C to 80 °C for 2 hours;
(b) 1.0 M to 2.0 M of a lithium salt selected from LiTFSI and LiDFOB;
(c) 15 wt% to 35 wt% of a non-aqueous fluorinated carbonate solvent mixture comprising FEC and FEMC in a volume ratio of 1:3 to 1:5; and
(d) 1 wt% to 5 wt% of a flame-retardant phosphate additive;
wherein the gel polymer electrolyte has a thickness of 15 µm to 30 µm, exhibits an ionic conductivity of at least 1.5 mS/cm at 25 °C, and achieves dendrite-free cycling over 500 cycles with 90% capacity retention.
"""

SAMPLE_NARROW_CLAIM1_TEXT = """\
1. An all-solid-state electrolyte membrane consisting of:
85 wt% to 92 wt% of Li6PS5Cl argyrodite powder having a particle size D50 of 0.5 µm to 1.5 µm, and
8 wt% to 15 wt% of a PTFE fibrillated binder,
prepared strictly by dry-process roll-to-roll calendering at 80 °C to 110 °C to form a free-standing film having a thickness of 20 µm to 35 µm.
"""

SAMPLE_BROAD_CLAIM1_TEXT = """\
1. A secondary battery comprising a cathode, an anode comprising lithium, and a solid-state electrolyte disposed between the cathode and the anode.
"""


def _pdf_escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
    )


def _build_patent_pdf_bytes(pages_lines: List[List[str]]) -> bytes:
    """Create a spec-compliant multi-page Google Patents-style PDF 1.4 using only stdlib."""
    title = "US20240047751A1 - In-situ polymerized gel polymer electrolyte"
    objects: List[bytes] = []
    page_ids = [5 + 2 * idx for idx in range(len(pages_lines))]
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)

    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages_lines)} >>".encode("ascii"))
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    objects.append(f"<< /Title ({_pdf_escape(title)}) >>".encode("latin-1", "replace"))

    for idx, lines in enumerate(pages_lines):
        page_id = 5 + 2 * idx
        content_id = page_id + 1
        stream_cmds = ["BT", "/F1 10 Tf"]
        y = 750
        for line in lines:
            stream_cmds.append(f"1 0 0 1 48 {y} Tm ({_pdf_escape(line)}) Tj")
            y -= 14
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


# =============================================================================
# 1. Parser Tests: Normalization, Auto-Detection, Lens & Google Patents CSV/JSON
# =============================================================================


class TestPatentParserHelpers:
    """Tests for publication number & IPC/CPC normalization and preset filters."""

    def test_normalize_publication_number_formats(self) -> None:
        assert normalize_publication_number("US 2024/0047751 A1") == "US20240047751A1"
        assert normalize_publication_number("US-20230318012-A1") == "US20230318012A1"
        assert normalize_publication_number("cn 115207312 a") == "CN115207312A"
        assert normalize_publication_number("WO/2023/011223 A1") == "WO2023011223A1"

    def test_normalize_ipc_cpc_code_variants(self) -> None:
        assert normalize_ipc_cpc_code("H01M10/0565") == "H01M 10/0565"
        assert normalize_ipc_cpc_code("h01m  10/0562 (2010.01)") == "H01M 10/0562"
        assert normalize_ipc_cpc_code("H01M 10/0525:20130101") == "H01M 10/0525"
        assert normalize_ipc_cpc_code("  H01M 10/0569  ") == "H01M 10/0569"
        assert normalize_ipc_cpc_code("") is None

    def test_match_ipc_cpc_presets_all_six_targets(self) -> None:
        codes = [
            "H01M10/0525",  # subgroup of H01M 10/052
            "H01M 10/0562 (2010.01)",
            "H01M10/0565",
            "H01M 10/0567",
            "H01M 10/0568",
            "H01M10/0569",
            "H02M 7/48",  # unrelated solar inverter
        ]
        matched = match_ipc_cpc_presets(codes)
        assert matched == [
            "H01M 10/052",
            "H01M 10/0562",
            "H01M 10/0565",
            "H01M 10/0567",
            "H01M 10/0568",
            "H01M 10/0569",
        ]

    def test_get_presets_for_track(self) -> None:
        ssb_presets = get_presets_for_track(TechTrack.SSB)
        assert "H01M 10/0562" in ssb_presets
        assert "H01M 10/052" in ssb_presets
        assert "H01M 10/0565" not in ssb_presets

        qse_presets = get_presets_for_track(TechTrack.QSE_LMB)
        assert "H01M 10/0565" in qse_presets
        assert "H01M 10/0567" in qse_presets
        assert "H01M 10/0568" in qse_presets
        assert "H01M 10/0569" in qse_presets


class TestLensAndGooglePatentsParsing:
    """Tests for Lens.org and Google Patents CSV/JSON parsers and auto-detection."""

    def test_parse_lens_csv_normalizes_fields_and_derives_consistent_family_ids(self) -> None:
        records = parse_lens_csv(LENS_SAMPLE_CSV)
        assert len(records) == 6
        assert all(isinstance(r, PatentRecord) for r in records)
        assert all(r.source_format == "lens" for r in records)

        # First two rows are CN and US members of the same CATL Simple Family
        cn_rec, us_rec = records[0], records[1]
        assert cn_rec.publication_number == "CN115207312A"
        assert us_rec.publication_number == "US20240047751A1"
        assert cn_rec.jurisdiction == "CN"
        assert us_rec.jurisdiction == "US"
        assert cn_rec.simple_family_id == us_rec.simple_family_id
        assert cn_rec.simple_family_size == 4
        # Corporate comma inside assignee MUST be preserved (not split into "Limited")
        assert cn_rec.raw_assignees == ["Contemporary Amperex Technology Co., Limited"]
        assert cn_rec.inventors == ["ZHANG WEI", "LI MING"]
        assert cn_rec.priority_year == 2022
        assert cn_rec.filing_year == 2022
        assert cn_rec.publication_year == 2022
        assert cn_rec.npl_citations_count == 5
        assert cn_rec.forward_citations_count == 8
        assert "H01M 10/0565" in cn_rec.cpc_codes
        assert "H01M 10/052" in cn_rec.cpc_codes
        # Legacy Lens-ID URLs in CSV are automatically upgraded to publication-number URLs
        assert cn_rec.patent_url == "https://www.lens.org/lens/patent/CN_115207312_A"
        assert us_rec.patent_url == "https://www.lens.org/lens/patent/US_2024_0047751_A1"
        assert all(
            r.patent_url
            and r.patent_url.startswith("https://www.lens.org/lens/patent/")
            and not is_lens_id_patent_url(r.patent_url)
            for r in records
        )

    def test_parse_google_patents_csv_skips_preamble_and_preserves_corporate_commas(self) -> None:
        records = parse_google_patents_csv(GOOGLE_PATENTS_SAMPLE_CSV)
        assert len(records) == 4
        assert all(r.source_format == "google_patents" for r in records)

        lg_us, lg_ep, welion, thu = records
        assert lg_us.publication_number == "US20230318012A1"
        assert lg_ep.publication_number == "EP4254567A1"
        assert lg_us.simple_family_id == "FAM-LG-001"
        assert lg_ep.simple_family_id == "FAM-LG-001"
        # "LG Energy Solution, Ltd." must NOT be split at the comma before "Ltd."
        assert lg_us.raw_assignees == ["LG Energy Solution, Ltd."]
        assert welion.raw_assignees == ["Beijing WeLion New Energy Technology Co., Ltd."]
        assert lg_us.priority_year == 2021
        assert lg_us.filing_year == 2022
        assert lg_us.publication_year == 2023
        assert "H01M 10/0565" in lg_us.cpc_codes
        assert "H01M 10/0567" in lg_us.cpc_codes
        assert lg_us.patent_url == "https://patents.google.com/patent/US20230318012A1/en"
        assert len(lg_us.inventors) == 2

    def test_parse_lens_nested_json_payload(self) -> None:
        records = parse_lens_json(json.dumps(LENS_NESTED_JSON_PAYLOAD))
        assert len(records) == 2
        wo_rec, kr_rec = records
        assert wo_rec.publication_number == "WO2024112233A1"
        assert kr_rec.publication_number == "KR20240078901A"
        assert wo_rec.simple_family_id == kr_rec.simple_family_id
        assert wo_rec.simple_family_size == 5
        assert wo_rec.raw_assignees == ["SAMSUNG SDI CO., LTD."]
        assert wo_rec.inventors == ["LEE SANG-HO", "CHOI JIN-WOO"]
        assert wo_rec.priority_year == 2022
        assert wo_rec.filing_year == 2023
        assert wo_rec.publication_year == 2024
        assert wo_rec.npl_citations_count == 6
        assert wo_rec.forward_citations_count == 4
        assert "H01M 10/0562" in wo_rec.cpc_codes
        assert wo_rec.patent_url == "https://www.lens.org/lens/patent/WO_2024_112233_A1"
        assert kr_rec.patent_url == "https://www.lens.org/lens/patent/KR_20240078901_A"

    def test_lens_patent_url_builder_formats_all_jurisdictions_and_upgrades_legacy_ids(self) -> None:
        # Display Key and compact publication number parity across all demo jurisdictions
        cases = [
            ("US 11735767 B2", "US11735767B2", "https://www.lens.org/lens/patent/US_11735767_B2"),
            ("US 2025/0357535 A1", "US20250357535A1", "https://www.lens.org/lens/patent/US_2025_0357535_A1"),
            ("US 2024/0234803 A9", "US20240234803A9", "https://www.lens.org/lens/patent/US_2024_0234803_A9"),
            ("WO 2023/008970 A1", "WO2023008970A1", "https://www.lens.org/lens/patent/WO_2023_008970_A1"),
            ("WO 2024/220944 A2", "WO2024220944A2", "https://www.lens.org/lens/patent/WO_2024_220944_A2"),
            ("EP 4383394 A1", "EP4383394A1", "https://www.lens.org/lens/patent/EP_4383394_A1"),
            ("EP 4746100 A4", "EP4746100A4", "https://www.lens.org/lens/patent/EP_4746100_A4"),
            ("EP 4318706 B1", "EP4318706B1", "https://www.lens.org/lens/patent/EP_4318706_B1"),
            ("CN 122474694 A", "CN122474694A", "https://www.lens.org/lens/patent/CN_122474694_A"),
            ("KR 20260001158 A", "KR20260001158A", "https://www.lens.org/lens/patent/KR_20260001158_A"),
            ("KR 102977060 B1", "KR102977060B1", "https://www.lens.org/lens/patent/KR_102977060_B1"),
            ("TW 202143540 A", "TW202143540A", "https://www.lens.org/lens/patent/TW_202143540_A"),
            ("ES 3036895 T3", "ES3036895T3", "https://www.lens.org/lens/patent/ES_3036895_T3"),
            ("HU E071924 T2", "HUE071924T2", "https://www.lens.org/lens/patent/HU_E071924_T2"),
        ]
        for display_key, compact_pub, expected in cases:
            assert build_lens_patent_url(display_key=display_key) == expected
            assert build_lens_patent_url(compact_pub) == expected
            assert build_lens_patent_url(display_key) == expected

        # Structured Lens JSON fields & hyphenated Google Patents IDs
        assert (
            build_lens_patent_url(jurisdiction="US", doc_number="20250357535", kind="A1")
            == "https://www.lens.org/lens/patent/US_2025_0357535_A1"
        )
        assert (
            build_lens_patent_url(jurisdiction="WO", doc_number="2023008970", kind="A1")
            == "https://www.lens.org/lens/patent/WO_2023_008970_A1"
        )
        assert (
            build_lens_patent_url("US-20230318012-A1")
            == "https://www.lens.org/lens/patent/US_2023_0318012_A1"
        )
        assert build_lens_patent_url("") is None
        assert build_lens_patent_url("Draft Claim") is None

        # Legacy Lens-ID URL detection (including X check digits)
        assert is_lens_id_patent_url("https://lens.org/059-980-542-194-725")
        assert is_lens_id_patent_url("https://lens.org/116-699-079-813-82X")
        assert is_lens_id_patent_url("https://www.lens.org/lens/patent/059-980-542-194-725")
        assert not is_lens_id_patent_url("https://www.lens.org/lens/patent/US_11735767_B2")
        assert not is_lens_id_patent_url("https://patents.google.com/patent/US11735767B2/en")

        # Upgrade legacy short/full Lens-ID URLs, canonicalize malformed pub URLs, preserve GP URLs
        assert (
            normalize_lens_patent_url(
                "https://lens.org/059-980-542-194-725",
                pub_number="US11735767B2",
            )
            == "https://www.lens.org/lens/patent/US_11735767_B2"
        )
        assert (
            normalize_lens_patent_url(
                "https://www.lens.org/lens/patent/197-578-395-729-440",
                display_key="US 2025/0357535 A1",
            )
            == "https://www.lens.org/lens/patent/US_2025_0357535_A1"
        )
        assert (
            normalize_lens_patent_url("https://www.lens.org/lens/patent/US_20250357535_A1")
            == "https://www.lens.org/lens/patent/US_2025_0357535_A1"
        )
        assert (
            normalize_lens_patent_url("https://patents.google.com/patent/US11735767B2/en")
            == "https://patents.google.com/patent/US11735767B2/en"
        )
        assert (
            normalize_lens_patent_url("https://www.lens.org/lens/search/patent/list?q=electrolyte")
            is None
        )

        # Deduplicator also upgrades manually constructed records carrying legacy Lens-ID URLs
        legacy_rec = PatentRecord(
            publication_number="US11735767B2",
            title="Composition for gel polymer electrolyte",
            jurisdiction="US",
            raw_assignees=["LG Energy Solution, Ltd."],
            patent_url="https://lens.org/059-980-542-194-725",
            source_format="lens",
        )
        fams = deduplicate_simple_families([legacy_rec])
        assert len(fams) == 1
        assert fams[0].patent_url == "https://www.lens.org/lens/patent/US_11735767_B2"

    def test_parse_google_patents_json_payload(self) -> None:
        records = parse_google_patents_json(GOOGLE_PATENTS_JSON_PAYLOAD)
        assert len(records) == 2
        tinci, tesla = records
        assert tinci.publication_number == "US20240099881A1"
        assert tinci.simple_family_id == "88123456"
        assert tinci.raw_assignees == ["Guangzhou Tinci Materials Technology Co., Ltd."]
        assert tinci.cpc_codes == ["H01M 10/0565", "H01M 10/0568", "H01M 10/0569"]
        assert tesla.publication_number == "US20230411678A1"
        assert tesla.raw_assignees == ["Tesla, Inc."]
        assert tesla.patent_url == "https://patents.google.com/patent/US20230411678A1/en"

    def test_auto_detect_and_parse_from_path_bytes_and_stream(self, tmp_path: Path) -> None:
        lens_file = tmp_path / "lens_export.csv"
        lens_file.write_text(LENS_SAMPLE_CSV, encoding="utf-8")

        gp_file = tmp_path / "gp_export.csv"
        gp_file.write_text(GOOGLE_PATENTS_SAMPLE_CSV, encoding="utf-8")

        assert detect_patent_source_format(LENS_SAMPLE_CSV) == "lens"
        assert detect_patent_source_format(GOOGLE_PATENTS_SAMPLE_CSV) == "google_patents"
        assert detect_patent_source_format(json.dumps(LENS_NESTED_JSON_PAYLOAD)) == "lens"
        assert detect_patent_source_format(json.dumps(GOOGLE_PATENTS_JSON_PAYLOAD)) == "google_patents"

        from_path = parse_patents(lens_file)
        from_bytes = parse_patents(GOOGLE_PATENTS_SAMPLE_CSV.encode("utf-8"))
        from_stream = parse_patents(io.BytesIO(json.dumps(LENS_NESTED_JSON_PAYLOAD).encode("utf-8")), filename="lens.json")

        assert len(from_path) == 6
        assert len(from_bytes) == 4
        assert len(from_stream) == 2

    def test_filter_patents_by_ipc_cpc_presets_and_track(self) -> None:
        records = parse_lens_csv(LENS_SAMPLE_CSV)
        # Filtering by all 6 default Li-ion presets drops the H02M 7/48 solar inverter patent
        battery_only = filter_patents_by_ipc_cpc(records)
        assert len(battery_only) == 5
        assert all(r.publication_number != "US20210111222A1" for r in battery_only)

        # Filter strictly to H01M 10/0565 (QSE / Gel-Polymer)
        qse_only = filter_patents_by_ipc_cpc(records, preset_codes=["H01M 10/0565"])
        assert {r.publication_number for r in qse_only} == {
            "CN115207312A",
            "US20240047751A1",
            "US20230299345A1",
        }

        # Filter by H01M 10/0562 (Solid electrolytes)
        ssb_only = filter_patents_by_ipc_cpc(records, preset_codes=["H01M10/0562"])
        assert {r.publication_number for r in ssb_only} == {
            "US11450890B2",
            "US11300111B2",
        }

        # Filter by TechTrack.SSB
        ssb_track = filter_patents_by_ipc_cpc(records, track=TechTrack.SSB)
        assert "US11450890B2" in {r.publication_number for r in ssb_track}
        assert "US20210111222A1" not in {r.publication_number for r in ssb_track}

    def test_parse_patents_deduplicates_identical_publication_numbers(self) -> None:
        dup_json = [
            {
                "publication_number": "US-20240099881-A1",
                "title": "Short title",
                "assignee": "Tesla, Inc.",
                "cpc": "H01M 10/0562",
            },
            {
                "publication_number": "US 2024/0099881 A1",
                "title": "Non-flammable localized high-concentration gel electrolyte",
                "abstract": "Detailed abstract text here.",
                "assignee": "Tesla, Inc.",
                "cpc": "H01M 10/0562; H01M 10/0565",
            },
        ]
        records = parse_google_patents_json(dup_json)
        assert len(records) == 1
        assert records[0].abstract == "Detailed abstract text here."
        assert set(records[0].cpc_codes) == {"H01M 10/0562", "H01M 10/0565"}


# =============================================================================
# 2. Analyzer Tests: Simple Family Dedup & Family-Size Ranking
# =============================================================================


class TestSimpleFamilyDedupAndRanking:
    """Tests for Simple Family deduplication and family-size ranking."""

    def test_deduplicate_simple_families_merges_members_and_ranks_by_size(self) -> None:
        lens_records = filter_patents_by_ipc_cpc(parse_lens_csv(LENS_SAMPLE_CSV))
        gp_records = parse_google_patents_csv(GOOGLE_PATENTS_SAMPLE_CSV)
        combined = [*lens_records, *gp_records]  # 5 + 4 = 9 raw records

        normalized = cluster_and_normalize_assignees(combined)
        families = deduplicate_simple_families(normalized)

        # CATL (2 raw -> 1 family), Toyota (1), Stanford (1), QuantumScape (1),
        # LGES (2 raw -> 1 family), WeLion (1), Tsinghua (1) => 7 unique families
        assert len(families) == 7
        assert all(isinstance(f, PatentFamilySummary) for f in families)

        # Ranked descending by family_size: Toyota (7), QuantumScape (6), CATL (4), Stanford (3), LGES (2), ...
        sizes = [f.family_size for f in families]
        assert sizes == sorted(sizes, reverse=True)
        assert families[0].normalized_assignee == "Toyota"
        assert families[0].family_size == 7
        assert families[1].normalized_assignee == "QuantumScape"
        assert families[1].family_size == 6

        # CATL family should merge CN115207312A & US20240047751A1 and pick US representative
        catl_fam = next(f for f in families if f.normalized_assignee == "CATL")
        assert set(catl_fam.member_pub_numbers) == {"CN115207312A", "US20240047751A1"}
        assert catl_fam.representative_pub_number == "US20240047751A1"
        assert catl_fam.family_size == 4
        assert {"CN", "US"}.issubset(set(catl_fam.jurisdictions))
        assert catl_fam.earliest_year == 2022

        # LGES family should merge US + EP into family_size == 2
        lges_fam = next(f for f in families if f.normalized_assignee == "LG Energy Solution")
        assert lges_fam.family_size == 2
        assert set(lges_fam.jurisdictions) == {"US", "EP"}

    def test_rank_families_by_size_respects_top_n(self) -> None:
        records = cluster_and_normalize_assignees(
            filter_patents_by_ipc_cpc(parse_lens_csv(LENS_SAMPLE_CSV))
        )
        families = deduplicate_simple_families(records)
        top2 = rank_families_by_size(families, top_n=2)
        assert len(top2) == 2
        assert top2[0].family_size >= top2[1].family_size
        assert top2[0].normalized_assignee == "Toyota"


# =============================================================================
# 3. Analyzer Tests: rapidfuzz Assignee Normalization & Categorization
# =============================================================================


class TestAssigneeNormalizationAndCategorization:
    """Tests for rapidfuzz assignee normalization, fuzzy clustering, and 4-bucket categorization."""

    @pytest.mark.parametrize(
        "raw_name,expected_canonical,expected_category",
        [
            ("Contemporary Amperex Technology Co., Limited", "CATL", AssigneeCategory.CELL_MAKER),
            ("CATL", "CATL", AssigneeCategory.CELL_MAKER),
            ("LG Energy Solution, Ltd.", "LG Energy Solution", AssigneeCategory.CELL_MAKER),
            ("LG ENERGY SOLUTION LTD.", "LG Energy Solution", AssigneeCategory.CELL_MAKER),
            ("SAMSUNG SDI CO., LTD.", "Samsung SDI", AssigneeCategory.CELL_MAKER),
            ("FinDreams Battery Co., Ltd.", "BYD", AssigneeCategory.CELL_MAKER),
            ("TOYOTA JIDOSHA KABUSHIKI KAISHA", "Toyota", AssigneeCategory.AUTO_OEM),
            ("Toyota Motor Corporation", "Toyota", AssigneeCategory.AUTO_OEM),
            ("Tesla, Inc.", "Tesla", AssigneeCategory.AUTO_OEM),
            ("Hyundai Motor Company", "Hyundai Motor", AssigneeCategory.AUTO_OEM),
            (
                "The Board of Trustees of the Leland Stanford Junior University",
                "Stanford University",
                AssigneeCategory.UNIVERSITY_INSTITUTE,
            ),
            ("Tsinghua Univ.", "Tsinghua University", AssigneeCategory.UNIVERSITY_INSTITUTE),
            ("Chinese Academy of Sciences", "Chinese Academy of Sciences", AssigneeCategory.UNIVERSITY_INSTITUTE),
            ("QuantumScape Battery, Inc.", "QuantumScape", AssigneeCategory.MATERIAL_STARTUP),
            ("Beijing WeLion New Energy Technology Co., Ltd.", "WeLion", AssigneeCategory.MATERIAL_STARTUP),
            ("Guangzhou Tinci Materials Technology Co., Ltd.", "Tinci Materials", AssigneeCategory.MATERIAL_STARTUP),
            ("Solid Power Operating, Inc.", "Solid Power", AssigneeCategory.MATERIAL_STARTUP),
        ],
    )
    def test_canonical_assignee_normalization_and_categories(
        self,
        raw_name: str,
        expected_canonical: str,
        expected_category: AssigneeCategory,
    ) -> None:
        canonical, category = normalize_assignee(raw_name)
        assert canonical == expected_canonical
        assert category == expected_category

    def test_dynamic_fuzzy_clustering_merges_unknown_company_variants(self) -> None:
        r1 = PatentRecord(
            publication_number="US20240100001A1",
            title="Gel electrolyte A",
            raw_assignees=["NovaIon Solid Electrolytes Inc."],
            cpc_codes=["H01M 10/0565"],
        )
        r2 = PatentRecord(
            publication_number="EP4300002A1",
            title="Gel electrolyte B",
            raw_assignees=["NOVAION SOLID ELECTROLYTE CORP."],
            cpc_codes=["H01M 10/0565"],
        )
        r3 = PatentRecord(
            publication_number="US20240100003A1",
            title="Unrelated polymer",
            raw_assignees=["Pacific CryoBattery Labs LLC"],
            cpc_codes=["H01M 10/0569"],
        )
        normalized = cluster_and_normalize_assignees([r1, r2, r3])
        assert normalized[0].normalized_assignee == normalized[1].normalized_assignee
        assert normalized[0].normalized_assignee != normalized[2].normalized_assignee
        assert normalized[0].assignee_category == AssigneeCategory.MATERIAL_STARTUP

    def test_categorize_assignee_unknown_universities_and_startups(self) -> None:
        assert categorize_assignee("University of Waterloo") == AssigneeCategory.UNIVERSITY_INSTITUTE
        assert categorize_assignee("Fraunhofer Institute for Silicate Research") == AssigneeCategory.UNIVERSITY_INSTITUTE
        assert categorize_assignee("AlphaGel Battery Materials GmbH") == AssigneeCategory.MATERIAL_STARTUP
        assert categorize_assignee("Unknown") == AssigneeCategory.OTHER

    def test_rapidfuzz_primary_backend_is_called_when_available(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Verify analyzer delegates directly to rapidfuzz.fuzz when installed."""
        calls: List[str] = []

        class _FakeFuzz:
            @staticmethod
            def token_sort_ratio(a: str, b: str) -> float:
                calls.append(f"sort:{a}|{b}")
                return 96.0 if "catl" in a or "contemporary amperex" in a and "contemporary amperex" in b else 10.0

            @staticmethod
            def token_set_ratio(a: str, b: str) -> float:
                calls.append(f"set:{a}|{b}")
                return 96.0 if a == b else 20.0

            @staticmethod
            def ratio(a: str, b: str) -> float:
                calls.append(f"ratio:{a}|{b}")
                return 95.0 if a == b else 15.0

        fake_rf = types.SimpleNamespace(fuzz=_FakeFuzz)
        monkeypatch.setattr("patents.analyzer._import_rapidfuzz", lambda: fake_rf)

        assert get_fuzzy_backend() == "rapidfuzz"
        # Exercise a slightly misspelled company name that bypasses exact alias lookup and hits fuzzy matcher
        canon, cat = normalize_assignee("Contemporary Amperex Technolog Co")
        assert len(calls) > 0
        assert canon == "CATL"
        assert cat == AssigneeCategory.CELL_MAKER


# =============================================================================
# 4. Analyzer Tests: Assignee x CPC White-Space Matrix
# =============================================================================


class TestWhitespaceMatrix:
    """Tests for Assignee x CPC sub-technology white-space matrix."""

    def test_build_whitespace_matrix_counts_unique_families_across_six_presets(self) -> None:
        lens_records = filter_patents_by_ipc_cpc(parse_lens_csv(LENS_SAMPLE_CSV))
        gp_records = parse_google_patents_csv(GOOGLE_PATENTS_SAMPLE_CSV)
        families = deduplicate_simple_families(
            cluster_and_normalize_assignees([*lens_records, *gp_records])
        )

        matrix = build_whitespace_matrix(families)
        assert "CATL" in matrix
        assert "Toyota" in matrix
        assert "Stanford University" in matrix

        # CATL had 2 raw records (CN + US) in the SAME Simple Family -> MUST count as 1, not 2!
        assert matrix["CATL"]["H01M 10/0565"] == 1
        assert matrix["CATL"]["H01M 10/052"] == 1
        assert matrix["CATL"]["H01M 10/0562"] == 0

        # Toyota has 1 family in H01M 10/0562 and 0 in H01M 10/0565
        assert matrix["Toyota"]["H01M 10/0562"] == 1
        assert matrix["Toyota"]["H01M 10/0565"] == 0

        # Every row has all 6 canonical preset columns
        expected_cols = {
            "H01M 10/052",
            "H01M 10/0562",
            "H01M 10/0565",
            "H01M 10/0567",
            "H01M 10/0568",
            "H01M 10/0569",
        }
        for row in matrix.values():
            assert set(row.keys()) == expected_cols

    def test_identify_whitespace_opportunities_ranks_least_crowded_cpcs(self) -> None:
        from scouting.domain_config import IPC_CPC_PRESETS

        lens_records = filter_patents_by_ipc_cpc(parse_lens_csv(LENS_SAMPLE_CSV))
        families = deduplicate_simple_families(cluster_and_normalize_assignees(lens_records))
        matrix = build_whitespace_matrix(families)
        opportunities = identify_whitespace_opportunities(matrix)

        assert len(opportunities) == 6
        # Sorted ascending by total family count (least crowded first)
        counts = [item["total_families"] for item in opportunities]
        assert counts == sorted(counts)
        assert opportunities[0]["cpc_code"] in {"H01M 10/0567", "H01M 10/0568", "H01M 10/0569"}

        # Every opportunity carries finalized en / zh / zh-HK labels from IPC_CPC_PRESETS
        for opp in opportunities:
            preset = IPC_CPC_PRESETS[opp["cpc_code"]]
            assert opp["label_en"] == preset.label_en
            assert opp["label_zh"] == preset.label_zh
            assert opp["label_zh_hk"] == preset.label_zh_hk
            assert preset.get_label("en") == preset.label_en
            assert preset.get_label("zh") == preset.label_zh
            assert preset.get_label("zh-HK") == preset.label_zh_hk
            assert preset.label_zh_hk != preset.label_zh


# =============================================================================
# 5. Analyzer Tests: Tab 1 PI / Institution-to-Patent Crossover Matcher
# =============================================================================


class TestPaperToPatentCrossover:
    """Tests for fuzzy PI and institution crossover between Tab 1 papers and Tab 3 patents."""

    def test_matches_pi_inventors_and_institutions_without_false_surname_collisions(self) -> None:
        lens_records = filter_patents_by_ipc_cpc(parse_lens_csv(LENS_SAMPLE_CSV))
        gp_records = parse_google_patents_csv(GOOGLE_PATENTS_SAMPLE_CSV)
        families = deduplicate_simple_families(
            cluster_and_normalize_assignees([*lens_records, *gp_records])
        )

        papers = [
            PaperRecord(
                paper_id="W1001",
                title="Fluorinated gel polymer electrolytes for -40 C Li-metal batteries",
                authors=["Zhiao Yu", "Zhenan Bao", "Yi Cui"],
                last_author_pi="Yi Cui",
                institutions=["Stanford University"],
                year=2023,
            ),
            LiteratureScoutEntry(
                paper=PaperRecord(
                    paper_id="W1002",
                    title="Low-pressure halide solid electrolytes for practical pouch cells",
                    authors=["Jiaqi Huang", "Qiang Zhang"],
                    last_author_pi="Qiang Zhang",
                    institutions=["Tsinghua University"],
                    year=2024,
                )
            ),
            PaperRecord(
                paper_id="W1003",
                title="In-situ gel polymer for high-safety EV cells",
                authors=["Ming Li", "Wei Zhang"],
                last_author_pi="Wei Zhang",
                institutions=["Contemporary Amperex Technology Co., Ltd."],
                year=2023,
            ),
            PaperRecord(
                paper_id="W1004",
                title="Unrelated sodium-ion cathode paper",
                authors=["Jane Smith", "Robert Johnson"],
                last_author_pi="Robert Johnson",
                institutions=["MIT"],
                year=2022,
            ),
        ]

        matches = match_papers_to_patents(papers, families)
        assert len(matches) >= 5
        assert all(isinstance(m, PaperToPatentMatch) for m in matches)

        # Yi Cui -> Stanford patent (both inventor_pi and institution_assignee)
        cui_pi = [
            m for m in matches
            if m.paper_id == "W1001" and m.match_type == "inventor_pi"
        ]
        assert len(cui_pi) == 1
        assert cui_pi[0].patent_pub_number == "US20230299345A1"
        assert cui_pi[0].fuzzy_score >= 90.0

        cui_inst = [
            m for m in matches
            if m.paper_id == "W1001" and m.match_type == "institution_assignee"
        ]
        assert len(cui_inst) == 1
        assert cui_inst[0].patent_assignee == "Stanford University"

        # Qiang Zhang MUST match Tsinghua patent (ZHANG QIANG) and MUST NOT match CATL's ZHANG WEI!
        qiang_pi = [
            m for m in matches
            if m.paper_id == "W1002" and m.match_type == "inventor_pi"
        ]
        assert len(qiang_pi) == 1
        assert qiang_pi[0].patent_pub_number == "WO2024055123A1"

        # Wei Zhang MUST match CATL's ZHANG WEI and MUST NOT match Tsinghua's ZHANG QIANG!
        wei_pi = [
            m for m in matches
            if m.paper_id == "W1003" and m.match_type == "inventor_pi"
        ]
        assert len(wei_pi) == 1
        assert wei_pi[0].patent_assignee == "CATL"

        # Unrelated paper W1004 has zero matches
        assert not any(m.paper_id == "W1004" for m in matches)

    def test_matches_initial_name_variant_like_y_cui(self) -> None:
        families = deduplicate_simple_families(
            cluster_and_normalize_assignees(parse_lens_csv(LENS_SAMPLE_CSV))
        )
        paper = PaperRecord(
            paper_id="W2001",
            title="Sub-zero fluorinated electrolyte",
            authors=["Z. Bao", "Y. Cui"],
            last_author_pi="Y. Cui",
            institutions=[],
            year=2023,
        )
        matches = match_papers_to_patents([paper], families)
        assert len(matches) == 1
        assert matches[0].match_type == "inventor_pi"
        assert matches[0].patent_pub_number == "US20230299345A1"


# =============================================================================
# 6. Analyzer Tests: Claim 1 Structured Breakdown (Text Paste & PDF)
# =============================================================================


class TestClaim1Breakdown:
    """Tests for Claim 1 extraction from text or PDF and structured Claim1ReviewCard breakdown."""

    def test_analyze_claim1_text_extracts_bounds_ranges_limitations_whitespace_and_performance(
        self,
    ) -> None:
        card = analyze_claim1(
            SAMPLE_CLAIM1_TEXT,
            patent_number="US20240047751A1",
            assignee="CATL",
        )
        assert isinstance(card, Claim1ReviewCard)
        assert card.patent_number == "US20240047751A1"
        assert card.assignee == "CATL"
        assert len(card.core_composition_bounds) >= 3
        assert any("LiTFSI" in item or "LiDFOB" in item for item in card.core_composition_bounds)
        assert any("FEC" in item or "FEMC" in item or "fluorinated" in item.lower() for item in card.core_composition_bounds)

        # Numerical ranges captured
        assert len(card.numerical_ranges_claimed) >= 4
        joined_ranges = " | ".join(card.numerical_ranges_claimed)
        assert "5 wt% to 25 wt%" in joined_ranges or "5" in joined_ranges
        assert "15" in joined_ranges and "30" in joined_ranges
        assert "1.5 mS/cm" in joined_ranges

        # Process & structural limitations
        assert len(card.process_or_structural_limitations) >= 2
        joined_proc = " ".join(card.process_or_structural_limitations).lower()
        assert "in-situ" in joined_proc or "crosslinked" in joined_proc

        # Unverified performance claims flagged
        assert len(card.unverified_performance_claims) >= 2
        joined_perf = " ".join(card.unverified_performance_claims).lower()
        assert "conductivity" in joined_perf or "dendrite-free" in joined_perf

        # Actionable whitespace opportunities & design-around notes
        assert len(card.whitespace_opportunities) >= 2
        assert card.design_around_notes is not None and len(card.design_around_notes) > 20
        assert card.risk_level in ("low", "medium", "high")

    def test_claim1_risk_level_differentiates_narrow_closed_vs_broad_open_claims(self) -> None:
        narrow_card = analyze_claim1(SAMPLE_NARROW_CLAIM1_TEXT, patent_number="US11450890B2")
        broad_card = analyze_claim1(SAMPLE_BROAD_CLAIM1_TEXT, patent_number="US9999999B2")

        assert narrow_card.risk_level == "low"
        assert broad_card.risk_level == "high"
        assert any("consisting of" in s.lower() for s in narrow_card.process_or_structural_limitations)

    def test_extract_claim1_from_full_patent_text_and_real_pdf_bytes(self) -> None:
        pdf_bytes = _build_patent_pdf_bytes(
            [
                [
                    "(10) Pub. No.: US 2024/0047751 A1",
                    "(71) Applicant: Contemporary Amperex Technology Co., Limited",
                    "TITLE: In-situ polymerized gel polymer electrolyte",
                    "ABSTRACT",
                    "A quasi-solid gel polymer electrolyte for high-safety lithium batteries.",
                ],
                [
                    "WHAT IS CLAIMED IS:",
                    "1. A quasi-solid gel polymer electrolyte comprising:",
                    "10 wt% to 20 wt% of a crosslinked polyacrylate matrix formed by in-situ",
                    "thermal polymerization at 70 C, 1.2 M LiFSI salt, and 20 wt% to 35 wt%",
                    "of a fluorinated carbonate solvent, wherein the electrolyte thickness is",
                    "15 um to 25 um and exhibits ionic conductivity above 1.2 mS/cm at 25 C.",
                    "2. The electrolyte of claim 1, further comprising 2 wt% VC additive.",
                    "3. A lithium metal battery comprising the electrolyte of claim 1.",
                ],
            ]
        )

        card = analyze_claim1_from_pdf(pdf_bytes)
        assert isinstance(card, Claim1ReviewCard)
        # Auto-detected patent number & normalized assignee from PDF cover page
        assert card.patent_number == "US20240047751A1"
        assert card.assignee == "CATL"
        # Claim 2 must NOT bleed into Claim 1
        assert "claim 1, further comprising" not in card.raw_claim_text.lower()
        assert "10 wt% to 20 wt%" in card.raw_claim_text
        assert len(card.numerical_ranges_claimed) >= 3
        assert len(card.unverified_performance_claims) >= 1

    def test_extract_claim1_from_text_handles_fallback_when_no_claims_header(self) -> None:
        extracted = extract_claim1_from_text(SAMPLE_CLAIM1_TEXT)
        assert extracted.startswith("1. A quasi-solid gel polymer electrolyte")
        assert "90% capacity retention" in extracted

    def test_claim1_analyzer_llm_adapter_and_offline_fallback(self) -> None:
        fake_llm_payload = {
            "core_composition_bounds": [
                "Crosslinked PEGDA polymer network (5-25 wt%)",
                "LiTFSI / LiDFOB lithium salt (1.0-2.0 M)",
                "FEC/FEMC fluorinated solvent (15-35 wt%)",
            ],
            "numerical_ranges_claimed": [
                "Polymer network: 5-25 wt%",
                "Salt concentration: 1.0-2.0 M",
                "Thickness: 15-30 um",
            ],
            "process_or_structural_limitations": [
                "In-situ thermal polymerization at 60-80 C for 2 h",
            ],
            "whitespace_opportunities": [
                "Use UV/room-temperature curing or non-acrylate backbone (e.g., DOL/PVDF-HFP)",
                "Eliminate phosphate additive or shift salt to LiFSI-only formulation",
            ],
            "unverified_performance_claims": [
                "Ionic conductivity >= 1.5 mS/cm at 25 C",
                "Dendrite-free cycling over 500 cycles with 90% retention",
            ],
            "design_around_notes": "Moderate claim breadth bounded by 4 mandatory components and narrow thermal curing window.",
            "risk_level": "medium",
        }

        analyzer = Claim1Analyzer(
            use_llm=True,
            llm_callable=lambda prompt, sys_inst: json.dumps(fake_llm_payload),
        )
        card = analyzer.analyze_text(SAMPLE_CLAIM1_TEXT, patent_number="US20240047751A1", assignee="CATL")
        assert card.risk_level == "medium"
        assert "Crosslinked PEGDA polymer network (5-25 wt%)" in card.core_composition_bounds
        assert len(card.whitespace_opportunities) == 2

        # When LLM callable raises, gracefully falls back to deterministic heuristic
        failing_analyzer = Claim1Analyzer(
            use_llm=True,
            llm_callable=lambda prompt, sys_inst: (_ for _ in ()).throw(RuntimeError("API offline")),
        )
        fallback_card = failing_analyzer.analyze_text(SAMPLE_CLAIM1_TEXT, patent_number="US20240047751A1")
        assert isinstance(fallback_card, Claim1ReviewCard)
        assert len(fallback_card.numerical_ranges_claimed) >= 3


# =============================================================================
# 7. End-to-End Tab 3 PatentLandscapeSummary Orchestration Test
# =============================================================================


class TestPatentLandscapeSummaryEndToEnd:
    """Tests for end-to-end Tab 3 analysis pipeline producing PatentLandscapeSummary."""

    def test_analyze_patent_landscape_produces_complete_validated_summary(self) -> None:
        records = [*parse_lens_csv(LENS_SAMPLE_CSV), *parse_google_patents_csv(GOOGLE_PATENTS_SAMPLE_CSV)]
        papers = [
            PaperRecord(
                paper_id="W1001",
                title="Fluorinated gel polymer electrolytes for -40 C Li-metal batteries",
                authors=["Zhiao Yu", "Yi Cui"],
                last_author_pi="Yi Cui",
                institutions=["Stanford University"],
                year=2023,
            )
        ]
        claim_card = analyze_claim1(SAMPLE_CLAIM1_TEXT, patent_number="US20240047751A1", assignee="CATL")

        summary = analyze_patent_landscape(
            records,
            papers=papers,
            ipc_presets=list(get_presets_for_track(TechTrack.QSE_LMB)) + ["H01M 10/0562"],
            claim_reviews=[claim_card],
        )

        assert isinstance(summary, PatentLandscapeSummary)
        # 10 raw records minus 1 solar inverter -> 9 filtered raw records -> 7 unique families
        assert summary.total_raw_records == 9
        assert summary.unique_family_count == 7
        assert len(summary.families) == 7
        assert sum(summary.families_by_year.values()) == 7
        assert sum(summary.assignee_category_counts.values()) == 7
        assert summary.assignee_category_counts[AssigneeCategory.CELL_MAKER.value] == 2
        assert summary.assignee_category_counts[AssigneeCategory.AUTO_OEM.value] == 1
        assert summary.assignee_category_counts[AssigneeCategory.UNIVERSITY_INSTITUTE.value] == 2
        assert summary.assignee_category_counts[AssigneeCategory.MATERIAL_STARTUP.value] == 2
        assert "CATL" in summary.whitespace_matrix
        assert len(summary.paper_patent_crossovers) >= 2
        assert len(summary.claim_reviews) == 1

        # Round-trip JSON serialization through Pydantic v2
        restored = PatentLandscapeSummary.model_validate_json(summary.model_dump_json())
        assert restored.unique_family_count == 7
        assert restored.whitespace_matrix["CATL"]["H01M 10/0565"] == 1

    def test_edge_cases_empty_inputs_unclassified_filter_cjk_assignees_and_raw_crossover(
        self,
    ) -> None:
        # Empty inputs
        assert parse_lens_csv("") == []
        assert parse_google_patents_csv("") == []
        assert parse_lens_json("[]") == []
        assert parse_google_patents_json("{}") == []
        assert deduplicate_simple_families([]) == []
        assert build_whitespace_matrix([]) == {}
        assert identify_whitespace_opportunities({}) == []

        # include_unclassified toggle
        unclassified = PatentRecord(
            publication_number="US20249999999A1",
            title="Battery separator without CPC column",
            raw_assignees=["宁德时代新能源科技股份有限公司"],
        )
        assert filter_patents_by_ipc_cpc([unclassified], include_unclassified=False) == []
        assert len(filter_patents_by_ipc_cpc([unclassified], include_unclassified=True)) == 1

        # CJK assignee normalization
        canon_cn, cat_cn = normalize_assignee("宁德时代新能源科技股份有限公司")
        assert canon_cn == "CATL"
        assert cat_cn == AssigneeCategory.CELL_MAKER
        canon_thu, cat_thu = normalize_assignee("清华大学")
        assert canon_thu == "Tsinghua University"
        assert cat_thu == AssigneeCategory.UNIVERSITY_INSTITUTE

        # Raw PatentRecord input to match_papers_to_patents + include_all_authors=True
        raw_patents = parse_lens_csv(LENS_SAMPLE_CSV)
        paper_coauthor = PaperRecord(
            paper_id="W3001",
            title="Gel network chemistry",
            authors=["Zhenan Bao", "Some Other PI"],
            last_author_pi="Some Other PI",
            institutions=[],
            year=2023,
        )
        assert match_papers_to_patents([paper_coauthor], raw_patents, include_all_authors=False) == []
        coauthor_matches = match_papers_to_patents(
            [paper_coauthor], raw_patents, include_all_authors=True
        )
        assert len(coauthor_matches) == 1
        assert coauthor_matches[0].matched_pi_or_institution == "Zhenan Bao"

        # Whitespace matrix top_n_assignees cap
        families = deduplicate_simple_families(cluster_and_normalize_assignees(raw_patents))
        top2_matrix = build_whitespace_matrix(families, top_n_assignees=2)
        assert len(top2_matrix) == 2

        # Empty Claim 1 text raises ValueError
        with pytest.raises(ValueError):
            analyze_claim1("   ")


# =============================================================================
# 8. T14d Hardening Tests (B-05, B-11, B-18, B-23 Parser/Model, B-24 UF/Name)
# =============================================================================


class TestPatentHardeningT14d:
    """Strict TDD regression suite for B-05, B-11, B-18, B-23 (parser/model), and B-24."""

    # --- B-05: Academic distinctive conflict in dynamic clustering ---

    def test_b05_dynamic_clustering_does_not_merge_distinct_universities(self) -> None:
        records = [
            PatentRecord(
                publication_number="CN118000001A",
                title="Gel electrolyte A",
                raw_assignees=["Nanjing University of Technology"],
                cpc_codes=["H01M 10/0565"],
            ),
            PatentRecord(
                publication_number="CN118000002A",
                title="Gel electrolyte B",
                raw_assignees=["Hunan University of Technology"],
                cpc_codes=["H01M 10/0565"],
            ),
            PatentRecord(
                publication_number="CN118000003A",
                title="Solid electrolyte C",
                raw_assignees=["Hefei University of Technology"],
                cpc_codes=["H01M 10/0562"],
            ),
            PatentRecord(
                publication_number="CN118000004A",
                title="Solid electrolyte D",
                raw_assignees=["Hebei University of Technology"],
                cpc_codes=["H01M 10/0562"],
            ),
            PatentRecord(
                publication_number="CN118000005A",
                title="Electrolyte E",
                raw_assignees=["Harbin Inst of Technology"],
                cpc_codes=["H01M 10/0565"],
            ),
            PatentRecord(
                publication_number="CN118000006A",
                title="Electrolyte F",
                raw_assignees=["Harbin Institute of Technology"],
                cpc_codes=["H01M 10/0565"],
            ),
        ]
        normed = cluster_and_normalize_assignees(records)
        names = [r.normalized_assignee for r in normed]
        assert names[0] != names[1], f"Nanjing merged with Hunan: {names[0]} vs {names[1]}"
        assert names[2] != names[3], f"Hefei merged with Hebei: {names[2]} vs {names[3]}"
        assert len(set(names[:4])) == 4
        # Genuine abbreviation variants of the SAME university must still merge
        assert names[4] == names[5]

    # --- B-11: Person name matching hardening ---

    def test_b11_person_name_match_eliminates_false_positives_and_keeps_true_matches(self) -> None:
        from patents.analyzer import _score_person_name_match

        # False positives that MUST be rejected (< 85.0, ideally 0.0)
        assert _score_person_name_match("Wei Zhang", "ZHANG, WEI-PING") == 0.0
        assert _score_person_name_match("Wei Zhang", "ZHANG, WEI-MING") == 0.0
        assert _score_person_name_match("Wei Zhang", "ZHANG WEI PING") == 0.0
        assert _score_person_name_match("Jun Li", "LI, JUN-TAO") == 0.0
        assert _score_person_name_match("David Chen", "DAVID CHENG") == 0.0
        assert _score_person_name_match("Wei Zhang", "WEI Z.") == 0.0
        assert _score_person_name_match("WEI Z.", "Wei Zhang") == 0.0

        # True positives that MUST remain preserved
        assert _score_person_name_match("Raphaële J. Clément", "CLEMENT, RAPHAELE") >= 90.0
        assert _score_person_name_match("Raphaële J. Clément", "CLEMENT RAPHAELE") >= 90.0
        assert _score_person_name_match("Zhumabay Bakenov", "BAKENOV ZHUMABAY BEKBOLATOVICH") >= 90.0
        assert _score_person_name_match("Y. Cui", "CUI, YI") >= 90.0
        assert _score_person_name_match("Yi Cui", "CUI, Y.") >= 90.0
        assert _score_person_name_match("Min-Su Kim", "KIM, MINSU") >= 95.0
        assert _score_person_name_match("Qiang Zhang", "ZHANG QIANG") == 100.0
        assert _score_person_name_match("Maria Van Der Berg", "VAN DER BERG, MARIA") == 100.0

    # --- B-18: Real-world aliases, categories, casing & co-assignees ---

    @pytest.mark.parametrize(
        "raw_name,expected_canonical,expected_category",
        [
            ("PANASONIC IP MAN CO LTD", "Panasonic", AssigneeCategory.CELL_MAKER),
            ("AESC JAPAN LTD", "Envision AESC", AssigneeCategory.CELL_MAKER),
            ("SUZHOU QINGTAO NEW ENERGY TECH CO LTD", "QingTao Energy", AssigneeCategory.MATERIAL_STARTUP),
            ("FENGCHAO ENERGY TECH WUXI CO LTD", "SVOLT", AssigneeCategory.CELL_MAKER),
            ("NINGDE AMPEREX TECHNOLOGY LTD", "ATL", AssigneeCategory.CELL_MAKER),
            ("NINGDE CONTEMPORARY AMPEREX TECH CO LTD", "CATL", AssigneeCategory.CELL_MAKER),
            (
                "NINGBO INST MATERIALS TECH & ENG CAS",
                "Chinese Academy of Sciences",
                AssigneeCategory.UNIVERSITY_INSTITUTE,
            ),
            (
                "QINGDAO INST BIOENERGY & BIOPROCESS TECH CAS",
                "Chinese Academy of Sciences",
                AssigneeCategory.UNIVERSITY_INSTITUTE,
            ),
            ("CHINA FAW GROUP CORP", "China FAW", AssigneeCategory.AUTO_OEM),
            ("CENTRE NAT RECH SCIENT", "CNRS", AssigneeCategory.UNIVERSITY_INSTITUTE),
        ],
    )
    def test_b18_real_world_assignee_aliases_and_categories(
        self,
        raw_name: str,
        expected_canonical: str,
        expected_category: AssigneeCategory,
    ) -> None:
        canon, cat = normalize_assignee(raw_name)
        assert canon == expected_canonical
        assert cat == expected_category

    @pytest.mark.parametrize(
        "raw_name,expected_category",
        [
            ("ACADEMIA SINICA", AssigneeCategory.UNIVERSITY_INSTITUTE),
            ("COUNCIL SCIENT IND RES", AssigneeCategory.UNIVERSITY_INSTITUTE),
            ("CSIR", AssigneeCategory.UNIVERSITY_INSTITUTE),
            ("INER AEC", AssigneeCategory.UNIVERSITY_INSTITUTE),
            ("IUCF HYU", AssigneeCategory.UNIVERSITY_INSTITUTE),
            ("IUCF-HYU", AssigneeCategory.UNIVERSITY_INSTITUTE),
            ("IUCF HYU ERICA CAMPUS", AssigneeCategory.UNIVERSITY_INSTITUTE),
            ("CHINA FAW GROUP CORP", AssigneeCategory.AUTO_OEM),
        ],
    )
    def test_b18_institute_and_oem_categorization(
        self,
        raw_name: str,
        expected_category: AssigneeCategory,
    ) -> None:
        assert categorize_assignee(raw_name) == expected_category

    def test_b18_format_display_org_name_acronyms_and_gmbh(self) -> None:
        from patents.analyzer import _format_display_org_name

        assert _format_display_org_name("AGC INC") == "AGC Inc"
        assert _format_display_org_name("AMG LITHIUM GMBH") == "AMG Lithium GmbH"
        assert _format_display_org_name("CNRS ENERGY LAB") == "CNRS Energy Lab"
        assert _format_display_org_name("ALPHA IP HOLDINGS") == "Alpha IP Holdings"
        assert _format_display_org_name("BATTERY MATERIALS CAS CENTER") == "Battery Materials CAS Center"

    def test_b18_secondary_co_assignees_preserved_and_matched_in_crossovers(self) -> None:
        # Backwards-compatible default on PatentFamilySummary
        minimal_fam = PatentFamilySummary(
            family_id="FAM-MIN",
            representative_pub_number="US1234567B2",
            title="Minimal family",
        )
        assert minimal_fam.secondary_assignees == []

        records = [
            PatentRecord(
                publication_number="CN120674578A",
                title="Sulfide solid-state battery co-developed by FAW and CABRI",
                raw_assignees=["CHINA FAW GROUP CORP", "CHINA AUTOMOTIVE BATTERY RES INST CO LTD"],
                cpc_codes=["H01M 10/0562"],
            ),
            PatentRecord(
                publication_number="WO2024160428A1",
                title="Halide electrolyte membrane",
                raw_assignees=["SAINT GOBAIN CERAMICS", "CENTRE NAT RECH SCIENT", "UNIV SORBONNE"],
                cpc_codes=["H01M 10/0562"],
            ),
            PatentRecord(
                publication_number="US11342585B2",
                title="Same-entity co-assigned LG patent",
                raw_assignees=["LG CHEMICAL LTD", "LG ENERGY SOLUTION LTD"],
                cpc_codes=["H01M 10/0565"],
            ),
        ]
        normed = cluster_and_normalize_assignees(records)
        families = deduplicate_simple_families(normed, auto_normalize_assignees=False)
        by_pub = {f.representative_pub_number: f for f in families}

        assert by_pub["CN120674578A"].normalized_assignee == "China FAW"
        assert by_pub["CN120674578A"].assignee_category == AssigneeCategory.AUTO_OEM
        assert by_pub["CN120674578A"].secondary_assignees == ["China Automotive Battery Res Inst Co Ltd"]

        assert by_pub["WO2024160428A1"].secondary_assignees == ["CNRS", "Univ Sorbonne"]
        # LG Chem + LG Energy Solution both normalize to LG Energy Solution -> no duplicate secondary
        assert by_pub["US11342585B2"].normalized_assignee == "LG Energy Solution"
        assert by_pub["US11342585B2"].secondary_assignees == []

        papers = [
            PaperRecord(
                paper_id="W-CO-1",
                title="Interface engineering for solid-state batteries",
                authors=["Xueliang Andy Sun"],
                last_author_pi="Xueliang Andy Sun",
                institutions=["China Automotive Battery Research Institute"],
                year=2024,
            ),
            PaperRecord(
                paper_id="W-CO-2",
                title="Halide electrolyte ionic transport",
                authors=["Jean-Marie Tarascon"],
                last_author_pi="Jean-Marie Tarascon",
                institutions=["CNRS"],
                year=2024,
            ),
        ]
        matches = match_papers_to_patents(papers, families)
        match_pairs = {(m.paper_id, m.patent_pub_number, m.match_type) for m in matches}
        assert ("W-CO-1", "CN120674578A", "institution_assignee") in match_pairs
        assert ("W-CO-2", "WO2024160428A1", "institution_assignee") in match_pairs

    # --- B-23: Parser & model boundary hardening ---

    def test_b23_patent_record_raw_assignees_string_coercion_preserves_corporate_commas(self) -> None:
        r1 = PatentRecord(
            publication_number="JP2024000001A",
            title="Solid electrolyte",
            raw_assignees="Toyota Motor Corp., Ltd.",  # type: ignore[arg-type]
        )
        assert r1.raw_assignees == ["Toyota Motor Corp., Ltd."]

        r2 = PatentRecord(
            publication_number="JP2024000002A",
            title="Solid electrolyte 2",
            raw_assignees="Toyota Motor Corp., Ltd.; Panasonic Holdings Corp.",  # type: ignore[arg-type]
        )
        assert r2.raw_assignees == ["Toyota Motor Corp., Ltd.", "Panasonic Holdings Corp."]

        r3 = PatentRecord(
            publication_number="JP2024000003A",
            title="Solid electrolyte 3",
            raw_assignees="Contemporary Amperex Technology Co., Limited, BYD Co., Ltd.",  # type: ignore[arg-type]
        )
        assert r3.raw_assignees == ["Contemporary Amperex Technology Co., Limited", "BYD Co., Ltd."]

    def test_b23_empty_json_wrapper_lists_return_empty(self) -> None:
        assert parse_lens_json({"id": "req-001", "total": 0, "data": []}) == []
        assert parse_lens_json({"id": "req-002", "results": []}) == []
        assert parse_lens_json({"id": "req-003", "patents": []}) == []
        assert parse_google_patents_json({"id": "req-004", "results": []}) == []
        assert parse_google_patents_json({"id": "req-005", "patents": []}) == []
        assert parse_google_patents_json({"id": "req-006", "data": []}) == []

    def test_b23_non_utf8_csv_path_reads_gracefully(self, tmp_path: Path) -> None:
        latin1_csv = (
            "Display Key,Title,Applicants,CPC Classifications\n"
            'US 2024/0009999 A1,"Solid electrolyte at 60 \xb0C with 20 \xb5m film","Soci\xe9t\xe9 Test S.A.","H01M 10/0562"\n'
        ).encode("latin-1")
        csv_path = tmp_path / "latin1_lens.csv"
        csv_path.write_bytes(latin1_csv)

        records_from_path = parse_lens_csv(csv_path)
        records_from_str_path = parse_lens_csv(str(csv_path))
        assert len(records_from_path) == 1
        assert records_from_path[0].publication_number == "US20240009999A1"
        assert len(records_from_str_path) == 1
        assert records_from_str_path[0].publication_number == "US20240009999A1"

    def test_b23_split_gp_inventors_handles_multi_word_given_names(self) -> None:
        from patents.parser import _split_gp_inventors

        assert _split_gp_inventors("Kim, Min Su, Park, Ji Hoon") == ["Kim, Min Su", "Park, Ji Hoon"]
        assert _split_gp_inventors("Kim, Min Su, Park, Ji Hoon, Lee, Sang Ho") == [
            "Kim, Min Su",
            "Park, Ji Hoon",
            "Lee, Sang Ho",
        ]
        assert _split_gp_inventors("Kim, Min-Su, Park, Ji-Hoon") == ["Kim, Min-Su", "Park, Ji-Hoon"]
        assert _split_gp_inventors("Alice Smith, Bob Jones, Carol White, Dave Black") == [
            "Alice Smith",
            "Bob Jones",
            "Carol White",
            "Dave Black",
        ]

    # --- B-24: Cross-export Union-Find & dynamic cluster name selection ---

    def test_b24_cross_export_union_find_consolidates_lens_and_google_patents(self) -> None:
        lens_csv = (
            "Display Key,Title,Applicants,Inventors,Simple Family Size,Simple Family Members,CPC Classifications\n"
            'CN 115207312 A,"In-situ gel polymer electrolyte","CATL","ZHANG WEI",4,'
            '"CN 115207312 A;; US 2024/0047751 A1;; EP 4280321 A1;; WO 2023/011223 A1","H01M 10/0565"\n'
        )
        gp_csv = (
            "search URL:,https://patents.google.com/?q=gel\n"
            "id,title,assignee,inventor/author,priority date,filing/creation date,publication date,grant date,result link,cpc,family id,abstract\n"
            'EP-4280321-A1,"In-situ gel polymer electrolyte","Contemporary Amperex Technology Co., Limited","Zhang, Wei",2022-07-12,2023-01-10,2024-01-05,,https://patents.google.com/patent/EP4280321A1/en,"H01M 10/0565; H01M 10/0568",88123456,"Gel electrolyte"\n'
            'JP-2024099888-A,"In-situ gel polymer electrolyte","CATL","Zhang, Wei",2022-07-12,2023-01-10,2024-06-01,,https://patents.google.com/patent/JP2024099888A/en,"H01M 10/0565",88123456,"Gel electrolyte"\n'
        )
        lens_recs = parse_lens_csv(lens_csv)
        gp_recs = parse_google_patents_csv(gp_csv)
        assert lens_recs[0].simple_family_id != gp_recs[0].simple_family_id

        # Mixed export consolidation via deduplicate_simple_families Union-Find:
        # CN115207312A lists EP4280321A1 in Simple Family Members, and JP2024099888A shares GP family 88123456 with EP4280321A1
        families = deduplicate_simple_families([*lens_recs, *gp_recs])
        assert len(families) == 1
        assert set(families[0].member_pub_numbers) == {"CN115207312A", "EP4280321A1", "JP2024099888A"}
        assert families[0].family_size == 4
        assert set(families[0].jurisdictions) == {"CN", "EP", "JP"}
        assert "H01M 10/0568" in families[0].cpc_subclasses

        # Also test direct publication_number overlap when Lens and GP share the same pub with different family IDs
        overlap_gp = PatentRecord(
            publication_number="CN115207312A",
            title="In-situ gel polymer electrolyte",
            simple_family_id="GP-999",
            raw_assignees=["CATL"],
            cpc_codes=["H01M 10/0567"],
            source_format="google_patents",
        )
        sibling_gp = PatentRecord(
            publication_number="KR20240011223A",
            title="In-situ gel polymer electrolyte",
            simple_family_id="GP-999",
            raw_assignees=["CATL"],
            cpc_codes=["H01M 10/0565"],
            source_format="google_patents",
        )
        merged_fams = deduplicate_simple_families([*lens_recs, overlap_gp, sibling_gp])
        assert len(merged_fams) == 1
        assert set(merged_fams[0].member_pub_numbers) == {"CN115207312A", "KR20240011223A"}
        assert "H01M 10/0567" in merged_fams[0].cpc_subclasses

        # Direct parser-level Union-Find consolidation helper
        from patents.parser import consolidate_simple_families

        consolidated = consolidate_simple_families([*lens_recs, *gp_recs])
        assert len(consolidated) == 3
        assert len({r.simple_family_id for r in consolidated}) == 1
        assert all(r.simple_family_size == 4 for r in consolidated)

        # Opt-out toggle preserves raw simple_family_id grouping
        unconsolidated = deduplicate_simple_families([*lens_recs, *gp_recs], consolidate_cross_export=False)
        assert len(unconsolidated) == 2

    def test_b24_dynamic_cluster_name_penalizes_truncated_trailing_stopwords(self) -> None:
        records = [
            PatentRecord(
                publication_number="US20240186573A1",
                title="Battery A",
                raw_assignees=["NAZARBAYEV UNIV AUTONOMOUS ORGANIZATION OR"],
            ),
            PatentRecord(
                publication_number="US20240186574A1",
                title="Battery B",
                raw_assignees=["NAZARBAYEV UNIV AUTONOMOUS ORGANIZATION OR"],
            ),
            PatentRecord(
                publication_number="EP4383394A1",
                title="Battery C",
                raw_assignees=["AUTONOMOUS ORGANIZATION OF EDUCATION NAZARBAYEV UNIV"],
            ),
        ]
        normed = cluster_and_normalize_assignees(records)
        assert len({r.normalized_assignee for r in normed}) == 1
        assert normed[0].normalized_assignee == "Autonomous Organization of Education Nazarbayev Univ"


# =============================================================================
# 9. T14e Hardening Tests (B-01, B-06, B-21: Claim 1 LLM & Heuristic Parsing)
# =============================================================================


class TestClaim1HardeningT14e:
    """Strict TDD regression suite for B-01, B-06, and B-21 in patents/analyzer.py."""

    @staticmethod
    def _sample_llm_json() -> str:
        return json.dumps(
            {
                "core_composition_bounds": ["Crosslinked PEGDA network (5-25 wt%)", "LiTFSI / LiDFOB salt"],
                "numerical_ranges_claimed": ["5 wt% to 25 wt%", "15 µm to 30 µm"],
                "process_or_structural_limitations": ["In-situ thermal polymerization at 60-80 °C"],
                "whitespace_opportunities": ["Evaluate UV-cured or ex-situ gel membranes"],
                "unverified_performance_claims": ["Ionic conductivity >= 1.5 mS/cm at 25 °C"],
                "design_around_notes": "Bounded by curing route and narrow salt/solvent window.",
                "risk_level": "medium",
            }
        )

    # --- B-01: google-genai 3.7.0 Interactions API, single call, quota/retry & fallback ---

    def test_b01_call_llm_uses_output_text_single_call_with_store_false_and_json_mime(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from google.genai import interactions as genai_interactions
        from google.genai import types as genai_types

        payload = self._sample_llm_json()
        real_interaction = genai_interactions.Interaction(
            status="completed",
            steps=[
                genai_interactions.ModelOutputStep(
                    content=[genai_interactions.TextContent(text=payload)]
                )
            ],
        )
        # Confirm real google-genai 3.7.0 shape: output_text is populated, outputs does not exist
        assert real_interaction.output_text == payload
        assert not hasattr(real_interaction, "outputs")

        interaction_calls: List[Dict[str, Any]] = []
        generate_content_calls: List[Dict[str, Any]] = []

        class _FakeInteractions:
            def create(self, **kwargs: Any) -> Any:
                interaction_calls.append(kwargs)
                return real_interaction

        class _FakeModels:
            def generate_content(self, **kwargs: Any) -> Any:
                generate_content_calls.append(kwargs)
                raise AssertionError("generate_content must NOT be called when interactions.create succeeds")

        class _FakeClient:
            def __init__(self, api_key: str | None = None) -> None:
                self.api_key = api_key
                self.interactions = _FakeInteractions()
                self.models = _FakeModels()

        fake_genai = types.SimpleNamespace(Client=_FakeClient)
        monkeypatch.setattr("patents.analyzer._import_google_genai", lambda: (fake_genai, genai_types))

        analyzer = Claim1Analyzer(use_llm=True, api_key="test-key", model="gemini-2.5-flash")
        card = analyzer.analyze_text(SAMPLE_CLAIM1_TEXT, patent_number="US20240047751A1", assignee="CATL")

        assert len(interaction_calls) == 1
        assert len(generate_content_calls) == 0
        call_kwargs = interaction_calls[0]
        assert call_kwargs["model"] == "gemini-2.5-flash"
        assert call_kwargs["store"] is False
        assert call_kwargs["response_mime_type"] == "application/json"
        assert call_kwargs["generation_config"] == {"temperature": 0.1}
        assert analyzer.last_analysis_method == "gemini"
        assert analyzer.last_fallback_reason is None
        assert card.risk_level == "medium"
        assert "Crosslinked PEGDA network (5-25 wt%)" in card.core_composition_bounds

    def test_b01_call_llm_falls_back_to_steps_and_empty_interaction_does_not_double_call(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from google.genai import interactions as genai_interactions
        from google.genai import types as genai_types

        payload = self._sample_llm_json()
        # model_construct skips _populate_output_helpers, leaving output_text=None while steps holds content
        steps_only_interaction = genai_interactions.Interaction.model_construct(
            status="completed",
            output_text=None,
            steps=[
                genai_interactions.ModelOutputStep(
                    content=[genai_interactions.TextContent(text=payload)]
                )
            ],
        )
        assert steps_only_interaction.output_text is None

        interaction_calls = 0
        generate_content_calls = 0

        class _FakeInteractions:
            def __init__(self, response_obj: Any) -> None:
                self._resp = response_obj

            def create(self, **kwargs: Any) -> Any:
                nonlocal interaction_calls
                interaction_calls += 1
                return self._resp

        class _FakeModels:
            def generate_content(self, **kwargs: Any) -> Any:
                nonlocal generate_content_calls
                generate_content_calls += 1
                raise AssertionError("generate_content must NOT be called after completed interaction")

        class _FakeClient:
            def __init__(self, response_obj: Any) -> None:
                self.interactions = _FakeInteractions(response_obj)
                self.models = _FakeModels()

        fake_genai = types.SimpleNamespace(Client=lambda api_key=None: _FakeClient(steps_only_interaction))
        monkeypatch.setattr("patents.analyzer._import_google_genai", lambda: (fake_genai, genai_types))

        analyzer = Claim1Analyzer(use_llm=True, api_key="test-key")
        card = analyzer.analyze_text(SAMPLE_CLAIM1_TEXT)
        assert interaction_calls == 1
        assert generate_content_calls == 0
        assert analyzer.last_analysis_method == "gemini"
        assert card.risk_level == "medium"

        # Empty completed interaction returns "" without triggering a second generate_content call
        empty_interaction = genai_interactions.Interaction(status="completed", steps=[])
        interaction_calls = 0
        fake_genai_empty = types.SimpleNamespace(Client=lambda api_key=None: _FakeClient(empty_interaction))
        monkeypatch.setattr("patents.analyzer._import_google_genai", lambda: (fake_genai_empty, genai_types))

        analyzer_empty = Claim1Analyzer(use_llm=True, api_key="test-key")
        assert analyzer_empty._call_llm(SAMPLE_CLAIM1_TEXT) == ""
        assert interaction_calls == 1
        assert generate_content_calls == 0

    def test_b01_call_llm_bounded_backoff_retry_on_transient_429_and_hard_quota_propagation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from google.genai import interactions as genai_interactions
        from google.genai import types as genai_types
        from scouting.extractor import FatalAPIError, HardQuotaError

        payload = self._sample_llm_json()
        real_interaction = genai_interactions.Interaction(
            status="completed",
            steps=[
                genai_interactions.ModelOutputStep(
                    content=[genai_interactions.TextContent(text=payload)]
                )
            ],
        )

        # 1) Transient 429 succeeds on retry 1 with exponential backoff and ZERO generate_content calls
        attempts = 0
        gen_calls = 0
        sleeps: List[float] = []

        class _TransientClient:
            def __init__(self, api_key: str | None = None) -> None:
                self.interactions = types.SimpleNamespace(create=self._create)
                self.models = types.SimpleNamespace(generate_content=self._gen)

            def _create(self, **kwargs: Any) -> Any:
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise RuntimeError("429 Too Many Requests: RPM rate limit exceeded")
                return real_interaction

            def _gen(self, **kwargs: Any) -> Any:
                nonlocal gen_calls
                gen_calls += 1
                return types.SimpleNamespace(text=payload)

        monkeypatch.setattr(
            "patents.analyzer._import_google_genai",
            lambda: (types.SimpleNamespace(Client=_TransientClient), genai_types),
        )
        analyzer = Claim1Analyzer(
            use_llm=True,
            api_key="test-key",
            max_transient_retries=2,
            transient_backoff_base_sec=1.5,
            sleeper=sleeps.append,
        )
        card = analyzer.analyze_text(SAMPLE_CLAIM1_TEXT)
        assert attempts == 2
        assert gen_calls == 0
        assert sleeps == [1.5]
        assert analyzer.last_analysis_method == "gemini"
        assert card.risk_level == "medium"

        # 2) Persistent 429 exhausts bounded retries -> raises HardQuotaError, NEVER calls generate_content
        attempts = 0
        gen_calls = 0
        sleeps.clear()

        class _Persistent429Client:
            def __init__(self, api_key: str | None = None) -> None:
                self.interactions = types.SimpleNamespace(create=self._create)
                self.models = types.SimpleNamespace(generate_content=self._gen)

            def _create(self, **kwargs: Any) -> Any:
                nonlocal attempts
                attempts += 1
                raise RuntimeError("429 RESOURCE_EXHAUSTED: rate limit")

            def _gen(self, **kwargs: Any) -> Any:
                nonlocal gen_calls
                gen_calls += 1
                return types.SimpleNamespace(text=payload)

        monkeypatch.setattr(
            "patents.analyzer._import_google_genai",
            lambda: (types.SimpleNamespace(Client=_Persistent429Client), genai_types),
        )
        quota_analyzer = Claim1Analyzer(
            use_llm=True,
            api_key="test-key",
            max_transient_retries=2,
            transient_backoff_base_sec=0.5,
            sleeper=sleeps.append,
        )
        with pytest.raises(HardQuotaError):
            quota_analyzer._call_llm(SAMPLE_CLAIM1_TEXT)
        assert attempts == 3
        assert gen_calls == 0
        assert sleeps == [0.5, 1.0]

        # 3) Hard daily RPD error propagates immediately (0 retries, 0 sleeps, 0 generate_content calls)
        attempts = 0
        gen_calls = 0
        sleeps.clear()

        class _DailyQuotaClient:
            def __init__(self, api_key: str | None = None) -> None:
                self.interactions = types.SimpleNamespace(create=self._create)
                self.models = types.SimpleNamespace(generate_content=self._gen)

            def _create(self, **kwargs: Any) -> Any:
                nonlocal attempts
                attempts += 1
                raise RuntimeError("429 RESOURCE_EXHAUSTED: GenerateRequestsPerDayPerProjectPerModel exceeded")

            def _gen(self, **kwargs: Any) -> Any:
                nonlocal gen_calls
                gen_calls += 1
                return types.SimpleNamespace(text=payload)

        monkeypatch.setattr(
            "patents.analyzer._import_google_genai",
            lambda: (types.SimpleNamespace(Client=_DailyQuotaClient), genai_types),
        )
        rpd_analyzer = Claim1Analyzer(
            use_llm=True,
            api_key="test-key",
            max_transient_retries=2,
            transient_backoff_base_sec=0.5,
            sleeper=sleeps.append,
        )
        with pytest.raises(HardQuotaError):
            rpd_analyzer._call_llm(SAMPLE_CLAIM1_TEXT)
        assert attempts == 1
        assert gen_calls == 0
        assert sleeps == []

        # analyze_text gracefully falls back to heuristic while surfacing the quota reason
        attempts = 0
        fb_card = rpd_analyzer.analyze_text(SAMPLE_CLAIM1_TEXT)
        assert attempts == 1
        assert gen_calls == 0
        assert rpd_analyzer.last_analysis_method == "heuristic_fallback"
        assert rpd_analyzer.last_fallback_reason and "GenerateRequestsPerDay" in rpd_analyzer.last_fallback_reason
        assert isinstance(fb_card, Claim1ReviewCard)

        # 4) Fatal 401 auth error propagates immediately without retry or generate_content fallback
        attempts = 0
        gen_calls = 0
        sleeps.clear()

        class _FatalAuthClient:
            def __init__(self, api_key: str | None = None) -> None:
                self.interactions = types.SimpleNamespace(create=self._create)
                self.models = types.SimpleNamespace(generate_content=self._gen)

            def _create(self, **kwargs: Any) -> Any:
                nonlocal attempts
                attempts += 1
                raise RuntimeError("401 UNAUTHENTICATED: API key not valid")

            def _gen(self, **kwargs: Any) -> Any:
                nonlocal gen_calls
                gen_calls += 1
                return types.SimpleNamespace(text=payload)

        monkeypatch.setattr(
            "patents.analyzer._import_google_genai",
            lambda: (types.SimpleNamespace(Client=_FatalAuthClient), genai_types),
        )
        auth_analyzer = Claim1Analyzer(
            use_llm=True,
            api_key="bad-key",
            max_transient_retries=2,
            transient_backoff_base_sec=0.5,
            sleeper=sleeps.append,
        )
        with pytest.raises(FatalAPIError):
            auth_analyzer._call_llm(SAMPLE_CLAIM1_TEXT)
        assert attempts == 1
        assert gen_calls == 0
        assert sleeps == []

    def test_b01_call_llm_falls_back_to_generate_content_with_json_config_on_non_quota_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from google.genai import types as genai_types

        payload = self._sample_llm_json()
        interaction_calls = 0
        gen_calls: List[Dict[str, Any]] = []

        class _FallbackClient:
            def __init__(self, api_key: str | None = None) -> None:
                self.interactions = types.SimpleNamespace(create=self._create)
                self.models = types.SimpleNamespace(generate_content=self._gen)

            def _create(self, **kwargs: Any) -> Any:
                nonlocal interaction_calls
                interaction_calls += 1
                raise TypeError("unexpected keyword argument 'store'")

            def _gen(self, **kwargs: Any) -> Any:
                gen_calls.append(kwargs)
                return types.SimpleNamespace(text=payload)

        monkeypatch.setattr(
            "patents.analyzer._import_google_genai",
            lambda: (types.SimpleNamespace(Client=_FallbackClient), genai_types),
        )
        analyzer = Claim1Analyzer(use_llm=True, api_key="test-key", model="gemini-2.5-flash")
        card = analyzer.analyze_text(SAMPLE_CLAIM1_TEXT)

        assert interaction_calls == 1
        assert len(gen_calls) == 1
        cfg = gen_calls[0]["config"]
        assert isinstance(cfg, genai_types.GenerateContentConfig)
        assert cfg.response_mime_type == "application/json"
        assert cfg.temperature == 0.1
        assert analyzer.last_analysis_method == "gemini"
        assert card.risk_level == "medium"

    # --- B-06: Markush "group consisting of" in open-ended "comprising" claims ---

    def test_b06_open_ended_comprising_with_markush_not_misclassified_as_closed_ended(self) -> None:
        broad_markush_claim = (
            "1. A non-aqueous electrolyte for a lithium secondary battery comprising "
            "a fluorinated carbonate solvent and a lithium salt selected from the group "
            "consisting of LiPF6, LiFSI, and LiTFSI."
        )
        card = analyze_claim1(broad_markush_claim, patent_number="US20250000001A1")
        assert card.risk_level == "high"
        assert not any("consisting of" in p.lower() for p in card.process_or_structural_limitations)
        assert not any("closed-ended" in w.lower() for w in card.whitespace_opportunities)
        assert "closed-ended" not in (card.design_around_notes or "").lower()

        # Multiline whitespace between "group" and "consisting of" + numerical ranges -> medium, NOT low
        multiline_markush = (
            "1. A gel polymer electrolyte comprising:\n"
            "(a) 10 wt% to 20 wt% of a polymer matrix;\n"
            "(b) 1.0 M to 1.5 M of a lithium salt selected from the group\n"
            "consisting of LiPF6, LiFSI, and LiTFSI."
        )
        card_mid = analyze_claim1(multiline_markush)
        assert card_mid.risk_level == "medium"
        assert not any("consisting of" in p.lower() for p in card_mid.process_or_structural_limitations)
        assert not any("closed-ended" in w.lower() for w in card_mid.whitespace_opportunities)

        # Open-ended "comprising:" preamble with a sub-element "consisting of" -> still open-ended
        sub_element_consisting = (
            "1. A lithium secondary battery comprising: a cathode; an anode; "
            "and a separator consisting of polyethylene."
        )
        card_sub = analyze_claim1(sub_element_consisting)
        assert card_sub.risk_level == "high"
        assert not any("closed-ended" in p.lower() for p in card_sub.process_or_structural_limitations)
        assert not any("closed-ended" in w.lower() for w in card_sub.whitespace_opportunities)

    def test_b06_true_closed_ended_and_semi_closed_claims_preserved(self) -> None:
        # True closed-ended preamble even when a Markush clause also appears inside
        true_closed = (
            "1. A solid-state electrolyte consisting of a sulfide glass and a lithium salt "
            "selected from the group consisting of LiFSI and LiTFSI."
        )
        closed_card = analyze_claim1(true_closed)
        assert closed_card.risk_level == "low"
        assert any("consisting of" in p.lower() for p in closed_card.process_or_structural_limitations)
        assert any("closed-ended" in w.lower() for w in closed_card.whitespace_opportunities)

        # True closed-ended preamble with "comprising" only inside a sub-component
        closed_with_sub_comprising = (
            "1. A solid-state separator consisting of: (a) a ceramic matrix comprising LLZO; "
            "and (b) a PTFE binder."
        )
        closed_sub_card = analyze_claim1(closed_with_sub_comprising)
        assert closed_sub_card.risk_level == "low"
        assert any("closed-ended" in w.lower() for w in closed_sub_card.whitespace_opportunities)

        # Semi-closed "consisting essentially of" + Markush "group consisting of" -> NOT closed-ended
        semi_closed_markush = (
            "1. An electrolyte consisting essentially of a fluorinated solvent and a salt "
            "selected from the group consisting of LiFSI and LiTFSI."
        )
        semi_card = analyze_claim1(semi_closed_markush)
        assert semi_card.risk_level == "medium"
        assert any("consisting essentially of" in p.lower() for p in semi_card.process_or_structural_limitations)
        assert not any(
            "closed-ended transition ('consisting of')" in p.lower()
            for p in semi_card.process_or_structural_limitations
        )

    # --- B-21: Claim 2 boundary detection, word-boundary performance excerpts, Unicode/sci-notation ---

    def test_b21_extract_claim1_preserves_internal_subitem_2_and_stops_at_claim2_variants(self) -> None:
        # Internal sub-items 1) / 2) / 3) must NOT truncate Claim 1; stops at "2. Secondary battery according to claim 1"
        claim_with_subitems = (
            "1. A non-aqueous electrolyte comprising:\n"
            "1) a fluorinated ether solvent;\n"
            "2) a lithium salt; and\n"
            "3) a crosslinked polymer matrix.\n"
            "2. Secondary battery according to claim 1, comprising a lithium metal anode."
        )
        extracted = extract_claim1_from_text(claim_with_subitems)
        assert "1) a fluorinated ether solvent;" in extracted
        assert "2) a lithium salt; and" in extracted
        assert "3) a crosslinked polymer matrix." in extracted
        assert "Secondary battery according to claim 1" not in extracted

        # Adjacent sub-item 2) right before Claim 2 must NOT leak "of claim 1" from Claim 2 into 2)
        adjacent_subitem = (
            "1. An electrolyte comprising:\n"
            "1) a fluorinated carbonate solvent;\n"
            "2) a lithium salt.\n"
            "2. The electrolyte of claim 1, further comprising 2 wt% VC."
        )
        extracted_adj = extract_claim1_from_text(adjacent_subitem)
        assert "2) a lithium salt." in extracted_adj
        assert "The electrolyte of claim 1" not in extracted_adj

        # Broad Claim 2 starters & dependent-claim phrasing ("according to claim 1", "of claim 1")
        claim2_variants = [
            "2. Secondary battery comprising the electrolyte of claim 1.",
            "2. Solid-state battery comprising a cathode and an anode.",
            "2. Lithium metal battery having a separator thickness of 20 µm.",
            "2. Use of the electrolyte according to claim 1 in an electric vehicle.",
            "2. Argyrodite powder according to claim 1, having a D50 below 2 µm.",
            "2. Composite sheet of claim 1, wherein the thickness is 25 µm.",
        ]
        claim1_base = "1. A sulfide solid electrolyte comprising Li6PS5Cl and a binder."
        for claim2_line in claim2_variants:
            out = extract_claim1_from_text(f"{claim1_base}\n{claim2_line}")
            assert out == claim1_base, f"Failed to stop at Claim 2: {claim2_line!r} -> got {out!r}"

        # Top-level 1) / 2) claims (with NO internal 1) sub-item) still stop cleanly at 2)
        paren_claims = (
            "1) A sulfide solid electrolyte comprising Li6PS5Cl and a binder.\n"
            "2) The electrolyte of claim 1, further comprising LiBr."
        )
        out_paren = extract_claim1_from_text(paren_claims)
        assert "Li6PS5Cl and a binder." in out_paren
        assert "further comprising LiBr" not in out_paren

    def test_b21_performance_snippets_trim_at_clean_word_and_clause_boundaries(self) -> None:
        # Real SSB brief phrasing that previously sliced "...Siemens per cent"
        ssb_claim = (
            "1. A sulfide solid electrolyte comprising an ionic conductor and a lithium compound, "
            "wherein the sulfide solid electrolyte is amorphous and has an ionic conductivity "
            "at room temperature of 1×10−3 Siemens per centimeter to 1×10−1 Siemens per centimeter."
        )
        card = analyze_claim1(ssb_claim)
        assert len(card.unverified_performance_claims) >= 1
        cond_snippet = card.unverified_performance_claims[0]
        assert "1×10−1 Siemens per centimeter" in cond_snippet
        assert not cond_snippet.endswith("cent")

        # Decimal preservation + clause split between conductivity and cycling claims
        decimal_claim = (
            "1. A gel electrolyte comprising LiFSI and FEC, wherein the electrolyte exhibits "
            "an ionic conductivity of at least 1.5 mS/cm at 25 °C, and achieves dendrite-free "
            "cycling over 500 cycles with 90% capacity retention."
        )
        dec_card = analyze_claim1(decimal_claim)
        assert len(dec_card.unverified_performance_claims) >= 2
        assert any("1.5 mS/cm" in s for s in dec_card.unverified_performance_claims)
        assert any("dendrite-free cycling over 500 cycles" in s for s in dec_card.unverified_performance_claims)

        # Very long run-on clause (>200 chars without punctuation) never cuts mid-word
        long_claim = (
            "1. A solid electrolyte comprising Li6PS5Cl that exhibits an ionic conductivity "
            "exceeding 1×10⁻³ S/cm across a wide ambient temperature operating window measured "
            "by electrochemical impedance spectroscopy across symmetric stainless steel blocking "
            "electrodes under dryroom atmospheric conditions with negligible grainboundary polarization."
        )
        long_card = analyze_claim1(long_claim)
        assert len(long_card.unverified_performance_claims) >= 1
        long_words = set(re.findall(r"[A-Za-z0-9×⁻−^./]+", long_claim))
        for snippet in long_card.unverified_performance_claims:
            last_token = snippet.split()[-1].rstrip(",;.")
            assert last_token in long_words, f"Mid-word truncation detected: {snippet!r}"

    def test_b21_numerical_ranges_capture_unicode_superscripts_and_scientific_notation(self) -> None:
        sci_unicode_claim = (
            "1. An all-solid-state battery comprising:\n"
            "(a) a cathode having an areal capacity of 3.5 mAh/cm² to 5.0 mAh/cm² "
            "and a mass loading of at least 20 mg cm⁻²;\n"
            "(b) a solid electrolyte exhibiting an ionic conductivity of 1×10⁻⁴ S/cm to 1×10⁻¹ S/cm "
            "or at least 1×10⁻³ S/cm and 2.5 mS cm⁻¹ at 25 °C;\n"
            "(c) a cycling protocol at 4.0 mAh cm⁻² and >= 1.5 mA/cm² with conductivity 1.2e-3 S/cm."
        )
        card = analyze_claim1(sci_unicode_claim)
        joined = " | ".join(card.numerical_ranges_claimed)
        assert "3.5 mAh/cm² to 5.0 mAh/cm²" in joined
        assert "at least 20 mg cm⁻²" in joined
        assert "1×10⁻⁴ S/cm to 1×10⁻¹ S/cm" in joined
        assert "at least 1×10⁻³ S/cm" in joined
        assert "2.5 mS cm⁻¹" in joined
        assert "4.0 mAh cm⁻²" in joined
        assert ">= 1.5 mA/cm²" in joined
        assert "1.2e-3 S/cm" in joined

        # Standalone scientific notation (without range or bound) is also captured
        standalone_sci = (
            "1. A sulfide solid electrolyte comprising Li6PS5Cl having a conductivity of 1×10⁻³ S/cm "
            "and an areal loading of 4.2 mAh/cm² and 3.0 mS cm⁻¹."
        )
        standalone_card = analyze_claim1(standalone_sci)
        standalone_joined = " | ".join(standalone_card.numerical_ranges_claimed)
        assert "1×10⁻³ S/cm" in standalone_joined
        assert "4.2 mAh/cm²" in standalone_joined
        assert "3.0 mS cm⁻¹" in standalone_joined


class TestClaim1InvalidApiKeyStopsImmediately:
    @pytest.mark.parametrize(
        "err_msg",
        [
            "401 UNAUTHENTICATED: API key not valid",
            "403 PERMISSION_DENIED: API key lacks permission",
            "400 INVALID_ARGUMENT: API key not valid. Please pass a valid API key. (API_KEY_INVALID)",
        ],
    )
    def test_analyze_text_raises_fatal_api_error_without_heuristic_fallback(
        self,
        monkeypatch: pytest.MonkeyPatch,
        err_msg: str,
    ) -> None:
        from google.genai import types as genai_types
        from scouting.extractor import FatalAPIError

        calls = {"create": 0, "gen": 0}

        class _RejectingClient:
            def __init__(self, api_key: str | None = None) -> None:
                self.interactions = types.SimpleNamespace(create=self._create)
                self.models = types.SimpleNamespace(generate_content=self._gen)

            def _create(self, **kwargs: Any) -> Any:
                calls["create"] += 1
                raise RuntimeError(err_msg)

            def _gen(self, **kwargs: Any) -> Any:
                calls["gen"] += 1
                return types.SimpleNamespace(text="{}")

        monkeypatch.setattr(
            "patents.analyzer._import_google_genai",
            lambda: (types.SimpleNamespace(Client=_RejectingClient), genai_types),
        )
        analyzer = Claim1Analyzer(
            use_llm=True,
            api_key="AQ.InvalidPatentKey123456789",
            max_transient_retries=2,
            transient_backoff_base_sec=0.0,
        )
        with pytest.raises(FatalAPIError, match="not valid"):
            analyzer.analyze_text(SAMPLE_CLAIM1_TEXT)

        assert calls["create"] == 1
        assert calls["gen"] == 0




