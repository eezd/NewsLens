from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects.postgresql import dialect

from app.ai.service import AIService, report_inputs
from app.crawling.coverage import completed_ranges, merge_ranges
from app.services.public import current_analyses


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows


@pytest.mark.parametrize("gap,expected", [(False, ["cls"]), (True, [])])
async def test_daily_accepts_union_but_not_gaps(monkeypatch, gap, expected):
    start = datetime(2026, 12, 8, 16, tzinfo=UTC)
    middle = start + timedelta(hours=12)
    end = start + timedelta(days=1)
    state = SimpleNamespace(
        source="cls",
        backfill_start_at=start - timedelta(days=30),
        backfill_checkpoint={
            "complete": True,
            "oldest_at": (start - timedelta(days=30)).isoformat(),
            "scanned_at": middle.isoformat(),
        },
        incremental_checkpoint={
            "complete": True,
            "oldest_at": (
                middle + timedelta(hours=1) if gap else middle - timedelta(hours=1)
            ).isoformat(),
            "scanned_at": (end + timedelta(hours=8)).isoformat(),
        },
    )
    session = SimpleNamespace(scalars=AsyncMock(side_effect=[Rows([state]), Rows([])]))
    monkeypatch.setattr("app.ai.service.current_analyses", AsyncMock(return_value=[]))
    coverage, _, _ = await report_inputs(session, date(2026, 12, 9))
    assert coverage.scanned_sources == expected


def test_only_proven_completed_intervals_survive_failed_or_partial_scan():
    a, b, c = (datetime(2026, 12, day, tzinfo=UTC) for day in (1, 2, 3))
    legacy = {"complete": True, "oldest_at": a.isoformat(), "scanned_at": b.isoformat()}
    assert completed_ranges(legacy) == [(a, b)]
    assert not completed_ranges({**legacy, "error": "HISTORY_GAP"})
    assert not completed_ranges({**legacy, "complete": False})
    proven = {
        "coverage_ranges": [[a.isoformat(), b.isoformat()]],
        "complete": False,
        "error": "NETWORK_ERROR",
        "scanned_at": c.isoformat(),
    }
    assert completed_ranges(proven) == [(a, b)]
    assert merge_ranges([*completed_ranges(proven), (b, c)]) == [(a, c)]
    assert not completed_ranges({"coverage_ranges": [["invalid", c.isoformat()]]})


@pytest.mark.parametrize("fail", [False, True])
async def test_incremental_run_preserves_previous_completed_coverage(
    fake_resources, monkeypatch, fail
):
    import app.crawling.service as module
    from app.crawling.adapters import Article
    from app.crawling.transport import CrawlError

    start = datetime(2026, 11, 1, tzinfo=UTC)
    middle = datetime(2026, 12, 9, 4, tzinfo=UTC)
    now = middle + timedelta(days=1)
    state = SimpleNamespace(
        backfill_start_at=start,
        login_state="authenticated",
        incremental_checkpoint={
            "complete": True,
            "oldest_at": start.isoformat(),
            "scanned_at": middle.isoformat(),
            "high_water": middle.isoformat(),
        },
    )
    saved = []

    class Store:
        historical = False
        column = "incremental_checkpoint"

        def __init__(self, *args):
            pass

        async def discarded_ids(self, articles):
            return set()

        async def state(self):
            return state

        async def save(self, articles, checkpoint, *args, **kwargs):
            saved.append(checkpoint)

        async def error(self, *args):
            pass

    class Browser:
        def __init__(self, *args):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    item = Article(
        "synthetic", "https://wallstreetcn.com/articles/1", "title", middle - timedelta(hours=1)
    )
    adapter = SimpleNamespace(
        listing=AsyncMock(
            return_value=SimpleNamespace(
                articles=[item], exhausted=False, cursor="next", history_supported=True
            )
        ),
        detail=AsyncMock(side_effect=CrawlError("NETWORK_ERROR"))
        if fail
        else AsyncMock(return_value=item),
    )
    monkeypatch.setattr(module, "CrawlStore", Store)
    monkeypatch.setattr(module, "BrowserRuntime", Browser)
    monkeypatch.setitem(module.ADAPTERS, "wallstreetcn", adapter)
    monkeypatch.setattr("app.crawling.realtime.utcnow", lambda: now)
    service = module.CrawlService(fake_resources, None)
    monkeypatch.setattr(service, "limiter", lambda *args: None)
    if fail:
        with pytest.raises(CrawlError, match="NETWORK_ERROR"):
            await service.run(SimpleNamespace(kind="crawl_incremental"), {"source": "wallstreetcn"})
        assert completed_ranges(saved[-1]) == [(start, middle)]
        assert saved[-1]["error"] == "NETWORK_ERROR"
    else:
        await service.run(SimpleNamespace(kind="crawl_incremental"), {"source": "wallstreetcn"})
        assert completed_ranges(saved[-1]) == [(start, now)]
        assert saved[-1]["oldest_at"] == item.published_at.isoformat()


async def test_rss_selection_is_bounded_before_materializing_articles():
    captured = []
    expected = [(SimpleNamespace(id=uuid4()), SimpleNamespace(id=uuid4()))]

    async def execute(statement):
        captured.append(statement)
        return Rows(expected)

    session = SimpleNamespace(
        execute=execute, scalars=AsyncMock(side_effect=AssertionError("must not load all IDs"))
    )
    assert await current_analyses(session, limit=100) == expected
    sql = str(captured[0].compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
    assert "JOIN news_articles" in sql and "LIMIT 100" in sql
    assert "news_analyses.news_revision = news_articles.revision" in sql
    assert "news_articles.content_status = 'ready'" in sql
    assert " IN (" not in sql


async def test_realtime_tick_filters_attempted_snapshot_before_limit(monkeypatch):
    captured = []

    async def scalars(statement):
        captured.append(statement)
        return Rows([])

    session = SimpleNamespace(scalars=scalars)

    @asynccontextmanager
    async def begin():
        yield session

    resources = SimpleNamespace(sessions=SimpleNamespace(begin=begin))
    service = AIService(resources, None)
    pin = {"config_hash": "a" * 64, "skill_hash": "b" * 64}
    service.credentials = SimpleNamespace(
        current=AsyncMock(side_effect=[{"enabled": True}, None]),
        pin=AsyncMock(return_value=pin),
        activated=lambda _: datetime(2026, 12, 1, tzinfo=UTC),
    )
    await service.tick()
    sql = str(captured[0].compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
    assert "NOT (EXISTS (SELECT jobs.id" in sql
    assert "jobs.kind = 'analyze_news'" in sql and "jobs.status" not in sql
    assert "config_hash" in sql and "skill_hash" in sql
    assert "news_revision" in sql and "LIMIT 100" in sql


async def test_daily_failed_jobs_do_not_consume_new_work_budget(monkeypatch):
    import app.ai.service as module
    from app.services.reports import Coverage

    first = date(2026, 11, 1)
    pin = {"config_hash": "a" * 64, "skill_hash": "b" * 64}
    calls = []
    current_day = first

    async def scalar(statement):
        sql = str(statement)
        if "min(" in sql:
            return datetime(2026, 10, 31, 16, tzinfo=UTC)
        if "FROM jobs" in sql:
            keys = next(iter(statement.compile().params.values()))
            assert len(keys) == 2  # 历史标志改变不能自动重试失败快照。
            return (
                SimpleNamespace(id=uuid4(), status="failed")
                if current_day >= first + timedelta(days=8)
                else None
            )
        return None

    async def inputs(session, day):
        nonlocal current_day
        current_day = day
        return (
            Coverage(
                enabled_sources=["cls"],
                scanned_sources=["cls"],
                pending_details=0,
                restricted_articles=0,
                missing_analyses=0,
            ),
            [{"analysis_id": str(day)}],
            [],
        )

    async def enqueue(*args, **kwargs):
        calls.append(args[3])
        return uuid4()

    previous = [first + timedelta(days=i) for i in range(16)]
    session = SimpleNamespace(scalar=scalar, scalars=AsyncMock(return_value=previous))

    @asynccontextmanager
    async def begin():
        yield session

    service = AIService(SimpleNamespace(sessions=SimpleNamespace(begin=begin)), None)
    service.credentials = SimpleNamespace(
        current=AsyncMock(side_effect=[None, {"enabled": True}]), pin=AsyncMock(return_value=pin)
    )
    monkeypatch.setattr(module, "utcnow", lambda: datetime(2026, 12, 10, tzinfo=UTC))
    monkeypatch.setattr(module, "report_inputs", inputs)
    monkeypatch.setattr(module, "enqueue_daily", enqueue)
    await service.tick()
    assert calls == [first + timedelta(days=i) for i in reversed(range(8))]
