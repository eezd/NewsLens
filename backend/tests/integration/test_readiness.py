"""金十列表/正文不再依赖页面渲染或 requestAnimationFrame。"""

from unittest.mock import Mock

import pytest
from aiohttp import web
from sqlalchemy import select

import app.crawling.jin10 as api_module
import app.crawling.service as service_module
import app.crawling.transport as transport_module
from app.crawling.service import enqueue_source, make_queue
from app.db.models import Job, NewsArticle
from app.worker import execute

pytestmark = pytest.mark.integration


async def test_jin10_http_collection_without_browser(integration_resources, monkeypatch):
    async def response(request):
        assert "x-token" not in request.headers
        item = {
            "id": 12,
            "type": "news",
            "title": "Offline fixture",
            "display_datetime": "2026-12-01 12:00:00",
        }
        if request.path.endswith("getOne"):
            data = {
                **item,
                "content": "<p>Full offline fixture</p>",
                "more": False,
                "access": {"has_products": False, "products": []},
            }
        else:
            data = {"list": [item], "page": 1, "page_size": 20, "total": 1, "top_articles": []}
        return web.json_response({"status": 200, "data": data})

    app = web.Application()
    app.router.add_get("/reference", response)
    app.router.add_get("/reference/getOne", response)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    original_allowed = transport_module.allowed_url
    monkeypatch.setattr(api_module, "API_ORIGIN", origin)
    monkeypatch.setattr(
        transport_module,
        "allowed_url",
        lambda source, url, **kwargs: (
            (source == "jin10" and url.startswith(origin + "/"))
            or original_allowed(source, url, **kwargs)
        ),
    )
    no_browser = Mock(side_effect=AssertionError("HTTP采集不启动浏览器"))
    monkeypatch.setattr(service_module, "BrowserRuntime", no_browser)
    try:
        queue = make_queue(integration_resources)
        job_id = await enqueue_source(integration_resources, "jin10", "sample")
        lease = await queue.claim("http-only", lane="general")
        await execute(queue, lease)
        async with integration_resources.sessions() as session:
            assert (await session.get(Job, job_id)).status == "succeeded"
            row = await session.scalar(select(NewsArticle))
            assert row.content_status == "ready" and row.body_text == "Full offline fixture"
            assert row.raw_payload["auth_generation"] == "anonymous"
        no_browser.assert_not_called()
    finally:
        await runner.cleanup()
