import asyncio
import socket

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.errors import ApiError
from app.core.security import digest_secret
from app.services.auth import AuthService
from tests.test_auth import login, solve_captcha

pytestmark = pytest.mark.integration


async def test_real_redis_captcha_session_expiry_and_atomic_limits(
    integration_resources, integration_client
):
    resource = integration_resources
    client = integration_client
    captcha = (await client.get("/api/v1/auth/captcha")).json()["data"]
    key = resource.prefix + "captcha:" + captcha["captcha_id"]
    assert 0 < await resource.redis.ttl(key) <= 120
    await resource.redis.expire(key, 0)
    response = await client.post(
        "/api/v1/auth/login",
        json={
            "username": "admin",
            "password": "correct password",
            "captcha_id": captcha["captcha_id"],
            "code": solve_captcha(captcha),
        },
    )
    assert response.status_code == 401
    response, body = await login(client)
    assert response.status_code == 200
    assert (await client.post("/api/v1/auth/login", json=body)).status_code == 401
    token = response.json()["data"]["token"]
    session_key = resource.prefix + "session:" + digest_secret(token)
    assert 0 < await resource.redis.ttl(session_key) <= 43200
    assert token not in await resource.redis.get(session_key)
    await resource.redis.expire(session_key, 0)
    assert (
        await client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {token}"})
    ).status_code == 401

    auth = AuthService(resource)
    for scope in ("client", "username"):
        results = await asyncio.gather(
            *(auth.limit(scope, "atomic-fixture") for _ in range(11)), return_exceptions=True
        )
        assert sum(result is None for result in results) == 10
        errors = [result for result in results if isinstance(result, ApiError)]
        assert len(errors) == 1 and errors[0].status == 429
        limit_key = f"{resource.prefix}auth:limit:{scope}:{digest_secret('atomic-fixture')}"
        assert 0 < await resource.redis.ttl(limit_key) <= 300
    # 已有三次登录尝试，后续不同转发头也不能绕过真实 peer 限流。
    for _ in range(7):
        assert (await client.post("/api/v1/auth/login", json=body)).status_code == 401
    assert (
        await client.post(
            "/api/v1/auth/login", json=body, headers={"X-Forwarded-For": "203.0.113.1"}
        )
    ).status_code == 429


@pytest.mark.parametrize("dependency", ["database", "redis"])
async def test_unreachable_dependencies_return_real_failure(
    integration_resources, integration_client, dependency
):
    resource = integration_resources
    # 占住但不监听的本机随机端口，模拟连接被拒绝，不停止共享服务。
    with socket.socket() as blocked:
        blocked.bind(("127.0.0.1", 0))
        port = blocked.getsockname()[1]
        if dependency == "redis":
            original = resource.redis
            broken = Redis(host="127.0.0.1", port=port, db=14, socket_connect_timeout=1)
            resource.redis = broken
            route = "/api/v1/auth/captcha"
        else:
            original = resource.engine
            original_sessions = resource.sessions
            broken = create_async_engine(
                f"postgresql+asyncpg://test:test@127.0.0.1:{port}/newslens_test"
            )
            resource.engine = broken
            resource.sessions = async_sessionmaker(broken)
            route = "/api/v1/public/calendar?month=2026-11"
        try:
            assert (await integration_client.get("/api/v1/health/ready")).status_code == 503
            response = await integration_client.get(route)
            assert response.status_code == 503
            assert response.json()["data"] is None
            assert "127.0.0.1" not in response.text
        finally:
            if dependency == "redis":
                resource.redis = original
                await broken.aclose()
            else:
                resource.engine = original
                resource.sessions = original_sessions
                await broken.dispose()
