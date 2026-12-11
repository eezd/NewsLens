import asyncio
import json
import math
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

import aiohttp

from app.services.rate_limits import RateLimitSettings, load_rate_limit

# Redis TIME 保证多 worker 共用同一时钟；每次实际请求都要独立占额。
ACQUIRE = """
local t = redis.call('TIME')
local now = t[1] * 1000 + math.floor(t[2] / 1000)
local blocked = tonumber(redis.call('GET', KEYS[2]) or '0')
local previous = tonumber(redis.call('GET', KEYS[3]) or '0')
local wait = math.max(0, blocked - now, previous + tonumber(ARGV[3]) - now)
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - tonumber(ARGV[1]))
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[2]) then
    local first = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
    wait = math.max(wait, tonumber(first[2]) + tonumber(ARGV[1]) - now)
end
if wait > 0 then return wait end
redis.call('ZADD', KEYS[1], now, ARGV[4])
redis.call('PEXPIRE', KEYS[1], ARGV[1])
redis.call('SET', KEYS[3], now, 'PX', ARGV[1])
return 0
"""
COOLDOWN = """
local t = redis.call('TIME')
local now = t[1] * 1000 + math.floor(t[2] / 1000)
local deadline = math.max(tonumber(redis.call('GET', KEYS[1]) or '0'), now + ARGV[1])
redis.call('SET', KEYS[1], deadline, 'PX', deadline - now)
return deadline - now
"""


class CrawlError(Exception):
    """只包含白名单错误码，不拼接响应正文、URL 参数或底层异常。"""


class SourceLimiter:
    def __init__(self, redis, prefix: str, source: str, *, sessions=None):
        self.redis = redis
        self.base = f"{prefix}crawl:rate:{source}"
        self.source = source
        self.sessions = sessions
        self.guard = None

    async def acquire(self):
        while True:
            settings = RateLimitSettings()
            if self.sessions is not None:
                # 每次占额前读已提交配置；数据库/配置错误同 Redis 故障一样停止请求。
                async with self.sessions() as session:
                    settings = await load_rate_limit(session, self.source)
            wait = await self.redis.eval(
                ACQUIRE,
                3,
                self.base + ":window",
                self.base + ":cooldown",
                self.base + ":last",
                60000,
                settings.requests_per_minute,
                settings.min_interval_ms,
                uuid4().hex,
            )
            if not wait:
                if self.guard:
                    await self.guard()
                return
            # 有界等待后重读配置，使已经等待的任务也能应用管理员调整；不清空额度。
            await asyncio.sleep(min(wait / 1000, 1))

    async def cooldown(self, seconds: float):
        await self.redis.eval(COOLDOWN, 1, self.base + ":cooldown", max(1000, int(seconds * 1000)))


def retry_after(value: str | None) -> float:
    if value:
        try:
            seconds = float(value)
            return max(0, seconds) if math.isfinite(seconds) else 60
        except ValueError:
            try:
                return max(0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                pass
    return 60


HOSTS = {
    "wallstreetcn": {"wallstreetcn.com", "api.wscn.net"},
    "cls": {"www.cls.cn", "wwwjs.cls.cn", "cdnjs.cls.cn", "image.cls.cn"},
    "jin10": {"jin10.com", "weixin.qq.com", "reference-api.jin10.com"},
}


def allowed_url(source: str, url: str, *, browser: bool = False) -> bool:
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or parsed.username
            or parsed.password
            or parsed.port not in (None, 443)
        ):
            return False
    except ValueError:
        return False
    host = parsed.hostname or ""
    hosts = HOSTS[source]
    return host in hosts or (browser and any(host.endswith("." + h) for h in hosts))


class HttpTransport:
    def __init__(self, session: aiohttp.ClientSession, limiter: SourceLimiter, source: str):
        self.session = session
        self.limiter = limiter
        self.source = source

    async def get(self, url: str, *, headers=None) -> tuple[str, bytes]:
        current, content, _ = await self._get(url, headers=headers)
        return current, content

    async def _get(self, url: str, *, headers=None) -> tuple[str, bytes, bool]:
        request_headers = dict(headers or {})
        if urlsplit(url).scheme != "https" or urlsplit(url).netloc != "reference-api.jin10.com":
            request_headers = {k: v for k, v in request_headers.items() if k.lower() != "x-token"}
        for attempt in range(3):
            current = url
            try:
                for _ in range(6):
                    if not allowed_url(self.source, current):
                        raise CrawlError("UNEXPECTED_ORIGIN")
                    await self.limiter.acquire()
                    authenticated = self.source == "jin10" and any(
                        key.lower() == "x-token" and value for key, value in request_headers.items()
                    )
                    async with self.session.get(
                        current, allow_redirects=False, headers=request_headers
                    ) as response:
                        if response.status in (301, 302, 303, 307, 308):
                            location = response.headers.get("Location")
                            if not location:
                                raise CrawlError("INVALID_REDIRECT")
                            target = urljoin(current, location)
                            before, after = urlsplit(current), urlsplit(target)
                            if (before.scheme, before.netloc) != (after.scheme, after.netloc):
                                request_headers = {
                                    k: v
                                    for k, v in request_headers.items()
                                    if k.lower() != "x-token"
                                }
                            current = target
                            continue
                        if response.status == 429:
                            await self.limiter.cooldown(
                                retry_after(response.headers.get("Retry-After"))
                            )
                            raise CrawlError("RATE_LIMITED")
                        if response.status == 401 and authenticated:
                            raise CrawlError("AUTH_EXPIRED")
                        if response.status in (401, 403):
                            raise CrawlError("ACCESS_RESTRICTED")
                        if response.status >= 500:
                            raise CrawlError("UPSTREAM_UNAVAILABLE")
                        if response.status != 200:
                            raise CrawlError("UNEXPECTED_HTTP_STATUS")
                        # 原始响应不写日志；限制单篇/列表大小，不能静默截断。
                        content = bytearray()
                        async for chunk in response.content.iter_chunked(65536):
                            content.extend(chunk)
                            if len(content) > 8 * 1024 * 1024:
                                raise CrawlError("RESPONSE_TOO_LARGE")
                        return current, bytes(content), authenticated
                raise CrawlError("TOO_MANY_REDIRECTS")
            except (aiohttp.ClientError, TimeoutError) as error:
                if attempt == 2:
                    raise CrawlError("NETWORK_ERROR") from error
            except CrawlError as error:
                if str(error) not in ("RATE_LIMITED", "UPSTREAM_UNAVAILABLE") or attempt == 2:
                    raise
            await asyncio.sleep(2**attempt)
        raise AssertionError("不可达")

    async def json(self, url: str, *, headers=None) -> dict:
        _, content, authenticated = await self._get(url, headers=headers)
        try:
            result = json.loads(content)
        except (ValueError, UnicodeError) as error:
            raise CrawlError("INVALID_JSON") from error
        if not isinstance(result, dict):
            raise CrawlError("INVALID_JSON_SHAPE")
        if self.source == "jin10" and result.get("status") == 401:
            raise CrawlError("AUTH_EXPIRED" if authenticated else "ACCESS_RESTRICTED")
        return result
