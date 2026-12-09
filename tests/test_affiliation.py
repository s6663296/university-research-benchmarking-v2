from datetime import date

import httpx
import pytest
from sqlalchemy import select

from app.db.models import RunUnit, SchoolAffiliation, Unit
from app.elsevier import affiliation
from app.elsevier.affiliation import Candidate, name_key, pick
from app.elsevier.client import ElsevierClient
from app.mapping.service import import_mapping
from app.runs.scope import RunConfig
from app.runs.service import create_run, schools_needing_af_id
from app.teachers.moe import import_moe
from app.teachers.service import auto_link
from tests.mapping_builder import build_mapping, ncu_rows
from tests.moe_builder import sample_moe

AFFIL_URL = r".*/content/search/affiliation.*"
NTU, NTUST = "National Taiwan University", "National Taiwan University of Science and Technology"


def entry(af_id, name, docs):
    return {"dc:identifier": f"AFFILIATION_ID:{af_id}", "affiliation-name": name, "city": "Taipei",
            "document-count": str(docs)}


# 2026-11-22 實際查詢「National Taiwan University」的前幾筆：模糊比對，連台科大也在其中
NTU_RESULTS = [entry(60005429, NTU, 157641), entry(60073385, "National Taiwan University Hospital", 43767),
               entry(60027709, NTUST, 36570), entry(60025370, "National Taiwan University College of Medicine", 31849)]


def test_name_key_ignores_case_punctuation_and_the():
    assert name_key("National Sun Yat-sen University") == name_key("national sun yat sen university")
    assert name_key("The University of Tokyo") == name_key("University of Tokyo")


def test_pick_takes_exact_name_with_most_documents():
    cands = [Candidate(af_id, name, "", docs) for af_id, name, docs in
             [("1", NTU, 10), ("2", "National Taiwan University Hospital", 99), ("3", NTU, 50), ("4", NTUST, 80)]]
    assert pick(NTU, cands).af_id == "3"
    assert pick(NTUST, cands).af_id == "4"
    assert pick("National Taiwan Univ.", cands) is None   # 沒有完全相同的名稱就不猜


def answer(request: httpx.Request) -> httpx.Response:
    query = request.url.params["query"]
    entries = [entry(60027709, NTUST, 36570)] if "Science" in query else NTU_RESULTS
    return httpx.Response(200, json={"search-results": {"entry": entries}})


async def test_resolve_stores_codes_and_skips_known_ones(session, respx_mock):
    route = respx_mock.get(url__regex=AFFIL_URL).mock(side_effect=answer)
    client = ElsevierClient("k", backoff_base=0, rate_per_sec=1000)
    assert await affiliation.resolve(session, client, [NTU, NTUST]) == []
    assert affiliation.af_ids(session, [NTU, NTUST]) == {NTU: "60005429", NTUST: "60027709"}
    assert 'AFFIL("National Taiwan University") AND AFFILCOUNTRY(Taiwan)' in [
        c.request.url.params["query"] for c in route.calls]
    await affiliation.resolve(session, client, [NTU, NTUST])
    assert route.call_count == 2   # 已有代碼的不重查


async def test_resolve_reports_unmatched_and_keeps_candidates(session, respx_mock):
    respx_mock.get(url__regex=AFFIL_URL).mock(return_value=httpx.Response(200, json={"search-results": {
        "entry": [entry(60005429, NTU, 157641)]}}))
    client = ElsevierClient("k", backoff_base=0, rate_per_sec=1000)
    assert await affiliation.resolve(session, client, ["National Taiwan Univ"]) == ["National Taiwan Univ"]
    row = affiliation.get(session, "National Taiwan Univ")
    assert row.af_id is None and [c.af_id for c in affiliation.candidates_of(row)] == ["60005429"]
    affiliation.set_manual(session, "National Taiwan Univ", "60005429")
    row = affiliation.get(session, "National Taiwan Univ")
    assert (row.af_id, row.af_name, row.matched_by) == ("60005429", NTU, "manual")
    with pytest.raises(ValueError):
        affiliation.set_manual(session, "National Taiwan Univ", "abc")


def overlap_mapping() -> bytes:
    """在範例 mapping 加上台科大資管：台大與台科大校名互相包含。"""
    return build_mapping({
        "中央": ncu_rows(("資訊管理學系",)),
        "台大": [("管理學院", "資訊管理學系", "管理學院", "資訊管理學系", f"Department of Information Management, {NTU}", None)],
        "台科": [("管理學院", "資訊管理學系", "管理學院", "資訊管理學系", f"Department of Information Management, {NTUST}", None)],
    })


def cfg():
    return RunConfig(year_from=2021, year_to=2025, ncu_depts=("資訊管理學系",),
                     comparisons=frozenset({"benchmark"}), schools=("台大", "台科"),
                     custom_unit_ids=(), academic_year=114, teacher_column="total")


def test_run_blocked_until_overlapping_schools_have_codes(session):
    v, _ = import_mapping(session, "m.xlsx", overlap_mapping())
    imp = import_moe(session, "moe.xlsx", sample_moe(range(110, 115)))
    auto_link(session, v.id, imp.id)
    assert schools_needing_af_id(session) == [NTU, NTUST]
    with pytest.raises(ValueError, match="Scopus 機構代碼"):
        create_run(session, cfg(), today=date(2026, 10, 30))
    affiliation.set_manual(session, NTU, "60005429")
    affiliation.set_manual(session, NTUST, "60027709")
    run = create_run(session, cfg(), today=date(2026, 10, 30))
    ntu = next(ru for ru in session.scalars(select(RunUnit).where(RunUnit.run_id == run.id))
               if session.get(Unit, ru.unit_id).school == "台大")
    assert ntu.query.endswith(" AND NOT (AF-ID(60027709) AND NOT AF-ID(60005429))")
    assert session.get(SchoolAffiliation, name_key(NTU)).matched_by == "manual"


@pytest.mark.parametrize("name, kind", [
    ("National Taiwan University of Science and Technology", "other"),   # 名稱相近的他校
    ("National Taiwan University of Arts", "other"),
    ("National Taiwan University Hospital", "other"),                    # 醫院一律視為他機構
    ("Department of Pediatrics, National Taiwan University Hospital", "other"),
    ("National Taiwan University Hospital Hsin-Chu Branch", "other"),
    ("College of Engineering, National Taiwan University", "self"),     # 本校學院、研究所
    ("National Taiwan University College of Medicine", "self"),
    ("National Taiwan University Press Ltd", None),                       # 判斷不了：交給 Claude
])
def test_rule_kind(name, kind):
    assert affiliation.rule_kind(NTU, name) == kind


def test_rule_kind_for_a_hospital_school_keeps_its_own_departments():
    # mapping 中的成大醫院本身就是醫院：它底下的科別是本機構
    assert affiliation.rule_kind("National Cheng Kung University Hospital",
                                 "Department of Surgery, National Cheng Kung University Hospital") == "self"


NTU_MORE = NTU_RESULTS + [entry(60000001, "National Taiwan University Press Ltd", 50)]


async def test_resolve_classifies_related_institutions_with_rules(session, respx_mock):
    respx_mock.get(url__regex=AFFIL_URL).mock(return_value=httpx.Response(200, json={"search-results": {
        "entry": NTU_MORE}}))
    client = ElsevierClient("k", backoff_base=0, rate_per_sec=1000)
    await affiliation.resolve(session, client, [NTU])
    kinds = {r.name: (r.kind, r.by) for r in affiliation.related_of(affiliation.get(session, NTU))}
    assert kinds == {"National Taiwan University Hospital": ("other", "rule"), NTUST: ("other", "rule"),
                     "National Taiwan University College of Medicine": ("self", "rule"),
                     "National Taiwan University Press Ltd": ("unknown", "none")}   # 沒有 Claude：不排除
    ids, extra = affiliation.query_scope(session, [NTU, NTUST])
    assert ids[NTU] == ("60005429", "60025370")
    assert extra == {NTU: [("National Taiwan University Hospital", "60073385")]}   # 台科大在 mapping 中，另外處理


async def test_resolve_asks_claude_only_for_unsure_candidates(session, respx_mock):
    respx_mock.get(url__regex=AFFIL_URL).mock(return_value=httpx.Response(200, json={"search-results": {
        "entry": NTU_MORE}}))
    asked = []

    def claude(school, cands):
        asked.append([c.af_id for c in cands])
        return {"60000001": "other", "99999999": "other"}   # 不在候選中的代碼忽略

    await affiliation.resolve(session, ElsevierClient("k", backoff_base=0, rate_per_sec=1000), [NTU], claude)
    assert asked == [["60000001"]]
    related = {r.af_id: (r.kind, r.by) for r in affiliation.related_of(affiliation.get(session, NTU))}
    assert related["60000001"] == ("other", "ai") and "99999999" not in related


async def test_resolve_falls_back_to_rules_when_claude_fails(session, respx_mock):
    respx_mock.get(url__regex=AFFIL_URL).mock(return_value=httpx.Response(200, json={"search-results": {
        "entry": NTU_MORE}}))

    def broken(school, cands):
        raise RuntimeError("Claude API Key 無效")

    client = ElsevierClient("k", backoff_base=0, rate_per_sec=1000)
    assert await affiliation.resolve(session, client, [NTU], broken) == []
    related = {r.af_id: r.kind for r in affiliation.related_of(affiliation.get(session, NTU))}
    assert related["60000001"] == "unknown" and related["60073385"] == "other"


async def test_resolve_lets_claude_pick_main_code_without_exact_name(session, respx_mock):
    respx_mock.get(url__regex=AFFIL_URL).mock(return_value=httpx.Response(200, json={"search-results": {
        "entry": NTU_RESULTS}}))
    client = ElsevierClient("k", backoff_base=0, rate_per_sec=1000)
    school = "Natl Taiwan University"     # mapping 的寫法與 Scopus 不同
    assert await affiliation.resolve(session, client, [school], lambda s, c: {"60005429": "main"}) == []
    row = affiliation.get(session, school)
    assert (row.af_id, row.matched_by) == ("60005429", "ai")


async def test_resolve_keeps_manual_code_but_fills_related(session, respx_mock):
    respx_mock.get(url__regex=AFFIL_URL).mock(return_value=httpx.Response(200, json={"search-results": {
        "entry": NTU_RESULTS}}))
    affiliation.set_manual(session, NTU, "60005429")   # 升級前人工指定、還沒分類過
    await affiliation.resolve(session, ElsevierClient("k", backoff_base=0, rate_per_sec=1000), [NTU])
    row = affiliation.get(session, NTU)
    assert (row.af_id, row.matched_by) == ("60005429", "manual")
    assert "60073385" in {r.af_id for r in affiliation.related_of(row)}


async def test_search_candidates_reads_every_page(respx_mock):
    pages = {0: [entry(i, f"Institute {i}, {NTU}", 1) for i in range(50)], 50: [entry(99, NTU, 9)]}
    route = respx_mock.get(url__regex=AFFIL_URL).mock(side_effect=lambda r: httpx.Response(200, json={
        "search-results": {"opensearch:totalResults": "51", "entry": pages[int(r.url.params["start"])]}}))
    cands = await affiliation.search_candidates(ElsevierClient("k", backoff_base=0, rate_per_sec=1000), NTU)
    assert len(cands) == 51 and route.call_count == 2


def test_claude_classify_sends_candidates_and_reads_kinds():
    import json as _json

    from app.ai.affiliations import classify
    from app.ai.claude import ClaudeWriter
    from tests.test_ai_service import fake_client, response
    sent = {}

    def create(**kw):
        sent.update(kw)
        return response(_json.dumps({"items": [{"af_id": "60000001", "kind": "other"}]}))

    cands = [Candidate("60000001", "National Taiwan University Press Ltd", "Taipei", 50)]
    writer = ClaudeWriter("key", "m", client=fake_client(create), effort="low")
    assert classify(writer, NTU, cands) == {"60000001": "other"}
    assert "National Taiwan University Press Ltd" in sent["messages"][0]["content"]
    assert sent["output_config"]["format"]["schema"]["properties"]["items"]["items"]["properties"]["kind"]["enum"] == \
        ["main", "self", "other", "unrelated"]
