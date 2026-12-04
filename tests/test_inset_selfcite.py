import json
import re

import pytest

import httpx
from sqlalchemy import select

from app.db.models import RunPublication, RunUnit, Unit
from app.db.settings_store import set_setting
from app.elsevier.cache import ApiCache
from app.elsevier.client import ElsevierClient
from app.elsevier.inset_selfcite import InSetSelfCitations, count_in_set, full_view_refs
from app.elsevier.scival import citation_count
from app.runs.executor import SELFCITE_ERROR, execute_run
from tests.elsevier_fixtures import ABSTRACT_URL, SCOPUS_URL, abstract_full, ids67, load
from tests.run_helpers import PAPERS, FakeElsevier, fake_client, make_run


def client(cache=None):
    return ElsevierClient("k", backoff_base=0, rate_per_sec=1000, max_retries=0, cache=cache)


def base_citations() -> dict[str, int]:
    return {str(r["publication"]["id"]): citation_count(r) for r in load("scival_cites_qf_67.json")["results"]}


def test_full_view_refs_keeps_only_scopus_ids():
    assert full_view_refs(abstract_full(["1", "2", "1"])) == ["1", "2"]
    assert full_view_refs(abstract_full(["9"])) == ["9"]   # 只有一筆時是物件
    assert full_view_refs({"abstracts-retrieval-response": {}}) == []


def test_count_in_set_counts_self_reference_and_ignores_outside_papers():
    # B 的參考文獻列了自己：SciVal 也當作組內的自我引用扣掉
    refs = {"A": {"B", "X"}, "B": {"B", "C"}, "C": {"B"}, "D": set()}
    assert count_in_set(refs) == {"B": 3, "C": 1}


async def test_no_request_when_nothing_cited(respx_mock):
    route = respx_mock.get(url__regex=ABSTRACT_URL)
    assert await InSetSelfCitations(client()).count(["1", "2"], {"1": 0, "2": None}) == {}
    assert route.call_count == 0


async def test_single_paper_citing_itself(respx_mock):
    respx_mock.get(url__regex=ABSTRACT_URL).mock(return_value=httpx.Response(200, json=abstract_full(["1", "9"])))
    assert await InSetSelfCitations(client()).count(["1"], {"1": 5}) == {"1": 1}


async def test_count_and_permanent_cache(respx_mock, session_factory):
    refs = {"2": ["1", "99"], "3": ["1", "2"]}
    route = respx_mock.get(url__regex=ABSTRACT_URL).mock(side_effect=lambda req: httpx.Response(
        200, json=abstract_full(refs.get(req.url.path.rsplit("/", 1)[-1], []))))
    # 快取中的參考文獻要先向 Scopus 確認沒有重載過；這裡沒有任何論文被重載
    search = respx_mock.get(url__regex=SCOPUS_URL).mock(return_value=httpx.Response(
        200, json={"search-results": {"opensearch:totalResults": "0", "entry": []}}))
    cache = ApiCache(session_factory, cache_days=1)
    counter = InSetSelfCitations(client(cache))
    ids = ["1", "2", "3", "4"]
    assert await counter.count(ids, {"1": 5}) == {"1": 2, "2": 1}
    assert route.call_count == 4 and counter.fetched == 4 and search.call_count == 0
    # 同一實例：重疊的論文不再請求；新實例：從永久快取讀出，只花一次 Scopus 查詢
    assert await counter.count(["1", "2"], {"1": 5}) == {"1": 1}
    again = InSetSelfCitations(client(cache))
    assert await again.count(ids, {"1": 5}) == {"1": 2, "2": 1}
    assert route.call_count == 4 and again.fetched == 0 and search.call_count == 1


# scival_pubset 已併入 scival_pubset_ref，只剩舊分析會用到
@pytest.mark.parametrize("strategy", ["scival_pubset_ref", "scival_pubset"])
async def test_run_subtracts_citations_within_each_unit(session, session_factory, respx_mock, strategy):
    ids = ids67()
    base = base_citations()
    im = ids[0:20]                         # 中央資管
    p = next(i for i in im if base[i] >= 3)
    q1, q2 = [i for i in im if i != p][:2]
    outside = ids[35]                      # 台大資管的論文：不在中央資管、中央財金的組內
    extra = ids[21]                        # 只在中央財金（0:30）的組內
    fake = FakeElsevier(papers={**PAPERS, "Finance, National Central": slice(0, 30)},
                        refs={q1: [p], q2: [p, "999"], outside: [p], extra: [p]})
    fake.install(respx_mock)
    run = make_run(session)
    run.self_citation_strategy = strategy
    session.commit()
    elsevier = fake_client()
    await execute_run(run.id, session_factory, elsevier)
    assert elsevier.wait_for_quota_reset   # 補齊參考文獻用完額度時，等重置後自動續查

    def pub(dept):
        unit = session.scalars(select(Unit).where(Unit.school == "中央", Unit.ncu_dept == dept)).first()
        ru = session.scalars(select(RunUnit).where(RunUnit.run_id == run.id, RunUnit.unit_id == unit.id)).one()
        row = session.scalars(select(RunPublication).where(
            RunPublication.run_id == run.id, RunPublication.unit_id == ru.unit_id,
            RunPublication.scopus_id == p)).one()
        return json.loads(row.metrics_json)

    session.expire_all()
    assert pub("資訊管理學系")["self_citations"] == 2
    assert pub("資訊管理學系")["citations"] == base[p] - 2
    assert pub("財務金融學系")["self_citations"] == 3
    assert sorted(fake.abstract_calls) == sorted(set(fake.abstract_calls))   # 每篇只查一次
    if strategy == "scival_pubset_ref":   # REF() 篩選後只抓引用了單位論文的論文
        assert set(fake.abstract_calls) == {q1, q2, extra}
        assert any("REF(" in q for q in fake.scopus_calls)
    else:
        assert len(fake.abstract_calls) > 3


async def test_other_strategies_do_not_fetch_references(session, session_factory, respx_mock):
    set_setting(session, "self_citation_strategy", "none")
    fake = FakeElsevier()
    fake.install(respx_mock)
    run = make_run(session)
    elsevier = fake_client()
    await execute_run(run.id, session_factory, elsevier)
    assert fake.abstract_calls == [] and not elsevier.wait_for_quota_reset
    row = session.scalars(select(RunPublication).where(RunPublication.run_id == run.id)).first()
    assert json.loads(row.metrics_json)["self_citations"] is None


async def test_run_marks_failures_in_the_selfcite_step(session, session_factory, respx_mock):
    FakeElsevier(abstract_status=500).install(respx_mock)
    run = make_run(session)
    run.self_citation_strategy = "scival_pubset"   # 舊分析：每篇都要抓參考文獻
    session.commit()
    await execute_run(run.id, session_factory, fake_client())
    session.expire_all()
    failed = session.scalars(select(RunUnit).where(RunUnit.run_id == run.id, RunUnit.status == "failed")).all()
    assert failed and all(ru.error.startswith(SELFCITE_ERROR) for ru in failed)
    assert all(ru.eid_count is not None for ru in failed)   # Scopus、SciVal 都已完成


async def test_ref_filter_fetches_only_citers(respx_mock):
    from app.elsevier.ref_selfcite import RefSelfCitations, ref_groups
    refs = {"2": ["1", "99"], "3": ["1", "2"]}
    queries = []

    def search(req):
        q = req.url.params["query"]
        queries.append(q)
        if q.startswith("REF(85120042660)"):   # 每次分析一次的 REF() 檢查
            return httpx.Response(200, json={"search-results": {"opensearch:totalResults": "1", "entry": []}})
        cited = set(re.findall(r"REF\((\d+)\)", q))
        hits = [s for s, r in refs.items() if cited & set(r)] + ["X"]   # X 不在單位論文中（SciVal 沒收錄）
        hits = [h for h in hits if h != "X" or cited]
        return httpx.Response(200, json={"search-results": {"opensearch:totalResults": str(len(hits)), "entry": [
            {"dc:identifier": f"SCOPUS_ID:{h}", "eid": f"2-s2.0-{h}"} for h in hits]}})

    respx_mock.get(url__regex=SCOPUS_URL).mock(side_effect=search)
    route = respx_mock.get(url__regex=ABSTRACT_URL).mock(side_effect=lambda req: httpx.Response(
        200, json=abstract_full(refs.get(req.url.path.rsplit("/", 1)[-1], []))))
    counter = RefSelfCitations(client())
    ids = ["1", "2", "3", "4"]
    assert await counter.count(ids, {"1": 5, "2": 1}, query="AFFIL(x)") == {"1": 2, "2": 1}
    assert route.call_count == 2 and counter.fetched == 2     # 只抓引用者 2、3
    assert counter.searches == 2 and len(queries) == 2         # 檢查 1 次 + 篩選 1 組
    # 第二個單位：REF() 檢查不再重做
    assert await counter.count(["1", "2"], {"1": 5}, query="AFFIL(y)") == {"1": 1}
    assert len(queries) == 3 and route.call_count == 2
    # 查詢長度上限：分組不超過 MAX_QUERY
    groups = ref_groups("Q" * 400, [str(10 ** 10 + i) for i in range(300)])
    assert len(groups) > 1 and sum(map(len, groups)) == 300


async def test_ref_filter_falls_back_to_all_references(respx_mock):
    from app.elsevier.ref_selfcite import RefSelfCitations
    refs = {"2": ["1"], "3": ["1", "2"]}
    search = respx_mock.get(url__regex=SCOPUS_URL).mock(return_value=httpx.Response(
        200, json={"search-results": {"opensearch:totalResults": "0", "entry": []}}))
    route = respx_mock.get(url__regex=ABSTRACT_URL).mock(side_effect=lambda req: httpx.Response(
        200, json=abstract_full(refs.get(req.url.path.rsplit("/", 1)[-1], []))))
    ids = ["1", "2", "3", "4"]
    # REF() 檢查找不到已知的引用關係：改抓全部論文的參考文獻，數字照算
    counter = RefSelfCitations(client())
    assert await counter.count(ids, {"1": 5, "2": 1}, query="AFFIL(x)") == {"1": 2, "2": 1}
    assert route.call_count == 4 and search.call_count == 1
    # 單位沒有 Scopus 查詢時也一樣
    assert await RefSelfCitations(client()).count(ids, {"1": 5, "2": 1}) == {"1": 2, "2": 1}
    assert search.call_count == 1
