import io
import time
from threading import Event

import pytest
from pptx import Presentation
from sqlalchemy import select

from app.ai.service import AiError, SummaryDraft
from app.db.models import AiSummary, Result, Run
from tests.test_ai_service import FakeWriter

DEPT = "資訊管理學系"
STALE = "資料已更新，總結可能過時"


@pytest.fixture
def run_id(client, web_done_run):
    client.app.state.ai_jobs.writer_factory = lambda: FakeWriter()
    return web_done_run


def wait_job(client, run_id):
    jobs = client.app.state.ai_jobs
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        state = jobs.state(run_id)
        if state is not None and state.finished:
            return state
        time.sleep(0.02)
    raise AssertionError("AI job did not finish")


def generate(client, run_id):
    assert client.post(f"/runs/{run_id}/ai/generate", follow_redirects=False).status_code == 303
    return wait_job(client, run_id)


def slide_texts(content: bytes) -> list[str]:
    prs = Presentation(io.BytesIO(content))
    return ["\n".join(sh.text_frame.text for sh in s.shapes if sh.has_text_frame) for s in prs.slides]


def college_of(client, run_id):
    with client.app.state.session_factory() as s:
        return s.scalars(select(AiSummary.key).where(AiSummary.kind == "college")).first()


def test_ai_tab_lists_targets(client, run_id):
    html = client.get(f"/runs/{run_id}?ind=ai").text
    assert DEPT in html and "管理學院" in html and ">全部產生<" in html
    assert "自動（上一期，同年數、同師均分母）" in html


def test_generate_then_download_has_ai_page(client, run_id):
    generate(client, run_id)
    r = client.get(f"/runs/{run_id}/pptx/{DEPT}")
    assert r.status_code == 200
    assert "總結與建議" in slide_texts(r.content)[-1]


def test_stale_summary_not_in_download(client, run_id):
    generate(client, run_id)
    with client.app.state.session_factory() as s:
        result = s.scalars(select(Result).where(Result.run_id == run_id, Result.value.is_not(None))).first()
        result.value += 1
        s.commit()
    r = client.get(f"/runs/{run_id}/pptx/{DEPT}")
    assert r.status_code == 200
    assert all("總結與建議" not in t for t in slide_texts(r.content))
    assert STALE in client.get(f"/runs/{run_id}?ind=ai").text


def test_edit_is_used_in_download(client, run_id):
    generate(client, run_id)
    with client.app.state.session_factory() as s:
        sid = s.scalars(select(AiSummary.id).where(AiSummary.key == DEPT)).first()
    r = client.post(f"/runs/{run_id}/ai/summaries/{sid}", data={"summary": "人工改過的總結", "comparison": ""},
                    follow_redirects=False)
    assert r.status_code == 303
    last = slide_texts(client.get(f"/runs/{run_id}/pptx/{DEPT}").content)[-1]
    assert "人工改過的總結" in last
    assert "已修改" in client.get(f"/runs/{run_id}?ind=ai").text


def test_college_download_requires_summary(client, run_id):
    with client.app.state.session_factory() as s:
        from app.ai.service import targets
        college = next(k for kind, k in targets(s, s.get(Run, run_id)) if kind == "college")
    assert client.get(f"/runs/{run_id}/college-summary/{college}").status_code == 409
    assert client.get(f"/runs/{run_id}/college-summary.zip").status_code == 409
    generate(client, run_id)
    r = client.get(f"/runs/{run_id}/college-summary/{college}")
    assert r.status_code == 200 and "presentationml" in r.headers["content-type"]
    assert client.get(f"/runs/{run_id}/college-summary.zip").headers["content-type"] == "application/zip"


def test_baseline_override_marks_stale(client, run_id):
    factory = client.app.state.session_factory
    with factory() as s:
        run = s.get(Run, run_id)
        copies = []
        for back in (1, 2):   # 自動會挑較近的前一期；手動改選更早的那一期才算換了前期
            other = Run(**{c.name: getattr(run, c.name) for c in Run.__table__.columns if c.name not in ("id", "uid")})
            other.period_from, other.period_to = run.period_from - back, run.period_to - back
            s.add(other)
            copies.append(other)
        s.commit()
        other_id = copies[1].id
    generate(client, run_id)
    assert STALE not in client.get(f"/runs/{run_id}?ind=ai").text
    r = client.post(f"/runs/{run_id}/ai/baseline", data={"baseline": str(other_id)}, follow_redirects=False)
    assert r.status_code == 303
    assert STALE in client.get(f"/runs/{run_id}?ind=ai").text
    with factory() as s:
        assert s.get(Run, run_id).ai_baseline_run_id == other_id
    client.post(f"/runs/{run_id}/ai/baseline", data={"baseline": ""})
    with factory() as s:
        assert s.get(Run, run_id).ai_baseline_run_id is None


def test_missing_key_shows_message(client, web_done_run):
    run_id = web_done_run
    message = "尚未設定 Claude API Key，請到「設定」頁填寫"

    class NoKey:
        def write(self, system, payload):
            raise AiError(message)

    client.app.state.ai_jobs.writer_factory = lambda: NoKey()
    generate(client, run_id)
    assert message in client.get(f"/runs/{run_id}/ai/progress").text
    assert client.get(f"/runs/{run_id}/pptx/{DEPT}").status_code == 200


def test_routes_404_and_409(client, run_id):
    assert client.post("/runs/9999/ai/generate").status_code == 404
    assert client.get("/runs/9999/ai/progress").status_code == 404
    assert client.post(f"/runs/{run_id}/ai/summaries/9999", data={"summary": "x"}).status_code == 404
    assert client.post(f"/runs/{run_id}/ai/generate/dept/不存在").status_code == 404
    with client.app.state.session_factory() as s:
        s.get(Run, run_id).status = "running"
        s.commit()
    assert client.post(f"/runs/{run_id}/ai/generate").status_code == 409


def test_fresh_text_failure_does_not_break_download(client, run_id, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr("app.web.routes.runs.fresh_text", boom)
    assert client.get(f"/runs/{run_id}/pptx/{DEPT}").status_code == 200
    assert client.get(f"/runs/{run_id}/pptx.zip").status_code == 200


@pytest.mark.parametrize("value", ["", "   \n "])
def test_save_empty_summary_rejected(client, run_id, value):
    generate(client, run_id)
    with client.app.state.session_factory() as s:
        row = s.scalars(select(AiSummary)).first()
        sid, old = row.id, row.summary
    r = client.post(f"/runs/{run_id}/ai/summaries/{sid}", data={"summary": value}, follow_redirects=False)
    assert r.status_code == 400
    with client.app.state.session_factory() as s:
        assert s.get(AiSummary, sid).summary == old


def sel(kind, key):
    from urllib.parse import quote
    return f"sel={kind}:{quote(key)}"


def test_ai_tab_is_list_and_preview(client, run_id):
    generate(client, run_id)
    college = college_of(client, run_id)
    html = client.get(f"/runs/{run_id}?ind=ai").text
    # 左邊清單：學院在前、每一份都能點選；預設顯示學院的全院總結
    assert 'class="ai-list"' in html and html.index(sel("college", college)) < html.index(sel("dept", DEPT))
    assert f"{college}全院總結" in html
    html = client.get(f"/runs/{run_id}?ind=ai&{sel('dept', DEPT)}").text
    assert f"{DEPT}總結與建議" in html and 'class="ai-slide"' in html
    assert '<li>' in html.split('class="ai-slide"')[1]          # 條列顯示，不是文字框
    assert "※本頁由 AI 依系統數據統整" not in html.split('class="ai-slide"')[1].split('class="ai-actions"')[0]  # 網頁不放 AI 註記
    assert 'id="ai-edit"' in html and "hidden" in html.split('id="ai-edit"')[1][:40]   # 編輯框預設收起


def test_ungenerated_selection_offers_generate(client, run_id):
    html = client.get(f"/runs/{run_id}?ind=ai&{sel('dept', DEPT)}").text
    assert "尚未產生" in html and "產生這一份" in html and 'id="ai-edit"' not in html


def test_summary_refinement_keeps_context_until_restart(client, run_id, settings):
    from fastapi.testclient import TestClient

    from app.main import create_app

    generate(client, run_id)
    endpoint = f"/runs/{run_id}/ai/refine/dept/{DEPT}"
    page = f"/runs/{run_id}?ind=ai&{sel('dept', DEPT)}"
    html = client.get(page).text
    assert html.index("重新產生</button>") < html.index('name="instruction"')

    calls = []

    class Writer:
        def write(self, system, payload):
            calls.append(payload)
            return SummaryDraft(summary=f"微調版本 {len(calls)}", comparison=None)

    def refine(browser, instruction):
        browser.app.state.ai_jobs.writer_factory = Writer
        response = browser.post(endpoint, data={"instruction": instruction}, follow_redirects=False)
        assert response.status_code == 303
        assert sel("dept", DEPT) in response.headers["location"]
        assert not wait_job(browser, run_id).errors
        assert f"微調版本 {len(calls)}" in browser.get(page).text

    refine(client, "請縮短第一點")
    refine(client, "保留上一輪的語氣")
    assert f"本期摘要-{DEPT}" in str(calls[0])
    assert "微調版本 1" in str(calls[1])
    assert "請縮短第一點" in str(calls[1])
    assert "指標" in str(calls[1])

    college = college_of(client, run_id)
    assert f"本期摘要-{college}" in client.get(f"/runs/{run_id}?ind=ai").text
    with TestClient(create_app(settings)) as restarted:
        assert "微調版本 2" in restarted.get(page).text
        refine(restarted, "請把用詞改得更正式")
    assert "微調版本 2" in str(calls[2])
    assert "請縮短第一點" not in str(calls[2])
    assert "保留上一輪的語氣" not in str(calls[2])


def test_failed_summary_refinement_preserves_saved_text(client, run_id):
    generate(client, run_id)

    class Writer:
        def write(self, system, payload):
            raise AiError("模型拒絕產生這段文字")

    client.app.state.ai_jobs.writer_factory = Writer
    endpoint = f"/runs/{run_id}/ai/refine/dept/{DEPT}"
    assert client.post(endpoint, data={"instruction": "   "}).status_code == 400
    response = client.post(endpoint, data={"instruction": "縮短第一點"}, follow_redirects=False)
    assert response.status_code == 303
    assert wait_job(client, run_id).errors
    assert "模型拒絕產生這段文字" in client.get(f"/runs/{run_id}/ai/progress").text
    assert f"本期摘要-{DEPT}" in client.get(f"/runs/{run_id}?ind=ai&{sel('dept', DEPT)}").text


def test_summary_refreshes_when_refinement_finishes_during_render(client, run_id, monkeypatch):
    from app.web.routes import runs

    generate(client, run_id)
    captured_old_summary = Event()
    result_context = runs.result_context

    class Writer:
        def write(self, system, payload):
            assert captured_old_summary.wait(10)
            return SummaryDraft(summary="微調完成", comparison=None)

    def finish_after_reading_summary(*args):
        context = result_context(*args)
        captured_old_summary.set()
        assert not wait_job(client, run_id).errors
        return context

    client.app.state.ai_jobs.writer_factory = Writer
    monkeypatch.setattr(runs, "result_context", finish_after_reading_summary)
    response = client.post(f"/runs/{run_id}/ai/refine/dept/{DEPT}", data={"instruction": "縮短第一點"})
    assert f"本期摘要-{DEPT}" in response.text
    assert f'hx-get="/runs/{run_id}/ai/progress"' in response.text
    assert client.get(f"/runs/{run_id}/ai/progress").headers["HX-Refresh"] == "true"


def test_unknown_selection_falls_back_to_first(client, run_id):
    assert client.get(f"/runs/{run_id}?ind=ai&sel=dept:不存在").status_code == 200


def test_actions_return_to_the_same_selection(client, run_id):
    generate(client, run_id)
    with client.app.state.session_factory() as s:
        sid = s.scalars(select(AiSummary.id).where(AiSummary.key == DEPT)).first()
    r = client.post(f"/runs/{run_id}/ai/summaries/{sid}", data={"summary": "改過", "comparison": ""},
                    follow_redirects=False)
    assert sel("dept", DEPT) in r.headers["location"]
    client.app.state.ai_jobs.writer_factory = lambda: FakeWriter()
    r = client.post(f"/runs/{run_id}/ai/generate/dept/{DEPT}", follow_redirects=False)
    assert sel("dept", DEPT) in r.headers["location"]
    wait_job(client, run_id)


def test_no_baseline_note_is_not_repeated(client, run_id):
    generate(client, run_id)   # FakeWriter 的比較說明是「無前期資料可比較」，本系也沒有前期
    html = client.get(f"/runs/{run_id}?ind=ai&{sel('dept', DEPT)}").text
    assert html.split('class="ai-slide"')[1].split('class="ai-actions"')[0].count("無前期資料可比較") == 1


def test_baseline_options_show_date(client, run_id):
    factory = client.app.state.session_factory
    with factory() as s:
        run = s.get(Run, run_id)
        other = Run(**{c.name: getattr(run, c.name) for c in Run.__table__.columns if c.name not in ("id", "uid")})
        other.period_from, other.period_to = run.period_from - 1, run.period_to - 1
        s.add(other)
        s.commit()
        label = f"分析 #{other.id}（{other.period_from}–{other.period_to}，{other.created_at:%Y/%m/%d %H:%M}）"
    assert label in client.get(f"/runs/{run_id}?ind=ai").text


def test_same_period_run_cannot_be_chosen(client, run_id):
    factory = client.app.state.session_factory
    with factory() as s:
        run = s.get(Run, run_id)
        twin = Run(**{c.name: getattr(run, c.name) for c in Run.__table__.columns if c.name not in ("id", "uid")})
        s.add(twin)
        s.commit()
        twin_id = twin.id
    assert f'value="{twin_id}"' not in client.get(f"/runs/{run_id}?ind=ai").text
    assert client.post(f"/runs/{run_id}/ai/baseline", data={"baseline": str(twin_id)}).status_code == 400


def test_generate_uses_prompt_from_settings(client, run_id):
    """提示詞只在設定頁改；AI 分頁沒有提示框，產生時用設定裡存的。"""
    from app.db.settings_store import set_setting
    with client.app.state.session_factory() as s:
        set_setting(s, "ai_tone_prompt", "請用輕鬆口吻")
        s.commit()
    assert 'name="tone_prompt"' not in client.get(f"/runs/{run_id}?ind=ai").text
    seen = []

    class Recorder(FakeWriter):
        def write(self, system, payload):
            seen.append(system)
            return super().write(system, payload)

    client.app.state.ai_jobs.writer_factory = lambda: Recorder()
    r = client.post(f"/runs/{run_id}/ai/generate/dept/{DEPT}", follow_redirects=False)
    assert r.status_code == 303
    wait_job(client, run_id)
    assert seen and seen[0].startswith("請用輕鬆口吻")


def test_two_column_edit_and_red_text(client, run_id):
    generate(client, run_id)
    with client.app.state.session_factory() as s:
        sid = s.scalars(select(AiSummary.id).where(AiSummary.key == DEPT)).first()
    r = client.post(f"/runs/{run_id}/ai/summaries/{sid}",
                    data={"summary": "・Q1 **排名第一**", "challenges": "・台大領先", "comparison": "",
                          "rival_changes": "・政治逼近"}, follow_redirects=False)
    assert r.status_code == 303
    with client.app.state.session_factory() as s:
        row = s.get(AiSummary, sid)
        assert (row.challenges, row.rival_changes, row.comparison) == ("・台大領先", "・政治逼近", None)
    page = client.get(f"/runs/{run_id}?ind=ai&sel=dept:{DEPT}").text
    assert '<strong class="ai-red">排名第一</strong>' in page and "挑戰／機會" in page
    texts = slide_texts(client.get(f"/runs/{run_id}/pptx/{DEPT}").content)
    assert any("挑戰／機會" in t and "台大領先" in t for t in texts)


def test_college_zip_export_explains_missing_summary(client, run_id):
    import time

    url = f"/runs/{run_id}/exports/college"
    client.post(url)
    for _ in range(100):
        state = client.get(url).json()
        if state["error"] or state["ready"]:
            break
        time.sleep(0.05)
    assert state["error"] == "請先產生並確認全院總結" and not state["ready"]
    # 下載頁：沒有總結的學院不是下載連結，也不提供 zip 按鈕
    text = client.get(f"/runs/{run_id}?ind=downloads").text
    assert "/college-summary/" not in text and "exports/college" not in text and "AI 總結</a> 產生" in text
    generate(client, run_id)
    text = client.get(f"/runs/{run_id}?ind=downloads").text
    assert "/college-summary/" in text and f'data-export="/runs/{run_id}/exports/college"' in text


# ---- 圖表分析（圖片，不放進系所簡報） ----

def generate_charts(client, run_id, dept=DEPT):
    r = client.post(f"/runs/{run_id}/ai/charts/generate/{dept}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith(f"{sel('dept', dept)}&view=charts")
    return wait_job(client, run_id)


def charts_url(run_id, dept=DEPT):
    return f"/runs/{run_id}?ind=ai&{sel('dept', dept)}&view=charts"


def chart_row(client):
    from app.db.models import AiChartNote
    with client.app.state.session_factory() as s:
        return s.scalars(select(AiChartNote).where(AiChartNote.key == DEPT)).one()


def test_chart_view_is_a_tab_for_depts(client, run_id):
    html = client.get(f"/runs/{run_id}?ind=ai&{sel('dept', DEPT)}").text
    tabs = html.split('class="ai-views"')[1].split("</nav>")[0]
    assert "總結與建議" in tabs and "圖表分析" in tabs and "未產生" in tabs and "&view=charts" in tabs
    assert 'id="ai-charts"' not in html                         # 預設顯示總結，圖表在另一個分頁
    assert "全部產生圖表分析" in html.split('class="ai-toolbar"')[1].split("</div>")[0]
    section = client.get(charts_url(run_id)).text.split('id="ai-charts"')[1]
    assert "產生圖表分析" in section and "<svg" not in section and 'class="ai-slide"' not in section
    college = client.get(f"/runs/{run_id}?ind=ai&{sel('college', '管理學院')}&view=charts").text
    assert 'id="ai-charts"' not in college and 'class="ai-views"' not in college


def test_list_marks_depts_with_charts(client, run_id):
    assert 'class="ai-chip"' not in client.get(f"/runs/{run_id}?ind=ai").text
    generate_charts(client, run_id)
    html = client.get(f"/runs/{run_id}?ind=ai&{sel('dept', DEPT)}").text
    assert 'class="ai-chip"' in html and "已產生" in html.split('class="ai-views"')[1].split("</nav>")[0]


def test_generate_charts_shows_images_with_png_download(client, run_id):
    state = generate_charts(client, run_id)
    assert not state.errors
    section = client.get(charts_url(run_id)).text.split('id="ai-charts"')[1]
    assert section.count('class="ai-chart-svg"') >= 1 and 'data-png="' in section and "下載圖片" in section
    assert "total紅框重點" in section and "重新產生圖表分析" in section
    assert 'id="ai-chart-edit"' in section and "過時" not in section
    # AI 總結沒有因此產生，也不會被標成過時
    with client.app.state.session_factory() as s:
        assert s.scalars(select(AiSummary)).first() is None


def test_charts_not_in_dept_pptx_until_put(client, run_id):
    generate(client, run_id)
    generate_charts(client, run_id)
    texts = slide_texts(client.get(f"/runs/{run_id}/pptx/{DEPT}").content)
    assert not any("圖表說明" in t or "紅框重點" in t for t in texts)


def test_edit_charts_saves_notes_and_highlight(client, run_id):
    generate_charts(client, run_id)
    row = chart_row(client)
    r = client.post(f"/runs/{run_id}/ai/charts/{row.id}",
                    data={"notes_total": "・改過的說明\n\n第二點", "highlight_total": "人工重點"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("&view=charts")
    import json
    saved = chart_row(client)
    total = next(c for c in json.loads(saved.notes_json)["charts"] if c["indicator"] == "total")
    assert saved.edited and total["notes"] == ["改過的說明", "第二點"] and total["highlight"] == "人工重點"
    others = [c for c in json.loads(saved.notes_json)["charts"] if c["indicator"] != "total"]
    assert all(c["highlight"] for c in others)                  # 沒送出的欄位維持原樣
    assert "人工重點" in client.get(charts_url(run_id)).text


def test_stale_charts_show_notice(client, run_id):
    generate_charts(client, run_id)
    from app.db.models import AiChartNote
    with client.app.state.session_factory() as s:
        s.get(AiChartNote, chart_row(client).id).input_hash = "old"
        s.commit()
    section = client.get(charts_url(run_id)).text.split('id="ai-charts"')[1]
    assert "圖表說明可能過時" in section and "<svg" in section


def test_chart_routes_404(client, run_id):
    assert client.post(f"/runs/{run_id}/ai/charts/generate/不存在的系").status_code == 404
    assert client.post(f"/runs/{run_id}/ai/charts/99999", data={}).status_code == 404


def test_generate_all_charts(client, run_id):
    assert client.post(f"/runs/{run_id}/ai/charts/generate", follow_redirects=False).status_code == 303
    state = wait_job(client, run_id)
    assert state.total >= 1 and not state.errors


# ---- 把圖表放進簡報（瀏覽器轉 PNG 上傳） ----

def tiny_png(color=(255, 0, 0)) -> str:
    """測試用的 16:9 小 PNG（base64 data URL）。"""
    import base64
    import struct
    import zlib
    w, h = 16, 9
    raw = b"".join(b"\x00" + bytes(color) * w for _ in range(h))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode()


def put_images(client, run_id, row, n=2, style="line"):
    return client.post(f"/runs/{run_id}/ai/charts/{row.id}/deck-images",
                       json={"style": style, "images": [{"title": f"圖{i}", "png": tiny_png()} for i in range(n)]})


def test_chart_page_offers_put_into_deck(client, run_id):
    generate_charts(client, run_id)
    section = client.get(charts_url(run_id)).text.split('id="ai-charts"')[1]
    assert "把圖表放進簡報" in section and "data-deck-upload=" in section and "系所簡報目前不含這些圖表" in section


def test_put_images_then_dept_pptx_has_picture_pages(client, run_id):
    generate(client, run_id)
    generate_charts(client, run_id)
    row = chart_row(client)
    r = put_images(client, run_id, row, n=3)
    assert r.status_code == 200 and r.json() == {"ok": True, "count": 3}
    section = client.get(charts_url(run_id)).text.split('id="ai-charts"')[1]
    assert "已放進系所簡報：3 張（逐年趨勢為折線圖" in section and "重新把圖表放進簡報" in section and "從簡報移除" in section
    prs = Presentation(io.BytesIO(client.get(f"/runs/{run_id}/pptx/{DEPT}").content))
    slides = list(prs.slides)
    pics = [i for i, s in enumerate(slides) if any(sh.shape_type == 13 for sh in s.shapes)]
    assert len(pics) == 3 and pics == list(range(len(slides) - 3, len(slides)))   # 插在最後（總結與建議之後）
    texts = slide_texts(client.get(f"/runs/{run_id}/pptx/{DEPT}").content)
    assert any("總結與建議" in t for t in texts)
    pic = next(sh for sh in slides[pics[0]].shapes if sh.shape_type == 13)
    assert abs(pic.width / pic.height - 16 / 9) < 0.01 and pic.top + pic.height < 6420000   # 16:9，在頁尾細線上方


def test_put_again_replaces_and_remove_clears(client, run_id):
    generate_charts(client, run_id)
    row = chart_row(client)
    put_images(client, run_id, row, n=3)
    put_images(client, run_id, row, n=1, style="bar")
    assert "已放進系所簡報：1 張（逐年趨勢為長條圖" in client.get(charts_url(run_id)).text
    texts = slide_texts(client.get(f"/runs/{run_id}/pptx/{DEPT}").content)
    assert any("總結與建議" in t for t in texts)          # 只有圖片、沒有 AI 總結時目錄也列出這一章
    r = client.post(f"/runs/{run_id}/ai/charts/{row.id}/deck-images/remove", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("&view=charts")
    prs = Presentation(io.BytesIO(client.get(f"/runs/{run_id}/pptx/{DEPT}").content))
    assert not any(sh.shape_type == 13 for s in prs.slides for sh in s.shapes)


def test_editing_notes_after_putting_marks_images_stale(client, run_id):
    generate_charts(client, run_id)
    row = chart_row(client)
    put_images(client, run_id, row)
    assert "請重新放進簡報" not in client.get(charts_url(run_id)).text
    client.post(f"/runs/{run_id}/ai/charts/{row.id}", data={"notes_total": "改過的說明"})
    assert "請重新放進簡報" in client.get(charts_url(run_id)).text


@pytest.mark.parametrize("body", [
    {"style": "line", "images": [{"title": "x", "png": "data:image/png;base64,bm90IGEgcG5n"}]},   # 不是 PNG
    {"style": "line", "images": [{"title": "x", "png": "%%%"}]},
    {"style": "pie", "images": [{"title": "x", "png": None}]},
    {"style": "line", "images": []},
    {"style": "line"},
])
def test_bad_uploads_rejected(client, run_id, body):
    generate_charts(client, run_id)
    row = chart_row(client)
    if body.get("images") and body["images"][0]["png"] is None:
        body["images"][0]["png"] = tiny_png()
    r = client.post(f"/runs/{run_id}/ai/charts/{row.id}/deck-images", json=body)
    assert r.status_code == 400 and r.json()["ok"] is False and r.json()["error"]
    with client.app.state.session_factory() as s:
        from app.db.models import AiChartImage
        assert s.scalars(select(AiChartImage)).first() is None


def test_put_images_unknown_note_404(client, run_id):
    assert client.post(f"/runs/{run_id}/ai/charts/999/deck-images", json={}).status_code == 404


def test_deleting_run_removes_images(client, run_id):
    generate_charts(client, run_id)
    put_images(client, run_id, chart_row(client))
    client.post(f"/runs/{run_id}/delete")
    with client.app.state.session_factory() as s:
        from app.db.models import AiChartImage
        assert s.scalars(select(AiChartImage)).first() is None


def test_preview_shows_picture_pages(client, run_id):
    from app.reports.pptx_report import ReportBuilder
    from app.reports.slide_preview import deck_preview
    generate_charts(client, run_id)
    put_images(client, run_id, chart_row(client), n=1)
    with client.app.state.session_factory() as s:
        prs = ReportBuilder(s, run_id, DEPT).compose()
    last = deck_preview(prs)[-1]
    assert any(i["kind"] == "image" and i["src"].startswith("data:image/png;base64,") for i in last.items)


def test_baseline_period_sits_beside_compare_heading(client, run_id):
    factory = client.app.state.session_factory
    with factory() as s:
        run = s.get(Run, run_id)
        other = Run(**{c.name: getattr(run, c.name) for c in Run.__table__.columns if c.name not in ("id", "uid")})
        other.period_from, other.period_to = run.period_from - 1, run.period_to - 1
        s.add(other)
        s.commit()
        period = f"{other.period_from}–{other.period_to}"
    generate(client, run_id)
    slide = client.get(f"/runs/{run_id}?ind=ai&sel=dept:{DEPT}").text.split('class="ai-slide"')[1].split('class="ai-actions"')[0]
    top, compare = slide.split('class="ai-sub"')
    heading = compare.split("</h3>")[0]
    assert f"前期：{period}" in heading and "分析 #" not in heading and "計算基準" not in heading   # 只寫年份
    assert period not in top                                # 大標題下不再重複


def test_baseline_options_mark_different_length(client, run_id):
    factory = client.app.state.session_factory
    with factory() as s:
        run = s.get(Run, run_id)
        for shift, years in ((1, 0), (1, 2)):   # 同年數的前一期、少 2 年的前一期
            other = Run(**{c.name: getattr(run, c.name) for c in Run.__table__.columns if c.name not in ("id", "uid")})
            other.period_from, other.period_to = run.period_from - shift + years, run.period_to - shift
            s.add(other)
        s.commit()
    html = client.get(f"/runs/{run_id}?ind=ai").text
    select_html = html.split('id="ai-baseline"')[1].split("</select>")[0]
    options = [o for o in select_html.split("<option")[1:] if 'value=""' not in o]
    assert len(options) == 2
    assert sum("年數不同" in o for o in options) == 1
    assert "自動（上一期，同年數、同師均分母）" in select_html


def test_college_compare_heading_shows_baseline_years(client, run_id):
    factory = client.app.state.session_factory
    with factory() as s:
        run = s.get(Run, run_id)
        other = Run(**{c.name: getattr(run, c.name) for c in Run.__table__.columns if c.name not in ("id", "uid")})
        other.period_from, other.period_to = run.period_from - 1, run.period_to - 1
        s.add(other)
        s.commit()
        period = f"{other.period_from}–{other.period_to}"
    generate(client, run_id)
    college = college_of(client, run_id)
    slide = client.get(f"/runs/{run_id}?ind=ai&sel=college:{college}").text.split('class="ai-slide"')[1]
    heading = slide.split('class="ai-sub"')[1].split("</h3>")[0]
    assert f"前期：{period}" in heading


def test_compare_section_hidden_without_baseline(client, run_id):
    """找不到前期時不顯示「與前期比較」：過時總結裡舊的比較文字不會和「無前期資料」並排。"""
    generate(client, run_id)   # FakeWriter 一律寫了比較說明，本系也沒有前期
    college = college_of(client, run_id)
    for sel_ in (f"dept:{DEPT}", f"college:{college}"):
        slide = client.get(f"/runs/{run_id}?ind=ai&sel={sel_}").text.split('class="ai-slide"')[1].split('class="ai-actions"')[0]
        assert 'class="ai-sub"' not in slide, sel_
        assert slide.count("無前期資料可比較") == 1, sel_


def test_baseline_options_mark_different_denominator(client, run_id):
    import json
    factory = client.app.state.session_factory
    with factory() as s:
        run = s.get(Run, run_id)
        other = Run(**{c.name: getattr(run, c.name) for c in Run.__table__.columns if c.name not in ("id", "uid")})
        other.period_from, other.period_to = run.period_from - 1, run.period_to - 1
        scope = json.loads(other.scope_json)
        scope["publication_teacher_years"] = not run.uses_teacher_years
        other.scope_json = json.dumps(scope)
        s.add(other)
        s.commit()
    select_html = client.get(f"/runs/{run_id}?ind=ai").text.split('id="ai-baseline"')[1].split("</select>")[0]
    option = [o for o in select_html.split("<option")[1:] if 'value=""' not in o][0]
    assert "師均分母不同" in option and "年數不同" not in option
