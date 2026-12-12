"""管理员确认废稿；保留原文审计数据，不将临时 HTTP 故障当作废稿。"""

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update

from app.ai.service import lock_day
from app.api.errors import ApiError
from app.core.time import SHANGHAI, utcnow
from app.db.models import DailyReport, NewsAnalysis, NewsArticle, SourceState


class DiscardNews(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reason: str = Field(min_length=1, max_length=500)


async def discard_news(session, news_id, reason):
    # 与采集相同的 Source→Article 顺序，防止已读取的列表在确认废稿后重新激活。
    source = await session.scalar(select(NewsArticle.source).where(NewsArticle.id == news_id))
    if source is None:
        raise ApiError(404, "新闻不存在")
    await session.get(SourceState, source, with_for_update=True)
    article = await session.get(NewsArticle, news_id, with_for_update=True)
    if article is None:
        raise ApiError(404, "新闻不存在")
    if article.content_status == "discarded":
        return
    article.content_status = "discarded"
    article.revision += 1
    article.raw_payload = {
        **article.raw_payload,
        "discard_reason": reason,
        "discarded_at": utcnow().isoformat(),
        "error": "ADMIN_DISCARDED",
    }
    await session.execute(
        update(NewsAnalysis)
        .where(NewsAnalysis.news_id == news_id, NewsAnalysis.is_current.is_(True))
        .values(is_current=False)
    )
    day = article.published_at.astimezone(SHANGHAI).date()
    await lock_day(session, day)
    await session.execute(
        update(DailyReport)
        .where(DailyReport.report_date == day, DailyReport.is_current.is_(True))
        .values(is_current=False)
    )
