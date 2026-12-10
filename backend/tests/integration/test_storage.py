import asyncio
from datetime import date, timedelta
from uuid import uuid4

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, select, update
from sqlalchemy.exc import IntegrityError

from app.core.time import day_window, utcnow
from app.db.models import Base, DailyReport, Job, NewsAnalysis, NewsArticle, SourceState
from app.services.jobs import Handler, JobQueue
from tests.test_auth import login

pytestmark = pytest.mark.integration


async def test_real_migration_metadata_and_readiness(integration_resources, integration_client):
    async with integration_resources.engine.connect() as connection:

        def check(sync):
            inspector = inspect(sync)
            tables = inspector.get_table_names()
            assert len(tables) == 7
            assert all(not inspector.get_foreign_keys(table) for table in tables)
            assert compare_metadata(MigrationContext.configure(sync), Base.metadata) == []

        await connection.run_sync(check)
    assert (await integration_client.get("/api/v1/health/ready")).status_code == 200
    async with integration_resources.sessions() as session:
        sources = (await session.scalars(select(SourceState))).all()
        assert {row.source for row in sources} == {"wallstreetcn", "cls", "jin10"}
        assert all(not row.adapter_ready for row in sources)


async def test_real_auth_backfill_and_public_visibility(integration_resources, integration_client):
    client = integration_client
    assert (await client.get("/api/v1/admin/sources")).status_code == 401
    response, _ = await login(client)
    headers = {"Authorization": "Bearer " + response.json()["data"]["token"]}
    assert (await client.get("/api/v1/admin/sources", headers=headers)).status_code == 200
    assert (
        await client.put(
            "/api/v1/admin/settings/backfill",
            headers=headers,
            json={"start_at": "2026-11-02T00:00:00+08:00"},
        )
    ).status_code == 200
    assert (
        await client.put(
            "/api/v1/admin/settings/backfill",
            headers=headers,
            json={"start_at": "2026-11-02T00:00:00"},
        )
    ).status_code == 422
    start, _ = day_window(date(2026, 11, 30))
    article = NewsArticle(
        source="cls",
        source_item_id="fixture",
        canonical_url="https://www.cls.cn/detail/1",
        title="原始标题",
        body_text="PRIVATE_RAW_BODY",
        raw_payload={"secret": "RAW_PAYLOAD"},
        published_at=start,
        content_status="ready",
    )
    async with integration_resources.sessions.begin() as session:
        session.add(article)
        await session.flush()
        analysis = NewsAnalysis(
            news_id=article.id,
            news_revision=1,
            skill_hash="a" * 64,
            config_hash="b" * 64,
            model_id="test-only",
            reasoning_effort="off",
            status="published",
            is_current=True,
            result={
                "title": "分析标题",
                "summary": "分析摘要",
                "key_points": [],
                "impact": [],
                "uncertainties": [],
                "tags": [],
            },
        )
        session.add(analysis)
    response = await client.get("/api/v1/public/analyses", params={"date": "2026-11-30"})
    assert response.json()["data"]["total"] == 1
    assert "PRIVATE_RAW_BODY" not in response.text and "RAW_PAYLOAD" not in response.text
    assert "model_id" not in response.text and "usage" not in response.text
    calendar = (await client.get("/api/v1/public/calendar", params={"month": "2026-11"})).json()[
        "data"
    ]
    assert len(calendar["days"]) == 30 and calendar["days"][-1]["analysis_count"] == 1
    assert (await client.get("/api/v1/public/analyses", params={"date": "2026-12-01"})).json()[
        "data"
    ]["total"] == 0
    assert (
        await client.get("/api/v1/public/calendar", params={"month": "0000-11"})
    ).status_code == 422
    assert (
        await client.get("/api/v1/public/analyses", params={"date": "2026-11-30", "page_size": 101})
    ).status_code == 422
    async with integration_resources.sessions.begin() as session:
        session.add(
            DailyReport(
                report_date=date(2026, 11, 30),
                input_snapshot=[str(analysis.id)],
                input_hash="c" * 64,
                skill_hash="d" * 64,
                config_hash="e" * 64,
                model_id="test-only",
                result={},
                coverage={
                    "enabled_sources": ["cls", "jin10"],
                    "scanned_sources": ["cls"],
                    "pending_details": 0,
                    "restricted_articles": 0,
                    "missing_analyses": 0,
                },
                status="published",
                is_current=True,
                published_at=utcnow(),
            )
        )
    assert (await client.get("/api/v1/public/reports/2026-11-30")).status_code == 404
    async with integration_resources.sessions.begin() as session:
        await session.execute(
            update(NewsArticle).where(NewsArticle.id == article.id).values(revision=2)
        )
    assert (await client.get(f"/api/v1/public/analyses/{analysis.id}")).status_code == 404
    assert (await client.post("/api/v1/auth/logout", headers=headers)).status_code == 200
    assert (await client.get("/api/v1/users/me", headers=headers)).status_code == 401


async def test_real_unique_constraints(integration_resources):
    factory = integration_resources.sessions
    item_id = str(uuid4())

    def article():
        return NewsArticle(
            source="cls",
            source_item_id=item_id,
            canonical_url="https://www.cls.cn/detail/1",
            title="fixture",
            published_at=utcnow(),
        )

    first = article()
    async with factory.begin() as session:
        session.add(first)
    with pytest.raises(IntegrityError):
        async with factory.begin() as session:
            session.add(article())

    def analysis(config_hash="a" * 64):
        return NewsAnalysis(
            news_id=first.id,
            news_revision=1,
            skill_hash="b" * 64,
            config_hash=config_hash,
            model_id="test-only",
            reasoning_effort="off",
            result={},
            status="published",
            is_current=True,
        )

    async with factory.begin() as session:
        session.add(analysis())
    for config in ("a" * 64, "c" * 64):
        with pytest.raises(IntegrityError):
            async with factory.begin() as session:
                session.add(analysis(config))


async def test_real_concurrent_claim_lease_fencing_and_cancel(integration_resources):
    async def handler(lease, payload):
        return {"test": True}

    queue = JobQueue(
        integration_resources.sessions, {"crawl_incremental": Handler(handler, safe_to_retry=True)}
    )
    job_id = await queue.enqueue("crawl_incremental", {"source": "cls"}, "same-key")
    assert await queue.enqueue("crawl_incremental", {"source": "cls"}, "same-key") == job_id
    claims = await asyncio.gather(queue.claim("owner-a"), queue.claim("owner-b"))
    active = [lease for lease in claims if lease is not None]
    assert len(active) == 1
    old = active[0]
    assert await queue.heartbeat(old)
    assert await queue.progress(old, {"page": 1})
    async with integration_resources.sessions.begin() as session:
        await session.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(lease_expires_at=utcnow() - timedelta(seconds=1))
        )
    new = await queue.claim("owner-new")
    assert new.version == old.version + 1
    assert not await queue.heartbeat(old)
    assert not await queue.progress(old, {"page": 999})
    assert not await queue.finish(old, result={"bad": True})
    assert await queue.cancel(job_id)
    assert not await queue.finish(new, result={"bad": True})
    assert await queue.claim("after-cancel") is None


async def test_real_worker_unimplemented_and_waiting_human_recovery(integration_resources):
    from app.worker import execute

    factory = integration_resources.sessions
    async with factory.begin() as session:
        unknown = Job(kind="crawl_incremental", dedupe_key="unknown", payload={"source": "cls"})
        session.add(unknown)
    queue = JobQueue(factory, {})
    lease = await queue.claim("test-worker")
    await execute(queue, lease)
    async with factory() as session:
        assert (await session.get(Job, unknown.id)).status == "failed"
    async with factory.begin() as session:
        waiting = Job(
            kind="crawl_incremental",
            dedupe_key="human",
            payload={},
            status="waiting_human",
            lease_expires_at=utcnow() - timedelta(seconds=1),
        )
        session.add(waiting)
    assert await queue.claim("must-not-resume-browser") is None
    async with factory() as session:
        assert (await session.get(Job, waiting.id)).status == "failed"
