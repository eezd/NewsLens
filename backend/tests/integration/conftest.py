import base64
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from app.core.config import Settings
from app.db.session import Resources
from app.main import create_app


@pytest.fixture
def browser_profile():
    # 生产 Profile 保留；集成测试的 Cookie/二维码状态仅在本项测试中存在。
    with tempfile.TemporaryDirectory(prefix="newslens-test-browser-") as directory:
        yield Path(directory) / "jin10"


@pytest.fixture
async def integration_resources(password_hash):
    database_url = os.getenv("NEWSLENS_TEST_DATABASE_URL")
    redis_url = os.getenv("NEWSLENS_TEST_REDIS_URL")
    if not database_url or not redis_url:
        pytest.fail(
            "集成验证受阻：需显式提供 NEWSLENS_TEST_DATABASE_URL 和 "
            "NEWSLENS_TEST_REDIS_URL；未访问共享默认库"
        )
    if urlsplit(database_url).path != "/newslens_test":
        pytest.fail("集成测试只允许明确的 newslens_test 数据库")
    settings = Settings(
        _env_file=None,
        database_url=database_url,
        redis_url=redis_url,
        admin_username="admin",
        admin_password_hash=password_hash,
        ai_master_key=base64.b64encode(b"x" * 32).decode(),
    )
    schema = "test_" + uuid4().hex
    resource = Resources(settings, prefix=f"newslens:test:{uuid4().hex}:")
    await resource.engine.dispose()
    # 随机 schema、随机 Redis 前缀；即使测试库不为空也不触碰其他对象。
    management = create_async_engine(database_url)
    async with management.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    resource.engine = create_async_engine(
        database_url, connect_args={"server_settings": {"search_path": schema}}
    )
    resource.sessions = async_sessionmaker(resource.engine, expire_on_commit=False)
    try:
        assert await resource.redis.ping()
        config = Config("alembic.ini")
        async with resource.engine.begin() as connection:

            def migrate(sync_connection):
                config.attributes["connection"] = sync_connection
                command.upgrade(config, "head")

            await connection.run_sync(migrate)
        yield resource
    finally:
        try:
            async for key in resource.redis.scan_iter(match=resource.prefix + "*"):
                await resource.redis.delete(key)
        finally:
            try:
                await resource.close()
            finally:
                try:
                    async with management.begin() as connection:
                        await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
                finally:
                    await management.dispose()


@pytest.fixture
async def integration_client(integration_resources):
    app = create_app(supplied_resources=integration_resources)
    app.state.resources = integration_resources
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client
