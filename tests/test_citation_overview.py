"""Scopus Citation Overview 的 exclude-self：自我引用數 = 含自引總數 − 排除自引總數。"""

import httpx

from app.elsevier.citation_overview import CitationOverviewSelfCitations, parse_totals
from app.elsevier.client import ElsevierClient
from app.elsevier.selfcite import get_strategy
from tests.elsevier_fixtures import load

CO = r".*/content/abstract/citations.*"
FIXTURE_IDS = ["105027084342", "105002293075", "85188522837"]


def client():
    return ElsevierClient("k", backoff_base=0, rate_per_sec=1000, max_retries=0)


def co_response(totals: dict[str, int]) -> httpx.Response:
    infos = [{"dc:identifier": f"SCOPUS_ID:{sid}", "pcc": "1", "rangeCount": str(n - 2), "lcc": "1"}
             for sid, n in totals.items()]
    return httpx.Response(200, json={"abstract-citations-response": {
        "citeInfoMatrix": {"citeInfoMatrixXML": {"citationMatrix": {"citeInfo": infos}}}}})


def recorded(request: httpx.Request) -> httpx.Response:
    """2026-11-30 錄下的實際回應（3 篇中央財金論文，2021–2026）。"""
    exclude = request.url.params.get("citation") == "exclude-self"
    return httpx.Response(200, json=load(f"citation_overview_{'exclude' if exclude else 'include'}.json"))


def test_parse_totals_uses_identifier_not_order():
    assert parse_totals(load("citation_overview_include.json")) == {
        "105027084342": 3, "105002293075": 7, "85188522837": 22}


def test_parse_totals_adds_previous_and_later_columns():
    data = co_response({"1": 10}).json()
    assert parse_totals(data) == {"1": 10}


async def test_co_self_citations_are_include_minus_exclude(respx_mock):
    route = respx_mock.get(url__regex=CO).mock(side_effect=recorded)
    co = CitationOverviewSelfCitations(client(), year_from=2021, year_to=2026)
    selfs = await co.count(FIXTURE_IDS, {"105027084342": 3, "105002293075": 7, "85188522837": 22})
    assert selfs == {"105002293075": 3, "85188522837": 6}
    params = [c.request.url.params for c in route.calls]
    assert all(p["date"] == "2021-2026" and set(p["scopus_id"].split(",")) == set(FIXTURE_IDS) for p in params)
    assert sorted(p.get("citation", "") for p in params) == ["", "exclude-self"]


async def test_co_batches_25_ids(respx_mock):
    ids = [str(1000 + i) for i in range(60)]

    def respond(request):
        asked = request.url.params["scopus_id"].split(",")
        exclude = request.url.params.get("citation") == "exclude-self"
        return co_response({i: 4 if exclude else 5 for i in asked})

    route = respx_mock.get(url__regex=CO).mock(side_effect=respond)
    selfs = await CitationOverviewSelfCitations(client(), year_from=2021, year_to=2026).count(
        ids, {i: 5 for i in ids})
    assert sorted(len(c.request.url.params["scopus_id"].split(",")) for c in route.calls) == [10, 10, 25, 25, 25, 25]
    assert selfs == {i: 1 for i in ids}


async def test_co_skips_uncited_papers(respx_mock):
    route = respx_mock.get(url__regex=CO).mock(side_effect=recorded)
    co = CitationOverviewSelfCitations(client(), year_from=2021, year_to=2026)
    assert await co.count(FIXTURE_IDS, {"105027084342": 0, "105002293075": None}) == {}
    assert route.call_count == 0


async def test_co_missing_paper_counts_zero(respx_mock):
    respx_mock.get(url__regex=CO).mock(side_effect=recorded)
    co = CitationOverviewSelfCitations(client(), year_from=2021, year_to=2026)
    ids = [*FIXTURE_IDS, "999"]
    selfs = await co.count(ids, dict.fromkeys(ids, 5))
    assert "999" not in selfs and selfs["85188522837"] == 6


def test_co_exposes_progress_fields_for_dashboard():
    co = CitationOverviewSelfCitations(client(), year_from=2021, year_to=2026)
    assert co.refs_total == co.refs_done == co.searches == 0 and co.client is not None


def test_new_strategy_registered_and_removed_one_unchanged():
    s = get_strategy("scopus_co_exclude_self")
    assert s.excludes and s.citation_overview and not s.in_set
    assert get_strategy("scopus_citation_overview").label.endswith("（已移除）")
    assert not get_strategy("none").excludes and get_strategy("scival_pubset_ref").excludes
