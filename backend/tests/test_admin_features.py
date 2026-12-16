import json
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from app.ai.config import AIError, CredentialStore
from app.ai.service import AIService
from app.ai.skill_store import RollbackSkill, SaveSkill, SkillStore
from app.ai.skills import NewsAnalysisResult, NewsAnalysisResultV2, ReadableNewsAnalysisResult
from app.api.errors import ApiError
from app.core.time import utcnow
from app.db.models import AppSetting, Job, NewsAnalysis, NewsArticle
from app.services.admin_queries import coverage_dto, job_dto, news_dto, news_query
from app.services.public import report_dto
from app.services.reports import Coverage
from app.services.source_settings import SourceSettings, update_source
from tests.test_auth import login

RESULT = {
    "title": "标题",
    "summary": "摘要",
    "key_points": [],
    "impact": [],
    "uncertainties": [],
    "tags": [],
}


class MemorySession:
    """仅验证版本算法；不替代 PostgreSQL 事务/锁的集成验证。"""

    def __init__(self):
        self.rows = {}
        self.execute = AsyncMock()

    async def get(self, _model, key, **_kwargs):
        return self.rows.get(key)

    def add(self, row):
        self.rows[row.key] = row

    def expire_all(self):
        pass

    async def scalars(self, _statement):
        return SimpleNamespace(all=lambda: [row for key, row in self.rows.items() if ":v" in key])


async def test_skill_versions_builtin_save_conflict_diff_rollback_and_delete():
    session = MemorySession()
    store = SkillStore(session)
    builtin = await store.current("realtime")
    assert builtin["revision"] == 0 and builtin["created_at"] is None
    assert session.rows == {}  # GET 不写入内置版本。
    first = await store.save(
        "realtime", SaveSkill(content="第一版\n", change_note="首次", expected_revision=0), "admin"
    )
    assert first["revision"] == 1 and len(first["hash"]) == 64
    assert (await store.version("realtime", 0)) == builtin
    with pytest.raises(ApiError, match="其他操作更新"):
        await store.save(
            "realtime",
            SaveSkill(content="冲突", change_note="旧页面", expected_revision=0),
            "admin",
        )
    with pytest.raises(ApiError, match="内容未变化"):
        await store.save(
            "realtime",
            SaveSkill(content="第一版\n", change_note="重复", expected_revision=1),
            "admin",
        )
    diff = await store.diff("realtime", 0, 1)
    assert "--- v0" in diff["diff"] and "+第一版" in diff["diff"]
    reverted = await store.rollback(
        "realtime",
        RollbackSkill(target_revision=0, expected_revision=1, change_note="回滚"),
        "admin",
    )
    assert reverted["revision"] == 2 and reverted["rollback_from"] == 0
    assert reverted["content"] == builtin["content"]
    assert (await store.versions("realtime", 1, 1))["total"] == 3
    assert (await store.versions("realtime", 1, 1))["items"][0]["is_current"]
    await store.delete("realtime", 1)
    assert (await store.version("realtime", 1))["deleted_at"]
    with pytest.raises(ApiError, match="已删除"):
        await store.rollback(
            "realtime",
            RollbackSkill(target_revision=1, expected_revision=2, change_note="不允许"),
            "admin",
        )
    for revision in (0, 2):
        with pytest.raises(ApiError, match="不能删除"):
            await store.delete("realtime", revision)


@pytest.mark.parametrize(
    "body",
    [
        {"content": " ", "change_note": "说明", "expected_revision": 0},
        {"content": "内容", "change_note": " ", "expected_revision": 0},
        {"content": "内容", "change_note": "说明", "expected_revision": True},
        {"content": "a" * 20001, "change_note": "说明", "expected_revision": 0},
    ],
)
def test_skill_input_contract(body):
    with pytest.raises(ValidationError):
        SaveSkill.model_validate(body)


@pytest.mark.parametrize("value", [True, 0, 11, "5", 3.1, None])
def test_v2_requires_strict_importance(value):
    with pytest.raises(ValidationError):
        NewsAnalysisResultV2.model_validate({**RESULT, "importance": value, "category": "markets"})


def test_analysis_old_and_new_contracts_are_distinct():
    assert NewsAnalysisResult.model_validate(RESULT).summary == "摘要"
    assert ReadableNewsAnalysisResult.model_validate(RESULT).importance is None
    assert ReadableNewsAnalysisResult.model_validate(RESULT).category is None
    valid = {**RESULT, "importance": 8, "category": "policy"}
    assert NewsAnalysisResultV2.model_validate(valid).importance == 8
    with pytest.raises(ValidationError):
        NewsAnalysisResult.model_validate(valid)
    with pytest.raises(ValidationError):
        ReadableNewsAnalysisResult.model_validate({**RESULT, "category": "made-up"})


async def test_pin_skill_change_keeps_existing_snapshot_and_adds_v3(fake_resources):
    session = MemorySession()
    session.rows["ai:realtime"] = AppSetting(
        key="ai:realtime",
        value={
            "enabled": True,
            "verified_at": "2026-12-01T00:00:00Z",
            "config_hash": "a" * 64,
        },
    )
    store = CredentialStore(fake_resources)
    first = await store.pin("realtime", session)
    first_insert = session.execute.call_args.args[0]
    values = first_insert.compile(dialect=postgresql.dialect()).params["value"]
    assert values["analysis_schema_version"] == 4
    old_content = values["skill"]["content"]
    await SkillStore(session).save(
        "realtime", SaveSkill(content="新规则", change_note="修改", expected_revision=0), "admin"
    )
    second = await store.pin("realtime", session)
    assert first["config_hash"] != second["config_hash"]
    assert values["skill"]["content"] == old_content
    assert session.rows["ai:realtime"].value["enabled"]


@pytest.mark.parametrize(
    "body", [{}, {"enabled": None}, {"enabled": "false"}, {"backfill_start_at": "2026-12-01"}]
)
def test_source_patch_rejects_ambiguous_inputs(body):
    with pytest.raises(ValidationError):
        SourceSettings.model_validate(body)


async def test_source_noop_does_not_reset_and_active_job_blocks():
    start = utcnow() - timedelta(days=1)
    row = SimpleNamespace(
        source="cls",
        enabled=True,
        backfill_start_at=start,
        incremental_checkpoint={"page": 2},
        backfill_checkpoint={"page": 3},
    )
    session = SimpleNamespace(scalar=AsyncMock(return_value=uuid4()), flush=AsyncMock())
    await update_source(session, row, SourceSettings(enabled=True, backfill_start_at=start))
    assert row.incremental_checkpoint == {"page": 2}
    session.scalar.assert_not_awaited()
    # 自动轮询期间仍允许立即停用，且不取消任务或重置断点。
    await update_source(session, row, SourceSettings(enabled=False))
    assert not row.enabled
    assert row.incremental_checkpoint == {"page": 2}
    session.scalar.assert_not_awaited()
    with pytest.raises(ApiError, match="未结束"):
        await update_source(
            session, row, SourceSettings(backfill_start_at=start - timedelta(days=1))
        )
    session.scalar.return_value = None
    await update_source(session, row, SourceSettings(backfill_start_at=start - timedelta(days=1)))
    assert row.incremental_checkpoint == {} and row.backfill_checkpoint == {}
    realtime_checkpoint = {
        "realtime_version": 1,
        "high_water": start.isoformat(),
        "coverage_ranges": [],
    }
    row.incremental_checkpoint = realtime_checkpoint.copy()
    await update_source(session, row, SourceSettings(backfill_start_at=start - timedelta(days=2)))
    assert row.incremental_checkpoint == realtime_checkpoint
    assert row.backfill_checkpoint == {}


def test_no_sources_never_complete():
    assert not Coverage(
        enabled_sources=[],
        scanned_sources=[],
        pending_details=0,
        restricted_articles=0,
        missing_analyses=0,
    ).complete


def make_job(status="running", kind="build_daily_report", progress=None):
    return Job(
        id=uuid4(),
        kind=kind,
        payload={"report_date": "2026-12-08"},
        status=status,
        priority=100,
        attempts=1,
        enqueued_at=utcnow(),
        progress=progress or {},
    )


def test_job_progress_never_invents_percent_or_exposes_model_text():
    data = job_dto(make_job(progress={"nodes": [{"secret": "full model text"}], "completed": []}))
    assert data["display_progress"]["percent"] is None
    assert "full model text" not in str(data)
    assert data["actions"]["cancel"] and not data["actions"]["retry"]
    assert job_dto(make_job(status="failed"))["actions"]["retry"]
    assert not job_dto(make_job(status="cancelled"))["actions"]["retry"]
    assert not job_dto(make_job(status="failed", kind="crawl_backfill"))["actions"]["retry"]
    real = job_dto(make_job(progress={"completed_count": 2, "total_count": 4}))
    assert real["display_progress"]["percent"] == 50


def test_news_query_is_revision_scoped_and_dto_whitelisted():
    query, _ = news_query()
    sql = str(query.compile(dialect=postgresql.dialect()))
    assert "news_analyses.news_revision = news_articles.revision" in sql
    assert "jobs.enqueued_at DESC" in sql
    article = NewsArticle(
        id=uuid4(),
        title="原文",
        source="cls",
        revision=2,
        canonical_url="https://www.cls.cn/detail/1",
        body_text="正文",
        raw_payload={"cookie": "DO_NOT_LEAK"},
        content_status="ready",
        published_at=utcnow(),
        fetched_at=utcnow(),
    )
    analysis = NewsAnalysis(id=uuid4(), result=RESULT, generated_at=utcnow())
    item = news_dto(article, analysis, None, "analysed")
    assert item["importance"] is None and item["body_length"] == 2
    assert "body_text" not in item and "DO_NOT_LEAK" not in str(item)


async def test_coverage_no_sources_and_not_due_have_explicit_blockers(monkeypatch):
    async def inputs(_session, _day):
        return (
            Coverage(
                enabled_sources=[],
                scanned_sources=[],
                pending_details=0,
                restricted_articles=0,
                missing_analyses=0,
            ),
            [],
            [],
        )

    monkeypatch.setattr("app.services.admin_queries.report_inputs", inputs)
    session = SimpleNamespace(get=AsyncMock(return_value=None))
    data = await coverage_dto(session, utcnow().date() + timedelta(days=1))
    assert not data["due"] and not data["can_generate"] and not data["complete"]
    assert "没有启用的来源" in data["blockers"]
    assert "没有可汇总的分析" in data["blockers"]


def test_report_dto_accepts_actual_snapshot_objects():
    from app.db.models import DailyReport

    analysis_id = uuid4()
    report = DailyReport(
        id=uuid4(),
        report_date=utcnow().date(),
        revision=1,
        input_snapshot=[
            {"analysis_id": str(analysis_id), "news_id": str(uuid4()), "news_revision": 1}
        ],
        result={
            "title": "日报",
            "overview": "概述",
            "sections": [
                {"heading": "市场", "items": [{"text": "摘要", "analysis_ids": [str(analysis_id)]}]}
            ],
            "risks": [],
        },
    )
    assert report_dto(report)["result"]["title"] == "日报"


@pytest.mark.parametrize("schema_version", [None, 2])
async def test_queued_analysis_uses_its_snapshot_schema_not_current_skill(
    monkeypatch, schema_version
):
    article = SimpleNamespace(
        id=uuid4(),
        revision=1,
        raw_payload={},
        content_status="ready",
        body_text="正文",
        title="原文",
        source="cls",
        published_at=utcnow(),
    )
    session = SimpleNamespace(
        get=AsyncMock(
            side_effect=lambda model, _key: (
                article if model is NewsArticle else SimpleNamespace(value={"weight": 8})
            )
        ),
        scalar=AsyncMock(return_value=None),
    )

    @asynccontextmanager
    async def opened():
        yield session

    class Sessions:
        def __call__(self):
            return opened()

        def begin(self):
            return opened()

    class PublishReached(Exception):
        pass

    async def publish_boundary(_session, _lease):
        raise PublishReached

    monkeypatch.setattr("app.ai.service.owned", publish_boundary)
    service = AIService(
        SimpleNamespace(sessions=Sessions()), SimpleNamespace(progress=AsyncMock(return_value=True))
    )
    value = {"skill": {"content": "旧任务完整规则"}}
    result = RESULT
    if schema_version:
        value["analysis_schema_version"] = schema_version
        result = {**RESULT, "importance": 6, "category": "markets"}
    complete = AsyncMock(return_value=SimpleNamespace(text=json.dumps(result), usage={}))
    service.context = AsyncMock(return_value=(value, SimpleNamespace(complete=complete)))
    payload = {
        "news_id": str(article.id),
        "news_revision": 1,
        "skill_hash": "a" * 64,
        "config_hash": "b" * 64,
    }
    with pytest.raises(PublishReached):
        await service.analyze(None, payload)
    system = complete.call_args.args[0]
    assert json.loads(complete.call_args.args[1])["source_weight"] == 8
    assert "不代表事实可信度" in system
    assert system.startswith("旧任务完整规则")
    assert ("importance" in system) == bool(schema_version)
    if schema_version:
        complete.return_value.text = json.dumps(RESULT)
        with pytest.raises(AIError, match="ANALYSIS_SCHEMA_INVALID"):
            await service.analyze(None, payload)


async def test_new_admin_routes_require_auth_and_qwen_error_is_safe(client):
    for path in ("/admin/news", "/admin/reports", "/admin/skills/realtime"):
        response = await client.get("/api/v1" + path)
        assert response.status_code == 401
    response, _ = await login(client)
    headers = {"Authorization": "Bearer " + response.json()["data"]["token"]}
    response = await client.put(
        "/api/v1/admin/ai/settings/realtime",
        headers=headers,
        json={
            "protocol": "openai_responses",
            "base_url": "https://example.com/v1",
            "model_id": "qwen3.5:2b-q4_K_M",
            "reasoning_effort": "off",
            "api_key": "DO_NOT_LEAK",
        },
    )
    assert response.status_code == 422 and "仅允许 OpenAI Chat" in response.json()["message"]
    assert "DO_NOT_LEAK" not in response.text
