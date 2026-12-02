"""Scopus Citation Overview 的 exclude-self：引用文與被引文有任一共同作者，即算自我引用。

與 inset_selfcite（只扣單位論文之間的互相引用）定義不同，排除得較多（2026-11-30 中央財金 25 篇約少 15%）。
被引數仍取自 SciVal；同一批論文各查一次含／排除自我引用，相減即為每篇的自我引用數。
這支 API 只在其中一組 Key 開通，client 會把請求只送給有權限的 Key。
一次最多 25 篇、只扣 1 次額度。
"""

import asyncio

from app.elsevier.client import CITATION_OVERVIEW_PATH, ElsevierClient
from app.elsevier.inset_selfcite import as_list
from app.elsevier.scival import batches


def parse_totals(data: dict) -> dict[str, int]:
    """每篇論文的總被引數（期間之前 + 期間內 + 期間之後）。回應的順序不一定與請求相同，以識別碼對應。"""
    matrix = (((data.get("abstract-citations-response") or {}).get("citeInfoMatrix") or {})
              .get("citeInfoMatrixXML") or {}).get("citationMatrix") or {}
    totals = {}
    for info in as_list(matrix.get("citeInfo")):
        sid = str(info.get("dc:identifier") or "").removeprefix("SCOPUS_ID:")
        if sid:
            totals[sid] = sum(int(info.get(k) or 0) for k in ("pcc", "rangeCount", "lcc"))
    return totals


class CitationOverviewSelfCitations:
    """與 InSetSelfCitations 同樣的 count 介面，executor 照同一流程扣除。"""

    BATCH = 25

    def __init__(self, client: ElsevierClient, *, year_from: int, year_to: int, use_cache: bool = True):
        self.client = client
        self.date = f"{year_from}-{year_to}"
        self.use_cache = use_cache
        # 首頁進度讀這些欄位；這個方法不下載參考文獻、不用 Scopus 查詢
        self.refs_total = self.refs_done = self.searches = 0

    async def count(self, ids: list[str], citations: dict[str, int | None], *,
                    query: str | None = None) -> dict[str, int]:
        cited = sorted({s for s in ids if (citations.get(s) or 0) > 0})
        found = await asyncio.gather(*(self._batch(b) for b in batches(cited, self.BATCH)))
        return {sid: n for part in found for sid, n in part.items() if n > 0}

    async def _batch(self, ids: list[str]) -> dict[str, int]:
        params = {"scopus_id": ",".join(ids), "date": self.date}
        include, exclude = await asyncio.gather(
            self.client.get_json(CITATION_OVERVIEW_PATH, params, use_cache=self.use_cache),
            self.client.get_json(CITATION_OVERVIEW_PATH, {**params, "citation": "exclude-self"},
                                 use_cache=self.use_cache))
        with_self, without = parse_totals(include), parse_totals(exclude)
        return {sid: max(with_self.get(sid, 0) - without.get(sid, 0), 0) for sid in ids}
