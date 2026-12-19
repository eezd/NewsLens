import calendar
from datetime import date
from uuid import UUID

from pydantic import HttpUrl, TypeAdapter
from sqlalchemy import select

from app.ai.packages import event_key, unique_text, visible_analysis_clause
from app.ai.skills import DailyReportResult, ReadableNewsAnalysisResult
from app.api.errors import ApiError
from app.core.time import SHANGHAI, day_window
from app.db.models import DailyReport, NewsAnalysis, NewsArticle
from app.services.news_scope import news_scope_clause
from app.services.reports import Coverage


async def current_analyses(
    session,
    start=None,
    end=None,
    analysis_id: UUID | None = None,
    *,
    limit: int | None = None,
    include_low_weight: bool = False,
):
    if limit is not None:
        # 应用查询联结，不创建数据库视图、外键或 ORM relationship。
        statement = (
            select(NewsAnalysis, NewsArticle)
            .join(NewsArticle, NewsAnalysis.news_id == NewsArticle.id)
            .where(
                NewsAnalysis.status == "published",
                NewsAnalysis.is_current.is_(True),
                NewsAnalysis.news_revision == NewsArticle.revision,
                NewsArticle.content_status == "ready",
                news_scope_clause(),
            )
            .order_by(NewsArticle.published_at.desc(), NewsAnalysis.id.desc())
            .limit(limit)
        )
        if not include_low_weight:
            statement = statement.where(visible_analysis_clause())
        if analysis_id is not None:
            statement = statement.where(NewsAnalysis.id == analysis_id)
        if start is not None:
            statement = statement.where(
                NewsArticle.published_at >= start, NewsArticle.published_at < end
            )
        return list((await session.execute(statement)).all())
    statement = select(NewsAnalysis).where(
        NewsAnalysis.status == "published", NewsAnalysis.is_current.is_(True)
    )
    if not include_low_weight:
        statement = statement.where(visible_analysis_clause())
    if analysis_id:
        statement = statement.where(NewsAnalysis.id == analysis_id)
    if start is not None:
        articles = (
            await session.scalars(
                select(NewsArticle).where(
                    NewsArticle.published_at >= start,
                    NewsArticle.published_at < end,
                    NewsArticle.content_status == "ready",
                    news_scope_clause(),
                )
            )
        ).all()
        by_id = {article.id: article for article in articles}
        if not by_id:
            return []
        statement = statement.where(NewsAnalysis.news_id.in_(by_id))
        analyses = (await session.scalars(statement)).all()
    else:
        analyses = (await session.scalars(statement)).all()
        ids = {analysis.news_id for analysis in analyses}
        articles = (
            (
                await session.scalars(
                    select(NewsArticle).where(NewsArticle.id.in_(ids), news_scope_clause())
                )
            ).all()
            if ids
            else []
        )
        by_id = {article.id: article for article in articles}
    pairs = [
        (analysis, by_id[analysis.news_id])
        for analysis in analyses
        if analysis.news_id in by_id
        and analysis.news_revision == by_id[analysis.news_id].revision
        and by_id[analysis.news_id].content_status == "ready"
    ]
    return sorted(pairs, key=lambda pair: (pair[1].published_at, pair[0].id), reverse=True)


def safe_source_url(value: str) -> str:
    # 采集结果属于外部输入，链接不能执行脚本或带出凭据。
    source_url = TypeAdapter(HttpUrl).validate_python(value)
    if source_url.username or source_url.password:
        raise ValueError("原文链接不得包含凭据")
    return str(source_url)


def analysis_dto(analysis: NewsAnalysis, article: NewsArticle) -> dict:
    return {
        "id": str(analysis.id),
        "source": article.source,
        "source_url": safe_source_url(article.canonical_url),
        "published_at": article.published_at,
        "generated_at": analysis.generated_at,
        "result": ReadableNewsAnalysisResult.model_validate(analysis.result).model_dump(
            mode="json"
        ),
    }


def analysis_groups(pairs):
    groups = {}
    for analysis, article in pairs:
        key = (
            article.published_at.astimezone(SHANGHAI).date(),
            *event_key(analysis.result, analysis.id),
        )
        groups.setdefault(key, []).append((analysis, article))
    return list(groups.values())


def event_dto(group):
    primary = max(
        group,
        key=lambda pair: (
            pair[0].result.get("importance") or 5,
            pair[1].published_at,
            str(pair[0].id),
        ),
    )
    dto = analysis_dto(*primary)
    if len(group) == 1:
        return dto
    result = dict(dto["result"])
    result["summary"] = "\n".join(unique_text(a.result["summary"] for a, _ in group))
    for field in ("key_points", "impact", "uncertainties", "tags", "keywords"):
        result[field] = unique_text(v for a, _ in group for v in a.result.get(field, []))
    dto["result"] = result
    dto["packages"] = [analysis_dto(a, n) for a, n in group]
    return dto


def visible_report(report: DailyReport) -> bool:
    return (
        report.status == "published"
        and report.is_current
        and report.published_at is not None
        and bool(report.input_snapshot)
        and Coverage.model_validate(report.coverage).publishable
    )


async def calendar_data(session, month: str) -> dict:
    year, number = map(int, month.split("-"))
    start_day = date(year, number, 1)
    length = calendar.monthrange(year, number)[1]
    start, _ = day_window(start_day)
    _, end = day_window(date(year, number, length))
    pairs = await current_analyses(session, start, end)
    counts: dict[date, int] = {}
    for group in analysis_groups(pairs):
        day = group[0][1].published_at.astimezone(SHANGHAI).date()
        counts[day] = counts.get(day, 0) + 1
    reports = (
        await session.scalars(
            select(DailyReport).where(
                DailyReport.report_date >= start_day,
                DailyReport.report_date <= date(year, number, length),
                DailyReport.status == "published",
                DailyReport.is_current.is_(True),
            )
        )
    ).all()
    published = {report.report_date for report in reports if visible_report(report)}
    return {
        "timezone": "Asia/Shanghai",
        "month": month,
        "days": [
            {
                "date": day.isoformat(),
                "analysis_count": counts.get(day, 0),
                "report_status": "published" if day in published else "waiting",
            }
            for day in (date(year, number, index) for index in range(1, length + 1))
        ],
    }


async def report_data(session, day: date) -> dict:
    report = (
        await session.scalars(
            select(DailyReport).where(
                DailyReport.report_date == day,
                DailyReport.status == "published",
                DailyReport.is_current.is_(True),
            )
        )
    ).one_or_none()
    if report is None or not visible_report(report):
        raise ApiError(404, "该日期暂无已发布日报")
    return report_dto(report)


def report_dto(report: DailyReport) -> dict:
    result = DailyReportResult.model_validate(report.result)
    result.validate_references(
        {
            UUID(value["analysis_id"] if isinstance(value, dict) else value)
            for value in report.input_snapshot
        }
    )
    return {
        "id": str(report.id),
        "report_date": report.report_date,
        "revision": report.revision,
        "published_at": report.published_at,
        "result": result.model_dump(mode="json"),
    }
