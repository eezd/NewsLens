"""自动实时增量与手动历史回补分离，PG jobs 仍是唯一持久队列。"""

import contextlib
import hashlib
import json
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import and_, func, select

from app.core.time import utcnow
from app.crawling.coverage import completed_ranges, merge_ranges
from app.crawling.jin10 import ADAPTER_VERSION
from app.crawling.transport import CrawlError
from app.db.models import Job, NewsArticle, SourceState
from app.services.news_scope import news_scope_clause

POLL_SECONDS = 60
REALTIME_VERSION = 1
EMPTY_RETRY_DELAY = timedelta(minutes=15)
EMPTY_RETRY_LIMIT = 3


def empty_detail_due(now):
    return and_(
        NewsArticle.content_status == "pending",
        NewsArticle.raw_payload["error"].astext == "EMPTY_DETAIL",
        NewsArticle.fetched_at <= now - EMPTY_RETRY_DELAY,
        func.coalesce(NewsArticle.raw_payload["empty_retries"].astext, "0").in_(
            [str(i) for i in range(EMPTY_RETRY_LIMIT)]
        ),
    )


class RealtimeScheduler:
    def __init__(self, resources, queue):
        self.resources, self.queue = resources, queue

    async def tick(self):
        now = utcnow()
        async with self.resources.sessions.begin() as session:
            states = await session.scalars(
                select(SourceState)
                .where(SourceState.enabled.is_(True))
                .order_by(SourceState.source)
                .with_for_update(skip_locked=True)
            )
            for state in states:
                existing = await session.scalar(
                    select(Job.id)
                    .where(
                        Job.kind == "crawl_incremental",
                        Job.payload["source"].astext == state.source,
                        (Job.status.in_(["queued", "running", "waiting_human"]))
                        | (Job.enqueued_at > now - timedelta(seconds=POLL_SECONDS)),
                    )
                    .limit(1)
                )
                if not existing:
                    await self.queue.enqueue(
                        "crawl_incremental",
                        {"source": state.source, "cycle_id": uuid4().hex},
                        f"crawl:realtime:{state.source}:{int(now.timestamp()) // POLL_SECONDS}",
                        session=session,
                    )
                # 空正文补抓与实时列表采集独立调度。实时任务持续运行时也要检查到期补抓。
                await self.schedule_empty_details(session, state, now)

    async def schedule_empty_details(self, session, state, now):
        recent = select(Job.id).where(
            Job.kind == "crawl_details",
            Job.payload["source"].astext == state.source,
            Job.status.in_(["queued", "running"]) | (Job.enqueued_at > now - EMPTY_RETRY_DELAY),
        )
        due = await session.scalar(
            select(NewsArticle.id)
            .where(
                NewsArticle.source == state.source,
                NewsArticle.published_at >= state.backfill_start_at,
                news_scope_clause(),
                empty_detail_due(now),
                ~recent.exists(),
            )
            .limit(1)
        )
        if due:
            bucket = int(now.timestamp() // EMPTY_RETRY_DELAY.total_seconds())
            await self.queue.enqueue(
                "crawl_details",
                {"source": state.source, "empty_only": True},
                f"crawl:empty:{state.source}:{bucket}",
                session=session,
            )


async def collect_realtime(service, lease, payload, store, state):
    source, start = payload["source"], state.backfill_start_at
    previous = dict(state.incremental_checkpoint)
    if source == "jin10" and previous.get("adapter_version") != ADAPTER_VERSION:
        previous = {}
    proven = completed_ranges(previous)
    # 旧增量曾经承担历史扫描；不能沿用其深页码继续自动回补。
    if previous.get("realtime_version") != REALTIME_VERSION:
        previous = {
            "high_water": previous.get("high_water") if previous.get("complete") else None,
            "coverage_ranges": [[a.isoformat(), b.isoformat()] for a, b in proven],
        }
    cycle_id = payload.get("cycle_id") or uuid4().hex
    continuing = previous.get("cycle_id") == cycle_id and not previous.get("cycle_done")
    checkpoint = (
        previous
        if continuing
        else {
            "high_water": previous.get("high_water"),
            "coverage_ranges": [[a.isoformat(), b.isoformat()] for a, b in proven],
            "cycle_started_at": utcnow().isoformat(),
            "coverage_gaps": previous.get("coverage_gaps", []),
        }
    )
    checkpoint.update(realtime_version=REALTIME_VERSION, cycle_id=cycle_id)
    if source == "jin10":
        checkpoint["adapter_version"] = ADAPTER_VERSION
    frontier = datetime.fromisoformat(checkpoint["cycle_started_at"])
    floor = (
        datetime.fromisoformat(checkpoint["high_water"]) if checkpoint.get("high_water") else None
    )
    cursor = checkpoint.get("cursor")
    seen = set(checkpoint.get("page_hashes", []))
    saved = 0
    try:
        async with service.runtime(source, lease, store, state) as (adapter, http, browser):
            for batch in range(3):
                listing = await adapter.listing(http, browser, cursor)
                if not listing.articles:
                    # 已有高水位却触不到它：记录缺口，并使下个周期返回首页而非永远重试空页。
                    if floor is None or cursor is None:
                        raise CrawlError("EMPTY_REALTIME_LISTING")
                    checkpoint["coverage_gaps"] = [
                        *checkpoint.get("coverage_gaps", []),
                        [floor.isoformat(), frontier.isoformat()],
                    ]
                    checkpoint.update(
                        cursor=None,
                        high_water=frontier.isoformat(),
                        cycle_done=True,
                        complete=False,
                        error="HISTORY_WINDOW_EXHAUSTED",
                    )
                    await store.save([], checkpoint, start)
                    raise CrawlError("HISTORY_WINDOW_EXHAUSTED")
                dates = [item.published_at for item in listing.articles]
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
                        if str(error) in ("RATE_LIMITED", "NETWORK_ERROR"):
                            articles.append(item)
                            checkpoint["error"] = str(error)
                            await store.save(articles, checkpoint, start)
                            raise
                    articles.append(item)
                # 严格小于，避免同秒发布的文章横跨分页时提前停止。
                covered = floor is not None and max(dates) < floor
                baseline = floor is None
                gap = listing.exhausted and not covered and not baseline
                done = baseline or covered or gap
                ranges = merge_ranges([*proven, (floor, frontier)] if covered else proven)
                if gap:
                    checkpoint["coverage_gaps"] = [
                        *checkpoint.get("coverage_gaps", []),
                        [floor.isoformat(), frontier.isoformat()],
                    ]
                checkpoint.update(
                    cursor=None if done else listing.cursor,
                    high_water=frontier.isoformat() if done else checkpoint.get("high_water"),
                    cycle_done=done,
                    complete=not gap and done,
                    page_hashes=[] if done else sorted(seen),
                    oldest_at=min(dates).isoformat(),
                    scanned_at=frontier.isoformat(),
                    coverage_ranges=[[a.isoformat(), b.isoformat()] for a, b in ranges],
                    error="HISTORY_WINDOW_EXHAUSTED" if gap else None,
                )
                saved += sum(not item.paid for item in articles)
                if batch < 2 or done:
                    await store.save(articles, checkpoint, start)
                if gap:
                    raise CrawlError("HISTORY_WINDOW_EXHAUSTED")
                if done:
                    return {
                        "source": source,
                        "saved": saved,
                        "listing_coverage": "baseline" if baseline else "complete",
                    }
                cursor = listing.cursor
        # 释放浏览器/Profile 后，再原子提交末页与同周期后继；回补仍低优先级。
        await store.save(articles, checkpoint, start, continuation=True)
        return {"source": source, "saved": saved, "listing_coverage": "continued"}
    except CrawlError as error:
        with contextlib.suppress(CrawlError):
            await store.error(str(error), start)
        raise
