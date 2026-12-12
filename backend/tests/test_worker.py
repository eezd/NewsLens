import asyncio
import signal
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app import worker
from app.ai.service import AIService


async def test_sigterm_cancels_active_work_and_waits_for_cleanup(fake_resources, monkeypatch):
    started, cleaned = asyncio.Event(), asyncio.Event()
    callbacks = {}

    @asynccontextmanager
    async def resources(_):
        yield fake_resources

    async def execute(*_):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(
        loop, "add_signal_handler", lambda sig, callback: callbacks.update({sig: callback})
    )
    monkeypatch.setattr(worker, "resources_context", resources)
    monkeypatch.setattr(worker, "Settings", lambda: fake_resources.settings)
    monkeypatch.setattr(AIService, "tick", AsyncMock())
    monkeypatch.setattr(worker.RealtimeScheduler, "tick", AsyncMock())
    monkeypatch.setattr(
        worker, "make_queue", lambda _: SimpleNamespace(claim=AsyncMock(return_value=object()))
    )
    monkeypatch.setattr(worker, "execute", execute)
    task = asyncio.create_task(worker.run())
    try:
        await asyncio.wait_for(started.wait(), 2)
        callbacks[signal.SIGTERM]()
        await asyncio.wait_for(task, 2)
        assert cleaned.is_set()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
