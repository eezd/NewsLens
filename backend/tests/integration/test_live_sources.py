import asyncio
import os
from unittest.mock import AsyncMock

import aiohttp
import pytest

from app.crawling.adapters import ADAPTERS
from app.crawling.browser import BrowserRuntime
from app.crawling.service import enqueue_source, make_queue
from app.crawling.transport import HttpTransport, SourceLimiter

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("NEWSLENS_LIVE_SOURCE_TESTS") != "1",
        reason="需显式启用真实站点只读探测；普通集成不访问新闻站",
    ),
]


@pytest.mark.parametrize("source", ["wallstreetcn", "cls", "jin10"])
async def test_live_listing_pagination_and_one_detail(
    source, integration_resources, browser_profile
):
    resource = integration_resources
    resource.settings.browser_profile_dir = browser_profile
    queue = make_queue(resource)
    await enqueue_source(resource, source, "incremental")
    lease = await queue.claim("live-readonly")
    limiter = SourceLimiter(resource.redis, resource.prefix, source)
    adapter = ADAPTERS[source]

    async def guard():
        assert await queue.heartbeat(lease), "真实探测已失去任务租约"

    async def pulse():
        while True:
            await guard()
            await asyncio.sleep(15)

    limiter.guard = guard
    heartbeat = asyncio.create_task(pulse())
    try:
        async with (
            asyncio.timeout(600),
            aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45)) as session,
            BrowserRuntime(resource, source, limiter, queue, lease) as browser,
        ):
            http = HttpTransport(session, limiter, source)
            page = await adapter.listing(http, browser)
            assert page.articles
            second = await adapter.listing(http, browser, page.cursor)
            assert second.articles
            assert {a.source_item_id for a in second.articles} != {
                a.source_item_id for a in page.articles
            }
            candidate = next(
                a for a in page.articles if a.status != "restricted" and not a.raw.get("products")
            )
            item = await adapter.detail(http, browser, candidate)
            assert item.status == "ready", item.error
            assert item.body
            print(f"{source}: first_page={len(page.articles)}, detail_ready=True")
            assert not heartbeat.done()
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)


async def test_live_jin10_official_qr_dialog(integration_resources, browser_profile):
    resource = integration_resources
    resource.settings.browser_profile_dir = browser_profile
    queue = make_queue(resource)
    await queue.enqueue("browser_login", {}, "live-qr")
    lease = await queue.claim("live-qr")
    limiter = SourceLimiter(resource.redis, resource.prefix, "jin10")

    async def pulse():
        while True:
            assert await queue.heartbeat(lease)
            await asyncio.sleep(15)

    heartbeat = asyncio.create_task(pulse())
    try:
        async with (
            asyncio.timeout(300),
            BrowserRuntime(resource, "jin10", limiter, queue, lease) as browser,
        ):
            browser.logged_in = AsyncMock(wraps=browser.logged_in)
            login = asyncio.create_task(browser.human_login())
            try:
                for _ in range(580):
                    if login.done():
                        await login
                        pytest.fail("新隔离 Profile 不应跳过扫码认证")
                    if browser.mode == "waiting_human":
                        ready = await browser.page.evaluate("""() =>
                          [...document.querySelectorAll('[class*=qrcode], [class*=qr-code]')]
                          .some(e => [...e.querySelectorAll('img')]
                            .some(i => i.complete && i.naturalWidth > 64)
                            || [...e.querySelectorAll('canvas')].some(c => c.width > 64))
                        """)
                        if ready:
                            break
                    await asyncio.sleep(0.5)
                else:
                    pytest.fail("官网未能生成可扫码的真实二维码")
                browser.check_failure()
                assert browser.mode == "waiting_human"
                print("jin10: official_qr_rendered=True; human_scan_not_performed=True")
                # 未扫码的隔离 Profile：恢复只能验证失败并保持等待，不能崩溃或伪报登录。
                await resource.redis.set(
                    resource.prefix + "browser:command:" + browser.session_id, "resume", ex=30
                )
                for _ in range(580):
                    if login.done():
                        await login
                        pytest.fail("未扫码的恢复不应结束登录任务")
                    if browser.logged_in.await_count >= 2 and browser.mode == "waiting_human":
                        break
                    await asyncio.sleep(0.5)
                else:
                    pytest.fail("恢复验证未回到等待状态")
                browser.check_failure()
                print("jin10: unauthenticated_resume_still_waiting=True")
            finally:
                login.cancel()
                await asyncio.gather(login, return_exceptions=True)
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
