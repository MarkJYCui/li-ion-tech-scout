<p align="center">
  🌐 <strong>English</strong> &nbsp;|&nbsp;
  <a href="README.zh-CN.md">简体中文</a> &nbsp;|&nbsp;
  <a href="README.zh-HK.md">繁體中文（香港）</a>
</p>

# Li-Scout — Li-Ion Frontier Tech Scouting & Feasibility Platform

[![Open in Streamlit](https://static.streamlit.io/badges/streamlit_badge_black_white.svg)](https://li-ion-tech-scout.streamlit.app/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](https://www.python.org/downloads/)
[![Streamlit](https://img.shields.io/badge/Streamlit-1.57%2B-FF4B4B.svg)](https://streamlit.io/)
[![Trilingual](https://img.shields.io/badge/Language-English%20%7C%20%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87%20%7C%20%E7%B9%81%E9%AB%94%E4%B8%AD%E6%96%87%EF%BC%88%E9%A6%99%E6%B8%AF%EF%BC%89-10B981.svg)](README.zh-CN.md)

An interactive, trilingual (**English + 简体中文 + 繁體中文（香港）**) research intelligence and practical-feasibility platform built for **next-generation lithium-ion and lithium-metal battery** researchers and R&D teams—spanning quasi-solid / gel-polymer electrolytes (QSE), sulfide and halide all-solid-state electrolytes (SSB), high-voltage cathodes, silicon/Li-metal anodes, and liquid electrolytes.

👉 **[Try it live (no installation or API key needed)](https://li-ion-tech-scout.streamlit.app/)** — [https://li-ion-tech-scout.streamlit.app/](https://li-ion-tech-scout.streamlit.app/)

---

## 🚀 Quick Guide: What You Can Do in 4 Standalone Tabs

You do not need any programming experience to use this platform. Everything runs through an interactive web interface organized into four tabs—and **every tab works 100% standalone**, or flows smoothly end-to-end into a unified scouting dossier:

* **Tab 1 — Frontier Literature & Global Lab Radar (Abstract Screening):**  
  Search peer-reviewed battery literature via OpenAlex—filtering by target journals and publication years—and immediately map global leading universities, last-author PIs, countries, and annual publication velocity with **no API key needed**. Without an OpenAlex key, Tab 1 searches via numbered paging (up to 10,000 results) and automatically falls back to **Semantic Scholar** and **Europe PMC** for both search and abstract backfill if OpenAlex is temporarily unavailable. Then run paced, pauseable **abstract screening & key-insight extraction** with saveable JSON progress files to shortlist the most promising candidates for deeper reading—and use **Load More & Append** anytime to grow the same search in incremental batches while keeping all prior papers, AI scores, and shortlist picks intact.  
  > 💡 **Free `API Keys (Optional)` Popover (Gemini & OpenAlex):** Both built-in QSE & SSB demo tracks, keyless literature retrieval, Global Lab Radar charts, `pdfplumber` PDF parsing, first-principles N/P & E/C math, patent family & crossover analytics, scenario matching, and all report exports work with **zero API keys** (demo tracks run **100% offline**). Inside the left sidebar's **`API Keys (Optional)`** menu, you can optionally add a free **Google Gemini API Key** ([get one in under 1 minute at Google AI Studio](https://aistudio.google.com/apikey)) to unlock high-accuracy AI extraction in Tabs 1–3—processing **up to 5,000 papers per day for free** (`10 papers per request × 500 requests/day`; see the [1-Minute Setup Guide](#gemini-api-key) below)—**and/or** an optional free **OpenAlex API Key** ([`https://openalex.org/rest-api`](https://openalex.org/rest-api), recommended if OpenAlex temporarily pauses anonymous searches with HTTP 503 or for deeper cursor sweeps beyond 10,000 results). Both keys stay strictly in temporary browser session memory and are never logged, cached, or saved to disk.
* **Tab 2 — Full-Text Practical Reality Audit (Full-Text PDF Screening):**  
  Drag and drop 1 to N full-text battery PDFs directly (using two-column and table-aware parsing with automatic reference-section stripping) to extract cell-testing conditions backed by **exact verbatim quotes and page numbers**. Li-Scout deterministically back-calculates implied **N/P** and **E/C** ratios from raw dimensions and audits every manuscript against literature-cited, live-editable practical thresholds—clearly separating **Practical / Target Met**, **Borderline / Caution**, **Omitted in Full Text**, and **Confirmed Lab-to-Commercial Gap**.
* **Tab 3 — Patent Landscape & Paper-to-Patent Intelligence:**  
  Upload CSV or JSON patent exports from **Lens.org** or **Google Patents**, filter by targeted Li-ion IPC/CPC presets (`H01M 10/052`–`0569`), deduplicate global filings into unique **Simple Patent Families** ranked by family size, cluster and categorize assignees automatically, explore an interactive **Assignee × CPC White-Space Heatmap**, cross-match Tab 1 academic PIs and institutions against patent inventors/applicants, and review independent **Claim 1** protection boundaries and design-around risks (by pasting Claim 1 text or uploading a patent PDF).
* **Tab 4 — Feasibility Matrix, Scenario Matching & Executive Scouting Brief Export:**  
  Score candidate technologies across four industrial deployment scenarios (*High-Energy EV / eVTOL*, *Sub-Zero Extreme Cold*, *High-Safety Semi-Solid*, and *Long-Life ESS*), auto-populate an editable **3-Stage Coin → Single-Layer Pouch → Multi-Layer Pouch / JDP Go/No-Go Validation Roadmap** directly from flagged Tab 2 & Tab 3 gaps, run live What-If target-cell simulations, and export **print-ready Word (`.docx`) Executive Scouting Briefs**, **6-sheet Excel (`.xlsx`) Feasibility Workbooks**, and **offline interactive `.html` reports** in one click.

*(Note: Switch anytime among **English**, **简体中文**, and **繁體中文（香港）** in the left sidebar—your active tab, shortlisted papers, audited PDFs, and roadmap edits stay intact.)*

---

## 🔬 End-to-End Scouting Pipeline (Standalone or Unified)

Evaluating whether a promising battery breakthrough from *Nature*, *Joule*, or *Advanced Materials* can actually survive practical pouch-cell testing—and whether its IP space is already crowded—normally takes weeks of manual work scattered across PDF folders, spreadsheets, and patent databases.

Li-Scout connects these four stages into a single transparent workflow while letting you enter at any tab directly:

```mermaid
flowchart TD
    T1["<b>Tab 1: Frontier Literature &amp; Lab Radar</b><br/>OpenAlex bulk search · Global Lab/PI Radar<br/>(No API Key) · Abstract Screening"]
    T2["<b>Tab 2: Full-Text Practical Reality Audit</b><br/>Drag-and-drop PDFs · Verbatim Quotes<br/>First-Principles N/P &amp; E/C Scorecard"]
    T3["<b>Tab 3: Patent Landscape &amp; Paper-to-Patent</b><br/>Simple Family Dedup · Assignee × CPC<br/>White-Space · Claim 1 Review"]
    T4["<b>Tab 4: Feasibility Matrix &amp; Scouting Brief</b><br/>4-Scenario Matcher · Editable 3-Stage Go/No-Go Roadmap<br/>.docx / .xlsx / .html Export"]

    T1 -.->|"Download PDFs<br/>Upload + Auto-Link"| T2
    T1 -.->|"Shortlisted PIs<br/>and Institutions"| T3
    T1 -.->|"Shortlisted<br/>Papers"| T4
    T2 --> T4
    T3 --> T4
```

### How Data Moves Across Tabs 1–4 (Automatic vs. Manual)

* **Tab 1 → Tab 2 (Manual PDF upload + automatic shortlist matching):** Download full-text PDFs yourself (via Tab 1's open-access / DOI links or your own local folders) and drag-and-drop them into Tab 2—Li-Scout never scrapes paywalled PDFs. Tab 2 automatically displays a *Link to Tab 1 Shortlisted Paper* auto-matcher so uploaded PDFs stay linked to their Tab 1 metadata.
* **Tab 1 → Tab 3 (Automatic in session):** Tab 1 PIs and institutions sync automatically into Tab 3's Paper-to-Patent Crossover matcher (choosing either all fetched papers or shortlisted papers only) as soon as a Lens.org or Google Patents export is uploaded.
* **Tab 1 → Tab 4 (Automatic in session):** Tab 1 shortlisted papers flow automatically into Tab 4 (controlled by the Tab 1 include checkbox) and populate Section 2 of the exported `.docx`, `.xlsx`, and `.html` briefs.
* **Tab 2 & Tab 3 → Tab 4 (Automatic in session):** Tab 2 audited PDFs (including flagged lab-to-commercial gaps and omitted metrics) and Tab 3 deduplicated patent families, paper–patent crossovers, and Claim 1 reviews flow automatically into Tab 4 to drive the 4-scenario fit scores, auto-populate the editable 3-stage Go/No-Go validation roadmap, and build exported briefs.
* **Sidebar → All 4 Tabs (Live automatic sync):** Language, Active Technology Track, Practical-Cell Benchmark Thresholds, and session API keys sync automatically across all 4 tabs without clearing your shortlisted papers, audited PDFs, or manual roadmap edits.

---

## 🧪 Zero-API-Key Offline Demo Tracks (100% Real Verified Data)

Li-Scout launches ready to explore with **zero API key** and **zero network calls** via two built-in offline tracks assembled entirely from real published papers, real `pdfplumber`-audited manuscripts, real 100-row Lens.org patent exports, and real published USPTO independent Claim 1 texts:

| Demo Track | Technical Scope | Primary IPC / CPC | Bundled Real-World Contents |
|---|---|---|---|
| **Demo Track 1 (Primary): QSE** | Quasi-Solid / In-Situ Gel-Polymer Electrolytes for High-Safety & Wide-Temperature Li Batteries | `H01M 10/0565` | 14 OpenAlex papers, 4 `pdfplumber`-audited *Nature Communications* PDFs, 100 Lens.org records (59 Simple Patent Families), 15 real paper–patent crossovers, 2 USPTO Claim 1s |
| **Demo Track 2 (Frontier): SSB** | Sulfide & Halide All-Solid-State Electrolytes — Low-Pressure Interface Engineering | `H01M 10/0562` | 15 OpenAlex papers, 4 `pdfplumber`-audited *Nature* / *Nat. Nanotechnol.* / *Nat. Mater.* PDFs, 100 Lens.org records (69 Simple Patent Families), 15 real paper–patent crossovers, 2 USPTO Claim 1s |

Pre-generated sample Executive Scouting Briefs from both demo tracks (~7 pages on Letter portrait for a complete 4-tab dossier with all 8 structured tables, verbatim PDF evidence, patent crossovers, Claim 1 reviews, and 3-stage validation gates; ~2–4 pages for concise standalone briefs) are included for direct inspection:
* [`samples/demo_qse_executive_scouting_brief.docx`](samples/demo_qse_executive_scouting_brief.docx) · [`samples/demo_qse_executive_scouting_brief.html`](samples/demo_qse_executive_scouting_brief.html)
* [`samples/demo_ssb_executive_scouting_brief.docx`](samples/demo_ssb_executive_scouting_brief.docx) · [`samples/demo_ssb_executive_scouting_brief.html`](samples/demo_ssb_executive_scouting_brief.html)

---

## 💡 Why Use This App? (How It Saves Time & Why You Can Trust the Results)

### How It Saves You Time
* **From Hundreds of Abstracts to Top Labs in Minutes:** Map leading universities, senior PIs, geographic momentum, and high-signal candidates without manually skimming endless journal tables or copying metadata into spreadsheets.
* **Spot Coin-Cell Artifacts Before Starting Lab Validation:** Quickly check whether an eye-catching cycling curve was measured with low cathode loading (`< 2 mAh/cm²`), thick Li foil (`> 100 µm`), flooded electrolyte (`E/C > 5 g/Ah`), or high stack pressure (`> 10 MPa`)—or whether those parameters were omitted altogether.
* **Skip Manual Patent De-Duplication & Report Formatting:** Collapse multi-jurisdiction CN/US/EP/JP/WO duplicates into unique Simple Patent Families, surface academic-to-industry IP crossovers automatically, and export formatted Word, Excel, and HTML dossiers ready for R&D reviews.

### Why You Can Trust the Results (Scientific & Analytical Reliability)
Battery researchers and technical reviewers rightly expect transparent electrochemistry and verifiable citations rather than black-box AI summaries:

1. **Deterministic First-Principles Electrochemistry Math — Zero AI Guessing:**  
   When papers report raw component dimensions instead of N/P or E/C directly, Li-Scout computes implied values in pure Python (tagged `Derived (First-Principles)`) with explicit formulas and assumptions:
   * **Implied N/P Ratio:** $\text{N/P} = (t_{\text{Li}} \times 0.206\ \text{mAh/cm}^2) / Q_{\text{areal}}$ (where $t_{\text{Li}}$ is Li foil thickness in $\mu\text{m}$)
   * **Implied E/C Ratio:** $\text{E/C} = V_{\mu\text{L}} / (\pi (d/20)^2 \times Q_{\text{areal}})$ in $\mu\text{L/mAh}$ (or directly from cell capacity for pouch/cylindrical cells), converted to $\text{g/Ah}$ using electrolyte density (`1.2 g/mL` carbonate default, `1.4 g/mL` fluorinated default)
2. **Verbatim PDF Grounding & Omission Transparency (Inspired by PaperQA2 & LeMat-Synth):**  
   Every extracted experimental parameter is required to link back to its **exact verbatim quote** and page number in the source PDF (preserved byte-for-byte across the UI and all exports). Crucially, missing parameters are separated into an amber **Omitted in Full Text** flag rather than guessed or conflated with **Confirmed Lab-to-Commercial Gaps**.
3. **IP-Analyst Rigor — Simple Patent Family Deduplication & Conflict-Guarded Matching:**  
   Multi-country patent filings are consolidated by **Simple Patent Family** (reporting family size as an indicator of commercial investment), assignees are clustered with `RapidFuzz` using academic conflict guards so distinct universities never merge, and Paper-to-Patent PI matching enforces strict surname and initial verification to prevent false positives.
4. **Theme-Native ECharts Visuals Across All 4 Tabs:**  
   Every interactive chart across Tabs 1–4—including Global Lab/PI Radars, Reality Audit status breakdowns, Patent Family timelines, the Assignee × CPC White-Space Heatmap, and Industrial Scenario Suitability rankings—renders via theme-native **Apache ECharts** (`st.echarts_chart`) with automatic Light/Dark contrast and zero legacy Plotly overhead.
5. **Publication-Grade Chemistry Typography (`chem_format.py`):**  
   A shared presentation formatter renders Unicode chemical formulas, ions, and units consistently across Tabs 1–4 and `.docx` / `.xlsx` / `.html` exports (e.g., `LiFePO₄`, `Li(Ni₀.₆Co₀.₂Mn₀.₂)O₂`, `Li₆PS₅Cl`, `LiPF₆`, `Li⁺`, `mAh/cm²`, `mA cm⁻²`, `8.2 × 10⁻⁴ S cm⁻¹`) while **strictly protecting** commercial acronyms (`NCM622`, `NCM811`, `CR2032`, `18650`, `Battery500`), IPC/CPC codes (`H01M 10/0565`), patent publication numbers, URLs/DOIs, AI model IDs, numeric ranges (`10–20 mS/cm`), and **byte-for-byte verbatim PDF evidence quotes**.
6. **Verified by 797 Automated Quality Checks:**  
   Every deterministic calculation, parser guardrail, patent matcher, export serializer, trilingual string key, and Streamlit UI flow is verified by an automated `pytest` suite (`tests/`), exercising real `pdfplumber`, `RapidFuzz`, and `openpyxl` backends.

### Incremental Fetch, Append & Resume Screening in Tab 1
You do not have to download thousands of papers up front. Tab 1 supports an incremental, non-destructive workflow so you can inspect a small batch first and expand the same search only when it looks promising:

1. **Fetch an initial batch:** Enter your search topic, optional journal/year filters, and a starting **Max Papers to Fetch** size (for example, `200 papers`), then click **Fetch Literature & Build Lab Radar**.
2. **Screen & shortlist first:** Run **Step 2 (Abstract Screening & Key-Insight Extraction)** to score the initial batch and shortlist promising candidates.
3. **Expand without losing work:** Select an additional batch size in **Max Papers to Fetch** (for example, `500 papers`) and click **Load More & Append** (e.g., `Load More & Append (+500)`). Li-Scout fetches the next slice of matching results, deduplicates automatically, keeps all prior papers, AI scores, and shortlist picks intact, and refreshes the **Global Lab Radar** automatically.
4. **Screen only the new papers:** Click **Start / Resume Abstract Screening** in Step 2—already-screened papers are skipped automatically so only the newly appended abstracts are processed.

* **Query-Consistency Guardrail:** Changing **Keywords / Research Topic**, **Journal Filter**, **Year Range**, **OpenAlex sort order**, or **"Only fetch papers with abstracts"** automatically disables **Load More & Append** so incompatible searches are never mixed. Restore those inputs to continue appending, or click **Fetch Literature & Build Lab Radar** to start a fresh search. *(Adjusting **Max Papers to Fetch** or abstract backfill stays compatible with appending.)*
* **Keyless Paging, OpenAlex API Key & Emergency Backups:** Without an OpenAlex key, numbered paging appends cleanly up to OpenAlex's **10,000-result cap**. Adding a free **OpenAlex API key** in the sidebar's **`API Keys (Optional)`** menu unlocks deeper cursor sweeps past 10,000 results (when starting a fresh search). If OpenAlex is temporarily unavailable and results come from the **Semantic Scholar** or **Europe PMC** emergency backup engines, those backups are capped at **100 results** and cannot paginate further.
* **Saved Progress (`.json`):** Clicking **Save Progress (`.json`)** and later restoring it via **Resume Saved Progress** preserves your loaded papers, screening results, shortlist selections, **and** active search pagination position across browser sessions—so you can resume both screening and **Load More & Append** where you left off. *(Older saved progress files created before pagination tracking still load normally for viewing and Step 2 screening.)*

### How Tab 1 Relevance Scores Work (0–10 Scale)
During **Step 2 (Abstract Screening & Key-Insight Extraction)**, each screened paper receives a **0–10 relevance score** to help you rank and shortlist candidates for deeper reading in Tab 2:
* **Green (`≥ 8.5`):** Strong match — directly aligned with your battery topic and practical cell signals.
* **Blue (`6.5–8.4`):** Relevant — useful related chemistry or methods worth skimming.
* **Orange (`< 6.5`):** Lower match — tangential, review-level, or missing key details in the abstract.

**Gemini AI vs. Offline Keyword Scoring:** When a free Gemini API key is saved, Gemini reads each abstract and scores both topic alignment and practical battery relevance. Without a key, offline mode estimates scores with rough keyword matching, which is much less accurate on varied abstracts.

### Missing or Shortened Abstracts in Tab 1
Open literature databases (OpenAlex, Semantic Scholar, and Europe PMC) do not always receive complete abstracts from paywalled publishers. For example, some journals—especially **Royal Society of Chemistry (RSC)** titles such as *Energy & Environmental Science*, *Journal of Materials Chemistry A*, *Chemical Communications*, and *Chemical Science*—often index no abstract at all or only a short summary snippet instead of the full abstract.

To keep screening clear and transparent, Tab 1 automatically flags affected papers:
* **Summary warning banner:** Whenever any loaded paper has a missing or shortened abstract, Tab 1 shows a compact warning banner above the paper list with the counts.
* **`No abstract` (missing abstract):** Automated screening is skipped—cards show *"No abstract available — automated screening skipped"* with a warning note, and the table's **Scoring** column displays **`No abstract`** instead of *Pending*.
* **`Partial abstract` (likely shortened abstract):** Cards display an amber **`Partial abstract`** badge, and expanding **View abstract** shows a warning banner at the top of the panel.

To read the complete abstract for any flagged paper, open its **Publisher / DOI** link to view the article directly on the publisher's website (or check **"Only fetch papers with abstracts"** in Step 1 if you want fetched results focused on papers with indexed abstracts).

### Cited Practical-Cell Reality Audit Benchmarks (Tab 2)
Tab 2 evaluates **only metrics applicable to your active technology track** (*QSE / LMB*, *All-Solid-State SSB*, or *Conventional Liquid Li-Ion*) and lets you customize thresholds live in the sidebar:

| Metric | Active Track | Practical / Target | Borderline / Caution | Confirmed Lab-Gap | Primary Cited Benchmark |
|---|---|---|---|---|---|
| **Cathode Areal Loading** | All | `≥ 3.0 mAh/cm²` *(EV ≥ 4.0)* | `2.0–3.0 mAh/cm²` | `< 2.0 mAh/cm²` | Battery500; Liu et al. (*Nat. Energy* 2019); Randau et al. (*Nat. Energy* 2020) |
| **N/P Ratio / Li Thickness** | LMB / QSE / SSB | `N/P ≤ 2.5` *(or Li ≤ 50 µm / anode-free)* | `N/P 2.5–5.0` *(or 50–100 µm)* | `N/P > 5.0` *(or Li > 100 µm)* | Battery500; Liu et al. (*Nat. Energy* 2019) |
| **E/C Ratio (Liquid)** | Liquid / Hybrid QSE | `≤ 3.0 g/Ah` | `3.0–5.0 g/Ah` | `> 5.0 g/Ah` | Battery500; Liu et al. (*Nat. Energy* 2019) |
| **Liquid Plasticizer Content** | QSE / Gel-Polymer | `≤ 20 wt%` | `20–40 wt%` | `> 40 wt%` | Industrial semi-solid / gel-polymer electrolyte benchmarks |
| **Stack Pressure** | All-Solid-State (SSB) | `≤ 2.0 MPa` | `2.0–10.0 MPa` | `> 10.0 MPa` | Janek & Zeier (*Nat. Energy* 2023); Randau et al. (*Nat. Energy* 2020) |
| **Electrolyte / Separator Thickness** | SSB & QSE | `≤ 50 µm` *(target ≤ 30 µm)* | `50–100 µm` | `> 100 µm` | Randau et al. (*Nat. Energy* 2020) |
| **Operating Temperature** | SSB & Polymer QSE | `20–30 °C` *(or ≤ −20 °C cold demo)* | `35–50 °C` | `≥ 55 °C` *(elevated-only)* | Standard room-temperature EV / ESS operation |
| **Cell Format** | All | Multi-layer / Ah pouch | Single-layer small pouch | Coin cell / symmetric cell only | Commercial scale-up readiness |

#### How Practical vs. Borderline Thresholds Work

1. **A grading ruler, not a search filter:**  
   These cutoffs only color-grade uploaded full-text PDFs in **Tab 2** (and feed into **Tab 4** readiness and scenario scores). They **never** exclude, filter, or hide papers during Tab 1 literature searches or Tab 2 PDF uploads.
2. **Why a "Borderline" middle zone exists:**  
   To be transparent, **Borderline / Caution** is not an official industry standard claiming a cell is already commercial-ready — only the **Practical / Target Met** cutoffs come from cited commercial benchmarks (Battery500, Liu et al. *Nat. Energy* 2019, Randau et al. *Nat. Energy* 2020, and Janek & Zeier *Nat. Energy* 2023). Because very few frontier academic papers hit every commercial target on day one, the Borderline zone measures *how close or far* a study is from practical scale — separating promising near-practical results worth considering for validation (for example, `3 MPa` stack pressure, `2.5 mAh/cm²` cathode loading, or a single-layer pouch cell) from major lab-only artifacts (such as a `50 MPa` press, `0.8 mAh/cm²` ultra-thin cathode, or a flooded coin cell).
3. **`min` *or* `max` (never both) — and why 2 cutoffs create 3 zones:**  
   Every numeric metric in the sidebar uses two cutoffs in one direction — either **`min`** (when higher is better) or **`max`** (when lower is better), never both. Those two cutoffs divide the scale into three clear zones:
   * **Cathode Areal Loading** *(higher is better → uses two `min` cutoffs, default `3.0` practical min and `2.0` borderline min)*:  
     `< 2.0 mAh/cm²` = **Confirmed Lab-to-Commercial Gap** · `2.0–3.0 mAh/cm²` = **Borderline / Caution** · `≥ 3.0 mAh/cm²` = **Practical / Target Met**
   * **Stack Pressure** *(lower is better → uses two `max` cutoffs, default `2.0` practical max and `10.0` borderline max)*:  
     `≤ 2.0 MPa` = **Practical / Target Met** · `2.0–10.0 MPa` = **Borderline / Caution** · `> 10.0 MPa` = **Confirmed Lab-to-Commercial Gap**
   *(N/P ratio, Li foil thickness, E/C ratio, liquid plasticizer share, and separator/SSE thickness all follow the same lower-is-better `max` pattern as Stack Pressure.)*
4. **Operating Temperature's three cutoffs & sub-zero credit:**  
   Operating Temperature uses three cutoffs to distinguish ambient operation from heated-only tests:
   * **Practical / Target Met:** Tested at room temperature or below (`≤ 30 °C` by default).
   * **Borderline / Caution:** Mildly heated testing above the practical max up to the borderline max (`30–50 °C` by default) without room-temperature validation.
   * **Confirmed Lab-to-Commercial Gap:** Elevated-temperature-only testing above the borderline max (`> 50 °C`) or at or above the elevated-only lab-gap floor (`≥ 55 °C` by default) without room-temperature or cold-temperature validation.
   * **Sub-zero credit:** Papers that demonstrate sub-zero operation (`≤ −20 °C`) automatically pass as **Practical / Target Met** even if they also report elevated-temperature tests.
5. **Prefer strict Pass / Fail grading?**  
   Set any metric's **Borderline** cutoff equal to its **Practical** cutoff in the sidebar. That removes the orange middle zone for that metric so any cell missing the practical target is graded directly as a **Confirmed Lab-to-Commercial Gap**.
6. **How the 0–100 Practical Readiness Score is weighted:**  
   Every metric applicable to your active technology track contributes equally to the manuscript's 0–100 **Practical Readiness Score**, using four fixed weights:
   * **Practical / Target Met** = `100%`
   * **Borderline / Caution** = `60%`
   * **Omitted in Full Text** = `25%` *(a transparency penalty when a paper leaves out a critical condition — Li-Scout never guesses missing numbers)*
   * **Confirmed Lab-to-Commercial Gap** = `0%`

---

## 🎛️ Plain-Language Guide to Sidebar Controls

Whether you are exploring the built-in demos or auditing your own battery papers and patent exports, here is what each control in the left-hand **Li-Scout Control Center** sidebar does:

* **Language / 语言 / 語言 (`English` / `简体中文` / `繁體中文（香港）`):**  
  Switches the entire interface—including charts, tables, roadmap defaults, and exported `.docx` / `.xlsx` / `.html` briefs—among English, native Simplified Chinese, and Hong Kong Traditional Chinese without resetting your active tab or losing your edits.
* **Workspace Mode:**
  * **Demo Track 1 (QSE)** & **Demo Track 2 (SSB):** Pre-load verified real-world literature, audited PDFs, Lens.org patent exports, and USPTO Claim 1 samples across all 4 tabs for instant 100% offline exploration.
  * **Custom Live Scouting Mode:** Clears demo data to give you a clean workspace for your own OpenAlex searches, uploaded PDFs, and custom patent CSV/JSON files (includes a one-click **Reset custom workspace** button).
* **Active Technology Track (*QSE / LMB*, *All-Solid-State SSB*, or *Conventional Liquid Li-Ion*):**  
  Controls which practical-cell rules apply in Tab 2 and which engineering gates are proposed in Tab 4. For example, selecting **SSB** enables **Stack Pressure** checks and hides liquid **E/C Ratio** rules; selecting **Conventional Liquid Li-Ion** hides Li-metal foil and stack-pressure metrics.
* **`API Keys (Optional)` Popover:**  
  Lets you optionally paste a free **Google Gemini API Key** (for AI extraction in Tabs 1–3, picking `gemini-3.5-flash-lite` default, `gemini-3.1-flash-lite`, `gemini-4-hydrogen`, or a custom model ID) **and/or** an optional free **OpenAlex API Key** ([`https://openalex.org/rest-api`](https://openalex.org/rest-api), recommended if OpenAlex temporarily pauses anonymous searches with HTTP 503 or for deeper cursor sweeps beyond 10,000 results). Both keys stay strictly in temporary browser session memory and are never logged, cached, or saved to disk. Without a Gemini key, Li-Scout displays **Offline rule-based mode** and continues running deterministically; without an OpenAlex key, Tab 1 uses numbered paging up to 10,000 results and automatically falls back to **Semantic Scholar** and **Europe PMC** if OpenAlex is temporarily unavailable.
* **Practical-Cell Benchmark Thresholds (Expandable):**  
  Lets you adjust the Practical and Borderline cutoffs for the active track (e.g., raising EV areal loading to `≥ 4.0 mAh/cm²` or tightening stack pressure to `≤ 1.0 MPa`). These cutoffs **only grade uploaded PDFs in Tab 2** (and feed into Tab 4 scores) — they never filter or hide papers in Tab 1. All loaded Tab 2 audits re-score immediately with built-in ordering checks, hover tooltips (`?`) on every box, and a one-click **Reset to Literature Defaults** button (see [How Practical vs. Borderline Thresholds Work](#how-practical-vs-borderline-thresholds-work) above for full details).
* **Workspace Summary:**  
  Live counters at the bottom of the sidebar showing how many **Papers loaded**, **Shortlisted**, **Audited PDFs**, and **Patent families** are currently active across Tabs 1–4.

---

## 💻 Running the App on Your Own Computer

### Step 1: Install Python
Make sure you have **Python 3.11 or 3.12+** installed from [python.org](https://www.python.org/downloads/). *(On Windows, check **"Add Python to PATH"** during installation.)*

### Step 2: Download This Repository
Click the green **"Code"** button on GitHub and select **"Download ZIP"**, or clone with Git:
```bash
git clone https://github.com/MarkJYCui/li-ion-tech-scout.git
cd li-ion-tech-scout
```

### Step 3: Create an Isolated Virtual Environment & Launch

#### Option 1: Using `uv` (Recommended — Fast)
```bash
uv venv --python 3.12 .venv

# Windows PowerShell:
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
.venv\Scripts\streamlit.exe run app.py

# macOS / Linux:
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/streamlit run app.py
```

#### Option 2: Standard Python `venv`
```bash
python -m venv .venv

# Windows PowerShell:
.venv\Scripts\pip.exe install -r requirements.txt
.venv\Scripts\streamlit.exe run app.py

# macOS / Linux:
.venv/bin/pip install -r requirements.txt
.venv/bin/streamlit run app.py
```
The app opens automatically in your browser at `http://localhost:8501`.

<a id="gemini-api-key"></a>

### 🔑 Getting a Free Google Gemini API Key in Under 1 Minute (Recommended for Live Papers & PDFs)
> [!IMPORTANT]
> **What works 100% offline vs. where a free API key helps:**  
> Both built-in QSE & SSB demo tracks, OpenAlex literature retrieval & Global Lab Radar charts, `pdfplumber` PDF parsing, first-principles N/P & E/C reality math, `RapidFuzz` patent family & crossover analytics, industrial scenario matching, and all `.docx` / `.xlsx` / `.html` brief exports work **100% offline** with zero API keys required (deterministic offline rule-based extractors are also included for Tabs 1–3).  
> However, **getting a free Google Gemini API key is strongly recommended for live custom abstract screening, arbitrary full-text PDF audits, and independent Claim 1 breakdowns**. Basic offline keyword matching is less accurate across diverse publisher tables and legal claim phrasing.

Anyone can get a free Gemini API key in **under 1 minute** (no credit card required):
1. **Generate a Free Key:** Visit **[Google AI Studio (https://aistudio.google.com/apikey)](https://aistudio.google.com/apikey)**, sign in with any Google account, and click **"Create API key"**.
2. **Open the Key Popover in the Sidebar:** Launch Li-Scout and click **`API Keys (Optional)`** in the left sidebar.
3. **Paste & Save:** Paste your Gemini key, keep the default **`gemini-3.5-flash-lite`** model selected (or switch to `gemini-3.1-flash-lite`, `gemini-4-hydrogen`, or a custom model ID), and click **Save key**. Because Tab 1 batches **10 papers per AI request** with automatic request pacing, automatic batch retry, and daily-limit auto-pause with saved progress, a single free-tier key (**500 requests/day**) analyzes **`10 papers per request × 500 requests/day = up to 5,000 papers/day free`**!
4. **Optional OpenAlex API Key (Same Popover):** Tab 1 searches work with no OpenAlex key (using numbered paging up to 10,000 results plus automatic **Semantic Scholar** and **Europe PMC** fallback if OpenAlex is temporarily unavailable). If OpenAlex temporarily pauses anonymous searches with HTTP 503—or if you want deeper cursor sweeps—you can also paste a free OpenAlex API key from **[OpenAlex (`https://openalex.org/rest-api`)](https://openalex.org/rest-api)** in the same **`API Keys (Optional)`** menu. Both keys stay strictly in temporary browser session memory and are never logged, cached, or saved to disk.

*(Optional for local installations: Copy `.env.example` to `.env` and set `GEMINI_API_KEY`—and optionally `OPENALEX_API_KEY`—to load your keys automatically on startup.)*

---

## 🧪 Running Automated Tests

Always execute the test suite through the project-local virtual environment:

```bash
# Windows PowerShell:
.venv\Scripts\pytest.exe -q

# macOS / Linux:
.venv/bin/pytest -q
```

The automated test suite covers Pydantic v2 data contracts, OpenAlex/Semantic Scholar/Europe PMC search resilience, paced abstract-screening batches & saved JSON progress, `pdfplumber` two-column/table PDF extraction, first-principles N/P & E/C reality auditing, `RapidFuzz` Simple Family deduplication, PI-to-patent crossover matching & Claim 1 analysis, 4-scenario matching & 3-stage Go/No-Go gate generation, pure-Python `.docx`/`.xlsx`/`.html` export round-trips (verified with `openpyxl`), Unicode chemistry typography, full English / 简体中文 / 繁體中文（香港） translation parity, and headless Streamlit `AppTest` end-to-end UI smoke checks.

---

## 📁 Repository Structure

```text
li-ion-tech-scout/
├── app.py                        # Streamlit shell (sidebar, trilingual toggle, Demo QSE/SSB, 4-tab router)
├── models.py                     # Pydantic v2 data contracts across Tabs 1–4
├── localization.py               # Complete English / 简体中文 / 繁體中文（香港） UI string catalog (100% key parity)
├── chem_format.py                # Presentation-layer Unicode chemistry & electrochemistry formatter
├── export_engine.py              # Pure-Python OpenXML .docx / .xlsx & offline interactive .html exporter
├── .streamlit/
│   └── config.toml               # Native dual Light/Dark theme configuration
├── scouting/
│   ├── search.py                 # OpenAlex numbered/cursor paging + Semantic Scholar & Europe PMC search/abstract fallback
│   ├── domain_config.py          # Abstract-screening & full-text schemas, IPC/CPC presets & cited QSE/SSB/Li-ion benchmarks
│   ├── extractor.py              # Paced abstract-screening batches + verbatim-grounded full-text PDF extraction
│   ├── pdf_reader.py             # pdfplumber (MIT) two-column/table parser + pypdf fallback + ref stripping
│   └── reality_audit.py          # Deterministic practical-cell auditor + first-principles N/P & E/C math
├── patents/
│   ├── parser.py                 # Lens.org & Google Patents CSV/JSON normalizer & IPC/CPC preset filter
│   └── analyzer.py               # Simple Family dedup, RapidFuzz assignee/PI matcher, white-space & Claim 1
├── validation/
│   └── scenario_planner.py       # 4-scenario matcher & editable 3-stage coin-to-pouch Go/No-Go roadmap
├── ui/
│   ├── styles.py                 # Minimal scoped dropdown styling
│   ├── widgets.py                # Shared safe Markdown, language, and UI widget helpers
│   ├── tab_literature.py         # Tab 1: Search, Abstract Screening, Global Lab/PI Radar & Shortlist
│   ├── tab_reality_audit.py      # Tab 2: Standalone PDF Reality Audit, Scorecard & Comparison Export
│   ├── tab_patents.py            # Tab 3: Patent Landscape, ECharts White-Space Heatmap, Crossovers & Claim 1
│   └── tab_brief.py              # Tab 4: Scenario Matcher, Editable Go/No-Go Roadmap & Brief Export
├── samples/
│   ├── demo_loader.py            # Offline demo loader for QSE and SSB bundles
│   ├── demo_qse/                 # Verified real QSE papers, audited PDFs, Lens CSV & USPTO Claim 1s
│   ├── demo_ssb/                 # Verified real SSB papers, audited PDFs, Lens CSV & USPTO Claim 1s
│   └── *.docx / *.html           # Pre-generated sample QSE & SSB Executive Scouting Briefs
├── tests/                        # 797 unit, real-backend, UI AppTest, and end-to-end smoke tests
├── third_party_licenses/         # PaperQA2, LeMat-Synth, pdfplumber, and RapidFuzz licenses
├── README.md                     # English documentation
├── README.zh-CN.md               # Simplified Chinese documentation
├── README.zh-HK.md               # Hong Kong Traditional Chinese documentation
├── LICENSE                       # MIT License
├── requirements.txt
├── pytest.ini
└── .env.example
```

---

## 🙏 Acknowledgments & Open-Source Attributions

Battery science moves faster when practical experimental standards and open-source tools are shared openly. Built to bridge the gap between high-impact battery publications and real pouch-cell engineering, Li-Scout was made possible by combining domain knowledge in battery electrochemistry with the generous work of the open-source scientific software community.

In particular, this platform relies on and draws methodological inspiration from four open-source projects, all 100% MIT / BSD / Apache-2.0 compatible (avoiding AGPL PDF dependencies). Their license texts are preserved in [`third_party_licenses/`](third_party_licenses/):

* **[pdfplumber](https://github.com/jsvine/pdfplumber)** *(MIT License)* — Primary two-column and table-aware PDF extraction (`scouting/pdf_reader.py`; license at [`third_party_licenses/pdfplumber-LICENSE.txt`](third_party_licenses/pdfplumber-LICENSE.txt)).
* **[RapidFuzz](https://github.com/rapidfuzz/RapidFuzz)** *(MIT License)* — High-precision fuzzy assignee clustering and PI-to-patent crossover matching (`patents/analyzer.py`; license at [`third_party_licenses/rapidfuzz-LICENSE.txt`](third_party_licenses/rapidfuzz-LICENSE.txt)).
* **[PaperQA2](https://github.com/Future-House/paper-qa)** *(FutureHouse, Apache 2.0 License)* — Inspiration for academic PDF Unicode normalization, de-hyphenation, verbatim citation grounding, and trailing reference stripping (`scouting/pdf_reader.py` and `scouting/extractor.py`; license at [`third_party_licenses/PaperQA2-LICENSE.txt`](third_party_licenses/PaperQA2-LICENSE.txt)).
* **[LeMat-Synth](https://github.com/LeMaterial/lematerial-llm-synthesis)** *(LeMaterial Team, Apache 2.0 License)* — Inspiration for structured materials synthesis and experimental parameter extraction schemas (`scouting/domain_config.py` and `scouting/extractor.py`; license at [`third_party_licenses/LeMat-Synth-LICENSE.txt`](third_party_licenses/LeMat-Synth-LICENSE.txt)).

---

## 📄 License

This project is released under the **[MIT License](LICENSE)**. Third-party components used or adapted in this repository remain governed by their respective licenses in [`third_party_licenses/`](third_party_licenses/).
