import asyncio
import threading
from collections import Counter

import pytest
from sqlalchemy import select

from app.db.models import Run, RunUnit
from app.runs.manager import RunManager
from tests.run_helpers import FakeElsevier, fake_client, make_run


@pytest.mark.asyncio
async def test_pause_cancels_task_and_preserves_completed_units(session, session_factory, monkeypatch):
    run_id = make_run(session).id
    started = asyncio.Event()

    async def fake_execute(run_id, factory, client, **kwargs):
        with factory() as s:
            run = s.get(Run, run_id)
            run.status = "running"
            units = s.scalars(select(RunUnit).where(RunUnit.run_id == run_id).order_by(RunUnit.id)).all()
            units[0].status = "done"
            units[1].status = "scival"
            s.commit()
        started.set()
        await asyncio.Event().wait()

    class Client:
        async def aclose(self):
            pass

    monkeypatch.setattr("app.runs.manager.execute_run", fake_execute)
    manager = RunManager(session_factory, Client)
    assert manager.start(run_id)
    await started.wait()
    assert await manager.pause(run_id)
    assert not manager.is_running(run_id)
    session.expire_all()
    assert session.get(Run, run_id).status == "interrupted"
    units = session.scalars(select(RunUnit).where(RunUnit.run_id == run_id).order_by(RunUnit.id)).all()
    assert units[0].status == "done" and units[1].status == "pending"
    assert not await manager.pause(run_id)


@pytest.mark.asyncio
async def test_pause_before_background_task_starts(session, session_factory):
    run_id = make_run(session).id
    manager = RunManager(session_factory, lambda: None)
    assert manager.start(run_id)
    assert await manager.pause(run_id)
    session.expire_all()
    assert session.get(Run, run_id).status == "interrupted"


@pytest.mark.asyncio
async def test_pause_cancels_real_executor_fetches(session, session_factory, monkeypatch):
    run_id = make_run(session).id
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def blocked_search(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    class Client:
        usage = Counter()
        api_keys = ["k"]
        load_balance = True

        async def aclose(self):
            pass

    monkeypatch.setattr("app.runs.executor.search_docs", blocked_search)
    manager = RunManager(session_factory, Client)
    assert manager.start(run_id)
    await started.wait()
    assert await manager.pause(run_id)
    assert cancelled.is_set()
    session.expire_all()
    assert session.get(Run, run_id).status == "interrupted"
    units = session.scalars(select(RunUnit).where(RunUnit.run_id == run_id)).all()
    assert all(unit.status == "pending" for unit in units)


@pytest.mark.asyncio
async def test_stop_ends_running_or_paused_run(session, session_factory):
    manager = RunManager(session_factory, lambda: None)
    running = make_run(session).id
    assert manager.start(running)
    assert await manager.stop(running)
    paused = make_run(session).id
    session.get(Run, paused).status = "interrupted"
    session.commit()
    assert await manager.stop(paused)
    session.expire_all()
    assert session.get(Run, running).status == session.get(Run, paused).status == "stopped"
    assert not await manager.stop(paused)  # 已停止的不再處理


def test_running_pipeline_offers_pause_and_stop(client, web_done_run):
    with client.app.state.session_factory() as s:
        s.get(Run, web_done_run).status = "running"
        s.commit()
    client.app.state.run_manager.is_running = lambda run_id: True
    text = client.get("/pipeline").text
    assert f'action="/runs/{web_done_run}/pause"' in text and ">❚❚ 暫停</button>" in text
    assert f'action="/runs/{web_done_run}/stop"' in text
    assert 'class="stop-icon" aria-hidden="true"' in text and ">停止</button>" in text
    assert 'action="/runs/start"' not in text


def test_paused_pipeline_offers_resume_and_stop(client, web_done_run):
    with client.app.state.session_factory() as s:
        s.get(Run, web_done_run).status = "interrupted"
        s.commit()
    text = client.get("/pipeline").text
    assert f'action="/runs/{web_done_run}/resume?home=1"' in text and ">▶ 繼續</button>" in text
    assert f'action="/runs/{web_done_run}/stop"' in text
    assert 'action="/runs/start"' not in text and "/pause" not in text


def test_stopped_run_can_still_resume_from_run_page(client, web_done_run):
    with client.app.state.session_factory() as s:
        s.get(Run, web_done_run).status = "stopped"
        s.commit()
    text = client.get("/pipeline").text
    assert 'action="/runs/start"' in text and "/stop" not in text  # 首頁回到可開始新分析
    detail = client.get(f"/runs/{web_done_run}").text
    assert f'action="/runs/{web_done_run}/resume"' in detail and "從中斷處繼續" in detail


def test_pause_route_targets_requested_run(client, web_done_run, monkeypatch):
    paused = []

    async def pause(run_id):
        paused.append(run_id)
        return True

    monkeypatch.setattr(client.app.state.run_manager, "pause", pause, raising=False)
    response = client.post(f"/runs/{web_done_run}/pause", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/"
    assert paused == [web_done_run]


def test_stop_route_targets_requested_run(client, web_done_run, monkeypatch):
    stopped = []

    async def stop(run_id):
        stopped.append(run_id)
        return True

    monkeypatch.setattr(client.app.state.run_manager, "stop", stop, raising=False)
    response = client.post(f"/runs/{web_done_run}/stop", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/"
    assert stopped == [web_done_run]


def test_run_page_controls_follow_background(client, web_done_run):
    manager = client.app.state.run_manager
    text = client.get(f"/runs/{web_done_run}").text
    assert f"/runs/{web_done_run}/pause" not in text  # 背景沒在跑
    manager.is_running = lambda run_id: True
    text = client.get(f"/runs/{web_done_run}").text
    assert f'action="/runs/{web_done_run}/pause?from=run"' in text
    assert f'action="/runs/{web_done_run}/stop?from=run"' in text


def test_polling_progress_is_patched_in_place(client, web_done_run):
    """執行中每秒輪詢：前端依 data-live 只改有變動的列，不整塊替換（整塊替換會讓表格閃一下）。"""
    client.app.state.run_manager.is_running = lambda run_id: True
    text = client.get(f"/runs/{web_done_run}/progress").text
    assert "data-live-patch" in text and 'data-live="head"' in text and 'data-live="ru-' in text
    assert "/static/live-patch.js" in client.get(f"/runs/{web_done_run}/fetch").text


def test_pause_from_run_page_returns_there(client, web_done_run):
    r = client.post(f"/runs/{web_done_run}/pause?from=run", follow_redirects=False)
    assert r.headers["location"] == f"/runs/{web_done_run}"


def test_display_run_prefers_running_then_last_finished(monkeypatch):
    """#2 執行中時對 #1 補做：#1 做完首頁仍顯示 #2；#2 也做完後顯示最後結束的 #2。"""
    import app.runs.manager as manager_module
    from app.runs.manager import RunManager

    gates: dict[int, asyncio.Event] = {}

    async def fake_execute(run_id, *args, **kwargs):
        await gates[run_id].wait()

    class FakeClient:
        async def aclose(self):
            pass

    monkeypatch.setattr(manager_module, "execute_run", fake_execute)

    async def scenario():
        gates.update({1: asyncio.Event(), 2: asyncio.Event()})
        m = RunManager(None, FakeClient)
        m.start(2)
        m.resume(1)
        assert m.display_run_id == 1  # 兩個都在跑，顯示最後啟動的
        gates[1].set()
        await asyncio.sleep(0.01)
        assert m.display_run_id == 2  # #1 做完，仍在跑的 #2
        gates[2].set()
        await asyncio.sleep(0.01)
        assert m.display_run_id == 2 and not m.any_running()

    asyncio.run(scenario())


def block_recompute(monkeypatch):
    """讓分析最後的重算卡住，直到 release.set()；entered 在重算開始時設定。"""
    from app.runs import executor

    entered, release = threading.Event(), threading.Event()
    real = executor.recompute

    def slow(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(executor, "recompute", slow)
    return entered, release


async def wait_thread_event(event: threading.Event) -> None:
    for _ in range(500):
        if event.is_set():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("背景重算沒有開始")


@pytest.mark.asyncio
async def test_final_recompute_does_not_block_event_loop(session, session_factory, respx_mock, monkeypatch):
    run_id = make_run(session).id
    FakeElsevier().install(respx_mock)
    entered, release = block_recompute(monkeypatch)
    manager = RunManager(session_factory, fake_client)
    assert manager.start(run_id)
    await wait_thread_event(entered)   # 重算進行中，事件迴圈仍能處理其他工作（網頁、其他分析）
    assert manager.is_running(run_id)
    release.set()
    await manager.tasks[run_id]
    session.expire_all()
    assert session.get(Run, run_id).status == "done"


@pytest.mark.asyncio
async def test_pause_during_final_recompute_waits_and_keeps_done(session, session_factory, respx_mock, monkeypatch):
    """重算不可中斷（與在事件迴圈上同步執行時相同）：暫停等它做完，分析維持已完成。"""
    run_id = make_run(session).id
    FakeElsevier().install(respx_mock)
    entered, release = block_recompute(monkeypatch)
    manager = RunManager(session_factory, fake_client)
    assert manager.start(run_id)
    await wait_thread_event(entered)
    pausing = asyncio.create_task(manager.pause(run_id))
    await asyncio.sleep(0.05)
    assert not pausing.done()
    release.set()
    await pausing
    assert not manager.is_running(run_id)
    session.expire_all()
    assert session.get(Run, run_id).status == "done"
    assert all(ru.status == "done" for ru in session.scalars(select(RunUnit).where(RunUnit.run_id == run_id)))
