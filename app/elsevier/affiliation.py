"""學校的 Scopus 機構代碼（AF-ID）：用英文校名查 Scopus Affiliation Search，查到後存起來重複使用。

校名片語會比對到名稱包含它的其他機構（台大 ⊂ 台科大、台大醫院、台藝大），查詢時要用代碼排除，見
scopus.build_query。搜尋結果中名稱包含本校校名的機構逐一分類：
- 他機構（other）：他校（「National Taiwan University of …」）與醫院，排除只掛在它們代碼下的論文
- 本校（self）：學院、研究所等（「College of Engineering, National Taiwan University」），掛在這些代碼下的論文保留
規則分不出來的交給 Claude（有設定 Key 時）；都分不出來的不排除，與只看 mapping 學校時相同。
"""

import asyncio
import json
import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from app.db.models import SchoolAffiliation
from app.elsevier.client import ElsevierClient

SEARCH_PATH = "/content/search/affiliation"
PAGE_SIZE = 50
MAX_RESULTS = 500   # 台大底下的學院、研究所各有代碼，名稱包含校名的機構可能上百個
# 查詢式長度有限（見 ref_selfcite.MAX_QUERY）：本校只帶論文最多的幾個學院代碼，他機構也只取論文最多的幾個
MAX_OWN_IDS = 8
MAX_OTHERS = 12

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Candidate:
    af_id: str
    name: str
    city: str
    doc_count: int


def name_key(name: str) -> str:
    """比對校名用：忽略大小寫、空白、標點與開頭的 The（Sun Yat-sen = Sun Yat-Sen = Sun Yat Sen）。"""
    key = re.sub(r"[^0-9a-z]", "", name.lower())
    return key[3:] if key.startswith("the") else key


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


async def search_candidates(client: ElsevierClient, school_en: str) -> list[Candidate]:
    clean = " ".join(re.sub(r'["()]', " ", school_en).split())
    out: dict[str, Candidate] = {}
    start = 0
    while start < MAX_RESULTS:
        data = await client.get_json(SEARCH_PATH, {"query": f'AFFIL("{clean}") AND AFFILCOUNTRY(Taiwan)',
                                                   "count": PAGE_SIZE, "start": start}, use_cache=False, store=False)
        result = data.get("search-results", {})
        entries = result.get("entry", [])
        for e in entries:
            af_id = str(e.get("dc:identifier", "")).replace("AFFILIATION_ID:", "")
            if af_id.isdigit():
                out.setdefault(af_id, Candidate(af_id, e.get("affiliation-name") or "", e.get("city") or "",
                                                _int(e.get("document-count"))))
        start += PAGE_SIZE
        if len(entries) < PAGE_SIZE or start >= _int(result.get("opensearch:totalResults")):
            break
    return list(out.values())


def pick(school_en: str, candidates: list[Candidate]) -> Candidate | None:
    """名稱與校名完全相同（忽略大小寫與標點）者中論文數最多的那筆（學校本部）；沒有完全相同的就不猜。"""
    same = [c for c in candidates if name_key(c.name) == name_key(school_en)]
    return max(same, key=lambda c: c.doc_count) if same else None


SELF, OTHER, UNKNOWN = "self", "other", "unknown"
# 接在校名後面時表示本校的下屬單位（National Taiwan University College of Medicine）
SUBUNIT_WORDS = {"college", "school", "graduate", "institute", "department", "dept", "faculty", "division", "center",
                 "centre", "program", "programme", "office", "library", "laboratory", "lab", "research"}


@dataclass(frozen=True)
class Related:
    """名稱包含本校校名的其他機構。by：rule（規則）、ai（Claude）或 none（分不出來，不排除）。"""
    af_id: str
    name: str
    doc_count: int
    kind: str
    by: str


def _word_list(name: str) -> list[str]:
    return re.findall(r"[0-9a-z]+", name.lower())


def rule_kind(school_en: str, name: str) -> str | None:
    """依名稱判斷是本校單位（self）還是他機構（other）；判斷不了回傳 None。醫院一律視為他機構，
    與 mapping 把成大醫院列為獨立對象一致。"""
    own, words = _word_list(school_en), _word_list(name)
    at = next((i for i in range(len(words) - len(own) + 1) if words[i:i + len(own)] == own), None)
    if at is None or not own:
        return None
    head, tail = words[:at], words[at + len(own):]
    if any(w.startswith("hospital") for w in head + tail):
        return OTHER
    if not tail:
        return SELF            # 「College of Engineering, National Taiwan University」
    if tail[0] == "of":
        return OTHER           # 「National Taiwan University of Science and Technology」
    if not head and tail[0] in SUBUNIT_WORDS:
        return SELF            # 「National Taiwan University College of Medicine」
    return None


def contained(school_en: str, candidates: Iterable[Candidate], main_id: str | None) -> list[Candidate]:
    """名稱包含本校校名、但不是本校主代碼的候選。"""
    own = name_key(school_en)
    return [c for c in candidates if c.af_id != main_id and own in name_key(c.name) and name_key(c.name) != own]


# Claude 分類：(校名, 候選) → {AF-ID: main／self／other／unrelated}；沒有設定 Key 時為 None
Classifier = Callable[[str, list[Candidate]], dict[str, str]]


def get(session: Session, school_en: str) -> SchoolAffiliation | None:
    return session.get(SchoolAffiliation, name_key(school_en))


def af_ids(session: Session, schools: Iterable[str]) -> dict[str, str]:
    """{校名: AF-ID}，只含已確定代碼的學校。"""
    out = {}
    for s in schools:
        row = get(session, s)
        if row is not None and row.af_id:
            out[s] = row.af_id
    return out


def candidates_of(row: SchoolAffiliation | None) -> list[Candidate]:
    return [Candidate(**c) for c in json.loads(row.candidates_json or "[]")] if row else []


def related_of(row: SchoolAffiliation | None) -> list[Related]:
    return [Related(**r) for r in json.loads(row.related_json or "[]")] if row else []


def _needs_search(row: SchoolAffiliation | None) -> bool:
    return row is None or not row.af_id or row.related_json is None


async def _classify(classifier: Classifier | None, school: str, cands: list[Candidate]) -> dict[str, str]:
    if classifier is None or not cands:
        return {}
    try:
        answer = await asyncio.to_thread(classifier, school, cands)
    except Exception as e:   # Claude 失敗時改用規則的結果，不影響分析
        log.warning("Claude 判斷 %s 的機構失敗：%s", school, e)
        return {}
    ids = {c.af_id for c in cands}
    return {k: v for k, v in answer.items() if k in ids and v in ("main", SELF, OTHER, "unrelated")}


async def _relations(school: str, cands: list[Candidate], main: Candidate | None,
                     classifier: Classifier | None) -> tuple[Candidate | None, str | None, list[Related]]:
    """（主代碼, 主代碼由誰判定, 名稱包含本校校名的機構分類）。"""
    inner = contained(school, cands, main.af_id if main else None)
    kinds = {c.af_id: rule_kind(school, c.name) for c in inner}
    unsure = [c for c in inner if kinds[c.af_id] is None]
    asked = await _classify(classifier, school, cands if main is None else unsure)
    main_by = "auto" if main else None
    if main is None:
        chosen = [c for c in cands if asked.get(c.af_id) == "main"]
        if chosen:
            main, main_by = max(chosen, key=lambda c: c.doc_count), "ai"
            inner = contained(school, cands, main.af_id)
    related = []
    for c in inner:
        kind, by = kinds.get(c.af_id) or asked.get(c.af_id), "rule" if kinds.get(c.af_id) else "ai"
        if kind == "main":
            kind = SELF        # Claude 認為也是本校的其他代碼
        if kind not in (SELF, OTHER):
            kind, by = UNKNOWN, "none"
        related.append(Related(c.af_id, c.name, c.doc_count, kind, by))
    return main, main_by, related


async def resolve(session: Session, client: ElsevierClient, schools: Iterable[str],
                  classifier: Classifier | None = None) -> list[str]:
    """查出還沒有代碼或還沒分類過的學校，回傳仍沒有主代碼的校名。人工指定的代碼不會被改掉。

    全部查完才寫入：查詢期間不能持有寫入交易，否則 client 記錄額度時會遇到 database is locked。
    """
    todo = [s for s in dict.fromkeys(schools) if _needs_search(get(session, s))]
    found = dict(zip(todo, await asyncio.gather(*(search_candidates(client, s) for s in todo))))
    manual, mains = {}, {}
    for school, cands in found.items():
        row = get(session, school)
        manual[school] = bool(row is not None and row.matched_by == "manual" and row.af_id)
        main = next((c for c in cands if c.af_id == row.af_id), None) if manual[school] else pick(school, cands)
        mains[school] = main or (Candidate(row.af_id, row.af_name or "", "", 0) if manual[school] else None)
    relations = await asyncio.gather(*(_relations(s, found[s], mains[s], classifier) for s in todo))
    results = {s: (rel, manual[s]) for s, rel in zip(todo, relations)}
    unresolved = []
    for school, ((main, main_by, related), manual) in results.items():
        cands = found[school]
        row = get(session, school)
        if row is None:
            row = SchoolAffiliation(school_key=name_key(school))
            session.add(row)
        row.school_en = school
        if not manual:
            row.af_id = main.af_id if main else None
            row.af_name = main.name if main else None
            row.matched_by = main_by or "auto"
        row.candidates_json = json.dumps([asdict(c) for c in cands[:10]], ensure_ascii=False)
        row.related_json = json.dumps([asdict(r) for r in related], ensure_ascii=False)
        row.updated_at = datetime.now()
        if not row.af_id:
            unresolved.append(school)
    session.commit()
    return unresolved


def query_scope(session: Session, schools: Iterable[str]) -> tuple[dict[str, tuple[str, ...]], dict[str, list[tuple[str, str]]]]:
    """建立查詢用的（af_ids, extra）：本校主代碼加上論文最多的學院代碼；mapping 以外要排除的他機構。"""
    schools = list(schools)
    mapped = {name_key(s) for s in schools}
    ids: dict[str, tuple[str, ...]] = {}
    extra: dict[str, list[tuple[str, str]]] = {}
    for school in schools:
        row = get(session, school)
        related = sorted(related_of(row), key=lambda r: -r.doc_count)
        if row is not None and row.af_id:   # 沒有主代碼時查詢式會出現「待查」，建立分析前必須先補齊
            ids[school] = (row.af_id, *[r.af_id for r in related if r.kind == SELF][:MAX_OWN_IDS])
        others = [(r.name, r.af_id) for r in related if r.kind == OTHER and name_key(r.name) not in mapped]
        if others:
            extra[school] = others[:MAX_OTHERS]
    return ids, extra


def set_manual(session: Session, school_en: str, af_id: str) -> None:
    """人工指定代碼；名稱從候選清單帶入（不在清單中的代碼名稱留空）。"""
    af_id = af_id.strip()
    if not af_id.isdigit():
        raise ValueError("機構代碼必須是數字")
    row = get(session, school_en)
    if row is None:
        row = SchoolAffiliation(school_key=name_key(school_en), candidates_json="[]")
        session.add(row)
    match = next((c for c in candidates_of(row) if c.af_id == af_id), None)
    row.school_en = school_en
    row.af_id = af_id
    row.af_name = match.name if match else None
    row.matched_by = "manual"
    row.updated_at = datetime.now()
    session.commit()
