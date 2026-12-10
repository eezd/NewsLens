import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from app.api.routes import database
from app.crawling.service import CrawlService
from app.crawling.transport import SourceLimiter
from app.services.rate_limits import RateLimitSettings, load_rate_limit, save_rate_limit
from tests.test_auth import login


@pytest.mark.parametrize(
    "value",
    [
        {"requests_per_minute": 0},
        {"requests_per_minute": 600001},
        {"requests_per_minute": True},
        {"requests_per_minute": "60"},
        {"min_interval_ms": -1},
        {"min_interval_ms": 60001},
        {"min_interval_ms": 1.5},
        {"min_interval_ms": None},
        {"window_ms": 1},
    ],
)
def test_rate_limit_rejects_invalid_values(value):
    with pytest.raises(ValidationError):
        RateLimitSettings.model_validate(value)


@pytest.mark.parametrize("count", [1, 6001, 600000])
def test_rate_limit_accepts_expanded_range(count):
    assert RateLimitSettings(requests_per_minute=count).requests_per_minute == count


async def test_defaults_persistence_and_corrupt_config_fail_closed():
    session = SimpleNamespace(get=AsyncMock(return_value=None), execute=AsyncMock())
    assert (await load_rate_limit(session, "jin10")).model_dump() == {
        "requests_per_minute": 30,
        "min_interval_ms": 1000,
    }
    settings = RateLimitSettings(requests_per_minute=120, min_interval_ms=0)
    assert await save_rate_limit(session, "jin10", settings) == settings.model_dump()
    params = session.execute.call_args.args[0].compile(dialect=postgresql.dialect()).params
    assert params["key"] == "crawl:rate:jin10"
    assert params["value"] == settings.model_dump()
    session.get.return_value = SimpleNamespace(value=settings.model_dump())
    assert await load_rate_limit(session, "jin10") == settings
    session.get.return_value.value = {"requests_per_minute": 0}
    with pytest.raises(ValidationError):
        await load_rate_limit(session, "jin10")


async def test_waiting_limiter_rereads_settings_keeps_window_and_cooldown(
    fake_resources, monkeypatch
):
    resource = fake_resources
    policy = {"requests_per_minute": 1, "min_interval_ms": 0}
    get = AsyncMock(side_effect=lambda *_: SimpleNamespace(value=dict(policy)))

    @asynccontextmanager
    async def sessions():
        yield SimpleNamespace(get=get)

    resource.sessions = sessions
    first = CrawlService(resource, None).limiter("jin10", None)
    first.guard = None
    await first.acquire()
    window = await resource.redis.zrange(first.base + ":window", 0, -1)
    second = SourceLimiter(resource.redis, resource.prefix, "jin10", sessions=sessions)
    sleeps = []

    async def update_policy(seconds):
        sleeps.append(seconds)
        policy["requests_per_minute"] = 2

    monkeypatch.setattr(asyncio, "sleep", update_policy)
    await second.acquire()
    assert sleeps == [1]
    assert await resource.redis.zcard(first.base + ":window") == 2
    assert window[0] in await resource.redis.zrange(first.base + ":window", 0, -1)
    # 更严的新设置与上游冷却均作用于同一既有窗口，不因更新而重置。
    await first.cooldown(120)
    policy["requests_per_minute"] = 1
    policy["min_interval_ms"] = 60000

    async def stop_wait(seconds):
        assert seconds == 1
        raise RuntimeError("still blocked")

    monkeypatch.setattr(asyncio, "sleep", stop_wait)
    with pytest.raises(RuntimeError, match="still blocked"):
        await second.acquire()
    assert await resource.redis.pttl(first.base + ":cooldown") > 110000
    assert await resource.redis.zcard(first.base + ":window") == 2
    get.side_effect = OSError("database unavailable")
    with pytest.raises(OSError):
        await second.acquire()
    assert await resource.redis.zcard(first.base + ":window") == 2


async def test_rate_limit_routes_auth_validation_and_save(client, monkeypatch):
    path = "/api/v1/admin/sources/jin10/rate-limit"
    assert (await client.get(path)).status_code == 401
    assert (await client.put(path, json={})).status_code == 401
    response, _ = await login(client)
    headers = {"Authorization": "Bearer " + response.json()["data"]["token"]}
    assert (await client.get(path, headers=headers)).json()["data"] == {
        "requests_per_minute": 30,
        "min_interval_ms": 1000,
    }
    for body in (
        {"requests_per_minute": 0},
        {"requests_per_minute": 600001},
        {"min_interval_ms": True},
    ):
        assert (await client.put(path, headers=headers, json=body)).status_code == 422
    assert (await client.get(path.replace("jin10", "unknown"), headers=headers)).status_code == 422
    session = SimpleNamespace()

    @asynccontextmanager
    async def begin():
        yield

    session.begin = begin

    async def override_database():
        yield session

    save = AsyncMock(return_value={"requests_per_minute": 600000, "min_interval_ms": 200})
    monkeypatch.setattr("app.api.routes.save_rate_limit", save)
    app = client._transport.app
    app.dependency_overrides[database] = override_database
    try:
        result = await client.put(
            path, headers=headers, json={"requests_per_minute": 600000, "min_interval_ms": 200}
        )
        assert result.status_code == 200 and result.json()["data"] == save.return_value
        assert save.call_args.args[1] == "jin10"
        assert save.call_args.args[2] == RateLimitSettings(
            requests_per_minute=600000, min_interval_ms=200
        )
    finally:
        app.dependency_overrides.clear()
