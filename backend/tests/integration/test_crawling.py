import asyncio
from datetime import timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy import func, select, update

from app.core.time import SHANGHAI, utcnow
from app.crawling.adapters import Article, Listing
from app.crawling.browser import BrowserRuntime
from app.crawling.service import ADAPTERS, enqueue_source, make_queue
from app.crawling.store import CrawlStore
from app.crawling.transport import CrawlError
from app.db.models import DailyReport, Job, NewsAnalysis, NewsArticle, SourceState
from app.worker import execute

pytestmark = pytest.mark.integration


async def test_source_exclusion_and_other_source_not_starved(integration_resources):
    resources = integration_resources
    queue = make_queue(resources)
    ids = await asyncio.gather(*[enqueue_source(resources, "cls", "incremental") for _ in range(4)])
    assert len(set(ids)) == 1
    first = await queue.claim("first")
    await queue.enqueue("crawl_details", {"source": "cls"}, "same-source-second-job")
    other_id = await enqueue_source(resources, "wallstreetcn", "incremental")
    second, third = await asyncio.gather(queue.claim("second"), queue.claim("third"))
    assert [lease.id for lease in (second, third) if lease] == [other_id]
    assert first.payload["source"] == "cls"
    await queue.cancel(first.id)
    assert (await queue.claim("after-cancel")).payload["source"] == "cls"


async def test_store_idempotence_revision_fencing_and_checkpoint(integration_resources):
    resources = integration_resources
    queue = make_queue(resources)
    await enqueue_source(resources, "cls", "incremental")
    lease = await queue.claim("store-test")
    store = CrawlStore(resources, queue, lease, "cls")
    start = (await store.state()).backfill_start_at
    item = Article(
        "1", "https://www.cls.cn/detail/1", "Title", utcnow(), body="Full", status="ready"
    )
    await store.save([item], {"cursor": 2}, start)
    await store.save([item], {"cursor": 2}, start)
    async with resources.sessions.begin() as session:
        row = (await session.scalars(select(NewsArticle))).one()
        assert row.revision == 1
        analysis = NewsAnalysis(
            news_id=row.id,
            news_revision=1,
            skill_hash="a" * 64,
            config_hash="b" * 64,
            model_id="test-only",
            reasoning_effort="off",
            result={},
            status="published",
            is_current=True,
        )
        session.add(analysis)
    old_day = item.published_at.astimezone(SHANGHAI).date()
    new_day = old_day + timedelta(days=1)
    async with resources.sessions.begin() as session:
        for report_day in (old_day, new_day):
            session.add(
                DailyReport(
                    report_date=report_day,
                    revision=1,
                    input_snapshot=[{"news_id": str(row.id)}],
                    input_hash="c" * 64,
                    skill_hash="s" * 64,
                    config_hash="c" * 64,
                    model_id="test-only",
                    result={},
                    coverage={},
                    usage={},
                    status="published",
                    is_current=True,
                    published_at=utcnow(),
                )
            )
    item.body = "Changed full text"
    item.published_at += timedelta(days=1)
    await store.save([item], {"cursor": 3}, start)
    async with resources.sessions() as session:
        assert (await session.get(NewsArticle, row.id)).revision == 2
        assert not (await session.get(NewsAnalysis, analysis.id)).is_current
        reports = (
            await session.scalars(
                select(DailyReport).where(DailyReport.report_date.in_((old_day, new_day)))
            )
        ).all()
        assert reports and all(not report.is_current for report in reports)
    await queue.cancel(lease.id)
    item.body = "Stale write"
    with pytest.raises(CrawlError, match="LEASE_LOST"):
        await store.save([item], {"cursor": 999}, start)
    async with resources.sessions() as session:
        assert (await session.get(SourceState, "cls")).incremental_checkpoint["cursor"] == 3
        assert (await session.get(NewsArticle, row.id)).body_text == "Changed full text"


async def test_atomic_continuation_and_history_boundary(integration_resources, monkeypatch):
    resources = integration_resources
    async with resources.sessions() as session:
        start = (await session.get(SourceState, "cls")).backfill_start_at

    class Adapter:
        async def listing(self, http, browser, cursor=None):
            page = int(cursor or 1)
            published = (
                start + timedelta(days=4 - page) if page < 4 else start - timedelta(seconds=1)
            )
            return Listing(
                [Article(str(page), f"https://www.cls.cn/detail/{page}", "Title", published)],
                page + 1,
            )

        async def detail(self, http, browser, item):
            item.status, item.body = "ready", "Full body"
            return item

    monkeypatch.setitem(ADAPTERS, "cls", Adapter())
    queue = make_queue(resources)
    original_exit = BrowserRuntime.__aexit__

    async def checked_exit(browser, *args):
        # 关闭浏览器/Profile 前不能让另一个 worker 领取原子后继任务。
        assert await queue.claim("while-profile-is-closing") is None
        async with resources.sessions() as session:
            assert (await session.get(Job, browser.lease.id)).status == "running"
        return await original_exit(browser, *args)

    monkeypatch.setattr(BrowserRuntime, "__aexit__", checked_exit)
    job_id = await enqueue_source(resources, "cls", "backfill")
    lease = await queue.claim("history-a")
    await execute(queue, lease)
    async with resources.sessions() as session:
        assert (await session.get(Job, job_id)).status == "succeeded"
        assert (
            await session.scalar(
                select(func.count()).select_from(Job).where(Job.status == "queued")
            )
            == 1
        )
        assert (await session.get(SourceState, "cls")).backfill_checkpoint["cursor"] == 4
    next_lease = await queue.claim("history-b")
    await execute(queue, next_lease)
    async with resources.sessions() as session:
        state = await session.get(SourceState, "cls")
        assert state.backfill_checkpoint["complete"] is True
        assert await session.scalar(select(func.count()).select_from(NewsArticle)) == 3
        assert (
            await session.scalar(
                select(func.count()).select_from(Job).where(Job.status == "queued")
            )
            == 0
        )


async def test_changed_backfill_blocks_old_commit(integration_resources):
    resources = integration_resources
    queue = make_queue(resources)
    await enqueue_source(resources, "cls", "backfill")
    lease = await queue.claim("settings-old")
    store = CrawlStore(resources, queue, lease, "cls")
    original = (await store.state()).backfill_start_at
    async with resources.sessions.begin() as session:
        await session.execute(
            update(SourceState)
            .where(SourceState.source == "cls")
            .values(backfill_start_at=original - timedelta(days=1))
        )
    with pytest.raises(CrawlError, match="SETTINGS_CHANGED"):
        await store.save([], {"complete": True}, original)


async def test_expired_human_wait_does_not_block_anonymous_collection(
    integration_resources, monkeypatch
):
    resource = integration_resources
    queue = make_queue(resource)
    job_id = await queue.enqueue("browser_login", {}, "human-expiry")
    lease = await queue.claim("disconnected-human")
    await queue.progress(lease, {}, waiting_human=True)
    queued_id = await enqueue_source(resource, "jin10", "incremental")
    async with resource.sessions.begin() as session:
        await session.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(lease_expires_at=utcnow() - timedelta(seconds=1))
        )
    assert await queue.claim("must-reap-human-first") is None
    async with resource.sessions() as session:
        assert (await session.get(Job, queued_id)).status == "queued"
        assert (await session.get(SourceState, "jin10")).login_state == "manual_recovery_required"
    from app.crawling.jin10 import Jin10ApiClient

    async def listing(self, page):
        return {
            "list": [
                {
                    "id": 1,
                    "type": "news",
                    "title": "Title",
                    "display_datetime": "2026-11-01 00:00:00",
                }
            ],
            "top_articles": [],
            "page": 1,
            "page_size": 20,
            "total": 1,
        }

    async def detail(self, item_id):
        from app.crawling.jin10_auth import Credential

        return {
            "id": 1,
            "type": "news",
            "title": "Title",
            "display_datetime": "2026-11-01 00:00:00",
            "content": "Full",
            "more": False,
            "access": {"has_products": False, "products": []},
        }, Credential()

    monkeypatch.setattr(Jin10ApiClient, "listing", listing)
    monkeypatch.setattr(Jin10ApiClient, "detail", detail)
    no_browser = Mock(side_effect=AssertionError("过期人工任务不能重新启动浏览器"))
    monkeypatch.setattr("app.crawling.service.BrowserRuntime", no_browser)
    pending = await queue.claim("http-without-browser", lane="general")
    await execute(queue, pending)
    async with resource.sessions() as session:
        job = await session.get(Job, queued_id)
        assert job.status == "succeeded"
    no_browser.assert_not_called()
    assert await enqueue_source(resource, "jin10", "incremental") != queued_id
