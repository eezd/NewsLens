"""登录校验分类、同页恢复与管理员白名单；仅隔离夹具，不访问官网。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import Error as PlaywrightError

from app.api import crawling
from app.crawling import browser as browser_module
from app.crawling.browser import BrowserRuntime
from app.crawling.transport import CrawlError


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ("authenticated", True),
        ("not_authenticated", False),
        ("sdk_unavailable", False),
        ("request_failed", False),
    ],
)
async def test_login_check_preserves_result_category(fake_resources, result, expected):
    limits = SimpleNamespace(guard=AsyncMock())
    browser = BrowserRuntime(fake_resources, "jin10", limits, None, None)
    browser.page = SimpleNamespace(evaluate=AsyncMock(return_value=result))
    assert await browser.logged_in() is expected
    assert browser.login_check == result
    assert limits.guard.await_count == 2


@pytest.mark.parametrize(
    ("error", "category"),
    [(TimeoutError(), "timeout"), (PlaywrightError("private fixture"), "page_unavailable")],
)
async def test_login_check_errors_are_not_authentication_results(fake_resources, error, category):
    browser = BrowserRuntime(fake_resources, "jin10", None, None, None)
    browser.page = SimpleNamespace(evaluate=AsyncMock(side_effect=error))
    assert await browser.logged_in() is False
    assert browser.login_check == category


async def test_login_check_deadline_is_bounded(fake_resources, monkeypatch):
    browser = BrowserRuntime(fake_resources, "jin10", None, None, None)

    async def pending(_):
        await asyncio.sleep(60)

    browser.page = SimpleNamespace(evaluate=pending)
    timeouts = []

    def timeout(seconds):
        timeouts.append(seconds)
        return asyncio.timeout(0.01)

    monkeypatch.setattr(browser_module, "asyncio", SimpleNamespace(timeout=timeout))
    assert await browser.logged_in() is False
    assert browser.login_check == "timeout"
    assert timeouts == [30]


async def test_login_check_cannot_hide_lease_loss(fake_resources):
    limits = SimpleNamespace(guard=AsyncMock(side_effect=[None, CrawlError("LEASE_LOST")]))
    browser = BrowserRuntime(fake_resources, "jin10", limits, None, None)
    browser.page = SimpleNamespace(evaluate=AsyncMock(return_value="authenticated"))
    with pytest.raises(CrawlError, match="LEASE_LOST"):
        await browser.logged_in()
    assert browser.login_check != "authenticated"


async def test_login_check_rejects_unknown_result(fake_resources):
    browser = BrowserRuntime(fake_resources, "jin10", None, None, None)
    browser.page = SimpleNamespace(evaluate=AsyncMock(return_value="unexpected"))
    with pytest.raises(CrawlError, match="LOGIN_CHECK_INVALID_RESULT"):
        await browser.logged_in()


async def test_failed_check_keeps_same_page_and_allows_explicit_retry(fake_resources):
    waiting = asyncio.Event()
    failed = asyncio.Event()
    queue = SimpleNamespace(progress=AsyncMock(return_value=True))
    browser = BrowserRuntime(fake_resources, "jin10", None, queue, object())
    browser.start = AsyncMock()
    browser.open_login_page = AsyncMock()
    browser.stop_control = AsyncMock()
    browser.page = SimpleNamespace(
        evaluate=AsyncMock(side_effect=["request_failed", "sdk_unavailable", "authenticated"]),
        goto=AsyncMock(),
        get_by_text=AsyncMock(),
    )

    async def publish():
        if browser.login_check == "request_failed":
            waiting.set()
        if browser.mode == "waiting_human" and browser.login_check == "sdk_unavailable":
            failed.set()
        if browser.mode == "verifying":
            assert browser.stop_control.await_count >= 1
            assert browser.login_check == "checking"

    browser.publish = AsyncMock(side_effect=publish)
    task = asyncio.create_task(browser.human_login())
    key = fake_resources.prefix + "browser:command:" + browser.session_id
    try:
        await asyncio.wait_for(waiting.wait(), 1)
        assert not task.done()
        browser.page.get_by_text.assert_not_called()
        await fake_resources.redis.set(key, "resume")
        await asyncio.wait_for(failed.wait(), 2)
        assert not task.done()
        assert queue.progress.await_count == 1
        await fake_resources.redis.set(key, "resume")
        assert await asyncio.wait_for(task, 2) == {"login_state": "authenticated"}
        assert browser.login_check == "authenticated"
        assert browser.stop_control.await_count == 2
        assert queue.progress.await_count == 2
        browser.open_login_page.assert_awaited_once()
        browser.page.goto.assert_not_awaited()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("check", [None, "request_failed", "private fixture"])
async def test_admin_browser_state_exposes_only_whitelisted_check(
    fake_resources, monkeypatch, check
):
    state = {
        "session_id": "session-fixture",
        "mode": "waiting_human",
        "login_check": check,
        "job_id": "private-job",
        "owner_id": "private-owner",
        "error": "private fixture",
    }
    monkeypatch.setattr(crawling, "browser_state", AsyncMock(return_value=state))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(resources=fake_resources)))
    result = await crawling.get_browser(request, None)
    assert result["data"] == {
        "session_id": "session-fixture",
        "mode": "waiting_human",
        "login_check": check if check == "request_failed" else None,
    }


async def test_real_javascript_sdk_contract_on_isolated_page(tmp_path):
    resources = SimpleNamespace(
        prefix="newslens:test:", settings=SimpleNamespace(browser_profile_dir=tmp_path / "jin10")
    )
    cases = [
        ("null", "sdk_unavailable"),
        ("{}", "sdk_unavailable"),
        (
            "{getUser: async options => { if (options.forceUpdate !== true) throw 'bad options'; "
            "return {id: 'fixture'}; }}",
            "authenticated",
        ),
        ("{getUser: async () => null}", "not_authenticated"),
        ("{getUser: async () => {throw '用户未登录';}}", "not_authenticated"),
        ("{getUser: async () => {throw '请登录后操作';}}", "not_authenticated"),
        ("{getUser: async () => {throw '登录信息已过期，请重新登录';}}", "not_authenticated"),
        ("{getUser: async () => {throw 'token已过期';}}", "not_authenticated"),
        ("{getUser: async () => {throw '登录请求失败';}}", "request_failed"),
        ("{getUser: async () => {throw '请求失败';}}", "request_failed"),
        ("{getUser: async () => {throw new TypeError('private fixture');}}", "request_failed"),
    ]
    async with BrowserRuntime(resources, "cls", None, None, None) as browser:
        await browser.start()
        for sdk, category in cases:
            await browser.page.evaluate(f"window.Jin10Login = {{instance: {sdk}}}")
            assert await browser.logged_in() is (category == "authenticated")
            assert browser.login_check == category
