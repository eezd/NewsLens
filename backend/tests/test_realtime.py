from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects.postgresql import dialect

import app.crawling.realtime as module
from app.crawling.adapters import Article, Listing, WallstreetAdapter
from app.crawling.coverage import completed_ranges
from app.crawling.service import CrawlService
from app.crawling.store import CrawlStore, content_hash
from app.crawling.transport import CrawlError

NOW = datetime(2026, 12, 11, 8, tzinfo=UTC)
START = NOW - timedelta(days=40)


def article(index, when=NOW):
    return Article(str(index), f"https://wallstreetcn.com/articles/{index}", "标题", when)


def setup(monkeypatch, pages, checkpoint=None, detail=None, discarded=()):
    state = SimpleNamespace(backfill_start_at=START, incremental_checkpoint=checkpoint or {})
    writes = []

    async def save(items, checkpoint, *args, **kwargs):
        state.incremental_checkpoint = deepcopy(checkpoint)
        writes.append((deepcopy(items), deepcopy(checkpoint), kwargs))

    store = SimpleNamespace(
        save=save, error=AsyncMock(), discarded_ids=AsyncMock(return_value=set(discarded))
    )
    adapter = SimpleNamespace(
        listing=AsyncMock(side_effect=pages),
        detail=AsyncMock(side_effect=detail or (lambda h, b, a: a)),
    )

    @asynccontextmanager
    async def runtime(*_):
        yield adapter, None, None

    service = SimpleNamespace(runtime=runtime)
    monkeypatch.setattr(module, "utcnow", lambda: NOW)
    return service, store, state, adapter, writes


async def collect(service, store, state, cycle=None):
    return await module.collect_realtime(
        service,
        None,
        {
            "source": "wallstreetcn",
            "cycle_id": cycle or uuid4().hex,
        },
        store,
        state,
    )


async def test_first_window_baseline_and_later_poll_prove_only_new_interval(monkeypatch):
    service, store, state, adapter, writes = setup(
        monkeypatch,
        [
            Listing([article(1, NOW - timedelta(minutes=2))], "next"),
            Listing(
                [article(2, NOW + timedelta(seconds=1)), article(1, NOW - timedelta(minutes=2))],
                "next",
            ),
            Listing([article(0, NOW - timedelta(days=1))], "next2"),
        ],
    )
    assert (await collect(service, store, state))["listing_coverage"] == "baseline"
    assert adapter.listing.await_count == 1
    assert completed_ranges(state.incremental_checkpoint) == []
    monkeypatch.setattr(module, "utcnow", lambda: NOW + timedelta(minutes=1))
    assert (await collect(service, store, state))["listing_coverage"] == "complete"
    assert [c.args[2] for c in adapter.listing.call_args_list] == [None, None, "next"]
    assert completed_ranges(writes[-1][1]) == [(NOW, NOW + timedelta(minutes=1))]
    assert writes[-1][1]["high_water"] != START.isoformat()


async def test_legacy_incomplete_incremental_does_not_continue_historical_cursor(monkeypatch):
    service, store, state, adapter, writes = setup(
        monkeypatch,
        [Listing([article(1)], 2)],
        {
            "cursor": 99,
            "page_hashes": ["old"],
            "high_water": START.isoformat(),
            "complete": False,
        },
    )
    await collect(service, store, state)
    adapter.listing.assert_awaited_once_with(None, None, None)
    assert writes[-1][1]["cycle_done"]
    assert completed_ranges(writes[-1][1]) == []


async def test_same_second_does_not_stop_early_and_three_pages_yield_continuation(monkeypatch):
    checkpoint = {"realtime_version": 1, "high_water": NOW.isoformat(), "coverage_ranges": []}
    service, store, state, adapter, writes = setup(
        monkeypatch,
        [
            Listing([article(1)], 2),
            Listing([article(2)], 3),
            Listing([article(3)], 4),
            Listing([article(4, NOW - timedelta(seconds=1))], 5),
        ],
        checkpoint,
    )
    cycle = uuid4().hex
    assert (await collect(service, store, state, cycle))["listing_coverage"] == "continued"
    assert writes[-1][2] == {"continuation": True}
    assert writes[-1][1]["cursor"] == 4 and not writes[-1][1]["cycle_done"]
    assert (await collect(service, store, state, cycle))["listing_coverage"] == "complete"
    assert adapter.listing.call_args_list[-1].args[2] == 4


@pytest.mark.parametrize("empty_tail", [True, False])
async def test_window_exhaustion_records_gap_then_next_cycle_starts_at_home(
    monkeypatch, empty_tail
):
    checkpoint = {"realtime_version": 1, "high_water": START.isoformat(), "coverage_ranges": []}
    pages = [Listing([article(1)], 2, exhausted=not empty_tail)]
    if empty_tail:
        pages.append(Listing([], 3, exhausted=True))
    pages.append(Listing([article(2, NOW - timedelta(minutes=1))], 2))
    service, store, state, adapter, writes = setup(monkeypatch, pages, checkpoint)
    with pytest.raises(CrawlError, match="HISTORY_WINDOW_EXHAUSTED"):
        await collect(service, store, state)
    assert completed_ranges(state.incremental_checkpoint) == []
    assert state.incremental_checkpoint["coverage_gaps"] == [[START.isoformat(), NOW.isoformat()]]
    monkeypatch.setattr(module, "utcnow", lambda: NOW + timedelta(minutes=1))
    await collect(service, store, state)
    assert adapter.listing.call_args_list[-1].args[2] is None
    assert completed_ranges(state.incremental_checkpoint) == [(NOW, NOW + timedelta(minutes=1))]
    assert state.incremental_checkpoint["coverage_gaps"] == [[START.isoformat(), NOW.isoformat()]]


@pytest.mark.parametrize("failure", ["UPSTREAM_UNAVAILABLE", "NETWORK_ERROR", "RATE_LIMITED"])
async def test_single_server_error_stays_pending_without_blocking_other_articles(
    monkeypatch, failure
):
    def detail(http, browser, item):
        if item.source_item_id == "1":
            raise CrawlError(failure)
        item.body, item.status = "完整正文", "ready"
        return item

    service, store, state, adapter, writes = setup(
        monkeypatch,
        [Listing([article(1), article(2), article(3)], 2)],
        detail=detail,
        discarded=["3"],
    )
    if failure == "UPSTREAM_UNAVAILABLE":
        await collect(service, store, state)
        assert [a.status for a in writes[-1][0]] == ["pending", "ready"]
        assert writes[-1][0][0].error == failure
        assert writes[-1][1]["cycle_done"]
        assert adapter.detail.await_count == 2
    else:
        with pytest.raises(CrawlError, match=failure):
            await collect(service, store, state)
        assert adapter.detail.await_count == 1
        assert not writes[-1][1].get("cycle_done")


async def test_empty_retry_skips_unavailable_rows_and_saves_later_full_text(monkeypatch):
    def detail(http, browser, item):
        if item.source_item_id == "1":
            raise CrawlError("EMPTY_DETAIL")
        if item.source_item_id == "2":
            raise CrawlError("ACCESS_RESTRICTED")
        item.status, item.body = "ready", "正文"
        return item

    service, store, state, _, writes = setup(monkeypatch, [], detail=detail)
    store.state = AsyncMock(return_value=state)
    monkeypatch.setattr("app.crawling.service.CrawlStore", lambda *_: store)
    rows = [
        SimpleNamespace(
            source_item_id=str(i),
            canonical_url="https://www.cls.cn/",
            title="标题",
            published_at=NOW,
        )
        for i in (1, 2, 3)
    ]
    query = AsyncMock(return_value=SimpleNamespace(all=lambda: rows))

    @asynccontextmanager
    async def sessions():
        yield SimpleNamespace(scalars=query)

    service.resources, service.queue = SimpleNamespace(sessions=sessions), None
    result = await CrawlService.details(service, None, {"source": "cls", "empty_only": True})
    assert result["retried"] == 3
    sql = str(
        query.await_args.args[0].compile(dialect=dialect(), compile_kwargs={"literal_binds": True})
    )
    assert "EMPTY_DETAIL" in sql and "LIMIT 20" in sql and "empty_retries" in sql
    items, checkpoint, _ = writes[0]
    assert checkpoint is None
    assert [item.status for item in items] == ["pending", "restricted", "ready"]
    assert items[0].error == "EMPTY_DETAIL" and items[2].body == "正文"


@pytest.mark.parametrize(
    "automatic,confirmed,expected", [(True, False, 2), (True, True, 3), (False, True, 2)]
)
async def test_store_preserves_prior_empty_retries(monkeypatch, automatic, confirmed, expected):
    item = article(1)
    item.error = "EMPTY_DETAIL"
    item.count_empty_retry = confirmed
    existing = SimpleNamespace(
        content_status="pending",
        content_hash=content_hash(item),
        raw_payload={"error": "EMPTY_DETAIL", "empty_retries": 2},
    )
    session = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: existing)),
        flush=AsyncMock(),
    )

    @asynccontextmanager
    async def begin():
        yield session

    lease = SimpleNamespace(kind="crawl_details", payload={"empty_only": automatic})
    resources = SimpleNamespace(sessions=SimpleNamespace(begin=begin))
    store = CrawlStore(resources, None, lease, "wallstreetcn")
    monkeypatch.setattr(
        store, "locked", AsyncMock(return_value=(SimpleNamespace(), SimpleNamespace()))
    )
    await store.save([item], None, START)
    assert existing.raw_payload["empty_retries"] == expected


async def test_empty_retry_network_error_does_not_consume_empty_budget(monkeypatch):
    def detail(http, browser, item):
        raise CrawlError("NETWORK_ERROR")

    service, store, state, _, writes = setup(monkeypatch, [], detail=detail)
    store.state = AsyncMock(return_value=state)
    monkeypatch.setattr("app.crawling.service.CrawlStore", lambda *_: store)
    rows = [
        SimpleNamespace(
            source_item_id="1",
            canonical_url="https://www.cls.cn/",
            title="标题",
            published_at=NOW,
        )
    ]
    query = AsyncMock(return_value=SimpleNamespace(all=lambda: rows))

    @asynccontextmanager
    async def sessions():
        yield SimpleNamespace(scalars=query)

    service.resources, service.queue = SimpleNamespace(sessions=sessions), None
    with pytest.raises(CrawlError, match="NETWORK_ERROR"):
        await CrawlService.details(service, None, {"source": "cls", "empty_only": True})
    item = writes[0][0][0]
    assert item.error == "EMPTY_DETAIL" and not item.count_empty_retry


async def test_empty_first_window_never_fakes_baseline(monkeypatch):
    service, store, state, adapter, writes = setup(monkeypatch, [Listing([], None, exhausted=True)])
    with pytest.raises(CrawlError, match="EMPTY_REALTIME_LISTING"):
        await collect(service, store, state)
    assert writes == []


async def test_scheduler_checks_enabled_active_and_recent_jobs_before_enqueue(monkeypatch):
    statements = []
    states = [
        SimpleNamespace(source=s, backfill_start_at=NOW) for s in ("wallstreetcn", "cls", "jin10")
    ]

    async def scalars(statement):
        statements.append(statement)
        return states

    scalar_checks = 0

    async def scalar(statement):
        nonlocal scalar_checks
        statements.append(statement)
        scalar_checks += 1
        if scalar_checks in (2, 4, 6):
            return None
        return None if scalar_checks == 1 else uuid4()

    @asynccontextmanager
    async def begin():
        yield SimpleNamespace(scalars=scalars, scalar=scalar)

    resources = SimpleNamespace(sessions=SimpleNamespace(begin=begin))
    queue = SimpleNamespace(enqueue=AsyncMock())
    monkeypatch.setattr(module, "utcnow", lambda: NOW)
    await module.RealtimeScheduler(resources, queue).tick()
    assert queue.enqueue.await_count == 1
    incremental = queue.enqueue.await_args.args[0]
    assert incremental == "crawl_incremental"
    assert queue.enqueue.await_args.args[1]["source"] == "wallstreetcn"
    assert "start_at" not in queue.enqueue.await_args.args[1]
    sql = [
        str(s.compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
        for s in statements
    ]
    assert "enabled IS true" in sql[0] and "SKIP LOCKED" in sql[0]
    assert "enqueued_at >" in sql[1] and "waiting_human" in sql[1]
    assert all("crawl_backfill" not in s for s in sql)


async def test_scheduler_checks_empty_retry_while_incremental_is_active(monkeypatch):
    statements = []
    state = SimpleNamespace(source="cls", backfill_start_at=NOW)

    async def scalars(statement):
        statements.append(statement)
        return [state]

    async def scalar(statement):
        statements.append(statement)
        return uuid4()

    @asynccontextmanager
    async def begin():
        yield SimpleNamespace(scalars=scalars, scalar=scalar)

    resources = SimpleNamespace(sessions=SimpleNamespace(begin=begin))
    queue = SimpleNamespace(enqueue=AsyncMock())
    monkeypatch.setattr(module, "utcnow", lambda: NOW)
    await module.RealtimeScheduler(resources, queue).tick()
    assert queue.enqueue.await_count == 1
    assert queue.enqueue.await_args.args[:2] == (
        "crawl_details",
        {"source": "cls", "empty_only": True},
    )
    sql = str(statements[2].compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
    assert "EMPTY_DETAIL" in sql and "empty_retries" in sql


@pytest.mark.parametrize("flag", ["is_need_pay", "is_priced", "is_trial", "unshow_content_short"])
async def test_wscn_api_preview_is_not_fulltext(flag):
    row = {
        "id": 1,
        "title": "标题",
        "content": "预览内容",
        **dict.fromkeys(["is_need_pay", "is_priced", "is_trial", "unshow_content_short"], False),
    }
    row[flag] = True
    http = SimpleNamespace(json=AsyncMock(return_value={"code": 20000, "data": row}))
    item = await WallstreetAdapter().detail(http, None, article(1))
    assert item.status == "restricted" and item.body is None
    assert item.paid == (flag != "unshow_content_short")


async def test_wscn_api_rejection_is_not_deletion():
    http = SimpleNamespace(json=AsyncMock(return_value={"code": 60327}))
    with pytest.raises(CrawlError, match="DETAIL_REJECTED"):
        await WallstreetAdapter().detail(http, None, article(1))


async def test_backfill_server_failure_still_scans_later_article(monkeypatch, fake_resources):
    import app.crawling.service as service_module

    def detail(http, browser, item):
        if item.source_item_id == "1":
            raise CrawlError("UPSTREAM_UNAVAILABLE")
        item.status, item.body = "ready", "完整正文"
        return item

    service, store, state, adapter, writes = setup(
        monkeypatch, [Listing([article(1, START), article(2, START)], 2)], detail=detail
    )
    store.historical, store.column = True, "backfill_checkpoint"
    state.backfill_checkpoint = {}
    store.state = AsyncMock(return_value=state)
    monkeypatch.setattr(service_module, "CrawlStore", lambda *_: store)
    crawler = CrawlService(fake_resources, None)
    monkeypatch.setattr(crawler, "runtime", service.runtime)
    result = await crawler.run(
        SimpleNamespace(kind="crawl_backfill"),
        {"source": "wallstreetcn", "start_at": START.isoformat()},
    )
    assert result["listing_coverage"] == "complete"
    assert [a.status for a in writes[-1][0]] == ["pending", "ready"]
    assert adapter.detail.await_count == 2
    assert writes[-1][1]["pending_details"] == 1
