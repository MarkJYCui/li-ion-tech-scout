<p align="center">
  🌐 <a href="README.md">English</a> &nbsp;|&nbsp;
  <a href="README.zh-CN.md">简体中文</a> &nbsp;|&nbsp;
  <strong>繁體中文（香港）</strong>
</p>

# Li-Scout — 鋰離子前沿技術探索與可行性平台

[![Open in Streamlit](https://static.streamlit.io/badges/streamlit_badge_black_white.svg)](https://li-ion-tech-scout.streamlit.app/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](https://www.python.org/downloads/)
[![Streamlit](https://img.shields.io/badge/Streamlit-1.57%2B-FF4B4B.svg)](https://streamlit.io/)
[![Trilingual](https://img.shields.io/badge/Language-English%20%7C%20%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87%20%7C%20%E7%B9%81%E9%AB%94%E4%B8%AD%E6%96%87%EF%BC%88%E9%A6%99%E6%B8%AF%EF%BC%89-10B981.svg)](README.md)

一個互動式、三語（**English + 简体中文 + 繁體中文（香港）**）的研究情報與實用化可行性平台，專為**下一代鋰離子與鋰金屬電池**研究人員及研發團隊打造——涵蓋準固態電解質（QSE）/ 凝膠聚合物電解質、硫化物與鹵化物全固態電解質（SSB）、高壓正極、矽 / 鋰金屬負極以及液態電解質。

👉 **[線上體驗（免安裝、無須 API 密鑰）](https://li-ion-tech-scout.streamlit.app/)** — [https://li-ion-tech-scout.streamlit.app/](https://li-ion-tech-scout.streamlit.app/)

---

## 🚀 快速指南：4 個可獨立使用的分頁能做什麼

使用本平台無需任何編程經驗。所有功能都透過一個劃分為四個分頁的互動式 Web 介面運行——**每個分頁都可 100% 獨立使用**，也可端到端順暢串聯為一份統一的技術探索檔案：

* **分頁 1 — 前沿文獻與全球實驗室雷達（摘要篩選）：**  
  透過 OpenAlex 檢索同儕評審的電池文獻——可按目標期刊與出版年份篩選——隨即在**無需 API 密鑰**的情況下繪製全球領先大學、末位作者首席研究員（PI）、國家分佈與年度發文速度圖譜。未配置 OpenAlex 密鑰時，分頁 1 採用頁碼分頁檢索（最多 10,000 條結果），並在 OpenAlex 暫時不可用時自動備援切換至 **Semantic Scholar** 與 **Europe PMC** 進行文獻檢索與摘要回填。隨後運行可調速、可暫停的**摘要篩選與關鍵洞見提取**，以 JSON 檔案儲存進度，從而把最有前景的候選文獻列入入圍清單以供深入閱讀——並可隨時使用**載入更多並追加**按批次增量擴展同一檢索，同時完整保留原有文獻、AI 評分與入圍清單。  
  > 💡 **免費的 `API 密鑰（可選）` 浮層（Gemini 與 OpenAlex）：** 兩套內置 QSE 與 SSB 演示路線、無密鑰文獻檢索、全球實驗室雷達圖表、`pdfplumber` PDF 解析、按參數反算的 N/P 比與 E/C 計算、專利同族與關聯分析、場景匹配以及全部報告匯出，均可在**零 API 密鑰**下運行（演示路線支援 **100% 離線**）。在左側邊欄的 **`API 密鑰（可選）`** 選單中，你可以按需加入免費的 **Google Gemini API 密鑰**（[在 Google AI Studio 不到 1 分鐘即可取得](https://aistudio.google.com/apikey)）以啟用分頁 1–3 的高精度 AI 提取——**每天可免費處理多達 5,000 篇論文**（`每次請求 10 篇論文 × 每天 500 次請求`；見下方 [1 分鐘設定指南](#gemini-api-key)）——**及/或**可選的免費 **OpenAlex API 密鑰**（[`https://openalex.org/rest-api`](https://openalex.org/rest-api)，當 OpenAlex 臨時以 HTTP 503 暫停匿名檢索或需要超過 10,000 條結果的更深度游標檢索時建議使用）。兩項密鑰均嚴格保留在臨時瀏覽器工作階段記憶體中，絕不記錄日誌、快取或儲存到磁碟。
* **分頁 2 — 全文實用化條件審計（全文 PDF 篩選）：**  
  直接拖放 1 至 N 篇電池全文 PDF（採用雙欄與表格感知解析，並自動剝離參考文獻部分），提取有**精確逐字引文與頁碼**支撐的電芯測試條件。Li-Scout 會依據原始尺寸確定性地反算隱含的 **N/P 比**與**注液係數（E/C）**，並按文獻引證、可即時編輯的實用化門檻審計每篇稿件——清晰區分**實用化 / 達標**、**臨界 / 須關注**、**全文未報道**與**實驗室與產業差距**。
* **分頁 3 — 專利全景及論文與專利關聯情報：**  
  上載來自 **Lens.org** 或 **Google Patents** 的 CSV 或 JSON 專利匯出檔案，按目標鋰離子 IPC/CPC 預設（`H01M 10/052`–`0569`）篩選，將全球申請去重為按同族規模排序的唯一**簡單同族**，自動對專利權人進行聚類與分類，探索互動式**專利權人 × CPC 技術空白區熱力圖**，把分頁 1 的學術首席研究員（PI）與機構同專利發明人 / 申請人交叉匹配，並審閱獨立**權利要求 1** 的保護邊界與迴避設計風險（可貼上權利要求 1 文本或上載專利 PDF）。
* **分頁 4 — 可行性矩陣、場景匹配與前沿技術評估簡報匯出：**  
  在四種產業部署場景（*高比能 EV / eVTOL*、*極寒低溫*、*高安全半固態*、*長壽命 ESS*）下為候選技術評分，直接依據分頁 2 與分頁 3 標記的差距，自動填充可編輯的 **三階段 鈕扣電池 → 單層軟包電芯 → 多層軟包電芯 / JDP Go/No-Go 驗證路線圖**，運行即時 What-If 目標電芯模擬，並一鍵匯出**可直接打印的 Word（`.docx`）前沿技術評估簡報**、**6 個工作表的 Excel（`.xlsx`）可行性工作簿**以及**離線互動式 `.html` 報告**。

*（說明：可隨時在左側邊欄切換 **English**、**简体中文** 與 **繁體中文（香港）**——當前活動分頁、已入圍論文、已審計 PDF 與路線圖修改都會完整保留。）*

---

## 🔬 端到端技術探索流程（獨立使用或統一串聯）

評估一項來自 *Nature*、*Joule* 或 *Advanced Materials* 的亮眼電池突破能否真正經受實用化軟包電芯測試——以及其知識產權空間是否已被密集佔據——通常需要數週的人工工作，且分散在 PDF 資料夾、電子表格與專利數據庫之間。

Li-Scout 將這四個階段連接為一條透明的單一工作流程，同時允許你直接從任一分頁進入：

```mermaid
flowchart TD
    T1["<b>分頁 1：前沿文獻與實驗室雷達</b><br/>OpenAlex 批量檢索 · 全球實驗室/PI 雷達<br/>（無需 API 密鑰） · 摘要篩選"]
    T2["<b>分頁 2：全文實用化條件審計</b><br/>拖放 PDF · 逐字引文<br/>按參數反算的 N/P 比與 E/C 評分卡"]
    T3["<b>分頁 3：專利全景與論文-專利關聯</b><br/>簡單同族去重 · 專利權人 × CPC<br/>技術空白區 · 權利要求 1 審閱"]
    T4["<b>分頁 4：可行性矩陣與評估簡報</b><br/>4 場景匹配器 · 可編輯三階段 Go/No-Go 路線圖<br/>.docx / .xlsx / .html 匯出"]

    T1 -.->|"下載 PDF 後上載<br/>自動關聯入圍"| T2
    T1 -.->|"入圍 PI<br/>與研究機構"| T3
    T1 -.->|"入圍文獻<br/>清單"| T4
    T2 --> T4
    T3 --> T4
```

### 分頁 1–4 數據流轉說明（自動同步 vs. 手動上載）

* **分頁 1 → 分頁 2（手動上載 PDF + 自動關聯入圍文獻）：** 用戶自行下載全文 PDF（可透過分頁 1 的開放獲取 / DOI 連結或本地資料夾）並拖放到分頁 2 中——Li-Scout 絕不會自動抓取付費牆後的 PDF。分頁 2 會自動顯示*「將已上載 PDF 關聯至分頁 1 的入圍論文」*自動匹配器，確保上載的 PDF 與分頁 1 元數據保持關聯。
* **分頁 1 → 分頁 3（工作階段內自動同步）：** 上載 Lens.org 或 Google Patents 專利匯出檔案後，分頁 1 的首席研究員（PI）與機構會自動同步至分頁 3 的「論文–專利關聯」匹配器（可選擇匹配全部已抓取論文或僅匹配入圍論文）。
* **分頁 1 → 分頁 4（工作階段內自動同步）：** 分頁 1 的入圍論文會自動流入分頁 4（由分頁 1 納入複選框控制），並填充匯出的 `.docx`、`.xlsx` 與 `.html` 簡報的第 2 部分。
* **分頁 2 與分頁 3 → 分頁 4（工作階段內自動同步）：** 分頁 2 已審計的 PDF（包括標記的實驗室與產業差距及未報道指標）以及分頁 3 去重後的專利同族、論文–專利關聯與權利要求 1 審閱結果，會自動流入分頁 4，驅動 4 場景適配度評分、自動填充可編輯的三階段 Go/No-Go 驗證路線圖並生成匯出簡報。
* **側邊欄 → 全部 4 個分頁（即時自動同步）：** 語言、當前技術路線、實用化電芯基準門檻與工作階段 API 密鑰會在全部 4 個分頁間自動同步，不會清空你的入圍論文、已審計 PDF 或手動修改的路線圖。

---

## 🧪 零 API 密鑰離線演示路線（100% 真實核驗數據）

Li-Scout 啟動後即可憑**零 API 密鑰**與**零網絡請求**開始探索，內置兩條離線路線，全部由真實已發表論文、經 `pdfplumber` 審計的真實稿件、真實的 100 行 Lens.org 專利匯出以及真實公開的 USPTO 獨立權利要求 1 文本組裝而成：

| 演示路線 | 技術範圍 | 主要 IPC / CPC | 內置真實數據內容 |
|---|---|---|---|
| **演示路線 1（主路線）：QSE** | 面向高安全與寬溫域鋰電池的準固態 / 原位凝膠聚合物電解質 | `H01M 10/0565` | 14 篇 OpenAlex 論文、4 篇經 `pdfplumber` 審計的 *Nature Communications* PDF、100 條 Lens.org 記錄（59 個簡單同族）、15 組真實論文–專利關聯、2 項 USPTO 權利要求 1 |
| **演示路線 2（前沿）：SSB** | 硫化物與鹵化物全固態電解質——低壓界面工程 | `H01M 10/0562` | 15 篇 OpenAlex 論文、4 篇經 `pdfplumber` 審計的 *Nature* / *Nat. Nanotechnol.* / *Nat. Mater.* PDF、100 條 Lens.org 記錄（69 個簡單同族）、15 組真實論文–專利關聯、2 項 USPTO 權利要求 1 |

兩條演示路線均附帶預生成的前沿技術評估簡報樣本（完整 4 分頁檔案在 Letter 直向紙張上約 7 頁，含全部 8 張結構化表格、PDF 逐字證據、專利關聯、權利要求 1 審閱與三階段驗證關卡；精簡的獨立簡報約 2–4 頁），可直接查看：
* [`samples/demo_qse_executive_scouting_brief.docx`](samples/demo_qse_executive_scouting_brief.docx) · [`samples/demo_qse_executive_scouting_brief.html`](samples/demo_qse_executive_scouting_brief.html)
* [`samples/demo_ssb_executive_scouting_brief.docx`](samples/demo_ssb_executive_scouting_brief.docx) · [`samples/demo_ssb_executive_scouting_brief.html`](samples/demo_ssb_executive_scouting_brief.html)

---

## 💡 為何使用本應用？（如何節省時間，以及為何結果可信）

### 如何為你節省時間
* **從數百篇摘要到頂尖實驗室，只需幾分鐘：** 無需手動翻閱無盡的期刊目錄，也無需把元數據複製進電子表格，即可繪製領先大學、資深首席研究員（PI）、地域態勢與高訊號候選圖譜。
* **在開始實驗室驗證前識破鈕扣電池假象：** 快速核查一條亮眼的循環曲線是否是在低正極面容量（`< 2 mAh/cm²`）、厚鋰箔（`> 100 µm`）、過量電解液（`E/C > 5 g/Ah`）或高堆疊壓力（`> 10 MPa`）下測得的——還是這些參數根本沒有報道。
* **省去手動專利去重與報告排版：** 將 CN/US/EP/JP/WO 多轄區重複申請合併為唯一的簡單同族，自動呈現學術界到產業界的知識產權關聯，並匯出排版好的 Word、Excel 與 HTML 檔案，可直接用於研發評審。

### 為何結果可信（科學性與分析可靠性）
電池研究人員與技術審閱者理應期待透明的電化學計算與可核驗的引文，而非黑箱式 AI 摘要：

1. **確定性的按參數反算電化學計算——零 AI 猜測：**  
   當論文只報道原始組件尺寸而未直接給出 N/P 比或注液係數（E/C）時，Li-Scout 以純 Python 計算隱含值（標記為 `按參數反算`），並給出明確的公式與假設：
   * **隱含 N/P 比：** $\text{N/P} = (t_{\text{Li}} \times 0.206\ \text{mAh/cm}^2) / Q_{\text{areal}}$（其中 $t_{\text{Li}}$ 為鋰箔厚度，單位 $\mu\text{m}$）
   * **隱含注液係數（E/C）：** $\text{E/C} = V_{\mu\text{L}} / (\pi (d/20)^2 \times Q_{\text{areal}})$，單位 $\mu\text{L/mAh}$（軟包 / 圓柱電芯也可直接由電芯容量換算），再按電解液密度換算為 $\text{g/Ah}$（碳酸酯體系預設 `1.2 g/mL`，氟化體系預設 `1.4 g/mL`）
2. **PDF 逐字溯源與參數缺失透明（受 PaperQA2 與 LeMat-Synth 啟發）：**  
   每個提取的實驗參數都必須回鏈到源 PDF 中**精確的逐字引文**與頁碼（在介面與所有匯出檔案中逐位元組保留）。關鍵在於，缺失參數會被單獨歸入琥珀色**全文未報道**標記，而不是被猜測，也不會與**實驗室與產業差距**混為一談。
3. **知識產權分析師級嚴謹——簡單同族去重與衝突防護匹配：**  
   多國專利申請按**簡單同族**合併（並報告同族規模作為商業投入的指標），專利權人使用 `RapidFuzz` 並配合學術衝突防護進行聚類，確保不同大學絕不會被合併；論文與專利的首席研究員（PI）匹配則強制進行嚴格的姓氏與名字首字母核驗，以防誤報。
4. **全部 4 個分頁統一採用主題原生 ECharts 圖表：**  
   分頁 1–4 中的每一張互動式圖表——包括全球實驗室 / PI 雷達、實用化條件審計狀態分佈、專利同族時間線、專利權人 × CPC 技術空白區熱力圖以及產業場景適配度排名——均透過主題原生 **Apache ECharts**（`st.echarts_chart`）渲染，自動適配淺色 / 深色對比，且無舊版 Plotly 的額外負擔。
5. **出版級化學排版（`chem_format.py`）：**  
   共享的展示層格式化器在分頁 1–4 以及 `.docx` / `.xlsx` / `.html` 匯出中一致地渲染 Unicode 化學式、離子與單位（例如 `LiFePO₄`、`Li(Ni₀.₆Co₀.₂Mn₀.₂)O₂`、`Li₆PS₅Cl`、`LiPF₆`、`Li⁺`、`mAh/cm²`、`mA cm⁻²`、`8.2 × 10⁻⁴ S cm⁻¹`），同時**嚴格保護**商業縮寫（`NCM622`、`NCM811`、`CR2032`、`18650`、`Battery500`）、IPC/CPC 代碼（`H01M 10/0565`）、專利公開號、URL/DOI、AI 模型 ID、數值區間（`10–20 mS/cm`）以及**逐位元組保留的 PDF 證據原文引文**。
6. **經 797 項自動化質素檢查驗證：**  
   每一項確定性計算、解析器防護、專利匹配器、匯出序列化器、三語字串鍵與 Streamlit UI 流程，均由自動化 `pytest` 套件（`tests/`）驗證，並實際呼叫真實的 `pdfplumber`、`RapidFuzz` 與 `openpyxl` 後端。

### 分頁 1 的增量檢索、追加與續篩流程
無需一開始就拉取數千篇文獻。分頁 1 支援無損的增量探索流程，讓你先檢視一個小批次，確認方向有價值後再繼續擴展同一檢索：

1. **獲取首批文獻：** 輸入研究主題、可選的期刊/年份篩選條件以及起始的**最大獲取文獻數**（例如 `200 篇文獻`），然後點擊**獲取文獻並構建實驗室雷達**。
2. **先篩選並入圍：** 執行**步驟 2（摘要篩選與關鍵洞察提取）**為首批文獻評分，並將高潛力候選論文列入入圍清單。
3. **無損追加擴展：** 在**最大獲取文獻數**中選擇下一批增量規模（例如 `500 篇文獻`），再點擊**載入更多並追加**（如 `載入更多並追加（+500）`）。Li-Scout 會拉取下一批匹配文獻並自動去重，完整保留原有文獻、AI 評分與入圍清單，同時自動刷新**全球實驗室雷達**。
4. **僅篩選新增文獻：** 在步驟 2 中點擊**開始 / 繼續摘要篩選**——已篩選的論文會自動跳過，僅處理新追加的摘要。

* **檢索條件一致性保護：** 更改**關鍵詞 / 研究主題**、**期刊篩選**、**年份範圍**、**OpenAlex 排序方式**或**「僅獲取有摘要的文獻」**後，**載入更多並追加**會自動停用，以防混入不相容的檢索結果。還原這些篩選條件即可繼續追加，或點擊**獲取文獻並構建實驗室雷達**開始全新檢索。*（調整**最大獲取文獻數**或摘要回補選項仍與追加兼容。）*
* **無密鑰分頁、OpenAlex API 密鑰與應急備援說明：** 未配置 OpenAlex 密鑰時，頁碼分頁可順暢續拉至 OpenAlex 的 **10,000 條結果上限**；在左側邊欄的 **`API 密鑰（可選）`** 選單中加入免費的 **OpenAlex API 密鑰**（並啟動新檢索）即可解鎖超過 10,000 條結果的更深度游標分頁檢索。若 OpenAlex 暫時不可用、結果來自 **Semantic Scholar** 或 **Europe PMC** 應急備援引擎，這些備援結果上限為 **100 篇**，且不支援繼續分頁追加。
* **儲存進度（`.json`）：** 點擊**儲存進度（`.json`）**並在稍後透過**繼續已儲存進度**重新載入時，不僅會跨瀏覽器工作階段保留已載入文獻、篩選結果與入圍清單，還會一併儲存目前檢索的分頁位置——方便下次無縫續篩並繼續使用**載入更多並追加**。*（早先不含分頁狀態的已儲存進度檔案仍可正常載入用於查看與步驟 2 篩選。）*

### 分頁 1 的相關性評分如何運作（0–10 分制）
在 **第 2 步（摘要篩選與關鍵洞見提取）** 中，每篇被篩選的論文都會獲得一個 **0–10 的相關性評分**，幫助你排序並把候選文獻列入入圍清單，供分頁 2 深入閱讀：
* **綠色（`≥ 8.5`）：** 強匹配——與你的電池主題及實用化電芯訊號直接吻合。
* **藍色（`6.5–8.4`）：** 相關——有可借鑑的關聯化學體系或方法，值得略讀。
* **橙色（`< 6.5`）：** 匹配度較低——邊緣相關、綜述性質，或摘要中缺失關鍵細節。

**Gemini AI 與離線關鍵詞評分：** 儲存免費 Gemini API 密鑰後，Gemini 會閱讀每篇摘要，並同時評估主題契合度與電池實用化相關性。未配置密鑰時，離線模式以粗略的關鍵詞匹配估算評分，面對各式各樣的摘要時準確性低得多。

### 分頁 1 中缺失或被截短的摘要
開放文獻數據庫（OpenAlex、Semantic Scholar 與 Europe PMC）並不總能從付費牆後的出版商處獲得完整摘要。例如，部分期刊——尤其是 **Royal Society of Chemistry（RSC）** 旗下的 *Energy & Environmental Science*、*Journal of Materials Chemistry A*、*Chemical Communications* 與 *Chemical Science*——往往完全不收錄摘要，或只收錄一段簡短的摘要片段而非完整摘要。

為保持篩選過程清晰透明，分頁 1 會自動標記受影響的論文：
* **摘要警告橫幅：** 只要已載入的論文存在缺失或被截短的摘要，分頁 1 就會在論文列表上方顯示一條緊湊的警告橫幅並給出數量。
* **`No abstract`（摘要缺失）：** 跳過自動篩選——卡片顯示「無可用摘要——已跳過自動篩選」並附警告說明，表格的**評分**欄顯示 **`No abstract`** 而非 *Pending*（待評分）。
* **`Partial abstract`（摘要可能被截短）：** 卡片顯示琥珀色 **`Partial abstract`** 徽章，展開**查看摘要**後會在面板頂部顯示警告橫幅。

如需閱讀任一被標記論文的完整摘要，可開啟其**出版商 / DOI** 連結，直接在出版商網站上查看文章（或在第 1 步勾選「**僅抓取有摘要的論文**」，讓抓取結果聚焦於有索引摘要的論文）。

### 有文獻引證的實用化電芯條件審計基準（分頁 2）
分頁 2 **僅評估適用於當前技術路線的指標**（*QSE / LMB*、*全固態 SSB* 或 *常規液態鋰離子電池*），並允許你在側邊欄即時自訂門檻：

| 指標 | 適用技術路線 | 實用化 / 達標 | 臨界 / 須關注 | 實驗室與產業差距 | 主要引證基準 |
|---|---|---|---|---|---|
| **正極面容量** | 全部 | `≥ 3.0 mAh/cm²` *（EV ≥ 4.0）* | `2.0–3.0 mAh/cm²` | `< 2.0 mAh/cm²` | Battery500；Liu 等（*Nat. Energy* 2019）；Randau 等（*Nat. Energy* 2020） |
| **N/P 比 / 鋰箔厚度** | LMB / QSE / SSB | `N/P ≤ 2.5` *（或 Li ≤ 50 µm / 無負極）* | `N/P 2.5–5.0` *（或 50–100 µm）* | `N/P > 5.0` *（或 Li > 100 µm）* | Battery500；Liu 等（*Nat. Energy* 2019） |
| **注液係數（E/C，液態）** | 液態 / 混合 QSE | `≤ 3.0 g/Ah` | `3.0–5.0 g/Ah` | `> 5.0 g/Ah` | Battery500；Liu 等（*Nat. Energy* 2019） |
| **液態增塑劑含量** | QSE / 凝膠聚合物 | `≤ 20 wt%` | `20–40 wt%` | `> 40 wt%` | 工業半固態 / 凝膠聚合物電解質基準 |
| **堆疊壓力** | 全固態（SSB） | `≤ 2.0 MPa` | `2.0–10.0 MPa` | `> 10.0 MPa` | Janek & Zeier（*Nat. Energy* 2023）；Randau 等（*Nat. Energy* 2020） |
| **電解質 / 隔膜厚度** | SSB 與 QSE | `≤ 50 µm` *（目標 ≤ 30 µm）* | `50–100 µm` | `> 100 µm` | Randau 等（*Nat. Energy* 2020） |
| **工作溫度** | SSB 與聚合物 QSE | `20–30 °C` *（或 ≤ −20 °C 低溫演示）* | `35–50 °C` | `≥ 55 °C` *（僅高溫）* | 標準室溫 EV / ESS 工況 |
| **電芯形態** | 全部 | 多層 / 安時級軟包 | 單層小軟包 | 僅鈕扣電池 / 對稱電池 | 商業化放大就緒度 |

<a id="how-practical-vs-borderline-thresholds-work"></a>

#### 實用化與臨界門檻如何運作

1. **這是一把評級標尺，而非檢索過濾器：**  
   這些門檻只對**分頁 2** 中已上載的全文 PDF 做顏色評級（並匯入**分頁 4** 的就緒度與場景評分）。它們**絕不會**在分頁 1 的文獻檢索或分頁 2 的 PDF 上載中排除、過濾或隱藏任何論文。
2. **為何存在「臨界」中間區：**  
   為保持透明，**臨界 / 須關注**並非宣稱電芯已可量產的官方行業標準——只有**實用化 / 達標**門檻來自文獻引證的商業化基準（Battery500、Liu 等 *Nat. Energy* 2019、Randau 等 *Nat. Energy* 2020 以及 Janek & Zeier *Nat. Energy* 2023）。由於極少有前沿學術論文一開始就能同時滿足所有商業化目標，臨界區衡量的是某項研究與實用化規模之間的*距離遠近*——把值得納入驗證的、接近實用化的有前景結果（例如 `3 MPa` 堆疊壓力、`2.5 mAh/cm²` 正極面容量或單層軟包電芯）與典型僅限實驗室的假象（如 `50 MPa` 壓機、`0.8 mAh/cm²` 超薄正極或過量電解液的鈕扣電池）區分開來。
3. **`min` 或 `max`（絕不並用）——以及為何 2 個門檻會劃分出 3 個區間：**  
   側邊欄中的每個數值指標都只在一個方向上使用兩個門檻——要麼是 **`min`**（越高越好），要麼是 **`max`**（越低越好），絕不並用。這兩個門檻將刻度劃分為三個清晰區間：
   * **正極面容量** *（越高越好 → 使用兩個 `min` 門檻，預設實用化下限 `3.0`、臨界下限 `2.0`）：*  
     `< 2.0 mAh/cm²` = **實驗室與產業差距** · `2.0–3.0 mAh/cm²` = **臨界 / 須關注** · `≥ 3.0 mAh/cm²` = **實用化 / 達標**
   * **堆疊壓力** *（越低越好 → 使用兩個 `max` 門檻，預設實用化上限 `2.0`、臨界上限 `10.0`）：*  
     `≤ 2.0 MPa` = **實用化 / 達標** · `2.0–10.0 MPa` = **臨界 / 須關注** · `> 10.0 MPa` = **實驗室與產業差距**
   *（N/P 比、鋰箔厚度、注液係數（E/C）、液態增塑劑佔比以及隔膜 / SSE 厚度，均遵循與堆疊壓力相同的「越低越好」 `max` 模式。）*
4. **工作溫度的三個門檻與零下加分：**  
   工作溫度使用三個門檻來區分常溫運行與僅升溫測試：
   * **實用化 / 達標：** 在室溫或更低溫度下測試（預設 `≤ 30 °C`）。
   * **臨界 / 須關注：** 在高於實用化上限、不超過臨界上限的輕微升溫條件下測試（預設 `30–50 °C`），且缺少室溫驗證。
   * **實驗室與產業差距：** 僅在高溫下測試且高於臨界上限（`> 50 °C`），或達到 / 超過「僅高溫」產業差距下限（預設 `≥ 55 °C`），且缺少室溫或低溫驗證。
   * **零下加分：** 證明可在零下工作（`≤ −20 °C`）的論文自動判定為**實用化 / 達標**，即使同時報道了高溫測試。
5. **偏好嚴格的通過 / 不通過評級？**  
   在側邊欄將任一指標的**臨界**門檻設為與其**實用化**門檻相等即可。這會移除該指標的橙色中間區間，任何未達實用化目標的電芯都會被直接評為**實驗室與產業差距**。
6. **0–100 實用化就緒度評分如何加權：**  
   適用於當前技術路線的每個指標，都以四種固定權重等權計入稿件的 0–100 **實用化就緒度評分**：
   * **實用化 / 達標** = `100%`
   * **臨界 / 須關注** = `60%`
   * **全文未報道** = `25%` *（論文遺漏關鍵條件時的透明度扣分——Li-Scout 絕不會猜測缺失的數值）*
   * **實驗室與產業差距** = `0%`

---

## 🎛️ 側邊欄控制項淺白指南

無論你是在探索內置演示，還是審計自己的電池論文與專利匯出檔案，以下說明左側 **Li-Scout 控制中心**側邊欄中每個控制項的作用：

* **語言 / Language（`English` / `简体中文` / `繁體中文（香港）`）：**  
  在 English、简体中文與繁體中文（香港）之間切換整個介面——包括圖表、表格、路線圖預設值以及匯出的 `.docx` / `.xlsx` / `.html` 簡報——且不會重設當前分頁或遺失你的修改。
* **工作區模式：**
  * **演示路線 1（QSE）** 與 **演示路線 2（SSB）：** 在全部 4 個分頁中預載經核驗的真實文獻、已審計 PDF、Lens.org 專利匯出與 USPTO 權利要求 1 樣本，可立即 100% 離線探索。
  * **自訂即時探索模式：** 清空演示數據，為你提供乾淨的工作區，用於自己的 OpenAlex 檢索、上載的 PDF 與自訂專利 CSV/JSON 檔案（含一鍵**重設自訂工作區**按鈕）。
* **當前技術路線（*QSE / LMB*、*全固態 SSB* 或 *常規液態鋰離子電池*）：**  
  控制分頁 2 中適用哪些實用化電芯規則，以及分頁 4 中提出哪些工程關卡。例如，選擇 **SSB** 會啟用**堆疊壓力**檢查並隱藏液態 **注液係數（E/C）** 規則；選擇**常規液態鋰離子電池**則會隱藏鋰金屬箔與堆疊壓力指標。
* **`API 密鑰（可選）` 浮層：**  
  可按需貼上免費的 **Google Gemini API 密鑰**（用於分頁 1–3 的 AI 提取，可選預設 `gemini-3.5-flash-lite`、`gemini-3.1-flash-lite`、`gemini-4-hydrogen` 或自訂模型 ID）**及/或**可選的免費 **OpenAlex API 密鑰**（[`https://openalex.org/rest-api`](https://openalex.org/rest-api)，當 OpenAlex 臨時以 HTTP 503 暫停匿名檢索或需要超過 10,000 條結果的更深度游標檢索時建議使用）。兩項密鑰均嚴格保留在臨時瀏覽器工作階段記憶體中，絕不記錄日誌、快取或儲存到磁碟。未提供 Gemini 密鑰時，Li-Scout 會顯示**離線規則模式**並繼續以確定性方式運行；未提供 OpenAlex 密鑰時，分頁 1 使用頁碼分頁檢索（最多 10,000 條結果），並在 OpenAlex 暫時不可用時自動備援切換至 **Semantic Scholar** 與 **Europe PMC**。
* **實用化電芯基準門檻（可展開）：**  
  可為當前技術路線調整實用化與臨界門檻（例如把 EV 面容量提高到 `≥ 4.0 mAh/cm²`，或把堆疊壓力收緊到 `≤ 1.0 MPa`）。這些門檻**只用於評級分頁 2 中已上載的 PDF**（並匯入分頁 4 評分）——絕不在分頁 1 中過濾或隱藏論文。所有已載入的分頁 2 審計結果會立即重新評分，並內置順序校驗、每個輸入框的懸停提示（`?`）以及一鍵**還原文獻預設值**按鈕（完整說明見上文 [實用化與臨界門檻如何運作](#how-practical-vs-borderline-thresholds-work)）。
* **工作區摘要：**  
  側邊欄底部的即時計數器，顯示分頁 1–4 當前生效的**已載入論文**、**已入圍**、**已審計 PDF** 與**專利同族**數量。

---

## 💻 在自己的電腦上運行應用

### 第 1 步：安裝 Python
請確保已從 [python.org](https://www.python.org/downloads/) 安裝 **Python 3.11 或 3.12+**。*（在 Windows 上安裝時請勾選 **"Add Python to PATH"**。）*

### 第 2 步：下載本儲存庫
點擊 GitHub 上綠色的 **"Code"** 按鈕並選擇 **"Download ZIP"**，或使用 Git 複製本儲存庫：
```bash
git clone https://github.com/MarkJYCui/li-ion-tech-scout.git
cd li-ion-tech-scout
```

### 第 3 步：建立獨立虛擬環境並啟動

#### 方案 1：使用 `uv`（推薦——更快）
```bash
uv venv --python 3.12 .venv

# Windows PowerShell:
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
.venv\Scripts\streamlit.exe run app.py

# macOS / Linux:
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/streamlit run app.py
```

#### 方案 2：標準 Python `venv`
```bash
python -m venv .venv

# Windows PowerShell:
.venv\Scripts\pip.exe install -r requirements.txt
.venv\Scripts\streamlit.exe run app.py

# macOS / Linux:
.venv/bin/pip install -r requirements.txt
.venv/bin/streamlit run app.py
```
應用會自動在瀏覽器中開啟，網址為 `http://localhost:8501`。

<a id="gemini-api-key"></a>

### 🔑 不到 1 分鐘取得免費的 Google Gemini API 密鑰（建議用於即時論文與 PDF）
> [!IMPORTANT]
> **哪些功能可 100% 離線運行，以及免費 API 密鑰在何處有幫助：**  
> 兩套內置 QSE 與 SSB 演示路線、OpenAlex 文獻檢索與全球實驗室雷達圖表、`pdfplumber` PDF 解析、按參數反算的 N/P 比與 E/C 實用化計算、`RapidFuzz` 專利同族與關聯分析、產業場景匹配，以及全部 `.docx` / `.xlsx` / `.html` 簡報匯出，均可在零 API 密鑰下**100% 離線**運行（分頁 1–3 還內置了確定性的離線規則提取器）。  
> 不過，**進行即時自訂摘要篩選、任意全文 PDF 審計與獨立權利要求 1 拆解時，強烈建議取得免費的 Google Gemini API 密鑰**。基礎離線關鍵詞匹配在面對多樣的出版商表格與法律權利要求措辭時準確性較低。

任何人都能在 **1 分鐘以內**取得免費的 Gemini API 密鑰（無需信用卡）：
1. **生成免費密鑰：** 前往 **[Google AI Studio（https://aistudio.google.com/apikey）](https://aistudio.google.com/apikey)**，用任意 Google 帳戶登入，然後點擊 **"Create API key"**。
2. **在側邊欄開啟密鑰浮層：** 啟動 Li-Scout，點擊左側邊欄的 **`API 密鑰（可選）`**。
3. **貼上並儲存：** 貼上 Gemini 密鑰，保持預設選中的 **`gemini-3.5-flash-lite`** 模型（或切換到 `gemini-3.1-flash-lite`、`gemini-4-hydrogen` 或自訂模型 ID），然後點擊**儲存密鑰**。由於分頁 1 每次 AI 請求會批量處理 **10 篇論文**，並具備自動請求限速、自動批次重試以及達到每日上限時自動暫停並儲存進度，單個免費額度密鑰（**500 請求/天**）即可分析 **`每次請求 10 篇論文 × 每天 500 次請求 = 每天最多免費處理 5,000 篇論文`**！
4. **可選的 OpenAlex API 密鑰（同一浮層）：** 分頁 1 無需 OpenAlex 密鑰即可正常檢索（使用頁碼分頁最多檢索 10,000 條結果，並在 OpenAlex 暫時不可用時自動備援切換至 **Semantic Scholar** 與 **Europe PMC**）。若 OpenAlex 臨時以 HTTP 503 暫停匿名檢索，或你需要更深度的游標分頁檢索，亦可在同一 **`API 密鑰（可選）`** 選單中貼上從 **[OpenAlex（`https://openalex.org/rest-api`）](https://openalex.org/rest-api)** 取得的免費 OpenAlex API 密鑰。兩項密鑰均嚴格保留在臨時瀏覽器工作階段記憶體中，絕不記錄日誌、快取或儲存到磁碟。

*（本地安裝可選：將 `.env.example` 複製為 `.env`，設定 `GEMINI_API_KEY`——以及可選的 `OPENALEX_API_KEY`——即可在啟動時自動載入密鑰。）*

---

## 🧪 運行自動化測試

請始終透過項目本地虛擬環境執行測試套件：

```bash
# Windows PowerShell:
.venv\Scripts\pytest.exe -q

# macOS / Linux:
.venv/bin/pytest -q
```

自動化測試套件覆蓋 Pydantic v2 數據契約、OpenAlex/Semantic Scholar/Europe PMC 檢索容錯、限速的摘要篩選批次與 JSON 進度儲存、`pdfplumber` 雙欄 / 表格 PDF 提取、按參數反算的 N/P 比與 E/C 實用化審計、`RapidFuzz` 簡單同族去重、PI 到專利的關聯匹配與權利要求 1 分析、4 場景匹配與三階段 Go/No-Go 關卡生成、純 Python 的 `.docx`/`.xlsx`/`.html` 匯出往返（經 `openpyxl` 核驗）、Unicode 化學排版、完整的 English / 简体中文 / 繁體中文（香港）翻譯鍵一致性，以及無頭 Streamlit `AppTest` 端到端 UI 冒煙測試。

---

## 📁 儲存庫結構

```text
li-ion-tech-scout/
├── app.py                        # Streamlit 外殼（側邊欄、三語切換、QSE/SSB 演示、4 分頁路由）
├── models.py                     # 覆蓋分頁 1–4 的 Pydantic v2 數據契約
├── localization.py               # 完整的 English / 简体中文 / 繁體中文（香港）UI 字串目錄（100% 鍵一致）
├── chem_format.py                # 展示層 Unicode 化學與電化學格式化器
├── export_engine.py              # 純 Python OpenXML .docx / .xlsx 與離線互動式 .html 匯出器
├── .streamlit/
│   └── config.toml               # 原生雙淺色/深色主題設定
├── scouting/
│   ├── search.py                 # OpenAlex 頁碼/游標分頁檢索 + Semantic Scholar 與 Europe PMC 檢索/摘要備援
│   ├── domain_config.py          # 摘要篩選與全文數據結構、IPC/CPC 預設及有引證的 QSE/SSB/鋰離子基準
│   ├── extractor.py              # 限速摘要篩選批次 + 逐字溯源的全文 PDF 提取
│   ├── pdf_reader.py             # pdfplumber（MIT）雙欄/表格解析器 + pypdf 備援 + 參考文獻剝離
│   └── reality_audit.py          # 確定性實用化電芯審計器 + 按參數反算的 N/P 比與 E/C 計算
├── patents/
│   ├── parser.py                 # Lens.org 與 Google Patents CSV/JSON 規範化器及 IPC/CPC 預設過濾
│   └── analyzer.py               # 簡單同族去重、RapidFuzz 專利權人/PI 匹配、技術空白區與權利要求 1
├── validation/
│   └── scenario_planner.py       # 4 場景匹配器與可編輯的三階段鈕扣到軟包 Go/No-Go 路線圖
├── ui/
│   ├── styles.py                 # 最小化作用域下拉選單樣式
│   ├── widgets.py                # 共享的安全 Markdown、語言與 UI 控制項輔助函數
│   ├── tab_literature.py         # 分頁 1：檢索、摘要篩選、全球實驗室/PI 雷達與入圍清單
│   ├── tab_reality_audit.py      # 分頁 2：獨立 PDF 實用化條件審計、評分卡與對比匯出
│   ├── tab_patents.py            # 分頁 3：專利全景、ECharts 技術空白區熱力圖、關聯與權利要求 1
│   └── tab_brief.py              # 分頁 4：場景匹配器、可編輯 Go/No-Go 路線圖與簡報匯出
├── samples/
│   ├── demo_loader.py            # QSE 與 SSB 數據包的離線演示載入器
│   ├── demo_qse/                 # 經核驗的真實 QSE 論文、已審計 PDF、Lens CSV 與 USPTO 權利要求 1
│   ├── demo_ssb/                 # 經核驗的真實 SSB 論文、已審計 PDF、Lens CSV 與 USPTO 權利要求 1
│   └── *.docx / *.html           # 預生成的 QSE 與 SSB 前沿技術評估簡報樣本
├── tests/                        # 797 項單元、真實後端、UI AppTest 與端到端冒煙測試
├── third_party_licenses/         # PaperQA2、LeMat-Synth、pdfplumber 與 RapidFuzz 許可證
├── README.md                     # 英文項目說明文件
├── README.zh-CN.md               # 简体中文項目說明文件
├── README.zh-HK.md               # 繁體中文（香港）項目說明文件
├── LICENSE                       # MIT 許可證
├── requirements.txt
├── pytest.ini
└── .env.example
```

---

## 🙏 致謝與開源署名

當實用化實驗標準與開源工具被公開共享時，電池科學才能走得更快。Li-Scout 旨在彌合高影響力電池論文與真實軟包電芯工程之間的鴻溝，其誕生源於將電池電化學領域知識與開源科學軟件社群的慷慨成果相結合。

本平台尤其依賴以下四個開源項目，並從中汲取方法論靈感，它們全部與 MIT / BSD / Apache-2.0 100% 兼容（避免引入 AGPL 的 PDF 依賴）。其許可證文本儲存在 [`third_party_licenses/`](third_party_licenses/) 中：

* **[pdfplumber](https://github.com/jsvine/pdfplumber)** *（MIT 許可證）* — 主要的雙欄與表格感知 PDF 提取（`scouting/pdf_reader.py`；許可證見 [`third_party_licenses/pdfplumber-LICENSE.txt`](third_party_licenses/pdfplumber-LICENSE.txt)）。
* **[RapidFuzz](https://github.com/rapidfuzz/RapidFuzz)** *（MIT 許可證）* — 高精度模糊專利權人聚類與 PI 到專利的關聯匹配（`patents/analyzer.py`；許可證見 [`third_party_licenses/rapidfuzz-LICENSE.txt`](third_party_licenses/rapidfuzz-LICENSE.txt)）。
* **[PaperQA2](https://github.com/Future-House/paper-qa)** *（FutureHouse，Apache 2.0 許可證）* — 為學術 PDF 的 Unicode 規範化、斷詞連字符還原、逐字引文溯源與尾部參考文獻剝離提供靈感（`scouting/pdf_reader.py` 與 `scouting/extractor.py`；許可證見 [`third_party_licenses/PaperQA2-LICENSE.txt`](third_party_licenses/PaperQA2-LICENSE.txt)）。
* **[LeMat-Synth](https://github.com/LeMaterial/lematerial-llm-synthesis)** *（LeMaterial 團隊，Apache 2.0 許可證）* — 為結構化材料合成與實驗參數提取的數據結構提供靈感（`scouting/domain_config.py` 與 `scouting/extractor.py`；許可證見 [`third_party_licenses/LeMat-Synth-LICENSE.txt`](third_party_licenses/LeMat-Synth-LICENSE.txt)）。

---

## 📄 許可證

本項目基於 **[MIT 許可證](LICENSE)** 發佈。本儲存庫中使用或改編的第三方組件，仍受 [`third_party_licenses/`](third_party_licenses/) 中各自許可證的約束。
