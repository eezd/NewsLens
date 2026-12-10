"""原生浏览器网络行为；仅临时 Profile 与回环服务，不访问真实来源。"""

from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web
from playwright.async_api import TimeoutError as BrowserTimeout

from app.crawling.browser import BrowserRuntime
from app.crawling.transport import CrawlError


def limiter():
    return SimpleNamespace(guard=AsyncMock(), acquire=AsyncMock(), cooldown=AsyncMock())


async def test_start_leaves_native_network_and_service_workers_enabled(tmp_path, monkeypatch):
    page = SimpleNamespace()
    context = SimpleNamespace(
        pages=[page], on=Mock(), route=AsyncMock(), route_web_socket=AsyncMock(), close=AsyncMock()
    )
    launch = AsyncMock(return_value=context)
    playwright = SimpleNamespace(
        chromium=SimpleNamespace(launch_persistent_context=launch), stop=AsyncMock()
    )
    monkeypatch.setattr(
        "app.crawling.browser.async_playwright",
        lambda: SimpleNamespace(start=AsyncMock(return_value=playwright)),
    )
    resources = SimpleNamespace(
        prefix="newslens:test:", settings=SimpleNamespace(browser_profile_dir=tmp_path / "jin10")
    )
    limits = limiter()
    async with BrowserRuntime(resources, "cls", limits, None, None) as browser:
        await browser.start()
        context.route.assert_not_awaited()
        context.route_web_socket.assert_not_awaited()
        assert "service_workers" not in launch.call_args.kwargs
        assert browser.page is page
        limits.guard.assert_awaited_once()
        limits.acquire.assert_not_awaited()
        assert (tmp_path / "cls").stat().st_mode & 0o777 == 0o700
    context.close.assert_awaited_once()
    playwright.stop.assert_awaited_once()
    assert browser.profile_lock.closed


@pytest.mark.parametrize(
    "url", ["http://xnews.jin10.com/1", "https://evil.invalid/1", "https://u:p@xnews.jin10.com/1"]
)
async def test_detail_rejects_untrusted_navigation_before_start(url):
    browser = BrowserRuntime(
        SimpleNamespace(prefix="newslens:test:"), "jin10", limiter(), None, None
    )
    browser.start = AsyncMock()
    with pytest.raises(CrawlError, match="UNEXPECTED_ORIGIN"):
        await browser.jin10_detail(url)
    browser.start.assert_not_awaited()


async def test_native_navigation_timeout_is_not_hidden():
    browser = BrowserRuntime(
        SimpleNamespace(prefix="newslens:test:"), "jin10", limiter(), None, None
    )
    browser.start = AsyncMock()
    browser.page = SimpleNamespace(goto=AsyncMock(side_effect=BrowserTimeout("offline timeout")))
    browser.checkpoint = AsyncMock()
    with pytest.raises(BrowserTimeout, match="offline timeout"):
        await browser.jin10_listing(1)


async def test_lease_rechecked_before_returning_page_data():
    limits = limiter()
    limits.guard.side_effect = CrawlError("LEASE_LOST")
    browser = BrowserRuntime(SimpleNamespace(prefix="newslens:test:"), "jin10", limits, None, None)
    browser.start = AsyncMock()
    browser.checkpoint = AsyncMock()
    browser.page = SimpleNamespace(
        goto=AsyncMock(),
        wait_for_function=AsyncMock(),
        evaluate=AsyncMock(return_value=[{"id": 1}]),
    )
    with pytest.raises(CrawlError, match="LEASE_LOST"):
        await browser.jin10_listing(1)
    limits.acquire.assert_not_awaited()


async def test_real_chromium_native_cache_redirect_fetch_and_websocket(tmp_path):
    counts = Counter()

    async def handle(request):
        counts[request.path] += 1
        if request.path == "/socket":
            socket = web.WebSocketResponse()
            await socket.prepare(request)
            await socket.send_str("native-websocket")
            await socket.close()
            return socket
        if request.path == "/redirect":
            raise web.HTTPFound("/page")
        if request.path == "/native.js":
            return web.Response(
                text="window.nativeScript = true;",
                content_type="application/javascript",
                headers={"Cache-Control": "public, max-age=3600"},
            )
        if request.path == "/native.css":
            return web.Response(
                text="body { color: rgb(12, 34, 56); }",
                content_type="text/css",
                headers={"Cache-Control": "public, max-age=3600"},
            )
        if request.path == "/api":
            return web.json_response({"ok": True})
        if request.path == "/page":
            return web.Response(
                text='<!doctype html><link rel="stylesheet" href="/native.css">'
                '<script src="/native.js"></script><p>Offline browser fixture</p>',
                content_type="text/html",
                headers={"Cache-Control": "no-store"},
            )
        return web.Response(status=404)

    app = web.Application()
    app.router.add_route("GET", "/{path:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    try:
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        resources = SimpleNamespace(
            prefix="newslens:test:",
            settings=SimpleNamespace(browser_profile_dir=tmp_path / "jin10"),
        )
        limits = limiter()
        async with BrowserRuntime(resources, "cls", limits, None, None) as browser:
            await browser.start()
            errors = []
            browser.page.on("pageerror", lambda error: errors.append(type(error).__name__))
            # 不安装 route，不拦截回放。两次完整导航验证 Chromium 原生缓存复用。
            for path in ("/redirect", "/page?second=1"):
                await browser.ensure_active()
                await browser.page.goto(base + path)
                assert await browser.page.evaluate("window.nativeScript") is True
                assert (
                    await browser.page.evaluate("getComputedStyle(document.body).color")
                    == "rgb(12, 34, 56)"
                )
            assert (
                await browser.page.evaluate("fetch('/api').then(r => r.json()).then(v => v.ok)")
                is True
            )
            assert (
                await browser.page.evaluate("""() => new Promise((resolve, reject) => {
                const socket = new WebSocket(location.origin.replace('http:', 'ws:') + '/socket');
                socket.onmessage = event => resolve(event.data);
                socket.onerror = () => reject(new Error('offline websocket failed'));
            })""")
                == "native-websocket"
            )
            assert counts["/native.js"] == counts["/native.css"] == 1
            assert counts["/redirect"] == counts["/api"] == counts["/socket"] == 1
            assert counts["/page"] == 2
            assert not errors
            assert limits.guard.await_count >= 3
            limits.acquire.assert_not_awaited()
            limits.cooldown.assert_not_awaited()
    finally:
        await runner.cleanup()
