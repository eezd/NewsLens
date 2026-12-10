"""仅显式 newslens_test / Redis DB14 隔离资源；不请求任何上游。"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.crawling.transport import SourceLimiter
from app.db.models import AppSetting, Job, SourceState
from tests.integration.test_admin_features import headers

pytestmark = pytest.mark.integration


async def test_rate_limit_persistence_isolated_sources_active_job_and_atomic_save(
    integration_client, integration_resources
):
    client, resources = integration_client, integration_resources
    auth = await headers(client)
    path = "/api/v1/admin/sources/jin10/rate-limit"
    default = {"requests_per_minute": 30, "min_interval_ms": 1000}
    assert (await client.get(path, headers=auth)).json()["data"] == default
    async with resources.sessions.begin() as session:
        state = await session.get(SourceState, "jin10")
        state.backfill_checkpoint = {"page": 8}
        start = state.backfill_start_at
        session.add(
            Job(
                kind="crawl_backfill",
                status="running",
                dedupe_key=uuid4().hex,
                payload={"source": "jin10"},
            )
        )
    responses = await asyncio.gather(
        *[
            client.put(
                path, headers=auth, json={"requests_per_minute": count, "min_interval_ms": 0}
            )
            for count in (60, 120)
        ]
    )
    assert all(response.status_code == 200 for response in responses)
    value = (await client.get(path, headers=auth)).json()["data"]
    assert value["requests_per_minute"] in (60, 120) and value["min_interval_ms"] == 0
    assert (await client.get(path.replace("jin10", "cls"), headers=auth)).json()["data"] == default
    async with resources.sessions() as session:
        assert (await session.get(AppSetting, "crawl:rate:jin10")).value == value
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AppSetting)
                .where(AppSetting.key.like("crawl:rate:%"))
            )
            == 1
        )
        state = await session.get(SourceState, "jin10")
        assert state.backfill_start_at == start and state.backfill_checkpoint == {"page": 8}
        assert await session.scalar(select(func.count()).select_from(Job)) == 1


async def test_waiting_limiter_uses_saved_config_and_preserves_redis_history(
    integration_client, integration_resources
):
    client, resources = integration_client, integration_resources
    auth = await headers(client)
    path = "/api/v1/admin/sources/jin10/rate-limit"

    async def save(count, interval=0):
        response = await client.put(
            path,
            headers=auth,
            json={
                "requests_per_minute": count,
                "min_interval_ms": interval,
            },
        )
        assert response.status_code == 200

    await save(1)
    limiter = SourceLimiter(resources.redis, resources.prefix, "jin10", sessions=resources.sessions)
    await limiter.acquire()
    history = await resources.redis.zrange(limiter.base + ":window", 0, -1)
    pending = asyncio.create_task(limiter.acquire())
    try:
        await asyncio.sleep(0.05)
        assert not pending.done()
        await save(2)
        await asyncio.wait_for(pending, timeout=3)
    finally:
        if not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
    assert await resources.redis.zcard(limiter.base + ":window") == 2
    assert history[0] in await resources.redis.zrange(limiter.base + ":window", 0, -1)
    await save(1, 60000)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(limiter.acquire(), timeout=0.05)
    await limiter.cooldown(120)
    await save(600000)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(limiter.acquire(), timeout=0.05)
    assert await resources.redis.pttl(limiter.base + ":cooldown") > 110000
    assert await resources.redis.zcard(limiter.base + ":window") == 2
    other = SourceLimiter(resources.redis, resources.prefix, "cls", sessions=resources.sessions)
    await asyncio.wait_for(other.acquire(), timeout=1)
