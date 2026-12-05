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


FORM = dict(deck="dept", name=DEPT, page="fwci", part="0")


def test_update_box_type_and_page_scope(client, web_done_run):
    f = dict(FORM, run_id=web_done_run, page_type="indicator", role="left_table",
             x=400000, y=1900000, w=5000000, h=3000000)
    r = client.post("/deck-layout/box", data=dict(f, scope="page"))
    assert r.status_code == 200 and 'data-layer="page"' in r.text
    assert saved(client)["pages"]["fwci"]["indicator/left_table"]["w"] == 5000000
    client.post("/deck-layout/box", data=dict(f, scope="type", w=4000000))
    s = saved(client)
    assert s["types"]["indicator"]["left_table"]["w"] == 4000000 and "pages" not in s


def test_update_rejects_unknown_role(client, web_done_run):
    r = client.post("/deck-layout/box", data=dict(FORM, run_id=web_done_run, page_type="indicator", role="nope",
                                                  scope="type", x=0, y=0, w=1, h=1))
    assert r.status_code == 400 and saved(client) == {}


def test_update_clamps_out_of_range(client, web_done_run):
    client.post("/deck-layout/box", data=dict(FORM, run_id=web_done_run, page_type="common", role="title",
                                              scope="type", x=-999, y=99999999, w=0, h=0))
    b = saved(client)["types"]["common"]["title"]
    assert b["x"] == 0 and b["w"] == 180000 and b["y"] + b["h"] <= 6858000


def test_font_reset_and_replace(client, web_done_run):
    base = dict(FORM, run_id=web_done_run)
    client.post("/deck-layout/font", data=dict(base, kind="body", pct=130))
    assert saved(client)["fonts"] == {"body": 130}
    client.post("/deck-layout/box", data=dict(base, page_type="indicator", role="notes", scope="type",
                                              x=1, y=1, w=300000, h=300000))
    client.post("/deck-layout/reset", data=dict(base, page_type="indicator", role="notes"))
    assert saved(client) == {"fonts": {"body": 130}}
    client.post("/deck-layout/replace", data=dict(base, layout="{}"))
    assert saved(client) == {}
    assert client.post("/deck-layout/replace", data=dict(base, layout="not json")).status_code == 400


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
    assert "（已修改）" in editor(client, web_done_run).text
    assert client.post("/deck-layout/presets/save", data=dict(base, preset_name="主管版", overwrite="1")).status_code == 200
    assert setting(client, "deck_layout_presets") == {"主管版": {"fonts": {"table": 90}}}
    assert client.post("/deck-layout/presets/apply", data=dict(base, preset_name="沒有")).status_code == 404
    client.post("/deck-layout/presets/delete", data=dict(base, preset_name="主管版"))
    assert setting(client, "deck_layout_presets") == {} and setting(client, "deck_layout_preset") == ""


def test_layout_reaches_download(client, web_done_run):
    client.post("/deck-layout/box", data=dict(FORM, run_id=web_done_run, page_type="common", role="title",
                                              scope="type", x=1000000, y=500000, w=9000000, h=530000))
    p = Presentation(BytesIO(client.get(f"/runs/{web_done_run}/pptx/{DEPT}").content))
    assert p.slides[3].shapes.title.left == 1000000


def test_downloads_tab_has_layout_editor_entry(client, web_done_run):
    page = client.get(f"/runs/{web_done_run}?ind=downloads").text
    assert "/static/deck-layout.js" in page and 'deck-edit-toggle' in page and "編輯版面" in page
    assert client.get("/static/deck-layout.js").status_code == 200


def test_hide_and_restore_element(client, web_done_run):
    base = dict(FORM, run_id=web_done_run, page_type="indicator", role="notes")
    r = client.post("/deck-layout/hide", data=dict(base, scope="type", hidden="1"))
    assert r.status_code == 200
    assert 'data-role="indicator/notes"' not in r.text and 'data-restore="indicator/notes"' in r.text
    assert "資料註腳" in r.text
    assert saved(client)["types"]["indicator"]["notes"]["hidden"] is True
    r = client.post("/deck-layout/hide", data=dict(base, hidden="0"))
    assert 'data-role="indicator/notes"' in r.text and 'data-restore=' not in r.text
    assert saved(client) == {}


def test_hide_only_this_page_then_restore_that_layer(client, web_done_run):
    base = dict(FORM, run_id=web_done_run, page_type="common", role="subtitle")
    client.post("/deck-layout/hide", data=dict(base, scope="page", hidden="1"))
    assert 'data-role="common/subtitle"' in editor(client, web_done_run, "?page=top1").text
    client.post("/deck-layout/hide", data=dict(base, hidden="0"))
    assert saved(client) == {}
