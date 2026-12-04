# 系所學術表現分析系統

國立中央大學研發處「產製員額小組論文資料」的自動化工具。依人工維護的系所對照表（mapping 表），透過 Elsevier 官方 API 取得中大各系所與對標學校的論文資料，計算師均指標並排名，產出網頁表格、系所簡報與 Excel。

## 目錄

- [功能](#功能)
- [技術棧](#技術棧)
- [安裝與啟動](#安裝與啟動)
- [使用流程](#使用流程)
- [輸入資料格式](#輸入資料格式)
- [指標與計算方式](#指標與計算方式)
- [產出](#產出)
- [AI 總結與圖表分析](#ai-總結與圖表分析)
- [API 限速與額度](#api-限速與額度)
- [專案結構](#專案結構)
- [開發](#開發)

## 功能

- **匯入 mapping 表**：自動檢查缺漏與格式問題，並顯示與上一版的差異
- **教師數**：直接從教育部公開平台下載，或上傳教育部 xlsx；可以逐筆修改，修改時記錄原因
- **計畫經費（選填）**：匯入經分表後，簡報多一頁國科會與產學計畫經費
- **自訂比較範圍**：對標學校比較、院內比較、自訂單位
- **自動抓取資料**：Scopus Search、Abstract Retrieval、SciVal 並行請求，自動限速、重試、快取，可暫停與繼續
- **計算指標**：總篇數、Q1、Top 1%、Top 10%、FWCI、平均被引次數（排除自我引用）、國際合著，以及各項的師均與排名
- **異常標示**：查無資料或數字異常時標為「待人工確認」，不會當成 0
- **逐年趨勢**：用已抓到的逐篇資料依出版年畫趨勢圖，不另外使用 API 額度
- **產出**：網頁表格、每個系所一份簡報（pptx）、每次分析一份 Excel（xlsx）、寄給各系所主管的資料包
- **AI 總結**：由 Claude 依系統內的數字撰寫系所與全院總結，承辦人確認後才放進簡報
- **版本管理**：每次分析都保存，記錄資料取得日期、資料來源與 API 用量，可以比較兩個版本

## 技術棧

| 類別 | 技術 |
|---|---|
| 語言 | Python 3.11 以上 |
| 後端 | [FastAPI](https://fastapi.tiangolo.com/)、[Uvicorn](https://www.uvicorn.org/)、[pydantic-settings](https://docs.pydantic.dev/latest/concepts/pydantic_settings/)（讀取 `.env`） |
| 前端 | [Jinja2](https://jinja.palletsprojects.com/) 伺服器端樣板、[htmx](https://htmx.org/) 2.0、原生 JavaScript 與 CSS（沒有前端建置步驟） |
| 資料庫 | SQLite、[SQLAlchemy](https://www.sqlalchemy.org/) 2、[Alembic](https://alembic.sqlalchemy.org/)（migration 在啟動時自動執行） |
| 外部 API | Elsevier Scopus Search、Abstract Retrieval、Citation Overview、SciVal（以 [httpx](https://www.python-httpx.org/) 非同步呼叫）；教育部大專校院校務資訊公開平台 |
| AI | [Anthropic Claude API](https://docs.anthropic.com/)（`anthropic` SDK，預設模型 `claude-sonnet-5-5`，可在設定頁更換） |
| 檔案產出 | [openpyxl](https://openpyxl.readthedocs.io/)（xlsx）、[python-pptx](https://python-pptx.readthedocs.io/)（簡報，含原生線圖）、[python-docx](https://python-docx.readthedocs.io/)（信件） |
| 測試 | pytest、pytest-asyncio、[respx](https://lundberg.github.io/respx/)（模擬 HTTP）；前端腳本用 Node.js 內建的 `node:test` |
| 打包發布 | [PyInstaller](https://pyinstaller.org/)（onedir）、[Inno Setup 6](https://jrsoftware.org/isinfo.php)（安裝檔）、pystray（系統匣圖示） |

## 安裝與啟動

**系統需求**

- Windows 10 / 11（64 位元）
- **校內網路或學校 VPN**（Elsevier API 只能從校內使用）
- Elsevier API Key；使用 AI 總結另需 Claude API Key
- 從原始碼執行需要 Python 3.11 以上；用安裝檔則不需要

### 承辦人：用安裝檔

1. 執行 `ResearchBenchmarking-Setup-<版本>.exe`，可以自選安裝目錄，不需要系統管理員權限。Windows 若顯示「已保護您的電腦」，按「其他資訊」→「仍要執行」
2. 從開始功能表或桌面捷徑開啟「系所學術表現分析系統」，瀏覽器會自動開啟系統頁面。系統在背景執行，右下角系統匣會出現圖示；要結束時在圖示上按右鍵選「結束」
3. 到「設定」頁填入 Elsevier API Key

資料庫、API Key 和產出檔存放在 `%LOCALAPPDATA%\ResearchBenchmarking`，不在安裝目錄裡。更新版本時直接執行新版安裝檔，資料會保留；解除安裝也不會刪除這些資料。之前用 `start.bat` 執行過的電腦，把專案目錄裡的 `.env` 和 `data` 資料夾搬到上述位置，就能沿用原本的資料。

### 開發者：從原始碼執行

1. 複製設定檔範本並填入 API Key：

   ```
   copy .env.example .env
   ```

   ```ini
   # 可放多組，以逗號分隔；請求平均分給各組 Key 並行送出，某組額度用完時由其他組接手
   ELSEVIER_API_KEY=你的 API Key
   # 使用 AI 總結才需要（也可以之後在「設定」頁填寫）
   ANTHROPIC_API_KEY=
   ```

2. 雙擊 `start.bat`。第一次執行會自動建立 Python 虛擬環境並安裝套件，完成後自動開啟瀏覽器（`http://127.0.0.1:8000`）。

`.env` 和 `data/` 不會進入版本控制，請勿把 API Key 寫進其他檔案。

## 使用流程

給承辦人的完整操作說明見系統上方選單的「說明書」。

1. **匯入 mapping 表**：到「Mapping 管理」上傳最新的 `中大與他校mapping表.xlsx`，確認檢查結果沒有錯誤
2. **匯入教師數**：到「教師數」從教育部下載或上傳檔案；對應不到的系所手動指定，有特殊狀況的數字直接修改
3. **新增分析**：選擇期間（預設為前 5 年）、學院或系所、比較範圍與對標學校，預覽查詢條件後執行
4. **確認結果**：在結果頁查看各指標的表格與排名，逐一處理「待人工確認」的項目，並補充版本備註
5. **下載產出**：下載系所簡報、整份 Excel 與寄給各系所的資料包；所有歷史版本都可以在「版本紀錄」中回看

`docs/測試用表格/` 有 mapping 表與教師數的範例檔，可以拿來試用。

## 輸入資料格式

### Mapping 表

一間學校一個分頁，**中大自己的系所英文名稱放在「中央」分頁**。每個分頁的欄位如下：

| 學院 | 中大系所 | （學校名） | 系所中文名稱 | 系所英文名稱 | 備註 |
|---|---|---|---|---|---|
| 管理學院 | 資訊管理學系 | 管理學院 | 資訊管理學系 | Department of Information Management, National Taiwan University | |
| 管理學院 | 經濟學系 | x | x | x | |

- 第 1～2 欄是中大的學院與系所，系統用這兩欄對應各校分頁
- 「系所英文名稱」就是 Scopus 的查詢條件，需要和 Scopus 上的單位名稱一致
- 同一系所在 Scopus 上有多個名稱（系所改名、不同寫法）時，用**分號（;）**分隔，例如 `Department of Finance, National Central University; Department of Finance and Banking, National Central University`。系統把各名稱以 OR 合成一個查詢，重複的論文只算一次；分號之間沒有名稱時匯入會報錯
- 填 `x` 或留空表示該校沒有對應的系所，不列入對標
- 建立新系所時，建議先在 Scopus 網頁用同樣的英文名稱查詢，確認篇數一致後再使用

### 教師數

到「教師數」頁直接從教育部下載，或從[教育部大專校院校務資訊公開平台](https://udb.moe.edu.tw/udata/DetailReportList/%E6%95%99%E8%81%B7%E9%A1%9E)下載「教 1-1. 專任教師數-以「系(所)」統計」的 xlsx 後上傳，不需要整理。

- 一個檔案包含多個學年度，匯入一次就好，建立分析時再選學年度（預設最新）
- 預設採用「專任教師數-教師總數總計」欄位，可以在設定中更改
- 系統依「學校對照」（例如 台大 → 國立臺灣大學）和系所名稱自動對應，成功後記住教育部的單位代碼，之後的學年度自動沿用
- 對應不到的系所，從該校的單位清單中挑選，可以選多個（人數相加）
- 任何一筆教師數都可以直接修改，修改時需填寫原因，報告註腳會註明來源

### 計畫經費統計表（經分表，選填）

到「計畫經費統計表」上傳計畫管理系統匯出的「計畫基本資料」xlsx（第 1 列為區塊標題、第 2 列為欄位名稱）。匯入後，簡報多出第 I 部分「國科會及產學計畫經費年平均」，論文指標順延為 II、III；Excel 多出「計畫經費」與「計畫經費明細」工作表（明細附經分表列號，方便核對）。

| 欄位 | 計算 |
|---|---|
| 國科會件數、國科會年平均 | 計畫主類為「國科會計畫」的件數與經費總額，加總後 ÷ 年度數 |
| 產學年平均 | 計畫主類為「產學合作計畫」的經費總額，加總後 ÷ 年度數 |
| 加總 | 國科會年平均 + 產學年平均 |
| 師均經費 | 加總 ÷ 單年教師數 |

- 以「計畫主持人主聘單位二級」對應中大系所；技術服務收入、聯合研發中心等其他主類不計入
- 年度使用經分表的「年度」欄（民國年），分析期間 2021–2025 對應 110–114 年度
- 可以分年度上傳多個檔案，同一年度以最後匯入的為準；缺少的年度會在簡報註腳標示，年平均只除以有資料的年度數
- 沒有匯入時，簡報維持原本的內容與編號

## 指標與計算方式

| 指標 | 計算 | 重要性 |
|---|---|---|
| 論文總篇數師均 | 期間總篇數 ÷ 單年教師數 | QS、THE |
| Q1 師均 | CiteScore 前 25% 期刊篇數 ÷ 單年教師數 | 高教深耕 |
| Top 1% 篇數師均 | 被引數達全球前 1% 的篇數 ÷ 單年教師數 | THE、高教深耕 |
| Top 10% 篇數師均 | 被引數達全球前 10% 的篇數 ÷ 單年教師數 | THE |
| FWCI | 逐篇 FWCI 平均 | THE、高教深耕 |
| 平均論文被引次數（排除自我引用） | 被引數 ÷ 總篇數 | QS |
| 國際合著篇數師均 | 國際合著篇數 ÷ 單年教師數 | QS、THE、高教深耕 |

- Scopus 查詢限定 Country/territory = Taiwan，包含所有文獻類型
- 校名片語會比對到名稱包含它的其他機構（台大 ⊂ 台科大、台大醫院、台藝大），系統在開始分析時用 Scopus 機構代碼（AF-ID）自動排除，見下方「名稱相近的機構」
- 篇數是整個期間（例如 5 年）的總和，師均直接除以**單年**教師數，不再除以年數
- 期間不可包含今年，起始年不可早於 10 年前（SciVal API 的限制）
- 所有數字四捨五入到小數第二位
- 2026-11-23 起改用上述公式；從舊版升級後第一次啟動時，系統會用已抓到的資料自動重算所有舊分析（不重新呼叫 API）

### 名稱相近的機構

開始分析時，系統用 Scopus Affiliation Search 查出 mapping 每間學校的機構代碼，以及名稱包含該校校名的所有台灣機構，逐一分類後存起來，之後的分析沿用：

- **他機構**：名稱相近的他校（「National Taiwan University **of** Science and Technology」）與醫院（台大醫院、成大醫院，與 mapping 把成大醫院列為獨立對象一致）。只掛在這些機構代碼下、沒有掛在本校代碼下的論文會被排除
- **本校單位**：學院、研究所等（「College of Engineering, National Taiwan University」）。掛在這些代碼下的論文算本校；查詢只帶論文最多的幾個，避免超過查詢長度上限
- 名稱規則判斷不了的機構，以及 Scopus 沒有與校名完全相同的機構時，交給 Claude 判斷（有設定 Claude API Key 時）；Claude 只能從 Scopus 的候選中選
- 沒有設定 Claude 或 Claude 判斷失敗時只用規則：判斷不了的機構不排除。只有連本校代碼都找不到、又有需要排除的他機構時，「對標學校資料表」頁才會出現「指定 Scopus 機構代碼」，請人工選擇
- 兩個代碼都有的論文（例如台大與台科大合著），再逐篇讀機構原文判斷是否真的有本系所

### 排除自我引用

結果已驗證與 SciVal 網頁相同：以單位論文建立 Publication Set、Citation Count 取消勾選「Include self-citations」時，SciVal 只排除「這組論文彼此之間的引用」。系統先取得含自我引用的被引數，再減去單位論文之間的互相引用：

- 先用 Scopus Search 篩選 `(單位查詢) AND (REF(P1) OR …)`，每組塞滿查詢長度（約 100 篇被引論文一次）、各組同時送出，只有篩出的「引用了單位論文的論文」才抓參考文獻（通常約三分之一）。`REF()` 檢查不通過或單位沒有 Scopus 查詢時，自動改抓全部論文的參考文獻，兩種做法數字相同
- 每篇論文的參考文獻用 Abstract Retrieval 取得一次並永久快取，各單位、各次分析共用。之後的分析用 Scopus 的 `LOAD-DATE` 查出被重載的紀錄，只重抓這些
- 各單位取完指標就開始排除自我引用，彼此不等待；共同的論文由先到的單位下載，其他單位只等那一篇
- 第一次要補齊所有論文的參考文獻，大型合作論文（作者上千人，如物理系）一篇要下載 5–6 MB。所有 Key 的額度都用完（HTTP 429）時，等到最早重置的 Key 重置後自動繼續；等待期間程式須保持執行，仍可暫停
- SciVal API 的 `includeSelfCitations=false` 對逐篇指標沒有作用（2026-11-21 以 100 篇重測，與 `true` 完全相同），所以不使用
- 「設定」可改為不排除自我引用

## 產出

- **網頁表格**：結果頁依指標列出各系所的數值與排名，每格都可以點開看資料來源
- **系所簡報（pptx）**：每個系所一份，由 `templates/report_template.pptx` 產生
- **Excel（xlsx）**：每次分析一份，包含各指標、逐年趨勢與計畫經費（有匯入時）工作表
- **逐年趨勢**：結果頁「逐年趨勢」分頁畫出論文數、Q1、Top 1%、Top 10%、國際合著（逐年篇數）與 FWCI（逐年平均），本系所與各對標系所各一條線。可選擇放入系所簡報（PowerPoint 原生線圖，可以在 PowerPoint 裡改色、加標註）

### 寄給各系所的資料

研發處寫信請各系所主管確認資料時要附的檔案，在結果頁「下載」分頁產生，每個系所一包：

| 檔案 | 內容 |
|---|---|
| 給各位主任所長.docx | 信件，由範本產生；範本中的標記換成實際內容 |
| `{系所}_對標學校確認表.xlsx` | 系統填入各校的對應系所與 Scopus 英文名稱；請單位填「是否合宜」「建議調整的學校／系所」「修正或新增的英文名稱」 |
| `{系所}_教師人數確認表.xlsx` | 系統填入本系所與各對標系所的教師數；請單位填「修正後人數」「修正理由」 |
| 系所簡報（pptx） | 與單獨下載的簡報相同 |

灰底欄位是系統填入的，黃底欄位請單位填寫。可以下載單一系所的 zip，或全部系所一個 zip（每個系所一個資料夾）。

**信件範本**：要換信件內容時，到上方選單「信件範本」上傳新版（.docx），不需要改程式；沒有上傳時使用內建的研發處信件。範本中可用的標記：

| 標記 | 換成 |
|---|---|
| `{{系所}}`、`{{學院}}`、`{{期間}}` | 系所名稱、所屬學院、分析期間 |
| `{{對標學校確認表}}`（或 `OOO`） | 對標學校確認表的檔名 |
| `{{教師人數確認表}}`（或 `XXX`） | 教師人數確認表的檔名 |

標記被 Word 拆成好幾段格式時也能替換。內建範本由 `scripts/make_letter_template.py` 產生，改內建信件時改這支程式再執行一次。

## AI 總結與圖表分析

系統可以請 Claude 把分析結果寫成能直接交給長官的文字。**一定要由承辦人確認後才會放進簡報**，系統不會自動產生或寄出。

**設定**：到「設定」頁的「Claude（AI 摘要）」填入 Claude API Key 並儲存（或寫在 `.env` 的 `ANTHROPIC_API_KEY`）。同一區可以更換模型與修改提示詞，留空回到預設。沒有設定 Key 時，其他功能不受影響。

**產生與審閱**

1. 開啟分析的結果頁，切到「AI 總結」分頁，按「產生 AI 總結」。系統在背景處理這次分析的所有系所和學院，畫面顯示進度。因為會產生費用，只有按了才會執行；再按一次會全部重新產生並覆蓋已修改的文字
2. 每個系所和學院各有一格文字，可以直接修改後按「儲存」；不滿意可以按該項的「重新產生」
3. 沒有產生成功的項目會列出原因（Key 無效、額度用完、網路不通等），原本的文字不受影響

**與前期比較**：預設自動挑選同一系所上一個期間最後完成的分析，也可以從下拉選單改選任何一次已完成的分析。沒有前期資料時註明「無前期資料可比較」。兩期的對標學校、教師數學年度或自我引用處理方式不同時，會註明「比較基準不同」。更換前期後需要重新產生。

**過時提示**：產生總結後資料又改了（換經分表、處理待人工確認、修改教師數等），該項會顯示「資料已更新，總結可能過時」。**過時或尚未存檔的總結都不會放進簡報**，請重新產生並確認後再下載。

**產出**

- **系所簡報最後一頁（總結與建議）**：只放已存檔且沒有過時的總結；沒有的話簡報不加這一頁
- **全院總結簡報**：在結果頁「全院總結簡報」下載，風格與系所簡報相同；涵蓋多個學院時每個學院一份，可以打包成 zip。不會放進任何系所的簡報

**資料與語氣**

- Claude 只看得到系統算好的數字（與簡報相同），被要求只能引用這些數字、不自行計算，也不能修改任何指標或排名
- 待人工確認的項目，會告知 Claude 不可當作結論
- 語氣客觀持平、具建設性：落後之處寫成「仍有成長空間」，不使用「嚴重落後」「表現不佳」等字眼
- 文字仍是 AI 寫的，交給長官前請承辦人再讀過一遍

### 圖表分析（圖片）

在「AI 總結」分頁點選系所，切到右邊的「圖表分析」，會依[研發處過往簡報](docs/reference/研發處過往簡報/)的版面產生 16:9 圖片，可以下載成 PNG。**這些圖片不會放進系所簡報**，與 AI 總結分開產生、分開存檔。

| 圖片 | 內容 | 對應過往簡報 |
|---|---|---|
| 逐年趨勢（3 張） | 每張兩個指標（論文數＋FWCI、Top 1%＋Top 10%、Q1＋國際合著）的逐年線圖，上方圖表說明，下方紅框重點 | 第 2、4 頁 |
| 兩期比較表 | 各對標學校前後兩期的論文數、FWCI、Top 1%、被引次數與漲跌幅，本系所整列標黃 | 第 5、6 頁上半 |
| 兩期泡泡圖 | 兩期各一張：橫軸 FWCI、縱軸論文數、泡泡大小為被引次數 | 第 5、6 頁下半 |

- 兩期比較的圖要有前期才會出現
- 圖上數字與「哪一年誰超越本系所」都由程式計算，Claude 只寫說明與重點
- 「產生圖表分析」只產生目前的系所；工具列的「全部產生圖表分析」在背景依序產生每個系所
- 「編輯圖表說明」可以修改說明（每行一點，`**兩個星號**` 標紅字）和紅框重點
- 資料更新後會顯示「圖表說明可能過時」；圖表本身一律用最新數字畫

## API 限速與額度

一次分析很多單位時，Elsevier 可能回應 HTTP 429（請求太多）。系統的做法：

- **每支 API 各自排隊**：Scopus Search、Abstract Retrieval、SciVal 的限速彼此獨立、同時進行。每支 API 每秒最多送出「每支 API 每秒請求數」（預設 8）次，且不超過上限（Scopus Search、Abstract Retrieval 各 8 次，SciVal 5 次，比官方的 9、9、6 保留餘裕）
- **同時請求數有上限**（「每支 API 同時請求數上限」，預設 4），其餘排隊
- **遇到 429 時同一支 API 一起暫停**：依 `Retry-After` 等待（沒有時以指數退避加隨機抖動）並把速度減半，連續成功後逐步恢復
- **429 有獨立的重試次數**（預設 8 次，單次最多等 120 秒）
- **額度用完時直接停止**：額度歸零且要很久才重置時，不白白重試，直接顯示重置時間
- **SciVal 大批次逾時或伺服器錯誤時自動拆半重試**，成功的部分立即存下
- 失敗的單位保留已抓到的資料，稍後按「繼續」接著抓；已抓過的論文當天不會重複消耗額度

若仍常被限速，到「設定」調低「每支 API 每秒請求數」或「每支 API 同時請求數上限」。

## 專案結構

```
app/
  elsevier/     Elsevier API 用戶端、限速、快取、排除自我引用
  mapping/      mapping 表解析與檢查
  teachers/     教育部教師數匯入、下載與對應
  funding/      經分表匯入與計畫經費計算
  metrics/      指標計算、排名與異常標示
  runs/         分析的建立、執行與版本管理
  reports/      簡報、Excel、逐年趨勢、寄給系所的資料包
  ai/           Claude 總結與圖表分析
  db/           SQLite 資料表與設定儲存
  web/          FastAPI 路由、Jinja2 樣板、靜態檔（含說明書 PDF）
alembic/        資料庫 migration
templates/      簡報與信件範本
scripts/        開發工具（產生範本、清理測試資料、核對排除自我引用）
packaging/      安裝檔打包（PyInstaller、Inno Setup）
tests/          自動化測試（tests/live 為實際呼叫 API 的測試）
docs/
  design/       設計文件
  manual/       使用說明書原稿（HTML）
  reference/    研發處原始操作步驟、過往簡報與分析
  測試用表格/    mapping 表與教師數的範例檔
  產出範例-管理學院為例/  研發處人工製作的範例報告（測試用來比對數字）
data/           資料庫、快取與產出檔（不進版控）
start.bat       從原始碼啟動
```

## 開發

```
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
pytest
node --test tests/table_controls.test.cjs
```

需要實際呼叫 API 的測試預設不執行，在校內網路下設定 `RUN_LIVE_API_TESTS=1` 才會執行：

```
set RUN_LIVE_API_TESTS=1
pytest tests/live -v
```

Claude 的實際呼叫測試是 `tests/live/test_live_claude.py`，另需設定 `ANTHROPIC_API_KEY`。

直接錄下的 Elsevier 回應含有 API Key，只能用 `python scripts/sanitize_fixture.py <輸入> <輸出>` 轉成測試資料，不要直接複製。

### 範本與說明書

- 簡報範本 `templates/report_template.pptx` 由 `scripts/make_report_template.py` 從範例報告產生
- 信件範本 `templates/letter_template.docx` 由 `scripts/make_letter_template.py` 產生
- 說明書原稿是 `docs/manual/使用說明書.html`，改完後用 Edge 重新輸出 `app/web/static/manual.pdf`：

  ```
  "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe" --headless=new --no-pdf-header-footer --virtual-time-budget=15000 --print-to-pdf="%CD%\app\web\static\manual.pdf" "%CD%\docs\manual\使用說明書.html"
  ```

### 製作安裝檔

需要 [Inno Setup 6](https://jrsoftware.org/isinfo.php)（`winget install JRSoftware.InnoSetup`）。執行：

```
packaging\build.bat
```

會在 `build\venv` 建立獨立的打包環境，先用 PyInstaller 把程式和 Python 打包到 `dist\ResearchBenchmarking\`，再產生 `dist\ResearchBenchmarking-Setup-<版本>.exe`，版本號取自 `pyproject.toml`。圖示 `app/web/static/app.ico` 由 `packaging/make_icon.py` 產生。

程式用 `Path(__file__)` 讀取的檔案（網頁樣板、簡報範本、migration）要列在 `packaging/research_benchmarking.spec` 的 `datas` 中，否則打包後會找不到。
