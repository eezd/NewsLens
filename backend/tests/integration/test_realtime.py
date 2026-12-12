import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import func, select

import app.crawling.realtime as realtime_module
from app.core.time import utcnow
from app.crawling.adapters import Article
from app.crawling.realtime import RealtimeScheduler
from app.crawling.service import enqueue_source, make_queue
from app.crawling.store import CrawlStore
from app.crawling.transport import CrawlError
from app.db.models import Job, NewsAnalysis, NewsArticle, SourceState
from app.services.discard import discard_news
from app.services.news_scope import news_scope_clause
from app.services.source_settings import SourceSettings, update_source

pytestmark = pytest.mark.integration


async def test_parallel_schedulers_deduplicate_and_respect_disabled_recent_sources(
    integration_resources, monkeypatch
):
    now = utcnow()
    monkeypatch.setattr(realtime_module, "utcnow", lambda: now)
    resources = integration_resources
    queue = make_queue(resources)
    async with resources.sessions.begin() as session:
        (await session.get(SourceState, "jin10")).enabled = False
    scheduler = RealtimeScheduler(resources, queue)
    await asyncio.gather(*(scheduler.tick() for _ in range(4)))
    async with resources.sessions.begin() as session:
        rows = (await session.scalars(select(Job))).all()
        assert len(rows) == 2
        assert {j.payload["source"] for j in rows} == {"cls", "wallstreetcn"}
        assert all(j.kind == "crawl_incremental" and j.priority == 10 for j in rows)
        for row in rows:
            row.status = "failed"
    await scheduler.tick()
    async with resources.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(Job)) == 2
    monkeypatch.setattr(realtime_module, "utcnow", lambda: now + timedelta(seconds=61))
    await scheduler.tick()
    async with resources.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(Job)) == 4


async def test_confirmed_discard_survives_inflight_crawl_and_blocks_business_scope(
    integration_resources,
):
    resources = integration_resources
    queue = make_queue(resources)
    await enqueue_source(resources, "cls", "incremental")
    lease = await queue.claim("discard-crawl")
    store = CrawlStore(resources, queue, lease, "cls")
    start = (await store.state()).backfill_start_at
    item = Article(
        "discard-1",
        "https://www.cls.cn/detail/1",
        "标题",
        utcnow(),
        body="需保留的原文",
        status="ready",
    )
    await store.save([item], None, start)
    async with resources.sessions.begin() as session:
        row = (await session.scalars(select(NewsArticle))).one()
        analysis = NewsAnalysis(
            news_id=row.id,
            news_revision=1,
            skill_hash="a" * 64,
            config_hash="b" * 64,
            model_id="test",
            reasoning_effort="off",
            result={},
            status="published",
            is_current=True,
        )
        session.add(analysis)
    async with resources.sessions.begin() as session:
        await discard_news(session, row.id, "管理员已核实下架")
    # 一个早已取到正文的在途任务不能撤销管理员确认。
    item.body = "在途的新正文"
    await store.save([item], None, start)
    async with resources.sessions() as session:
        current = await session.get(NewsArticle, row.id)
        assert current.content_status == "discarded" and current.revision == 2
        assert current.body_text == "需保留的原文"
        assert current.raw_payload["discard_reason"] == "管理员已核实下架"
        assert not (await session.get(NewsAnalysis, analysis.id)).is_current
        assert (
            await session.scalar(
                select(func.count()).select_from(NewsArticle).where(news_scope_clause())
            )
            == 0
        )
    assert await store.discarded_ids([item]) == {"discard-1"}
    async with resources.sessions.begin() as session:
        state = await session.get(SourceState, "cls", with_for_update=True)
        await update_source(session, state, SourceSettings(enabled=False))
    with pytest.raises(CrawlError, match="SOURCE_DISABLED"):
        await store.save([item], None, start)
