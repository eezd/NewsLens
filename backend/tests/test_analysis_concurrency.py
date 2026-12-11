from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.ai.concurrency import (
    AnalysisConcurrency,
    load_analysis_concurrency,
    save_analysis_concurrency,
)
from tests.test_auth import login


@pytest.mark.parametrize("value", [0, 33, True, 1.5, "2", None])
def test_analysis_concurrency_requires_bounded_integer(value):
    with pytest.raises(ValidationError):
        AnalysisConcurrency(max_concurrency=value)


async def test_concurrency_default_and_stored_value():
    session = SimpleNamespace(get=AsyncMock(return_value=None))
    assert (await load_analysis_concurrency(session)).max_concurrency == 1
    session.get.return_value = SimpleNamespace(value={"max_concurrency": 32})
    assert (await load_analysis_concurrency(session)).max_concurrency == 32


async def test_concurrency_upsert_is_separate_from_model_config():
    session = SimpleNamespace(execute=AsyncMock())
    assert await save_analysis_concurrency(session, AnalysisConcurrency(max_concurrency=4)) == {
        "max_concurrency": 4
    }
    statement = session.execute.call_args_list[-1].args[0]
    assert statement.compile().params["key"] == "ai:realtime:concurrency"
    assert statement.compile().params["value"] == {"max_concurrency": 4}
    assert "pg_advisory_xact_lock" in str(session.execute.call_args_list[0].args[0])


async def test_concurrency_api_auth_validation_and_independent_save(
    client, fake_resources, monkeypatch
):
    from app.api import ai

    endpoint = "/api/v1/admin/ai/realtime/concurrency"
    assert (await client.get(endpoint)).status_code == 401
    assert (await client.put(endpoint, json={"max_concurrency": 3})).status_code == 401
    response, _ = await login(client)
    headers = {"Authorization": "Bearer " + response.json()["data"]["token"]}
    assert (await client.get(endpoint, headers=headers)).json()["data"] == {"max_concurrency": 1}
    save = AsyncMock(return_value={"max_concurrency": 3})
    monkeypatch.setattr(ai, "save_analysis_concurrency", save)
    for value in [0, 33, True, 1.5, "2"]:
        assert (
            await client.put(endpoint, headers=headers, json={"max_concurrency": value})
        ).status_code == 422
    save.assert_not_awaited()

    @asynccontextmanager
    async def transaction():
        yield "isolated-session"

    fake_resources.sessions = SimpleNamespace(begin=transaction)
    response = await client.put(endpoint, headers=headers, json={"max_concurrency": 3})
    assert response.status_code == 200 and response.json()["data"] == {"max_concurrency": 3}
    save.assert_awaited_once_with("isolated-session", AnalysisConcurrency(max_concurrency=3))
