"""異常偵測：查無資料或數字異常時標「待人工確認」，不當成 0（設計 §8）。"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Anomaly, Run, RunPublication, RunUnit, Unit

KIND_LABELS = {
    "zero_results": "Scopus 查到 0 篇",
    "count_change": "篇數與上一版差異過大",
    "missing_teacher": "缺教師數",
    "fetch_failed": "抓取失敗",
    "scival_missing": "SciVal 缺少部分論文",
}
# 待確認頁「解決方法」欄：給承辦的行政人員看，用頁面上看得到的名稱，每步一行、動詞開頭。
# steps 要照順序做；choices 是依情況二選一（標籤, 做法）；note 放原因或例外，顯示在最下面
@dataclass(frozen=True)
class Hint:
    steps: tuple[str, ...] = ()
    choices: tuple[tuple[str, str], ...] = ()
    note: str = ""


KIND_HINTS = {
    "zero_results": Hint(
        steps=("到「對標學校資料表」核對英文系名",
               "改好後到「分析設定」重新建立分析"),
        note="這個系確實沒有論文（例如剛成立）：在備註寫下原因，按「標為已確認」"),
    "count_change": Hint(
        choices=(("有原因（合併、改名）", "在備註寫下原因，按「標為已確認」"),
                 ("找不到原因", "到「對標學校資料表」核對英文系名，再重新建立分析"))),
    "missing_teacher": Hint(
        steps=("到「教師人數統計表」填上人數",
               "到「分析設定」重新建立分析"),
        note="按「重新抓取」不會補上教師人數"),
    "fetch_failed": Hint(
        steps=("按「重新抓取」再試一次",
               "確認在校內網路，或已連上學校 VPN",
               "回首頁按「檢查連線」"),
        note="還是失敗：把說明欄的文字傳給系統管理人員"),
    "scival_missing": Hint(
        choices=(("不急", "一週後再按「重新抓取」"),
                 ("急著出報告", "在備註寫「SciVal 尚未收錄」，按「標為已確認」")),
        note="新收錄的論文要等 SciVal 每週更新才有指標；篇數少時對結果影響很小"),
}
# 重新抓取後同一個問題還在：附在說明後面，之後重算也保留，匯出的報表一併帶到
UNCHANGED_AFTER_REFETCH = {
    "scival_missing": "重新抓取後結果相同：Scopus 新收錄的論文要等 SciVal 每週更新後才有指標",
}
UNCHANGED_DEFAULT = "重新抓取後結果相同"
MISSING_IDS_SHOWN = 5


def unchanged_note(kind: str) -> str:
    return UNCHANGED_AFTER_REFETCH.get(kind, UNCHANGED_DEFAULT)


def mark_unchanged(found: list[Anomaly], before: dict[tuple[int | None, str], str], refetched) -> None:
    """before：重算前待確認的 (單位, 類型) → 說明。重新抓取過的單位仍有同類問題，或先前已加註的，附上註記。"""
    for a in found:
        old = before.get((a.unit_id, a.kind))
        note = "；" + unchanged_note(a.kind)
        if old is not None and (a.unit_id in refetched or old.endswith(note)):
            a.detail += note


def _previous_count(session: Session, run: Run, unit: Unit) -> tuple[int, int] | None:
    """上一個期間相同的已完成版本中，同一（學校, 中大系所, 英文名稱）的篇數：(run_id, 篇數)。

    期間不同時篇數本來就不同（例如 2 年對 5 年），不能拿來比。"""
    row = session.execute(
        select(RunUnit.run_id, RunUnit.eid_count)
        .join(Unit, Unit.id == RunUnit.unit_id).join(Run, Run.id == RunUnit.run_id)
        .where(Run.id < run.id, Run.status == "done", RunUnit.status == "done",
               Run.period_from == run.period_from, Run.period_to == run.period_to,
               Unit.school == unit.school, Unit.ncu_dept == unit.ncu_dept, Unit.dept_en == unit.dept_en)
        .order_by(Run.id.desc()).limit(1)).first()
    return (row.run_id, row.eid_count) if row and row.eid_count is not None else None


def _missing_in_scival(session: Session, run_id: int, unit_id: int) -> list[str]:
    from app.runs.executor import pub_fields  # executor 匯入本模組，延後匯入避免循環

    rows = session.execute(select(RunPublication.scopus_id, RunPublication.metrics_json).where(
        RunPublication.run_id == run_id, RunPublication.unit_id == unit_id)).all()
    return sorted(sid for sid, t in rows if t and not pub_fields(t).get("in_scival", True))


def detect(session: Session, run_id: int, threshold: float) -> list[Anomaly]:
    run = session.get(Run, run_id)
    found: list[Anomaly] = []

    def add(ru: RunUnit, kind: str, detail: str):
        found.append(Anomaly(run_id=run_id, unit_id=ru.unit_id, kind=kind, detail=detail, status="open"))

    for ru in session.scalars(select(RunUnit).where(RunUnit.run_id == run_id).order_by(RunUnit.id)):
        unit = session.get(Unit, ru.unit_id)
        if ru.status == "failed":
            add(ru, "fetch_failed", ru.error or "抓取失敗")
        elif ru.status == "done":
            if ru.eid_count == 0:
                add(ru, "zero_results", f"查詢沒有結果，請檢查 mapping 的英文名稱：{unit.dept_en}")
            else:
                prev = _previous_count(session, run, unit)
                if prev and prev[1] > 0 and abs(ru.eid_count - prev[1]) / prev[1] > threshold:
                    add(ru, "count_change", f"上一版（分析 #{prev[0]}）{prev[1]} 篇，本次 {ru.eid_count} 篇")
                missing = _missing_in_scival(session, run_id, ru.unit_id)
                if missing:   # 列出 Scopus ID，方便到 Scopus 核對
                    ids = "、".join(missing[:MISSING_IDS_SHOWN]) + (" 等" if len(missing) > MISSING_IDS_SHOWN else "")
                    add(ru, "scival_missing", f"Scopus {ru.eid_count} 篇中有 {len(missing)} 篇 SciVal 沒有回傳指標（{ids}）")
        teachers = ru.publication_teacher_total
        if teachers is None or (teachers == 0 and not run.uses_teacher_years):
            missing_years = [str(d["academic_year"]) for d in ru.publication_teacher_details if d["count"] is None]
            reason = f"缺 {'、'.join(missing_years)} 學年度教師數" if missing_years else "缺教師數或教師數為 0"
            add(ru, "missing_teacher", f"{reason}，師均顯示待確認；補齊教師數後可重新建立分析")
    return found


def resolve_anomaly(session: Session, anomaly_id: int, note: str) -> None:
    a = session.get(Anomaly, anomaly_id)
    a.status = "confirmed"
    a.resolution_note = note.strip() or None
    session.commit()
