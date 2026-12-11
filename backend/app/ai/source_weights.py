"""来源权重仅用于模型输入，不参与采集或任务调度。"""

from pydantic import Field
from sqlalchemy.dialects.postgresql import insert

from app.api.schemas import StrictModel
from app.core.time import utcnow
from app.db.models import AppSetting

WEIGHT_KEY_PREFIX = "ai:source-weight:"
WEIGHT_GUIDANCE = (
    "来源权重 source_weight 为管理员分配的1–10整数，默认5，越高表示生成分析时越应关注该来源。"
    "日报节点的 source_weights 是 analysis_id 到来源权重的映射，汇总时应保留这一参考。"
    "权重仅用于内容侧重点，不代表事实可信度，不得据此编造事实、遗漏低权重新闻或省略必要引用。"
)


class SourceWeight(StrictModel):
    weight: int = Field(default=5, strict=True, ge=1, le=10)


async def load_source_weight(session, source: str) -> SourceWeight:
    row = await session.get(AppSetting, WEIGHT_KEY_PREFIX + source)
    return SourceWeight() if row is None else SourceWeight.model_validate(row.value)


async def load_source_weight_snapshot(session, source: str) -> dict[str, int]:
    row = await session.get(AppSetting, WEIGHT_KEY_PREFIX + source)
    settings = SourceWeight() if row is None else SourceWeight.model_validate(row.value)
    return {
        "source_weight": settings.weight,
        "source_weight_version": 0 if row is None else row.version,
    }


async def save_source_weight(session, source: str, settings: SourceWeight):
    value = settings.model_dump()
    statement = insert(AppSetting).values(key=WEIGHT_KEY_PREFIX + source, value=value)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[AppSetting.key],
            set_={"value": value, "version": AppSetting.version + 1, "updated_at": utcnow()},
        )
    )
    return value
