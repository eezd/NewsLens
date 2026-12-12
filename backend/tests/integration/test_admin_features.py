"""仅显式专用测试连接；不访问新闻站点或真实 AI。"""

import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.ai.config import CredentialStore
from app.core.time import SHANGHAI, day_window, utcnow
from app.db.models import AppSetting, Job, NewsAnalysis, NewsArticle, SourceState
from tests.test_admin_features import RESULT
from tests.test_auth import login

pytestmark = pytest.mark.integration


async def headers(client):
    response, _ = await login(client)
    return {"Authorization": "Bearer " + response.json()["data"]["token"]}


async def test_skill_api_versions_conflict_and_immutable_snapshot(
    integration_client, integration_resources
):
    client = integration_client
    auth = await headers(client)
    path = "/api/v1/admin/skills/realtime"
    builtin = (await client.get(path, headers=auth)).json()["data"]
    assert builtin["revision"] == 0 and builtin["origin"] == "builtin"
    async with integration_resources.sessions() as session:
        assert (
            await session.scalar(
                select(func.count()).select_from(AppSetting).where(AppSetting.key.like("skill:%"))
            )
            == 0
        )
    body = {"content": "第一版\n", "change_note": "提交", "expected_revision": 0}
    responses = await asyncio.gather(
        *[client.post(path + "/versions", headers=auth, json=body) for _ in range(2)]
    )
    assert sorted(response.status_code for response in responses) == [200, 409]
    first = (await client.get(path, headers=auth)).json()["data"]
    assert first["revision"] == 1
    async with integration_resources.sessions.begin() as session:
        session.add(
            AppSetting(
                key="ai:realtime",
                value={
                    "enabled": True,
                    "verified_at": utcnow().isoformat(),
                    "config_hash": "a" * 64,
                },
            )
        )
        await session.flush()
        pin = await CredentialStore(integration_resources).pin("realtime", session)
    diff = (await client.get(path + "/diff?from_revision=0&to_revision=1", headers=auth)).json()[
        "data"
    ]
    assert "+第一版" in diff["diff"]
    rollback = await client.post(
        path + "/rollback",
        headers=auth,
        json={"target_revision": 0, "change_note": "回滚", "expected_revision": 1},
    )
    assert rollback.json()["data"]["revision"] == 2
    assert rollback.json()["data"]["hash"] == builtin["hash"]
    assert (await client.delete(path + "/versions/1", headers=auth)).status_code == 200
    assert (await client.delete(path + "/versions/2", headers=auth)).status_code == 409
    history = (await client.get(path + "/versions?page_size=2", headers=auth)).json()["data"]
    assert history["total"] == 3 and history["items"][0]["is_current"]
    assert history["items"][1]["deleted_at"]
    async with integration_resources.sessions.begin() as session:
        old = await session.get(AppSetting, pin["config_hash"])
        assert (
            old.value["skill"]["content"] == "第一版\n"
            and old.value["analysis_schema_version"] == 4
        )
        new_pin = await CredentialStore(integration_resources).pin("realtime", session)
        assert new_pin["config_hash"] != pin["config_hash"]
        assert (await session.get(AppSetting, "ai:realtime")).value["enabled"]


async def test_source_independent_settings_and_conflicts(integration_client, integration_resources):
    client = integration_client
    auth = await headers(client)
    async with integration_resources.sessions.begin() as session:
        for state in (await session.scalars(select(SourceState))).all():
            state.incremental_checkpoint = {"page": 4}
            state.backfill_checkpoint = {"page": 6}
    start = (utcnow() - timedelta(days=20)).isoformat()
    response = await client.patch(
        "/api/v1/admin/sources/cls",
        headers=auth,
        json={"enabled": False, "backfill_start_at": start},
    )
    assert response.status_code == 200 and not response.json()["data"]["enabled"]
    assert response.json()["data"]["counts"]["articles"] == 0
    async with integration_resources.sessions() as session:
        cls = await session.get(SourceState, "cls")
        other = await session.get(SourceState, "jin10")
        assert cls.incremental_checkpoint == {} and other.incremental_checkpoint == {"page": 4}
        assert await session.scalar(select(func.count()).select_from(Job)) == 0
    assert (
        await client.post(
            "/api/v1/admin/sources/cls/crawl", headers=auth, json={"mode": "incremental"}
        )
    ).status_code == 409
    async with integration_resources.sessions.begin() as session:
        session.add(
            Job(
                kind="build_daily_report",
                dedupe_key=uuid4().hex,
                payload={"report_date": "2026-12-08"},
                status="queued",
            )
        )
    response = await client.patch("/api/v1/admin/sources/cls", headers=auth, json={"enabled": True})
    assert response.status_code == 409
    response = await client.put(
        "/api/v1/admin/settings/backfill", headers=auth, json={"start_at": start}
    )
    assert response.status_code == 409


async def test_news_filters_revision_priority_jobs_counts_and_safe_detail(
    integration_client, integration_resources
):
    client = integration_client
    auth = await headers(client)
    day = utcnow().astimezone(SHANGHAI).date() - timedelta(days=1)
    start, _ = day_window(day)
    async with integration_resources.sessions.begin() as session:
        article = NewsArticle(
            source="cls",
            source_item_id="queries",
            title="独立检索标题",
            canonical_url="https://www.cls.cn/detail/123",
            content_status="ready",
            body_text="正文",
            raw_payload={"cookie": "DO_NOT_LEAK"},
            published_at=start,
            revision=2,
        )
        session.add(article)
        await session.flush()
        article_id = article.id
        session.add(
            NewsAnalysis(
                news_id=article_id,
                news_revision=1,
                model_id="test",
                reasoning_effort="off",
                skill_hash="a" * 64,
                config_hash="b" * 64,
                status="published",
                is_current=True,
                result=RESULT,
            )
        )
        for revision, status in [(1, "failed"), (2, "queued")]:
            session.add(
                Job(
                    kind="analyze_news",
                    dedupe_key=uuid4().hex,
                    payload={"news_id": str(article_id), "news_revision": revision},
                    status=status,
                )
            )
    response = await client.get(
        "/api/v1/admin/news",
        headers=auth,
        params={
            "q": "独立",
            "source": "cls",
            "analysis_status": "queued",
            "date_from": str(day),
            "date_to": str(day),
        },
    )
    assert response.status_code == 200
    item = response.json()["data"]["items"][0]
    assert item["analysis_id"] is None and item["analysis_status"] == "queued"
    assert item["latest_job"]["source"] == "cls"
    detail = await client.get(f"/api/v1/admin/news/{article_id}", headers=auth)
    assert detail.json()["data"]["body_text"] == "正文" and "DO_NOT_LEAK" not in detail.text
    jobs = (
        await client.get("/api/v1/admin/jobs?source=cls&status=queued&page_size=1", headers=auth)
    ).json()["data"]
    assert jobs["total"] == 1 and jobs["counts"]["failed"] == 1 and jobs["counts"]["queued"] == 1
    assert jobs["items"][0]["display_progress"]["percent"] is None
    async with integration_resources.sessions.begin() as session:
        old = await session.scalar(select(NewsAnalysis).where(NewsAnalysis.news_id == article_id))
        old.is_current = False
        session.add(
            NewsAnalysis(
                news_id=article_id,
                news_revision=2,
                model_id="test",
                reasoning_effort="off",
                skill_hash="a" * 64,
                config_hash="c" * 64,
                status="published",
                is_current=True,
                result={**RESULT, "importance": 7, "category": "policy"},
            )
        )
    data = (
        await client.get(
            "/api/v1/admin/news?category=policy&analysis_status=analysed", headers=auth
        )
    ).json()["data"]
    assert data["total"] == 1 and data["items"][0]["importance"] == 7
    public = (await client.get(f"/api/v1/public/analyses?date={day}&source=jin10")).json()["data"]
    assert public["total"] == 0
    public = (await client.get(f"/api/v1/public/analyses?date={day}&source=cls")).json()["data"]
    assert public["items"][0]["result"]["category"] == "policy"


async def test_reports_date_ranges_all_sources_disabled_and_not_due(
    integration_client, integration_resources
):
    client = integration_client
    auth = await headers(client)
    async with integration_resources.sessions.begin() as session:
        for state in (await session.scalars(select(SourceState))).all():
            state.enabled = False
    day = utcnow().astimezone(SHANGHAI).date()
    coverage = (await client.get(f"/api/v1/admin/ai/reports/{day}/coverage", headers=auth)).json()[
        "data"
    ]
    assert not coverage["complete"] and not coverage["due"] and not coverage["can_generate"]
    assert "没有启用的来源" in coverage["blockers"]
    assert (await client.post(f"/api/v1/admin/ai/reports/{day}", headers=auth)).status_code == 409
    result = (await client.get("/api/v1/admin/reports?page_size=2", headers=auth)).json()["data"]
    assert result["total"] == 30 and len(result["items"]) == 2
    assert all(
        item["state"] == "incomplete" and not item["can_generate"] for item in result["items"]
    )
    invalid = await client.get(
        "/api/v1/admin/reports?date_from=2020-01-01&date_to=2026-12-01", headers=auth
    )
    assert invalid.status_code == 422
