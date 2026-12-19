import json
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.ai.config import AIError, digest
from app.ai.service import AIService, report_inputs
from app.ai.source_weights import SourceWeight, load_source_weight, save_source_weight
from app.core.time import day_window
from app.db.models import SourceState
from app.services.reports import Coverage
from app.services.source_settings import source_dto
from tests.test_auth import login


@pytest.mark.parametrize("weight", [0, 11, True, 1.5, "5", None])
def test_weight_requires_bounded_integer(weight):
    with pytest.raises(ValidationError):
        SourceWeight(weight=weight)


async def test_default_and_independent_upsert():
    session = SimpleNamespace(get=AsyncMock(return_value=None), execute=AsyncMock())
    assert (await load_source_weight(session, "cls")).weight == 5
    session.get.return_value = SimpleNamespace(value={"weight": 9})
    assert (await load_source_weight(session, "cls")).weight == 9
    assert await save_source_weight(session, "cls", SourceWeight(weight=1)) == {"weight": 1}
    statement = session.execute.call_args.args[0]
    assert statement.compile().params["key"] == "ai:source-weight:cls"
    assert statement.compile().params["value"] == {"weight": 1}
    assert "ON CONFLICT" in str(statement)
    session.execute.assert_awaited_once()


async def test_weight_api_auth_range_and_no_crawl_changes(client, fake_resources):
    endpoint = "/api/v1/admin/sources/cls/weight"
    assert (await client.put(endpoint, json={"weight": 8})).status_code == 401
    response, _ = await login(client)
    headers = {"Authorization": "Bearer " + response.json()["data"]["token"]}
    for value in [0, 11, True, 1.5, "5", None]:
        assert (
            await client.put(endpoint, headers=headers, json={"weight": value})
        ).status_code == 422
    row = SourceState(source="cls", enabled=False, incremental_checkpoint={"page": 7})
    before = dict(row.__dict__)
    session = SimpleNamespace(get=AsyncMock(return_value=row), execute=AsyncMock())

    @asynccontextmanager
    async def opened():
        yield session

    session.begin = opened
    fake_resources.sessions = opened
    for weight in [1, 10]:
        response = await client.put(endpoint, headers=headers, json={"weight": weight})
        assert response.status_code == 200 and response.json()["data"] == {"weight": weight}
    session.get.assert_awaited_with(SourceState, "cls", with_for_update=True)
    assert row.__dict__ == before
    # 唯一写入是独立设置，没有查询活跃任务、更新来源/队列/模型配置。
    for call in session.execute.call_args_list:
        assert call.args[0].compile().params["key"] == "ai:source-weight:cls"
    assert (
        await client.put(endpoint.replace("cls", "other"), headers=headers, json={"weight": 5})
    ).status_code == 422
    session.get.return_value = None
    assert (await client.put(endpoint, headers=headers, json={"weight": 5})).status_code == 404


async def test_source_dto_exposes_default_weight():
    row = SourceState(source="cls", enabled=True, adapter_ready=False)
    session = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(all=lambda: [("ready", 2)])),
        get=AsyncMock(return_value=None),
    )
    data = await source_dto(session, row)
    assert data["weight"] == 5 and data["counts"]["ready"] == 2


async def test_report_weight_is_input_and_snapshot_not_coverage(monkeypatch):
    from app.ai import service

    start, end = day_window(date(2026, 12, 8))
    state = SimpleNamespace(
        source="cls",
        backfill_start_at=start,
        incremental_checkpoint={"coverage_ranges": [[start.isoformat(), end.isoformat()]]},
        backfill_checkpoint={},
    )
    article = SimpleNamespace(
        id=uuid4(), source="cls", revision=1, published_at=start, content_status="ready"
    )
    analysis = SimpleNamespace(
        id=uuid4(),
        result={
            "title": "标题",
            "summary": "摘要",
            "key_points": [],
            "impact": [],
            "uncertainties": [],
            "tags": [],
        },
    )
    monkeypatch.setattr(service, "current_analyses", AsyncMock(return_value=[(analysis, article)]))
    session = SimpleNamespace(get=AsyncMock(return_value=None))

    async def inputs():
        session.scalars = AsyncMock(
            side_effect=[
                SimpleNamespace(all=lambda: [state]),
                SimpleNamespace(all=lambda: [article]),
            ]
        )
        return await report_inputs(session, date(2026, 12, 8))

    coverage, snapshot, nodes = await inputs()
    assert snapshot[0]["source_weight"] == nodes[0]["source_weight"] == 5
    assert snapshot[0]["source_weight_version"] == 0
    session.get.return_value = SimpleNamespace(value={"weight": 10}, version=1)
    changed_coverage, changed_snapshot, changed_nodes = await inputs()
    assert changed_snapshot[0]["source_weight"] == changed_nodes[0]["source_weight"] == 10
    assert changed_snapshot[0]["source_weight_version"] == 1
    session.get.return_value = SimpleNamespace(value={"weight": 5}, version=2)
    restored_coverage, restored_snapshot, restored_nodes = await inputs()
    assert restored_snapshot[0]["source_weight"] == restored_nodes[0]["source_weight"] == 5
    assert restored_snapshot[0]["source_weight_version"] == 2
    assert len({digest(value) for value in [snapshot, changed_snapshot, restored_snapshot]}) == 3
    assert coverage.complete and coverage == changed_coverage == restored_coverage


@pytest.mark.parametrize("weight_changed", [False, True])
async def test_daily_retains_weights_at_every_level_and_checks_snapshot(
    monkeypatch, weight_changed
):
    from app.ai import service as module

    ids = [str(uuid4()), str(uuid4())]
    snapshot = [
        {"analysis_id": key, "source_weight": weight}
        for key, weight in zip(ids, [1, 10], strict=True)
    ]
    inputs = [
        {
            "analysis_id": row["analysis_id"],
            "source_weight": row["source_weight"],
            "source": "cls",
            "published_at": "2026-12-01T00:00:00+08:00",
            "result": {
                "title": "测试事件",
                "summary": "摘要",
                "key_points": ["事实"],
                "impact": [],
                "uncertainties": [],
                "tags": [],
            },
        }
        for row in snapshot
    ]
    coverage = Coverage(
        enabled_sources=["cls"],
        scanned_sources=["cls"],
        pending_details=0,
        restricted_articles=0,
        missing_analyses=0,
    )
    changed = [{**row, "source_weight": 5} for row in snapshot]
    monkeypatch.setattr(
        module,
        "report_inputs",
        AsyncMock(side_effect=[(coverage, snapshot, inputs), (coverage, changed, inputs)]),
    )
    session = SimpleNamespace(
        get=AsyncMock(return_value=SimpleNamespace(progress={})), scalars=AsyncMock()
    )

    @asynccontextmanager
    async def opened():
        yield session

    class Sessions:
        __call__ = staticmethod(opened)
        begin = staticmethod(opened)

    resources = SimpleNamespace(sessions=Sessions())
    queue = SimpleNamespace(progress=AsyncMock(return_value=True))
    instance = AIService(resources, queue)
    requests = []

    async def complete(system, text, *, budget):
        data = json.loads(text)
        assert (budget.tokens, budget.seconds) == ((16384, 300) if data["final"] else (12288, 240))
        requests.append(data)
        assert "不代表事实可信度" in system
        keys = sorted(key for node in data["inputs"] for key in node["analysis_ids"])
        result = {
            "title": "日报",
            "overview": "摘要",
            "sections": [
                {"heading": "市场", "items": [{"text": "全部输入", "analysis_ids": keys}]}
            ],
            "risks": [],
        }
        return SimpleNamespace(text=json.dumps(result), usage={})

    instance.context = AsyncMock(
        return_value=({"skill": {"content": "日报SKILL"}}, SimpleNamespace(complete=complete))
    )
    # 强制两批后合并，检验真实循环而不是仅初始输入。
    calls = 0

    def groups(nodes, _budget):
        nonlocal calls
        calls += 1
        return [[node] for node in nodes] if calls == 1 else [nodes]

    monkeypatch.setattr(module, "batches", groups)

    class PublishReached(Exception):
        pass

    async def boundary(*_args):
        if not weight_changed:
            raise PublishReached

    monkeypatch.setattr(module, "owned", boundary)
    monkeypatch.setattr(module, "lock_day", AsyncMock())
    with pytest.raises(AIError if weight_changed else PublishReached) as error:
        await instance.daily(SimpleNamespace(id=uuid4()), {"report_date": "2026-12-08"})
    if weight_changed:
        assert str(error.value) == "REPORT_INPUT_CHANGED"
    assert len(requests) == 3
    assert [request["final"] for request in requests] == [False, False, True]
    assert requests[-1]["inputs"][0]["source_weights"] == {"N1": 1}
    assert requests[-1]["inputs"][1]["source_weights"] == {"N2": 10}
    assert queue.progress.call_args.args[1]["completed"][0]["source_weights"] == {
        ids[0]: 1,
        ids[1]: 10,
    }
    for call in queue.progress.call_args_list:
        for node in call.args[1]["completed"]:
            assert set(node["source_weights"]) == set(node["analysis_ids"])


@pytest.mark.parametrize("terminal_status", ["succeeded", "failed", "cancelled"])
async def test_restored_weight_schedules_new_generation_but_not_same_generation_retry(
    monkeypatch, terminal_status
):
    from app.ai import service as module

    day = date(2026, 12, 8)
    start, _ = day_window(day)
    monkeypatch.setattr(module, "utcnow", lambda: datetime(2026, 12, 9, 6, tzinfo=UTC))
    pin = {"config_hash": "fixed-config", "skill_hash": "fixed-skill"}
    original = [{"analysis_id": str(uuid4()), "source_weight": 5, "source_weight_version": 0}]
    changed = [{**original[0], "source_weight": 10, "source_weight_version": 1}]
    restored = [{**original[0], "source_weight_version": 2}]
    data = module.daily_payload(day, pin)

    def key(snapshot):
        return "daily:" + digest([data, snapshot])

    jobs = {
        key(original): SimpleNamespace(id=uuid4(), status="succeeded"),
        key(changed): SimpleNamespace(id=uuid4(), status="succeeded"),
    }
    coverage = Coverage(
        enabled_sources=["cls"],
        scanned_sources=["cls"],
        pending_details=0,
        restricted_articles=0,
        missing_analyses=0,
    )
    monkeypatch.setattr(module, "report_inputs", AsyncMock(return_value=(coverage, restored, [])))

    async def scalar(statement):
        sql = str(statement)
        if "FROM source_states" in sql:
            return start
        if "FROM daily_reports" in sql:
            return SimpleNamespace(input_hash=digest(changed))
        if "FROM jobs" in sql:
            keys = statement.compile().params["dedupe_key_1"]
            return next((jobs[k] for k in keys if k in jobs), None)
        raise AssertionError(sql)

    session = SimpleNamespace(scalar=scalar, scalars=AsyncMock(), execute=AsyncMock())

    @asynccontextmanager
    async def opened():
        yield session

    async def enqueue(kind, payload, dedupe_key, *, session):
        assert kind == "build_daily_report" and payload == {**data, "input_hash": digest(restored)}
        if dedupe_key not in jobs:
            jobs[dedupe_key] = SimpleNamespace(id=uuid4(), status="queued")
        return jobs[dedupe_key].id

    resources = SimpleNamespace(sessions=SimpleNamespace(begin=opened))
    queue = SimpleNamespace(enqueue=AsyncMock(side_effect=enqueue))
    service = AIService(resources, queue)
    service.credentials = SimpleNamespace(
        current=AsyncMock(
            side_effect=lambda purpose, **_: None if purpose == "realtime" else {"enabled": True}
        ),
        pin=AsyncMock(return_value=pin),
    )
    await service.tick()
    assert len(jobs) == 3 and key(restored) not in [key(original), key(changed)]
    assert queue.enqueue.await_count == 1
    new_job = jobs[key(restored)]
    # 手工生成命中新代次，而非返回旧权重5的已完成任务。
    manual = await module.enqueue_daily(resources, queue, session, day, pinned=pin)
    assert manual == new_job.id and manual != jobs[key(original)].id
    queue.enqueue.reset_mock()
    new_job.status = terminal_status
    await service.tick()
    queue.enqueue.assert_not_awaited()
    assert len(jobs) == 3


@pytest.mark.parametrize("status", ["succeeded", "failed", "cancelled"])
async def test_filtered_late_arrival_only_restores_successful_report(monkeypatch, status):
    from app.ai import service as module
    from app.api.errors import ApiError

    day = date(2026, 12, 8)
    start, _ = day_window(day)
    monkeypatch.setattr(module, "utcnow", lambda: datetime(2026, 12, 9, 6, tzinfo=UTC))
    pin = {"config_hash": "a" * 64, "skill_hash": "b" * 64}
    key = str(uuid4())
    snapshot = [{"analysis_id": key}]
    job = SimpleNamespace(id=uuid4(), status=status)
    item = {"text": "事实", "analysis_ids": [key]}
    report = SimpleNamespace(
        is_current=False,
        input_snapshot=snapshot,
        result={
            "title": "日报",
            "overview": "概要",
            "risks": [],
            "sections": [{"heading": "市场", "items": [item]}],
        },
    )
    coverage = Coverage(
        enabled_sources=["cls"],
        scanned_sources=["cls"],
        pending_details=0,
        restricted_articles=0,
        missing_analyses=0,
        filtered=1,
    )
    monkeypatch.setattr(module, "report_inputs", AsyncMock(return_value=(coverage, snapshot, [])))

    async def scalar(statement):
        sql = str(statement)
        if "min(" in sql:
            return start
        if "FROM jobs" in sql:
            return job
        assert "FROM daily_reports" in sql
        if "FOR UPDATE" in sql:
            assert "daily_reports.input_hash =" in sql and "daily_reports.config_hash =" in sql
            assert "daily_reports.skill_hash =" in sql
            return report
        return None

    session = SimpleNamespace(scalar=scalar, scalars=AsyncMock(), execute=AsyncMock())

    @asynccontextmanager
    async def opened():
        yield session

    queue = SimpleNamespace(enqueue=AsyncMock())
    resources = SimpleNamespace(sessions=SimpleNamespace(begin=opened))
    service = AIService(resources, queue)
    service.credentials = SimpleNamespace(
        current=AsyncMock(
            side_effect=lambda purpose, **_: None if purpose == "realtime" else {"enabled": True}
        ),
        pin=AsyncMock(return_value=pin),
    )
    await service.tick()
    assert report.is_current == (status == "succeeded")
    if report.is_current:
        assert report.coverage["filtered"] == 1
    report.is_current = False
    assert await module.enqueue_daily(resources, queue, session, day, pinned=pin) == job.id
    assert report.is_current == (status == "succeeded")
    queue.enqueue.assert_not_awaited()
    if status != "succeeded":
        return

    report.is_current = False
    coverage.missing_analyses = 1
    assert await module.enqueue_daily(resources, queue, session, day, snapshot, pinned=pin) is None
    assert not report.is_current
    coverage.missing_analyses = 0
    item["analysis_ids"] = [str(uuid4())]
    await service.tick()
    with pytest.raises(ApiError):
        await module.enqueue_daily(resources, queue, session, day, pinned=pin)
    assert not report.is_current
    queue.enqueue.assert_not_awaited()
