import pytest
from sqlalchemy import func, select

from app.ai.source_weights import load_source_weight_snapshot
from app.db.models import AppSetting, Job, SourceState
from app.services.jobs import Handler, JobQueue
from tests.test_auth import login

pytestmark = pytest.mark.integration


async def test_source_weight_persists_independently_during_crawl(
    integration_resources, integration_client
):
    resource = integration_resources
    async with resource.sessions.begin() as session:
        state = await session.get(SourceState, "cls")
        state.incremental_checkpoint = {"next_cursor": 7}
        session.add(AppSetting(key="ai:realtime", value={"config_hash": "fixed", "verified": True}))
        await session.flush()
        before = {
            column.name: getattr(state, column.name) for column in SourceState.__table__.columns
        }
    queue = JobQueue(resource.sessions, {"crawl_incremental": Handler(lambda *_: None)})
    job_id = await queue.enqueue("crawl_incremental", {"source": "cls"}, "weight-test:crawl")
    response, _ = await login(integration_client)
    headers = {"Authorization": "Bearer " + response.json()["data"]["token"]}
    endpoint = "/api/v1/admin/sources"
    sources = (await integration_client.get(endpoint, headers=headers)).json()["data"]
    assert {item["weight"] for item in sources} == {5}
    for weight in [1, 10, 5]:
        response = await integration_client.put(
            endpoint + "/cls/weight", headers=headers, json={"weight": weight}
        )
        assert response.status_code == 200 and response.json()["data"] == {"weight": weight}
        sources = (await integration_client.get(endpoint, headers=headers)).json()["data"]
        assert next(item["weight"] for item in sources if item["source"] == "cls") == weight
        assert all(item["weight"] == 5 for item in sources if item["source"] != "cls")
    async with resource.sessions() as session:
        state = await session.get(SourceState, "cls")
        assert {key: getattr(state, key) for key in before} == before
        model = await session.get(AppSetting, "ai:realtime")
        assert model.value == {"config_hash": "fixed", "verified": True} and model.version == 1
        weight = await session.get(AppSetting, "ai:source-weight:cls")
        assert weight.value == {"weight": 5} and weight.version == 3
        assert await load_source_weight_snapshot(session, "cls") == {
            "source_weight": 5,
            "source_weight_version": 3,
        }
        assert await session.scalar(select(func.count()).select_from(Job)) == 1
        assert (await session.get(Job, job_id)).status == "queued"
