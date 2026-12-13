"""真实PG范围筛选、去重、统计；仅显式测试专库配置下运行。"""

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.ai.config import CredentialStore, digest
from app.ai.service import AIService, analysis_range_stats, enqueue_analysis_range, register_ai
from app.core.time import utcnow
from app.db.models import Job, NewsAnalysis, NewsArticle
from app.services.jobs import JobQueue
from tests.integration.test_ai import configure, mock_upstream  # noqa: F401

pytestmark = pytest.mark.integration


async def test_rolling_and_manual_backfill_scope_counts_and_legacy_dedupe(
    integration_resources,
    mock_upstream,  # noqa: F811 — 显式复用已导入的pytest fixture
    monkeypatch,
):
    import app.ai.service as module

    now = utcnow()
    start = now - timedelta(days=7)
    monkeypatch.setattr(module, "utcnow", lambda: now)
    store = CredentialStore(integration_resources)
    await configure(store, "realtime", mock_upstream[0])
    queue = JobQueue(integration_resources.sessions, {})
    register_ai(integration_resources, queue)
    async with integration_resources.sessions.begin() as session:
        pin = await store.pin("realtime", session)
        states = [
            "new",
            "queued",
            "running",
            "failed",
            "cancelled",
            "succeeded",
            "analysed",
            "stale",
            "pending",
            "restricted",
            "empty",
            "paid",
            "discarded",
            "old",
            "outside",
            "future",
            *[f"new-{i}" for i in range(105)],
        ]
        ids = {}
        for state in states:
            published = now - timedelta(hours=1)
            if state == "old":
                published = start  # 精确包含手动回补下界，但不在自动48h范围内。
            elif state == "outside":
                published = start - timedelta(seconds=1)
            elif state == "future":
                published = now + timedelta(seconds=1)
            item = NewsArticle(
                source="jin10" if state == "paid" else "cls",
                source_item_id=state,
                canonical_url=f"https://www.cls.cn/detail/{state}",
                title=state,
                body_text="" if state == "empty" else "正文",
                content_status=state
                if state in ("pending", "restricted", "discarded")
                else "ready",
                raw_payload={"products_required": True} if state == "paid" else {},
                published_at=published,
                fetched_at=now - timedelta(hours=3),
                revision=2 if state == "stale" else 1,
            )
            session.add(item)
            await session.flush()
            ids[state] = item.id
            if state in ("queued", "running", "failed", "cancelled", "succeeded"):
                # 模拟上线前以historical参与hash的旧任务，含失败/取消/成功终态。
                payload = {"news_id": str(item.id), "news_revision": 1, "historical": True, **pin}
                job_id = await queue.enqueue(
                    "analyze_news", payload, "analysis:" + digest(payload), session=session
                )
                job = await session.get(Job, job_id)
                job.status = state
            if state in ("analysed", "stale"):
                session.add(
                    NewsAnalysis(
                        news_id=item.id,
                        news_revision=1,
                        skill_hash="c" * 64,
                        config_hash="d" * 64,
                        model_id="test",
                        reasoning_effort="off",
                        result={},
                        status="published",
                        is_current=True,
                    )
                )
        await session.flush()
        stats = (await analysis_range_stats(session, start, now, pin))["counts"]
        assert stats == {
            "total": 119,
            "ready": 114,
            "analysed": 1,
            "missing_content": 3,
            "excluded": 2,
            "queued": 1,
            "running": 1,
            "failed": 1,
            "cancelled": 1,
            "succeeded": 1,
            "unsubmitted": 108,
        }
    service = AIService(integration_resources, queue)
    await service.tick()
    await service.tick()  # 越过100上限，补齐余下；不重复旧任务。
    async with integration_resources.sessions.begin() as session:
        jobs = (await session.scalars(select(Job))).all()
        assert len(jobs) == 112  # 5个旧任务 + 107个最近48h缺失分析。
        assert str(ids["old"]) not in {job.payload["news_id"] for job in jobs}
        assert await enqueue_analysis_range(integration_resources, queue, session, start, now) == 1
    async with integration_resources.sessions.begin() as session:
        assert await enqueue_analysis_range(integration_resources, queue, session, start, now) == 0
        stats = (await analysis_range_stats(session, start, now, pin))["counts"]
        assert stats["unsubmitted"] == 0 and stats["queued"] == 109
        assert stats["failed"] == 1 and stats["cancelled"] == 1
        assert await session.scalar(select(func.count()).select_from(Job)) == 113
    assert mock_upstream[1] == []  # 调度只入队，不直接请求模型。
