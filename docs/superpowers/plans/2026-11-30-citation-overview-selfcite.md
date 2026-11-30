# Citation Overview 排除自我引用 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 設定頁「排除自我引用方式」新增 Scopus Citation Overview（exclude-self）選項，多 Key 時只把它的請求送給有權限的 Key。

**Architecture:** Citation Overview 成為 client 路由中獨立的一支 API（`citation_overview`）；某組 Key 回 403 就記為無權限、改送其他 Key。
新模組以 25 篇一批查詢含／不含自我引用兩次，相減得每篇自我引用數，介面與 `InSetSelfCitations.count` 相同，executor 沿用既有扣除流程。

**Tech Stack:** Python 3、httpx、FastAPI + Jinja、SQLAlchemy、pytest + pytest-asyncio + respx。

**Spec:** `docs/superpowers/specs/2026-11-30-citation-overview-selfcite-design.md`

## Global Constraints

- 新策略 id 為 `scopus_co_exclude_self`；不可重用已移除的 `scopus_citation_overview`（舊分析仍顯示「（已移除）」）。
- 被引數來源維持 SciVal；自我引用數 = Citation Overview 含自引總數 − 排除自引總數（每篇，下限 0）。
- 每次請求最多 25 個 scopus_id；`date` = `{period_from}-{今年}`；每篇總數 = `pcc + rangeCount + lcc`。
- 回應以每筆 `citeInfo` 的 `dc:identifier`（去掉 `SCOPUS_ID:`）對應論文，不依順序。
- Citation Overview 每秒上限 3.0（`API_MAX_RATE["citation_overview"]`）。
- 「無權限」只對 `citation_overview` 生效；Scopus／SciVal／Abstract 的 403 行為不變。
- 執行測試：`build/venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --basetemp <scratchpad>/pt`；不可對專案 `.venv` 執行 uv。
- 介面文字用繁體中文，不加多餘的說明標籤。

## Review Focus

- 負載平衡開啟、第 1 組無權限：第一個請求可能先送到第 1 組，回 403 後要改送第 2 組且單位不失敗，之後不再送第 1 組 → Task 1 `test_co_denied_key_falls_through_and_is_not_reused`。
- 單一 Key 優先（負載平衡關閉）：第 1 組永遠先被選中，仍要落到第 2 組 → Task 1 `test_co_single_key_first_skips_denied_key`。
- 唯一有權限的 Key 額度用完、其餘都是無權限：等待重置的分支不可因 `_exhausted` 缺少無權限 Key 而 KeyError → Task 1 `test_co_exhausted_with_denied_others_reports_quota`。
- 單位內沒有被引用過的論文：不送任何 Citation Overview 請求 → Task 2 `test_co_skips_uncited_papers`。
- Citation Overview 回應少了某篇（Scopus 無此論文）：該篇自我引用數視為 0，不報錯 → Task 2 `test_co_missing_paper_counts_zero`。

---

### Task 1: Citation Overview 獨立路由與無權限 Key

**Files:**
- Modify: `app/elsevier/quota.py`（`API_LABELS`、`SHORT_LABELS`、`api_of`）
- Modify: `app/elsevier/client.py`（`API_MAX_RATE`、`ElsevierClient.__init__`、`_pick_key`、`_request`、`check_connection`）
- Test: `tests/test_multi_api_key.py`

**Interfaces:**
- Produces:
  - `api_of("/content/abstract/citations") == "citation_overview"`（`/content/abstract/scopus_id/...` 仍為 `"abstract"`）
  - `API_LABELS["citation_overview"] == "Scopus Citation Overview API"`、`SHORT_LABELS["citation_overview"] == "Citation Overview"`
  - `app/elsevier/client.py` 常數 `CITATION_OVERVIEW_PATH = "/content/abstract/citations"`、`PER_KEY_ENTITLEMENT = {"citation_overview"}`
  - `ElsevierClient._denied: set[tuple[str, int]]`
  - `ElsevierClient.check_connection(*, include_abstract: bool = False, citation_overview: bool = False) -> ConnectionStatus`
  - 所有 Key 皆無權限時拋 `ElsevierError(403, False, "沒有任何一組 API Key 開通 Scopus Citation Overview API")`

- [ ] **Step 1: 寫失敗測試**（`CO = r".*/content/abstract/citations.*"`，`CO_PATH = "/content/abstract/citations"`，`denied()` 回 `httpx.Response(403, headers={"X-ELS-Status": "AUTHENTICATION_ERROR - Requestor configuration settings insufficient for access to this resource."})`）

```python
def test_citation_overview_is_its_own_api():
    assert api_of("/content/abstract/citations") == "citation_overview"
    assert api_of("/content/abstract/scopus_id/1") == "abstract"

async def test_co_denied_key_falls_through_and_is_not_reused(respx_mock):
    def handler(request):
        return denied() if request.headers["X-ELS-APIKey"] == "key1" else httpx.Response(200, json={"ok": 1})
    route = respx_mock.get(url__regex=CO).mock(side_effect=handler)
    c = make(["key1", "key2"])
    for _ in range(4):
        assert await c.get_json(CO_PATH, {"scopus_id": "1"}, use_cache=False) == {"ok": 1}
    used = [call.request.headers["X-ELS-APIKey"] for call in route.calls]
    assert used.count("key1") <= 1 and used.count("key2") == 4

async def test_co_single_key_first_skips_denied_key(respx_mock):
    # 同上 handler；ElsevierClient(["key1","key2"], load_balance=False, backoff_base=0, rate_per_sec=1000)
    # 兩次請求 → key1 只出現 1 次，兩次都成功

async def test_co_denied_on_every_key_raises(respx_mock):
    respx_mock.get(url__regex=CO).mock(return_value=denied())
    with pytest.raises(ElsevierError) as e:
        await make(["key1", "key2"]).get_json(CO_PATH, {}, use_cache=False)
    assert e.value.status == 403 and not e.value.retryable and "Citation Overview" in e.value.message

async def test_co_exhausted_with_denied_others_reports_quota(respx_mock):
    # key1 → denied()，key2 → exhausted()；wait_for_quota_reset 為 False
    # 預期 ElsevierError，message 含「額度已用完」，不可是 KeyError

async def test_scopus_403_still_not_marked_denied(respx_mock):
    respx_mock.get(url__regex=SCOPUS).mock(return_value=httpx.Response(403))
    c = make(["key1", "key2"])
    with pytest.raises(ElsevierError) as e:
        await c.get_json(SCOPUS_PATH, {}, use_cache=False)
    assert e.value.status == 403 and not c._denied

async def test_check_connection_citation_overview_needs_one_entitled_key(respx_mock):
    # Scopus、SciVal 回 200；CO：key1 denied、key2 200 → ok 為 True，且 ("citation_overview", 0) in c._denied
    # CO 兩組都 denied → ok 為 False，message 含「Citation Overview」
```

- [ ] **Step 2: 執行確認失敗** — `... -m pytest tests/test_multi_api_key.py -k "co_ or citation_overview or scopus_403" -q`，預期 FAIL（`api_of` 回 `"abstract"`）。

- [ ] **Step 3: 實作**
  - `api_of`：先判斷 `path.startswith("/content/abstract/citations")`，再判斷 `/content/abstract`。
  - `API_MAX_RATE` 加 `"citation_overview": 3.0`。
  - `_pick_key` 跳過 `(api, i) in self._denied`。
  - `_request`：回 403 且 `api in PER_KEY_ENTITLEMENT` 且 `key is None` 時，加入 `_denied` 後 `continue`（不計重試次數）。
    `index is None` 時：若該 API 的每組 Key 都在 `_denied` → 拋上述 403 錯誤；否則 `reset` 只取未被拒絕、且在 `_exhausted` 中的 Key。
  - `check_connection(citation_overview=True)`：原有檢查之後，逐組以 `key=index` 查 `CITATION_OVERVIEW_PATH`，參數 `{"scopus_id": CHECK_PUBLICATION, "date": "2021-2021"}`；
    403 的 Key 加入 `_denied`，至少一組 200 即通過，否則加上錯誤「沒有任何一組 API Key 開通 Scopus Citation Overview API」。連不上（status None）沿用既有處理。

- [ ] **Step 4: 執行 `tests/test_multi_api_key.py tests/test_elsevier_client.py tests/test_rate_limit.py` 全部通過**

- [ ] **Step 5: Commit** — `feat(elsevier): route Citation Overview only to entitled keys`

---

### Task 2: Citation Overview 自我引用計算與策略選項

**Files:**
- Create: `app/elsevier/citation_overview.py`
- Modify: `app/elsevier/selfcite.py`（新欄位、新策略）
- Modify: `app/web/routes/settings.py`（`SELF_CITATION_CHOICES`）
- Test: `tests/test_citation_overview.py`（新）、`tests/test_web_settings.py`

**Interfaces:**
- Consumes: Task 1 的 `CITATION_OVERVIEW_PATH`；`ElsevierClient.get_json`。
- Produces:
  - `parse_totals(data: dict) -> dict[str, int]`：scopus_id → `pcc + rangeCount + lcc`
  - `class CitationOverviewSelfCitations(client: ElsevierClient, *, year_from: int, year_to: int, use_cache: bool = True)`
    - `async count(ids: list[str], citations: dict[str, int | None], *, query: str | None = None) -> dict[str, int]`（只列出 > 0 的）
    - 屬性 `client`、`refs_total = 0`、`refs_done = 0`、`searches = 0`（供首頁 `_selfcite_detail` 讀取）
    - `BATCH = 25`
  - `SelfCitationStrategy` 新欄位 `citation_overview: bool = False`，新屬性 `excludes -> bool`（`in_set or citation_overview`）
  - `STRATEGIES["scopus_co_exclude_self"]`：`in_set=False, citation_overview=True`，
    label `"排除自我引用：Scopus Citation Overview（引用與被引論文有任一共同作者即排除）"`

- [ ] **Step 1: 寫失敗測試**（fixtures：`load("citation_overview_include.json")`、`load("citation_overview_exclude.json")`，以 respx 依 `citation` 參數有無回傳）

```python
def test_parse_totals_uses_identifier_not_order():
    assert parse_totals(load("citation_overview_include.json")) == {
        "105027084342": 3, "105002293075": 7, "85188522837": 22}

async def test_co_self_citations_are_include_minus_exclude(respx_mock):
    # 3 篇 citations 皆 > 0 → {"105002293075": 3, "85188522837": 6}
    # 每個請求 params: date == "2021-2026"、scopus_id 為逗號分隔；排除那次有 citation == "exclude-self"

async def test_co_batches_25_ids(respx_mock):
    # 60 篇被引論文 → 含／排除各 3 次請求（25+25+10），共 6 次

async def test_co_skips_uncited_papers(respx_mock):
    # citations 全為 0 或 None → 回傳 {}，route.call_count == 0

async def test_co_missing_paper_counts_zero(respx_mock):
    # 請求 4 篇，回應只含 fixture 的 3 篇 → 第 4 篇不在結果中，不拋錯

def test_new_strategy_registered_and_removed_one_unchanged():
    s = get_strategy("scopus_co_exclude_self")
    assert s.excludes and s.citation_overview and not s.in_set
    assert get_strategy("scopus_citation_overview").label.endswith("（已移除）")
    assert not get_strategy("none").excludes and get_strategy("scival_pubset").excludes
```

`tests/test_web_settings.py` 加：POST `self_citation_strategy=scopus_co_exclude_self` 後設定值為此 id，設定頁含該選項文字。

- [ ] **Step 2: 執行確認失敗** — `... -m pytest tests/test_citation_overview.py tests/test_web_settings.py -q`，預期 ImportError／斷言失敗。

- [ ] **Step 3: 實作** `citation_overview.py`：只查 `citations` > 0 的論文；每批 25 篇以 `asyncio.gather` 同時送出含／排除兩次 `get_json(CITATION_OVERVIEW_PATH, {...}, use_cache=self.use_cache)`；
  自我引用 = `max(include - exclude, 0)`，缺任一邊視為 0。`selfcite.py` 新欄位與策略、`settings.py` 選項文字 `"排除自我引用：Scopus Citation Overview（任一共同作者）"`。

- [ ] **Step 4: 執行 `tests/test_citation_overview.py tests/test_web_settings.py tests/test_runs_service.py` 通過**

- [ ] **Step 5: Commit** — `feat(selfcite): add Scopus Citation Overview exclude-self strategy`

---

### Task 3: 接上分析流程、開始前檢查與說明文字

**Files:**
- Modify: `app/runs/executor.py`（`_write_notes`、`execute_run` 建立排除物件處）
- Modify: `app/web/dashboard.py:134`（`in_set` → `excludes`）
- Modify: `app/reports/provenance.py:325-327`（扣除說明依策略）
- Modify: `app/web/routes/runs.py`（`_launch` 的連線檢查）
- Test: `tests/run_helpers.py`（`FakeElsevier` 加 Citation Overview 處理）、`tests/test_runs_executor.py`、`tests/test_web_runs_new.py`、`tests/test_dashboard.py`

**Interfaces:**
- Consumes: Task 1 `check_connection(citation_overview=...)`；Task 2 `CitationOverviewSelfCitations`、`SelfCitationStrategy.excludes/citation_overview`。
- Produces: `FakeElsevier.co_self: dict[str, int]`（scopus_id → 自我引用數；排除請求回 SciVal 被引數減此值，含自引請求回 SciVal 被引數）、`FakeElsevier.co_status: int | None`。

- [ ] **Step 1: 寫失敗測試**

```python
async def test_citation_overview_strategy_subtracts_self_citations(session, session_factory, respx_mock):
    set_setting(session, "self_citation_strategy", "scopus_co_exclude_self")
    run = make_run(session)
    fake = FakeElsevier(co_self={<某篇被引論文>: 2}); fake.install(respx_mock)
    await execute_run(run.id, session_factory, fake_client())
    # 該篇 metrics_json: self_citations == 2，citations == SciVal 值 − 2
    # 沒有任何 Abstract Retrieval 請求（fake.abstract_calls == []）
    notes = json.loads(session.get(Run, run.id).notes_json)
    assert "Citation Overview" in notes["source"] and "Abstract Retrieval" not in notes["source"]
    assert notes["self_citation"].startswith("排除自我引用：Scopus Citation Overview")

async def test_citation_overview_denied_fails_unit_with_selfcite_prefix(...):
    # co_status=403 → 各單位 status == "failed"，error 以 "排除自我引用：" 開頭且含「Citation Overview」

def test_launch_refuses_when_no_key_has_citation_overview(...):
    # 策略為 scopus_co_exclude_self，CO 回 403 → /runs/new 回 400，頁面含「Citation Overview」，未建立分析

def test_selfcite_stage_shown_for_citation_overview(...):
    # 策略為 scopus_co_exclude_self 時，_selfcite_stage 不顯示「設定為不排除」
```

provenance：策略為 Citation Overview 時說明為 `（已扣除自我引用 N 次）`，in-set 維持 `（已扣除組內互引 N 次）`（加一個斷言到既有 provenance 測試）。

- [ ] **Step 2: 執行確認失敗** — `... -m pytest tests/test_runs_executor.py tests/test_web_runs_new.py tests/test_dashboard.py tests/test_provenance.py -q`

- [ ] **Step 3: 實作**
  - executor：`if not strategy.excludes: in_set = None`；`elif strategy.citation_overview: in_set = CitationOverviewSelfCitations(client, year_from=run.period_from, year_to=date.today().year, use_cache=use_cache)`；其餘不變（`wait_for_quota_reset`、live 照舊）。
    在 `with session_factory()` 區塊內先記下 `period_from`。
  - `_write_notes` 資料來源：in_set 加 Abstract Retrieval；citation_overview 加 `"、Scopus Citation Overview API"`。
  - `_launch`：`check_connection(citation_overview=get_strategy(usable_strategy_id(get_setting(session, "self_citation_strategy"))).citation_overview)`。
  - dashboard、provenance 依上。

- [ ] **Step 4: 執行完整測試** — `build/venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --basetemp <scratchpad>/pt`，全部通過（`tests/test_import_session.py` 已知偶發失敗，單獨重跑通過即可）。

- [ ] **Step 5: 以第 2 組 Key 實測** — 設定改為新策略，對中央財金（unit 26）重新抓取一次，確認自我引用數與 Task 2 fixture 的 3 篇一致（105002293075 → 3、85188522837 → 6），首頁 Citation Overview 額度有紀錄。

- [ ] **Step 6: Commit** — `feat(runs): exclude self-citations via Citation Overview`
