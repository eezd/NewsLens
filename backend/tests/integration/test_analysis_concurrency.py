import asyncio
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.ai.concurrency import AnalysisConcurrency, save_analysis_concurrency
from app.db.models import AppSetting, Job
from app.services.jobs import Handler, JobQueue
from tests.test_auth import login

pytestmark = pytest.mark.integration


async def test_concurrency_persists_without_changing_model_settings(
    integration_resources, integration_client
):
    resource = integration_resources
    async with resource.sessions.begin() as session:
        session.add(AppSetting(key="ai:realtime", value={"config_hash": "fixed", "verified": True}))
    response, _ = await login(integration_client)
    headers = {"Authorization": "Bearer " + response.json()["data"]["token"]}
    endpoint = "/api/v1/admin/ai/realtime/concurrency"
    assert (await integration_client.get(endpoint, headers=headers)).json()["data"] == {
        "max_concurrency": 1
    }
    for limit in (32, 2):
        response = await integration_client.put(
            endpoint, headers=headers, json={"max_concurrency": limit}
        )
        assert response.status_code == 200
        assert (await integration_client.get(endpoint, headers=headers)).json()["data"] == {
            "max_concurrency": limit
        }
    async with resource.sessions() as session:
        model = await session.get(AppSetting, "ai:realtime")
        assert model.value == {"config_hash": "fixed", "verified": True} and model.version == 1
        assert await session.scalar(select(func.count()).select_from(Job)) == 0


async def test_analysis_claim_limit_is_global_and_other_lanes_remain_independent(
    integration_resources,
):
    resource = integration_resources
    queue = JobQueue(
        resource.sessions,
        {
            kind: Handler(lambda *_: None)
            for kind in ("analyze_news", "build_daily_report", "browser_login")
        },
    )
    async with resource.sessions.begin() as session:
        await save_analysis_concurrency(session, AnalysisConcurrency(max_concurrency=3))
    for index in range(12):
        await queue.enqueue(
            "analyze_news", {"news_id": str(uuid4()), "news_revision": 1}, f"analysis:{index}"
        )
    leases = [
        lease
        for lease in await asyncio.gather(
            *(
                queue.claim(f"worker:{index}", lane="analysis" if index % 2 else "all")
                for index in range(12)
            )
        )
        if lease
    ]
    assert len(leases) == 3 and all(lease.kind == "analyze_news" for lease in leases)
    async with resource.sessions() as session:
        assert (
            await session.scalar(
                select(func.count()).select_from(Job).where(Job.status == "running")
            )
            == 3
        )
    await queue.enqueue("build_daily_report", {"report_date": date(2026, 11, 1)}, "daily")
    await queue.enqueue("browser_login", {"source": "jin10"}, "login")
    assert (await queue.claim("general", lane="general")).kind == "build_daily_report"
    assert (await queue.claim("login", lane="login")).kind == "browser_login"
    async with resource.sessions.begin() as session:
        await save_analysis_concurrency(session, AnalysisConcurrency(max_concurrency=1))
    assert await queue.claim("analysis", lane="analysis") is None
    assert await queue.claim("once", lane="all") is None
    for lease in leases[:2]:
        assert await queue.finish(lease, result={})
    assert await queue.claim("analysis", lane="analysis") is None
    assert await queue.finish(leases[2], result={})
    assert (await queue.claim("analysis", lane="analysis")).kind == "analyze_news"
    assert await queue.claim("analysis:other", lane="analysis") is None
