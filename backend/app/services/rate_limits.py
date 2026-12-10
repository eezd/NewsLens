from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.dialects.postgresql import insert

from app.core.time import utcnow
from app.db.models import AppSetting


class RateLimitSettings(BaseModel):
    """固定连续 60 秒窗口；0 毫秒仅取消间隔，不能关闭窗口或上游冷却。"""

    model_config = ConfigDict(extra="forbid")
    requests_per_minute: int = Field(default=30, strict=True, ge=1, le=600000)
    min_interval_ms: int = Field(default=1000, strict=True, ge=0, le=60000)


async def load_rate_limit(session, source: str) -> RateLimitSettings:
    row = await session.get(AppSetting, f"crawl:rate:{source}")
    return RateLimitSettings() if row is None else RateLimitSettings.model_validate(row.value)


async def save_rate_limit(session, source: str, settings: RateLimitSettings):
    value = settings.model_dump()
    statement = insert(AppSetting).values(key=f"crawl:rate:{source}", value=value)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[AppSetting.key],
            set_={"value": value, "version": AppSetting.version + 1, "updated_at": utcnow()},
        )
    )
    return value
