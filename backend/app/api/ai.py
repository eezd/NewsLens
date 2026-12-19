import asyncio
from datetime import date, timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from pydantic import AwareDatetime, Field
from sqlalchemy import select

from app.ai.client import AIClient
from app.ai.concurrency import (
    AnalysisConcurrency,
    load_analysis_concurrency,
    save_analysis_concurrency,
)
from app.ai.config import (
    AIConfig,
    AIError,
    CredentialStore,
    EnableAI,
    Purpose,
    SaveAIConfig,
    snapshot_version,
)
from app.ai.service import (
    analysis_range_stats,
    enqueue_analysis,
    enqueue_analysis_range,
    enqueue_daily,
)
from app.ai.skill_store import SkillStore
from app.api.errors import ApiError, success
from app.api.routes import Admin, resources
from app.api.schemas import BackfillSettings, StrictModel
from app.core.time import utcnow
from app.crawling.service import make_queue
from app.db.models import Job, NewsArticle, SourceState
from app.services.admin_queries import coverage_dto
from app.services.news_scope import in_news_scope, news_scope_clause, visible_news_clause

router = APIRouter(prefix="/api/v1/admin/ai")


async def configured(resource, purpose):
    store = CredentialStore(resource)
    value = await store.current(purpose)
    if value is None:
        raise ApiError(409, "请先保存上游配置")
    client = AIClient(AIConfig.model_validate(value["config"]), store.decrypt(value, purpose))
    return store, value, client


@router.get("/settings")
async def settings(request: Request, _admin: Admin):
    store = CredentialStore(resources(request))
    result = {}
    async with resources(request).sessions() as session:
        for purpose in ("realtime", "daily"):
            skill = await SkillStore(session).current(purpose)
            result[purpose] = {
                **store.public(await store.current(purpose, session=session)),
                "skill": {"revision": skill["revision"], "hash": skill["hash"]},
            }
    return success(result)


@router.put("/settings/{purpose}")
async def save(purpose: Purpose, body: SaveAIConfig, request: Request, _admin: Admin):
    return success(await CredentialStore(resources(request)).save(purpose, body))


@router.post("/settings/{purpose}/models")
async def models(purpose: Purpose, request: Request, _admin: Admin):
    _, _, client = await configured(resources(request), purpose)
    try:
        async with asyncio.timeout(180):
            return success(await client.models())
    except TimeoutError:
        raise ApiError(502, "获取模型失败：UPSTREAM_NETWORK_ERROR") from None
    except AIError as error:
        raise ApiError(502, "获取模型失败：" + str(error)) from error


@router.post("/settings/{purpose}/test")
async def test(purpose: Purpose, request: Request, _admin: Admin):
    store, value, client = await configured(resources(request), purpose)
    try:
        async with asyncio.timeout(180):
            usage = await client.probe()
    except TimeoutError:
        raise ApiError(502, "配置测试失败：UPSTREAM_NETWORK_ERROR") from None
    except AIError as error:
        raise ApiError(502, "配置测试失败：" + str(error)) from error
    result = await store.mark_verified(purpose, value["config_hash"])
    return success({**result, "usage": usage})


@router.post("/settings/{purpose}/enable")
async def enable(purpose: Purpose, body: EnableAI, request: Request, _admin: Admin):
    return success(await CredentialStore(resources(request)).enable(purpose, body.enabled))


@router.get("/realtime/concurrency")
async def concurrency(request: Request, _admin: Admin):
    async with resources(request).sessions() as session:
        return success((await load_analysis_concurrency(session)).model_dump())


@router.put("/realtime/concurrency")
async def save_concurrency(body: AnalysisConcurrency, request: Request, _admin: Admin):
    async with resources(request).sessions.begin() as session:
        return success(await save_analysis_concurrency(session, body))


@router.get("/jobs")
async def ai_jobs(request: Request, _admin: Admin):
    async with resources(request).sessions() as session:
        rows = (
            await session.scalars(
                select(Job)
                .where(Job.kind.in_(("analyze_news", "build_daily_report")))
                .order_by(Job.enqueued_at.desc())
                .limit(100)
            )
        ).all()
        return success(
            [
                {
                    "id": job.id.hex,
                    "kind": job.kind,
                    "status": job.status,
                    "last_error": job.last_error,
                    "progress": job.progress,
                }
                for job in rows
            ]
        )


class AnalyzeBatch(StrictModel):
    news_ids: list[UUID] = Field(min_length=1, max_length=100)


@router.post("/analyses")
async def analyze(body: AnalyzeBatch, request: Request, _admin: Admin):
    resource = resources(request)
    queue = make_queue(resource)
    async with resource.sessions.begin() as session:
        rows = list(
            (
                await session.scalars(
                    select(NewsArticle)
                    .where(NewsArticle.id.in_(body.news_ids))
                    .order_by(NewsArticle.id)
                )
            ).all()
        )
        if len(rows) != len(set(body.news_ids)):
            raise ApiError(404, "有新闻不存在")
        if any(not in_news_scope(row) for row in rows):
            raise ApiError(409, "金十 VIP/PLUS 付费内容不参与分析", "PAID_CONTENT_EXCLUDED")
        if any(row.content_status != "ready" or not row.body_text for row in rows):
            raise ApiError(409, "只能分析已取得全文的新闻")
        ids = []
        for row in rows:
            job_id = await enqueue_analysis(resource, queue, session, row, historical=True)
            if job_id is None:
                raise ApiError(409, "请先测试并启用实时分析配置")
            ids.append(str(job_id))
    return success({"job_ids": ids})


@router.get("/analyses/progress")
async def analysis_progress(
    request: Request,
    _admin: Admin,
    start_at: AwareDatetime | None = None,
    end_at: AwareDatetime | None = None,
):
    end = end_at or utcnow()
    start = start_at or end - timedelta(hours=48)
    if start > end or end > utcnow():
        raise ApiError(422, "分析范围必须是过去的有效时间区间")
    resource = resources(request)
    async with resource.sessions() as session:
        value = await CredentialStore(resource).current("realtime", session=session)
        skill = await SkillStore(session).skill("realtime")
        pin = (
            {
                "config_hash": snapshot_version("realtime", value["config_hash"], skill.hash),
                "skill_hash": skill.hash,
            }
            if value
            else None
        )
        return success(await analysis_range_stats(session, start, end, pin))


@router.post("/analyses/backfill")
async def backfill_analysis(body: BackfillSettings, request: Request, _admin: Admin):
    resource = resources(request)
    end = utcnow()
    if body.start_at > end:
        raise ApiError(422, "回补起点不能晚于当前时间")
    async with resource.sessions.begin() as session:
        count = await enqueue_analysis_range(
            resource, make_queue(resource), session, body.start_at, end
        )
    return success({"start_at": body.start_at, "end_at": end, "submitted": count})


@router.get("/news")
async def news(request: Request, _admin: Admin):
    async with resources(request).sessions() as session:
        rows = (
            await session.scalars(
                select(NewsArticle)
                .where(news_scope_clause(), visible_news_clause())
                .order_by(NewsArticle.published_at.desc(), NewsArticle.id)
                .limit(100)
            )
        ).all()
        return success(
            [
                {
                    "id": str(row.id),
                    "title": row.title,
                    "source": row.source,
                    "content_status": row.content_status,
                    "revision": row.revision,
                    "published_at": row.published_at,
                }
                for row in rows
            ]
        )


@router.get("/reports/{day}/coverage")
async def coverage(day: date, request: Request, _admin: Admin):
    async with resources(request).sessions() as session:
        return success(await coverage_dto(session, day))


@router.post("/reports/{day}")
async def report(day: date, request: Request, _admin: Admin):
    resource = resources(request)
    async with resource.sessions.begin() as session:
        try:
            job_id = await enqueue_daily(resource, make_queue(resource), session, day)
        except AIError as error:
            raise ApiError(409, "请先测试并启用日报配置") from error
    return success({"job_id": str(job_id)})


@router.post("/jobs/{job_id}/retry")
async def retry(job_id: UUID, request: Request, _admin: Admin):
    resource = resources(request)
    queue = make_queue(resource)
    async with resource.sessions.begin() as session:
        job = await session.get(Job, job_id, with_for_update=True)
        if (
            not job
            or job.kind not in ("analyze_news", "build_daily_report")
            or job.status != "failed"
        ):
            raise ApiError(409, "只允许显式重试失败的 AI 任务；取消任务不自动重建")
        if job.kind == "build_daily_report":
            await session.scalars(
                select(SourceState).order_by(SourceState.source).with_for_update()
            )
        retry_id = await queue.enqueue(
            job.kind, job.payload, "ai:retry:" + uuid4().hex, session=session
        )
        new_job = await session.get(Job, retry_id)
        new_job.progress = dict(job.progress)
    return success({"job_id": str(retry_id)})
