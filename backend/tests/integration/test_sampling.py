from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.core.time import utcnow
from app.crawling.adapters import Article, Listing
from app.crawling.service import ADAPTERS, enqueue_source, make_queue
from app.crawling.transport import CrawlError
from app.db.models import Job, NewsArticle, SourceState
from app.worker import execute

pytestmark = pytest.mark.integration


async def test_sample_is_bounded_idempotent_and_preserves_coverage(
    integration_resources, monkeypatch
):
    resources = integration_resources
    published = utcnow()
    requests = []

    class Adapter:
        async def listing(self, http, browser, cursor=None):
            requests.append(("listing", cursor))
            return Listing(
                [
                    Article(
                        str(i),
                        f"https://www.cls.cn/detail/{i}",
                        "Title",
                        published - timedelta(minutes=i),
                    )
                    for i in range(6)
                ],
                "must-not-follow",
            )

        async def detail(self, http, browser, item):
            requests.append(("detail", item.source_item_id))
            if item.source_item_id == "2":
                item.status, item.error = "restricted", "PAID_CONTENT"
            else:
                item.status, item.body = "ready", "Full body"
            return item

    monkeypatch.setitem(ADAPTERS, "cls", Adapter())
    incremental = {"cursor": "unchanged", "complete": False}
    historical = {"cursor": "history-unchanged", "complete": False}
    async with resources.sessions.begin() as session:
        state = await session.get(SourceState, "cls")
        state.incremental_checkpoint = incremental
        state.backfill_checkpoint = historical
        state.last_success_at = published
    queue = make_queue(resources)
    for i in range(2):
        job_id = await enqueue_source(resources, "cls", "sample")
        lease = await queue.claim("sample-test")
        await execute(queue, lease)
        async with resources.sessions() as session:
            job = await session.get(Job, job_id)
            assert job.status == "succeeded"
            assert job.result == {
                "source": "cls",
                "sampled": 3 - i,
                "ready": 2,
                "restricted": 1 - i,
                "pending": 0,
                "listing_coverage": "not_checked",
            }
            state = await session.get(SourceState, "cls")
            assert state.incremental_checkpoint == incremental
            assert state.backfill_checkpoint == historical
            assert state.last_success_at == published
            rows = (await session.scalars(select(NewsArticle))).all()
            assert len(rows) == 2 and all(row.revision == 1 for row in rows)
            assert await session.scalar(select(func.count()).select_from(Job)) == i + 1
        assert await queue.claim("no-continuation") is None
    assert requests == [
        ("listing", None),
        ("detail", "0"),
        ("detail", "1"),
        ("detail", "2"),
        ("listing", None),
        ("detail", "0"),
        ("detail", "1"),
    ]


@pytest.mark.parametrize("error", ["RATE_LIMITED", "NETWORK_ERROR", "UPSTREAM_UNAVAILABLE"])
async def test_sample_stops_on_network_failures(integration_resources, monkeypatch, error):
    resources = integration_resources
    requested = []

    class Adapter:
        async def listing(self, http, browser, cursor=None):
            return Listing(
                [
                    Article(str(i), f"https://www.cls.cn/detail/{i}", "Title", utcnow())
                    for i in range(5)
                ],
                "must-not-follow",
            )

        async def detail(self, http, browser, item):
            requested.append(item.source_item_id)
            if len(requested) == 2:
                raise CrawlError(error)
            item.body, item.status = "Full body", "ready"
            return item

    monkeypatch.setitem(ADAPTERS, "cls", Adapter())
    queue = make_queue(resources)
    job_id = await enqueue_source(resources, "cls", "sample")
    lease = await queue.claim("sample-test")
    await execute(queue, lease)
    async with resources.sessions() as session:
        job = await session.get(Job, job_id)
        assert job.status == "failed" and job.last_error.endswith(error)
        rows = (await session.scalars(select(NewsArticle))).all()
        assert len(rows) == 2
        assert sorted(row.content_status for row in rows) == ["pending", "ready"]
        assert (await session.get(SourceState, "cls")).incremental_checkpoint == {}
        assert await session.scalar(select(func.count()).select_from(Job)) == 1
    assert len(requested) == 2
    assert await queue.claim("no-continuation") is None
