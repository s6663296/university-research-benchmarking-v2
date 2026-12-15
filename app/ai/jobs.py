"""背景產生 AI 摘要：逐筆呼叫，單筆失敗記錄後繼續。"""

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy.orm import Session, sessionmaker

from app.ai import charts, service
from app.ai.service import AiError, SummaryWriter
from app.db.models import Run
from app.db.settings_store import get_setting

log = logging.getLogger(__name__)


@dataclass
class JobState:
    total: int
    done: int = 0
    errors: dict[tuple[str, str], str] = field(default_factory=dict)
    finished: bool = False


class AiJobManager:
    def __init__(self, session_factory: sessionmaker[Session], writer_factory: Callable[[], SummaryWriter]):
        self.session_factory = session_factory
        self.writer_factory = writer_factory
        self.tasks: dict[int, asyncio.Task] = {}
        self.states: dict[int, JobState] = {}
        self.refinement_history: dict[tuple[str, str, str], list[dict]] = {}

    def state(self, run_id: int) -> JobState | None:
        return self.states.get(run_id)

    def is_running(self, run_id: int) -> bool:
        task = self.tasks.get(run_id)
        return task is not None and not task.done()

    def any_running(self) -> bool:
        return any(not t.done() for t in self.tasks.values())

    def start(self, run_id: int, only: tuple[str, str] | None = None, all_charts: bool = False,
              *, instruction: str = "") -> bool:
        """已在跑回 False。語氣提示讀設定（AI 總結分頁的提示框會先寫回設定）。

        項目是 (kind, key)：kind 為 dept／college 是 AI 總結，charts 是該系所的圖表分析；
        all_charts 產生每個系所的圖表分析。"""
        if self.is_running(run_id):
            return False
        with self.session_factory() as session:
            run = session.get(Run, run_id)
            if only:
                todo = [only]
            elif all_charts:
                todo = [("charts", key) for kind, key in service.targets(session, run) if kind == "dept"]
            else:
                todo = service.targets(session, run)
            tone, model = get_setting(session, "ai_tone_prompt"), get_setting(session, "ai_model")
        state = self.states[run_id] = JobState(total=len(todo))
        self.tasks[run_id] = asyncio.create_task(self._run(run_id, todo, tone, model, state, instruction))
        return True

    async def _run(self, run_id: int, todo: list[tuple[str, str]], tone: str, model: str,
                   state: JobState, instruction: str) -> None:
        writer = None
        try:
            for kind, key in todo:
                try:
                    if writer is None:  # 建立失敗（例如設定有誤）要記在每個項目上，畫面才看得到
                        writer = self.writer_factory()
                    await asyncio.to_thread(self._one, run_id, kind, key, writer, tone, model, instruction)
                except AiError as e:
                    state.errors[(kind, key)] = e.message
                except Exception:  # 單筆非預期錯誤也不能中斷其餘項目
                    log.exception("產生 AI 摘要失敗：分析 %s、%s %s", run_id, kind, key)
                    state.errors[(kind, key)] = "產生時發生未預期的錯誤"
                state.done += 1
        finally:
            state.finished = True

    def _one(self, run_id: int, kind: str, key: str, writer: SummaryWriter,
             tone: str, model: str, instruction: str) -> None:
        before = getattr(writer, "tokens", 0)
        try:
            self._write(run_id, kind, key, writer, tone, model, instruction)
        finally:  # 失敗（例如拒答）也已計費，照樣記到這個分析的「API 使用」
            if spent := getattr(writer, "tokens", 0) - before:
                with self.session_factory() as session:
                    run = session.get(Run, run_id)
                    usage = json.loads(run.api_usage_json or "{}")
                    usage["claude"] = usage.get("claude", 0) + spent
                    run.api_usage_json = json.dumps(usage)
                    session.commit()

    def _write(self, run_id: int, kind: str, key: str, writer: SummaryWriter,
               tone: str, model: str, instruction: str) -> None:
        with self.session_factory() as session:
            run = session.get(Run, run_id)
            if kind == "charts":
                charts.generate(session, run, key, writer, tone, model)
                return

            history_key = (run.uid, kind, key)
            if instruction:
                history = self.refinement_history.get(history_key, [])
                turn = service.refine(session, run, kind, key, writer, tone, model, instruction, history)
                self.refinement_history[history_key] = [*history[-4:], turn]
            else:
                service.generate(session, run, kind, key, writer, tone, model)
                self.refinement_history.pop(history_key, None)
