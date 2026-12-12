from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest
from sqlalchemy.dialects.postgresql import dialect

import app.crawling.service as module
from app.crawling.coverage import completed_ranges
from app.crawling.jin10 import ADAPTER_VERSION
from app.crawling.jin10_auth import Credential
from app.crawling.transport import CrawlError


@pytest.mark.parametrize("mode", ["sample", "incremental", "backfill", "details"])
async def test_jin10_collection_never_constructs_browser_and_upgrades_checkpoint(
    fake_resources, monkeypatch, mode
):
    start = datetime(2026, 11, 1, tzinfo=UTC)
    middle = start + timedelta(days=1)
    state = SimpleNamespace(
        backfill_start_at=start,
        login_state="manual_recovery_required",
        incremental_checkpoint={
            "cursor": 98,
            "page_hashes": ["old"],
            "high_water": middle.isoformat(),
            "coverage_ranges": [[start.isoformat(), middle.isoformat()]],
        },
        backfill_checkpoint={
            "cursor": 98,
            "page_hashes": ["old"],
            "coverage_ranges": [[start.isoformat(), middle.isoformat()]],
        },
    )
    saved, calls, statements = [], [], []

    class Store:
        def __init__(self, *args):
            self.historical = mode == "backfill"
            self.column = "backfill_checkpoint" if self.historical else "incremental_checkpoint"

        async def discarded_ids(self, articles):
            return set()

        async def state(self):
            return state

        async def save(self, articles, checkpoint=None, start_at=None, **kwargs):
            saved.append((articles, checkpoint, kwargs))

        async def error(self, *args):
            pass

    async def scalars(statement):
        statements.append(statement)
        return SimpleNamespace(
            all=lambda: [
                SimpleNamespace(
                    source_item_id="12",
                    canonical_url="https://xnews.jin10.com/details/12",
                    title="title",
                    author=None,
                    published_at=start,
                )
            ]
        )

    @asynccontextmanager
    async def session():
        yield SimpleNamespace(scalars=scalars)

    fake_resources.sessions = session
    monkeypatch.setattr(module, "CrawlStore", Store)
    no_browser = Mock(
        side_effect=AssertionError("HTTP collection must not construct BrowserRuntime")
    )
    monkeypatch.setattr(module, "BrowserRuntime", no_browser)
    monkeypatch.setattr(
        module.Jin10CredentialStore, "credential", AsyncMock(return_value=Credential())
    )

    async def json(http, url, **kwargs):
        assert isinstance(http.session.cookie_jar, aiohttp.DummyCookieJar)
        calls.append(url)
        if "getOne" in url:
            return {
                "status": 200,
                "data": {
                    "id": 12,
                    "type": "news",
                    "title": "title",
                    "display_datetime": "2026-11-01 08:00:00",
                    "content": "full body",
                    "more": False,
                    "access": {"has_products": False, "products": []},
                },
            }
        return {
            "status": 200,
            "data": {
                "page": 1,
                "page_size": 20,
                "total": 1,
                "top_articles": [],
                "list": [
                    {
                        "id": 12,
                        "type": "news",
                        "title": "title",
                        "display_datetime": "2026-11-01 08:00:00",
                    }
                ],
            },
        }

    monkeypatch.setattr(module.HttpTransport, "json", json)
    service = module.CrawlService(
        fake_resources, SimpleNamespace(heartbeat=AsyncMock(return_value=True))
    )
    payload = {"source": "jin10", "start_at": start.isoformat()}
    lease = SimpleNamespace(kind="crawl_" + mode)
    if mode == "sample":
        await service.sample(lease, payload)
    elif mode == "details":
        await service.details(lease, payload)
        sql = str(statements[0].compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
        assert "restricted" in sql and "IS DISTINCT FROM 'anonymous'" in sql and "LIMIT 20" in sql
    else:
        await service.run(lease, payload)
        checkpoint = saved[-1][1]
        assert checkpoint["adapter_version"] == ADAPTER_VERSION
        assert "old" not in checkpoint["page_hashes"]
        if mode == "backfill":
            assert completed_ranges(checkpoint)[0][0] == start
        else:
            assert completed_ranges(checkpoint) == []
            assert checkpoint["realtime_version"] == 1
        assert "page=1" in calls[0]
    assert saved and saved[0][0][0].status == "ready"
    no_browser.assert_not_called()


@pytest.mark.parametrize("failure", ["sdk", "export", "lease", "cancel"])
async def test_failed_login_cannot_save_credentials(fake_resources, monkeypatch, failure):
    state = SimpleNamespace(backfill_start_at=datetime(2026, 11, 1, tzinfo=UTC))
    locked = AsyncMock(side_effect=CrawlError("LEASE_LOST") if failure == "lease" else None)
    store = SimpleNamespace(state=AsyncMock(return_value=state), locked=locked, error=AsyncMock())
    monkeypatch.setattr(module, "CrawlStore", lambda *args: store)
    credentials = SimpleNamespace(check_key=Mock(), save=AsyncMock())
    monkeypatch.setattr(module, "Jin10CredentialStore", lambda *_: credentials)
    login = AsyncMock(side_effect=CrawlError("LOGIN_FAILED") if failure == "sdk" else None)
    export = AsyncMock(
        side_effect=CrawlError("JIN10_TOKEN_MISSING") if failure == "export" else None,
        return_value="fixture-token",
    )
    if failure == "cancel":
        import asyncio

        export.side_effect = asyncio.CancelledError

    @asynccontextmanager
    async def browser(*args):
        yield SimpleNamespace(human_login=login, export_token=export)

    monkeypatch.setattr(module, "BrowserRuntime", browser)

    @asynccontextmanager
    async def begin():
        yield object()

    fake_resources.sessions = SimpleNamespace(begin=begin)
    service = module.CrawlService(fake_resources, None)
    no_limiter = Mock(side_effect=AssertionError("登录不能构造 HTTP 来源限流器"))
    monkeypatch.setattr(service, "limiter", no_limiter)
    import asyncio

    with pytest.raises((CrawlError, asyncio.CancelledError)):
        await service.login(object(), {})
    no_limiter.assert_not_called()
    credentials.save.assert_not_awaited()
    if failure == "sdk":
        export.assert_not_awaited()


@pytest.mark.parametrize("scenario", ["empty", "repeat", "complete"])
async def test_http_empty_and_repeated_pages_do_not_fake_coverage(
    fake_resources, monkeypatch, scenario
):
    start = datetime(2026, 11, 1, tzinfo=UTC)
    state = SimpleNamespace(
        backfill_start_at=start,
        backfill_checkpoint={
            "complete": scenario == "complete",
            "adapter_version": ADAPTER_VERSION,
        },
    )
    store = SimpleNamespace(
        historical=True,
        column="backfill_checkpoint",
        state=AsyncMock(return_value=state),
        save=AsyncMock(),
        discarded_ids=AsyncMock(return_value=set()),
        error=AsyncMock(),
    )
    monkeypatch.setattr(module, "CrawlStore", lambda *_: store)
    client = SimpleNamespace(listing=AsyncMock(), detail=AsyncMock())
    client.listing.side_effect = lambda page: {
        "list": []
        if scenario == "empty"
        else [
            {
                "id": 12,
                "type": "news",
                "title": "Fixture",
                "display_datetime": (start + timedelta(days=1)).isoformat(),
            }
        ]
        * 20,
        "page": page,
        "page_size": 20,
        "total": 80,
    }
    client.detail.return_value = (
        {
            "id": 12,
            "type": "news",
            "title": "Fixture",
            "display_datetime": (start + timedelta(days=1)).isoformat(),
            "content": "Full",
            "more": False,
            "access": {"has_products": False, "products": []},
        },
        Credential(),
    )
    monkeypatch.setattr(module, "Jin10ApiClient", lambda *_: client)
    no_browser = Mock(side_effect=AssertionError("不启动浏览器"))
    monkeypatch.setattr(module, "BrowserRuntime", no_browser)
    service = module.CrawlService(fake_resources, None)
    lease = SimpleNamespace(kind="crawl_backfill")
    payload = {"source": "jin10", "start_at": start.isoformat()}
    if scenario == "complete":
        assert (await service.run(lease, payload))["coverage"] == "already_complete"
        client.listing.assert_not_awaited()
        store.save.assert_not_awaited()
    else:
        error = (
            "EMPTY_LISTING_WITHOUT_TIME_COVERAGE"
            if scenario == "empty"
            else "PAGINATION_NOT_ADVANCING"
        )
        with pytest.raises(CrawlError, match=error):
            await service.run(lease, payload)
        store.error.assert_awaited_once_with(error, start)
        assert all(not call.args[1]["complete"] for call in store.save.call_args_list)
    no_browser.assert_not_called()
