from pydantic import AwareDatetime, Field, field_validator, model_validator
from sqlalchemy import func, select

from app.ai.source_weights import load_source_weight
from app.api.errors import ApiError
from app.api.schemas import BackfillSettings, StrictModel
from app.crawling.realtime import REALTIME_VERSION
from app.db.models import Job, NewsArticle

ACTIVE = ("queued", "running", "waiting_human")


class SourceSettings(StrictModel):
    enabled: bool | None = Field(default=None, strict=True)
    backfill_start_at: AwareDatetime | None = None

    @field_validator("backfill_start_at")
    @classmethod
    def not_future(cls, value):
        return BackfillSettings.not_future(value) if value else value

    @model_validator(mode="after")
    def supplied(self):
        if not self.model_fields_set or any(
            getattr(self, key) is None for key in self.model_fields_set
        ):
            raise ValueError("必须提供启停或回补起点，且不能为 null")
        return self


async def source_dto(session, row):
    counts = dict(
        (
            await session.execute(
                select(NewsArticle.content_status, func.count())
                .where(NewsArticle.source == row.source)
                .group_by(NewsArticle.content_status)
            )
        ).all()
    )
    return {
        "source": row.source,
        "enabled": row.enabled,
        "weight": (await load_source_weight(session, row.source)).weight,
        "adapter_ready": row.adapter_ready,
        "backfill_start_at": row.backfill_start_at,
        "login_state": row.login_state,
        "last_success_at": row.last_success_at,
        "status_message": row.last_error or ("已采集" if row.adapter_ready else "待执行采集验证"),
        "last_error": row.last_error,
        "incremental_checkpoint": row.incremental_checkpoint,
        "backfill_checkpoint": row.backfill_checkpoint,
        "counts": {
            "articles": sum(counts.values()),
            "ready": counts.get("ready", 0),
            "pending": sum(
                v for k, v in counts.items() if k not in ("ready", "restricted", "discarded")
            ),
            "restricted": counts.get("restricted", 0),
        },
    }


async def ensure_idle(session, source):
    conflict = await session.scalar(
        select(Job.id)
        .where(
            Job.status.in_(ACTIVE),
            (Job.kind == "build_daily_report")
            | (
                (Job.kind.like("crawl_%") | (Job.kind == "browser_login"))
                & (
                    (Job.payload["source"].astext == source)
                    | ((Job.kind == "browser_login") & (source == "jin10"))
                )
            ),
        )
        .limit(1)
    )
    if conflict:
        raise ApiError(409, "存在未结束的相关采集、浏览器或日报任务，请先结束或取消")


async def update_source(session, row, body):
    changed = (body.enabled is not None and row.enabled != body.enabled) or (
        body.backfill_start_at is not None and row.backfill_start_at != body.backfill_start_at
    )
    if not changed:
        return
    changing_start = (
        body.backfill_start_at is not None and row.backfill_start_at != body.backfill_start_at
    )
    # 实时任务持续轮询时仍可停用来源；已运行任务的下一次提交会校验 enabled 并停止。
    if body.enabled is not False or changing_start:
        await ensure_idle(session, row.source)
    if body.enabled is not None:
        row.enabled = body.enabled
    if body.backfill_start_at is not None and row.backfill_start_at != body.backfill_start_at:
        row.backfill_start_at = body.backfill_start_at
        # 回补设置只重置历史进度；新实时链路的高水位和覆盖证明独立保留。
        if row.incremental_checkpoint.get("realtime_version") != REALTIME_VERSION:
            row.incremental_checkpoint = {}
        row.backfill_checkpoint = {}
    await session.flush()
