import base64
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fakeredis.aioredis import FakeRedis
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.core.security import hash_password
from app.main import create_app


@pytest.fixture(autouse=True)
def captcha_answer(monkeypatch):
    # 只替换测试中的随机答案，仍执行真实 PNG 绘制、摘要存储及一次性认证。
    monkeypatch.setattr("app.services.auth.generate_captcha_code", lambda: "ABCD")
    return "ABCD"


@pytest.fixture(scope="session")
def password_hash():
    return hash_password("correct password")


@pytest.fixture
def settings(password_hash):
    return Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://test:test@localhost/newslens_test",
        redis_url="redis://localhost/14",
        admin_username="admin",
        admin_password_hash=password_hash,
        ai_master_key=base64.b64encode(b"x" * 32).decode(),
    )


@pytest.fixture
async def fake_resources(settings):
    redis = FakeRedis(decode_responses=True)

    async def readiness():
        return {"database": False, "redis": await redis.ping(), "schema_revision": None}

    @asynccontextmanager
    async def session_context():
        yield SimpleNamespace(get=AsyncMock(return_value=None))

    def sessions():
        return session_context()

    resource = SimpleNamespace(
        settings=settings,
        redis=redis,
        prefix="newslens:test:unit:",
        sessions=sessions,
        readiness=readiness,
    )
    yield resource
    await redis.aclose()


@pytest.fixture
async def client(fake_resources):
    app = create_app(supplied_resources=fake_resources)
    app.state.resources = fake_resources
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client
