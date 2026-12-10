import asyncio
import contextlib
import fcntl
import json
import os
import shutil
import tempfile
from uuid import uuid4

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from app.crawling.transport import CrawlError, allowed_url

LOGIN_CHECK_STATES = frozenset(
    {
        "checking",
        "authenticated",
        "not_authenticated",
        "sdk_unavailable",
        "request_failed",
        "timeout",
        "page_unavailable",
    }
)


class BrowserRuntime:
    """worker 独占上下文；API 只鉴权转发，不创建第二个登录浏览器。"""

    def __init__(self, resources, source, limiter, queue, lease):
        self.resources = resources
        self.source = source
        self.limiter = limiter
        self.queue = queue
        self.lease = lease
        self.session_id = uuid4().hex
        self.mode = "running"
        self.login_check = None
        self.context = None
        self.page = None
        self.cls_page_number = 0
        self.cls_rows = None
        self.processes = []
        self.control = None
        self.guard = None
        self.profile_lock = None
        self.temp = None
        self.playwright = None
        self.pulse = None
        self.state_key = resources.prefix + "browser:jin10"

    async def __aenter__(self):
        return self

    async def start(self):
        await self.ensure_active()
        if self.context:
            return
        if self.source == "jin10" and not all(shutil.which(c) for c in ("Xvfb", "x11vnc")):
            raise CrawlError("BROWSER_DEPENDENCIES_MISSING")
        base = self.resources.settings.browser_profile_dir
        profile = base if self.source == "jin10" else base.parent / self.source
        profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        profile.chmod(0o700)
        self.profile_lock = (profile.parent / (profile.name + ".lock")).open("a")
        try:
            fcntl.flock(self.profile_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise CrawlError("PROFILE_BUSY") from error
        env = None
        if self.source == "jin10":
            self.temp = tempfile.TemporaryDirectory(prefix="newslens-x11-")
            # displayfd 由 Xvfb 原子选择空闲 display；不开放 X11 TCP。
            read_fd, write_fd = os.pipe()
            try:
                xvfb = await asyncio.create_subprocess_exec(
                    "Xvfb",
                    "-displayfd",
                    str(write_fd),
                    "-screen",
                    "0",
                    "1440x900x24",
                    "-nolisten",
                    "tcp",
                    pass_fds=(write_fd,),
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                self.processes.append(xvfb)
                os.close(write_fd)
                write_fd = None
                display = await asyncio.wait_for(asyncio.to_thread(os.read, read_fd, 32), 10)
                if not display.strip().isdigit():
                    raise CrawlError("DISPLAY_START_FAILED")
                self.display = ":" + display.decode().strip()
                env = {**os.environ, "DISPLAY": self.display}
            finally:
                os.close(read_fd)
                if write_fd is not None:
                    os.close(write_fd)
        self.playwright = await async_playwright().start()
        self.context = await self.playwright.chromium.launch_persistent_context(
            str(profile),
            headless=self.source != "jin10",
            env=env,
            viewport={"width": 1440, "height": 900},
        )
        # 不注册 HTTP/WebSocket 路由，由 Chromium 原生加载资源和管理缓存。
        self.page = self.context.pages[0] if self.context.pages else await self.context.new_page()
        self.context.on("page", lambda page: self._close_popup(page))
        if self.source == "jin10":
            await self.start_vnc(control=False)
            await self.publish()

            async def heartbeat():
                while True:
                    await asyncio.sleep(10)
                    await self.publish()

            self.pulse = asyncio.create_task(heartbeat())

    def check_failure(self):
        if self.pulse and self.pulse.done():
            self.pulse.result()

    async def ensure_active(self):
        self.check_failure()
        if self.limiter is not None and self.limiter.guard:
            await self.limiter.guard()

    async def _close_popup(self, page):
        # 接管范围只有当前业务页面；拒绝创建独立弹窗/新浏览器登录链。
        await page.close()

    async def start_vnc(self, *, control: bool):
        port = 15043 if control else 15042
        args = [
            "x11vnc",
            "-display",
            self.display,
            "-localhost",
            "-rfbport",
            str(port),
            "-forever",
            "-shared",
            "-nopw",
            "-quiet",
            "-noclipboard",
        ]
        if not control:
            args.append("-viewonly")
        process = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
        )
        self.processes.append(process)
        if control:
            self.control = process
        for _ in range(30):
            if process.returncode is not None:
                raise CrawlError("VNC_START_FAILED")
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.close()
                await writer.wait_closed()
                return
            except OSError:
                await asyncio.sleep(0.1)
        raise CrawlError("VNC_START_FAILED")

    async def stop_control(self):
        if self.control:
            await self.stop_process(self.control)
            self.control = None

    @staticmethod
    async def stop_process(process):
        if process.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), 5)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()

    async def publish(self):
        await self.resources.redis.set(
            self.state_key,
            json.dumps(
                {
                    "session_id": self.session_id,
                    "mode": self.mode,
                    "login_check": self.login_check,
                    "job_id": str(self.lease.id),
                    "owner_id": self.lease.owner_id,
                    "version": self.lease.version,
                }
            ),
            ex=45,
        )

    async def open_login_page(self):
        await self.ensure_active()
        await self.page.goto(
            "https://www.jin10.com/", wait_until="domcontentloaded", timeout=300000
        )
        await self.page.wait_for_function(
            "() => Boolean(window.Jin10Login?.instance)", timeout=300000
        )
        self.check_failure()

    async def logged_in(self):
        # 只取官方 SDK 强刷后的结果类别；用户对象和原始拒绝内容不离开页面。
        await self.ensure_active()
        self.login_check = "checking"
        try:
            async with asyncio.timeout(30):
                result = await self.page.evaluate("""async () => {
                  const sdk = window.Jin10Login?.instance;
                  if (typeof sdk?.getUser !== 'function') return 'sdk_unavailable';
                  try {
                    const user = await sdk.getUser({forceUpdate: true});
                    return user ? 'authenticated' : 'not_authenticated';
                  } catch (error) {
                    const absent = /未登录|请(?:先|重新)?登[录陆]|(?:没有|尚未)登[录陆]/u;
                    const expired = /登[录陆].*(?:失效|过期)|(?:token|令牌).*(?:失效|过期|无效)/iu;
                    if (typeof error === 'string' && (absent.test(error) || expired.test(error))) {
                      return 'not_authenticated';
                    }
                    return 'request_failed';
                  }
                }""")
        except TimeoutError:
            result = "timeout"
        except PlaywrightError:
            result = "page_unavailable"
        await self.ensure_active()
        if result not in LOGIN_CHECK_STATES - {"checking"}:
            raise CrawlError("LOGIN_CHECK_INVALID_RESULT")
        self.login_check = result
        return result == "authenticated"

    async def checkpoint(self, *, require_login=False):
        await self.ensure_active()
        if self.source != "jin10":
            return
        await self.start()
        command_key = self.resources.prefix + "browser:command:" + self.session_id
        command = await self.resources.redis.getdel(command_key)
        if command not in ("takeover", "release") and not require_login:
            return
        self.mode = "waiting_human"
        deadline = asyncio.get_running_loop().time() + 900
        if not await self.queue.progress(
            self.lease, {"source": "jin10", "browser": self.session_id}, waiting_human=True
        ):
            raise CrawlError("LEASE_LOST")
        while True:
            await self.ensure_active()
            if command == "takeover":
                await self.start_vnc(control=True)
                self.mode = "paused"
            elif command == "release":
                await self.stop_control()
                self.mode = "waiting_human"
            elif command == "resume":
                self.mode = "verifying"
                self.login_check = "checking"
                await self.stop_control()
                await self.publish()
                # 先撤输入，再让当前登录页的官方 SDK 强制刷新认证。
                # 不重新导航：保留扫码页面，避免取消其在途请求或再次加载整站资源。
                if await self.logged_in():
                    self.mode = "running"
                    if not await self.queue.progress(self.lease, {"source": "jin10"}):
                        raise CrawlError("LEASE_LOST")
                    await self.publish()
                    return
                self.mode = "waiting_human"
            if asyncio.get_running_loop().time() >= deadline:
                raise CrawlError("HUMAN_WAIT_EXPIRED")
            await self.publish()
            await asyncio.sleep(0.5)
            command = await self.resources.redis.getdel(command_key)

    async def cls_listing(self, page_number: int):
        await self.start()
        if self.cls_page_number == 0 or page_number <= self.cls_page_number:
            async with self.page.expect_response(
                lambda r: "/v3/depth/home/assembled/1000" in r.url, timeout=300000
            ) as pending:
                await self.page.goto(
                    "https://www.cls.cn/depth?id=1000",
                    wait_until="domcontentloaded",
                    timeout=300000,
                )
            data = await (await pending.value).json()
            if data.get("errno") != 0 or not isinstance(
                data.get("data", {}).get("depth_list"), list
            ):
                raise CrawlError("LISTING_REJECTED")
            self.cls_rows = data["data"]["depth_list"]
            self.cls_page_number = 1
        while self.cls_page_number < page_number:
            await self.ensure_active()
            async with self.page.expect_response(
                lambda r: "/v3/depth/list/1000" in r.url, timeout=120000
            ) as pending:
                await self.page.get_by_text("加载更多", exact=True).click(timeout=120000)
            data = await (await pending.value).json()
            if data.get("errno") != 0 or not isinstance(data.get("data"), list):
                raise CrawlError("LISTING_REJECTED")
            self.cls_rows = data["data"]
            self.cls_page_number += 1
        await self.ensure_active()
        return self.cls_rows

    async def jin10_listing(self, page_number: int):
        await self.start()
        await self.checkpoint()
        url = (
            "https://xnews.jin10.com/"
            if page_number == 1
            else f"https://xnews.jin10.com/page/{page_number}"
        )
        await self.page.goto(url, wait_until="commit", timeout=120000)
        # 数据就绪不依赖前台动画帧；Xvfb 或后台页面可能暂停 requestAnimationFrame。
        await self.page.wait_for_function(
            "() => (window.__NUXT__?.data || []).some(d => Array.isArray(d.list))",
            polling=100,
            timeout=120000,
        )
        data = await self.page.evaluate(
            "() => (window.__NUXT__?.data || []).find(d => Array.isArray(d.list))?.list"
        )
        await self.ensure_active()
        return data

    async def jin10_detail(self, url: str):
        if not allowed_url(self.source, url, browser=True):
            raise CrawlError("UNEXPECTED_ORIGIN")
        await self.start()
        await self.checkpoint()
        await self.page.goto(url, wait_until="commit", timeout=120000)
        await self.page.wait_for_function(
            "() => (window.__NUXT__?.data || []).some(d => d.news)", polling=100, timeout=120000
        )
        data = await self.page.evaluate("""() => {
          const n = (window.__NUXT__?.data || []).find(d => d.news)?.news;
          if (!n) return null;
          return {id:n.id, title:n.title, content:n.content, access:n.access,
                  more:n.more, display_datetime:n.display_datetime};
        }""")
        await self.ensure_active()
        return data

    async def human_login(self):
        await self.start()
        # 从首次导航起进入人工登录状态，网络由浏览器原生处理。
        self.mode = "waiting_human"
        await self.open_login_page()
        if not await self.logged_in() and self.login_check == "not_authenticated":
            # 仅官方 SDK 的明确未登录结果才打开扫码框；异常不冒充未登录。
            await self.page.get_by_text("登录", exact=True).first.click(timeout=30000)
        # 即使已有登录，也保留手动会话，直到管理员显式验证结束或人工等待到期。
        await self.checkpoint(require_login=True)
        return {"login_state": "authenticated"}

    async def __aexit__(self, *_):
        if self.pulse:
            self.pulse.cancel()
            await asyncio.gather(self.pulse, return_exceptions=True)
        try:
            try:
                if self.context:
                    await self.context.close()
            finally:
                if self.playwright:
                    await self.playwright.stop()
        finally:
            for process in reversed(self.processes):
                await self.stop_process(process)
            if self.profile_lock:
                self.profile_lock.close()
            if self.temp:
                self.temp.cleanup()
            if self.source == "jin10":
                # 同一 worker 独占期间清理自己的状态，不删除持久 Profile。
                value = await self.resources.redis.get(self.state_key)
                if value and json.loads(value).get("session_id") == self.session_id:
                    await self.resources.redis.delete(self.state_key)
