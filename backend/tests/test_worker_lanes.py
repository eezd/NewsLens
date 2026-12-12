import asyncio
import signal
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app import worker
from app.crawling.browser import BrowserRuntime
from app.services.jobs import Handler, Lease


@pytest.fixture(autouse=True)
def isolate_collection_scheduler(monkeypatch):
    monkeypatch.setattr(worker.RealtimeScheduler, "tick", AsyncMock())


async def exercise(fake_resources, monkeypatch, *, once=False, fail=False):
    callbacks, claimed, cleaned = {}, [], set()
    waiting, finished = asyncio.Event(), asyncio.Event()
    heartbeats = {"general": asyncio.Event(), "login": asyncio.Event()}

    @asynccontextmanager
    async def resources(_):
        yield fake_resources

    async def claim(owner, *, lane):
        if lane == "analysis":
            return None
        if fail and lane == "general":
            await waiting.wait()
            raise RuntimeError("isolated queue unavailable")
        if lane in claimed:
            return None
        claimed.append(lane)
        return SimpleNamespace(
            kind="browser_login" if lane == "login" else "crawl_incremental", lane=lane
        )

    async def progress(*args, **kwargs):
        if kwargs.get("waiting_human"):
            waiting.set()
        return True

    async def execute(queue, lease):
        async def pulse():
            heartbeats[lease.lane].set()

        try:
            if lease.lane == "login":
                browser = BrowserRuntime(fake_resources, "jin10", None, queue, lease)
                browser.start = AsyncMock()
                browser.publish = AsyncMock()
                await pulse()
                await browser.checkpoint(require_login=True)
            else:
                if not once:
                    await asyncio.wait_for(waiting.wait(), 2)
                if lease.lane in heartbeats:
                    await pulse()
                finished.set()
                if not once:
                    await asyncio.Event().wait()
        finally:
            cleaned.add(lease.lane)

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(
        loop, "add_signal_handler", lambda sig, callback: callbacks.update({sig: callback})
    )
    monkeypatch.setattr(loop, "remove_signal_handler", lambda _: True)
    monkeypatch.setattr(worker, "resources_context", resources)
    monkeypatch.setattr(worker, "Settings", lambda: fake_resources.settings)
    monkeypatch.setattr(worker.AIService, "tick", AsyncMock())
    monkeypatch.setattr(
        worker, "make_queue", lambda _: SimpleNamespace(claim=claim, progress=progress)
    )
    monkeypatch.setattr(worker, "execute", execute)
    task = asyncio.create_task(worker.run(once=once))
    try:
        if fail:
            with pytest.raises(RuntimeError, match="isolated queue unavailable"):
                await asyncio.wait_for(task, 3)
            assert "login" in cleaned
        elif once:
            await asyncio.wait_for(task, 3)
            assert claimed == ["all"] and cleaned == {"all"}
        else:
            await asyncio.wait_for(finished.wait(), 3)
            assert waiting.is_set() and all(event.is_set() for event in heartbeats.values())
            callbacks[signal.SIGTERM]()
            await asyncio.wait_for(task, 3)
            assert cleaned == {"general", "login"}
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_waiting_login_does_not_block_general_and_sigterm_cleans_both(
    fake_resources, monkeypatch
):
    await exercise(fake_resources, monkeypatch)


async def test_worker_once_claims_one_total(fake_resources, monkeypatch):
    await exercise(fake_resources, monkeypatch, once=True)


async def test_lane_failure_cancels_waiting_login(fake_resources, monkeypatch):
    await exercise(fake_resources, monkeypatch, fail=True)


@pytest.mark.parametrize("shutdown", ["sigterm", "lane_failure", "heartbeat_failure"])
async def test_shutdown_awaits_real_execute_and_browser_cleanup(
    fake_resources, monkeypatch, shutdown
):
    callbacks, claimed, cleaned = {}, set(), []
    started, trigger = asyncio.Event(), asyncio.Event()
    closing, release = asyncio.Event(), asyncio.Event()

    @asynccontextmanager
    async def resources(_):
        try:
            yield fake_resources
        finally:
            cleaned.append("resources")

    async def close_context():
        closing.set()
        await release.wait()
        cleaned.append("context")

    async def login(lease, payload):
        async with BrowserRuntime(fake_resources, "jin10", None, None, lease) as browser:
            browser.context = SimpleNamespace(close=close_context)
            browser.profile_lock = SimpleNamespace(close=lambda: cleaned.append("profile"))
            browser.pulse = asyncio.create_task(asyncio.Event().wait())
            started.set()
            await asyncio.Event().wait()

    async def claim(owner, *, lane):
        if lane == "general" and shutdown == "lane_failure":
            await trigger.wait()
            raise RuntimeError("isolated queue unavailable")
        if lane != "login" or lane in claimed:
            return None
        claimed.add(lane)
        return Lease(uuid4(), owner, 1, "browser_login", {"source": "jin10"}, 1, 3)

    if shutdown == "heartbeat_failure":

        async def fail_heartbeat(*args, **kwargs):
            await trigger.wait()
            raise RuntimeError("isolated heartbeat unavailable")

        monkeypatch.setattr(fake_resources.redis, "set", fail_heartbeat)

    queue = SimpleNamespace(
        claim=claim,
        handlers={"browser_login": Handler(login)},
        heartbeat=AsyncMock(return_value=True),
        finish=AsyncMock(),
    )
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(
        loop, "add_signal_handler", lambda sig, callback: callbacks.update({sig: callback})
    )
    monkeypatch.setattr(loop, "remove_signal_handler", lambda _: True)
    monkeypatch.setattr(worker, "resources_context", resources)
    monkeypatch.setattr(worker, "Settings", lambda: fake_resources.settings)
    monkeypatch.setattr(worker.AIService, "tick", AsyncMock())
    monkeypatch.setattr(worker, "make_queue", lambda _: queue)
    # 不替换 execute 或 BrowserRuntime.__aexit__，真实执行其异步取消/清理链。
    task = asyncio.create_task(worker.run())
    try:
        await asyncio.wait_for(started.wait(), 3)
        if shutdown == "sigterm":
            callbacks[signal.SIGTERM]()
        else:
            trigger.set()
        await asyncio.wait_for(closing.wait(), 3)
        assert not task.done() and "resources" not in cleaned
        if shutdown == "sigterm":
            # 清理进行中重复收到信号也不能重新取消清理。
            callbacks[signal.SIGTERM]()
            await asyncio.sleep(0)
            assert not task.done()
        release.set()
        if shutdown == "sigterm":
            await asyncio.wait_for(task, 3)
        else:
            with pytest.raises(RuntimeError, match="isolated .* unavailable"):
                await asyncio.wait_for(task, 3)
        assert cleaned == ["context", "profile", "resources"]
        queue.finish.assert_not_awaited()
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
