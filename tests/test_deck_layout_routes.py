from io import BytesIO

from pptx import Presentation

from app.db.settings_store import get_setting, set_setting

DEPT = "資訊管理學系"


def editor(client, run_id, query=""):
    return client.get(f"/runs/{run_id}/deck-editor/dept/{DEPT}{query}")


def saved(client):
    return setting(client, "deck_layout")


def setting(client, key):
    with client.app.state.session_factory() as s:
        return get_setting(s, key)


def test_edit_fragment_has_boxes_and_pages(client, web_done_run):
    r = editor(client, web_done_run, "?page=fwci")
    assert r.status_code == 200
    assert 'data-role="indicator/left_table"' in r.text and 'data-role="common/title"' in r.text
    assert 'data-layer="default"' in r.text and r.text.count('class="deck-slide"') == 1
    assert 'data-page="fwci"' in r.text and 'data-page-type="indicator"' in r.text
    assert 'data-role="common/subtitle"' in r.text
    toc = editor(client, web_done_run, "?page=toc").text
    assert 'data-role="toc/body"' in toc and 'data-role="common/subtitle"' not in toc   # 目錄沒有副標


def test_edit_page_falls_back_when_page_missing(client, web_done_run):
    r = editor(client, web_done_run, "?page=funding&part=3")
    assert r.status_code == 200 and 'data-page="toc"' in r.text
    r = editor(client, web_done_run, "?page=summary&part=3")
    assert 'data-page="summary"' in r.text and 'data-part="0"' in r.text


def test_edit_fragment_marks_issue(client, web_done_run):
    with client.app.state.session_factory() as s:
        set_setting(s, "deck_layout", {"types": {"indicator": {"left_table": {
            "x": 380000, "y": 1830000, "w": 600000, "h": 300000}}}})
    r = editor(client, web_done_run, "?page=top1")
    assert 'data-issue="放不下"' in r.text and 'data-layer="type"' in r.text


def test_edit_fragment_404_for_unknown_dept(client, web_done_run):
    assert client.get(f"/runs/{web_done_run}/deck-editor/dept/不存在").status_code == 404
    assert client.get(f"/runs/{web_done_run}/deck-editor/nope/{DEPT}").status_code == 404
