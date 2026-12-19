import contextlib
import hashlib
import json
from datetime import datetime
from uuid import uuid4

import aiohttp
from sqlalchemy import and_, or_, select

from app.core.time import utcnow
from app.crawling.adapters import ADAPTERS, Article, Jin10Adapter
from app.crawling.browser import BrowserRuntime
from app.crawling.coverage import completed_ranges, merge_ranges
from app.crawling.jin10 import ADAPTER_VERSION, Jin10ApiClient
from app.crawling.jin10_auth import Jin10CredentialStore
from app.crawling.realtime import empty_detail_due
from app.crawling.store import CrawlStore
from app.crawling.transport import CrawlError, HttpTransport, SourceLimiter
from app.db.models import Job, NewsArticle, SourceState
from app.services.jobs import Handler, JobQueue
from app.services.news_scope import news_scope_clause


def make_queue(resources) -> JobQueue:
    queue = JobQueue(resources.sessions, {})
    service = CrawlService(resources, queue)
    # HTTP 只在 GET 层有限重试；任务层不叠加重试，不自动恢复人工会话。
    queue.handlers.update(
        {
            "crawl_sample": Handler(service.sample),
            "crawl_incremental": Handler(service.run),
            "crawl_backfill": Handler(service.run),
            "browser_login": Handler(service.login),
            "crawl_details": Handler(service.details),
        }
    )
    from app.ai.service import register_ai

    register_ai(resources, queue)
    return queue


async def enqueue_source(resources, source: str, mode: str):
    queue = make_queue(resources)
    async with resources.sessions.begin() as session:
        state = await session.get(SourceState, source, with_for_update=True)
        if state is None or not state.enabled:
            raise CrawlError("SOURCE_DISABLED")
        kind = "crawl_" + mode
        existing = await session.scalar(
            select(Job.id)
            .where(
                Job.kind == kind,
                Job.payload["source"].astext == source,
                Job.status.in_(["queued", "running", "waiting_human"]),
            )
            .order_by(Job.enqueued_at)
            .limit(1)
        )
        if existing:
            return existing
        payload = {"source": source}
        if mode == "backfill":
            payload["start_at"] = state.backfill_start_at.isoformat()
        if mode == "incremental":
            payload["cycle_id"] = uuid4().hex
        return await queue.enqueue(kind, payload, "crawl:manual:" + uuid4().hex, session=session)


class CrawlService:
    def __init__(self, resources, queue):
        self.resources = resources
        self.queue = queue

    def lease_guard(self, lease):
        async def guard():
            if not await self.queue.heartbeat(lease):
                raise CrawlError("LEASE_LOST")

        return guard

    def limiter(self, source, lease):
        limiter = SourceLimiter(
            self.resources.redis, self.resources.prefix, source, sessions=self.resources.sessions
        )
        limiter.guard = self.lease_guard(lease)
        return limiter

    @contextlib.asynccontextmanager
    async def runtime(self, source, lease, store, state):
        limiter = self.limiter(source, lease)
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=45),
            headers={"User-Agent": "NewsLens/0.2 (+news research)"},
            cookie_jar=aiohttp.DummyCookieJar() if source == "jin10" else None,
        ) as session:
            http = HttpTransport(session, limiter, source)
            if source == "jin10":
                client = Jin10ApiClient(
                    http, Jin10CredentialStore(self.resources), store, state.backfill_start_at
                )
                yield Jin10Adapter(client), http, None
            else:
                async with BrowserRuntime(
                    self.resources, source, self.lease_guard(lease), self.queue, lease
                ) as browser:
                    yield ADAPTERS[source], http, browser

    async def login(self, lease, payload):
        credentials = Jin10CredentialStore(self.resources)
        credentials.check_key()
        store = CrawlStore(self.resources, self.queue, lease, "jin10")
        state = await store.state()
        try:
            async with BrowserRuntime(
                self.resources, "jin10", self.lease_guard(lease), self.queue, lease
            ) as browser:
                result = await browser.human_login()
                token = await browser.export_token()
                async with self.resources.sessions.begin() as session:
                    _, current = await store.locked(session, state.backfill_start_at)
                    await credentials.save(token, session)
                    current.login_state = "authenticated"
                return result
        except CrawlError as error:
            with contextlib.suppress(CrawlError):
                await store.error(str(error), state.backfill_start_at)
            raise

    async def sample(self, lease, payload):
        """仅首页最多三篇；不把抽样当列表覆盖，不修改任何回补/增量断点。"""
        source = payload["source"]
        store = CrawlStore(self.resources, self.queue, lease, source)
        state = await store.state()
        articles = []
        async with self.runtime(source, lease, store, state) as (adapter, http, browser):
            listing = await adapter.listing(http, browser)
            candidates = sorted(
                (a for a in listing.articles if a.published_at >= state.backfill_start_at),
                key=lambda a: a.published_at,
                reverse=True,
            )[:3]
            if not candidates:
                raise CrawlError("EMPTY_SAMPLE")
            discarded = await store.discarded_ids(candidates)
            for item in candidates:
                if item.source_item_id in discarded:
                    continue
                try:
                    item = await adapter.detail(http, browser, item)
                except CrawlError as error:
                    item.status = "restricted" if str(error) == "ACCESS_RESTRICTED" else "pending"
                    item.error = str(error)
                    if str(error) in ("RATE_LIMITED", "NETWORK_ERROR", "UPSTREAM_UNAVAILABLE"):
                        articles.append(item)
                        await store.save(articles, None, state.backfill_start_at)
                        raise
                articles.append(item)
            await store.save(articles, None, state.backfill_start_at)
        return {
            "source": source,
            "sampled": len(articles),
            "ready": sum(a.status == "ready" for a in articles),
            "restricted": sum(a.status == "restricted" for a in articles),
            "pending": sum(a.status == "pending" for a in articles),
            "listing_coverage": "not_checked",
        }

    async def details(self, lease, payload):
        source = payload["source"]
        store = CrawlStore(self.resources, self.queue, lease, source)
        state = await store.state()
        eligible = NewsArticle.content_status == "pending"
        automatic = payload.get("empty_only", False)
        if automatic:
            eligible = empty_detail_due(utcnow())
        elif source == "jin10":
            credential = await Jin10CredentialStore(self.resources).credential()
            eligible = or_(
                eligible,
                and_(
                    NewsArticle.content_status == "restricted",
                    NewsArticle.raw_payload["auth_generation"].astext.is_distinct_from(
                        credential.generation
                    ),
                ),
            )
        async with self.resources.sessions() as session:
            rows = (
                await session.scalars(
                    select(NewsArticle)
                    .where(
                        NewsArticle.source == source,
                        news_scope_clause(),
                        eligible,
                        NewsArticle.published_at >= state.backfill_start_at,
                    )
                    .order_by(NewsArticle.fetched_at, NewsArticle.id)
                    .limit(20)
                )
            ).all()
        if not rows:
            return {"source": source, "retried": 0}
        articles = []
        async with self.runtime(source, lease, store, state) as (adapter, http, browser):
            for row in rows:
                item = Article(row.source_item_id, row.canonical_url, row.title, row.published_at)
                try:
                    item = await adapter.detail(http, browser, item)
                except CrawlError as error:
                    item.error = str(error)
                    if item.error == "ACCESS_RESTRICTED":
                        item.status = "restricted"
                    elif item.error != "EMPTY_DETAIL":
                        if automatic:
                            # 暂时网络故障保留空正文标记，但不消耗一次实际空正文重试。
                            item.error = "EMPTY_DETAIL"
                            item.count_empty_retry = False
                        articles.append(item)
                        await store.save(articles, None, state.backfill_start_at)
                        raise
                articles.append(item)
            await store.save(articles, None, state.backfill_start_at)
        return {"source": source, "retried": len(articles)}

    async def run(self, lease, payload):
        source = payload["source"]
        store = CrawlStore(self.resources, self.queue, lease, source)
        state = await store.state()
        start = state.backfill_start_at
        if not store.historical:
            from app.crawling.realtime import collect_realtime

            return await collect_realtime(self, lease, payload, store, state)
        if lease.kind == "crawl_backfill" and datetime.fromisoformat(payload["start_at"]) != start:
            raise CrawlError("SETTINGS_CHANGED")
        checkpoint = dict(getattr(state, store.column))
        if source == "jin10" and checkpoint.get("adapter_version") != ADAPTER_VERSION:
            # 栏目已切换为热点头条；其他栏目页码、高水位和覆盖证明不能复用。
            checkpoint = {}
        proven = completed_ranges(checkpoint)
        if checkpoint.get("error") in (
            "HISTORY_UNSUPPORTED",
            "HISTORY_GAP",
            "HISTORY_WINDOW_EXHAUSTED",
        ):
            checkpoint = {"high_water": checkpoint.get("high_water")}
        if checkpoint.get("complete"):
            # 增量从上一次完整扫描的高水位重新由首页扫描；历史完成后不重复启动。
            if store.historical:
                return {"source": source, "coverage": "already_complete"}
            checkpoint = {"high_water": checkpoint.get("high_water")}
        checkpoint["coverage_ranges"] = [
            [lower.isoformat(), upper.isoformat()] for lower, upper in proven
        ]
        floor = (
            datetime.fromisoformat(checkpoint["high_water"])
            if checkpoint.get("high_water")
            else start
        )
        cursor = checkpoint.get("cursor")
        latest = checkpoint.get("latest_at")
        seen = set(checkpoint.get("page_hashes", []))
        saved = 0
        try:
            async with self.runtime(source, lease, store, state) as (adapter, http, browser):
                for batch in range(3):
                    listing = await adapter.listing(http, browser, cursor)
                    if not listing.articles:
                        # 官网可见窗口耗尽不代表目标日期已覆盖，保存缺口且不重试同一空页。
                        error = (
                            "HISTORY_WINDOW_EXHAUSTED"
                            if source == "cls"
                            else "EMPTY_LISTING_WITHOUT_TIME_COVERAGE"
                        )
                        await store.save([], {**checkpoint, "error": error}, start)
                        raise CrawlError(error)
                    dates = [item.published_at for item in listing.articles]
                    newest = max(dates)
                    if latest is None or newest > datetime.fromisoformat(latest):
                        latest = newest.isoformat()
                    fingerprint = hashlib.sha256(
                        json.dumps([item.source_item_id for item in listing.articles]).encode()
                    ).hexdigest()
                    if fingerprint in seen or (
                        not listing.exhausted and str(listing.cursor) == str(cursor)
                    ):
                        raise CrawlError("PAGINATION_NOT_ADVANCING")
                    seen.add(fingerprint)
                    articles = []
                    discarded = await store.discarded_ids(listing.articles)
                    for item in listing.articles:
                        if item.published_at < start or item.source_item_id in discarded:
                            continue
                        try:
                            item = await adapter.detail(http, browser, item)
                        except CrawlError as error:
                            item.status = (
                                "restricted" if str(error) == "ACCESS_RESTRICTED" else "pending"
                            )
                            item.error = str(error)
                            # 429/网络故障不能逐篇放大请求；先保存已发现元数据再停止本任务。
                            if str(error) in (
                                "RATE_LIMITED",
                                "NETWORK_ERROR",
                            ):
                                articles.append(item)
                                await store.save(
                                    articles, {**checkpoint, "error": str(error)}, start
                                )
                                raise
                        articles.append(item)
                    covered = max(dates) <= floor
                    error = None
                    if listing.exhausted and not covered:
                        error = (
                            "HISTORY_UNSUPPORTED"
                            if not listing.history_supported
                            else "HISTORY_GAP"
                        )
                    # 详情未齐单独计数；列表覆盖和可分析完整性不得混为一谈。
                    scanned_at, oldest_at = utcnow(), min(dates)
                    ranges = merge_ranges([*proven, (oldest_at, scanned_at)] if covered else proven)
                    checkpoint = {
                        "cursor": None if covered else listing.cursor,
                        "latest_at": latest,
                        "high_water": max(datetime.fromisoformat(latest), floor).isoformat()
                        if covered
                        else checkpoint.get("high_water"),
                        "complete": covered,
                        "page_hashes": [] if covered else sorted(seen),
                        "scanned_at": scanned_at.isoformat(),
                        "oldest_at": oldest_at.isoformat(),
                        "coverage_ranges": [
                            [lower.isoformat(), upper.isoformat()] for lower, upper in ranges
                        ],
                        "pending_details": sum(
                            a.status != "ready" and not a.paid for a in articles
                        ),
                        "skipped_paid": sum(a.paid for a in articles),
                        "error": error,
                    }
                    if source == "jin10":
                        checkpoint["adapter_version"] = ADAPTER_VERSION
                    if batch < 2 or covered or error:
                        await store.save(articles, checkpoint, start)
                    # 最后一页与后继仍原子保存，但先退出浏览器上下文。
                    # 否则父任务提前终态会让另一个 worker 在 Profile 尚未释放时领取后继。
                    saved += sum(not item.paid for item in articles)
                    if error:
                        raise CrawlError(error)
                    if covered:
                        return {"source": source, "saved": saved, "listing_coverage": "complete"}
                    cursor = listing.cursor
            await store.save(articles, checkpoint, start, continuation=True)
            return {"source": source, "saved": saved, "listing_coverage": "continued"}
        except CrawlError as error:
            with contextlib.suppress(CrawlError):
                await store.error(str(error), start)
            raise
