from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import aliased

from app.ai.concurrency import load_analysis_concurrency
from app.api.errors import ApiError
from app.api.schemas import (
    AnalyzeNewsPayload,
    BrowserLoginPayload,
    BuildDailyReportPayload,
    CrawlBackfillPayload,
    CrawlDetailsPayload,
    CrawlIncrementalPayload,
    CrawlSamplePayload,
)
from app.core.time import utcnow
from app.db.models import AppSetting, Job, SourceState

AI_RETRY_ERRORS = {
    "UPSTREAM_NETWORK_ERROR": "上游网络异常",
    "UPSTREAM_REJECTED_REQUEST": "上游拒绝请求",
}
AI_NETWORK_DELAYS = (15, 60, 120, 360, 900)


def ai_retry_reason(kind: str, error: str | None) -> str | None:
    if kind == "build_daily_report" and error == "INCOMPLETE_RESPONSE":
        return "日报上游响应不完整"
    if kind in ("analyze_news", "build_daily_report") and error:
        return AI_RETRY_ERRORS.get(error)
    return None


PAYLOAD_ADAPTERS = {
    "browser_login": TypeAdapter(BrowserLoginPayload),
    "crawl_sample": TypeAdapter(CrawlSamplePayload),
    "crawl_details": TypeAdapter(CrawlDetailsPayload),
    "crawl_incremental": TypeAdapter(CrawlIncrementalPayload),
    "crawl_backfill": TypeAdapter(CrawlBackfillPayload),
    "analyze_news": TypeAdapter(AnalyzeNewsPayload),
    "build_daily_report": TypeAdapter(BuildDailyReportPayload),
}


@dataclass(frozen=True)
class Handler:
    run: Callable[["Lease", dict], Awaitable[dict]]
    safe_to_retry: bool = False


@dataclass(frozen=True)
class Lease:
    id: UUID
    owner_id: str
    version: int
    kind: str
    payload: dict
    attempts: int
    max_attempts: int


class JobQueue:
    def __init__(self, sessions, handlers: dict[str, Handler]):
        self.sessions = sessions
        self.handlers = handlers

    async def enqueue(self, kind: str, payload: dict, dedupe_key: str, *, session=None) -> UUID:
        if kind not in self.handlers:
            raise ApiError(409, "该任务处理器尚未实现", "FEATURE_NOT_READY")
        validated = PAYLOAD_ADAPTERS[kind].validate_python({**payload, "kind": kind})
        data = validated.model_dump(mode="json")
        priority = 100 if kind == "crawl_backfill" or data.get("historical") else 20
        if kind in ("crawl_incremental", "analyze_news") and not data.get("historical"):
            priority = 10

        async def persist(session):
            statement = insert(Job).values(
                kind=kind, payload=data, dedupe_key=dedupe_key, priority=priority
            )
            result = await session.execute(
                statement.on_conflict_do_nothing(index_elements=[Job.dedupe_key]).returning(Job.id)
            )
            job_id = result.scalar_one_or_none()
            if job_id is None:
                job_id = (
                    await session.execute(select(Job.id).where(Job.dedupe_key == dedupe_key))
                ).scalar_one()
            return job_id

        if session is not None:
            return await persist(session)
        async with self.sessions.begin() as transaction:
            return await persist(transaction)

    async def claim(
        self, owner_id: str, *, lane: Literal["all", "general", "login", "analysis"] = "all"
    ) -> Lease | None:
        if lane not in ("all", "general", "login", "analysis"):
            raise ValueError("INVALID_WORKER_LANE")
        now = utcnow()
        async with self.sessions.begin() as session:
            analysis_full = False
            if lane in ("all", "analysis"):
                # 跨 worker 串行化计数与领取；锁仅覆盖短事务，不占模型网络等待。
                await session.execute(select(func.pg_advisory_xact_lock(2403, 1)))
                limit = (await load_analysis_concurrency(session)).max_concurrency
                running = await session.scalar(
                    select(func.count())
                    .select_from(Job)
                    .where(
                        Job.kind == "analyze_news",
                        Job.status == "running",
                        Job.lease_expires_at > now,
                    )
                )
                analysis_full = running >= limit
            active = aliased(Job)
            source_busy = (
                select(active.id)
                .where(
                    active.id != Job.id,
                    active.payload["source"].astext == Job.payload["source"].astext,
                    # 仅金十登录与 HTTP 采集放开互斥；其它同源组合仍串行。
                    ~and_(
                        Job.payload["source"].astext == "jin10",
                        or_(
                            and_(
                                Job.kind == "browser_login",
                                active.kind.in_(
                                    [
                                        "crawl_sample",
                                        "crawl_incremental",
                                        "crawl_backfill",
                                        "crawl_details",
                                    ]
                                ),
                            ),
                            and_(
                                active.kind == "browser_login",
                                Job.kind.in_(
                                    [
                                        "crawl_sample",
                                        "crawl_incremental",
                                        "crawl_backfill",
                                        "crawl_details",
                                    ]
                                ),
                            ),
                        ),
                    ),
                    active.status.in_(["running", "waiting_human"]),
                    # 过期人工等待必须先处理；不能让已排队任务抢先打开同一浏览器。
                    or_(active.lease_expires_at > now, active.status == "waiting_human"),
                )
                .exists()
            )
            # expired running/waiting_human 也受锁保护；人工等待过期后失败，不自动接管浏览器。
            candidates = (
                select(Job)
                .where(
                    or_(
                        and_(Job.status == "queued", Job.available_at <= now),
                        and_(
                            Job.status.in_(["running", "waiting_human"]),
                            Job.lease_expires_at <= now,
                        ),
                    )
                )
                .where(~source_busy)
                # 三源增量可能一直有积压。日报和补抓等满一个周期后和增量按先后领取。
                .order_by(
                    case(
                        (
                            and_(
                                Job.kind.in_(["build_daily_report", "crawl_details"]),
                                Job.available_at <= now - timedelta(seconds=60),
                            ),
                            10,
                        ),
                        else_=Job.priority,
                    ),
                    Job.enqueued_at,
                    Job.id,
                )
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if lane == "login":
                candidates = candidates.where(Job.kind == "browser_login")
            elif lane == "general":
                candidates = candidates.where(Job.kind.not_in(["browser_login", "analyze_news"]))
            elif lane == "analysis":
                if analysis_full:
                    return None
                candidates = candidates.where(Job.kind == "analyze_news")
            elif analysis_full:
                candidates = candidates.where(Job.kind != "analyze_news")
            job = (await session.execute(candidates)).scalar_one_or_none()
            if job is None:
                return None
            source = job.payload.get("source")
            if source is not None:
                source_id = {"wallstreetcn": 1, "cls": 3, "jin10": 4}.get(source)
                if source_id is None:
                    job.status = "failed"
                    job.last_error = "INVALID_SOURCE"
                    job.completed_at = now
                    return None
                # 短事务 advisory lock 序列化同来源领取；不在网络等待期间持锁。
                locked = await session.scalar(
                    select(func.pg_try_advisory_xact_lock(2401, source_id))
                )
                if not locked or await session.scalar(
                    select(source_busy).select_from(Job).where(Job.id == job.id)
                ):
                    return None
            handler = self.handlers.get(job.kind)
            if (
                job.status == "waiting_human"
                or (job.status == "running" and handler is not None and not handler.safe_to_retry)
                # 仅正常归还的可重试上游错误允许超出上限。过期租约仍按原规则处理。
                or (
                    job.attempts >= job.max_attempts
                    and not (
                        job.status == "queued"
                        and job.last_error in AI_RETRY_ERRORS
                        and ai_retry_reason(job.kind, job.last_error)
                    )
                )
            ):
                if job.status == "waiting_human" and source == "jin10":
                    state = await session.scalar(
                        select(SourceState).where(SourceState.source == source).with_for_update()
                    )
                    auth = await session.get(AppSetting, "crawl:auth:jin10")
                    if state:
                        state.last_error = "HUMAN_WAIT_EXPIRED"
                        if not auth or auth.value.get("state") != "available":
                            state.login_state = "manual_recovery_required"
                job.status = "failed"
                job.last_error = "执行租约失效，需人工确认后重新提交"
                job.completed_at = now
                job.lease_expires_at = None
                return None
            job.status = "running"
            job.last_error = None
            job.owner_id = owner_id
            job.lease_version += 1
            job.attempts += 1
            job.heartbeat_at = now
            job.lease_expires_at = now + timedelta(seconds=60)
            return Lease(
                job.id,
                owner_id,
                job.lease_version,
                job.kind,
                job.payload,
                job.attempts,
                job.max_attempts,
            )

    @staticmethod
    def owned(lease: Lease):
        return and_(
            Job.id == lease.id,
            Job.owner_id == lease.owner_id,
            Job.lease_version == lease.version,
            Job.status.in_(["running", "waiting_human"]),
            Job.lease_expires_at > utcnow(),
        )

    async def heartbeat(self, lease: Lease) -> bool:
        async with self.sessions.begin() as session:
            result = await session.execute(
                update(Job)
                .where(self.owned(lease))
                .values(heartbeat_at=utcnow(), lease_expires_at=utcnow() + timedelta(seconds=60))
            )
            return result.rowcount == 1

    async def progress(self, lease: Lease, progress: dict, *, waiting_human: bool = False) -> bool:
        async with self.sessions.begin() as session:
            result = await session.execute(
                update(Job)
                .where(self.owned(lease))
                .values(progress=progress, status="waiting_human" if waiting_human else "running")
            )
            return result.rowcount == 1

    async def finish(
        self, lease: Lease, *, result: dict | None = None, error: str | None = None
    ) -> bool:
        handler = self.handlers.get(lease.kind)
        ai_retry = ai_retry_reason(lease.kind, error)
        # 响应不完整也可能是输出预算耗尽，仅在普通尝试次数内恢复日报断点。
        if ai_retry:
            retry = error in AI_RETRY_ERRORS or lease.attempts < lease.max_attempts
        else:
            retry = (
                error is not None
                and handler is not None
                and handler.safe_to_retry
                and lease.attempts < lease.max_attempts
            )
        values = {
            "status": "queued" if retry else "failed" if error else "succeeded",
            "result": result or {},
            "last_error": error,
            "lease_expires_at": None,
            "owner_id": None,
            "completed_at": None if retry else utcnow(),
        }
        if retry:
            delay = (
                AI_NETWORK_DELAYS[min(lease.attempts, len(AI_NETWORK_DELAYS)) - 1]
                if ai_retry
                else min(60, 2**lease.attempts)
            )
            values["available_at"] = utcnow() + timedelta(seconds=delay)
        async with self.sessions.begin() as session:
            changed = await session.execute(update(Job).where(self.owned(lease)).values(**values))
            return changed.rowcount == 1

    async def cancel(self, job_id: UUID) -> bool:
        async with self.sessions.begin() as session:
            changed = await session.execute(
                update(Job)
                .where(Job.id == job_id, Job.status.in_(["queued", "running", "waiting_human"]))
                .values(status="cancelled", completed_at=utcnow(), lease_expires_at=None)
            )
            return changed.rowcount == 1
