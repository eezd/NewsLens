import asyncio
import os

from sqlalchemy.ext.asyncio import create_async_engine

from alembic import context
from app.db.models import Base

# 离线 SQL 不需要读取应用凭据；在线迁移必须显式指定专用 URL。
url = os.environ.get("DATABASE_URL")


def do_migrations(connection):
    context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def online():
    from urllib.parse import urlsplit

    if not url:
        raise RuntimeError("在线迁移需要显式设置 DATABASE_URL，应用启动不会自动迁移")
    parts = urlsplit(url)
    if parts.scheme != "postgresql+asyncpg" or parts.path not in ("/newslens", "/newslens_test"):
        raise RuntimeError("迁移仅允许专用 newslens 或 newslens_test 数据库")
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(do_migrations)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    context.configure(
        url="postgresql+asyncpg://localhost/newslens",
        target_metadata=Base.metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    supplied_connection = context.config.attributes.get("connection")
    if supplied_connection is not None:
        do_migrations(supplied_connection)
    else:
        asyncio.run(online())
