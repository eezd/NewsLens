import logging
from datetime import date
from ipaddress import ip_address
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.ai.config import CredentialStore
from app.ai.skill_store import SkillStore
from app.ai.skills import Category
from app.ai.source_weights import SourceWeight, save_source_weight
from app.api.errors import ApiError, success
from app.api.schemas import BackfillSettings, JobStatus, LoginRequest, Source
from app.core.time import SHANGHAI, day_window, utcnow
from app.db.models import AppSetting, SourceState
from app.services.admin_queries import (
    AnalysisStatus,
    jobs_page,
    news_dto,
    news_page,
    news_query,
    reports_page,
)
from app.services.auth import AuthService
from app.services.discard import DiscardNews, discard_news
from app.services.public import (
    analysis_groups,
    calendar_data,
    current_analyses,
    event_dto,
    report_data,
)
from app.services.rate_limits import RateLimitSettings, load_rate_limit, save_rate_limit
from app.services.rss import rss_document
from app.services.source_settings import SourceSettings, source_dto, update_source

router = APIRouter(prefix="/api/v1")
logger = logging.getLogger("newslens")


def resources(request: Request):
    return request.app.state.resources


async def database(request: Request):
    try:
        async with resources(request).sessions() as session:
            yield session
    except (OSError, TimeoutError) as error:
        # asyncpg 建连失败可能直接抛出网络异常，未被 SQLAlchemy 包装。
        logger.error("数据库连接失败", extra={"error_type": type(error).__name__})
        raise ApiError(503, "数据库暂不可用") from error


async def admin(request: Request, authorization: str | None = Header(default=None)) -> str:
    return await AuthService(resources(request)).authenticate(authorization)


Admin = Annotated[str, Depends(admin)]
Database = Annotated[object, Depends(database)]


def client_address(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    # 仅显式启用的回环代理可提供专用单 IP 头，绝不解析任意 XFF 链。
    trusted = resources(request).settings.trusted_proxy_ip
    if trusted is not None and peer == trusted:
        values = request.headers.getlist("x-newslens-client-ip")
        if len(values) != 1:
            raise ApiError(400, "可信代理缺少唯一客户端地址")
        try:
            return str(ip_address(values[0]))
        except ValueError:
            raise ApiError(400, "可信代理客户端地址无效") from None
    return peer


@router.get("/health/live")
async def live():
    return success({"alive": True})


@router.get("/health/ready")
async def ready(request: Request):
    status = await resources(request).readiness()
    if not status["database"] or not status["redis"]:
        raise ApiError(503, "数据库、Redis 或迁移版本未就绪")
    return success(status)


@router.get("/auth/captcha")
async def captcha(request: Request):
    return success(await AuthService(resources(request)).captcha(client_address(request)))


@router.post("/auth/login")
async def login(request: Request, body: LoginRequest):
    return success(await AuthService(resources(request)).login(body, client_address(request)))


@router.post("/auth/logout")
async def logout(request: Request, _admin: Admin, authorization: str = Header()):
    await AuthService(resources(request)).logout(authorization)
    return success()


@router.get("/users/me")
async def me(username: Admin):
    return success({"username": username, "roles": ["admin"], "permissions": []})


@router.get("/admin/status")
async def status(request: Request, _admin: Admin):
    resource = resources(request)
    health = await resource.readiness()
    heartbeat = await resource.redis.get(resource.prefix + "worker:heartbeat")
    credentials = CredentialStore(resource)
    ai_configs = {p: await credentials.current(p) for p in ("realtime", "daily")}
    try:
        credentials.cipher()
        master_key_ready = True
    except ApiError:
        master_key_ready = False
    async with resource.sessions() as session:
        skills = {
            name: (await SkillStore(session).current(p))["hash"]
            for p, name in (("realtime", "news-analysis"), ("daily", "daily-report"))
        }
    return success(
        {
            **health,
            "worker_heartbeat": heartbeat,
            "phase": 4,
            "capabilities": {
                "collectors": True,
                "ai": any(c and c["enabled"] for c in ai_configs.values()),
                "rss": True,
                "browser": True,
            },
            "skills": skills,
            "ai": {
                "available": True,
                "master_key_ready": master_key_ready,
                **{
                    p: {
                        "configured": bool(c),
                        "verified": bool(c and c.get("verified_at")),
                        "enabled": bool(c and c["enabled"]),
                    }
                    for p, c in ai_configs.items()
                },
            },
            "worker": {"online": bool(heartbeat), "last_heartbeat_at": heartbeat},
            "checked_at": utcnow(),
        }
    )


@router.get("/admin/sources")
async def sources(_admin: Admin, session: Database):
    rows = (await session.scalars(select(SourceState).order_by(SourceState.source))).all()
    return success([await source_dto(session, row) for row in rows])


@router.patch("/admin/sources/{source}")
async def save_source(source: Source, body: SourceSettings, _admin: Admin, session: Database):
    async with session.begin():
        row = await session.get(SourceState, source, with_for_update=True)
        if row is None:
            raise ApiError(404, "来源不存在")
        await update_source(session, row, body)
        result = await source_dto(session, row)
    return success(result)


@router.put("/admin/sources/{source}/weight")
async def update_source_weight(
    source: Source, body: SourceWeight, _admin: Admin, session: Database
):
    async with session.begin():
        # 与日报发布时的来源锁串行；不检查采集空闲，也不修改来源采集状态。
        row = await session.get(SourceState, source, with_for_update=True)
        if row is None:
            raise ApiError(404, "来源不存在")
        value = await save_source_weight(session, source, body)
    return success(value)


@router.get("/admin/sources/{source}/rate-limit")
async def rate_limit(source: Source, _admin: Admin, session: Database):
    return success((await load_rate_limit(session, source)).model_dump())


@router.put("/admin/sources/{source}/rate-limit")
async def update_rate_limit(
    source: Source, body: RateLimitSettings, _admin: Admin, session: Database
):
    async with session.begin():
        value = await save_rate_limit(session, source, body)
    return success(value)


@router.get("/admin/settings/backfill")
async def backfill(_admin: Admin, session: Database):
    setting = await session.get(AppSetting, "backfill")
    if setting is None:
        raise ApiError(503, "缺少初始化设置，请检查迁移")
    return success(BackfillSettings.model_validate(setting.value).model_dump(mode="json"))


@router.put("/admin/settings/backfill")
async def save_backfill(body: BackfillSettings, _admin: Admin, session: Database):
    value = body.model_dump(mode="json")
    async with session.begin():
        rows = (
            await session.scalars(
                select(SourceState).order_by(SourceState.source).with_for_update()
            )
        ).all()
        for row in rows:
            await update_source(session, row, SourceSettings(backfill_start_at=body.start_at))
        statement = insert(AppSetting).values(key="backfill", value=value)
        await session.execute(
            statement.on_conflict_do_update(
                index_elements=[AppSetting.key],
                set_={"value": value, "version": AppSetting.version + 1, "updated_at": utcnow()},
            )
        )
    return success(value)


Page = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=100)]


@router.get("/admin/jobs")
async def jobs(
    _admin: Admin,
    session: Database,
    page: Page = 1,
    page_size: PageSize = 20,
    kind: str | None = Query(default=None, max_length=40),
    source: Source | None = None,
    status: JobStatus | None = None,
):
    return success(
        await jobs_page(session, page, page_size, kind=kind, source=source, status=status)
    )


@router.get("/admin/news")
async def admin_news(
    _admin: Admin,
    session: Database,
    page: Page = 1,
    page_size: PageSize = 20,
    q: str | None = Query(default=None, max_length=200),
    source: Source | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    category: Category | Literal["unclassified"] | None = None,
    analysis_status: AnalysisStatus | None = None,
):
    return success(
        await news_page(
            session,
            page,
            page_size,
            q=q,
            source=source,
            date_from=date_from,
            date_to=date_to,
            category=category,
            analysis_status=analysis_status,
        )
    )


@router.post("/admin/news/{news_id}/discard")
async def discard_article(news_id: UUID, body: DiscardNews, _admin: Admin, session: Database):
    async with session.begin():
        await discard_news(session, news_id, body.reason)
    return success()


@router.get("/admin/news/{news_id}")
async def admin_news_detail(news_id: UUID, _admin: Admin, session: Database):
    from app.db.models import NewsArticle

    query, _ = news_query()
    row = (await session.execute(query.where(NewsArticle.id == news_id))).one_or_none()
    if row is None:
        raise ApiError(404, "新闻不存在")
    return success(news_dto(*row, detail=True))


@router.get("/admin/reports")
async def admin_reports(
    _admin: Admin,
    session: Database,
    page: Page = 1,
    page_size: PageSize = 20,
    date_from: date | None = None,
    date_to: date | None = None,
):
    return success(await reports_page(session, page, page_size, date_from, date_to))


@router.get("/public/calendar")
async def public_calendar(
    session: Database, month: str = Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
):
    try:
        date.fromisoformat(month + "-01")
    except ValueError as error:
        raise ApiError(422, "月份无效") from error
    return success(await calendar_data(session, month))


@router.get("/public/analyses")
async def analyses(
    session: Database,
    date_: Annotated[date, Query(alias="date")],
    page: Page = 1,
    page_size: PageSize = 20,
    source: Source | None = None,
):
    start, end = day_window(date_)
    pairs = await current_analyses(session, start, end)
    groups = analysis_groups(pairs)
    if source:
        groups = [group for group in groups if any(pair[1].source == source for pair in group)]
    offset = (page - 1) * page_size
    return success(
        {
            "items": [event_dto(group) for group in groups[offset : offset + page_size]],
            "total": len(groups),
            "page": page,
            "page_size": page_size,
        }
    )


@router.get("/public/analyses/{analysis_id}")
async def analysis(analysis_id: UUID, session: Database):
    pairs = await current_analyses(session, analysis_id=analysis_id)
    if not pairs:
        raise ApiError(404, "该分析不存在或尚未发布")
    start, end = day_window(pairs[0][1].published_at.astimezone(SHANGHAI).date())
    day_pairs = await current_analyses(session, start, end)
    group = next(
        (
            group
            for group in analysis_groups(day_pairs)
            if any(pair[0].id == analysis_id for pair in group)
        ),
        None,
    )
    if group is None:
        raise ApiError(404, "该分析不存在或尚未发布")
    return success(event_dto(group))


@router.get("/public/reports/{day}")
async def report(day: date, session: Database):
    return success(await report_data(session, day))


@router.get("/rss/analyses.xml", response_class=Response)
async def analyses_rss(request: Request, session: Database):
    content = await rss_document(session, resources(request).settings.public_base_url, "analyses")
    return Response(content, media_type="application/rss+xml; charset=utf-8")


@router.get("/rss/daily.xml", response_class=Response)
async def daily_rss(request: Request, session: Database):
    content = await rss_document(session, resources(request).settings.public_base_url, "daily")
    return Response(content, media_type="application/rss+xml; charset=utf-8")
