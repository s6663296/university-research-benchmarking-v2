"""產生、儲存與判斷 AI 摘要是否仍符合目前的資料。"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.ai.baseline import baseline_for
from app.ai.inputs import college_input, dept_input, input_hash
from app.ai.prompts import system_prompt
from app.db.models import AiSummary, Run
from app.funding.service import run_colleges
from app.runs.scope import RunConfig


@dataclass
class SummaryDraft:
    """兩欄版面：summary（現況／優勢）對 challenges（挑戰／機會）；
    有前期時再一頁 comparison（本系所變化）對 rival_changes（競爭學校變化）。"""
    summary: str
    comparison: str | None
    has_baseline: bool = False  # 有前期卻沒有比較說明時，報告不能寫「無前期資料可比較」
    challenges: str | None = None
    rival_changes: str | None = None
    baseline_period: str | None = None  # 前期分析的期間（例如 2020-2024），比較頁標在標題下；前期已刪除時為 None


class SummaryWriter(Protocol):
    def write(self, system: str, payload: dict) -> SummaryDraft: ...


class AiError(Exception):
    """message 是可直接顯示給承辦人的白話中文。"""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _payload(session: Session, run: Run, kind: str, key: str) -> dict:
    return dept_input(session, run, key) if kind == "dept" else college_input(session, run, key)


def _baseline_id(session: Session, run: Run, kind: str, key: str) -> int | None:
    if kind == "college":
        return run.ai_baseline_run_id
    base = baseline_for(session, run, key)
    return base.id if base else None


def _row(session: Session, run_id: int, kind: str, key: str) -> AiSummary | None:
    return session.scalars(select(AiSummary).where(
        AiSummary.run_id == run_id, AiSummary.kind == kind, AiSummary.key == key)).first()


def generate(session: Session, run: Run, kind: str, key: str, writer: SummaryWriter,
             tone: str, model: str) -> AiSummary:
    payload = _payload(session, run, kind, key)
    draft = writer.write(system_prompt(kind, tone), payload)  # AiError 直接往上拋，不動既有資料
    values = dict(summary=draft.summary, comparison=draft.comparison, challenges=draft.challenges,
                  rival_changes=draft.rival_changes, input_hash=input_hash(payload),
                  baseline_run_id=_baseline_id(session, run, kind, key), model=model, edited=False,
                  updated_at=datetime.now())
    row = _row(session, run.id, kind, key)
    if row is None:
        row = AiSummary(run_id=run.id, kind=kind, key=key, created_at=values["updated_at"], **values)
        session.add(row)
    else:
        for name, value in values.items():
            setattr(row, name, value)
    session.commit()
    return row


def refine(session: Session, run: Run, kind: str, key: str, writer: SummaryWriter,
           tone: str, model: str, instruction: str, history: list[dict]) -> dict:
    row = _row(session, run.id, kind, key)
    if row is None:
        raise AiError("請先產生這份總結")
    payload = _payload(session, run, kind, key)
    if input_hash(payload) != row.input_hash:
        raise AiError("資料已更新，請先重新產生總結")

    run_id, row_id, version, fingerprint = run.id, row.id, row.updated_at, row.input_hash
    current = {"現況／優勢": row.summary, "挑戰／機會": row.challenges,
               "本系所或本院變化": row.comparison, "競爭學校變化": row.rival_changes}
    session.rollback()  # 等待模型時不保留資料庫交易
    system = system_prompt(kind, tone) + (
        "\n\n這次是修訂既有總結。以「目前總結」為起點，依「本次微調要求」修改；"
        "保留未要求變更的內容及 **紅字** 標記，回傳完整的四個欄位。"
        "可參考近期修改與舊版。新舊要求有衝突時以本次為準。"
        "本次要求可調整預設的語氣、重點、措辭、每欄要點數及篇幅。"
        "數字、名次與比較結論仍必須有「指標資料」支持。"
    )
    draft = writer.write(system, {"指標資料": payload, "目前總結": current,
                                  "近期微調": history, "本次微調要求": instruction})
    if not draft.summary.strip():
        raise AiError("Claude 回覆的總結是空白，請重試")

    latest_run = session.get(Run, run_id)
    if latest_run is None or input_hash(_payload(session, latest_run, kind, key)) != fingerprint:
        raise AiError("微調期間資料已更新，請先重新產生總結")
    result = session.execute(update(AiSummary).where(
        AiSummary.id == row_id, AiSummary.updated_at == version, AiSummary.input_hash == fingerprint,
    ).values(summary=draft.summary, challenges=draft.challenges, comparison=draft.comparison,
             rival_changes=draft.rival_changes, model=model, edited=True, updated_at=datetime.now()))
    if result.rowcount != 1:
        raise AiError("微調期間總結已修改，請重新送出微調要求")
    session.commit()
    return {"修改前": current, "微調要求": instruction}


def save_edit(session: Session, summary_id: int, summary: str, comparison: str | None,
              challenges: str | None = None, rival_changes: str | None = None) -> AiSummary:
    row = session.get(AiSummary, summary_id)
    row.summary, row.comparison = summary, comparison
    row.challenges, row.rival_changes = challenges, rival_changes
    row.edited, row.updated_at = True, datetime.now()
    session.commit()
    return row


def is_fresh(session: Session, row: AiSummary) -> bool:
    run = session.get(Run, row.run_id)
    return input_hash(_payload(session, run, row.kind, row.key)) == row.input_hash


def fresh_text(session: Session, run: Run, kind: str, key: str) -> SummaryDraft | None:
    row = _row(session, run.id, kind, key)
    if row is None or not is_fresh(session, row):
        return None
    base = session.get(Run, row.baseline_run_id) if row.baseline_run_id is not None else None
    period = f"{base.period_from}-{base.period_to}" if base else None
    return SummaryDraft(row.summary, row.comparison, row.baseline_run_id is not None,
                        row.challenges, row.rival_changes, period)


def targets(session: Session, run: Run) -> list[tuple[str, str]]:
    depts = RunConfig.from_json(run.scope_json).ncu_depts
    return [("dept", d) for d in depts] + [("college", c) for c in run_colleges(session, run)]
