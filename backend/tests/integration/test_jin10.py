"""仅使用显式专用测试连接，随机 schema 中验证双通道及凭据事务。"""

import asyncio
from datetime import timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy import select, update

from app.core.time import utcnow
from app.crawling.jin10 import ADAPTER_VERSION, Jin10ApiClient
from app.crawling.jin10_auth import AUTH_KEY, Credential, Jin10CredentialStore
from app.crawling.service import enqueue_source, make_queue
from app.crawling.store import CrawlStore
from app.crawling.transport import CrawlError
from app.db.models import AppSetting, Job, NewsArticle, SourceState
from app.worker import execute

pytestmark = pytest.mark.integration


async def test_jin10_claim_lanes_only_release_login_vs_http(integration_resources):
    resources = integration_resources
    queue = make_queue(resources)
    login_id = await queue.enqueue("browser_login", {"source": "jin10"}, "login-a")
    await queue.enqueue("browser_login", {"source": "jin10"}, "login-b")
    crawl_id = await enqueue_source(resources, "jin10", "incremental")
    await enqueue_source(resources, "jin10", "details")
    login = await queue.claim("login-owner", lane="login")
    assert login.id == login_id
    await queue.progress(login, {}, waiting_human=True)
    crawl, blocked_login = await asyncio.gather(
        queue.claim("general-owner", lane="general"), queue.claim("second-login", lane="login")
    )
    assert crawl.id == crawl_id and blocked_login is None
    assert await queue.claim("second-crawl", lane="general") is None
    assert await queue.heartbeat(login) and await queue.heartbeat(crawl)
    await queue.cancel(login.id)
    next_login = await queue.claim("new-login-owner", lane="login")
    assert next_login.kind == "browser_login"
    assert not await queue.heartbeat(login)
    assert await queue.claim("third-crawl", lane="general") is None


async def test_saved_token_generation_fencing_and_expired_wait_preserves_token(
    integration_resources,
):
    resources = integration_resources
    queue = make_queue(resources)
    login_id = await queue.enqueue("browser_login", {"source": "jin10"}, "save-login")
    login = await queue.claim("login", lane="login")
    store = CrawlStore(resources, queue, login, "jin10")
    state = await store.state()
    auth = Jin10CredentialStore(resources)
    async with resources.sessions.begin() as session:
        await store.locked(session, state.backfill_start_at)
        await auth.save("fixture-old", session)
    old = await auth.credential()
    await enqueue_source(resources, "jin10", "incremental")
    crawl = await queue.claim("crawl", lane="general")
    crawl_store = CrawlStore(resources, queue, crawl, "jin10")
    async with resources.sessions.begin() as session:
        await store.locked(session, state.backfill_start_at)
        await auth.save("fixture-new", session)
    current = await auth.credential()
    await auth.expire(old.generation, crawl_store, state.backfill_start_at)
    assert (await auth.credential()).generation == current.generation
    await queue.cancel(crawl.id)
    with pytest.raises(CrawlError, match="LEASE_LOST"):
        await auth.expire(current.generation, crawl_store, state.backfill_start_at)
    await queue.progress(login, {}, waiting_human=True)
    async with resources.sessions.begin() as session:
        await session.execute(
            update(Job)
            .where(Job.id == login_id)
            .values(lease_expires_at=utcnow() - timedelta(seconds=1))
        )
    assert await queue.claim("reaper", lane="login") is None
    assert (await auth.public())["status"] == "available"
    async with resources.sessions() as session:
        assert (await session.get(Job, login_id)).status == "failed"
        value = (await session.get(AppSetting, AUTH_KEY)).value
        assert "fixture-new" not in str(value) and "fixture-old" not in str(value)


async def test_restricted_detail_only_new_generation_and_twenty_limit(
    integration_resources, monkeypatch
):
    resources = integration_resources
    async with resources.sessions.begin() as session:
        state = await session.get(SourceState, "jin10")
        start = state.backfill_start_at
        for n in range(22):
            session.add(
                NewsArticle(
                    source="jin10",
                    source_item_id=str(n + 1),
                    canonical_url=f"https://xnews.jin10.com/details/{n + 1}",
                    title="Fixture",
                    published_at=start,
                    body_text="",
                    content_hash="a" * 64,
                    content_status="restricted",
                    raw_payload={"auth_generation": "anonymous"},
                )
            )
    queue = make_queue(resources)
    job_id = await enqueue_source(resources, "jin10", "details")
    lease = await queue.claim("no-token", lane="general")
    await execute(queue, lease)
    async with resources.sessions() as session:
        assert (await session.get(Job, job_id)).result["retried"] == 0
    auth = Jin10CredentialStore(resources)
    async with resources.sessions.begin() as session:
        await auth.save("fixture-token", session)
    credential = await auth.credential()
    attempts = []

    async def detail(self, item_id):
        attempts.append(item_id)
        return {
            "id": int(item_id),
            "type": "news",
            "title": "Fixture",
            "display_datetime": start.isoformat(),
            "content": "",
            "more": True,
            "access": {"has_products": True, "products": ["vip"]},
        }, credential

    monkeypatch.setattr(Jin10ApiClient, "detail", detail)
    monkeypatch.setattr(
        "app.crawling.service.BrowserRuntime", Mock(side_effect=AssertionError("no browser"))
    )
    for expected in (20, 2, 0):
        job_id = await enqueue_source(resources, "jin10", "details")
        lease = await queue.claim("new-token", lane="general")
        before = len(attempts)
        await execute(queue, lease)
        assert len(attempts) - before == expected
        async with resources.sessions() as session:
            assert (await session.get(Job, job_id)).status == "succeeded"
            rows = (await session.scalars(select(NewsArticle))).all()
            assert all(row.content_status == "restricted" and not row.body_text for row in rows)


async def test_http_three_page_continuation_and_cancel_fence(integration_resources, monkeypatch):
    resources = integration_resources
    async with resources.sessions() as session:
        start = (await session.get(SourceState, "jin10")).backfill_start_at
    calls = []

    async def listing(self, page):
        calls.append(page)
        when = start + timedelta(days=4 - page)
        item = {
            "id": page,
            "type": "news",
            "title": "Fixture",
            "display_datetime": when.isoformat(),
        }
        return {"list": [item] * 20, "page": page, "page_size": 20, "total": 80, "top_articles": []}

    async def detail(self, item_id):
        when = start + timedelta(days=4 - int(item_id))
        return {
            "id": int(item_id),
            "type": "news",
            "title": "Fixture",
            "display_datetime": when.isoformat(),
            "content": "Full body",
            "more": False,
            "access": {"has_products": False, "products": []},
        }, Credential()

    monkeypatch.setattr(Jin10ApiClient, "listing", listing)
    monkeypatch.setattr(Jin10ApiClient, "detail", detail)
    queue = make_queue(resources)
    await enqueue_source(resources, "jin10", "backfill")
    lease = await queue.claim("part-one", lane="general")
    await execute(queue, lease)
    async with resources.sessions() as session:
        state = await session.get(SourceState, "jin10")
        assert state.backfill_checkpoint["cursor"] == 4
        assert state.backfill_checkpoint["adapter_version"] == ADAPTER_VERSION
    next_lease = await queue.claim("part-two", lane="general")
    assert next_lease.payload["source"] == "jin10"
    await execute(queue, next_lease)
    assert calls == [1, 2, 3, 4]
    async with resources.sessions() as session:
        state = await session.get(SourceState, "jin10")
        assert state.backfill_checkpoint["complete"]
        assert state.backfill_checkpoint["coverage_ranges"]
    await enqueue_source(resources, "jin10", "incremental")
    cancelled = await queue.claim("cancelled", lane="general")
    await queue.cancel(cancelled.id)
    store = CrawlStore(resources, queue, cancelled, "jin10")
    with pytest.raises(CrawlError, match="LEASE_LOST"):
        await store.save([], {}, start, continuation=True)
    assert await queue.claim("no-successor", lane="general") is None
