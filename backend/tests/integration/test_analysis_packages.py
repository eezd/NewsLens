"""仅使用显式专库/Redis的公开质量门与事件集合回归。"""

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.ai.service import report_inputs
from app.core.time import SHANGHAI, day_window, utcnow
from app.db.models import NewsAnalysis, NewsArticle, SourceState
from tests.integration.test_admin_features import headers
from tests.test_analysis_packages import result

pytestmark = pytest.mark.integration


async def test_low_weight_hidden_everywhere_and_event_packages_remain_traceable(
    integration_client, integration_resources
):
    client = integration_client
    day = utcnow().astimezone(SHANGHAI).date() - timedelta(days=1)
    start, end = day_window(day)
    ids = []
    async with integration_resources.sessions.begin() as session:
        for state in (await session.scalars(select(SourceState))).all():
            state.enabled = True
            state.backfill_start_at = start
            state.incremental_checkpoint = {
                "coverage_ranges": [[start.isoformat(), end.isoformat()]]
            }
        for source, score in (("cls", 4), ("cls", 8), ("jin10", 9)):
            article = NewsArticle(
                source=source,
                source_item_id=uuid4().hex,
                title="财经原文",
                canonical_url="https://www.cls.cn/detail/1",
                body_text="正文",
                content_status="ready",
                published_at=start,
                revision=1,
            )
            session.add(article)
            await session.flush()
            analysis = NewsAnalysis(
                news_id=article.id,
                news_revision=1,
                model_id="test",
                reasoning_effort="off",
                skill_hash="a" * 64,
                config_hash="b" * 64,
                status="published",
                is_current=True,
                result=result(importance=score),
            )
            session.add(analysis)
            await session.flush()
            ids.append((article.id, analysis.id))
    public = (await client.get(f"/api/v1/public/analyses?date={day}")).json()["data"]
    assert public["total"] == 1
    assert {p["id"] for p in public["items"][0]["packages"]} == {str(a) for _, a in ids[1:]}
    assert (await client.get(f"/api/v1/public/analyses/{ids[0][1]}")).status_code == 404
    for _, analysis_id in ids[1:]:
        response = await client.get(f"/api/v1/public/analyses/{analysis_id}")
        assert response.status_code == 200 and len(response.json()["data"]["packages"]) == 2
    calendar = (await client.get(f"/api/v1/public/calendar?month={day:%Y-%m}")).json()["data"]
    assert next(d for d in calendar["days"] if d["date"] == str(day))["analysis_count"] == 1
    rss = await client.get("/api/v1/rss/analyses.xml")
    assert rss.status_code == 200 and str(ids[0][1]) not in rss.text
    auth = await headers(client)
    admin = (
        await client.get("/api/v1/admin/news?analysis_status=low_weight", headers=auth)
    ).json()["data"]
    assert admin["total"] == 1 and admin["items"][0]["id"] == str(ids[0][0])
    async with integration_resources.sessions() as session:
        coverage, snapshot, inputs = await report_inputs(session, day)
        assert coverage.complete and coverage.missing_analyses == 0
        assert len(snapshot) == len(inputs) == 2
        assert {row["analysis_id"] for row in snapshot} == {str(a) for _, a in ids[1:]}
