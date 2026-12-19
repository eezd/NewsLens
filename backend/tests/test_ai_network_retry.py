from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects.postgresql import dialect

from app.ai.config import AIError
from app.core.time import SHANGHAI, utcnow
from app.db.models import Job
from app.services import jobs
from app.services.admin_queries import job_dto
from app.services.jobs import Handler, JobQueue, Lease
from app.worker import execute


def mock_queue(kind, error, *, rowcount=1):
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(rowcount=rowcount)))

    @asynccontextmanager
    async def begin():
        yield session

    handler = Handler(AsyncMock(side_effect=error))
    return JobQueue(SimpleNamespace(begin=begin), {kind: handler}), session


@pytest.mark.parametrize("kind", ["analyze_news", "build_daily_report"])
@pytest.mark.parametrize("reason", ["UPSTREAM_NETWORK_ERROR", "UPSTREAM_REJECTED_REQUEST"])
@pytest.mark.parametrize(
    ("attempt", "delay"), [(1, 15), (2, 60), (3, 120), (4, 360), (5, 900), (6, 900), (9999, 900)]
)
async def test_worker_persists_network_backoff_without_holding_a_slot(
    monkeypatch, kind, reason, attempt, delay
):
    now = utcnow()
    monkeypatch.setattr(jobs, "utcnow", lambda: now)
    queue, session = mock_queue(kind, AIError(reason))
    lease = Lease(uuid4(), "worker", attempt, kind, {}, attempt, 3)
    await execute(queue, lease)
    session.execute.assert_awaited_once()
    statement = session.execute.await_args.args[0].compile(dialect=dialect())
    values = statement.params
    assert values["status"] == "queued"
    assert values["last_error"] == reason
    assert values["available_at"] == now + timedelta(seconds=delay)
    assert values["completed_at"] is values["owner_id"] is values["lease_expires_at"] is None
    assert not {"progress", "payload", "attempts", "lease_version"} & values.keys()
    job = Job(
        kind=kind,
        status="queued",
        attempts=attempt,
        payload={},
        available_at=values["available_at"],
        last_error=values["last_error"],
    )
    dto = job_dto(job)
    assert dto["actions"]["cancel"] and not dto["actions"]["retry"]
    assert (
        job.available_at.astimezone(SHANGHAI).strftime("%H:%M:%S")
        in dto["display_progress"]["stage"]
    )


@pytest.mark.parametrize(("attempt", "delay"), [(1, 15), (2, 60), (3, None)])
async def test_daily_incomplete_response_only_retries_within_attempt_budget(
    monkeypatch, attempt, delay
):
    now = utcnow()
    monkeypatch.setattr(jobs, "utcnow", lambda: now)
    queue, session = mock_queue("build_daily_report", AIError("INCOMPLETE_RESPONSE"))
    await execute(queue, Lease(uuid4(), "worker", attempt, "build_daily_report", {}, attempt, 3))
    values = session.execute.await_args.args[0].compile(dialect=dialect()).params
    assert values["last_error"] == "INCOMPLETE_RESPONSE" and "progress" not in values
    if delay:
        assert values["status"] == "queued" and values["available_at"] == now + timedelta(
            seconds=delay
        )
    else:
        assert values["status"] == "failed" and values["completed_at"] == now


@pytest.mark.parametrize(
    ("kind", "error"),
    [
        ("crawl_details", AIError("UPSTREAM_NETWORK_ERROR")),
        ("analyze_news", TimeoutError()),
        ("analyze_news", AIError("INCOMPLETE_RESPONSE")),
        ("analyze_news", AIError("UPSTREAM_AUTH_FAILED")),
        ("analyze_news", AIError("UPSTREAM_RATE_LIMITED")),
        ("analyze_news", AIError("UPSTREAM_FORBIDDEN")),
        ("analyze_news", AIError("ANALYSIS_SCHEMA_INVALID")),
        ("build_daily_report", AIError("REPORT_SCHEMA_OR_REFERENCES_INVALID")),
        ("build_daily_report", AIError("LEASE_LOST")),
    ],
)
async def test_worker_does_not_retry_other_errors(kind, error):
    queue, session = mock_queue(kind, error)
    await execute(queue, Lease(uuid4(), "owner", 1, kind, {}, 1, 3))
    values = session.execute.await_args.args[0].compile(dialect=dialect()).params
    assert values["status"] == "failed" and values["completed_at"]
    assert "available_at" not in values


@pytest.mark.parametrize(
    ("status", "reason", "allowed"),
    [
        ("queued", "UPSTREAM_NETWORK_ERROR", True),
        ("queued", "UPSTREAM_REJECTED_REQUEST", True),
        ("running", "UPSTREAM_REJECTED_REQUEST", False),
        ("queued", "UPSTREAM_AUTH_FAILED", False),
        ("queued", "INCOMPLETE_RESPONSE", False),
        ("running", "UPSTREAM_NETWORK_ERROR", False),
        ("waiting_human", "UPSTREAM_NETWORK_ERROR", False),
    ],
)
async def test_claim_after_attempt_limit(status, reason, allowed):
    queue, session = mock_queue("build_daily_report", None)
    job = Job(
        id=uuid4(),
        kind="build_daily_report",
        payload={},
        status=status,
        attempts=8,
        max_attempts=3,
        lease_version=8,
        last_error=reason,
    )
    result = MagicMock()
    result.scalar_one_or_none.return_value = job
    session.execute.return_value = result
    lease = await queue.claim("new", lane="general")
    if allowed:
        assert lease.attempts == 9 and job.status == "running" and job.last_error is None
    else:
        assert lease is None and job.status == "failed"


async def test_daily_first_request_failure_pins_snapshot_before_network(monkeypatch):
    from app.ai import service
    from app.services.reports import Coverage

    snapshot = [{"analysis_id": str(uuid4()), "source_weight": 5}]
    changed = [{**snapshot[0], "source_weight": 6}]
    coverage = Coverage(
        enabled_sources=["cls"],
        scanned_sources=["cls"],
        pending_details=0,
        restricted_articles=0,
        missing_analyses=0,
    )
    job = SimpleNamespace(progress={})

    @asynccontextmanager
    async def session():
        yield SimpleNamespace(get=AsyncMock(return_value=job))

    async def save(_lease, progress):
        job.progress = progress
        return True

    async def fail(*args, **kwargs):
        assert job.progress == {"input_hash": service.digest(snapshot), "completed": []}
        raise AIError("UPSTREAM_NETWORK_ERROR")

    monkeypatch.setattr(
        service,
        "report_inputs",
        AsyncMock(side_effect=[(coverage, snapshot, []), (coverage, changed, [])]),
    )
    nodes = [{"analysis_ids": [snapshot[0]["analysis_id"]]}]
    monkeypatch.setattr(service, "event_nodes", lambda *_args, **_kwargs: nodes)
    instance = service.AIService(SimpleNamespace(sessions=session), SimpleNamespace(progress=save))
    complete = AsyncMock(side_effect=fail)
    instance.context = AsyncMock(
        return_value=({"skill": {"content": "日报"}}, SimpleNamespace(complete=complete))
    )
    lease = SimpleNamespace(id=uuid4())
    payload = {"report_date": "2020-01-01"}
    with pytest.raises(AIError, match="UPSTREAM_NETWORK_ERROR"):
        await instance.daily(lease, payload)
    with pytest.raises(AIError, match="REPORT_INPUT_CHANGED"):
        await instance.daily(lease, payload)
    complete.assert_awaited_once()
