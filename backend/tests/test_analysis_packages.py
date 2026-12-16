import json
from contextlib import asynccontextmanager
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.ai.packages import (
    daily_eligible,
    event_key,
    event_nodes,
    group_packages,
    low_weight,
    weighted_importance,
)
from app.ai.service import AIService, encode, report_inputs
from app.ai.skills import NewsAnalysisResultV3, NewsAnalysisResultV4, load_skill
from app.core.time import day_window
from app.db.models import NewsArticle
from app.services.public import analysis_groups, current_analyses, event_dto


def result(**changes):
    return {
        "title": "央行降息",
        "summary": "央行下调政策利率25个基点。",
        "key_points": ["利率为1.5%"],
        "impact": [],
        "uncertainties": [],
        "tags": ["利率"],
        "importance": 8,
        "content_importance": 6,
        "category": "policy",
        "keywords": ["央行", "降息", "政策利率"],
        "event": {"subject": "央行", "action": "下调", "object": "政策利率", "time": "2026-12-11"},
        **changes,
    }


def package(**changes):
    return {
        "analysis_id": str(uuid4()),
        "source": "cls",
        "source_weight": 8,
        "published_at": "2026-12-11T08:00:00+08:00",
        "result": result(),
        **changes,
    }


def test_same_event_group_preserves_members_and_conflicting_numbers():
    a, b = (
        package(),
        package(source="jin10", result=result(key_points=["利率为15%", "利率为-1.5%"])),
    )
    nodes = event_nodes([a, b])
    assert len(nodes) == 1
    assert set(nodes[0]["analysis_ids"]) == {a["analysis_id"], b["analysis_id"]}
    assert nodes[0]["summaries"] == [a["result"]["summary"]]
    assert [f["text"] for f in nodes[0]["facts"]] == ["利率为1.5%", "利率为15%", "利率为-1.5%"]
    assert nodes[0]["facts"][0]["analysis_ids"] == [a["analysis_id"]]


def test_fact_dedup_preserves_units_case_and_internal_spaces():
    left = package(result=result(summary="1MW", key_points=["1Gb/s", "AB C"]))
    right = package(result=result(summary="1mW", key_points=["1GB/s", "A BC", " 1Gb/s "]))
    (node,) = event_nodes([left, right])
    assert node["summaries"] == ["1MW", "1mW"]
    assert [f["text"] for f in node["facts"]] == ["1Gb/s", "AB C", "1GB/s", "A BC"]
    assert node["facts"][0]["analysis_ids"] == node["analysis_ids"]
    assert [p["summary_index"] for p in node["packages"]] == [0, 1]


def test_topic_alone_unknown_time_and_other_date_do_not_merge():
    a = package()
    rows = [a] + [
        package(result=result(event={**a["result"]["event"], **change}))
        for change in (
            {"time": ""},
            {"time": "未知"},
            {"time": "2026-11-11"},
            {"object": "存款利率"},
        )
    ]
    assert len(group_packages(rows)) == len(rows)


def test_duplicates_reduce_daily_input_without_losing_references():
    rows = [package() for _ in range(4)]
    nodes = event_nodes(rows)
    assert len(nodes) == 1 and len(nodes[0]["analysis_ids"]) == 4
    assert len(encode(nodes)) < len(encode(rows))
    assert len(nodes[0]["facts"][0]["analysis_ids"]) == 4


@pytest.mark.parametrize(
    "score,hidden", [(1, True), (4, True), (5, False), (10, False), (None, False)]
)
def test_quality_gate(score, hidden):
    assert low_weight(result(importance=score)) is hidden


async def test_public_query_filters_before_rss_limit_and_by_id():
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(all=lambda: [])))
    await current_analyses(session, analysis_id=uuid4(), limit=100)
    sql = str(session.execute.call_args.args[0].compile(dialect=postgresql.dialect()))
    assert "coalesce" in sql and sql.index("coalesce") < sql.index("LIMIT")
    assert "news_analyses.id =" in sql


@pytest.mark.parametrize("score,content", [(4, 6), (5, 4), (8, 2)])
async def test_low_weight_is_completed_but_absent_from_daily_snapshot(monkeypatch, score, content):
    from app.ai import service

    start, end = day_window(date(2026, 12, 11))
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
        id=uuid4(), result=result(importance=score, content_importance=content)
    )
    query = AsyncMock(return_value=[(analysis, article)])
    monkeypatch.setattr(service, "current_analyses", query)
    session = SimpleNamespace(
        get=AsyncMock(return_value=None),
        scalars=AsyncMock(
            side_effect=[
                SimpleNamespace(all=lambda: [state]),
                SimpleNamespace(all=lambda: [article]),
            ]
        ),
    )
    coverage, snapshot, inputs = await report_inputs(session, date(2026, 12, 11))
    assert coverage.complete and coverage.missing_analyses == 0
    assert coverage.filtered == 1
    assert snapshot == inputs == []
    assert query.call_args.kwargs["include_low_weight"] is True


@pytest.mark.parametrize("filtered", [None, 0, 2])
async def test_report_counters_distinguish_live_totals_from_published_snapshot(
    monkeypatch, filtered
):
    from app.services import admin_queries as admin
    from app.services.reports import Coverage

    day = date(2026, 12, 8)
    live = Coverage(
        enabled_sources=["cls"],
        scanned_sources=["cls"],
        pending_details=1,
        restricted_articles=0,
        missing_analyses=1,
        filtered=1,
    )
    monkeypatch.setattr(admin, "report_inputs", AsyncMock(return_value=(live, [{}], [])))
    report = SimpleNamespace(
        id=uuid4(),
        revision=1,
        published_at=day_window(day)[0],
        result={"title": "日报"},
        input_snapshot=[{}],
        coverage=live.model_copy(
            update={"pending_details": 0, "missing_analyses": 0, "filtered": filtered}
        ).model_dump(exclude_none=True),
    )
    session = SimpleNamespace(
        get=AsyncMock(return_value=None), scalar=AsyncMock(side_effect=[report, None])
    )
    coverage = await admin.coverage_dto(session, day)
    assert (
        coverage["articles"],
        coverage["analyses"],
        coverage["selected"],
        coverage["filtered"],
    ) == (3, 2, 1, 1)
    page = await admin.reports_page(session, 1, 1, day, day)
    saved = page["items"][0]["coverage"]
    assert saved["selected"] == 1 and saved["filtered"] == filtered
    assert saved["analyses"] == saved["articles"] == (None if filtered is None else filtered + 1)


@pytest.mark.parametrize(
    "content,weight,expected",
    [(1, 1, 1), (2, 8, 3), (4, 8, 5), (5, 8, 6), (6, 8, 6), (10, 1, 8), (10, 10, 10)],
)
def test_weighted_score_and_distinct_daily_gate(content, weight, expected):
    assert weighted_importance(content, weight) == expected
    scored = result(content_importance=content, importance=expected)
    assert low_weight(scored) == (expected <= 4)
    assert daily_eligible(scored) == (expected > 4 and content > 4)


def test_legacy_daily_gate_does_not_invent_a_content_score():
    assert daily_eligible({}) and daily_eligible({"importance": 5})
    assert not daily_eligible({"importance": 4})


def test_v4_stage_and_keyword_contract_keeps_v3_compatible():
    example = json.loads(load_skill("news-analysis").content.strip().splitlines()[-1])
    NewsAnalysisResultV4.model_validate(example)
    legacy = result(keywords=list("甲乙丙丁戊己庚辛"))
    NewsAnalysisResultV3.model_validate(legacy)
    with pytest.raises(ValueError, match="stage"):
        NewsAnalysisResultV4.model_validate(result())
    for stage in ("confirmed", "forecast", "planned", "rumor", "denied", "unknown"):
        example["event"]["stage"] = stage
        NewsAnalysisResultV4.model_validate(example)
    with pytest.raises(ValueError, match="keywords"):
        NewsAnalysisResultV4.model_validate({**example, "keywords": list("甲乙丙丁戊己庚")})


@pytest.mark.parametrize("version,invalid", [(3, 0), (4, 0), (4, 1), (4, 2), (3, 1)])
async def test_recomputes_weighted_score_before_persistence(monkeypatch, version, invalid, caplog):
    from app.ai import service as module

    start, _ = day_window(date(2026, 12, 11))
    article = SimpleNamespace(
        id=uuid4(),
        revision=1,
        source="cls",
        title="正文标题",
        body_text="原文",
        published_at=start,
        raw_payload={},
        content_status="ready",
    )
    inserted = []

    async def scalar(statement):
        if getattr(statement, "is_insert", False):
            inserted.append(statement.compile(dialect=postgresql.dialect()).params)
            return uuid4()
        return None

    async def get(model, key, **kwargs):
        return article if model is NewsArticle else SimpleNamespace(value={"weight": 8})

    session = SimpleNamespace(get=get, scalar=scalar, execute=AsyncMock())

    @asynccontextmanager
    async def opened():
        yield session

    class Sessions:
        __call__ = staticmethod(opened)
        begin = staticmethod(opened)

    instance = AIService(
        SimpleNamespace(sessions=Sessions()), SimpleNamespace(progress=AsyncMock(return_value=True))
    )
    output = result(importance=2, content_importance=3)
    if version == 4:
        output["event"]["stage"] = "confirmed"
    instance.context = AsyncMock(
        return_value=(
            {
                "analysis_schema_version": version,
                "skill": {"content": "测试"},
                "config": {"model_id": "test", "reasoning_effort": "off"},
            },
            SimpleNamespace(
                complete=AsyncMock(return_value=SimpleNamespace(text=json.dumps(output), usage={}))
            ),
        )
    )
    monkeypatch.setattr(module, "owned", AsyncMock())
    client = instance.context.return_value[1]
    client.complete.side_effect = [
        SimpleNamespace(
            text=json.dumps({**output, "keywords": ["private-input"]}), usage={"input_tokens": 5}
        )
    ] * invalid + [SimpleNamespace(text=json.dumps(output), usage={"input_tokens": 8})]
    pending = instance.analyze(
        None,
        {
            "news_id": str(article.id),
            "news_revision": 1,
            "skill_hash": "a" * 64,
            "config_hash": "b" * 64,
        },
    )
    if invalid == 2 or (invalid and version == 3):
        with pytest.raises(module.AIError, match="ANALYSIS_SCHEMA_INVALID"):
            await pending
        assert client.complete.await_count == invalid and not inserted
        assert "private-input" not in caplog.text
        return
    await pending
    assert inserted[0]["usage"] == {"input_tokens": 8 + 5 * invalid}
    if invalid:
        assert "keywords" in caplog.text and "private-input" not in caplog.text
        assert "private-input" not in client.complete.call_args.args[0]
    assert inserted[0]["result"]["importance"] == 4
    assert inserted[0]["result"]["content_importance"] == 3
    assert inserted[0]["result"]["event"] == output["event"]
    call = instance.context.return_value[1].complete.call_args
    assert ("3–6" in call.args[0]) == (version == 4)
    assert (call.kwargs["budget"].tokens, call.kwargs["budget"].seconds) == (4096, 120)
    model_input = json.loads(call.args[1])
    assert "published_at" not in model_input
    assert model_input["body"] == article.body_text


def event_package(subject, action, obj, when, summary):
    event = dict(subject=subject, action=action, object=obj, time=when)
    return package(result=result(event=event, summary=summary))


def test_only_confirmed_events_merge_in_daily_and_public_groups():
    def decision(summary, stage=None):
        row = event_package("美联储", "加息", "利率决议", "12-09", summary)
        if stage:
            row["result"]["event"]["stage"] = stage
        return row

    actual = decision("美联储加息25个基点。", "confirmed")
    outlook = decision("美联储加息25个基点，官员预计通胀回落。")
    uncertain = [
        decision("美联储加息25个基点。", stage)
        for stage in ("forecast", "planned", "rumor", "denied", "unknown")
    ]
    uncertain.extend(
        [
            decision("市场押注美联储加息25个基点。"),
            decision("美联储尚未加息25个基点。", "confirmed"),
        ]
    )
    rows = [actual, outlook, *uncertain]
    assert group_packages(rows) == [[actual, outlook], *[[r] for r in uncertain]]
    keys = [event_key(r["result"], r["analysis_id"]) for r in rows]
    assert keys[0] == keys[1] and len(set(keys)) == len(rows) - 1


def test_daily_rate_decision_matches_explicit_time_zone_not_forecast_or_other_decisions():
    local = event_package("美联储", "加息", "12月利率决议", "12-09", "美联储加息25BP。")
    beijing = event_package(
        "美联储",
        "调整",
        "联邦基金利率目标区间",
        "12-10",
        "北京时间12月10日凌晨，美联储将利率上调25个基点。",
    )
    beijing["source"] = "jin10"
    beijing["result"]["uncertainties"] = ["后续路径存在分歧"]
    separate = [
        event_package("美联储", "加息", "12月利率决议", "12-09", "预计美联储加息25BP。"),
        event_package(
            "美联储", "加息", "12月利率决议", "12-09", "12月9日，市场预计美联储加息25BP。"
        ),
        event_package("美联储", "加息", "12月利率决议", "12-10", "美联储加息25BP。"),
        event_package("美联储", "加息", "12月利率决议", "12-09", "美联储加息50BP。"),
        event_package("美联储", "降息", "12月利率决议", "12-09", "美联储降息25BP。"),
    ]
    nodes = event_nodes([local, *separate, beijing])
    assert len(nodes) == len(separate) + 1
    first = nodes[0]
    assert first["analysis_ids"] == [local["analysis_id"], beijing["analysis_id"]]
    member = first["packages"][1]
    assert member["event"] == beijing["result"]["event"]
    assert first["summaries"][member["summary_index"]] == beijing["result"]["summary"]
    assert member["uncertainties"] == ["后续路径存在分歧"]


def test_statistics_and_earnings_need_same_period_and_stage():
    a = event_package(
        "美国劳工部", "公布", "美国11月CPI数据", "", "美国劳工部公布，11月CPI符合预期。"
    )
    b = event_package("美国劳工统计局", "发布", "11月消费者价格指数报告", "", "11月CPI同比增长。")
    other = event_package("美国劳工部", "公布", "10月CPI数据", "", "上月CPI。")
    preview = event_package("美国劳工部", "公布", "美国11月CPI数据", "", "美国即将公布11月CPI。")
    report = event_package("甲公司", "发布", "2026财年第四财季及全年财报", "", "营收高于预期。")
    same = event_package("甲公司", "披露", "2026财年第四季度及全年业绩", "", "公司公布业绩。")
    call = event_package("甲公司", "召开", "2026财年第四季度业绩电话会", "", "公司召开电话会。")
    assert group_packages([a, b, other, preview, report, same, call]) == [
        [a, b],
        [other],
        [preview],
        [report, same],
        [call],
    ]


def test_oversize_aggregate_splits_with_all_sources_and_references():
    rows = [package() for _ in range(5)]
    nodes = event_nodes(rows, fits=lambda node: len(node["packages"]) <= 2)
    assert [len(n["packages"]) for n in nodes] == [2, 1, 2]
    assert [i for n in nodes for i in n["analysis_ids"]] == [p["analysis_id"] for p in rows]
    for n in nodes:
        assert n["facts"][0]["analysis_ids"] == n["analysis_ids"] == list(n["source_weights"])


def test_public_event_includes_each_source_and_package():
    start, _ = day_window(date(2026, 12, 11))
    pairs = [
        (
            SimpleNamespace(id=uuid4(), result=result(), generated_at=start),
            SimpleNamespace(
                source=source, canonical_url="https://example.com/article", published_at=start
            ),
        )
        for source in ("cls", "jin10")
    ]
    groups = analysis_groups(pairs)
    assert len(groups) == 1
    dto = event_dto(groups[0])
    assert {item["source"] for item in dto["packages"]} == {"cls", "jin10"}
    assert len(dto["result"]["key_points"]) == 1
