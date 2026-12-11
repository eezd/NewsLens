import io
import json
import logging
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from alembic.config import Config
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from alembic import command
from app.ai.skills import DailyReportResult, load_skill
from app.api.errors import ApiError
from app.api.schemas import BackfillSettings
from app.core.config import Settings
from app.core.logging import JsonFormatter
from app.core.security import hash_password, verify_password
from app.core.time import day_window, report_due_at
from app.db.models import Base, Job, NewsAnalysis, NewsArticle
from app.services.jobs import JobQueue
from app.services.public import analysis_dto
from app.services.reports import Coverage, require_publishable


def test_password_hash_and_config_are_strict(settings):
    assert verify_password("correct password", settings.admin_password_hash.get_secret_value())
    assert not verify_password("wrong", settings.admin_password_hash.get_secret_value())
    assert hash_password("same") != hash_password("same")
    values = settings.model_dump()
    for field, invalid in [
        ("redis_url", "redis://:SECRET@localhost/0"),
        ("redis_url", "redis://:SECRET@localhost/14?db=0"),
        ("database_url", "postgresql+asyncpg://u:SECRET@localhost/postgres"),
        ("database_url", "postgresql+asyncpg://u:SECRET@localhost/newslens?database=postgres"),
        ("database_url", "postgresql+asyncpg://u:SECRET@localhost/newslens_test?database="),
        (
            "database_url",
            "postgresql+asyncpg://u:SECRET@localhost/newslens?database=newslens&database=postgres",
        ),
        ("trusted_proxy_ip", "203.0.113.1"),
        ("admin_password_hash", "SECRET"),
    ]:
        with pytest.raises(ValidationError) as error:
            Settings(_env_file=None, **{**values, field: invalid})
        assert "SECRET" not in str(error.value)


def test_time_windows_and_backfill_validation():
    start, end = day_window(date(2026, 12, 1))
    assert start == datetime(2026, 11, 30, 16, tzinfo=UTC)
    assert end == datetime(2026, 12, 1, 16, tzinfo=UTC)
    assert report_due_at(date(2026, 11, 30)) == datetime(2026, 12, 1, 0, tzinfo=UTC)
    for value in ["2026-11-01T00:00:00", "2999-01-01T00:00:00+08:00"]:
        with pytest.raises(ValidationError):
            BackfillSettings(start_at=value)


def test_skills_are_stable_nonempty_and_refs_are_checked(tmp_path):
    for name in ("news-analysis", "daily-report"):
        assert load_skill(name) == load_skill(name)
        assert len(load_skill(name).hash) == 64
    (tmp_path / "news-analysis").mkdir()
    (tmp_path / "news-analysis" / "SKILL.md").write_text("  ")
    with pytest.raises(ValueError, match="不能为空"):
        load_skill("news-analysis", tmp_path)
    a, b = uuid4(), uuid4()
    report = DailyReportResult(
        title="日报",
        overview="概览",
        risks=[],
        sections=[
            {
                "heading": "栏目",
                "items": [{"text": "摘要", "analysis_ids": [a]}],
            }
        ],
    )
    assert report.validate_references({a}) == {a}
    with pytest.raises(ValueError, match="不属于"):
        report.validate_references({b})
    with pytest.raises(ValueError, match="未覆盖"):
        report.validate_references({a, b})


def test_report_completeness_and_snapshot_gate():
    coverage = Coverage(
        enabled_sources=["cls", "jin10"],
        scanned_sources=["cls"],
        pending_details=0,
        restricted_articles=0,
        missing_analyses=0,
    )
    a = uuid4()
    with pytest.raises(ValueError, match="不完整"):
        require_publishable(coverage, {a}, {a})
    coverage.scanned_sources.append("jin10")
    require_publishable(coverage, {a}, {a})
    for field in ("pending_details", "restricted_articles", "missing_analyses"):
        blocked = coverage.model_copy(update={field: 1})
        assert not blocked.complete
    with pytest.raises(ValueError, match="已变化"):
        require_publishable(coverage, {a}, {uuid4()})
    with pytest.raises(ValueError, match="无可汇总"):
        require_publishable(coverage, set(), set())


def test_metadata_and_offline_migration_have_no_foreign_keys():
    assert len(Base.metadata.tables) == 6
    assert not any(table.foreign_keys for table in Base.metadata.tables.values())
    output = io.StringIO()
    config = Config("alembic.ini", output_buffer=output)
    command.upgrade(config, "head", sql=True)
    sql = output.getvalue()
    assert sql.count("CREATE TABLE") == 7  # 六张业务表 + Alembic 版本表。
    assert "FOREIGN KEY" not in sql and "REFERENCES" not in sql
    assert "DROP TABLE" not in sql and "TRUNCATE" not in sql
    query = select(Job).with_for_update(skip_locked=True)
    assert "FOR UPDATE SKIP LOCKED" in str(query.compile(dialect=postgresql.dialect()))


async def test_unimplemented_handlers_cannot_enqueue():
    with pytest.raises(ApiError) as error:
        await JobQueue(None, {}).enqueue("crawl_incremental", {"source": "cls"}, "test")
    assert error.value.code == "FEATURE_NOT_READY"


@pytest.mark.parametrize("url", ["javascript:alert(1)", "https://user:pass@example.com/"])
def test_public_analysis_rejects_unsafe_source_links(url):
    with pytest.raises(ValueError):
        analysis_dto(NewsAnalysis(), NewsArticle(canonical_url=url))


def test_structured_log_does_not_dump_extra_or_exceptions():
    record = logging.LogRecord("newslens", logging.ERROR, "", 0, "请求处理失败", (), None)
    record.password = "DO_NOT_LEAK"
    record.error_type = "ConnectionError"
    value = JsonFormatter().format(record)
    assert "DO_NOT_LEAK" not in value
    assert json.loads(value)["error_type"] == "ConnectionError"
