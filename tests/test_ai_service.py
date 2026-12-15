import asyncio
import json
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from sqlalchemy import select

from app.ai import service
from app.ai.claude import ClaudeWriter
from app.ai.inputs import dept_input, input_hash
from app.ai.jobs import AiJobManager
from app.ai.prompts import DEFAULT_TONE, system_prompt
from app.ai.service import AiError, SummaryDraft
from app.db.models import AiSummary, Result

DEPT = "資訊管理學系"


class FakeWriter:
    def __init__(self, fail_on=None, summary="本期摘要"):
        self.calls = []
        self.fail_on = fail_on or set()
        self.summary = summary

    def write(self, system, payload):
        self.calls.append((system, payload))
        key = payload["系所"] if isinstance(payload["系所"], str) else payload["學院"]
        if key in self.fail_on:
            raise AiError("模型拒絕產生這段文字")
        return SummaryDraft(summary=f"{self.summary}-{key}", comparison="無前期資料可比較")

    def write_charts(self, system, payload):
        """每個指標一則說明與重點；另附一個資料中沒有的指標（應被丟掉）與前期說明（沒有前期時應被丟掉）。"""
        self.calls.append((system, payload))
        if payload["系所"] in self.fail_on:
            raise AiError("模型拒絕產生這段文字")
        charts = [{"indicator": e["代號"], "notes": [f"・{e['名稱']}說明**重點**", "第二點"],
                   "highlight": f"{e['代號']}紅框重點"} for e in payload["逐年趨勢"]]
        charts.append({"indicator": "unknown", "notes": ["x"], "highlight": None})
        return {"charts": charts, "period": {"notes": ["兩期說明"], "highlights": ["兩期重點"]}}


def rows(session):
    session.expire_all()
    return list(session.scalars(select(AiSummary)))


async def test_generate_saves_row(session, done_run):
    row = service.generate(session, done_run, "dept", DEPT, FakeWriter(), DEFAULT_TONE, "claude-opus-5-5")
    saved = rows(session)
    assert len(saved) == 1 and saved[0].id == row.id
    assert saved[0].input_hash == input_hash(dept_input(session, done_run, DEPT))
    assert saved[0].edited is False and saved[0].model == "claude-opus-5-5"
    assert saved[0].summary == f"本期摘要-{DEPT}"


async def test_system_prompt_has_tone_and_rules(session, done_run):
    writer = FakeWriter()
    service.generate(session, done_run, "dept", DEPT, writer, "自訂語氣XYZ", "m")
    system, payload = writer.calls[0]
    assert "自訂語氣XYZ" in system and "只能引用提供的數字" in system
    assert "待人工確認" in system and "只談這個系所" in system
    assert "self_changes 與 rival_changes 都回傳 null" in system and "比較基準不同" in system
    assert "名次在前的學校" in system and "**" in system
    assert payload["系所"] == DEPT
    assert "只談這個系所" not in system_prompt("college", "x")


async def test_error_keeps_previous_row(session, done_run):
    service.generate(session, done_run, "dept", DEPT, FakeWriter(), DEFAULT_TONE, "m")
    with pytest.raises(AiError):
        service.generate(session, done_run, "dept", DEPT, FakeWriter(fail_on={DEPT}, summary="新"), DEFAULT_TONE, "m")
    saved = rows(session)
    assert len(saved) == 1 and saved[0].summary == f"本期摘要-{DEPT}"


async def test_regenerate_replaces_and_clears_edit(session, done_run):
    first = service.generate(session, done_run, "dept", DEPT, FakeWriter(), DEFAULT_TONE, "m")
    service.save_edit(session, first.id, "改過", None)
    service.generate(session, done_run, "dept", DEPT, FakeWriter(summary="新"), DEFAULT_TONE, "m")
    saved = rows(session)
    assert len(saved) == 1 and saved[0].summary.startswith("新") and saved[0].edited is False


async def test_edit_then_data_change_is_stale(session, done_run):
    row = service.generate(session, done_run, "dept", DEPT, FakeWriter(), DEFAULT_TONE, "m")
    service.save_edit(session, row.id, "人工修改", "比較說明")
    draft = service.fresh_text(session, done_run, "dept", DEPT)
    assert draft == SummaryDraft("人工修改", "比較說明")
    result = session.scalars(select(Result).where(Result.run_id == done_run.id, Result.value.is_not(None))).first()
    result.value = result.value + 1
    session.commit()
    assert service.fresh_text(session, done_run, "dept", DEPT) is None
    saved = rows(session)
    assert len(saved) == 1 and saved[0].edited is True


async def test_targets_depts_then_colleges(session, done_run):
    t = service.targets(session, done_run)
    assert t[0] == ("dept", DEPT)
    assert len(t) >= 2 and all(k == "college" for k, _ in t[1:])


async def test_job_continues_after_one_failure(session, session_factory, done_run):
    writer = FakeWriter(fail_on={DEPT})
    manager = AiJobManager(session_factory, lambda: writer)
    assert manager.state(done_run.id) is None
    assert manager.start(done_run.id) is True
    await manager.tasks[done_run.id]
    state = manager.state(done_run.id)
    targets = service.targets(session, done_run)
    assert state.finished and state.total == len(targets) == state.done
    assert list(state.errors) == [("dept", DEPT)]
    assert state.errors[("dept", DEPT)] == "模型拒絕產生這段文字"
    saved = {(r.kind, r.key) for r in rows(session)}
    assert saved == set(targets) - {("dept", DEPT)}


async def test_job_only_one_target_and_no_double_start(session, session_factory, done_run):
    writer = FakeWriter()
    manager = AiJobManager(session_factory, lambda: writer)
    assert manager.start(done_run.id, only=("dept", DEPT)) is True
    assert manager.start(done_run.id) is False
    await manager.tasks[done_run.id]
    assert [(r.kind, r.key) for r in rows(session)] == [("dept", DEPT)]
    assert manager.state(done_run.id).total == 1


async def test_job_reports_writer_factory_failure(session, session_factory, done_run, caplog):
    def broken():
        raise RuntimeError("boom")

    manager = AiJobManager(session_factory, broken)
    manager.start(done_run.id)
    await manager.tasks[done_run.id]
    state = manager.state(done_run.id)
    targets = service.targets(session, done_run)
    assert state.finished and state.done == state.total == len(targets)
    assert set(state.errors) == set(targets)
    assert all(m == "產生時發生未預期的錯誤" for m in state.errors.values())
    assert "boom" in caplog.text and rows(session) == []


def fake_client(create):
    return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))


def response(text="", stop_reason="end_turn"):
    usage = SimpleNamespace(input_tokens=100, cache_creation_input_tokens=None, cache_read_input_tokens=20, output_tokens=5)
    return SimpleNamespace(stop_reason=stop_reason, content=[SimpleNamespace(type="text", text=text)], usage=usage)


def status_error(cls, status):
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls("x", response=httpx.Response(status, request=req), body=None)


def test_claude_writer_maps_errors():
    def raising(exc):
        def create(**kw):
            raise exc
        return create

    cases = [
        (status_error(anthropic.AuthenticationError, 401), "Claude API Key 無效"),
        (status_error(anthropic.RateLimitError, 429), "Claude 額度或速率已達上限，請稍後再試"),
        (anthropic.APIConnectionError(request=httpx.Request("POST", "https://x")), "無法連線到 Claude，請檢查網路"),
        (status_error(anthropic.InternalServerError, 500), "Claude 服務錯誤（500）"),
    ]
    for exc, message in cases:
        with pytest.raises(AiError) as e:
            ClaudeWriter("key", "m", client=fake_client(raising(exc))).write("s", {})
        assert e.value.message == message
    with pytest.raises(AiError) as e:
        ClaudeWriter("key", "m", client=fake_client(lambda **kw: response(stop_reason="refusal"))).write("s", {})
    assert e.value.message == "模型拒絕產生這段文字"


def test_claude_writer_counts_tokens_even_on_refusal():
    writer = ClaudeWriter("key", "m", client=fake_client(lambda **kw: response(stop_reason="refusal")))
    with pytest.raises(AiError):
        writer.write("s", {})
    assert writer.tokens == 125


async def test_job_adds_claude_tokens_to_run_usage(session, session_factory, done_run):
    done_run.api_usage_json = json.dumps({"scopus": 3})
    session.commit()
    writer = FakeWriter(fail_on={DEPT})
    writer.tokens = 0
    real_write = writer.write

    def write(system, payload):
        writer.tokens += 10
        return real_write(system, payload)

    writer.write = write
    manager = AiJobManager(session_factory, lambda: writer)
    manager.start(done_run.id)
    await manager.tasks[done_run.id]
    session.expire_all()
    n = len(service.targets(session, done_run))
    assert json.loads(done_run.api_usage_json) == {"scopus": 3, "claude": 10 * n}  # 失敗的那筆也計入


def test_claude_writer_missing_key_does_not_call_client():
    called = []
    writer = ClaudeWriter("", "m", client=fake_client(lambda **kw: called.append(kw)))
    with pytest.raises(AiError) as e:
        writer.write("s", {})
    assert e.value.message == "尚未設定 Claude API Key，請到「設定」頁填寫" and not called


def test_claude_writer_parses_output_and_sends_expected_request():
    seen = {}

    def create(**kw):
        seen.update(kw)
        return response(json.dumps({"strengths": ["整體穩定"], "challenges": ["被台大超越"],
                                    "self_changes": None, "rival_changes": None}, ensure_ascii=False))

    draft = ClaudeWriter("key", "claude-test", client=fake_client(create)).write("系統", {"系所": "資管"})
    assert draft == SummaryDraft("・整體穩定", None, challenges="・被台大超越")
    assert seen["model"] == "claude-test" and seen["system"] == "系統"
    assert "temperature" not in seen and "thinking" not in seen
    assert seen["output_config"]["effort"] == "medium"
    assert seen["output_config"]["format"]["type"] == "json_schema"
    assert seen["fallbacks"] == "default" and seen["betas"] == ["server-side-fallback-2026-07-01"]
    assert "資管" in seen["messages"][0]["content"]
    ClaudeWriter("key", "m", client=fake_client(create), effort="xhigh").write("s", {})
    assert seen["output_config"]["effort"] == "xhigh"


def test_claude_writer_asks_for_bullets_and_joins_them():
    seen = {}

    def create(**kw):
        seen.update(kw)
        return response(json.dumps({"strengths": ["Q1 師均**排名第一**", "・國際合著成長平緩"],
                                    "challenges": ["**台大**領先 0.05", "* 政治逼近"],
                                    "self_changes": ["- FWCI 由 1.10 提升至 1.20"],
                                    "rival_changes": ["・台大成長 +50.00%"]}, ensure_ascii=False))

    draft = ClaudeWriter("key", "m", client=fake_client(create)).write("s", {})
    assert draft == SummaryDraft("・Q1 師均**排名第一**\n・國際合著成長平緩", "・FWCI 由 1.10 提升至 1.20",
                                 challenges="・**台大**領先 0.05\n・政治逼近", rival_changes="・台大成長 +50.00%")
    props = seen["output_config"]["format"]["schema"]["properties"]
    bullets = {"type": "array", "items": {"type": "string"}}
    assert props["strengths"] == props["challenges"] == bullets
    assert props["self_changes"] == props["rival_changes"] == {"anyOf": [bullets, {"type": "null"}]}


def test_claude_writer_empty_comparison_list_is_none():
    draft = ClaudeWriter("key", "m", client=fake_client(
        lambda **kw: response(json.dumps({"strengths": ["整體穩定"], "challenges": ["無"],
                                          "self_changes": [], "rival_changes": []}, ensure_ascii=False)))).write("s", {})
    assert draft == SummaryDraft("・整體穩定", None, challenges="・無")


def test_system_prompt_requires_short_bullets():
    dept, college = system_prompt("dept", DEFAULT_TONE), system_prompt("college", DEFAULT_TONE)
    for text in (dept, college):
        assert "條列" in text and "45" in text and "開場白" in text
    assert "3 至 4 點" in dept and "4 至 5 點" in college
    # 語氣欄被使用者清空或改寫時，簡報格式規則仍在
    assert "條列" in system_prompt("dept", "請正式一點")


async def test_fresh_text_reports_baseline(session, done_run):
    row = service.generate(session, done_run, "dept", DEPT, FakeWriter(), DEFAULT_TONE, "m")
    assert service.fresh_text(session, done_run, "dept", DEPT).has_baseline is False
    row.baseline_run_id = 99
    session.commit()
    assert service.fresh_text(session, done_run, "dept", DEPT).has_baseline is True


async def test_any_running_tracks_tasks(session_factory):
    manager = AiJobManager(session_factory, lambda: FakeWriter())
    assert manager.any_running() is False
    task = asyncio.create_task(asyncio.sleep(10))
    manager.tasks[1] = task
    assert manager.any_running() is True
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert manager.any_running() is False


def test_legacy_default_tone_maps_to_new_default(session):
    from app.ai.prompts import LEGACY_TONES
    from app.db.settings_store import get_setting, set_setting
    set_setting(session, "ai_tone_prompt", LEGACY_TONES[0])
    assert get_setting(session, "ai_tone_prompt") == DEFAULT_TONE
    set_setting(session, "ai_tone_prompt", "自訂語氣")
    assert get_setting(session, "ai_tone_prompt") == "自訂語氣"


async def test_fresh_text_gives_baseline_period(session, done_run):
    row = service.generate(session, done_run, "dept", DEPT, FakeWriter(), DEFAULT_TONE, "m")
    row.baseline_run_id = done_run.id
    session.commit()
    period = f"{done_run.period_from}-{done_run.period_to}"
    assert service.fresh_text(session, done_run, "dept", DEPT).baseline_period == period
    row.baseline_run_id = 99          # 前期分析已被刪除：不知道期間，但仍算有前期
    session.commit()
    draft = service.fresh_text(session, done_run, "dept", DEPT)
    assert draft.has_baseline is True and draft.baseline_period is None
