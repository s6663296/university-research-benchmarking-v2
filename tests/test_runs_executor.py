import json
from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select

from app.db.models import Anomaly, Result, Run, RunPublication, RunUnit, Unit
from app.elsevier.cache import ApiCache
from app.elsevier.client import ElsevierClient
from app.runs.anomaly import resolve_anomaly
from app.db.settings_store import get_setting, set_setting
from app.runs.executor import execute_run, recompute, recompute_flagged
from app.runs.manager import mark_interrupted
from tests.elsevier_fixtures import SCIVAL_URL
from tests.run_helpers import PAPERS, TODAY, FakeElsevier, default_config, fake_client, make_run, remove_publication_teacher_year, seed


def cached_client(session_factory) -> ElsevierClient:
    return ElsevierClient("k", backoff_base=0, rate_per_sec=1000, max_retries=0, cache=ApiCache(session_factory))


def unit_of(session, school, dept):
    return session.scalars(select(Unit).where(Unit.school == school, Unit.ncu_dept == dept)).one()


def run_unit(session, run_id, school, dept):
    u = unit_of(session, school, dept)
    return session.scalars(select(RunUnit).where(RunUnit.run_id == run_id, RunUnit.unit_id == u.id)).one()


def result(session, run_id, school, dept, comparison, indicator):
    u = unit_of(session, school, dept)
    return session.scalars(select(Result).where(Result.run_id == run_id, Result.unit_id == u.id,
                                                Result.comparison == comparison,
                                                Result.indicator_id == indicator)).one()


def anomalies(session, run_id, kind=None):
    q = select(Anomaly).where(Anomaly.run_id == run_id)
    if kind:
        q = q.where(Anomaly.kind == kind)
    return session.scalars(q).all()


async def test_full_run_writes_results(session, session_factory, respx_mock):
    run = make_run(session)
    FakeElsevier().install(respx_mock)
    await execute_run(run.id, session_factory, fake_client())
    session.expire_all()
    assert session.get(Run, run.id).status == "done"
    r = result(session, run.id, "中央", "資訊管理學系", "benchmark", "total")
    assert r.raw == 20 and r.value == Decimal("0.17")  # 20/120 人年
    assert r.rank is not None
    # 每組每指標都有結果：benchmark 3 單位 + college 3 單位，7 個指標
    assert session.scalar(select(func.count()).select_from(Result).where(Result.run_id == run.id)) == 6 * 7
    notes = json.loads(session.get(Run, run.id).notes_json)
    assert notes["data_date"] and "2026-10-25" in notes["source"] and "Abstract Retrieval" in notes["source"]
    assert notes["self_citation"].startswith("排除單位論文之間的互相引用")
    assert notes["importance"]["intl_collab"].startswith("※QS")
    pub = session.scalars(select(RunPublication).where(RunPublication.run_id == run.id)).first()
    assert "apiKey" not in pub.metrics_json


async def test_each_paper_requested_from_scival_once_with_citations(session, session_factory, respx_mock):
    run = make_run(session)
    # 中央財金與中央資管有 20 篇共同論文（不同查詢），SciVal 只問一次
    FakeElsevier(papers={**PAPERS, "Finance, National Central": slice(0, 30)}).install(respx_mock)
    await execute_run(run.id, session_factory, fake_client())
    calls = [c.request.url.params for c in respx_mock.calls if "/scival/" in str(c.request.url)]
    requested = [i for p in calls for i in p["publicationIds"].split(",")]
    assert sorted(requested) == sorted(set(requested))
    assert all("CitationCount" in p["metricTypes"] and p["yearRange"] == "5yrsAndCurrentAndFuture" for p in calls)
    pubs = session.scalars(select(RunPublication).where(RunPublication.run_id == run.id)).all()
    assert len(pubs) == 20 + 20 + 10 + 30 + 7
    assert all(json.loads(p.metrics_json)["citations"] is not None for p in pubs)


@pytest.mark.parametrize("supplement_available", [True, False])
async def test_older_run_combines_scival_citation_years(session, session_factory, respx_mock, monkeypatch,
                                                       supplement_available):
    from app.runs import executor
    from tests.run_helpers import TODAY

    class RunDate(date):
        @classmethod
        def today(cls):
            return TODAY

    monkeypatch.setattr(executor, "date", RunDate)
    set_setting(session, "self_citation_strategy", "none")
    run = make_run(session, year_from=2016, year_to=2020)
    FakeElsevier().install(respx_mock)

    def scival(request):
        params = request.url.params
        if params["yearRange"] == "10yrs":
            assert "FieldWeightedCitationImpact" in params["metricTypes"]
            metrics = [
                {"metricType": "FieldWeightedCitationImpact", "valueByYear": {"2016": 1.5}},
                {"metricType": "CitationCount", "valueByYear": {"2016": 2, "2025": 3}},
            ]
        elif params["yearRange"] == "3yrsAndCurrentAndFuture":
            assert params["metricTypes"] == "CitationCount"
            if not supplement_available:
                return httpx.Response(200, json={"results": []})
            metrics = [{"metricType": "CitationCount", "valueByYear": {"2025": 3, "2026": 5, "2027": 7}}]
        else:
            return httpx.Response(400)
        return httpx.Response(200, json={"results": [
            {"publication": {"id": sid, "publicationYear": 2016}, "metrics": metrics}
            for sid in params["publicationIds"].split(",")
        ]})

    respx_mock.get(url__regex=SCIVAL_URL).mock(side_effect=scival)
    await execute_run(run.id, session_factory, fake_client())
    session.expire_all()
    unit = run_unit(session, run.id, "中央", "資訊管理學系")
    pubs = session.scalars(select(RunPublication).where(RunPublication.run_id == run.id,
                                                        RunPublication.unit_id == unit.unit_id)).all()
    if supplement_available:
        assert unit.status == "done"
        assert len(pubs) == 20
        assert {(m["citations"], m["fwci"]) for m in map(lambda p: json.loads(p.metrics_json), pubs)} == {(17, "1.5")}
    else:
        assert unit.status == "failed"
        assert "SciVal" in unit.error
        assert pubs == []


async def test_ranks_within_group(session, session_factory, respx_mock):
    run = make_run(session)
    FakeElsevier().install(respx_mock)
    await execute_run(run.id, session_factory, fake_client())
    # 對標組總篇數師均：中央 20/120=0.17、台大 20/80=0.25、政治 10/85=0.12
    ranks = {s: result(session, run.id, s, "資訊管理學系", "benchmark", "total").rank for s in ("中央", "台大", "政治")}
    assert ranks == {"台大": 1, "中央": 2, "政治": 3}


async def test_varying_headcount_can_change_ranking(session, session_factory, respx_mock):
    from app.runs.service import create_run
    from app.teachers.service import add_override

    seed(session)
    set_setting(session, "self_citation_strategy", "none")
    dept = "資訊管理學系"
    for year, count in enumerate((10, 12, 15, 18, 20), start=110):
        add_override(session, "中央", dept, year, count, "系所確認")
    run = create_run(session, default_config(), today=TODAY)
    FakeElsevier().install(respx_mock)
    await execute_run(run.id, session_factory, fake_client())

    ncu = result(session, run.id, "中央", dept, "benchmark", "total")
    ntu = result(session, run.id, "台大", dept, "benchmark", "total")
    assert (ncu.raw, ncu.value, ncu.rank) == (20, Decimal("0.27"), 1)
    assert (ntu.raw, ntu.value, ntu.rank) == (20, Decimal("0.25"), 2)


async def test_failed_unit_does_not_stop_others(session, session_factory, respx_mock):
    run = make_run(session)
    FakeElsevier(fail={"National Taiwan": 401}).install(respx_mock)
    await execute_run(run.id, session_factory, fake_client())
    session.expire_all()
    ntu = run_unit(session, run.id, "台大", "資訊管理學系")
    assert ntu.status == "failed" and "API Key" in ntu.error
    assert run_unit(session, run.id, "中央", "資訊管理學系").status == "done"
    assert session.get(Run, run.id).status == "done"
    assert [a.unit_id for a in anomalies(session, run.id, "fetch_failed")] == [ntu.unit_id]
    assert result(session, run.id, "台大", "資訊管理學系", "benchmark", "total").value is None


async def test_zero_results_anomaly_and_none_values(session, session_factory, respx_mock):
    run = make_run(session, ncu_depts=("財務金融學系",), schools=("台大",))
    FakeElsevier().install(respx_mock)
    await execute_run(run.id, session_factory, fake_client())
    r = result(session, run.id, "台大", "財務金融學系", "benchmark", "q1")
    assert r.value is None and r.rank is None
    assert len(anomalies(session, run.id, "zero_results")) == 1


async def test_shared_query_fetched_once(session, session_factory, respx_mock):
    fake = FakeElsevier()
    run = make_run(session)
    # 讓台大資管與中央資管使用同一查詢
    ncu = run_unit(session, run.id, "中央", "資訊管理學系")
    ntu = run_unit(session, run.id, "台大", "資訊管理學系")
    ntu.query = ncu.query
    session.commit()
    fake.install(respx_mock)
    await execute_run(run.id, session_factory, fake_client())
    assert fake.scopus_calls.count(ncu.query) == 1
    session.expire_all()
    assert session.get(RunUnit, ntu.id).eid_count == session.get(RunUnit, ncu.id).eid_count == 20


async def test_resume_after_interrupt(session, session_factory, respx_mock):
    fake = FakeElsevier(fail={"National Taiwan": 503})
    run = make_run(session)
    fake.install(respx_mock)
    await execute_run(run.id, session_factory, fake_client())
    session.get(Run, run.id).status = "running"
    session.commit()
    assert mark_interrupted(session) == 1
    session.expire_all()
    assert session.get(Run, run.id).status == "interrupted"
    before = session.scalar(select(func.count()).select_from(RunPublication))
    fake.fail.clear()
    fake.scopus_calls.clear()
    await execute_run(run.id, session_factory, fake_client(), only_unfinished=True)
    session.expire_all()
    unit_queries = [q for q in fake.scopus_calls if "REF(" not in q]   # REF() 篩選另外計
    assert len(unit_queries) == 1 and "National Taiwan" in unit_queries[0]
    assert session.scalar(select(func.count()).select_from(RunPublication)) == before + 20
    assert session.get(Run, run.id).status == "done"


async def test_resume_keeps_scopus_progress(session, session_factory, respx_mock, monkeypatch):
    """暫停時已過 Scopus 的單位，接續時直接進 SciVal，不會退回 Scopus（儀表板才不會倒退）。"""
    from app.runs import executor
    FakeElsevier().install(respx_mock)
    run = make_run(session)
    await execute_run(run.id, session_factory, fake_client())
    ntu = run_unit(session, run.id, "台大", "資訊管理學系")
    ntu.status = "pending"  # 暫停時在 SciVal 階段，退回 pending、保留 eid_count
    session.get(Run, run.id).status = "interrupted"
    session.commit()
    seen = []
    original = executor.search_docs

    async def spy(*args, **kwargs):
        with session_factory() as s:
            ru = s.get(RunUnit, ntu.id)
            seen.append((ru.status, ru.eid_count))
        return await original(*args, **kwargs)

    monkeypatch.setattr(executor, "search_docs", spy)
    await execute_run(run.id, session_factory, fake_client(), only_unfinished=True)
    assert seen == [("scival", 20)]
    session.expire_all()
    assert session.get(RunUnit, ntu.id).status == "done"


async def _resume_with_cache(session, session_factory, respx_mock, *, cached_before_run: bool, **cfg):
    """先完整跑一次把回應存進快取，再把台大資管退回 pending 接續，回傳接續時送出的請求。
    cached_before_run：把分析建立時間移到快取之後，模擬快取是之前其他分析留下的。"""
    fake = FakeElsevier()
    fake.install(respx_mock)
    run = make_run(session, **cfg)
    await execute_run(run.id, session_factory, cached_client(session_factory))
    if cached_before_run:
        run.created_at = datetime.now() + timedelta(seconds=1)
    ntu = run_unit(session, run.id, "台大", "資訊管理學系")
    ntu.status = "pending"
    run.status = "interrupted"
    session.commit()
    fake.scopus_calls.clear()
    before = len(respx_mock.calls)
    await execute_run(run.id, session_factory, cached_client(session_factory), only_unfinished=True)
    session.expire_all()
    assert session.get(Run, run.id).status == "done"
    scival = [c for c in respx_mock.calls[before:] if "/scival/" in str(c.request.url)]
    return [q for q in fake.scopus_calls if "REF(" not in q], scival


async def test_resume_without_cache_refetches_data_cached_before_run(session, session_factory, respx_mock):
    """勾了「不使用快取」：接續時不沿用之前其他分析留下的快取，否則一按繼續就直接讀快取做完。"""
    scopus, scival = await _resume_with_cache(session, session_factory, respx_mock, cached_before_run=True)
    assert len(scopus) == 1 and "National Taiwan" in scopus[0]
    assert scival


async def test_resume_without_cache_reuses_data_fetched_by_this_run(session, session_factory, respx_mock):
    """暫停前這次分析自己抓到的資料，接續時照常沿用，不重花額度。"""
    scopus, scival = await _resume_with_cache(session, session_factory, respx_mock, cached_before_run=False)
    assert scopus == [] and scival == []


async def test_resume_with_cache_reuses_older_cache(session, session_factory, respx_mock):
    scopus, scival = await _resume_with_cache(session, session_factory, respx_mock, cached_before_run=True,
                                              force_refresh=False)
    assert scopus == [] and scival == []


async def test_refetch_unit_recomputes(session, session_factory, respx_mock):
    fake = FakeElsevier(fail={"National Taiwan": 401})
    run = make_run(session)
    fake.install(respx_mock)
    await execute_run(run.id, session_factory, fake_client())
    fake.fail.clear()
    ntu = run_unit(session, run.id, "台大", "資訊管理學系")
    await execute_run(run.id, session_factory, fake_client(), unit_ids={ntu.unit_id}, use_cache=False)
    session.expire_all()
    assert session.get(RunUnit, ntu.id).status == "done"
    assert anomalies(session, run.id, "fetch_failed") == []
    assert result(session, run.id, "台大", "資訊管理學系", "benchmark", "total").value == Decimal("0.25")


async def test_confirmed_anomaly_kept_on_recompute(session, session_factory, respx_mock):
    run = make_run(session, ncu_depts=("財務金融學系",), schools=("台大",))
    FakeElsevier().install(respx_mock)
    await execute_run(run.id, session_factory, fake_client())
    a = anomalies(session, run.id, "zero_results")[0]
    resolve_anomaly(session, a.id, "台大財金確實查無資料")
    recompute(session, run.id)
    session.expire_all()
    kept = anomalies(session, run.id, "zero_results")
    assert len(kept) == 1 and kept[0].status == "confirmed" and kept[0].resolution_note == "台大財金確實查無資料"


async def test_missing_teacher_anomaly(session, session_factory, respx_mock):
    run = make_run(session)
    ru = run_unit(session, run.id, "政治", "資訊管理學系")
    remove_publication_teacher_year(ru)
    session.commit()
    FakeElsevier().install(respx_mock)
    await execute_run(run.id, session_factory, fake_client())
    missing = anomalies(session, run.id, "missing_teacher")
    assert [a.unit_id for a in missing] == [ru.unit_id]
    assert "110 學年度" in missing[0].detail
    r = result(session, run.id, "政治", "資訊管理學系", "benchmark", "total")
    assert r.value is None and r.rank is None and r.raw == 10


async def test_unexpected_error_marks_run_failed(session, session_factory, respx_mock, monkeypatch):
    run = make_run(session)
    FakeElsevier().install(respx_mock)
    import app.runs.executor as executor

    def boom(*a, **k):
        raise RuntimeError("壞掉了")
    monkeypatch.setattr(executor, "recompute", boom)
    await execute_run(run.id, session_factory, fake_client())
    session.expire_all()
    assert session.get(Run, run.id).status == "failed" and "壞掉了" in session.get(Run, run.id).error


def test_app_startup_marks_interrupted(settings):
    from fastapi.testclient import TestClient

    from app.db.session import init_db, make_engine, make_session_factory
    from app.main import create_app

    engine = make_engine(settings.data_dir / "app.db")
    init_db(engine)
    with make_session_factory(engine)() as s:
        run = make_run(s)
        run.status = "running"
        s.commit()
        run_id = run.id
    engine.dispose()
    with TestClient(create_app(settings)) as c:
        assert c.app.state.run_manager is not None
        with c.app.state.session_factory() as s:
            assert s.get(Run, run_id).status == "interrupted"


async def test_unit_status_goes_through_scopus_then_scival(session, session_factory, respx_mock, monkeypatch):
    run = make_run(session)
    FakeElsevier().install(respx_mock)
    import app.runs.executor as executor
    at_search, at_fetch = [], []

    def units(**where):
        with session_factory() as s:
            q = select(RunUnit).where(RunUnit.run_id == run.id, *(getattr(RunUnit, k) == v for k, v in where.items()))
            return [(ru.status, ru.eid_count) for ru in s.scalars(q)]

    real_search, real_fetch = executor.search_docs, executor.MetricsFetcher.fetch

    async def search(client, query, **k):
        at_search.extend(units(query=query))
        return await real_search(client, query, **k)

    async def fetch(self, ids):
        at_fetch.append(len(units(status="scival", eid_count=len(ids))))
        return await real_fetch(self, ids)
    monkeypatch.setattr(executor, "search_docs", search)
    monkeypatch.setattr(executor.MetricsFetcher, "fetch", fetch)
    await execute_run(run.id, session_factory, fake_client())
    assert at_search and set(at_search) == {("scopus", None)}
    assert at_fetch and all(n >= 1 for n in at_fetch)


async def test_scival_failure_keeps_scopus_count(session, session_factory, respx_mock, monkeypatch):
    from app.elsevier.client import ElsevierError
    run = make_run(session)
    FakeElsevier().install(respx_mock)
    import app.runs.executor as executor

    async def fail(self, ids):
        raise ElsevierError(500, False, "SciVal 壞了")
    monkeypatch.setattr(executor.MetricsFetcher, "fetch", fail)
    await execute_run(run.id, session_factory, fake_client())
    session.expire_all()
    ru = run_unit(session, run.id, "中央", "資訊管理學系")
    assert (ru.status, ru.eid_count) == ("failed", 20)


def test_mark_interrupted_resets_both_fetch_steps(session):
    run = make_run(session)
    rus = session.scalars(select(RunUnit).where(RunUnit.run_id == run.id).order_by(RunUnit.id)).all()
    rus[0].status, rus[1].status = "scopus", "scival"
    session.get(Run, run.id).status = "running"
    session.commit()
    mark_interrupted(session)
    session.expire_all()
    assert session.get(RunUnit, rus[0].id).status == session.get(RunUnit, rus[1].id).status == "pending"


async def test_old_results_recomputed_once_when_flagged(session, session_factory, respx_mock):
    """公式改成不除以年數後，舊分析（存的是 ÷ 年數的值）在啟動時依原始資料重算一次。"""
    run = make_run(session)
    scope = json.loads(run.scope_json)
    del scope["publication_teacher_years"]
    run.scope_json = json.dumps(scope)
    for ru in session.scalars(select(RunUnit).where(RunUnit.run_id == run.id)):
        detail = json.loads(ru.teacher_detail_json)
        del detail["publication_years"]
        ru.teacher_detail_json = json.dumps(detail)
    session.commit()
    FakeElsevier().install(respx_mock)
    await execute_run(run.id, session_factory, fake_client())
    r = result(session, run.id, "中央", "資訊管理學系", "benchmark", "total")
    r.value = Decimal("0.17")  # 舊公式 20 ÷ 5 ÷ 24
    session.commit()
    set_setting(session, "recompute_results", False)
    assert recompute_flagged(session) == 0  # 沒有標記時不動
    assert result(session, run.id, "中央", "資訊管理學系", "benchmark", "total").value == Decimal("0.17")

    set_setting(session, "recompute_results", True)
    assert recompute_flagged(session) == 1
    session.expire_all()
    assert result(session, run.id, "中央", "資訊管理學系", "benchmark", "total").value == Decimal("0.83")
    assert get_setting(session, "recompute_results") is False


async def test_citation_overview_strategy_subtracts_self_citations(session, session_factory, respx_mock):
    from tests.elsevier_fixtures import ids67

    set_setting(session, "self_citation_strategy", "scopus_co_exclude_self")
    run = make_run(session)
    fake = FakeElsevier(co_self=dict.fromkeys(ids67()[0:20], 2))
    fake.install(respx_mock)
    await execute_run(run.id, session_factory, fake_client())
    session.expire_all()
    assert session.get(Run, run.id).status == "done"
    pubs = [json.loads(p.metrics_json) for p in session.scalars(select(RunPublication).where(
        RunPublication.run_id == run.id, RunPublication.unit_id == unit_of(session, "中央", "資訊管理學系").id))]
    selfs = [p["self_citations"] for p in pubs if p.get("self_citations")]
    assert 2 in selfs and set(selfs) <= {1, 2}   # 只被引用 1 次的論文最多扣 1 次
    assert fake.abstract_calls == []
    co = [c.request.url.params for c in respx_mock.calls if "/abstract/citations" in str(c.request.url)]
    assert co and all(p["date"] == f"2021-{date.today().year}" for p in co)
    notes = json.loads(session.get(Run, run.id).notes_json)
    assert "Citation Overview" in notes["source"] and "Abstract Retrieval" not in notes["source"]
    assert notes["self_citation"].startswith("排除自我引用：Scopus Citation Overview")


async def test_citation_overview_denied_fails_unit_with_selfcite_prefix(session, session_factory, respx_mock):
    from app.runs.executor import SELFCITE_ERROR

    set_setting(session, "self_citation_strategy", "scopus_co_exclude_self")
    run = make_run(session)
    FakeElsevier(co_status=403).install(respx_mock)
    await execute_run(run.id, session_factory, fake_client())
    session.expire_all()
    ru = run_unit(session, run.id, "中央", "資訊管理學系")
    assert ru.status == "failed" and ru.error.startswith(SELFCITE_ERROR) and "Citation Overview" in ru.error


async def test_citation_overview_self_citations_capped_at_scival_citations(session, session_factory, respx_mock):
    from tests.elsevier_fixtures import ids67

    set_setting(session, "self_citation_strategy", "scopus_co_exclude_self")
    run = make_run(session)
    FakeElsevier(co_self=dict.fromkeys(ids67()[0:20], 100)).install(respx_mock)   # 排除後 0 次，比 SciVal 多
    await execute_run(run.id, session_factory, fake_client())
    session.expire_all()
    pubs = [json.loads(p.metrics_json) for p in session.scalars(select(RunPublication).where(
        RunPublication.run_id == run.id, RunPublication.unit_id == unit_of(session, "中央", "資訊管理學系").id))]
    capped = [p for p in pubs if p.get("self_citations")]
    assert capped and all(p["citations"] == 0 and p["self_citations"] < 100 for p in capped)


def _scival_drops(respx_mock, drop):
    """SciVal 不回傳 drop 裡的論文（模擬 Scopus 新收錄、SciVal 尚未更新）。"""
    from functools import partial

    from tests.elsevier_fixtures import SCIVAL_URL, scival_handler
    respx_mock.get(url__regex=SCIVAL_URL).mock(side_effect=partial(scival_handler, drop=drop))


async def test_scival_missing_lists_ids_and_marks_unchanged_refetch(session, session_factory, respx_mock):
    from app.runs.anomaly import UNCHANGED_AFTER_REFETCH
    from tests.elsevier_fixtures import ids67

    missing = ids67()[0]   # 中央資管的第一篇
    FakeElsevier().install(respx_mock)
    _scival_drops(respx_mock, {missing})   # 同樣的網址後加的取代先加的
    run = make_run(session)
    await execute_run(run.id, session_factory, fake_client())
    [a] = anomalies(session, run.id, "scival_missing")
    assert a.detail == f"Scopus 20 篇中有 1 篇 SciVal 沒有回傳指標（{missing}）"

    recompute(session, run.id)   # 沒有重新抓取：不加註
    session.expire_all()
    assert anomalies(session, run.id, "scival_missing")[0].detail == a.detail

    ncu = run_unit(session, run.id, "中央", "資訊管理學系")
    await execute_run(run.id, session_factory, fake_client(), unit_ids={ncu.unit_id}, use_cache=False)
    session.expire_all()
    marked = f"{a.detail}；{UNCHANGED_AFTER_REFETCH['scival_missing']}"
    assert anomalies(session, run.id, "scival_missing")[0].detail == marked

    recompute(session, run.id)   # 之後重算也保留註記
    session.expire_all()
    assert anomalies(session, run.id, "scival_missing")[0].detail == marked


async def test_scival_missing_ids_truncated(session, session_factory, respx_mock):
    from tests.elsevier_fixtures import ids67

    drop = ids67()[:7]
    FakeElsevier().install(respx_mock)
    _scival_drops(respx_mock, set(drop))   # 同樣的網址後加的取代先加的
    run = make_run(session)
    await execute_run(run.id, session_factory, fake_client())
    [a] = anomalies(session, run.id, "scival_missing")
    assert a.detail == f"Scopus 20 篇中有 7 篇 SciVal 沒有回傳指標（{'、'.join(sorted(drop)[:5])} 等）"
