from datetime import timedelta
from uuid import uuid4

import pytest

from app.core.time import utcnow
from app.db.models import Job
from app.services import jobs
from app.services.jobs import Handler, JobQueue


@pytest.mark.integration
@pytest.mark.parametrize("reason", ["UPSTREAM_NETWORK_ERROR", "UPSTREAM_REJECTED_REQUEST"])
async def test_network_retry_survives_new_queue_and_respects_deadlines(
    integration_resources, monkeypatch, reason
):
    now = utcnow()
    monkeypatch.setattr(jobs, "utcnow", lambda: now)
    sessions = integration_resources.sessions
    handlers = {"analyze_news": Handler(lambda *_: None)}
    queue = JobQueue(sessions, handlers)
    job_id = await queue.enqueue(
        "analyze_news", {"news_id": str(uuid4()), "news_revision": 1}, "network"
    )
    now = utcnow() + timedelta(seconds=1)
    for attempt, seconds in enumerate([15, 60, 120, 360, 900, 900], start=1):
        lease = await queue.claim("worker", lane="analysis")
        assert lease and lease.id == job_id and lease.attempts == attempt
        assert await queue.finish(lease, error=reason)
        queue = JobQueue(sessions, handlers)
        async with sessions() as session:
            row = await session.get(Job, job_id)
            assert row.status == "queued" and row.available_at == now + timedelta(seconds=seconds)
        now += timedelta(seconds=seconds, microseconds=-1)
        assert await queue.claim("early", lane="analysis") is None
        now += timedelta(microseconds=1)
    assert await queue.cancel(job_id)
    assert not await queue.finish(lease, error=reason)
    assert await queue.claim("late", lane="analysis") is None
