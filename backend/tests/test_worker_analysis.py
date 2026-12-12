import asyncio
import signal
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app import worker
from app.ai.concurrency import AnalysisConcurrency
from app.services.jobs import Handler, Lease


@pytest.fixture(autouse=True)
def isolate_collection_scheduler(monkeypatch):
    monkeypatch.setattr(worker.RealtimeScheduler, "tick", AsyncMock())


@pytest.mark.parametrize("shutdown", ["sigterm", "config_failure"])
async def test_analysis_pool_dynamic_limit_and_cleanup(fake_resources, monkeypatch, shutdown):
    callbacks, cleaned = {}, []
    started = [asyncio.Event() for _ in range(5)]
    release = [asyncio.Event() for _ in range(5)]
    finished = [asyncio.Event() for _ in range(5)]
    others = {kind: asyncio.Event() for kind in ("crawl_incremental", "browser_login")}
    limit, claimed, fail = 1, 0, False
    active, peak = set(), 0
    claimed_lanes = set()

    async def load(_):
        if fail:
            raise RuntimeError("isolated settings unavailable")
        return AnalysisConcurrency(max_concurrency=limit)

    async def handler(lease, payload):
        nonlocal peak
        if lease.kind != "analyze_news":
            others[lease.kind].set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                cleaned.append(lease.kind)
            return {}
        index = payload["index"]
        active.add(index)
        peak = max(peak, len(active))
        started[index].set()
        try:
            await release[index].wait()
            return {}
        finally:
            await asyncio.sleep(0)
            active.remove(index)
            cleaned.append(index)

    async def claim(owner, *, lane):
        nonlocal claimed
        if lane == "analysis":
            index = claimed
            claimed += 1
            return Lease(uuid4(), owner, 1, "analyze_news", {"index": index}, 1, 3)
        if lane in claimed_lanes:
            return None
        claimed_lanes.add(lane)
        kind = "browser_login" if lane == "login" else "crawl_incremental"
        return Lease(uuid4(), owner, 1, kind, {}, 1, 3)

    async def finish(lease, **kwargs):
        if lease.kind == "analyze_news":
            finished[lease.payload["index"]].set()

    queue = SimpleNamespace(
        claim=claim,
        handlers={kind: Handler(handler) for kind in ["analyze_news", *others]},
        heartbeat=AsyncMock(return_value=True),
        finish=finish,
    )

    @asynccontextmanager
    async def resources(_):
        try:
            yield fake_resources
        finally:
            assert not active
            cleaned.append("resources")

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(
        loop, "add_signal_handler", lambda sig, callback: callbacks.update({sig: callback})
    )
    monkeypatch.setattr(loop, "remove_signal_handler", lambda _: True)
    monkeypatch.setattr(worker, "Settings", lambda: fake_resources.settings)
    monkeypatch.setattr(worker, "resources_context", resources)
    monkeypatch.setattr(worker, "make_queue", lambda _: queue)
    monkeypatch.setattr(worker, "load_analysis_concurrency", load)
    monkeypatch.setattr(worker.AIService, "tick", AsyncMock())
    task = asyncio.create_task(worker.run())
    try:
        await asyncio.wait_for(started[0].wait(), 3)
        await asyncio.wait_for(asyncio.gather(*(event.wait() for event in others.values())), 3)
        assert claimed == 1  # 采集、登录独立运行，不占逐条分析上限。
        limit = 3
        await asyncio.wait_for(started[2].wait(), 3)
        assert active == {0, 1, 2} and peak == 3
        limit = 1
        release[0].set()
        release[1].set()
        await asyncio.wait_for(asyncio.gather(finished[0].wait(), finished[1].wait()), 3)
        await asyncio.sleep(1.1)
        assert active == {2} and claimed == 3  # 降低不取消，也不在上限内任务完成前补位。
        release[2].set()
        await asyncio.wait_for(started[3].wait(), 3)
        assert active == {3} and claimed == 4
        if shutdown == "sigterm":
            callbacks[signal.SIGTERM]()
            callbacks[signal.SIGTERM]()
            await asyncio.wait_for(task, 3)
        else:
            fail = True
            with pytest.raises(RuntimeError, match="isolated settings unavailable"):
                await asyncio.wait_for(task, 3)
        assert cleaned[-1] == "resources" and cleaned.count(3) == 1
        assert all(cleaned.count(kind) == 1 for kind in others)
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("shutdown", ["sigterm", "lane_failure"])
async def test_analysis_cleanup_survives_outer_cancellation(fake_resources, monkeypatch, shutdown):
    callbacks, cleaned = {}, []
    started, closing, release, lane_failure = (asyncio.Event() for _ in range(4))
    claimed = False

    async def load(_):
        if started.is_set():
            raise RuntimeError("isolated settings unavailable")
        return AnalysisConcurrency()

    async def handler(lease, payload):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            closing.set()
            await release.wait()
            cleaned.append("analysis")

    async def claim(owner, *, lane):
        nonlocal claimed
        if lane == "general":
            await lane_failure.wait()
            raise RuntimeError("isolated general unavailable")
        if lane == "analysis" and not claimed:
            claimed = True
            return Lease(uuid4(), owner, 1, "analyze_news", {}, 1, 3)
        return None

    queue = SimpleNamespace(
        claim=claim,
        handlers={"analyze_news": Handler(handler)},
        heartbeat=AsyncMock(return_value=True),
        finish=AsyncMock(),
    )

    @asynccontextmanager
    async def resources(_):
        try:
            yield fake_resources
        finally:
            cleaned.append("resources")

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "add_signal_handler", lambda sig, fn: callbacks.update({sig: fn}))
    monkeypatch.setattr(loop, "remove_signal_handler", lambda _: True)
    monkeypatch.setattr(worker, "Settings", lambda: fake_resources.settings)
    monkeypatch.setattr(worker, "resources_context", resources)
    monkeypatch.setattr(worker, "make_queue", lambda _: queue)
    monkeypatch.setattr(worker, "load_analysis_concurrency", load)
    monkeypatch.setattr(worker.AIService, "tick", AsyncMock())
    task = asyncio.create_task(worker.run())
    try:
        # 配置读取故障先触发池的 finally，真实 execute/handler 已经开始异步清理。
        await asyncio.wait_for(closing.wait(), 3)
        pool = next(t for t in asyncio.all_tasks() if t.get_coro().__name__ == "analysis_loop")
        cancelled = asyncio.Event()
        cancel_pool = pool.cancel

        def observe_cancellation(*args, **kwargs):
            result = cancel_pool(*args, **kwargs)
            cancelled.set()
            return result

        monkeypatch.setattr(pool, "cancel", observe_cancellation)
        if shutdown == "sigterm":
            callbacks[signal.SIGTERM]()
            callbacks[signal.SIGTERM]()
        else:
            lane_failure.set()

        await asyncio.wait_for(cancelled.wait(), 3)
        done, _ = await asyncio.wait({task}, timeout=0.02)
        assert not done and not cleaned  # 外层退出必须等待分析清理，不能提前关共享资源。
        release.set()
        if shutdown == "sigterm":
            await asyncio.wait_for(task, 3)
        else:
            with pytest.raises(RuntimeError, match="isolated general unavailable"):
                await asyncio.wait_for(task, 3)
        assert cleaned == ["analysis", "resources"]
        queue.finish.assert_not_awaited()
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
