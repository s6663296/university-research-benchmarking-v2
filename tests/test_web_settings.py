from datetime import datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

SCOPUS = r".*/content/search/scopus.*"
SCIVAL = r".*/analytics/scival/.*"
ABSTRACT = r".*/content/abstract/scopus_id/\d+.*"


@pytest.fixture
def keyed_client(tmp_path):
    s = Settings(_env_file=None, elsevier_api_key="abcdefgh1234", data_dir=tmp_path, env_path=tmp_path / ".env")
    with TestClient(create_app(s)) as c:
        yield c


def form(client, **overrides):
    """取出設定頁目前的值，套上修改後送出。"""
    data = {
        "rate_per_sec": "3.0", "max_retries": "3", "backoff_base_sec": "1.0", "timeout_sec": "60",
        "cache_days": "1", "anomaly_change_threshold": "0.3",
        "max_concurrency": "4", "rate_limit_retries": "8", "max_backoff_sec": "120",
        "teacher_column": "total", "self_citation_strategy": "none",
        "rank_highlight_top": "2",
    }
    data.update(overrides)
    return client.post("/settings", data=data)


def test_settings_page_never_shows_full_key(keyed_client):
    r = keyed_client.get("/settings")
    assert r.status_code == 200
    assert "1234" in r.text and "abcdefgh" not in r.text


def test_post_settings_updates_values(client):
    r = form(client, timeout_sec="45")
    assert r.status_code == 200
    assert 'value="45"' in client.get("/settings").text


def test_settings_page_has_no_name_tables(client):
    text = client.get("/settings").text
    assert "學校對照" not in text and "簡稱" not in text


def test_post_rejects_invalid_number(client):
    r = form(client, rate_per_sec="-1", timeout_sec="45")
    assert r.status_code == 400
    assert "每秒請求數" in r.text
    assert 'value="60"' in client.get("/settings").text


def test_save_api_key_writes_env(keyed_client, tmp_path):
    keyed_client.post("/settings/api-keys/delete", data={"index": "0"})
    keyed_client.post("/settings/api-keys/add", data={"api_key": "newkey9999"})
    assert "ELSEVIER_API_KEY=newkey9999" in (tmp_path / ".env").read_text(encoding="utf-8")
    assert "9999" in keyed_client.get("/settings").text


def test_status_without_key(client):
    r = client.get("/status")
    assert "尚未設定 API Key" in r.text


def test_status_unreachable(keyed_client, respx_mock):
    respx_mock.get(url__regex=SCOPUS).mock(side_effect=httpx.ConnectError("x"))
    assert "無法連線" in keyed_client.get("/status").text


def quota_headers(limit, remaining):
    return {"X-RateLimit-Limit": str(limit), "X-RateLimit-Remaining": str(remaining),
            "X-RateLimit-Reset": str(int((datetime.now() + timedelta(days=7)).timestamp()))}


def test_status_check_shows_each_api_quota(keyed_client, respx_mock):
    respx_mock.get(url__regex=SCOPUS).mock(return_value=httpx.Response(200, json={}, headers=quota_headers(20000, 19876)))
    respx_mock.get(url__regex=SCIVAL).mock(return_value=httpx.Response(200, json={}, headers=quota_headers(5000, 3700)))
    respx_mock.get(url__regex=ABSTRACT).mock(return_value=httpx.Response(200, json={}, headers=quota_headers(10000, 9876)))
    text = keyed_client.get("/status").text
    assert "連線正常" in text
    assert "Scopus Search API" in text and "19,876" in text and "20,000" in text
    assert "Scopus Abstract Retrieval API" in text and "9,876" in text and "10,000" in text
    assert "SciVal API" in text and "3,700" in text and "5,000" in text


def test_quota_panel_uses_saved_values_without_requests(keyed_client, respx_mock):
    route = respx_mock.get(url__regex=SCOPUS)
    abstract = respx_mock.get(url__regex=ABSTRACT).mock(return_value=httpx.Response(200, json={}, headers=quota_headers(10000, 9876)))
    assert "尚無額度資料" in keyed_client.get("/status/panel").text
    respx_mock.get(url__regex=SCIVAL).mock(return_value=httpx.Response(200, json={}, headers=quota_headers(5000, 3700)))
    route.mock(return_value=httpx.Response(200, json={}, headers=quota_headers(20000, 19876)))
    keyed_client.get("/status")
    text = keyed_client.get("/status/panel").text
    assert "19,876" in text and "3,700" in text and "9,876" in text
    assert abstract.call_count == 1
    assert route.call_count == 1  # 只有按「檢查連線」那次


def test_quota_panel_marks_past_reset_until_checked(keyed_client, respx_mock):
    from app.elsevier.quota import Quota, QuotaStore

    store = QuotaStore(keyed_client.app.state.session_factory)
    store.record("abstract", Quota(10000, 99, datetime.now() - timedelta(days=4)))
    text = keyed_client.get("/status/panel").text
    assert "本期額度待查" in text and "quota-bar" not in text
    assert not respx_mock.calls


def test_status_updates_other_quotas_when_search_is_denied(keyed_client, respx_mock):
    respx_mock.get(url__regex=SCOPUS).mock(return_value=httpx.Response(403))
    respx_mock.get(url__regex=SCIVAL).mock(return_value=httpx.Response(200, json={}, headers=quota_headers(5000, 3700)))
    respx_mock.get(url__regex=ABSTRACT).mock(return_value=httpx.Response(200, json={}, headers=quota_headers(10000, 9876)))
    text = keyed_client.get("/status").text
    assert "9,876" in text and "3,700" in text and "連線正常" not in text


def test_home_card_loads_saved_quota_and_checks(client):
    text = client.get("/").text
    assert 'hx-get="/status/panel"' in text and 'hx-get="/status"' in text and "檢查連線</button>" in text


def add_refs(client, *sids):
    from app.db.models import REFS_ENDPOINT
    from app.elsevier.cache import ApiCache

    cache = ApiCache(client.app.state.session_factory)
    for sid in sids:
        cache.put(f"refs:{sid}", REFS_ENDPOINT, {"refs": ["85000000001"]})
    cache.put("other", "/content/search/scopus", {"search-results": {}})


def test_reset_clears_data_key_and_settings(client, tmp_path, web_done_run):
    from sqlalchemy import func, select

    from app.db.models import REFS_ENDPOINT, ApiCache, AppSetting, Base

    form(client, timeout_sec="45")
    client.post("/settings/api-keys/add", data={"api_key": "newkey9999"})
    (tmp_path / "exports" / str(web_done_run)).mkdir(parents=True, exist_ok=True)
    (tmp_path / ".env").write_text((tmp_path / ".env").read_text(encoding="utf-8") + "PORT=9000\n", encoding="utf-8")

    add_refs(client, "1", "2")

    r = client.post("/settings/reset", follow_redirects=True)

    assert r.status_code == 200 and "所有資料已清除" in r.text
    with client.app.state.session_factory() as s:
        for table in Base.metadata.sorted_tables:
            if table.name != ApiCache.__tablename__:
                assert s.scalar(select(func.count()).select_from(table)) == 0, table.name
        # 參考文獻快取保留，其他 API 快取刪除
        assert set(s.scalars(select(ApiCache.endpoint))) == {REFS_ENDPOINT}
        assert s.scalar(select(func.count()).select_from(ApiCache)) == 2
        assert s.get(AppSetting, "timeout_sec") is None
    assert 'value="60"' in r.text  # 回到預設值
    env = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "ELSEVIER_API_KEY=\n" in env and "PORT=9000" in env
    assert not (tmp_path / "exports").exists()
    assert client.app.state.settings.elsevier_api_key == ""
    assert "尚未設定 API Key" in r.text


def test_reset_refused_while_run_is_fetching(client):
    manager = client.app.state.run_manager
    manager.any_running = lambda: True
    r = client.post("/settings/reset")
    assert r.status_code == 409


def test_refs_cache_shown_and_cleared_separately(client):
    from sqlalchemy import select

    from app.db.models import ApiCache

    assert "已存 0 篇" in client.get("/settings").text
    add_refs(client, "1", "2", "3")
    assert "已存 3 篇" in client.get("/settings").text

    r = client.post("/settings/refs-cache/clear", follow_redirects=True)

    assert r.status_code == 200 and "已清除 3 篇論文的參考文獻快取" in r.text and "已存 0 篇" in r.text
    with client.app.state.session_factory() as s:
        assert list(s.scalars(select(ApiCache.key))) == ["other"]   # 其他快取不受影響


def test_refs_cache_clear_refused_while_run_is_fetching(client):
    client.app.state.run_manager.any_running = lambda: True
    assert client.post("/settings/refs-cache/clear").status_code == 409


def test_reset_refused_while_ai_job_runs(client):
    client.app.state.ai_jobs.any_running = lambda: True
    assert client.post("/settings/reset").status_code == 409


def test_save_ai_key_masks_and_writes_env(keyed_client, tmp_path):
    keyed_client.post("/settings/ai-key", data={"ai_key": "sk-ant-secret7777"})
    assert "ANTHROPIC_API_KEY=sk-ant-secret7777" in (tmp_path / ".env").read_text(encoding="utf-8")
    text = keyed_client.get("/settings").text
    # 和 Elsevier API Key 同樣的遮罩：保留前後各 4 碼
    assert "sk-a********7777" in text and "secret" not in text
    keyed_client.post("/settings/reset")
    assert "ANTHROPIC_API_KEY=\n" in (tmp_path / ".env").read_text(encoding="utf-8")
    assert keyed_client.app.state.settings.anthropic_api_key == ""


def test_ai_key_shown_like_elsevier_keys_with_delete(keyed_client, tmp_path):
    text = keyed_client.get("/settings").text
    assert "尚未設定 Claude API Key" in text
    keyed_client.post("/settings/ai-key", data={"ai_key": "sk-ant-first1111"})
    keyed_client.post("/settings/ai-key", data={"ai_key": "sk-ant-second2222"})   # 新的取代舊的
    text = keyed_client.get("/settings").text
    assert "sk-a********2222" in text and "1111" not in text
    assert 'action="/settings/ai-key/delete"' in text and 'class="api-keys"' in text
    keyed_client.post("/settings/ai-key/delete")
    assert "ANTHROPIC_API_KEY=\n" in (tmp_path / ".env").read_text(encoding="utf-8")
    assert keyed_client.app.state.settings.anthropic_api_key == ""
    assert "尚未設定 Claude API Key" in keyed_client.get("/settings").text


def test_blank_ai_key_keeps_existing(keyed_client):
    keyed_client.post("/settings/ai-key", data={"ai_key": "sk-ant-keep3333"})
    keyed_client.post("/settings/ai-key", data={"ai_key": "  "})
    assert keyed_client.app.state.settings.anthropic_api_key == "sk-ant-keep3333"


def test_save_ai_options(client):
    from app.ai.prompts import DEFAULT_TONE
    from app.db.settings_store import get_setting

    client.post("/settings/ai", data={"ai_model": "claude-sonnet-5-5", "ai_tone_prompt": "自訂語氣"})
    with client.app.state.session_factory() as s:
        assert get_setting(s, "ai_model") == "claude-sonnet-5-5"
        assert get_setting(s, "ai_tone_prompt") == "自訂語氣"
    client.post("/settings/ai", data={"ai_model": "", "ai_tone_prompt": "  "})
    with client.app.state.session_factory() as s:
        assert get_setting(s, "ai_model") == "claude-sonnet-5-5"
        assert get_setting(s, "ai_tone_prompt") == DEFAULT_TONE
        assert get_setting(s, "ai_effort") == "medium"
    client.post("/settings/ai", data={"ai_model": "", "ai_effort": "high", "ai_tone_prompt": ""})
    with client.app.state.session_factory() as s:
        assert get_setting(s, "ai_effort") == "high"
    assert '<option value="high" selected>高</option>' in client.get("/settings").text
    client.post("/settings/ai", data={"ai_model": "", "ai_effort": "bogus", "ai_tone_prompt": ""})
    with client.app.state.session_factory() as s:
        assert get_setting(s, "ai_effort") == "medium"


def test_ai_model_field_plain_input_without_key(client):
    text = client.get("/settings").text
    assert 'id="ai_model"' in text and "/settings/ai-models" not in text


def test_ai_model_list_loaded_when_key_set(keyed_client, monkeypatch):
    from app.web.routes import settings as routes

    keyed_client.post("/settings/ai-key", data={"ai_key": "sk-ant-list1111"})
    assert 'hx-get="/settings/ai-models"' in keyed_client.get("/settings").text
    seen = []
    monkeypatch.setattr(routes, "list_models",
                        lambda key: seen.append(key) or [("claude-opus-5-5", "Claude Opus 5.5"),
                                                         ("claude-sonnet-5-5", "Claude Sonnet 5.5")])
    text = keyed_client.get("/settings/ai-models").text
    assert seen == ["sk-ant-list1111"]
    assert "<select" in text and '<option value="claude-sonnet-5-5" selected>Claude Sonnet 5.5</option>' in text


def test_ai_model_list_keeps_unlisted_current_model(keyed_client, monkeypatch):
    from app.web.routes import settings as routes

    keyed_client.post("/settings/ai-key", data={"ai_key": "sk-ant-list2222"})
    keyed_client.post("/settings/ai", data={"ai_model": "claude-custom-x", "ai_tone_prompt": ""})
    monkeypatch.setattr(routes, "list_models", lambda key: [("claude-opus-5-5", "Claude Opus 5.5")])
    text = keyed_client.get("/settings/ai-models").text
    assert '<option value="claude-custom-x" selected>' in text


def test_ai_model_list_error_falls_back_to_text_input(keyed_client, monkeypatch):
    from app.ai.service import AiError
    from app.web.routes import settings as routes

    keyed_client.post("/settings/ai-key", data={"ai_key": "sk-ant-bad3333"})

    def boom(key):
        raise AiError("Claude API Key 無效")

    monkeypatch.setattr(routes, "list_models", boom)
    text = keyed_client.get("/settings/ai-models").text
    assert 'type="text"' in text and "hx-get" not in text and "Claude API Key 無效" in text


def test_list_models_maps_sdk_models():
    from types import SimpleNamespace

    from app.ai.claude import list_models

    fake = SimpleNamespace(models=SimpleNamespace(
        list=lambda **kw: [SimpleNamespace(id="claude-opus-5-5", display_name="Claude Opus 5.5")]))
    assert list_models("k", client=fake) == [("claude-opus-5-5", "Claude Opus 5.5")]


def test_home_quota_panel_polls_saved_values_only_while_running(client, web_done_run):
    """分析中額度已從每次 API 回應的標頭存檔，面板定時重讀存檔即可，不多打 API。"""
    from app.db.models import Run

    quota_div = lambda: client.get("/").text.split('id="api-quota"')[1].split(">")[0]
    assert 'hx-trigger="load"' in quota_div()
    with client.app.state.session_factory() as s:
        s.get(Run, web_done_run).status = "running"
        s.commit()
    client.app.state.run_manager.is_running = lambda run_id: True
    assert 'hx-trigger="load, every 2s"' in quota_div()


def test_citation_overview_strategy_can_be_saved(client):
    from app.db.settings_store import get_setting

    assert "Scopus Citation Overview" in client.get("/settings").text
    assert form(client, self_citation_strategy="scopus_co_exclude_self").status_code == 200
    with client.app.state.session_factory() as s:
        assert get_setting(s, "self_citation_strategy") == "scopus_co_exclude_self"


def test_merged_strategy_shows_as_its_replacement(client):
    # 抓全部論文參考文獻的選項已併入 REF() 篩選：舊設定顯示為併入的選項，不能再存
    from app.db.settings_store import set_setting

    with client.app.state.session_factory() as s:
        set_setting(s, "self_citation_strategy", "scival_pubset")
        s.commit()
    html = client.get("/settings").text
    assert "抓全部論文的參考文獻" not in html
    assert '<option value="scival_pubset_ref" selected' in html
    assert form(client, self_citation_strategy="scival_pubset").status_code == 400
