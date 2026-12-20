<p align="center">
  🌐 <a href="README.md">English</a> &nbsp;|&nbsp;
  <strong>简体中文</strong> &nbsp;|&nbsp;
  <a href="README.zh-HK.md">繁體中文（香港）</a>
</p>

# Li-Scout — 锂离子前沿技术探索与可行性平台

[![Open in Streamlit](https://static.streamlit.io/badges/streamlit_badge_black_white.svg)](https://li-ion-tech-scout.streamlit.app/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](https://www.python.org/downloads/)
[![Streamlit](https://img.shields.io/badge/Streamlit-1.57%2B-FF4B4B.svg)](https://streamlit.io/)
[![Trilingual](https://img.shields.io/badge/Language-English%20%7C%20%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87%20%7C%20%E7%B9%81%E9%AB%94%E4%B8%AD%E6%96%87%EF%BC%88%E9%A6%99%E6%B8%AF%EF%BC%89-10B981.svg)](README.md)

一个交互式、三语（**English + 简体中文 + 繁體中文（香港）**）的研究情报与实用化可行性平台，专为**下一代锂离子与锂金属电池**研究人员和研发团队打造——覆盖准固态电解质（QSE）/ 凝胶聚合物电解质、硫化物与卤化物全固态电解质（SSB）、高压正极、硅 / 锂金属负极以及液态电解质。

👉 **[在线体验（免安装、无需 API 密钥）](https://li-ion-tech-scout.streamlit.app/)** — [https://li-ion-tech-scout.streamlit.app/](https://li-ion-tech-scout.streamlit.app/)

---

## 🚀 快速指南：4 个可独立使用的标签页能做什么

使用本平台无需任何编程经验。所有功能都通过一个划分为四个标签页的交互式 Web 界面运行——**每个标签页都可 100% 独立使用**，也可端到端顺畅串联为一份统一的技术探索档案：

* **标签页 1 — 前沿文献与全球实验室雷达（摘要筛选）：**  
  通过 OpenAlex 检索同行评审的电池文献——可按目标期刊与出版年份筛选——随即在**无需 API 密钥**的情况下绘制全球领先高校、末位作者首席研究员（PI）、国家分布与年度发文速度图谱。未配置 OpenAlex 密钥时，标签页 1 采用页码分页检索（最多 10,000 条结果），并在 OpenAlex 暂时不可用时自动回退至 **Semantic Scholar** 与 **Europe PMC** 进行文献检索与摘要回填。随后运行可调速、可暂停的**摘要筛选与关键洞见提取**，进度以 JSON 文件保存，从而把最有前景的候选文献列入入围清单以供深入阅读——并可随时使用**加载更多并追加**按批次增量扩展同一检索，同时完整保留原有文献、AI 评分与入围清单。  
  > 💡 **免费的 `API 密钥（可选）` 浮层（Gemini 与 OpenAlex）：** 两套内置 QSE 与 SSB 演示路线、无密钥文献检索、全球实验室雷达图表、`pdfplumber` PDF 解析、按参数反算的 N/P 比与 E/C 计算、专利同族与关联分析、场景匹配以及全部报告导出，均可在**零 API 密钥**下运行（演示路线支持 **100% 离线**）。在左侧边栏的 **`API 密钥（可选）`** 菜单中，你可以按需添加免费的 **Google Gemini API 密钥**（[在 Google AI Studio 不到 1 分钟即可获取](https://aistudio.google.com/apikey)）以启用标签页 1–3 的高精度 AI 提取——**每天可免费处理多达 5,000 篇论文**（`每次请求 10 篇论文 × 每天 500 次请求`；见下方 [1 分钟配置指南](#gemini-api-key)）——**及/或**可选的免费 **OpenAlex API 密钥**（[`https://openalex.org/rest-api`](https://openalex.org/rest-api)，当 OpenAlex 临时以 HTTP 503 暂停匿名检索或需要超过 10,000 条结果的更深度游标检索时推荐使用）。两项密钥均严格保留在临时浏览器会话内存中，绝不记录日志、缓存或保存到磁盘。
* **标签页 2 — 全文实用化条件审计（全文 PDF 筛选）：**  
  直接拖放 1 至 N 篇电池全文 PDF（采用双栏与表格感知解析，并自动剥离参考文献部分），提取有**精确逐字引文与页码**支撑的电芯测试条件。Li-Scout 会依据原始尺寸确定性地反算隐含的 **N/P 比**与**注液系数（E/C）**，并按文献引证、可实时编辑的实用化阈值审计每篇稿件——清晰区分**实用化 / 达标**、**临界 / 需关注**、**全文未报道**与**实验室与产业差距**。
* **标签页 3 — 专利全景及论文与专利关联情报：**  
  上传来自 **Lens.org** 或 **Google Patents** 的 CSV 或 JSON 专利导出文件，按目标锂离子 IPC/CPC 预设（`H01M 10/052`–`0569`）筛选，将全球申请去重为按同族规模排序的唯一**简单同族**，自动对专利权人进行聚类与分类，探索交互式**专利权人 × CPC 技术空白区热力图**，把标签页 1 的学术首席研究员（PI）与机构同专利发明人 / 申请人交叉匹配，并审阅独立**权利要求 1** 的保护边界与规避设计风险（可粘贴权利要求 1 文本或上传专利 PDF）。
* **标签页 4 — 可行性矩阵、场景匹配与前沿技术评估简报导出：**  
  在四种产业部署场景（*高比能 EV / eVTOL*、*极寒低温*、*高安全半固态*、*长寿命 ESS*）下为候选技术评分，直接依据标签页 2 与标签页 3 标记的差距，自动填充可编辑的 **三阶段 扣式电池 → 单层软包电芯 → 多层软包电芯 / JDP Go/No-Go 验证路线图**，运行实时 What-If 目标电芯仿真，并一键导出**可直接打印的 Word（`.docx`）前沿技术评估简报**、**6 个工作表的 Excel（`.xlsx`）可行性工作簿**以及**离线交互式 `.html` 报告**。

*（说明：可随时在左侧边栏切换 **English**、**简体中文** 与 **繁體中文（香港）**——当前活动标签页、已入围论文、已审计 PDF 与路线图修改都会完整保留。）*

---

## 🔬 端到端技术探索流程（独立使用或统一串联）

评估一项来自 *Nature*、*Joule* 或 *Advanced Materials* 的亮眼电池突破能否真正经受实用化软包电芯测试——以及其知识产权空间是否已被密集占据——通常需要数周的人工工作，且分散在 PDF 文件夹、电子表格与专利数据库之间。

Li-Scout 将这四个阶段连接为一条透明的单一工作流，同时允许你直接从任意标签页进入：

```mermaid
flowchart TD
    T1["<b>标签页 1：前沿文献与实验室雷达</b><br/>OpenAlex 批量检索 · 全球实验室/PI 雷达<br/>（无需 API 密钥） · 摘要筛选"]
    T2["<b>标签页 2：全文实用化条件审计</b><br/>拖放 PDF · 逐字引文<br/>按参数反算的 N/P 比与 E/C 评分卡"]
    T3["<b>标签页 3：专利全景与论文-专利关联</b><br/>简单同族去重 · 专利权人 × CPC<br/>技术空白区 · 权利要求 1 审阅"]
    T4["<b>标签页 4：可行性矩阵与评估简报</b><br/>4 场景匹配器 · 可编辑三阶段 Go/No-Go 路线图<br/>.docx / .xlsx / .html 导出"]

    T1 -.->|"下载 PDF 后上传<br/>自动关联入围"| T2
    T1 -.->|"入围 PI<br/>与研究机构"| T3
    T1 -.->|"入围文献<br/>清单"| T4
    T2 --> T4
    T3 --> T4
```

### 标签页 1–4 数据流转说明（自动同步 vs. 手动上传）

* **标签页 1 → 标签页 2（手动上传 PDF + 自动关联入围文献）：** 用户自行下载全文 PDF（可通过标签页 1 的开放获取 / DOI 链接或本地文件夹）并拖放到标签页 2 中——Li-Scout 绝不会自动抓取付费墙后的 PDF。标签页 2 会自动显示*“将已上传 PDF 关联至标签页 1 的入围论文”*自动匹配器，确保上传的 PDF 与标签页 1 元数据保持关联。
* **标签页 1 → 标签页 3（会话内自动同步）：** 上传 Lens.org 或 Google Patents 专利导出文件后，标签页 1 的首席研究员（PI）与机构会自动同步至标签页 3 的“论文–专利关联”匹配器（可选择匹配全部已抓取论文或仅匹配入围论文）。
* **标签页 1 → 标签页 4（会话内自动同步）：** 标签页 1 的入围论文会自动流入标签页 4（由标签页 1 纳入复选框控制），并填充导出的 `.docx`、`.xlsx` 与 `.html` 简报的第 2 部分。
* **标签页 2 与标签页 3 → 标签页 4（会话内自动同步）：** 标签页 2 已审计的 PDF（包括标记的实验室与产业差距及未报道指标）以及标签页 3 去重后的专利同族、论文–专利关联与权利要求 1 审阅结果，会自动流入标签页 4，驱动 4 场景适配度评分、自动填充可编辑的三阶段 Go/No-Go 验证路线图并生成导出简报。
* **侧边栏 → 全部 4 个标签页（实时自动同步）：** 语言、当前技术路线、实用化电芯基准阈值与会话 API 密钥会在全部 4 个标签页间自动同步，不会清空你的入围论文、已审计 PDF 或手动修改的路线图。

---

## 🧪 零 API 密钥离线演示路线（100% 真实核验数据）

Li-Scout 启动后即可凭**零 API 密钥**与**零网络请求**开始探索，内置两条离线路线，全部由真实已发表论文、经 `pdfplumber` 审计的真实稿件、真实的 100 行 Lens.org 专利导出以及真实公开的 USPTO 独立权利要求 1 文本组装而成：

| 演示路线 | 技术范围 | 主要 IPC / CPC | 内置真实数据内容 |
|---|---|---|---|
| **演示路线 1（主路线）：QSE** | 面向高安全与宽温域锂电池的准固态 / 原位凝胶聚合物电解质 | `H01M 10/0565` | 14 篇 OpenAlex 论文、4 篇经 `pdfplumber` 审计的 *Nature Communications* PDF、100 条 Lens.org 记录（59 个简单同族）、15 组真实论文–专利关联、2 项 USPTO 权利要求 1 |
| **演示路线 2（前沿）：SSB** | 硫化物与卤化物全固态电解质——低压界面工程 | `H01M 10/0562` | 15 篇 OpenAlex 论文、4 篇经 `pdfplumber` 审计的 *Nature* / *Nat. Nanotechnol.* / *Nat. Mater.* PDF、100 条 Lens.org 记录（69 个简单同族）、15 组真实论文–专利关联、2 项 USPTO 权利要求 1 |

两条演示路线均附带预生成的前沿技术评估简报样例（完整 4 标签页档案在 Letter 纵向纸张上约 7 页，含全部 8 张结构化表格、PDF 逐字证据、专利关联、权利要求 1 审阅与三阶段验证关卡；精简的独立简报约 2–4 页），可直接查看：
* [`samples/demo_qse_executive_scouting_brief.docx`](samples/demo_qse_executive_scouting_brief.docx) · [`samples/demo_qse_executive_scouting_brief.html`](samples/demo_qse_executive_scouting_brief.html)
* [`samples/demo_ssb_executive_scouting_brief.docx`](samples/demo_ssb_executive_scouting_brief.docx) · [`samples/demo_ssb_executive_scouting_brief.html`](samples/demo_ssb_executive_scouting_brief.html)

---

## 💡 为什么使用本应用？（如何节省时间，以及为何结果可信）

### 如何为你节省时间
* **从数百篇摘要到顶尖实验室，只需几分钟：** 无需手动翻阅无尽的期刊目录，也无需把元数据复制进电子表格，即可绘制领先高校、资深首席研究员（PI）、地域态势与高信号候选图谱。
* **在开始实验室验证前识破扣式电池假象：** 快速核查一条亮眼的循环曲线是否是在低正极面容量（`< 2 mAh/cm²`）、厚锂箔（`> 100 µm`）、过量电解液（`E/C > 5 g/Ah`）或高堆叠压力（`> 10 MPa`）下测得的——还是这些参数根本没有报道。
* **省去手动专利去重与报告排版：** 将 CN/US/EP/JP/WO 多辖区重复申请合并为唯一的简单同族，自动呈现学术界到产业界的知识产权关联，并导出排版好的 Word、Excel 与 HTML 档案，可直接用于研发评审。

### 为何结果可信（科学性与分析可靠性）
电池研究人员与技术审阅者理应期待透明的电化学计算与可核验的引文，而非黑箱式 AI 摘要：

1. **确定性的按参数反算电化学计算——零 AI 猜测：**  
   当论文只报道原始组件尺寸而未直接给出 N/P 比或注液系数（E/C）时，Li-Scout 以纯 Python 计算隐含值（标记为 `按参数反算`），并给出明确的公式与假设：
   * **隐含 N/P 比：** $\text{N/P} = (t_{\text{Li}} \times 0.206\ \text{mAh/cm}^2) / Q_{\text{areal}}$（其中 $t_{\text{Li}}$ 为锂箔厚度，单位 $\mu\text{m}$）
   * **隐含注液系数（E/C）：** $\text{E/C} = V_{\mu\text{L}} / (\pi (d/20)^2 \times Q_{\text{areal}})$，单位 $\mu\text{L/mAh}$（软包 / 圆柱电芯也可直接由电芯容量换算），再按电解液密度换算为 $\text{g/Ah}$（碳酸酯体系默认 `1.2 g/mL`，氟化体系默认 `1.4 g/mL`）
2. **PDF 逐字溯源与参数缺失透明（受 PaperQA2 与 LeMat-Synth 启发）：**  
   每个提取的实验参数都必须回链到源 PDF 中**精确的逐字引文**与页码（在界面与所有导出件中逐字节保留）。关键在于，缺失参数会被单独归入琥珀色**全文未报道**标记，而不是被猜测，也不会与**实验室与产业差距**混为一谈。
3. **知识产权分析师级严谨——简单同族去重与冲突防护匹配：**  
   多国专利申请按**简单同族**合并（并报告同族规模作为商业投入的指标），专利权人使用 `RapidFuzz` 并配合学术冲突防护进行聚类，确保不同高校绝不会被合并；论文与专利的首席研究员（PI）匹配则强制进行严格的姓氏与名字首字母核验，以防误报。
4. **全部 4 个标签页统一采用主题原生 ECharts 图表：**  
   标签页 1–4 中的每一张交互式图表——包括全球实验室 / PI 雷达、实用化条件审计状态分布、专利同族时间线、专利权人 × CPC 技术空白区热力图以及产业场景适配度排名——均通过主题原生 **Apache ECharts**（`st.echarts_chart`）渲染，自动适配浅色 / 深色对比，且无旧版 Plotly 的额外负担。
5. **出版级化学排版（`chem_format.py`）：**  
   共享的展示层格式化器在标签页 1–4 以及 `.docx` / `.xlsx` / `.html` 导出中一致地渲染 Unicode 化学式、离子与单位（例如 `LiFePO₄`、`Li(Ni₀.₆Co₀.₂Mn₀.₂)O₂`、`Li₆PS₅Cl`、`LiPF₆`、`Li⁺`、`mAh/cm²`、`mA cm⁻²`、`8.2 × 10⁻⁴ S cm⁻¹`），同时**严格保护**商业缩写（`NCM622`、`NCM811`、`CR2032`、`18650`、`Battery500`）、IPC/CPC 代码（`H01M 10/0565`）、专利公开号、URL/DOI、AI 模型 ID、数值区间（`10–20 mS/cm`）以及**逐字节保留的 PDF 证据原文引文**。
6. **经 797 项自动化质量检查验证：**  
   每一项确定性计算、解析器防护、专利匹配器、导出序列化器、三语字符串键与 Streamlit UI 流程，均由自动化 `pytest` 套件（`tests/`）验证，并实际调用真实的 `pdfplumber`、`RapidFuzz` 与 `openpyxl` 后端。

### 标签页 1 的增量检索、追加与续筛流程
无需一开始就拉取数千篇文献。标签页 1 支持无损的增量探索流程，让你先检视一个小批次，确认方向有价值后再继续扩展同一检索：

1. **获取首批文献：** 输入研究主题、可选的期刊/年份筛选条件以及起始的**最大获取文献数**（例如 `200 篇文献`），然后点击**获取文献并构建实验室雷达**。
2. **先筛选并入围：** 运行**步骤 2（摘要筛选与关键洞察提取）**为首批文献评分，并将高潜力候选论文列入入围清单。
3. **无损追加扩展：** 在**最大获取文献数**中选择下一批增量规模（例如 `500 篇文献`），再点击**加载更多并追加**（如 `加载更多并追加（+500）`）。Li-Scout 会拉取下一批匹配文献并自动去重，完整保留原有文献、AI 评分与入围清单，同时自动刷新**全球实验室雷达**。
4. **仅筛选新增文献：** 在步骤 2 中点击**开始 / 继续摘要筛选**——已筛选的论文会自动跳过，仅处理新追加的摘要。

* **检索条件一致性保护：** 更改**关键词 / 研究主题**、**期刊筛选**、**年份范围**、**OpenAlex 排序方式**或**“仅获取有摘要的文献”**后，**加载更多并追加**会自动禁用，以防混入不兼容的检索结果。恢复这些筛选条件即可继续追加，或点击**获取文献并构建实验室雷达**开始全新检索。*（调整**最大获取文献数**或摘要回补选项仍与追加兼容。）*
* **无密钥分页、OpenAlex API 密钥与应急备用说明：** 未配置 OpenAlex 密钥时，页码分页可顺畅续拉至 OpenAlex 的 **10,000 条结果上限**；在左侧边栏的 **`API 密钥（可选）`** 菜单中添加免费的 **OpenAlex API 密钥**（并启动新检索）即可解锁超过 10,000 条结果的更深度游标分页检索。若 OpenAlex 暂时不可用、结果来自 **Semantic Scholar** 或 **Europe PMC** 应急备用引擎，这些备用结果上限为 **100 篇**，且不支持继续分页追加。
* **保存进度（`.json`）：** 点击**保存进度（`.json`）**并在稍后通过**继续已保存进度**重新载入时，不仅会跨浏览器会话保留已加载文献、筛选结果与入围清单，还会一并保存当前检索的分页位置——便于下次无缝续筛并继续使用**加载更多并追加**。*（早先不含分页状态的已保存进度文件仍可正常加载用于查看与步骤 2 筛选。）*

### 标签页 1 的相关性评分如何运作（0–10 分制）
在 **第 2 步（摘要筛选与关键洞见提取）** 中，每篇被筛选的论文都会获得一个 **0–10 的相关性评分**，帮助你排序并把候选文献列入入围清单，供标签页 2 深入阅读：
* **绿色（`≥ 8.5`）：** 强匹配——与你的电池主题及实用化电芯信号直接吻合。
* **蓝色（`6.5–8.4`）：** 相关——有可借鉴的关联化学体系或方法，值得略读。
* **橙色（`< 6.5`）：** 匹配度较低——边缘相关、综述性质，或摘要中缺失关键细节。

**Gemini AI 与离线关键词评分：** 保存免费 Gemini API 密钥后，Gemini 会阅读每篇摘要，并同时评估主题契合度与电池实用化相关性。未配置密钥时，离线模式以粗略的关键词匹配估算评分，面对各式各样的摘要时准确性低得多。

### 标签页 1 中缺失或被截短的摘要
开放文献数据库（OpenAlex、Semantic Scholar 与 Europe PMC）并不总能从付费墙后的出版商处获得完整摘要。例如，部分期刊——尤其是 **Royal Society of Chemistry（RSC）** 旗下的 *Energy & Environmental Science*、*Journal of Materials Chemistry A*、*Chemical Communications* 与 *Chemical Science*——往往完全不收录摘要，或只收录一段简短的摘要片段而非完整摘要。

为保持筛选过程清晰透明，标签页 1 会自动标记受影响的论文：
* **汇总警告横幅：** 只要已加载的论文中存在缺失或被截短的摘要，标签页 1 就会在论文列表上方显示一条紧凑的警告横幅并给出数量。
* **`No abstract`（摘要缺失）：** 跳过自动筛选——卡片显示“无可用摘要——已跳过自动筛选”并附警告说明，表格的**评分**列显示 **`No abstract`** 而非 *Pending*（待评分）。
* **`Partial abstract`（摘要可能被截短）：** 卡片显示琥珀色 **`Partial abstract`** 徽标，展开**查看摘要**后会在面板顶部显示警告横幅。

如需阅读任一被标记论文的完整摘要，可打开其**出版商 / DOI** 链接，直接在出版商网站上查看文章（或在第 1 步勾选“**仅抓取有摘要的论文**”，让抓取结果聚焦于有索引摘要的论文）。

### 有文献引证的实用化电芯条件审计基准（标签页 2）
标签页 2 **仅评估适用于当前技术路线的指标**（*QSE / LMB*、*全固态 SSB* 或 *常规液态锂离子电池*），并允许你在侧边栏实时自定义阈值：

| 指标 | 适用技术路线 | 实用化 / 达标 | 临界 / 需关注 | 实验室与产业差距 | 主要引证基准 |
|---|---|---|---|---|---|
| **正极面容量** | 全部 | `≥ 3.0 mAh/cm²` *（EV ≥ 4.0）* | `2.0–3.0 mAh/cm²` | `< 2.0 mAh/cm²` | Battery500；Liu 等（*Nat. Energy* 2019）；Randau 等（*Nat. Energy* 2020） |
| **N/P 比 / 锂箔厚度** | LMB / QSE / SSB | `N/P ≤ 2.5` *（或 Li ≤ 50 µm / 无负极）* | `N/P 2.5–5.0` *（或 50–100 µm）* | `N/P > 5.0` *（或 Li > 100 µm）* | Battery500；Liu 等（*Nat. Energy* 2019） |
| **注液系数（E/C，液态）** | 液态 / 混合 QSE | `≤ 3.0 g/Ah` | `3.0–5.0 g/Ah` | `> 5.0 g/Ah` | Battery500；Liu 等（*Nat. Energy* 2019） |
| **液态增塑剂含量** | QSE / 凝胶聚合物 | `≤ 20 wt%` | `20–40 wt%` | `> 40 wt%` | 工业半固态 / 凝胶聚合物电解质基准 |
| **堆叠压力** | 全固态（SSB） | `≤ 2.0 MPa` | `2.0–10.0 MPa` | `> 10.0 MPa` | Janek & Zeier（*Nat. Energy* 2023）；Randau 等（*Nat. Energy* 2020） |
| **电解质 / 隔膜厚度** | SSB 与 QSE | `≤ 50 µm` *（目标 ≤ 30 µm）* | `50–100 µm` | `> 100 µm` | Randau 等（*Nat. Energy* 2020） |
| **工作温度** | SSB 与聚合物 QSE | `20–30 °C` *（或 ≤ −20 °C 低温演示）* | `35–50 °C` | `≥ 55 °C` *（仅高温）* | 标准室温 EV / ESS 工况 |
| **电芯形态** | 全部 | 多层 / 安时级软包 | 单层小软包 | 仅扣式电池 / 对称电池 | 商业化放大就绪度 |

<a id="how-practical-vs-borderline-thresholds-work"></a>

#### 实用化与临界阈值如何运作

1. **这是一把评级标尺，而非检索过滤器：**  
   这些阈值只对**标签页 2** 中已上传的全文 PDF 做颜色评级（并汇入**标签页 4** 的就绪度与场景评分）。它们**绝不会**在标签页 1 的文献检索或标签页 2 的 PDF 上传中排除、过滤或隐藏任何论文。
2. **为什么存在“临界”中间区：**  
   为保持透明，**临界 / 需关注**并非宣称电芯已可量产的官方行业标准——只有**实用化 / 达标**阈值来自有文献引证的商业化基准（Battery500、Liu 等 *Nat. Energy* 2019、Randau 等 *Nat. Energy* 2020 以及 Janek & Zeier *Nat. Energy* 2023）。由于极少有前沿学术论文一开始就能同时满足所有商业化目标，临界区衡量的是某项研究与实用化规模之间的*距离远近*——把值得纳入验证的、接近实用化的有前景结果（例如 `3 MPa` 堆叠压力、`2.5 mAh/cm²` 正极面容量或单层软包电芯）与典型仅限实验室的假象（如 `50 MPa` 压机、`0.8 mAh/cm²` 超薄正极或过量电解液的扣式电池）区分开来。
3. **`min` 或 `max`（绝不并用）——以及为何 2 个阈值会划分出 3 个区间：**  
   侧边栏中的每个数值指标都只在一个方向上使用两个阈值——要么是 **`min`**（越高越好），要么是 **`max`**（越低越好），绝不并用。这两个阈值将刻度划分为三个清晰区间：
   * **正极面容量** *（越高越好 → 使用两个 `min` 阈值，默认实用化下限 `3.0`、临界下限 `2.0`）：*  
     `< 2.0 mAh/cm²` = **实验室与产业差距** · `2.0–3.0 mAh/cm²` = **临界 / 需关注** · `≥ 3.0 mAh/cm²` = **实用化 / 达标**
   * **堆叠压力** *（越低越好 → 使用两个 `max` 阈值，默认实用化上限 `2.0`、临界上限 `10.0`）：*  
     `≤ 2.0 MPa` = **实用化 / 达标** · `2.0–10.0 MPa` = **临界 / 需关注** · `> 10.0 MPa` = **实验室与产业差距**
   *（N/P 比、锂箔厚度、注液系数（E/C）、液态增塑剂占比以及隔膜 / SSE 厚度，均遵循与堆叠压力相同的“越低越好” `max` 模式。）*
4. **工作温度的三个阈值与零下加分：**  
   工作温度使用三个阈值来区分常温运行与仅升温测试：
   * **实用化 / 达标：** 在室温或更低温度下测试（默认 `≤ 30 °C`）。
   * **临界 / 需关注：** 在高于实用化上限、不超过临界上限的轻微升温条件下测试（默认 `30–50 °C`），且缺少室温验证。
   * **实验室与产业差距：** 仅在高温下测试且高于临界上限（`> 50 °C`），或达到 / 超过“仅高温”产业差距下限（默认 `≥ 55 °C`），且缺少室温或低温验证。
   * **零下加分：** 证明可在零下工作（`≤ −20 °C`）的论文自动判定为**实用化 / 达标**，即使同时报道了高温测试。
5. **偏好严格的通过 / 不通过评级？**  
   在侧边栏将任一指标的**临界**阈值设为与其**实用化**阈值相等即可。这会移除该指标的橙色中间区间，任何未达实用化目标的电芯都会被直接评为**实验室与产业差距**。
6. **0–100 实用化就绪度评分如何加权：**  
   适用于当前技术路线的每个指标，都以四种固定权重等权计入稿件的 0–100 **实用化就绪度评分**：
   * **实用化 / 达标** = `100%`
   * **临界 / 需关注** = `60%`
   * **全文未报道** = `25%` *（论文遗漏关键条件时的透明度扣分——Li-Scout 绝不会猜测缺失的数值）*
   * **实验室与产业差距** = `0%`

---

## 🎛️ 侧边栏控件通俗指南

无论你是在探索内置演示，还是审计自己的电池论文与专利导出文件，以下说明左侧 **Li-Scout 控制中心**侧边栏中每个控件的作用：

* **语言 / Language（`English` / `简体中文` / `繁體中文（香港）`）：**  
  在 English、简体中文与繁體中文（香港）之间切换整个界面——包括图表、表格、路线图默认值以及导出的 `.docx` / `.xlsx` / `.html` 简报——且不会重置当前标签页或丢失你的修改。
* **工作区模式：**
  * **演示路线 1（QSE）** 与 **演示路线 2（SSB）：** 在全部 4 个标签页中预加载经核验的真实文献、已审计 PDF、Lens.org 专利导出与 USPTO 权利要求 1 样例，可立即 100% 离线探索。
  * **自定义实时探索模式：** 清空演示数据，为你提供干净的工作区，用于自己的 OpenAlex 检索、上传的 PDF 与自定义专利 CSV/JSON 文件（含一键**重置自定义工作区**按钮）。
* **当前技术路线（*QSE / LMB*、*全固态 SSB* 或 *常规液态锂离子电池*）：**  
  控制标签页 2 中适用哪些实用化电芯规则，以及标签页 4 中提出哪些工程关卡。例如，选择 **SSB** 会启用**堆叠压力**检查并隐藏液态 **注液系数（E/C）** 规则；选择**常规液态锂离子电池**则会隐藏锂金属箔与堆叠压力指标。
* **`API 密钥（可选）` 浮层：**  
  可按需粘贴免费的 **Google Gemini API 密钥**（用于标签页 1–3 的 AI 提取，可选默认 `gemini-3.5-flash-lite`、`gemini-3.1-flash-lite`、`gemini-4-hydrogen` 或自定义模型 ID）**及/或**可选的免费 **OpenAlex API 密钥**（[`https://openalex.org/rest-api`](https://openalex.org/rest-api)，当 OpenAlex 临时以 HTTP 503 暂停匿名检索或需要超过 10,000 条结果的更深度游标检索时推荐使用）。两项密钥均严格保留在临时浏览器会话内存中，绝不记录日志、缓存或保存到磁盘。未提供 Gemini 密钥时，Li-Scout 会显示**离线规则模式**并继续以确定性方式运行；未提供 OpenAlex 密钥时，标签页 1 使用页码分页检索（最多 10,000 条结果），并在 OpenAlex 暂时不可用时自动回退至 **Semantic Scholar** 与 **Europe PMC**。
* **实用化电芯基准阈值（可展开）：**  
  可为当前技术路线调整实用化与临界阈值（例如把 EV 面容量提高到 `≥ 4.0 mAh/cm²`，或把堆叠压力收紧到 `≤ 1.0 MPa`）。这些阈值**只用于评级标签页 2 中已上传的 PDF**（并汇入标签页 4 评分）——绝不在标签页 1 中过滤或隐藏论文。所有已加载的标签页 2 审计结果会立即重新评分，并内置顺序校验、每个输入框的悬停提示（`?`）以及一键**恢复文献默认值**按钮（完整说明见上文 [实用化与临界阈值如何运作](#how-practical-vs-borderline-thresholds-work)）。
* **工作区汇总：**  
  侧边栏底部的实时计数器，显示标签页 1–4 当前生效的**已加载论文**、**已入围**、**已审计 PDF** 与**专利同族**数量。

---

## 💻 在自己的电脑上运行应用

### 第 1 步：安装 Python
请确保已从 [python.org](https://www.python.org/downloads/) 安装 **Python 3.11 或 3.12+**。*（在 Windows 上安装时请勾选 **"Add Python to PATH"**。）*

### 第 2 步：下载本仓库
点击 GitHub 上绿色的 **"Code"** 按钮并选择 **"Download ZIP"**，或使用 Git 克隆：
```bash
git clone https://github.com/MarkJYCui/li-ion-tech-scout.git
cd li-ion-tech-scout
```

### 第 3 步：创建独立虚拟环境并启动

#### 方案 1：使用 `uv`（推荐——更快）
```bash
uv venv --python 3.12 .venv

# Windows PowerShell:
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
.venv\Scripts\streamlit.exe run app.py

# macOS / Linux:
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/streamlit run app.py
```

#### 方案 2：标准 Python `venv`
```bash
python -m venv .venv

# Windows PowerShell:
.venv\Scripts\pip.exe install -r requirements.txt
.venv\Scripts\streamlit.exe run app.py

# macOS / Linux:
.venv/bin/pip install -r requirements.txt
.venv/bin/streamlit run app.py
```
应用会自动在浏览器中打开，地址为 `http://localhost:8501`。

<a id="gemini-api-key"></a>

### 🔑 不到 1 分钟获取免费的 Google Gemini API 密钥（建议用于实时论文与 PDF）
> [!IMPORTANT]
> **哪些功能可 100% 离线运行，以及免费 API 密钥在何处有帮助：**  
> 两套内置 QSE 与 SSB 演示路线、OpenAlex 文献检索与全球实验室雷达图表、`pdfplumber` PDF 解析、按参数反算的 N/P 比与 E/C 实用化计算、`RapidFuzz` 专利同族与关联分析、产业场景匹配，以及全部 `.docx` / `.xlsx` / `.html` 简报导出，均可在零 API 密钥下**100% 离线**运行（标签页 1–3 还内置了确定性的离线规则提取器）。  
> 不过，**进行实时自定义摘要筛选、任意全文 PDF 审计与独立权利要求 1 拆解时，强烈建议获取免费的 Google Gemini API 密钥**。基础离线关键词匹配在面对多样的出版商表格与法律权利要求措辞时准确性较低。

任何人都能在 **1 分钟以内**获得免费的 Gemini API 密钥（无需信用卡）：
1. **生成免费密钥：** 访问 **[Google AI Studio（https://aistudio.google.com/apikey）](https://aistudio.google.com/apikey)**，用任意 Google 账号登录，然后点击 **"Create API key"**。
2. **在侧边栏打开密钥浮层：** 启动 Li-Scout，点击左侧边栏的 **`API 密钥（可选）`**。
3. **粘贴并保存：** 粘贴 Gemini 密钥，保持默认选中的 **`gemini-3.5-flash-lite`** 模型（或切换到 `gemini-3.1-flash-lite`、`gemini-4-hydrogen` 或自定义模型 ID），然后点击**保存密钥**。由于标签页 1 每次 AI 请求会批量处理 **10 篇论文**，并具备自动请求限速、自动批次重试以及达到每日上限时自动暂停并保存进度，单个免费额度密钥（**500 请求/天**）即可分析 **`每次请求 10 篇论文 × 每天 500 次请求 = 每天最多免费处理 5,000 篇论文`**！
4. **可选的 OpenAlex API 密钥（同一浮层）：** 标签页 1 无需 OpenAlex 密钥即可正常检索（使用页码分页最多检索 10,000 条结果，并在 OpenAlex 暂时不可用时自动回退至 **Semantic Scholar** 与 **Europe PMC**）。若 OpenAlex 临时以 HTTP 503 暂停匿名检索，或你需要更深度的游标分页检索，也可在同一 **`API 密钥（可选）`** 菜单中粘贴从 **[OpenAlex（`https://openalex.org/rest-api`）](https://openalex.org/rest-api)** 获取的免费 OpenAlex API 密钥。两项密钥均严格保留在临时浏览器会话内存中，绝不记录日志、缓存或保存到磁盘。

*（本地安装可选：将 `.env.example` 复制为 `.env`，设置 `GEMINI_API_KEY`——以及可选的 `OPENALEX_API_KEY`——即可在启动时自动加载密钥。）*

---

## 🧪 运行自动化测试

请始终通过项目本地虚拟环境执行测试套件：

```bash
# Windows PowerShell:
.venv\Scripts\pytest.exe -q

# macOS / Linux:
.venv/bin/pytest -q
```

自动化测试套件覆盖 Pydantic v2 数据契约、OpenAlex/Semantic Scholar/Europe PMC 检索容错、限速的摘要筛选批次与 JSON 进度保存、`pdfplumber` 双栏 / 表格 PDF 提取、按参数反算的 N/P 比与 E/C 实用化审计、`RapidFuzz` 简单同族去重、PI 到专利的关联匹配与权利要求 1 分析、4 场景匹配与三阶段 Go/No-Go 关卡生成、纯 Python 的 `.docx`/`.xlsx`/`.html` 导出往返（经 `openpyxl` 核验）、Unicode 化学排版、完整的 English / 简体中文 / 繁體中文（香港）翻译键一致性，以及无头 Streamlit `AppTest` 端到端 UI 冒烟测试。

---

## 📁 仓库结构

```text
li-ion-tech-scout/
├── app.py                        # Streamlit 外壳（侧边栏、三语切换、QSE/SSB 演示、4 标签页路由）
├── models.py                     # 覆盖标签页 1–4 的 Pydantic v2 数据契约
├── localization.py               # 完整的 English / 简体中文 / 繁體中文（香港）UI 字符串目录（100% 键一致）
├── chem_format.py                # 展示层 Unicode 化学与电化学格式化器
├── export_engine.py              # 纯 Python OpenXML .docx / .xlsx 与离线交互式 .html 导出器
├── .streamlit/
│   └── config.toml               # 原生双浅色/深色主题配置
├── scouting/
│   ├── search.py                 # OpenAlex 页码/游标分页检索 + Semantic Scholar 与 Europe PMC 检索/摘要回退
│   ├── domain_config.py          # 摘要筛选与全文数据结构、IPC/CPC 预设及有引证的 QSE/SSB/锂离子基准
│   ├── extractor.py              # 限速摘要筛选批次 + 逐字溯源的全文 PDF 提取
│   ├── pdf_reader.py             # pdfplumber（MIT）双栏/表格解析器 + pypdf 兜底 + 参考文献剥离
│   └── reality_audit.py          # 确定性实用化电芯审计器 + 按参数反算的 N/P 比与 E/C 计算
├── patents/
│   ├── parser.py                 # Lens.org 与 Google Patents CSV/JSON 规范化器及 IPC/CPC 预设过滤
│   └── analyzer.py               # 简单同族去重、RapidFuzz 专利权人/PI 匹配、技术空白区与权利要求 1
├── validation/
│   └── scenario_planner.py       # 4 场景匹配器与可编辑的三阶段扣式到软包 Go/No-Go 路线图
├── ui/
│   ├── styles.py                 # 最小化作用域下拉框样式
│   ├── widgets.py                # 共享的安全 Markdown、语言与 UI 控件辅助函数
│   ├── tab_literature.py         # 标签页 1：检索、摘要筛选、全球实验室/PI 雷达与入围清单
│   ├── tab_reality_audit.py      # 标签页 2：独立 PDF 实用化条件审计、评分卡与对比导出
│   ├── tab_patents.py            # 标签页 3：专利全景、ECharts 技术空白区热力图、关联与权利要求 1
│   └── tab_brief.py              # 标签页 4：场景匹配器、可编辑 Go/No-Go 路线图与简报导出
├── samples/
│   ├── demo_loader.py            # QSE 与 SSB 数据包的离线演示加载器
│   ├── demo_qse/                 # 经核验的真实 QSE 论文、已审计 PDF、Lens CSV 与 USPTO 权利要求 1
│   ├── demo_ssb/                 # 经核验的真实 SSB 论文、已审计 PDF、Lens CSV 与 USPTO 权利要求 1
│   └── *.docx / *.html           # 预生成的 QSE 与 SSB 前沿技术评估简报样例
├── tests/                        # 797 项单元、真实后端、UI AppTest 与端到端冒烟测试
├── third_party_licenses/         # PaperQA2、LeMat-Synth、pdfplumber 与 RapidFuzz 许可证
├── README.md                     # 英文项目说明文档
├── README.zh-CN.md               # 简体中文项目说明文档
├── README.zh-HK.md               # 繁體中文（香港）项目说明文档
├── LICENSE                       # MIT 许可证
├── requirements.txt
├── pytest.ini
└── .env.example
```

---

## 🙏 致谢与开源署名

当实用化实验标准与开源工具被公开共享时，电池科学才能走得更快。Li-Scout 旨在弥合高影响力电池论文与真实软包电芯工程之间的鸿沟，其诞生源于将电池电化学领域知识与开源科学软件社区的慷慨成果相结合。

本平台尤其依赖以下四个开源项目，并从中汲取方法论灵感，它们全部与 MIT / BSD / Apache-2.0 100% 兼容（避免引入 AGPL 的 PDF 依赖）。其许可证文本保存在 [`third_party_licenses/`](third_party_licenses/) 中：

* **[pdfplumber](https://github.com/jsvine/pdfplumber)** *（MIT 许可证）* — 主要的双栏与表格感知 PDF 提取（`scouting/pdf_reader.py`；许可证见 [`third_party_licenses/pdfplumber-LICENSE.txt`](third_party_licenses/pdfplumber-LICENSE.txt)）。
* **[RapidFuzz](https://github.com/rapidfuzz/RapidFuzz)** *（MIT 许可证）* — 高精度模糊专利权人聚类与 PI 到专利的关联匹配（`patents/analyzer.py`；许可证见 [`third_party_licenses/rapidfuzz-LICENSE.txt`](third_party_licenses/rapidfuzz-LICENSE.txt)）。
* **[PaperQA2](https://github.com/Future-House/paper-qa)** *（FutureHouse，Apache 2.0 许可证）* — 为学术 PDF 的 Unicode 规范化、断词连字符复原、逐字引文溯源与尾部参考文献剥离提供灵感（`scouting/pdf_reader.py` 与 `scouting/extractor.py`；许可证见 [`third_party_licenses/PaperQA2-LICENSE.txt`](third_party_licenses/PaperQA2-LICENSE.txt)）。
* **[LeMat-Synth](https://github.com/LeMaterial/lematerial-llm-synthesis)** *（LeMaterial 团队，Apache 2.0 许可证）* — 为结构化材料合成与实验参数提取的数据结构提供灵感（`scouting/domain_config.py` 与 `scouting/extractor.py`；许可证见 [`third_party_licenses/LeMat-Synth-LICENSE.txt`](third_party_licenses/LeMat-Synth-LICENSE.txt)）。

---

## 📄 许可证

本项目基于 **[MIT 许可证](LICENSE)** 发布。本仓库中使用或改编的第三方组件，仍受 [`third_party_licenses/`](third_party_licenses/) 中各自许可证的约束。
