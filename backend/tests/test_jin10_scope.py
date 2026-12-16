from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import dialect

import app.crawling.service as crawling
from app.ai.service import enqueue_analysis
from app.crawling.adapters import Article, Jin10Adapter
from app.crawling.store import CrawlStore
from app.db.models import NewsArticle
from app.services.news_scope import in_news_scope, news_scope_clause


def listing_row(**extra):
    return {
        "id": 12,
        "type": "news",
        "title": "Fixture",
        "display_datetime": "2026-11-01T08:00:00+08:00",
        **extra,
    }


@pytest.mark.parametrize(
    "marker",
    [
        {"vip": 1},
        {"elite_vip": 1},
        {"super_vip": 1},
        {"plus": 1},
        {"access": {"has_products": True, "products": []}},
        {"vip": 0, "access": {"has_products": False, "products": ["plus"]}},
    ],
)
async def test_paid_listing_never_requests_detail_even_with_credentials(marker):
    client = SimpleNamespace(
        listing=AsyncMock(
            return_value={
                "page": 1,
                "page_size": 20,
                "total": 1,
                "top_articles": [],
                "list": [listing_row(**marker)],
            }
        ),
        detail=AsyncMock(side_effect=AssertionError("付费内容不得请求正文")),
    )
    adapter = Jin10Adapter(client)
    page = await adapter.listing(None, None)
    assert len(page.articles) == 1  # 列表元数据仍用于覆盖判定，不把全付费页变成空页。
    article = await adapter.detail(None, None, page.articles[0])
    client.detail.assert_not_awaited()
    assert article.status == "restricted" and article.body is None
    assert article.error == "PAID_CONTENT_EXCLUDED"
    assert article.raw["products_required"] is True


@pytest.mark.parametrize(
    "source,raw,expected",
    [
        ("jin10", {"products_required": True}, False),
        ("jin10", {"products": ["vip", "super_vip"]}, False),
        ("jin10", {"products": ["plus"]}, False),
        ("jin10", {"products_required": False, "products": ["plus"]}, False),
        ("jin10", {"products": []}, True),
        ("jin10", {"more": True, "error": "ENTITLEMENT_UNVERIFIED"}, True),
        ("jin10", {}, True),
        ("cls", {"products_required": True}, True),
        ("cls", {"isFree": False}, False),
        ("cls", {"error": "ACCESS_RESTRICTED"}, True),
        ("wallstreetcn", {"is_paid": True}, False),
        ("wallstreetcn", {"error": "PAID_CONTENT"}, False),
        ("wallstreetcn", {"is_paid": "false"}, True),
    ],
)
async def test_scope_and_enqueue_skip_only_explicit_paid(source, raw, expected):
    article = SimpleNamespace(
        source=source, raw_payload=raw, content_status="ready", body_text="正文"
    )
    assert in_news_scope(article) is expected
    if not expected:
        queue = SimpleNamespace(enqueue=AsyncMock())
        assert await enqueue_analysis(None, queue, None, article) is None
        queue.enqueue.assert_not_awaited()


def test_scope_sql_handles_old_products_and_new_marker_before_limit():
    sql = str(
        select(NewsArticle)
        .where(news_scope_clause())
        .limit(20)
        .compile(dialect=dialect(), compile_kwargs={"literal_binds": True})
    )
    assert "jin10" in sql and "products_required" in sql
    assert "products" in sql and "jsonb_typeof" in sql and "coalesce" in sql
    assert sql.index("products_required") < sql.index("LIMIT 20")


async def test_all_paid_pages_advance_to_floor_without_missing_detail_blocker(monkeypatch):
    start = datetime(2026, 11, 1, tzinfo=UTC)
    state = SimpleNamespace(backfill_start_at=start, backfill_checkpoint={})
    saved = []

    class Store:
        historical = True
        column = "backfill_checkpoint"

        def __init__(self, *args):
            pass

        async def discarded_ids(self, articles):
            return set()

        async def state(self):
            return state

        async def save(self, articles, checkpoint, *args, **kwargs):
            saved.append((articles, checkpoint))

        async def error(self, *args):
            raise AssertionError("全付费列表页仍能证明时间覆盖")

    async def listing(page):
        when = start + timedelta(days=2 - page)
        return {
            "page": page,
            "page_size": 20,
            "total": 40,
            "top_articles": [],
            "list": [
                listing_row(id=page * 20 + n, display_datetime=when.isoformat(), vip=1)
                for n in range(20)
            ],
        }

    client = SimpleNamespace(
        listing=listing,
        detail=AsyncMock(side_effect=AssertionError("付费内容不得请求正文")),
    )

    @asynccontextmanager
    async def runtime(*args):
        yield Jin10Adapter(client), None, None

    monkeypatch.setattr(crawling, "CrawlStore", Store)
    service = crawling.CrawlService(None, None)
    monkeypatch.setattr(service, "runtime", runtime)
    result = await service.run(
        SimpleNamespace(kind="crawl_backfill"),
        {"source": "jin10", "start_at": start.isoformat()},
    )
    assert result["listing_coverage"] == "complete"
    assert len(saved) == 2
    assert saved[-1][1]["complete"] is True
    assert saved[-1][1]["coverage_ranges"]
    assert all(cp["pending_details"] == 0 and cp["skipped_paid"] == 20 for _, cp in saved)
    client.detail.assert_not_awaited()


async def test_existing_paid_body_and_analysis_are_deleted():
    start = datetime(2026, 11, 1, tzinfo=UTC)
    existing = SimpleNamespace(
        id=uuid4(),
        published_at=start,
        source="jin10",
        raw_payload={"products": ["plus"]},
        body_text="已保存的旧正文",
        content_status="ready",
        content_hash="a" * 64,
        revision=3,
    )
    session = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: existing)),
        delete=AsyncMock(),
        flush=AsyncMock(),
    )

    @asynccontextmanager
    async def begin():
        yield session

    resources = SimpleNamespace(sessions=SimpleNamespace(begin=begin))
    store = CrawlStore(resources, None, SimpleNamespace(kind="crawl_backfill"), "jin10")
    store.locked = AsyncMock(return_value=(SimpleNamespace(), SimpleNamespace()))
    article = Article(
        "12",
        "https://xnews.jin10.com/details/12",
        "Fixture",
        start,
        status="restricted",
        error="PAID_CONTENT_EXCLUDED",
        raw={"products_required": True},
    )
    await store.save([article], None, start)
    session.delete.assert_awaited_once_with(existing)
    assert any(
        "DELETE FROM news_analyses" in str(call.args[0]) for call in session.execute.await_args_list
    )


async def test_paid_marker_skips_detail_only_for_matching_source():
    from app.crawling.store import paid_key

    session = SimpleNamespace(scalars=AsyncMock(side_effect=[[paid_key("cls", "12")], []]))

    @asynccontextmanager
    async def opened():
        yield session

    store = CrawlStore(
        SimpleNamespace(sessions=opened), None, SimpleNamespace(kind="crawl_backfill"), "cls"
    )
    assert await store.discarded_ids(
        [SimpleNamespace(source_item_id="12"), SimpleNamespace(source_item_id="13")]
    ) == {"12"}
    assert paid_key("cls", "12") != paid_key("jin10", "12")


async def test_listed_paid_markers_skip_http_for_both_sources():
    from app.crawling.adapters import ClsAdapter, WallstreetAdapter

    row = {"id": 12, "title": "Title", "ctime": 1700000000, "isFree": False}
    browser = SimpleNamespace(cls_listing=AsyncMock(return_value=[row]))
    wall_row = {"id": 12, "title": "Title", "display_time": 1700000000, "is_priced": True}
    data = {"items": [{"resource_type": "article", "resource": wall_row}], "item_count": 1}
    http = SimpleNamespace(json=AsyncMock(return_value={"code": 20000, "data": data}))
    for adapter in (ClsAdapter(), WallstreetAdapter()):
        listing = await adapter.listing(http, browser)
        item = await adapter.detail(None, None, listing.articles[0])
        assert item.paid and item.body is None
    assert http.json.await_count == 1
