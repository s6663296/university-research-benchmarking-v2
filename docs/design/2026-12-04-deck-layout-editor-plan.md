# 簡報版面編輯器 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在下載頁的簡報預覽上拖拉框的位置大小、按三類調字級，全域套用到所有系所與全院簡報，並能存成版型。

**Architecture:** 新模組 `app/reports/deck_layout.py` 定義角色、內建預設框（由現有常數組成）與 `Layout`（單頁 → 類型 → 預設三層取值、三類字級倍率）。`DeckBuilder` 改從 `Layout` 取框與字級，並記錄每張投影片的邏輯頁（`PageRef`）與「放不下／字太小」問題。預覽多一個單頁編輯模式，回傳該頁 HTML 加上各角色的框；前端 `deck-layout.js` 以原生 pointer 事件拖拉，放開後 POST 給 `app/web/routes/deck_layout.py` 存檔並換回重組後的編輯片段。

**Tech Stack:** Python 3 / FastAPI / Jinja2 / python-pptx / htmx / 原生 JS / pytest（pytest-asyncio）

**Spec:** `docs/design/2026-12-04-deck-layout-editor-design.md`

## Global Constraints

- 測試：`.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --basetemp <scratchpad>/pt <路徑>`；不要用 `uv` 動 `.venv`。
- `deck_layout` 為空時，產出的每個 shape 位置、大小、字級與改動前完全相同（Task 1 的基準快照守住）。
- 座標單位一律 EMU（整數）；投影片 12192000 × 6858000。
- 框最小寬高 180000 EMU（約 0.5 cm），夾在投影片範圍內。
- 字級倍率：整數百分比 50–200，預設 100，按鈕每次 ±10。
- 自動縮字下限：原本固定字級的元素（表格名稱、欄名、目錄、AI 註記）為現值 × 0.6；其他沿用現有下限；上下限都乘倍率。
- 「字太小」門檻：實際字級 < 8pt。
- 不可拖拉、不吃倍率：封面、頁尾（細線、名稱、頁碼）、待確認紅字。
- 介面文字依使用者規則：不加副標與說明小字，用分組與位置表意；按鈕文字照設計（編輯版面、套用、另存…、覆寫、刪除、還原此框、還原全部、同類頁面、只有此頁）。
- 新設定鍵註冊於 `DEFAULT_SETTINGS`：`"deck_layout": {}`、`"deck_layout_presets": {}`、`"deck_layout_preset": ""`（目前版面最後一次套用／儲存的版型名稱）。

## Review Focus

1. 預覽中途切換系所（例如 A 系有經費頁、B 系沒有）時停在邏輯頁，找不到就回第一個內容頁，不得 404。→ Task 5 `test_edit_page_falls_back_when_page_missing`
2. 框拖到投影片外或縮到 0 寬：伺服器夾回範圍，不得產生負座標或例外。→ Task 2 `test_clean_clamps_and_drops_unknown`、Task 6 `test_update_clamps_out_of_range`
3. 使用者把指標頁左表拉得比右表寬：左右表仍用同一字級、各自用自己的框寬排版，不重疊預設以外的區塊。→ Task 4 `test_pair_uses_each_box_width_and_shared_size`
4. 字級調到 200% 後排名總表分頁變多，續頁仍套用同一份單頁設定。→ Task 4 `test_summary_continuation_shares_page_override`
5. 版型名稱含空白、重名、或刪除目前套用中的版型：名稱去頭尾空白、空名拒絕；重名需 `overwrite=1`；刪除後 `deck_layout_preset` 清空。→ Task 6 `test_presets_lifecycle`

---

## 檔案結構

| 檔案 | 責任 |
|---|---|
| Create `app/reports/deck_layout.py` | 角色表、`DEFAULT_LAYOUT`、`Box`、`Layout`、`clean_layout`、`PageRef` |
| Modify `app/reports/pptx_report.py` | 各頁改用 `self.layout`、shape 命名、記錄 `page_refs`／`issues`、字級倍率 |
| Modify `app/reports/college_report.py` | 文字頁頁鍵 |
| Modify `app/reports/slide_preview.py` | 支援只輸出指定一張 |
| Modify `app/db/settings_store.py` | 三個設定鍵 |
| Create `app/web/routes/deck_layout.py` | 編輯片段、更新、還原、版型 |
| Modify `app/web/routes/runs.py`、`app/web/routes/ai_summary.py` | 共用「組出 deck」函式供編輯路由使用 |
| Create `app/web/templates/_deck_editor.html` | 單頁＋編輯框＋面板 |
| Modify `app/web/templates/run_detail.html` | 「編輯版面」按鈕、載入 JS |
| Create `app/web/static/deck-layout.js` | 拖拉、縮放、吸附、方向鍵、復原、面板 |
| Modify `app/web/static/app.css` | 編輯框、把手、紅框、面板 |
| Create `tests/deck_signature.py`、`tests/fixtures/deck_baseline/*.json` | 基準快照 |
| Create `tests/test_deck_layout.py`、`tests/test_deck_layout_routes.py` | 新測試 |

## 角色表（Task 2 定義，之後各 task 引用）

預設框（EMU，由 `pptx_report` 現有常數計算；常數名照抄）：

| type | role | 預設框 (x, y, w, h) | 字級類 |
|---|---|---|---|
| common | kicker | MARGIN, KICKER_Y, CONTENT_W, KICKER_H | title |
| common | title | MARGIN, TITLE_Y, CONTENT_W, TITLE_H | title |
| common | subtitle | MARGIN, SUB_Y, CONTENT_W, SUB_H | body |
| toc | body | MARGIN+200000, SUB_Y+100000, CONTENT_W-400000, FOOTER_RULE_Y-SUB_Y-250000 | body |
| funding / summary | table | MARGIN, SUMMARY_Y, CONTENT_W, BOTTOM-SUMMARY_Y | table |
| funding / summary / indicator / trend | formula | LEFT_X, NOTE_Y, HALF_W, NOTE_H | body |
| funding / summary / indicator / trend | notes | RIGHT_X, NOTE_Y, HALF_W, NOTE_H | body |
| indicator / trend | left_label, right_label | LEFT_X 或 RIGHT_X, LABEL_Y, HALF_W, LABEL_H | title |
| indicator | left_table, right_table | LEFT_X 或 RIGHT_X, TABLE_Y, HALF_W, BOTTOM-TABLE_Y | table |
| trend | left_chart, right_chart | 同上 | table |
| ai_columns | left_col, right_col | LEFT_X 或 RIGHT_X, COL_HEAD_Y, HALF_W, COL_HEAD_H+120000+COL_BODY_H | title（欄名）/ body（內文） |
| ai_columns | ai_note | MARGIN, FOOTER_RULE_Y-40000-AI_NOTE_H, CONTENT_W, AI_NOTE_H | body |
| text | body | MARGIN, SUB_Y+100000, CONTENT_W, FOOTER_RULE_Y-100000-(SUB_Y+100000) | body |

從框推出的附屬位置（預設時等於現值）：
- 標題細線：`(title.x, title.y + title.h + 30000, title.w, RULE_H)`。
- 表格名稱：藍條 `(label.x, label.y+70000, 50000, label.h-140000)`；文字 `(label.x+120000, label.y, label.w-120000, label.h)`。
- 兩欄：色塊 `(col.x, col.y, col.w, COL_HEAD_H)`；欄名文字 `(col.x+150000, col.y, col.w-300000, COL_HEAD_H)`；內文 `(col.x, col.y+COL_HEAD_H+120000, col.w, col.h-COL_HEAD_H-120000)`。
- 章節標籤有待確認提示時：寬度取 `min(kicker.w, banner_left - 100000 - kicker.x)`，`banner_left = SLIDE_W - MARGIN - 4200000`。

邏輯頁鍵（`PageRef.key`）：`toc`、`funding`、`summary`、指標 id（`pubs`、`top1`、`top10`、`fwci`、`avg_citations`、`intl_collab`）、`trend:<id>`、`ai_summary`、`ai_compare`、`text_summary`、`text_compare`。續頁 `part` 從 0 起算。

---

### Task 1: 基準快照

**Files:**
- Create: `tests/deck_signature.py`、`tests/fixtures/deck_baseline/{dept_default,dept_full,dept_legacy_ai,college}.json`、`scripts/make_deck_baseline.py`
- Test: `tests/test_deck_layout.py`

**Interfaces:**
- Produces: `deck_signature(prs) -> list[list[list]]`：每張投影片的 shape 清單，每個 shape 為 `[left, top, width, height, row_heights, col_widths, sorted_font_pts]`（表格才有後兩欄，其餘為 `[]`；字級取所有 run 的 `font.size.pt`，含圖表 `chart.font.size`），依原 shape 順序。不含 shape 名稱。
- Produces: `baseline_cases(session, run_id) -> dict[str, Deck]`（同檔），四種：`dept_default`（無 AI）、`dept_full`（`report_trends=True`、一筆 open Anomaly、`TWO_COL` 兩欄 AI 有前期）、`dept_legacy_ai`（`SummaryDraft("本系 Q1 表現穩定。", "Q1 師均由 1.10 提升至 1.20。")`）、`college`（管理學院＋兩欄 AI）。

- [ ] **Step 1:** 寫 `deck_signature`、`baseline_cases`，與 `scripts/make_deck_baseline.py`（用 conftest 同樣方式建 done_run，寫出四個 JSON）。在**未改動產生器**的 commit 上執行產生 JSON。
- [ ] **Step 2: 測試**

```python
@pytest.mark.parametrize("case", ["dept_default", "dept_full", "dept_legacy_ai", "college"])
async def test_default_layout_matches_baseline(session, done_run, case):
    expected = json.loads((BASELINE / f"{case}.json").read_text("utf-8"))
    assert deck_signature(baseline_cases(session, done_run.id)[case]) == expected
```

- [ ] **Step 3:** 執行 `tests/test_deck_layout.py`，預期 PASS（快照剛產生）。
- [ ] **Step 4:** Commit `test(deck): 預設版面基準快照`

### Task 2: 版面模型

**Files:**
- Create: `app/reports/deck_layout.py`
- Modify: `app/db/settings_store.py`（三個鍵）
- Test: `tests/test_deck_layout.py`

**Interfaces:**
- Produces:
  - `Box = NamedTuple("Box", x=int, y=int, w=int, h=int)`
  - `ROLES: dict[str, dict[str, str]]`：type → role → 字級類（`"title"|"body"|"table"`），內容同上表。
  - `DEFAULT_LAYOUT: dict[str, dict[str, Box]]`
  - `MIN_SIZE = 180000`、`SCALE_RANGE = (50, 200)`
  - `clean_layout(raw: dict) -> dict`：保留 `types`／`pages`／`fonts` 中合法項；未知 type／role／font 類丟棄；框夾回 `[0, SLIDE_W]×[0, SLIDE_H]` 且寬高 ≥ MIN_SIZE；倍率四捨五入為整數並夾在 50–200；空的子字典移除。`pages` 下的 role 必須屬於某個 type（`pages[key][f"{type}/{role}"]`，鍵帶 type 前綴，因為 common 與頁面自身類型同時出現）。
  - `class Layout`：`__init__(self, raw: dict)`（內部先 `clean_layout`）；`box(self, page_type: str, role: str, page_key: str | None = None) -> Box`；`layer(self, page_type, role, page_key) -> Literal["page","type","default"]`；`scale(self, kind: str) -> float`（百分比 / 100）；`raw -> dict`（已清理的設定）。
  - `@dataclass(frozen=True) class PageRef: type: str; key: str; part: int = 0`
  - `def set_box(raw, page_type, role, page_key, scope: Literal["type","page"], box: Box) -> dict`：回傳新設定；`scope="type"` 時寫 `types[type][role]` 並刪掉 `pages[page_key]["type/role"]`；`"page"` 時寫 `pages[page_key]["type/role"]`。
  - `def reset_box(raw, page_type, role, page_key) -> dict`：有單頁覆寫就移除單頁覆寫，否則移除類型覆寫。
  - `def set_font(raw, kind, pct) -> dict`

- [ ] **Step 1: 測試**

```python
def test_default_box_equals_constants():
    assert Layout({}).box("indicator", "left_table") == Box(LEFT_X, TABLE_Y, HALF_W, BOTTOM - TABLE_Y)
    assert Layout({}).layer("common", "title", "fwci") == "default"

def test_page_overrides_type_overrides_default():
    raw = set_box({}, "indicator", "left_table", "fwci", "type", Box(1, 2, 300000, 400000))
    raw = set_box(raw, "indicator", "left_table", "fwci", "page", Box(5, 6, 300000, 400000))
    l = Layout(raw)
    assert l.box("indicator", "left_table", "fwci").x == 5 and l.box("indicator", "left_table", "top1").x == 1
    assert l.layer("indicator", "left_table", "fwci") == "page"

def test_type_scope_drops_page_override():
    raw = set_box({}, "indicator", "left_table", "fwci", "page", Box(5, 6, 300000, 400000))
    raw = set_box(raw, "indicator", "left_table", "fwci", "type", Box(9, 9, 300000, 400000))
    assert Layout(raw).box("indicator", "left_table", "fwci").x == 9

def test_reset_peels_one_layer():
    raw = set_box(set_box({}, "indicator", "left_table", "fwci", "type", Box(1, 1, 300000, 400000)),
                  "indicator", "left_table", "fwci", "page", Box(5, 5, 300000, 400000))
    raw = reset_box(raw, "indicator", "left_table", "fwci")
    assert Layout(raw).layer("indicator", "left_table", "fwci") == "type"
    assert reset_box(raw, "indicator", "left_table", "fwci") == {}

def test_clean_clamps_and_drops_unknown():
    raw = {"types": {"indicator": {"left_table": {"x": -50, "y": 9e9, "w": 0, "h": 10}, "bogus": {}},
                     "nope": {}}, "fonts": {"title": 999, "table": 12.4, "x": 100}}
    c = clean_layout(raw)
    b = c["types"]["indicator"]["left_table"]
    assert b["x"] == 0 and b["w"] == MIN_SIZE and b["h"] == MIN_SIZE and b["y"] + b["h"] <= SLIDE_H
    assert c["fonts"] == {"title": 200, "table": 50}
    assert "nope" not in c["types"] and "bogus" not in c["types"]["indicator"]

def test_scale():
    assert Layout({"fonts": {"body": 120}}).scale("body") == 1.2 and Layout({}).scale("table") == 1.0
```

- [ ] **Step 2:** 執行，預期 FAIL（模組不存在）。
- [ ] **Step 3:** 實作 `deck_layout.py`，並在 `DEFAULT_SETTINGS` 加三個鍵。常數從 `pptx_report` 匯入會造成循環時，把版面常數搬到 `deck_layout.py`，`pptx_report` 改從那裡匯入（名稱不變）。
- [ ] **Step 4:** 執行 `tests/test_deck_layout.py`，預期全 PASS（含 Task 1 快照）。
- [ ] **Step 5:** Commit `feat(deck): 版面模型與三層取值`

### Task 3: DeckBuilder 共用部分改用版面

**Files:**
- Modify: `app/reports/pptx_report.py`（`_fit_size`、`_text`、`DeckBuilder.__init__`、`_slide`、`two_column_pages`、`ai_pages`、`text_pages`）、`app/reports/college_report.py`
- Test: `tests/test_deck_layout.py`

**Interfaces:**
- Consumes: Task 2 全部。
- Produces:
  - `_fit_pt(text, width, height, max_pt, min_pt) -> tuple[float, bool]`（`bool` 為放得下）；`_fit_size` 保留為 `Pt(_fit_pt(...)[0])`。
  - `DeckBuilder.layout: Layout`（讀 `get_setting(session, "deck_layout")`）
  - `DeckBuilder.page_refs: list[PageRef | None]`（每張投影片一筆，封面為 `None`）
  - `DeckBuilder.issues: dict[int, dict[str, str]]`（投影片索引 → `"type/role"` → `"放不下"|"字太小"`）
  - `DeckBuilder._issue(self, slide_index: int, role: str, fits: bool, pt: float) -> None`：不 fits 記「放不下」，否則 pt < 8 記「字太小」。
  - `_slide(self, title, kicker="", subtitle="", page: PageRef | None = None)`：內容頁一律帶 page；kicker／title／subtitle 由 `self.layout.box("common", role, page.key)` 取得，字級上下限乘 `scale("title"|"body")`；shape.name 設為 `common/kicker` 等。
  - `two_column_pages(..., key: str)`、`text_pages(..., key: str)`：key 為 `ai_summary`／`ai_compare`／`text_summary`／`text_compare`；續頁 `part=i`。欄寬、欄高、分頁依 `ai_columns/left_col`、`right_col`、`text/body` 的框（左右欄各自寬度；字級取兩欄共同可用者）；欄名改 `_fit_pt`（上限 20、下限 12，乘 title 倍率）；AI 註記改 `_fit_pt`（11、6.6，body）；條列與文字頁字級範圍乘 body 倍率。
  - shape 命名：每個由框產生的主要 shape 設 `shape.name = f"{type}/{role}"`；兩欄的色塊、欄名、內文都命名為 `ai_columns/left_col`（或 right）。

- [ ] **Step 1: 測試**

```python
async def test_title_box_moves_on_every_content_page(session, done_run):
    set_setting(session, "deck_layout", {"types": {"common": {"title": {"x": 1000000, "y": 600000, "w": 9000000, "h": 600000}}}})
    prs = ReportBuilder(session, done_run.id, "資訊管理學系").compose()
    for slide in list(prs.slides)[1:]:
        t = slide.shapes.title
        assert (t.left, t.top, t.width) == (1000000, 600000, 9000000)
        rule = next(s for s in slide.shapes if s.top == 600000 + 600000 + 30000)
        assert rule.width == 9000000

async def test_page_refs_cover_every_slide(session, done_run):
    b = ReportBuilder(session, done_run.id, "資訊管理學系", TWO_COL); b.compose()
    assert len(b.page_refs) == len(b.prs.slides) and b.page_refs[0] is None
    assert [r.key for r in b.page_refs[1:3]] == ["toc", "summary"] and b.page_refs[-1].key == "ai_compare"

async def test_title_scale_and_too_small_issue(session, done_run):
    set_setting(session, "deck_layout", {"fonts": {"title": 50}})
    b = ReportBuilder(session, done_run.id, "資訊管理學系"); b.compose()
    sizes = {r.font.size.pt for p in b.prs.slides[2].shapes.title.text_frame.paragraphs for r in p.runs}
    assert sizes == {13.0}
    assert "common/kicker" in b.issues[2]     # 12 × 0.5 = 6pt < 8

async def test_ai_column_box_drives_pagination(session, done_run):
    long = "\n".join("・" + "字" * 40 for _ in range(30))
    set_setting(session, "deck_layout", {"types": {"ai_columns": {"left_col": {"x": 380000, "y": 1500000, "w": 900000, "h": 1200000}}}})
    b = ReportBuilder(session, done_run.id, "資訊管理學系", SummaryDraft(long, None, has_baseline=True, challenges="・挑戰")); b.compose()
    assert sum(r.key == "ai_summary" for r in b.page_refs[1:]) > 1      # 續頁
    assert all(r.part == i for i, r in enumerate(x for x in b.page_refs[1:] if x.key == "ai_summary"))
```

- [ ] **Step 2:** 執行，預期 FAIL。
- [ ] **Step 3:** 實作上述介面；`CollegeReportBuilder.compose` 的兩個舊版 `text_pages` 呼叫帶 `key="text_summary"`／`"text_compare"`；`_footer` 不變。
- [ ] **Step 4:** 執行 `tests/test_deck_layout.py tests/test_pptx_report.py tests/test_college_report.py tests/test_slide_preview.py`，預期全 PASS（快照不變）。
- [ ] **Step 5:** Commit `refactor(deck): 共用版面元素改由 Layout 決定`

### Task 4: ReportBuilder 各頁改用版面

**Files:**
- Modify: `app/reports/pptx_report.py`（`_table`、`_fit`、`_fit_fixed`、`_line_chart`、`ReportBuilder` 的 `_page`、`_bottom`、`_label`、`_pair`、`toc`、`funding_page`、`summary`、`pubs`、`count_page`、`value_page`、`trend_page`）
- Test: `tests/test_deck_layout.py`

**Interfaces:**
- Consumes: Task 3 的 `_slide(page=...)`、`_issue`、`_fit_pt`。
- Produces:
  - `_sizes(scale: float, max_size: float) -> list[float]`：`FONT_SIZES` 每個乘 scale、四捨五入到 0.5、保留 ≤ max_size×scale 者。`_fit`／`_fit_fixed`／`_table` 的 `max_size` 改為接收 `sizes: list[float]`；`_table` 回傳 `(table, fit)`。
  - `_line_chart(..., font_pt: float)`：圖表與圖例字級 = 11 × table 倍率。
  - `_page(key, chapter, suffix="", page_type: str, part=0)`；`_bottom(slide, page: PageRef, key, warnings=None)` 用 `formula`／`notes` 框；`_label(slide, page: PageRef, side: Literal["left","right"], text)` 用 `*_label` 框，字級 `_fit_pt`（15、9，title）。
  - `_pair`：左右表各用自己的框（寬、最大高）；共同字級 = 兩表各自 `_fit(...).size` 的最小值；任一表 `fit.ok` 為假或字級 < 8 記 issue。
  - `summary`：分頁依 `summary/table` 框高；續頁 `part=i` 共用 `summary` 單頁設定。
  - `toc`：框 `toc/body`；章與子項字級同乘一個因子 f（從 body 倍率起，每次 ×0.95 往下，至多到 0.6 × body 倍率），估高 `Σ 行數 × pt × LINE + space_before` ≤ 框高即停；仍超出記「放不下」。
  - shape 命名照角色表；趨勢頁 `PageRef("trend", f"trend:{id}")`。

- [ ] **Step 1: 測試**

```python
async def test_indicator_type_override_hits_all_indicator_pages(session, done_run):
    set_setting(session, "deck_layout", {"types": {"indicator": {"notes": {"x": 6000000, "y": 5000000, "w": 5000000, "h": 1000000}}}})
    b = ReportBuilder(session, done_run.id, "資訊管理學系"); b.compose()
    for slide, ref in zip(b.prs.slides, b.page_refs):
        if ref and ref.type == "indicator":
            note = next(s for s in slide.shapes if s.name == "indicator/notes")
            assert (note.left, note.top) == (6000000, 5000000)

async def test_page_override_only_hits_that_page(session, done_run):
    set_setting(session, "deck_layout", {"pages": {"fwci": {"indicator/left_table": {"x": 380000, "y": 1830000, "w": 8000000, "h": 3000000}}}})
    b = ReportBuilder(session, done_run.id, "資訊管理學系"); b.compose()
    widths = {ref.key: next(s for s in slide.shapes if s.name == "indicator/left_table").width
              for slide, ref in zip(b.prs.slides, b.page_refs) if ref and ref.type == "indicator"}
    assert widths["fwci"] == 8000000 and widths["top1"] == HALF_W

async def test_pair_uses_each_box_width_and_shared_size(session, done_run):
    set_setting(session, "deck_layout", {"types": {"indicator": {"left_table": {"x": 380000, "y": 1830000, "w": 3000000, "h": 3640000}}}})
    prs = ReportBuilder(session, done_run.id, "資訊管理學系").compose()
    left, right = [s for s in prs.slides[4].shapes if s.has_table]
    assert left.width == 3000000 and right.width == HALF_W
    font = lambda t: {r.font.size.pt for c in t.table.rows[1].cells for p in c.text_frame.paragraphs for r in p.runs}
    assert font(left) == font(right)

async def test_table_scale_changes_table_font_only(session, done_run):
    base = ReportBuilder(session, done_run.id, "資訊管理學系").compose()
    set_setting(session, "deck_layout", {"fonts": {"table": 60}})
    small = ReportBuilder(session, done_run.id, "資訊管理學系").compose()
    pt = lambda prs: max(r.font.size.pt for c in tables_on(prs.slides[4])[0].rows[1].cells for p in c.text_frame.paragraphs for r in p.runs)
    assert pt(small) < pt(base) and small.slides[4].shapes.title.text_frame.paragraphs[0].runs[0].font.size == base.slides[4].shapes.title.text_frame.paragraphs[0].runs[0].font.size

async def test_summary_continuation_shares_page_override(session, done_run):
    set_setting(session, "deck_layout", {"pages": {"summary": {"summary/table": {"x": 380000, "y": 1460000, "w": 11432000, "h": 900000}}}})
    b = ReportBuilder(session, done_run.id, "資訊管理學系"); b.compose()
    parts = [ref.part for ref in b.page_refs if ref and ref.key == "summary"]
    assert parts == list(range(len(parts))) and len(parts) > 1
    assert all(next(s for s in slide.shapes if s.name == "summary/table").top == 1460000
               for slide, ref in zip(b.prs.slides, b.page_refs) if ref and ref.key == "summary")

async def test_tiny_table_box_flags_issue(session, done_run):
    set_setting(session, "deck_layout", {"types": {"indicator": {"left_table": {"x": 380000, "y": 1830000, "w": 600000, "h": 300000}}}})
    b = ReportBuilder(session, done_run.id, "資訊管理學系"); b.compose()
    assert b.issues[4]["indicator/left_table"] == "放不下"
```

- [ ] **Step 2:** 執行，預期 FAIL。
- [ ] **Step 3:** 實作。
- [ ] **Step 4:** 執行 Task 3 Step 4 同組測試，預期全 PASS（快照不變，既有不重疊測試不變）。
- [ ] **Step 5:** Commit `refactor(deck): 各頁表格、註腳、圖表改由 Layout 決定`

### Task 5: 編輯模式的預覽片段

**Files:**
- Modify: `app/reports/slide_preview.py`、`app/web/routes/runs.py`、`app/web/routes/ai_summary.py`
- Create: `app/web/routes/deck_layout.py`（本 task 只放 GET）、`app/web/templates/_deck_editor.html`
- Modify: `app/main.py`（`include_router(deck_layout.router)`，放在 `runs` 之前）
- Test: `tests/test_deck_layout_routes.py`

**Interfaces:**
- Consumes: `DeckBuilder.page_refs`、`issues`、`layout`。
- Produces:
  - `deck_preview(prs, only: int | None = None) -> list[Slide]`：給 `only` 時只轉換該張。
  - `runs.dept_builder(session, run, ncu_dept) -> ReportBuilder`、`ai_summary.college_builder(session, run, college) -> CollegeReportBuilder`：抽出現有預覽路由的組裝邏輯（含 404／409），預覽路由改用它們。
  - `GET /runs/{run_id}/deck-editor/{deck}/{name}?page=<key>&part=<n>`，`deck ∈ {"dept","college"}`：compose 後找 `PageRef.key == page and part == part` 的投影片；找不到時取同 key 的 part 0，再找不到取第一個非 `None` 的頁。渲染 `_deck_editor.html`，context：
    - `slide`（該張預覽）、`index`、`pages`（`[(label, key, part)]` 供翻頁；label 為該投影片標題文字）、`current=(key, part)`；
    - `boxes`：該頁所有角色 `[{role: "type/role", x, y, w, h（皆為投影片寬的百分比，y、h 亦以寬為基準以配合 cqw）, emu: Box, layer, issue}]`，角色依 `page.type` 加上 `common` 的三個（目錄頁亦同）；
    - `fonts`（三類百分比與代表 pt：title 26、body 12、table 16 乘倍率）、`presets`（名稱清單）、`preset`（`deck_layout_preset`）、`modified`（目前版面 ≠ 該版型內容）、`layout_json`（目前 `deck_layout`，供前端復原堆疊）。
  - `_deck_editor.html` 根節點：`<div id="deck-editor" data-run=… data-deck=… data-name=… data-page=… data-part=… data-layout='…'>`；每個框 `<div class="dl-box" data-role="indicator/left_table" data-layer="type" data-emu="x,y,w,h" data-issue="放不下" style="left:…cqw;top:…cqw;width:…cqw;height:…cqw">`，有 issue 時框內顯示 issue 文字；面板 HTML 依設計圖。

- [ ] **Step 1: 測試**

```python
def test_edit_fragment_has_boxes_and_pages(client, web_done_run):
    r = client.get(f"/runs/{web_done_run}/deck-editor/dept/資訊管理學系?page=fwci")
    assert r.status_code == 200
    assert 'data-role="indicator/left_table"' in r.text and 'data-role="common/title"' in r.text
    assert 'data-layer="default"' in r.text and r.text.count('class="deck-slide"') == 1
    assert 'data-page="fwci"' in r.text and "編輯版面" not in r.text

def test_edit_page_falls_back_when_page_missing(client, web_done_run):
    r = client.get(f"/runs/{web_done_run}/deck-editor/dept/資訊管理學系?page=funding&part=3")
    assert r.status_code == 200 and 'data-page="toc"' in r.text

def test_edit_fragment_marks_issue(client, web_done_run):
    with client.app.state.session_factory() as s:
        set_setting(s, "deck_layout", {"types": {"indicator": {"left_table": {"x": 380000, "y": 1830000, "w": 600000, "h": 300000}}}})
    r = client.get(f"/runs/{web_done_run}/deck-editor/dept/資訊管理學系?page=top1")
    assert 'data-issue="放不下"' in r.text

def test_edit_fragment_404_for_unknown_dept(client, web_done_run):
    assert client.get(f"/runs/{web_done_run}/deck-editor/dept/不存在").status_code == 404
```

- [ ] **Step 2:** 執行，預期 FAIL。
- [ ] **Step 3:** 實作。
- [ ] **Step 4:** 執行 `tests/test_deck_layout_routes.py tests/test_slide_preview.py tests/test_web_ai_summary.py`，預期 PASS。
- [ ] **Step 5:** Commit `feat(deck): 單頁編輯預覽片段`

### Task 6: 版面更新、還原與版型路由

**Files:**
- Modify: `app/web/routes/deck_layout.py`
- Test: `tests/test_deck_layout_routes.py`

**Interfaces:**
- Consumes: Task 2 的 `set_box`／`reset_box`／`set_font`／`clean_layout`；Task 5 的編輯片段渲染函式 `_editor(request, session, run_id, deck, name, page, part)`。
- Produces（全部為 `POST`，表單欄位都含 `run_id, deck, name, page, part`，成功時回傳 Task 5 的片段）：
  - `/deck-layout/box`：`page_type, role, scope ∈ {type,page}, x, y, w, h`（`page_type` 為 `common` 時 type 層寫 `types.common`）
  - `/deck-layout/font`：`kind, pct`
  - `/deck-layout/reset`：`page_type, role`；或 `all=1` 清空 `deck_layout`
  - `/deck-layout/replace`：`layout`（JSON 字串，用於 Ctrl+Z，經 `clean_layout`）
  - `/deck-layout/presets/save`：`preset_name, overwrite`（名稱去空白；空名回 400；已存在且無 `overwrite=1` 回 409）。成功後 `deck_layout_preset` 設為該名。
  - `/deck-layout/presets/apply`：`preset_name`（不存在回 404）；複製到 `deck_layout`，`deck_layout_preset` 設為該名。
  - `/deck-layout/presets/delete`：`preset_name`；若等於目前 `deck_layout_preset` 則清空它。
  - 「覆寫」= `presets/save` 帶 `overwrite=1` 與目前版型名。

- [ ] **Step 1: 測試**

```python
FORM = dict(deck="dept", name="資訊管理學系", page="fwci", part="0")

def test_update_box_type_and_page_scope(client, web_done_run):
    f = dict(FORM, run_id=web_done_run, page_type="indicator", role="left_table", x=400000, y=1900000, w=5000000, h=3000000)
    r = client.post("/deck-layout/box", data=dict(f, scope="page"))
    assert r.status_code == 200 and 'data-layer="page"' in r.text
    assert saved(client)["pages"]["fwci"]["indicator/left_table"]["w"] == 5000000
    client.post("/deck-layout/box", data=dict(f, scope="type", w=4000000))
    s = saved(client)
    assert s["types"]["indicator"]["left_table"]["w"] == 4000000 and "pages" not in s

def test_update_clamps_out_of_range(client, web_done_run):
    client.post("/deck-layout/box", data=dict(FORM, run_id=web_done_run, page_type="common", role="title", scope="type",
                                                x=-999, y=99999999, w=0, h=0))
    b = saved(client)["types"]["common"]["title"]
    assert b["x"] == 0 and b["w"] == 180000 and b["y"] + b["h"] <= 6858000

def test_font_reset_and_replace(client, web_done_run):
    client.post("/deck-layout/font", data=dict(FORM, run_id=web_done_run, kind="body", pct=130))
    assert saved(client)["fonts"] == {"body": 130}
    client.post("/deck-layout/replace", data=dict(FORM, run_id=web_done_run, layout="{}"))
    assert saved(client) == {}

def test_presets_lifecycle(client, web_done_run):
    base = dict(FORM, run_id=web_done_run)
    client.post("/deck-layout/font", data=dict(base, kind="table", pct=80))
    assert client.post("/deck-layout/presets/save", data=dict(base, preset_name="  ")).status_code == 400
    assert client.post("/deck-layout/presets/save", data=dict(base, preset_name=" 主管版 ")).status_code == 200
    assert client.post("/deck-layout/presets/save", data=dict(base, preset_name="主管版")).status_code == 409
    client.post("/deck-layout/reset", data=dict(base, all="1"))
    r = client.post("/deck-layout/presets/apply", data=dict(base, preset_name="主管版"))
    assert saved(client) == {"fonts": {"table": 80}} and "主管版" in r.text and "（已修改）" not in r.text
    client.post("/deck-layout/font", data=dict(base, kind="table", pct=90))
    assert "（已修改）" in client.get(f"/runs/{web_done_run}/deck-editor/dept/資訊管理學系").text
    client.post("/deck-layout/presets/delete", data=dict(base, preset_name="主管版"))
    assert setting(client, "deck_layout_presets") == {} and setting(client, "deck_layout_preset") == ""

def test_layout_reaches_download(client, web_done_run):
    client.post("/deck-layout/box", data=dict(FORM, run_id=web_done_run, page_type="common", role="title", scope="type",
                                                x=1000000, y=500000, w=9000000, h=530000))
    p = Presentation(BytesIO(client.get(f"/runs/{web_done_run}/pptx/資訊管理學系").content))
    assert p.slides[3].shapes.title.left == 1000000
```

（`saved(client)` 讀 `deck_layout`、`setting(client, key)` 讀任意鍵，寫在測試檔頂端。）

- [ ] **Step 2:** 執行，預期 FAIL。
- [ ] **Step 3:** 實作。
- [ ] **Step 4:** 執行 `tests/test_deck_layout_routes.py`，預期 PASS。
- [ ] **Step 5:** Commit `feat(deck): 版面更新、還原與版型路由`

### Task 7: 前端編輯器

**Files:**
- Create: `app/web/static/deck-layout.js`
- Modify: `app/web/templates/run_detail.html`、`app/web/static/app.css`、`app/web/templates/_deck_editor.html`
- Test: `tests/test_deck_layout_routes.py`（標記檢查）＋瀏覽器實測

**Interfaces:**
- Consumes: Task 5 片段的 `data-*` 屬性、Task 6 路由。
- Produces（行為）：
  - `run_detail.html` 預覽區上方「編輯版面」按鈕：`hx-get` 到 `deck-editor`（目前選取的系所或學院，第一頁），目標 `#deck-preview`；編輯中按鈕變「完成」，回到原本的捲動預覽。切換系所時若在編輯模式，帶目前 `page`／`part` 載入新系所的編輯片段。
  - 點框選取（`aria-selected`）、八個把手；pointer 事件拖本體移動、拖把手縮放；即時改 style（cqw），放開時把 cqw 換回 EMU（`emu = pct / 100 × 12192000`）並 `htmx.ajax('POST', '/deck-layout/box', …)` 換掉 `#deck-preview` 內容，送出前把 `data-layout` 推進復原堆疊（上限 50）。
  - 吸附：邊緣距其他框的邊、投影片邊界或中線 < 1% 寬時對齊；按住 Alt 不吸附。
  - 方向鍵移動選取框 0.25% 寬，Shift 為 2%；放開按鍵後 300ms 存檔。
  - Ctrl+Z：從堆疊取出上一份，POST `/deck-layout/replace`。
  - 範圍切換「同類頁面／只有此頁」：預設依選取框的 `data-layer`（`page` → 只有此頁，否則同類頁面）。
  - 重疊：前端依各框矩形計算，重疊者加 `.dl-overlap`（紅框）；`data-issue` 有值者加 `.dl-issue`（紅框＋文字）。
  - 「套用」「還原全部」「刪除」「另存…」用 `<dialog>` 確認／輸入名稱（不用 `confirm()`/`prompt()`）；409 時在同一個 dialog 改成詢問覆寫。

- [ ] **Step 1: 測試**

```python
def test_downloads_tab_has_layout_editor_entry(client, web_done_run):
    page = client.get(f"/runs/{web_done_run}?ind=downloads").text
    assert "/static/deck-layout.js" in page and f"/runs/{web_done_run}/deck-editor/dept/" in page and "編輯版面" in page
```

- [ ] **Step 2:** 執行，預期 FAIL。
- [ ] **Step 3:** 實作 JS、CSS、模板。
- [ ] **Step 4:** 執行該測試，預期 PASS；再跑全套 `tests/`，預期除已知 flaky 的 `test_import_session.py` 外全 PASS。
- [ ] **Step 5: 瀏覽器實測**（用 run skill 啟動 app，claude-in-chrome 操作）：進入編輯模式；拖 FWCI 頁左表變寬（同類頁面）→ 翻到 Top1% 也變寬；改用「只有此頁」縮小 FWCI 標題 → 其他頁不變、該框顯示為單頁層；表格 −到 50% → 出現「字太小」紅框；Ctrl+Z 復原；另存「測試版」→ 還原全部 → 套用「測試版」恢復；切換到另一系所仍停在同一邏輯頁；下載 pptx 用 PowerPoint 或 python-pptx 確認位置與預覽一致。錄 GIF `deck_layout_editor.gif`。
- [ ] **Step 6:** Commit `feat(deck): 預覽上的版面編輯器`
