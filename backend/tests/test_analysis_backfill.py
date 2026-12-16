"""范围调度/API/去重单测；真实 PostgreSQL 查询另见 integration/test_ai.py。"""

from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.ai import service
from app.ai.config import AIError, digest, snapshot_version
from app.ai.service import enqueue_analysis, enqueue_analysis_range
from app.api.errors import ApiError
from app.core.time import utcnow
from tests.test_auth import login

PIN = {"config_hash": "a" * 64, "skill_hash": "b" * 64}


def article():
    return SimpleNamespace(
        raw_payload={},
        id=uuid4(),
        revision=1,
        content_status="ready",
        body_text="正文",
        source="cls",
    )


def sessions(session):
    @asynccontextmanager
    async def opened():
        yield session

    class Sessions:
        __call__ = staticmethod(opened)
        begin = staticmethod(opened)

    return Sessions()


async def test_manual_and_automatic_use_same_identity_and_keep_priority_flag():
    queue = SimpleNamespace(enqueue=AsyncMock(return_value=uuid4()))
    session = SimpleNamespace(scalar=AsyncMock(return_value=None))
    item = article()
    for historical in (False, True):
        await enqueue_analysis(None, queue, session, item, historical=historical, pinned=PIN)
    calls = queue.enqueue.call_args_list
    assert calls[0].args[2] == calls[1].args[2]
    assert calls[0].args[1]["historical"] is False
    assert calls[1].args[1]["historical"] is True
    session.scalar.return_value = old_id = uuid4()
    assert await enqueue_analysis(None, queue, session, item, pinned=PIN) == old_id
    assert queue.enqueue.await_count == 2


async def test_backfill_enqueues_all_streamed_rows_without_model_calls(monkeypatch):
    items = [article() for _ in range(205)]

    async def stream(_statement):
        async def rows():
            for item in items:
                yield item

        return rows()

    session = SimpleNamespace(stream_scalars=stream, scalar=AsyncMock(return_value=None))
    pin = AsyncMock(return_value=PIN)
    monkeypatch.setattr(service.CredentialStore, "pin", pin)
    queue = SimpleNamespace(enqueue=AsyncMock(return_value=uuid4()))
    end = utcnow()
    assert await enqueue_analysis_range(None, queue, session, end - timedelta(days=5), end) == 205
    assert queue.enqueue.await_count == 205
    assert all(call.args[1]["historical"] is True for call in queue.enqueue.call_args_list)
    assert all(
        call.args[1]["config_hash"] == PIN["config_hash"] for call in queue.enqueue.call_args_list
    )
    pin.return_value = None
    with pytest.raises(ApiError, match="请先测试并启用"):
        await enqueue_analysis_range(None, queue, session, end - timedelta(days=5), end)


async def test_tick_uses_rolling_publication_window_and_limits_after_exclusions(monkeypatch):
    now = utcnow()
    monkeypatch.setattr(service, "utcnow", lambda: now)
    session = SimpleNamespace(scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: [])))
    instance = service.AIService(SimpleNamespace(sessions=sessions(session)), None)
    # activated_at 不参与窗口；启用前已有全文也应纳入。
    instance.credentials = SimpleNamespace(
        current=AsyncMock(side_effect=[{"enabled": True}, None]), pin=AsyncMock(return_value=PIN)
    )
    await instance.tick()
    query = session.scalars.call_args.args[0]
    compiled = query.compile(dialect=postgresql.dialect())
    assert now - timedelta(hours=48) in compiled.params.values()
    assert now in compiled.params.values()
    sql = str(compiled)
    assert "news_articles.published_at >=" in sql and "news_articles.published_at <=" in sql
    assert "ORDER BY news_articles.published_at DESC" in sql
    assert "LIMIT" in sql and 100 in compiled.params.values()
    assert "EXISTS" in sql and "jobs.status" not in sql  # 所有终态参与去重。
    assert "news_analyses.news_revision = news_articles.revision" in sql
    assert "products_required" in compiled.params.values()
    assert "discarded" in compiled.params.values()


@pytest.mark.parametrize(
    "lease_results, calls",
    [([False], 0), ([True, False], 1), ([True, True, False], 1), ([True, True, True, False], 2)],
)
async def test_analysis_progress_checks_lease_before_request_and_save(lease_results, calls):
    item = article()
    item.title = "标题"
    item.published_at = utcnow()
    session = SimpleNamespace(
        get=AsyncMock(side_effect=[item, None]), scalar=AsyncMock(return_value=None)
    )
    queue = SimpleNamespace(progress=AsyncMock(side_effect=lease_results))
    instance = service.AIService(SimpleNamespace(sessions=sessions(session)), queue)
    complete = AsyncMock(return_value=SimpleNamespace(text="{}", usage={}))
    instance.context = AsyncMock(
        return_value=(
            {"skill": {"content": "规则"}, "analysis_schema_version": 4},
            SimpleNamespace(complete=complete),
        )
    )
    with pytest.raises(AIError, match="LEASE_LOST"):
        await instance.analyze(None, {"news_id": str(item.id), "news_revision": 1, **PIN})
    assert complete.await_count == calls


def test_snapshot_version_matches_persisted_task_contract():
    assert snapshot_version("realtime", "config", "skill") == digest(
        ["config", "skill", {"analysis_schema_version": 4}]
    )
    assert snapshot_version("daily", "config", "skill") == digest(["config", "skill"])


async def test_progress_read_is_non_mutating_and_api_enforces_time_and_auth(client, monkeypatch):
    from app.api import ai

    for method, path in (("get", "/analyses/progress"), ("post", "/analyses/backfill")):
        assert (await getattr(client, method)("/api/v1/admin/ai" + path)).status_code == 401
    response, _ = await login(client)
    headers = {"Authorization": "Bearer " + response.json()["data"]["token"]}
    stats = AsyncMock(return_value={"counts": {"ready": 0}})
    monkeypatch.setattr(ai, "analysis_range_stats", stats)
    pin = AsyncMock(side_effect=AssertionError("GET 不得写配置快照"))
    monkeypatch.setattr(ai.CredentialStore, "pin", pin)
    response = await client.get("/api/v1/admin/ai/analyses/progress", headers=headers)
    assert response.status_code == 200
    _, start, end, actual_pin = stats.call_args.args
    assert end - start == timedelta(hours=48) and actual_pin is None
    pin.assert_not_awaited()
    monkeypatch.setattr(
        ai.CredentialStore, "current", AsyncMock(return_value={"config_hash": "saved-config"})
    )
    monkeypatch.setattr(
        ai.SkillStore, "skill", AsyncMock(return_value=SimpleNamespace(hash="active-skill"))
    )
    response = await client.get("/api/v1/admin/ai/analyses/progress", headers=headers)
    assert response.status_code == 200
    assert stats.call_args.args[-1] == {
        "config_hash": snapshot_version("realtime", "saved-config", "active-skill"),
        "skill_hash": "active-skill",
    }
    pin.assert_not_awaited()
    for body in ({"start_at": "2099-01-01T00:00:00+08:00"}, {"start_at": "2026-11-01T00:00:00"}):
        assert (
            await client.post("/api/v1/admin/ai/analyses/backfill", headers=headers, json=body)
        ).status_code == 422
    response = await client.get(
        "/api/v1/admin/ai/analyses/progress",
        headers=headers,
        params={"start_at": "2099-01-01T00:00:00+08:00"},
    )
    assert response.status_code == 422


async def test_backfill_api_fixes_end_at_click_time(client, fake_resources, monkeypatch):
    from app.api import ai

    response, _ = await login(client)
    headers = {"Authorization": "Bearer " + response.json()["data"]["token"]}
    now = utcnow()
    monkeypatch.setattr(ai, "utcnow", lambda: now)
    fake_resources.sessions = sessions(None)
    enqueue = AsyncMock(return_value=205)
    monkeypatch.setattr(ai, "enqueue_analysis_range", enqueue)
    monkeypatch.setattr(ai, "make_queue", lambda _resources: None)
    start = now - timedelta(days=7)
    response = await client.post(
        "/api/v1/admin/ai/analyses/backfill", headers=headers, json={"start_at": start.isoformat()}
    )
    assert response.status_code == 200
    assert response.json()["data"] == {
        "start_at": start.isoformat(),
        "end_at": now.isoformat(),
        "submitted": 205,
    }
    assert enqueue.call_args.args[-2:] == (start, now)
