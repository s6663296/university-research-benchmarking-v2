"""測試用：建立可執行的分析（mapping + 教師數 + run）與模擬 Elsevier 伺服器。"""

import json
import re
from dataclasses import dataclass, field
from datetime import date

import httpx

from app.elsevier.client import ElsevierClient
from app.mapping.service import import_mapping
from app.runs.scope import RunConfig
from app.runs.service import create_run
from app.teachers.moe import import_moe
from app.teachers.service import auto_link
from tests.elsevier_fixtures import (ABSTRACT_URL, AFFIL_URL, CITATION_OVERVIEW_URL, SCIVAL_URL, SCOPUS_URL, abstract_full,
                                     affiliation_handler, ids67, scival_handler)
from tests.mapping_builder import sample_mapping
from tests.moe_builder import sample_moe

TODAY = date(2026, 10, 30)

# 英文名稱中的關鍵字 → 該單位的論文（取自錄下的 67 篇）
PAPERS = {
    "Information Management, National Central": slice(0, 20),
    "Information Management, National Taiwan": slice(20, 40),
    "Management Information Systems, National Chengchi": slice(40, 50),
    "Finance, National Central": slice(50, 60),
    "Accounting, National Central": slice(60, 67),
    "Finance, National Taiwan": slice(0, 0),
}


def default_config(**kw) -> RunConfig:
    base = dict(year_from=2021, year_to=2025, ncu_depts=("資訊管理學系",),
                comparisons=frozenset({"benchmark", "college"}), schools=("台大", "政治"),
                custom_unit_ids=(), academic_year=114, teacher_column="total")
    base.update(kw)
    return RunConfig(**base)


def seed(session) -> None:
    v, _ = import_mapping(session, "m.xlsx", sample_mapping())
    imp = import_moe(session, "moe.xlsx", sample_moe(range(105, 115)))
    auto_link(session, v.id, imp.id)


def remove_publication_teacher_year(ru, year=110):
    detail = json.loads(ru.teacher_detail_json)
    annual = next(d for d in detail["publication_years"] if d["academic_year"] == year)
    annual.update(count=None, source="missing", rows=[])
    annual.pop("override", None)
    ru.teacher_detail_json = json.dumps(detail)


@dataclass
class FakeElsevier:
    """依查詢字串回傳論文；fail 中的關鍵字回傳指定的 HTTP 狀態；refs 是論文 → 它引用的 Scopus ID。

    abstract_status：Abstract Retrieval 一律回這個 HTTP 狀態（模擬排除自我引用這一步失敗）。
    co_self：Citation Overview 的每篇自我引用數（含自引一律回 100 次，排除時回 100 減此數）；co_status 同 abstract_status。
    """
    papers: dict = field(default_factory=lambda: dict(PAPERS))
    fail: dict = field(default_factory=dict)
    refs: dict = field(default_factory=dict)
    abstract_status: int | None = None
    scopus_calls: list = field(default_factory=list)
    abstract_calls: list = field(default_factory=list)
    co_self: dict = field(default_factory=dict)
    co_status: int | None = None

    @staticmethod
    def _found(ids: list[str]) -> httpx.Response:
        entries = [{"dc:identifier": f"SCOPUS_ID:{i}", "eid": f"2-s2.0-{i}"} for i in ids] \
            or [{"error": "Result set was empty"}]
        return httpx.Response(200, json={"search-results": {
            "opensearch:totalResults": str(len(ids)), "cursor": {"@next": "END"}, "entry": entries}})

    def scopus(self, request: httpx.Request) -> httpx.Response:
        query = request.url.params["query"]
        self.scopus_calls.append(query)
        match = re.search(r"AFFIL\(([^)]+)\)", query)
        if match is None:  # 連線檢查
            return httpx.Response(200, json={"search-results": {"opensearch:totalResults": "1", "entry": []}})
        name = re.sub(r'"\s*W/\d+\s*"', ", ", match.group(1)).strip('"')  # 還原成「系所, 校名」
        for key, status in self.fail.items():
            if key in name:
                return httpx.Response(status)
        if request.url.params.get("cursor") == "END":
            return httpx.Response(200, json={"search-results": {"opensearch:totalResults": "0", "entry": []}})
        found = next((ids67()[s] for k, s in self.papers.items() if k in name), [])
        cited = set(re.findall(r"REF\((\d+)\)", query))
        if cited:   # (單位查詢) AND (REF(P1) OR …)：只留引用了其中任一篇的論文
            found = [i for i in found if cited & set(self.refs.get(i, []))]
        return self._found(found)

    def abstract(self, request: httpx.Request) -> httpx.Response:
        sid = request.url.path.rsplit("/", 1)[-1]
        if self.abstract_status is not None:
            return httpx.Response(self.abstract_status)
        self.abstract_calls.append(sid)
        return httpx.Response(200, json=abstract_full(self.refs.get(sid, [])))

    def citation_overview(self, request: httpx.Request) -> httpx.Response:
        if self.co_status is not None:   # 403 時與實際一樣帶「沒開通」的狀態
            return httpx.Response(self.co_status, headers={"X-ELS-Status": "AUTHENTICATION_ERROR"}
                                  if self.co_status == 403 else {})
        exclude = request.url.params.get("citation") == "exclude-self"
        infos = [{"dc:identifier": f"SCOPUS_ID:{i}", "pcc": "0", "lcc": "0",
                  "rangeCount": str(100 - (self.co_self.get(i, 0) if exclude else 0))}
                 for i in request.url.params["scopus_id"].split(",")]
        return httpx.Response(200, json={"abstract-citations-response": {
            "citeInfoMatrix": {"citeInfoMatrixXML": {"citationMatrix": {"citeInfo": infos}}}}})

    def install(self, respx_mock) -> None:
        respx_mock.get(url__regex=SCOPUS_URL).mock(side_effect=self.scopus)
        respx_mock.get(url__regex=ABSTRACT_URL).mock(side_effect=self.abstract)
        respx_mock.get(url__regex=CITATION_OVERVIEW_URL).mock(side_effect=self.citation_overview)
        respx_mock.get(url__regex=SCIVAL_URL).mock(side_effect=scival_handler)
        respx_mock.get(url__regex=AFFIL_URL).mock(side_effect=affiliation_handler)


def fake_client() -> ElsevierClient:
    return ElsevierClient("k", backoff_base=0, rate_per_sec=1000, max_retries=0)


def make_run(session, **kw):
    """測試資料只模擬了 SciVal Publication Set 的自我引用（FakeElsevier），固定用這個策略，
    不跟著系統預設（2026-12-08 起預設改為 Citation Overview）。"""
    seed(session)
    from app.db.models import AppSetting
    from app.db.settings_store import set_setting
    if session.get(AppSetting, "self_citation_strategy") is None:     # 測試自己設過的就照它
        set_setting(session, "self_citation_strategy", "scival_pubset_ref")
    return create_run(session, default_config(**kw), today=TODAY)
