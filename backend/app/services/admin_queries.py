"""管理端白名单投影与参数化查询，不暴露模型正文、凭据或原始采集响应。"""

from datetime import timedelta
from typing import Literal

from sqlalchemy import String, and_, case, cast, func, select

from app.ai.packages import visible_analysis_clause
from app.ai.service import report_inputs
from app.ai.skills import ReadableNewsAnalysisResult
from app.api.errors import ApiError
from app.core.time import SHANGHAI, day_window, report_due_at, utcnow
from app.db.models import AppSetting, DailyReport, Job, NewsAnalysis, NewsArticle
from app.services.jobs import ai_retry_reason
from app.services.news_scope import news_scope_clause, visible_news_clause
from app.services.public import analysis_dto, safe_source_url
from app.services.reports import Coverage

AnalysisStatus = Literal[
    "discarded",
    "low_weight",
    "missing_content",
    "unanalysed",
    "queued",
    "running",
    "analysed",
    "failed",
    "cancelled",
]
STATUSES = ("queued", "running", "waiting_human", "succeeded", "failed", "cancelled")


def job_source():
    article_source = (
        select(NewsArticle.source)
        .where(cast(NewsArticle.id, String) == Job.payload["news_id"].astext)
        .correlate(Job)
        .scalar_subquery()
    )
    return case(
        (Job.kind == "browser_login", "jin10"),
        (Job.kind == "analyze_news", article_source),
        else_=Job.payload["source"].astext,
    )


def job_dto(job, *, source=None, news_title=None, news_published_at=None):
    progress = job.progress or {}
    # 日报 progress 的 nodes/completed 包含模型正文，不向管理列表暴露。
    clean = {
        key: progress[key]
        for key in ("pages", "articles", "saved", "details", "stage", "source", "level")
        if key in progress and isinstance(progress[key], (int, str))
    }
    if job.status == "queued" and (reason := ai_retry_reason(job.kind, job.last_error)):
        due = job.available_at.astimezone(SHANGHAI).strftime("%m-%d %H:%M:%S")
        clean["stage"] = f"{reason}，预计北京时间 {due} 第 {job.attempts} 次重试"
    completed = total = percent = None
    if isinstance(progress.get("completed"), list) and isinstance(progress.get("nodes"), list):
        # completed 是当前层批次数，nodes 是输入节点数，不是相同单位；不计算百分比。
        clean["completed_batches"] = len(progress["completed"])
    if job.kind == "build_daily_report" and job.status == "running":
        level = clean.get("level", 0)
        stage = "合并分批结果" if level else "归纳入选新闻"
        clean["stage"] = f"正在{stage}，本轮已完成 {clean.get('completed_batches', 0)} 批"
    if type(progress.get("completed_count")) is int and type(progress.get("total_count")) is int:
        completed, total = progress["completed_count"], progress["total_count"]
        if 0 <= completed <= total and total > 0:
            percent = round(completed * 100 / total)
        else:
            completed = total = None
    return {
        "id": str(job.id),
        "kind": job.kind,
        "source": source or ("jin10" if job.kind == "browser_login" else job.payload.get("source")),
        "status": job.status,
        "priority": job.priority,
        "attempts": job.attempts,
        "enqueued_at": job.enqueued_at,
        "completed_at": job.completed_at,
        "progress": clean,
        "last_error": job.last_error,
        "news_id": job.payload.get("news_id"),
        "news_title": news_title,
        "news_published_at": news_published_at,
        "report_date": job.payload.get("report_date"),
        "actions": {
            "cancel": job.status in STATUSES[:3],
            "retry": job.status == "failed" and job.kind in ("analyze_news", "build_daily_report"),
            "open_browser": job.status == "waiting_human"
            and (job.kind == "browser_login" or job.payload.get("source") == "jin10"),
        },
        "display_progress": {
            "completed": completed,
            "total": total,
            "percent": percent,
            "stage": clean.get("stage"),
        },
    }


async def jobs_page(session, page, page_size, *, kind=None, source=None, status=None):
    filters = []
    if kind:
        filters.append(Job.kind == kind)
    if source:
        filters.append(job_source() == source)
    counts = {key: 0 for key in STATUSES}
    counts.update(
        dict(
            (
                await session.execute(
                    select(Job.status, func.count()).where(*filters).group_by(Job.status)
                )
            ).all()
        )
    )
    if status:
        filters.append(Job.status == status)
    total = await session.scalar(select(func.count()).select_from(Job).where(*filters))
    rows = (
        await session.execute(
            select(Job, job_source().label("source"), NewsArticle.title, NewsArticle.published_at)
            .outerjoin(
                NewsArticle,
                and_(
                    Job.kind == "analyze_news",
                    cast(NewsArticle.id, String) == Job.payload["news_id"].astext,
                ),
            )
            .where(*filters)
            .order_by(Job.enqueued_at.desc(), Job.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return {
        "items": [
            job_dto(row, source=source, news_title=title, news_published_at=published_at)
            for row, source, title, published_at in rows
        ],
        "counts": counts,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def news_query():
    latest = (
        select(Job.id)
        .where(
            Job.kind == "analyze_news",
            Job.payload["news_id"].astext == cast(NewsArticle.id, String),
            Job.payload["news_revision"].astext == cast(NewsArticle.revision, String),
        )
        .order_by(Job.enqueued_at.desc(), Job.id.desc())
        .limit(1)
        .correlate(NewsArticle)
        .scalar_subquery()
    )
    state = case(
        (NewsArticle.content_status == "discarded", "discarded"),
        (
            (NewsArticle.content_status != "ready")
            | NewsArticle.body_text.is_(None)
            | (NewsArticle.body_text == ""),
            "missing_content",
        ),
        (NewsAnalysis.id.is_not(None) & ~visible_analysis_clause(), "low_weight"),
        (NewsAnalysis.id.is_not(None), "analysed"),
        (Job.status.in_(("queued", "running", "failed", "cancelled")), Job.status),
        else_="unanalysed",
    )
    query = (
        select(NewsArticle, NewsAnalysis, Job, state.label("analysis_status"))
        .outerjoin(
            NewsAnalysis,
            and_(
                NewsAnalysis.news_id == NewsArticle.id,
                NewsArticle.content_status == "ready",
                NewsArticle.body_text.is_not(None),
                NewsArticle.body_text != "",
                NewsAnalysis.news_revision == NewsArticle.revision,
                NewsAnalysis.is_current.is_(True),
                NewsAnalysis.status == "published",
            ),
        )
        .outerjoin(Job, Job.id == latest)
        .where(
            news_scope_clause(include_discarded=True),
            visible_news_clause(),
        )
    )
    return query, state


def news_dto(article, analysis, job, state, *, detail=False):
    result = ReadableNewsAnalysisResult.model_validate(analysis.result) if analysis else None
    data = {
        "id": str(article.id),
        "title": article.title,
        "source": article.source,
        "canonical_url": safe_source_url(article.canonical_url),
        "published_at": article.published_at,
        "fetched_at": article.fetched_at,
        "content_status": article.content_status,
        "revision": article.revision,
        "body_length": len(article.body_text or ""),
        "analysis_status": state,
        "analysis_id": str(analysis.id) if analysis else None,
        "summary": result.summary if result else None,
        "importance": result.importance if result else None,
        "category": result.category if result else None,
        "latest_job": job_dto(job, source=article.source) if job else None,
    }
    if detail:
        data["discard_reason"] = (
            article.raw_payload.get("discard_reason")
            if article.content_status == "discarded"
            else None
        )
        data["body_text"] = article.body_text
        data["analysis"] = (
            {
                **analysis_dto(analysis, article),
                "model_id": analysis.model_id,
                "reasoning_effort": analysis.reasoning_effort,
                "skill_hash": analysis.skill_hash,
                "config_hash": analysis.config_hash,
            }
            if analysis
            else None
        )
    return data


async def news_page(
    session,
    page,
    page_size,
    *,
    q=None,
    source=None,
    date_from=None,
    date_to=None,
    category=None,
    analysis_status=None,
):
    query, state = news_query()
    if q:
        query = query.where(NewsArticle.title.icontains(q, autoescape=True))
    if source:
        query = query.where(NewsArticle.source == source)
    if date_from:
        query = query.where(NewsArticle.published_at >= day_window(date_from)[0])
    if date_to:
        query = query.where(NewsArticle.published_at < day_window(date_to)[1])
    if category:
        value = NewsAnalysis.result["category"].astext
        query = query.where(value.is_(None) if category == "unclassified" else value == category)
    if analysis_status:
        query = query.where(state == analysis_status)
    if date_from and date_to and date_from > date_to:
        raise ApiError(422, "起始日期不能晚于结束日期")
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    rows = (
        await session.execute(
            query.order_by(NewsArticle.published_at.desc(), NewsArticle.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return {
        "items": [news_dto(*row) for row in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


async def coverage_dto(session, day):
    coverage, snapshot, _ = await report_inputs(session, day)
    due = utcnow() >= report_due_at(day)
    blockers = []
    if not due:
        blockers.append("未到次日 08:00 生成时间")
    if not coverage.enabled_sources:
        blockers.append("没有启用的来源")
    if not snapshot:
        blockers.append("没有可汇总的分析")
    config = await session.get(AppSetting, "ai:daily")
    enabled = bool(config and config.value.get("enabled") and config.value.get("verified_at"))
    if not enabled:
        blockers.append("请先测试并启用日报 AI 配置")
    return {
        **coverage.model_dump(mode="json"),
        "complete": coverage.complete,
        "selected": len(snapshot),
        "analyses": len(snapshot) + (coverage.filtered or 0),
        "articles": len(snapshot) + (coverage.filtered or 0) + coverage.missing_analyses,
        "due": due,
        "blockers": blockers,
        "can_generate": due and coverage.publishable and bool(snapshot) and enabled,
    }


async def reports_page(session, page, page_size, date_from=None, date_to=None):
    yesterday = utcnow().astimezone(SHANGHAI).date() - timedelta(days=1)
    end = date_to or yesterday
    start = date_from or end - timedelta(days=29)
    span = (end - start).days + 1
    if not 1 <= span <= 366:
        raise ApiError(422, "日报日期范围必须为 1–366 天")
    days = [
        end - timedelta(days=i) for i in range((page - 1) * page_size, min(page * page_size, span))
    ]
    items = []
    for day in days:
        coverage = await coverage_dto(session, day)
        report = await session.scalar(
            select(DailyReport).where(
                DailyReport.report_date == day,
                DailyReport.is_current.is_(True),
                DailyReport.status == "published",
            )
        )
        job = await session.scalar(
            select(Job)
            .where(Job.kind == "build_daily_report", Job.payload["report_date"].astext == str(day))
            .order_by(Job.enqueued_at.desc(), Job.id.desc())
            .limit(1)
        )
        state = "ready"
        if report:
            state = "published"
        elif job and job.status in ("queued", "running", "failed", "cancelled"):
            state = job.status
        elif not coverage["due"]:
            state = "not_due"
        elif not coverage["enabled_sources"]:
            state = "incomplete"
        elif not coverage["selected"]:
            state = "empty"
        elif coverage["blockers"]:
            state = "disabled"
        if report:
            # 已发布记录展示发布时的来源覆盖，不把当前开关改写成历史事实。
            selected = len(report.input_snapshot)
            filtered = report.coverage.get("filtered")
            analysed = selected + filtered if filtered is not None else None
            saved = Coverage.model_validate(report.coverage)
            coverage = {
                **coverage,
                **report.coverage,
                "complete": saved.complete,
                "selected": selected,
                "filtered": filtered,
                "analyses": analysed,
                "articles": analysed + saved.missing_analyses if analysed is not None else None,
                "blockers": [],
                "can_generate": False,
            }
        can_generate = (
            coverage["can_generate"] and not (job and job.status in STATUSES[:3]) and not report
        )
        items.append(
            {
                "report_date": day,
                "state": state,
                "coverage": coverage,
                "blockers": coverage["blockers"],
                "can_generate": bool(can_generate),
                "latest_job": job_dto(job) if job else None,
                "published_report": {
                    "id": str(report.id),
                    "revision": report.revision,
                    "published_at": report.published_at,
                    "title": report.result["title"],
                }
                if report
                else None,
            }
        )
    return {"items": items, "total": span, "page": page, "page_size": page_size}
