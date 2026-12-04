# 排除自我引用：新增 Scopus Citation Overview 選項（短版設計）

## 目的
Elsevier 已在第 2 組 Key 開通 Citation Overview API。設定頁「排除自我引用方式」多一個選項，讓使用者自行選擇；
只是保留彈性，不做兩種數字並陳或比較。

## 目標／非目標
- 目標：新策略可選、可執行；多 Key 時只把 Citation Overview 請求送給有權限的 Key。
- 非目標：結果頁或報表同時顯示兩種排除結果；在設定頁手動標記哪組 Key 有權限。
- 反目標：選了新策略卻在分析中途才因權限失敗；Citation Overview 請求吃到 Abstract Retrieval 的額度或路由。

## 限制（2026-11-30 實測）
- 只有一組 Key（`…bf8f`）有權限，每週 20,000；其他 Key 回 403 `AUTHENTICATION_ERROR`。
- 一次請求最多 25 個 scopus_id，只扣 1 次額度。
- 不排除時的總被引數與 SciVal 幾乎一致（25 篇中 24 篇相同）；`citation=exclude-self` 約少 15%。
- 定義不同於現有策略：只要引用文與被引文有任一共同作者即算自我引用，不限單位內。

## 做法
考慮過兩種：
- **A（採用）**：同一批論文各查一次含／不含自我引用，自我引用數 = 兩者相減，再從 SciVal 被引數扣掉。
  被引數來源仍是 SciVal，和其他策略、其他指標一致；每 25 篇 2 次請求，全校約 2,400 次，額度足夠。
- B：直接以 Citation Overview 排除後的數字當被引數。請求減半，但被引數改成 Scopus 來源，
  與 SciVal 相減的自我引用數可能為負。

## 設計
- `selfcite.py` 新增策略 `scopus_co_exclude_self`（不沿用已移除的 `scopus_citation_overview`，舊分析標示不變），
  設定頁 `SELF_CITATION_CHOICES` 加一項，說明定義是「任一共同作者」。
- 新增 `app/elsevier/citation_overview.py`：每 25 篇一批呼叫 `/content/abstract/citations`，
  `date` 取分析期間起始年到今年，總數取 `pcc + rangeCount + lcc`；回傳每篇自我引用數，介面與 `InSetSelfCitations.count` 相同，executor 照現有流程扣除。結果走既有 API 快取。
- `quota.py`：`/content/abstract/citations` 歸為獨立 API `citation_overview`（必須排在 `/content/abstract` 之前判斷），
  有自己的額度紀錄與每秒上限。
- `client.py`：某組 Key 對某支 API 回 403 時，記為「無權限」，這次執行不再分配該 API 給它，改送下一組；
  所有 Key 都無權限時才報錯。其他 API 的負載平衡不受影響。
- 開始分析前的連線檢查：策略為 Citation Overview 時，多檢查「至少一組 Key 有權限」，沒有就不開始並提示原因。
- 分析備註的資料來源加上「Scopus Citation Overview API」。

## 留給實作者
- 每秒上限取保守值 3／秒（全校約 2,400 次，約 15 分鐘）；首頁額度表是否顯示這支 API 依現有表格自然延伸。
- 實測回應已存為 `tests/fixtures/elsevier/citation_overview_{include,exclude}.json`（3 篇中央財金論文，2021–2026）。
  回應中各篇的順序不一定與請求相同，要以每筆 `citeInfo` 的 `dc:identifier` 對應。
