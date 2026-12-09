import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config import Settings
from app.db.models import Result, Run, RunUnit
from app.db.settings_store import set_setting
from app.main import create_app
from tests.elsevier_fixtures import SCOPUS_URL
from tests.funding_builder import sample_funding
from tests.mapping_builder import sample_mapping
from tests.moe_builder import sample_moe
from tests.run_helpers import FakeElsevier

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
FORM = {"year_from": "2021", "year_to": "2025", "ncu_depts": ["資訊管理學系"],
        "comparisons": ["benchmark", "college"], "schools": ["台大", "政治"], "academic_year": "114",
        "force_refresh": "1"}


@pytest.fixture
def seeded(tmp_path):
    s = Settings(_env_file=None, elsevier_api_key="testkey", data_dir=tmp_path, env_path=tmp_path / ".env")
    with TestClient(create_app(s)) as c:
        with c.app.state.session_factory() as session:   # 模擬伺服器不限速；預設每秒 3 次會讓逐篇查參考文獻超過等待時間
            set_setting(session, "rate_per_sec", 1000.0)
        c.post("/mapping", files={"file": ("m.xlsx", sample_mapping(), XLSX)})
        c.post("/teachers/import", files={"file": ("moe.xlsx", sample_moe(range(110, 115)), XLSX)})
        c.post("/funding/import", files={"file": ("f.xlsx", sample_funding(), XLSX)})
        yield c


def run_count(client):
    with client.app.state.session_factory() as s:
        return s.scalar(select(func.count()).select_from(Run))


def latest_run_id(client):
    with client.app.state.session_factory() as s:
        return s.scalar(select(func.max(Run.id)))


def wait_done(client, run_id, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        with client.app.state.session_factory() as s:
            if s.get(Run, run_id).status in ("done", "failed"):
                return s.get(Run, run_id).status
        time.sleep(0.05)
    raise AssertionError("分析沒有在時間內完成")


def checked(text: str, value: str) -> bool:
    """勾選框是否預設勾選（屬性順序不固定，以該 input 標籤判斷）。"""
    import re
    tag = re.search(rf'<input[^>]*value="{re.escape(value)}"[^>]*>', text)
    assert tag, value
    return " checked" in tag.group(0)


def test_new_run_defaults(seeded):
    text = seeded.get("/runs/new").text
    assert 'name="year_from" value="2021"' in text and 'name="year_to" value="2025"' in text
    strip = text.split('<ol id="teacher-years"', 1)[1].split("</ol>", 1)[0]
    assert strip.count("<li>") == 5 and "missing" not in strip and "<li>110</li>" in strip
    # 對標學校表格：每個系所在 mapping 有對應的學校才有勾選框，預設全部勾選
    assert checked(text, "資訊管理學系::台大") and checked(text, "資訊管理學系::政治")
    assert checked(text, "財務金融學系::台大") and 'value="財務金融學系::政治"' not in text
    # 院內比較：預設納入整個學院
    assert checked(text, "管理學院::會計研究所")


def test_new_run_omits_connection_panel_and_reuse_link(seeded):
    text = seeded.get('/runs/new').text
    assert 'API 連線狀態' not in text
    assert '沿用上一版設定' not in text
    assert 'name="year_from"' in text


def test_new_run_marks_period_without_imported_teacher_years(seeded, monkeypatch):
    monkeypatch.setattr("app.web.routes.runs.default_period", lambda today: (2021, 2024))
    seeded.post("/teachers/import", files={"file": ("114.xlsx", sample_moe((114,)), XLSX)})
    text = seeded.get("/runs/new").text
    strip = text.split('<ol id="teacher-years"', 1)[1].split("</ol>", 1)[0]
    assert strip.count('class="missing"') == 4 and "<li>" not in strip
    assert 'id="teacher-year-options" class="notice run-period-missing">' in text


def test_missing_teacher_years_require_explicit_confirmation_before_api(seeded, respx_mock):
    seeded.post("/teachers/import", files={"file": ("114.xlsx", sample_moe((114,)), XLSX)})
    FakeElsevier().install(respx_mock)
    response = seeded.post("/runs", data=FORM, follow_redirects=False)
    assert response.status_code == 400
    assert "110、111、112、113 學年度教師數尚未匯入" in response.text
    assert 'href="/teachers">補匯教師數</a>' in response.text
    assert len(respx_mock.calls) == 0 and run_count(seeded) == 0

    response = seeded.post("/runs", data={**FORM, "allow_missing_teacher_years": "1"}, follow_redirects=False)
    assert response.status_code == 303
    run_id = latest_run_id(seeded)
    assert wait_done(seeded, run_id) == "done"
    with seeded.app.state.session_factory() as session:
        results = session.scalars(select(Result).where(Result.run_id == run_id)).all()
    counts = [r for r in results if r.indicator_id == "total"]
    assert any(r.raw and r.raw > 0 for r in counts)
    assert all(r.value is None and r.rank is None for r in counts)
    assert any(r.indicator_id == "fwci" and r.value is not None for r in results)


def run_queries(client, run_id):
    with client.app.state.session_factory() as s:
        return [ru.query for ru in s.scalars(select(RunUnit).where(RunUnit.run_id == run_id))]


def test_create_college_selects_all_depts(seeded, respx_mock):
    FakeElsevier().install(respx_mock)
    seeded.post("/runs", data={**FORM, "ncu_depts": [], "colleges": ["管理學院"]}, follow_redirects=False)
    run_id = latest_run_id(seeded)
    assert any('"Graduate Institute of Accounting" W/15 "National Central University"' in q
               for q in run_queries(seeded, run_id))
    wait_done(seeded, run_id)


def test_create_shows_blocking_errors(seeded, respx_mock):
    FakeElsevier().install(respx_mock)
    r = seeded.post("/runs", data={**FORM, "year_to": "2026"})
    assert r.status_code == 400 and "今年" in r.text and run_count(seeded) == 0


def test_create_blocked_when_offline(seeded, respx_mock):
    respx_mock.get(url__regex=SCOPUS_URL).mock(side_effect=httpx.ConnectError("x"))
    r = seeded.post("/runs", data=FORM)
    assert "無法連線" in r.text and run_count(seeded) == 0


def test_create_runs_in_background(seeded, respx_mock):
    FakeElsevier().install(respx_mock)
    r = seeded.post("/runs", data=FORM, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"  # 回首頁看儀表板
    run_id = latest_run_id(seeded)
    assert wait_done(seeded, run_id) == "done"
    frag = seeded.get(f"/runs/{run_id}/progress")
    assert 'every 1s' not in frag.text and frag.headers.get("HX-Refresh") == "true"
    assert "every 1s" not in seeded.get(f"/runs/{run_id}").text


def test_settings_form_does_not_remember_last_run(seeded, respx_mock):
    """分析設定每次都從預設開始重選，不帶入上一次分析的選擇。"""
    FakeElsevier().install(respx_mock)
    seeded.post("/runs", data={**FORM, "schools": ["台大"]}, follow_redirects=False)
    wait_done(seeded, latest_run_id(seeded))
    for params in ({}, {"reuse": 1}):
        text = seeded.get("/runs/new", params=params).text
        assert checked(text, "資訊管理學系::台大") and checked(text, "資訊管理學系::政治")


def test_settings_page_renamed(seeded):
    text = seeded.get("/runs/new").text
    assert "<h1>分析設定</h1>" in text and ">開始分析</button>" in text
    assert '<a href="/runs/new" aria-current="page">分析設定</a>' in text  # 上方選單，目前頁


def test_home_start_always_goes_to_settings(seeded, respx_mock):
    """首頁「開始分析」不沿用上一次設定，一律先到分析設定重選。"""
    r = seeded.post("/runs/start", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/runs/new" and run_count(seeded) == 0
    FakeElsevier().install(respx_mock)
    seeded.post("/runs", data={**FORM, "schools": ["台大"]}, follow_redirects=False)
    wait_done(seeded, latest_run_id(seeded))
    r = seeded.post("/runs/start", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/runs/new" and run_count(seeded) == 1


def test_home_start_blocked_while_running(seeded):
    from tests.run_helpers import TODAY, default_config
    from app.runs.service import create_run
    with seeded.app.state.session_factory() as s:
        run_id = create_run(s, default_config(), today=TODAY).id
        s.get(Run, run_id).status = "running"
        s.commit()
    manager = seeded.app.state.run_manager
    manager.any_running = manager.any_full_running = manager.is_running = lambda *a: True
    manager.current_run_id = run_id
    r = seeded.post("/runs/start", follow_redirects=False)
    assert r.headers["location"] == "/" and run_count(seeded) == 1
    assert ">❚❚ 暫停</button>" in seeded.get("/").text


def test_fetch_page_shows_unit_status_after_done(seeded, respx_mock):
    FakeElsevier().install(respx_mock)
    seeded.post("/runs", data=FORM, follow_redirects=False)
    run_id = latest_run_id(seeded)
    wait_done(seeded, run_id)
    text = seeded.get(f"/runs/{run_id}/fetch").text
    assert "<th>狀態</th>" in text and "完成" in text and f'href="/runs/{run_id}"' in text


def test_department_picker_cards(seeded):
    r = seeded.get("/runs/new")
    assert r.status_code == 200
    assert 'class="college-card' in r.text and "data-college-all" in r.text
    # 學院勾選框只負責在頁面上勾選系所，不另外送出；送出的永遠是實際勾選的系所
    assert 'name="colleges"' not in r.text
    assert r.text.count('type="checkbox" name="ncu_depts"') == 3


def test_comparison_cards(seeded):
    r = seeded.get("/runs/new")
    assert r.text.count('class="compare-card"') == 3
    assert r.text.count("不含簡報") == 1
    # 自訂比較改為勾選清單（依學校分組，中大在最前），不再是多選下拉框
    assert '<select name="custom_unit_ids"' not in r.text
    assert 'type="checkbox" name="custom_unit_ids"' in r.text
    assert r.text.index('class="unit-school">中央') < r.text.index('class="unit-school">台大')


def test_custom_units_submitted_as_checkboxes(seeded, respx_mock):
    FakeElsevier().install(respx_mock)
    with seeded.app.state.session_factory() as s:
        from app.db.models import Unit
        ids = [str(u.id) for u in s.query(Unit).limit(2)]
    form = {**FORM, "comparisons": ["benchmark", "college", "custom"], "custom_unit_ids": ids}
    r = seeded.post("/runs", data=form, follow_redirects=False)
    assert r.status_code == 303
    run_id = latest_run_id(seeded)
    with seeded.app.state.session_factory() as s:
        assert [str(i) for i in json.loads(s.get(Run, run_id).scope_json)["custom_unit_ids"]] == ids
    wait_done(seeded, run_id)


def _groups(client):
    from app.db.models import Unit
    from app.reports.tables import run_groups
    with client.app.state.session_factory() as s:
        run = s.get(Run, latest_run_id(client))
        return {(g.comparison, g.key): sorted((s.get(Unit, u).school, s.get(Unit, u).ncu_dept) for u in g.unit_ids)
                for g in run_groups(s, run)}


def test_each_department_has_its_own_schools(seeded, respx_mock):
    FakeElsevier().install(respx_mock)
    form = {**FORM, "ncu_depts": ["資訊管理學系", "財務金融學系"], "dept_school_form": "1",
            "dept_school": ["資訊管理學系::政治", "財務金融學系::台大"]}
    seeded.post("/runs", data=form, follow_redirects=False)
    groups = _groups(seeded)
    assert groups[("benchmark", "資訊管理學系")] == [("中央", "資訊管理學系"), ("政治", "資訊管理學系")]
    assert groups[("benchmark", "財務金融學系")] == [("中央", "財務金融學系"), ("台大", "財務金融學系")]


def test_department_with_no_schools_compares_only_itself(seeded, respx_mock):
    FakeElsevier().install(respx_mock)
    seeded.post("/runs", data={**FORM, "dept_school_form": "1", "dept_school": []}, follow_redirects=False)
    assert _groups(seeded)[("benchmark", "資訊管理學系")] == [("中央", "資訊管理學系")]


def test_college_comparison_members(seeded, respx_mock):
    FakeElsevier().install(respx_mock)
    form = {**FORM, "college_dept_form": "管理學院", "college_dept": ["管理學院::財務金融學系"]}
    seeded.post("/runs", data=form, follow_redirects=False)
    # 只勾財金，但本次分析的資管一定納入；會計所沒勾所以不在院內比較
    assert _groups(seeded)[("college", "管理學院")] == [("中央", "財務金融學系"), ("中央", "資訊管理學系")]


def test_old_config_without_new_fields_keeps_behavior():
    from app.runs.scope import RunConfig
    old = '{"year_from": 2021, "year_to": 2025, "ncu_depts": ["資訊管理學系"], "comparisons": ["benchmark"],' \
          ' "schools": ["台大"], "custom_unit_ids": [], "academic_year": 114, "teacher_column": "total"}'
    cfg = RunConfig.from_json(old)
    assert cfg.schools_for("資訊管理學系") == ("台大",) and cfg.college_members("管理學院") is None
    assert RunConfig.from_json(cfg.to_json()) == cfg


def test_create_looks_up_af_ids_for_overlapping_schools(seeded, respx_mock):
    from app.elsevier import affiliation
    from tests.test_affiliation import AFFIL_URL, NTU, NTUST, answer, overlap_mapping
    seeded.post("/mapping", files={"file": ("m.xlsx", overlap_mapping(), XLSX)})
    FakeElsevier().install(respx_mock)
    route = respx_mock.get(url__regex=AFFIL_URL).mock(side_effect=answer)   # 取代 FakeElsevier 的同一路由
    r = seeded.post("/runs", data={**FORM, "schools": ["台大", "台科"], "comparisons": ["benchmark"]},
                    follow_redirects=False)
    assert r.status_code == 303 and route.call_count == 3   # mapping 中的三間學校各查一次
    with seeded.app.state.session_factory() as s:
        assert affiliation.af_ids(s, [NTU, NTUST]) == {NTU: "60005429", NTUST: "60027709"}
        queries = [ru.query for ru in s.query(RunUnit).filter(RunUnit.run_id == latest_run_id(seeded))]
        assert "National Taiwan University Hospital" in s.get(Run, latest_run_id(seeded)).extra_others_json
    # mapping 沒有的台大醫院也排除；掛在台大醫學院代碼下的論文當成台大保留
    assert any(q.endswith("AND NOT ((AF-ID(60027709) OR AF-ID(60073385)) AND NOT (AF-ID(60005429) OR AF-ID(60025370)))")
               for q in queries)
    wait_done(seeded, latest_run_id(seeded))


def test_create_blocked_when_school_has_no_exact_scopus_name(seeded, respx_mock):

    from tests.test_affiliation import AFFIL_URL, overlap_mapping
    seeded.post("/mapping", files={"file": ("m.xlsx", overlap_mapping(), XLSX)})
    FakeElsevier().install(respx_mock)
    respx_mock.get(url__regex=AFFIL_URL).mock(return_value=httpx.Response(200, json={"search-results": {"entry": []}}))
    r = seeded.post("/runs", data={**FORM, "schools": ["台大", "台科"], "comparisons": ["benchmark"]})
    assert r.status_code == 400 and "請到「對標學校資料表」頁指定" in r.text and run_count(seeded) == 0


def test_create_refused_when_no_key_has_citation_overview(seeded, respx_mock):
    with seeded.app.state.session_factory() as session:
        set_setting(session, "self_citation_strategy", "scopus_co_exclude_self")
    FakeElsevier(co_status=403).install(respx_mock)
    r = seeded.post("/runs", data=FORM)
    assert r.status_code == 400 and "Citation Overview" in r.text and run_count(seeded) == 0
