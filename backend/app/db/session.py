import asyncio
from contextlib import asynccontextmanager

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import Settings

SCHEMA_REVISION = "0001"


class Resources:
    def __init__(self, settings: Settings, *, prefix: str = "newslens:"):
        self.settings = settings
        self.prefix = prefix
        self.engine = create_async_engine(
            settings.database_url.get_secret_value(),
            pool_pre_ping=True,
            connect_args={"timeout": 5, "command_timeout": 10},
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.redis = Redis.from_url(
            settings.redis_url.get_secret_value(),
            decode_responses=True,
            socket_connect_timeout=3,
            socket_timeout=3,
        )

    async def close(self) -> None:
        await self.redis.aclose()
        await self.engine.dispose()

    async def readiness(self) -> dict:
        async def database() -> bool:
            try:
                async with asyncio.timeout(5), self.engine.connect() as connection:
                    versions = (
                        (await connection.execute(text("SELECT version_num FROM alembic_version")))
                        .scalars()
                        .all()
                    )
                    return versions == [SCHEMA_REVISION]
            except Exception:
                return False

        async def redis() -> bool:
            try:
                return bool(await self.redis.ping())
            except Exception:
                return False

        pg_ok, redis_ok = await asyncio.gather(database(), redis())
        return {
            "database": pg_ok,
            "redis": redis_ok,
            "schema_revision": SCHEMA_REVISION if pg_ok else None,
        }


@asynccontextmanager
async def resources_context(settings: Settings):
    resources = Resources(settings)
    try:
        yield resources
    finally:
        await resources.close()
