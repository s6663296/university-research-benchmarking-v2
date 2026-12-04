"""Scopus Search：以單位英文名稱取得期間內所有論文（設計 §6 步驟 4）。"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from app.elsevier.affiliation import name_key
from app.elsevier.client import ElsevierClient, ElsevierError
from app.textnorm import split_names

SEARCH_PATH = "/content/search/scopus"
PAGE_SIZE = 200  # 只取 id 時一頁最多 200 筆；不指定 field 的完整欄位一頁只能 25 筆
FIELDS = "dc:identifier,eid"


# 系所名稱與校名之間允許的字數：可容納「Department of Finance, College of Management and Center for
# Research in Econometric Theory and Applications, National Taiwan University」這類夾了中心名稱的寫法
NEAR = 15
MISSING_AF_ID = "待查"


def _clean(text: str) -> str:
    """移除會破壞查詢語法的引號與括號，以及 mapping 備註混入的中文（如「(沒有論文)」）。"""
    text = re.sub(r"[　-鿿＀-￯]+", " ", text)
    return " ".join(re.sub(r'["()]', " ", text).split())


def _school_part(name: str) -> str | None:
    """「系所, 校名」或「校名, 系所」中含 University 的那一段；都沒有時取最後一段。"""
    if "," not in name:
        return None
    first, *_, last = [part.strip() for part in name.split(",")]
    for part in (last, first):
        if "universit" in part.lower():
            return part
    return last


def school_names(dept_ens: Iterable[str]) -> list[str]:
    """mapping 中出現過、含 University 的英文校名，不分大小寫去重、保留第一次出現的寫法。"""
    seen: dict[str, str] = {}
    for en in (n for value in dept_ens for n in split_names(value) if n):
        name = _school_part(_clean(en))
        if name and "universit" in name.lower():
            seen.setdefault(name.lower(), name)
    return list(seen.values())


def _split(name: str, schools: list[str]) -> tuple[str, str | None]:
    """把英文名稱拆成（系所, 校名）；優先比對已知校名（最長者優先），找不到才依逗號切。"""
    lower = name.lower()
    for school in sorted(schools, key=len, reverse=True):
        s = school.lower()
        if lower.endswith(s) and len(lower) > len(s):
            return name[: -len(s)].strip(" ,"), school
        if lower.startswith(s) and len(lower) > len(s):
            return name[len(s):].strip(" ,"), school
    school = _school_part(name)
    if school is None:
        return name, None
    parts = [part.strip() for part in name.split(",")]
    parts.remove(school)
    return ", ".join(parts), school


def _dept_terms(dept: str) -> str:
    """系所片語；名稱含 and 時加上省略 and 的寫法（Scopus 忽略「&」，「Industrial & Information」等同少了 and）。"""
    terms = [dept]
    without_and = " ".join(w for w in dept.split() if w.lower() != "and")
    if without_and != dept:
        terms.append(without_and)
    quoted = " OR ".join(f'"{t}"' for t in terms)
    return f"({quoted})" if len(terms) > 1 else quoted


def overlapping_schools(schools: Iterable[str]) -> list[str]:
    """校名包含其他已知校名、或被其他校名包含的學校（台大與台科大）：查詢這些學校的系所時需要機構代碼。"""
    keys = {name_key(s): s for s in (_clean(s) for s in schools)}
    return [s for k, s in keys.items() if any(k != o and (k in o or o in k) for o in keys)]


# af_ids 的值：一個代碼，或本校主代碼加上主要學院、研究所的代碼
AfIds = Mapping[str, "str | Sequence[str]"]
# 名稱包含本校校名、mapping 中沒有的他機構（醫院、他校）：{本校校名: [(機構名稱, AF-ID), ...]}
ExtraOthers = Mapping[str, Sequence[tuple[str, str]]]


def _af(ids: Sequence[str]) -> str:
    clauses = [f"AF-ID({i})" for i in dict.fromkeys(ids)]
    return clauses[0] if len(clauses) == 1 else "(" + " OR ".join(clauses) + ")"


def _ids(value: "str | Sequence[str] | None") -> tuple[str, ...]:
    if not value:
        return (MISSING_AF_ID,)
    return (value,) if isinstance(value, str) else tuple(value)


def extra_of(extra: ExtraOthers | None, school: str) -> list[tuple[str, str]]:
    return [tuple(o) for o in {name_key(k): v for k, v in (extra or {}).items()}.get(name_key(school), [])]


def build_query(dept_en: str, year_from: int, year_to: int, schools: Iterable[str] = (),
                af_ids: AfIds | None = None, extra: ExtraOthers | None = None) -> str:
    """系所片語與校名片語須出現在同一機構字串的鄰近位置（W/NEAR，不分先後）。

    不加引號時 Scopus 只要求各字出現在論文任一機構中：台大資管 2021–2025 會抓到 2914 篇，
    其中多為北商大、高科大、政大等他校論文；整段加引號又會漏掉「National Taiwan University,
    Department of …」或中間夾「College of Management」的寫法。

    校名片語也會比對到名稱包含它的他校（台大 ⊂ 台科大），所以排除「在他校機構代碼（AF-ID）下、卻不在本校
    代碼下」的論文。不能直接用 AF-ID 限定本校：Scopus 有些論文掛在學院層級或合校前的舊代碼（台大工學院、
    交大），2026-11-22 實測全部 201 個單位會漏掉 37 篇；也不能用校名字串排除他校同名系所，那會把兩校合著
    的論文整篇刪掉。af_ids 是 {校名: AF-ID}；缺代碼時查詢式含「AF-ID(待查)」，建立分析前必須先補齊。
    extra 是 mapping 以外、名稱也包含本校校名的機構（台大醫院、台藝大），一併排除；所有他機構合成一個條件，
    本校可以有多個代碼（主代碼與主要學院），掛在其中任一個下的論文都保留。

    mapping 的英文名稱可用分號分隔多個（系所改名、同一系所的不同寫法）：各名稱的 AFFIL 以 OR 合成一個查詢，
    兩個名稱都比對到的論文只算一次。只有一個名稱時，查詢式與以前完全相同（快取與舊分析不受影響）。
    """
    cleaned = [_clean(s) for s in schools]
    ids = {name_key(k): v for k, v in (af_ids or {}).items()}
    parts = [_name_clause(name, cleaned, ids, extra) for name in split_names(dept_en) if name]
    period = f"AFFILCOUNTRY(Taiwan) AND PUBYEAR > {year_from - 1} AND PUBYEAR < {year_to + 1}"
    if len({excl for _, excl in parts}) == 1:
        # 各名稱排除的他校相同（通常是同一校）：AND NOT 的優先順序最低，放在最後並加括號
        affil = parts[0][0] if len(parts) == 1 else "(" + " OR ".join(a for a, _ in parts) + ")"
        return f"{affil} AND {period}" + "".join(f" AND NOT ({e})" for e in parts[0][1])
    # 各名稱屬於不同學校、要排除的他校不同：排除條件留在各自名稱的括號內
    groups = [f"({a}" + "".join(f" AND NOT ({e})" for e in excl) + ")" if excl else a for a, excl in parts]
    return f"({' OR '.join(groups)}) AND {period}"


def _name_clause(name: str, schools: list[str], ids: dict, extra: ExtraOthers | None) -> tuple[str, tuple[str, ...]]:
    """單一英文名稱的 AFFIL 片語，以及要排除的「只在他機構 AF-ID 下」條件。"""
    dept, school = _split(_clean(name), schools)
    if school is None:
        return f'AFFIL("{dept}")', ()
    own = name_key(school)
    others = [i for other in schools if name_key(other) != own and own in name_key(other)
              for i in _ids(ids.get(name_key(other)))]
    others += [af_id for _, af_id in extra_of(extra, school)]
    if not others:
        return f'AFFIL({_dept_terms(dept)} W/{NEAR} "{school}")', ()
    excl = f"{_af(others)} AND NOT {_af(_ids(ids.get(own)))}"
    return f'AFFIL({_dept_terms(dept)} W/{NEAR} "{school}")', (excl,)


@dataclass(frozen=True)
class ScopusDoc:
    scopus_id: str
    eid: str


async def search_docs(client: ElsevierClient, query: str, *, use_cache: bool, strict: bool = False) -> list[ScopusDoc]:
    docs: dict[str, ScopusDoc] = {}
    cursor = "*"
    cursors = set()
    expected = None
    while True:
        cursors.add(cursor)
        params = {"query": query, "count": PAGE_SIZE, "field": FIELDS, "cursor": cursor}
        data = await client.get_json(SEARCH_PATH, params, use_cache=use_cache)
        result = data.get("search-results", {})
        reported = result.get("opensearch:totalResults")
        if strict and (not str(reported).isdigit() or (expected is not None and int(reported) != expected)):
            raise ElsevierError(200, True, "Scopus 分頁總筆數缺漏或變動，無法確認完整性")
        total = expected = int(reported or 0)
        page = [e for e in result.get("entry", []) if "eid" in e and "dc:identifier" in e]
        for e in page:
            sid = e["dc:identifier"].replace("SCOPUS_ID:", "")
            docs.setdefault(sid, ScopusDoc(sid, e["eid"]))
        next_cursor = result.get("cursor", {}).get("@next")
        if total == 0 or not page or not next_cursor or next_cursor in cursors or len(docs) >= total:
            if strict and len(docs) != total:
                raise ElsevierError(200, True, f"Scopus 分頁不完整（收到 {len(docs)}／{total} 篇）")
            return list(docs.values())
        cursor = next_cursor
