import asyncio
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.api.schemas import Source
from app.crawling.adapters import (
    ADAPTERS,
    Article,
    ClsAdapter,
    Jin10Adapter,
    WallstreetAdapter,
)
from app.crawling.browser import BrowserRuntime
from app.crawling.jin10_auth import Credential
from app.crawling.transport import HOSTS, HttpTransport, SourceLimiter, allowed_url, retry_after


def article():
    return Article("12", "https://wallstreetcn.com/articles/12", "标题", datetime.now(UTC))


def test_origins_and_retry_after():
    assert allowed_url("wallstreetcn", "https://api.wscn.net/apiv1/content/information-flow")
    for url in (
        "http://api.wscn.net/",
        "https://u:p@api.wscn.net/",
        "https://api.wscn.net.evil/",
        "https://api.wscn.net:80/",
        "https://api.wscn.net:bad/",
    ):
        assert not allowed_url("wallstreetcn", url)
    assert retry_after("200") == 200
    assert retry_after("NaN") == 60
    assert retry_after("bad") == 60
    assert retry_after(format_datetime(datetime.now(UTC) + timedelta(seconds=120))) > 118


async def test_atomic_limiter_fail_closed_and_owner_guard(fake_resources):
    fake_redis = fake_resources.redis
    first = SourceLimiter(fake_redis, "newslens:test:", "cls")
    await first.acquire()
    assert await fake_redis.zcard(first.base + ":window") == 1
    guard = AsyncMock(side_effect=RuntimeError("ownership lost"))
    first.guard = guard
    await fake_redis.delete(first.base + ":last")
    with pytest.raises(RuntimeError, match="ownership lost"):
        await first.acquire()
    first.redis = SimpleNamespace(eval=AsyncMock(side_effect=RedisConnectionError()))
    with pytest.raises(RedisConnectionError):
        await first.acquire()


async def test_redirect_and_safe_retry_each_take_a_slot(monkeypatch):
    limiter = SimpleNamespace(acquire=AsyncMock(), cooldown=AsyncMock())

    class Response:
        def __init__(self, status, headers):
            self.status, self.headers = status, headers
            self.content = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def iter_chunked(self, size):
            yield b"content"

    responses = iter(
        [
            Response(302, {"Location": "/final"}),
            Response(429, {"Retry-After": "120"}),
            Response(200, {}),
        ]
    )
    session = SimpleNamespace(get=lambda *args, **kwargs: next(responses))
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    transport = HttpTransport(session, limiter, "wallstreetcn")
    assert (await transport.get("https://wallstreetcn.com/start"))[1] == b"content"
    assert limiter.acquire.await_count == 3
    limiter.cooldown.assert_awaited_once_with(120)


async def test_wallstreet_fulltext_and_paid_preview():
    http = SimpleNamespace(
        json=AsyncMock(
            return_value={
                "code": 20000,
                "data": {
                    "id": 12,
                    "title": "Title",
                    "content": "<p>Full body</p><script>bad</script>",
                    "is_need_pay": False,
                    "is_priced": False,
                    "is_trial": False,
                    "unshow_content_short": False,
                },
            }
        )
    )
    item = await WallstreetAdapter().detail(http, None, article())
    assert item.status == "ready" and item.body == "Full body"
    item.status = "restricted"
    item.raw["is_paid"] = True
    await WallstreetAdapter().detail(http, None, item)
    assert http.json.await_count == 1 and item.error == "PAID_CONTENT"
    http.json.assert_awaited_once_with("https://api.wscn.net/apiv1/content/articles/12?extract=1")


def test_supported_sources_match_adapters_and_allowed_hosts():
    supported = {"wallstreetcn", "cls", "jin10"}
    assert {source.value for source in Source} == set(ADAPTERS) == set(HOSTS) == supported
    with pytest.raises(ValueError):
        Source("coindesk")
    for source in supported:
        assert not allowed_url(source, "https://www.coindesk.com/news/a")


async def test_public_source_filter_rejects_removed_source(client):
    response = await client.get("/api/v1/public/analyses?date=2026-12-01&source=coindesk")
    assert response.status_code == 422


async def test_jin10_does_not_publish_unverified_entitlement():
    client = SimpleNamespace(
        detail=AsyncMock(
            return_value=(
                {
                    "id": 12,
                    "type": "news",
                    "title": "标题",
                    "display_datetime": "2026-12-10 12:00:00",
                    "access": {"has_products": True, "products": ["vip"]},
                    "more": True,
                    "content": "Preview",
                },
                Credential(),
            )
        )
    )
    item = await Jin10Adapter(client).detail(None, None, article())
    assert item.status == "restricted" and item.body is None
    assert item.error == "PAID_CONTENT_EXCLUDED"
    assert item.raw["products_required"] is True


async def test_cls_login_or_changed_page_is_not_empty_success():
    http = SimpleNamespace(get=AsyncMock(return_value=("url", b"<html>login</html>")))
    with pytest.raises(Exception, match="DETAIL_STRUCTURE_CHANGED"):
        await ClsAdapter().detail(http, None, article())


async def test_browser_lease_failure_prevents_navigation():
    from app.crawling.transport import CrawlError

    lease_guard = AsyncMock(side_effect=CrawlError("LEASE_LOST"))
    browser = BrowserRuntime(
        SimpleNamespace(prefix="newslens:test:"), "jin10", lease_guard, None, None
    )
    browser.page = SimpleNamespace(goto=AsyncMock())
    with pytest.raises(CrawlError, match="LEASE_LOST"):
        await browser.open_login_page()
    browser.page.goto.assert_not_awaited()
    lease_guard.assert_awaited_once()


@pytest.mark.parametrize("authenticated", [True, False])
async def test_resume_revokes_input_checks_same_page_without_navigation(
    fake_resources, authenticated
):
    queue = SimpleNamespace(progress=AsyncMock(return_value=True))
    browser = BrowserRuntime(fake_resources, "jin10", None, queue, object())
    browser.start = AsyncMock()
    browser.open_login_page = AsyncMock()
    browser.page = SimpleNamespace(goto=AsyncMock())
    events = []
    checked = asyncio.Event()

    async def revoke():
        events.append("revoke")

    async def publish():
        events.append(browser.mode)

    async def verify():
        assert events[-2:] == ["revoke", "verifying"]
        checked.set()
        return authenticated

    browser.stop_control = AsyncMock(side_effect=revoke)
    browser.publish = AsyncMock(side_effect=publish)
    browser.logged_in = AsyncMock(side_effect=verify)
    await fake_resources.redis.set(
        fake_resources.prefix + "browser:command:" + browser.session_id, "resume"
    )
    task = asyncio.create_task(browser.checkpoint(require_login=True))
    try:
        await asyncio.wait_for(checked.wait(), 1)
        if authenticated:
            await asyncio.wait_for(task, 1)
            assert browser.mode == "running"
            assert queue.progress.await_count == 2
        else:
            assert browser.mode == "waiting_human"
            assert not task.done()
            assert queue.progress.await_count == 1
        browser.open_login_page.assert_not_awaited()
        browser.page.goto.assert_not_awaited()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("already_authenticated", [True, False])
async def test_manual_login_keeps_session_until_explicit_confirmation(
    fake_resources, already_authenticated
):
    waiting = asyncio.Event()

    async def progress(*args, **kwargs):
        if kwargs.get("waiting_human"):
            waiting.set()
        return True

    queue = SimpleNamespace(progress=AsyncMock(side_effect=progress))
    browser = BrowserRuntime(fake_resources, "jin10", None, queue, object())
    browser.start = AsyncMock()
    browser.open_login_page = AsyncMock()

    async def verify():
        authenticated = already_authenticated or browser.logged_in.await_count > 1
        browser.login_check = "authenticated" if authenticated else "not_authenticated"
        return authenticated

    browser.logged_in = AsyncMock(side_effect=verify)
    browser.publish = AsyncMock()
    browser.stop_control = AsyncMock()
    login_button = SimpleNamespace(click=AsyncMock())
    browser.page = SimpleNamespace(
        get_by_text=Mock(return_value=SimpleNamespace(first=login_button))
    )
    task = asyncio.create_task(browser.human_login())
    try:
        await asyncio.wait_for(waiting.wait(), 1)
        assert not task.done()
        assert browser.mode == "waiting_human"
        assert login_button.click.await_count == (0 if already_authenticated else 1)
        browser.stop_control.assert_not_awaited()
        await fake_resources.redis.set(
            fake_resources.prefix + "browser:command:" + browser.session_id, "resume"
        )
        assert await asyncio.wait_for(task, 2) == {"login_state": "authenticated"}
        assert browser.logged_in.await_count == 2
        browser.stop_control.assert_awaited_once()
        assert browser.mode == "running"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_authenticated_manual_login_still_expires(fake_resources, monkeypatch):
    from app.crawling import browser as browser_module
    from app.crawling.transport import CrawlError

    queue = SimpleNamespace(progress=AsyncMock(return_value=True))
    browser = BrowserRuntime(fake_resources, "jin10", None, queue, object())
    browser.start = AsyncMock()
    browser.open_login_page = AsyncMock()
    browser.logged_in = AsyncMock(return_value=True)
    browser.publish = AsyncMock()
    times = iter([0, 901])
    monkeypatch.setattr(
        browser_module,
        "asyncio",
        SimpleNamespace(get_running_loop=lambda: SimpleNamespace(time=lambda: next(times))),
    )
    with pytest.raises(CrawlError, match="HUMAN_WAIT_EXPIRED"):
        await browser.human_login()
    queue.progress.assert_awaited_once()
    assert browser.mode == "waiting_human"


async def test_authenticated_manual_login_cannot_bypass_lost_lease(fake_resources):
    from app.crawling.transport import CrawlError

    queue = SimpleNamespace(progress=AsyncMock(return_value=False))
    browser = BrowserRuntime(fake_resources, "jin10", None, queue, object())
    browser.start = AsyncMock()
    browser.open_login_page = AsyncMock()
    browser.logged_in = AsyncMock(return_value=True)
    with pytest.raises(CrawlError, match="LEASE_LOST"):
        await browser.human_login()
    queue.progress.assert_awaited_once()


async def test_browser_heartbeat_failure_propagates():
    browser = BrowserRuntime(SimpleNamespace(prefix="newslens:test:"), "jin10", None, None, None)

    async def failed_publish():
        raise RedisConnectionError()

    browser.pulse = asyncio.create_task(failed_publish())
    await asyncio.gather(browser.pulse, return_exceptions=True)
    with pytest.raises(RedisConnectionError):
        await browser.ensure_active()
