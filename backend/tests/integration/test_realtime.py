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


async def test_empty_details_are_age_limited_and_stop_after_three_attempts(integration_resources):
    resources = integration_resources
    queue = make_queue(resources)
    scheduler = RealtimeScheduler(resources, queue)
    now = utcnow()
    async with resources.sessions.begin() as session:
        state = await session.get(SourceState, "cls")
        state.backfill_start_at = now - timedelta(days=1)
        row = NewsArticle(
            source="cls",
            source_item_id="empty",
            canonical_url="https://www.cls.cn/detail/1",
            title="标题",
            published_at=now,
            fetched_at=now,
            content_status="pending",
            raw_payload={"error": "EMPTY_DETAIL"},
        )
        session.add(row)
        await session.flush()
        await scheduler.schedule_empty_details(session, state, now)
        assert not await session.scalar(select(Job.id))
    for i in range(1, 5):
        async with resources.sessions.begin() as session:
            article = await session.get(NewsArticle, row.id)
            article.fetched_at = now - timedelta(minutes=16)
            await session.flush()
            await scheduler.schedule_empty_details(session, state, now + timedelta(minutes=16 * i))
        lease = await queue.claim("detail", lane="general")
        if i == 4:
            assert lease is None
            break
        assert lease.kind == "crawl_details" and lease.payload["empty_only"]
        store = CrawlStore(resources, queue, lease, "cls")
        item = Article("empty", row.canonical_url, "标题", now, error="EMPTY_DETAIL")
        await store.save([item], None, state.backfill_start_at)
        assert await queue.finish(lease, result={"retried": 1})
        async with resources.sessions() as session:
            assert (await session.get(NewsArticle, row.id)).raw_payload["empty_retries"] == i


async def test_empty_retry_network_error_does_not_increment_store_counter(integration_resources):
    resources = integration_resources
    queue = make_queue(resources)
    job_id = await queue.enqueue(
        "crawl_details", {"source": "cls", "empty_only": True}, "network-empty"
    )
    lease = await queue.claim("network-detail", lane="general")
    assert lease and lease.id == job_id
    store = CrawlStore(resources, queue, lease, "cls")
    start = (await store.state()).backfill_start_at
    async with resources.sessions.begin() as session:
        row = NewsArticle(
            source="cls",
            source_item_id="network-empty",
            canonical_url="https://www.cls.cn/detail/1",
            title="标题",
            published_at=utcnow(),
            fetched_at=utcnow(),
            content_status="pending",
            raw_payload={"error": "EMPTY_DETAIL"},
        )
        session.add(row)
    item = Article(
        "network-empty",
        "https://www.cls.cn/detail/1",
        "标题",
        row.published_at,
        error="EMPTY_DETAIL",
        count_empty_retry=False,
    )
    await store.save([item], None, start)
    async with resources.sessions() as session:
        saved = await session.get(NewsArticle, row.id)
        assert "empty_retries" not in saved.raw_payload
    await queue.cancel(lease.id)


@pytest.mark.parametrize("wait,expected", [(5, "crawl_incremental"), (61, "build_daily_report")])
async def test_waiting_daily_competes_with_new_realtime_cycles(
    integration_resources, wait, expected
):
    queue = make_queue(integration_resources)
    job_id = await queue.enqueue(
        "build_daily_report", {"report_date": "2026-12-18", "historical": True}, "daily"
    )
    await queue.enqueue("crawl_incremental", {"source": "cls"}, "incremental")
    async with integration_resources.sessions.begin() as session:
        task = await session.get(Job, job_id)
        task.available_at = task.enqueued_at = utcnow() - timedelta(seconds=wait)
    lease = await queue.claim("worker", lane="general")
    assert lease.kind == expected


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
