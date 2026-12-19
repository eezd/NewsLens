import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.ai.config import AIError
from app.ai.report_batch import generate_batch
from app.services import admin_queries
from app.services.public import visible_report
from app.services.reports import Coverage, require_publishable


def available():
    return Coverage(
        selection="available",
        enabled_sources=["cls"],
        scanned_sources=[],
        pending_details=1,
        restricted_articles=1,
        missing_analyses=3,
    )


async def test_gaps_are_diagnostic_and_only_selected_analyses_are_required(monkeypatch):
    coverage = available()
    key = uuid4()
    snapshot = [{"analysis_id": str(key)}]
    monkeypatch.setattr(
        admin_queries, "report_inputs", AsyncMock(return_value=(coverage, snapshot, []))
    )
    session = SimpleNamespace(
        get=AsyncMock(return_value=SimpleNamespace(value={"enabled": True, "verified_at": "ok"}))
    )
    dto = await admin_queries.coverage_dto(session, date(2020, 1, 2))
    assert not dto["complete"] and dto["can_generate"] and not dto["blockers"]
    assert dto["articles"] == 4 and dto["selected"] == 1
    require_publishable(coverage, {key}, {key})
    report = SimpleNamespace(
        status="published",
        is_current=True,
        published_at=True,
        input_snapshot=snapshot,
        coverage=coverage.model_dump(),
    )
    assert visible_report(report)
    del report.coverage["selection"]
    assert not visible_report(report)
    with pytest.raises(ValueError, match="无可汇总"):
        require_publishable(coverage, set(), set())
    with pytest.raises(ValueError, match="输入已变化"):
        require_publishable(coverage, {key}, {uuid4()})
    coverage.enabled_sources = []
    with pytest.raises(ValueError, match="未启用来源"):
        require_publishable(coverage, {key}, {key})


def completion(ids):
    item = {"text": "不应反馈模型原文", "analysis_ids": ids}
    report = {
        "title": "标题",
        "overview": "摘要",
        "risks": [],
        "sections": [{"heading": "市场", "items": [item]}],
    }
    return SimpleNamespace(text=json.dumps(report, ensure_ascii=False), usage={"input_tokens": 1})


async def test_short_ids_restore_every_reference_and_repair_missing_once():
    first, second = uuid4(), uuid4()
    group = [
        {
            "analysis_ids": [str(first), str(second)],
            "source_weights": {str(first): 3, str(second): 9},
            "members": [{"analysis_id": str(first), "text": str(second)}],
        }
    ]
    renew = AsyncMock(return_value=True)
    client = SimpleNamespace(
        complete=AsyncMock(side_effect=[completion(["N1"]), completion(["N2", "N1"])])
    )
    usage = []
    result = await generate_batch(client, "日报", date.today(), group, True, None, usage, renew)
    assert result.sections[0].items[0].analysis_ids == [second, first]
    renew.assert_awaited_once()
    assert len(usage) == 2
    request, correction = client.complete.await_args_list
    assert request.args[1] == correction.args[1]
    assert "遗漏的编号 N2" in correction.args[0] and "不应反馈模型原文" not in correction.args[0]
    node = json.loads(request.args[1])["inputs"][0]
    assert node["members"] == [{"analysis_id": "N1", "text": str(second)}]
    assert node["source_weights"] == {"N1": 3, "N2": 9}
    assert group[0]["analysis_ids"] == [str(first), str(second)]


async def test_final_only_supplements_missing_refs_with_their_own_published_summaries():
    first, second, unrelated = uuid4(), uuid4(), uuid4()
    group = [{"analysis_ids": [str(first), str(second)]}]
    summaries = {str(first): "已引用", str(second): "原有摘要", str(unrelated): "未入选"}
    client = SimpleNamespace(complete=AsyncMock(return_value=completion(["N1"])))
    renew = AsyncMock()
    result = await generate_batch(
        client, "日报", date.today(), group, True, None, [], renew, summaries=summaries
    )
    assert result.sections[0].items[0].analysis_ids == [first]
    assert result.sections[1].heading == "补充简讯"
    assert len(result.sections[1].items) == 1
    item = result.sections[1].items[0]
    assert item.text == "原有摘要" and item.analysis_ids == [second]
    result.validate_references({first, second})
    renew.assert_not_awaited()
    for final, ids in ((False, ["N1"]), (True, ["N1", "N999"])):
        client.complete.return_value = completion(ids)
        with pytest.raises(AIError, match="REPORT_SCHEMA_OR_REFERENCES_INVALID"):
            await generate_batch(
                client, "日报", date.today(), group, final, None, [], renew, summaries=summaries
            )


@pytest.mark.parametrize("renewed", [True, False])
async def test_invalid_report_never_publishes_or_retries_after_lease_loss(renewed):
    client = SimpleNamespace(
        complete=AsyncMock(side_effect=[completion(["N99"]), SimpleNamespace(text="{", usage={})])
    )
    with pytest.raises(
        AIError, match="REPORT_SCHEMA_OR_REFERENCES_INVALID" if renewed else "LEASE_LOST"
    ):
        await generate_batch(
            client,
            "日报",
            date.today(),
            [{"analysis_ids": [str(uuid4())]}],
            True,
            None,
            [],
            AsyncMock(return_value=renewed),
        )
    assert client.complete.await_count == (2 if renewed else 1)
