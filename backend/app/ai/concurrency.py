from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.api.schemas import StrictModel
from app.core.time import utcnow
from app.db.models import AppSetting

CONCURRENCY_KEY = "ai:realtime:concurrency"


class AnalysisConcurrency(StrictModel):
    max_concurrency: int = Field(default=1, strict=True, ge=1, le=32)


async def load_analysis_concurrency(session) -> AnalysisConcurrency:
    row = await session.get(AppSetting, CONCURRENCY_KEY)
    return AnalysisConcurrency() if row is None else AnalysisConcurrency.model_validate(row.value)


async def save_analysis_concurrency(session, settings: AnalysisConcurrency):
    # 调度参数独立于模型快照；调整并发不使模型测试失效或重排已有任务。
    value = settings.model_dump()
    await session.execute(select(func.pg_advisory_xact_lock(2403, 1)))
    statement = insert(AppSetting).values(key=CONCURRENCY_KEY, value=value)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[AppSetting.key],
            set_={"value": value, "version": AppSetting.version + 1, "updated_at": utcnow()},
        )
    )
    return value
