import asyncio
import signal
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app import worker


async def test_realtime_scheduling_runs_while_general_is_busy_and_cleans_on_shutdown(
    fake_resources, monkeypatch
):
    started, scheduled, cleaned = asyncio.Event(), asyncio.Event(), asyncio.Event()
    callbacks = {}

    @asynccontextmanager
    async def resources(_):
        yield fake_resources

    async def claim(owner, *, lane):
        return object() if lane == "general" else None

    async def execute(*_):
        started.set()
        await asyncio.Event().wait()

    async def tick(_):
        await started.wait()
        scheduled.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "add_signal_handler", lambda sig, cb: callbacks.update({sig: cb}))
    monkeypatch.setattr(worker, "Settings", lambda: fake_resources.settings)
    monkeypatch.setattr(worker, "resources_context", resources)
    monkeypatch.setattr(worker, "make_queue", lambda _: SimpleNamespace(claim=claim))
    monkeypatch.setattr(worker, "execute", execute)
    monkeypatch.setattr(worker.AIService, "tick", AsyncMock())
    monkeypatch.setattr(worker.RealtimeScheduler, "tick", tick)
    monkeypatch.setattr(
        worker,
        "load_analysis_concurrency",
        AsyncMock(return_value=SimpleNamespace(max_concurrency=1)),
    )
    task = asyncio.create_task(worker.run())
    try:
        await asyncio.wait_for(scheduled.wait(), 2)
        callbacks[signal.SIGTERM]()
        await asyncio.wait_for(task, 2)
        assert cleaned.is_set()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_once_does_not_schedule_automatic_collection(fake_resources, monkeypatch):
    @asynccontextmanager
    async def resources(_):
        yield fake_resources

    scheduler = AsyncMock()
    monkeypatch.setattr(worker, "Settings", lambda: fake_resources.settings)
    monkeypatch.setattr(worker, "resources_context", resources)
    monkeypatch.setattr(
        worker, "make_queue", lambda _: SimpleNamespace(claim=AsyncMock(return_value=None))
    )
    monkeypatch.setattr(worker.AIService, "tick", AsyncMock())
    monkeypatch.setattr(worker.RealtimeScheduler, "tick", scheduler)
    await asyncio.wait_for(worker.run(once=True), 2)
    scheduler.assert_not_awaited()
