import base64
import re

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.security import digest_secret


def solve_captcha(data: dict) -> str:
    svg = base64.b64decode(data["image"].split(",", 1)[1]).decode()
    return re.search(r">([A-Z2-9]{4})</text>", svg).group(1)


async def login(client, *, password="correct password"):
    captcha = (await client.get("/api/v1/auth/captcha")).json()["data"]
    body = {
        "username": "admin",
        "password": password,
        "captcha_id": captcha["captcha_id"],
        "code": solve_captcha(captcha),
    }
    return await client.post("/api/v1/auth/login", json=body), body


async def test_live_and_unready_are_honest(client):
    assert (await client.get("/api/v1/health/live")).json()["data"] == {"alive": True}
    response = await client.get("/api/v1/health/ready")
    assert response.status_code == 503
    assert response.headers["x-request-id"]


async def test_captcha_login_logout_and_admin_permissions(client, fake_resources):
    assert (await client.get("/api/v1/admin/status")).status_code == 401
    response, body = await login(client)
    assert response.status_code == 200
    token = response.json()["data"]["token"]
    keys = await fake_resources.redis.keys(fake_resources.prefix + "session:*")
    assert keys == [fake_resources.prefix + "session:" + digest_secret(token)]
    assert await fake_resources.redis.ttl(keys[0]) <= 43200
    assert token not in await fake_resources.redis.get(keys[0])
    headers = {"Authorization": f"Bearer {token}"}
    info = await client.get("/api/v1/users/me", headers=headers)
    assert info.json()["data"] == {"username": "admin", "roles": ["admin"], "permissions": []}
    assert (await client.post("/api/v1/auth/login", json=body)).status_code == 401
    status = (await client.get("/api/v1/admin/status", headers=headers)).json()["data"]
    assert not status["capabilities"]["ai"]
    assert status["worker_heartbeat"] is None
    assert (await client.post("/api/v1/auth/logout", headers=headers)).status_code == 200
    assert (await client.get("/api/v1/users/me", headers=headers)).status_code == 401


async def test_wrong_password_consumes_captcha(client):
    response, body = await login(client, password="wrong")
    assert response.status_code == 401
    body["password"] = "correct password"
    assert (await client.post("/api/v1/auth/login", json=body)).status_code == 401


async def test_expired_captcha_and_session(client, fake_resources):
    captcha = (await client.get("/api/v1/auth/captcha")).json()["data"]
    key = fake_resources.prefix + "captcha:" + captcha["captcha_id"]
    assert 0 < await fake_resources.redis.ttl(key) <= 120
    await fake_resources.redis.expire(key, 0)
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
    response, _ = await login(client)
    token = response.json()["data"]["token"]
    await fake_resources.redis.expire(fake_resources.prefix + "session:" + digest_secret(token), 0)
    assert (
        await client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {token}"})
    ).status_code == 401


async def test_login_rate_limit_does_not_trust_forwarded_headers(client):
    _, body = await login(client, password="wrong")
    for _ in range(9):
        assert (await client.post("/api/v1/auth/login", json=body)).status_code == 401
    response = await client.post(
        "/api/v1/auth/login", json=body, headers={"X-Forwarded-For": "203.0.113.1"}
    )
    assert response.status_code == 429


async def test_validation_never_echoes_password_and_errors_are_enveloped(client):
    response = await client.post("/api/v1/auth/login", json={"password": "DO_NOT_LEAK"})
    assert response.status_code == 422
    assert "DO_NOT_LEAK" not in response.text
    assert response.json()["code"] == 422
    assert (await client.get("/api/v1/not-found")).json()["code"] == 404


async def test_redis_failure_is_closed(client, fake_resources, monkeypatch):
    async def fail(*args, **kwargs):
        raise RedisConnectionError("redis://:DO_NOT_LEAK@localhost")

    monkeypatch.setattr(fake_resources.redis, "get", fail)
    response = await client.get("/api/v1/users/me", headers={"Authorization": "Bearer test"})
    assert response.status_code == 503
    assert "DO_NOT_LEAK" not in response.text


@pytest.mark.parametrize(
    "scope,first,second",
    [
        ("username", "admin", "admin"),
        ("client", "127.0.0.1", "127.0.0.1"),
    ],
)
async def test_auth_limit_atomic_and_expires(fake_resources, scope, first, second):
    from app.api.errors import ApiError
    from app.services.auth import AuthService

    auth = AuthService(fake_resources)
    for _ in range(10):
        await auth.limit(scope, first)
    with pytest.raises(ApiError) as error:
        await auth.limit(scope, second)
    assert error.value.status == 429
    key = f"{auth.prefix}auth:limit:{scope}:{digest_secret(first)}"
    assert 0 < await auth.redis.ttl(key) <= 300
