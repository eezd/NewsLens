import asyncio
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import TimeoutError as BrowserTimeout
from playwright.async_api import async_playwright

from app.crawling.browser import BrowserRuntime

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("kind", ["list", "news"])
async def test_jin10_readiness_does_not_require_animation_frames(
    integration_resources, monkeypatch, kind
):
    # 仅离线测试页面；不连接新闻站、复用生产 Profile 或假造业务采集成功。
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        try:
            page = await chromium.new_page()
            await page.route("**/*", lambda route: route.abort())
            await page.add_init_script("""window.requestAnimationFrame = () => 0;
              setTimeout(() => {
                window.__NUXT__ = {data:[{list:[{id:1}],news:{id:1,title:'Fixture'}}]};
              }, 100);""")
            original_goto = page.goto

            async def offline_goto(url, **kwargs):
                assert url.startswith("https://xnews.jin10.com/")
                return await original_goto(
                    "data:text/html,<title>Offline fixture</title>", **kwargs
                )

            await original_goto("data:text/html,<title>Offline fixture</title>")
            with pytest.raises(BrowserTimeout):
                await page.wait_for_function("() => Boolean(window.__NUXT__)", timeout=400)
            assert await page.evaluate("Boolean(window.__NUXT__)")
            monkeypatch.setattr(page, "goto", offline_goto)
            runtime = BrowserRuntime(integration_resources, "jin10", None, None, None)
            runtime.page = page
            monkeypatch.setattr(runtime, "start", AsyncMock())
            monkeypatch.setattr(runtime, "checkpoint", AsyncMock())
            if kind == "list":
                assert await asyncio.wait_for(runtime.jin10_listing(1), 3) == [{"id": 1}]
            else:
                result = await asyncio.wait_for(
                    runtime.jin10_detail("https://xnews.jin10.com/details/1"), 3
                )
                assert result["id"] == 1 and result["title"] == "Fixture"
        finally:
            await chromium.close()
