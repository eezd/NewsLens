from datetime import date

import pytest
from sqlalchemy import select

from app.ai.service import report_inputs
from app.core.time import day_window
from app.db.models import NewsAnalysis, NewsArticle, SourceState
from app.services.admin_queries import news_query
from app.services.news_scope import news_scope_clause
from app.services.public import current_analyses

pytestmark = pytest.mark.integration


async def test_paid_history_is_excluded_from_reports_analysis_lists_and_detail_retries(
    integration_resources,
):
    resources = integration_resources
    day = date(2026, 11, 8)
    start, end = day_window(day)
    async with resources.sessions.begin() as session:
        for state in (await session.scalars(select(SourceState))).all():
            state.enabled = state.source == "jin10"
            if state.enabled:
                state.backfill_checkpoint = {
                    "coverage_ranges": [[start.isoformat(), end.isoformat()]]
                }
        articles = []
        for item, status, raw in (
            ("free", "ready", {}),
            ("empty", "pending", {"error": "EMPTY_DETAIL"}),
            ("restricted", "restricted", {"error": "ACCESS_RESTRICTED"}),
            ("old-vip", "restricted", {"products": ["vip", "super_vip"]}),
            ("old-plus", "ready", {"products": ["plus"]}),
            ("new-paid", "ready", {"products_required": True}),
        ):
            article = NewsArticle(
                source="jin10",
                source_item_id=item,
                canonical_url=f"https://xnews.jin10.com/details/{item}",
                title="Fixture",
                published_at=start,
                content_status=status,
                body_text="正文" if status == "ready" else None,
                raw_payload=raw,
                content_hash="a" * 64,
            )
            session.add(article)
            articles.append(article)
        await session.flush()
        for article in articles:
            if article.content_status == "ready":
                session.add(
                    NewsAnalysis(
                        news_id=article.id,
                        news_revision=article.revision,
                        skill_hash="s" * 64,
                        config_hash="c" * 64,
                        model_id="fixture",
                        reasoning_effort="off",
                        status="published",
                        is_current=True,
                        result={
                            "title": "Fixture",
                            "summary": "摘要",
                            "key_points": ["要点"],
                            "impact": [],
                            "uncertainties": [],
                            "tags": [],
                            "importance": 5,
                            "category": "markets",
                        },
                    )
                )
    async with resources.sessions() as session:
        coverage, snapshot, inputs = await report_inputs(session, day)
        assert coverage.pending_details == 1
        assert coverage.restricted_articles == 1
        assert coverage.missing_analyses == 2
        assert coverage.publishable and not coverage.complete
        assert len(snapshot) == len(inputs) == 1
        assert snapshot[0]["news_id"] == str(articles[0].id)
        for limit in (None, 100):
            pairs = await current_analyses(session, start, end, limit=limit)
            assert [article.source_item_id for _, article in pairs] == ["free"]
        query, _ = news_query()
        rows = (await session.execute(query)).all()
        assert {row[0].source_item_id for row in rows} == {"free"}
        retry_rows = (
            await session.scalars(
                select(NewsArticle).where(
                    news_scope_clause(), NewsArticle.content_status.in_(["pending", "restricted"])
                )
            )
        ).all()
        assert {row.source_item_id for row in retry_rows} == {"empty", "restricted"}
