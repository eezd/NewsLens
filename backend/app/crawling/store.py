import hashlib
import json
from datetime import datetime

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert

from app.ai.service import enqueue_analysis, lock_day
from app.core.time import SHANGHAI, utcnow
from app.crawling.jin10_auth import AUTH_KEY
from app.crawling.transport import CrawlError
from app.db.models import AppSetting, DailyReport, Job, NewsAnalysis, NewsArticle, SourceState
from app.services.jobs import JobQueue
from app.services.news_scope import is_paid


def paid_key(source, item_id):
    # 仅保存不可逆标识，不保存标题、链接、正文或账号信息。
    return "crawl:paid:" + hashlib.sha256(f"{source}:{item_id}".encode()).hexdigest()[:48]


async def exclude_paid(session, source, item_id, existing):
    # 调用方已锁来源和对应原文；按应用关系删除分析，任务历史独立保留。
    await session.execute(
        insert(AppSetting).values(key=paid_key(source, item_id), value={}).on_conflict_do_nothing()
    )
    if existing is not None:
        await session.execute(delete(NewsAnalysis).where(NewsAnalysis.news_id == existing.id))
        await session.delete(existing)


def content_hash(article) -> str:
    return hashlib.sha256(
        json.dumps(
            [article.title, article.body, article.published_at.isoformat(), article.status],
            ensure_ascii=False,
        ).encode()
    ).hexdigest()


class CrawlStore:
    def __init__(self, resources, queue, lease, source):
        self.resources = resources
        self.queue = queue
        self.lease = lease
        self.source = source
        self.historical = lease.kind == "crawl_backfill"
        self.column = "backfill_checkpoint" if self.historical else "incremental_checkpoint"

    async def state(self):
        async with self.resources.sessions() as session:
            state = await session.get(SourceState, self.source)
            if state is None or not state.enabled:
                raise CrawlError("SOURCE_DISABLED")
            return state

    async def locked(self, session, start_at):
        job = (
            await session.execute(select(Job).where(JobQueue.owned(self.lease)).with_for_update())
        ).scalar_one_or_none()
        if job is None:
            raise CrawlError("LEASE_LOST")
        state = (
            await session.execute(
                select(SourceState).where(SourceState.source == self.source).with_for_update()
            )
        ).scalar_one()
        if not state.enabled:
            raise CrawlError("SOURCE_DISABLED")
        if state.backfill_start_at != start_at:
            raise CrawlError("SETTINGS_CHANGED")
        return job, state

    async def discarded_ids(self, articles):
        async with self.resources.sessions() as session:
            keys = {paid_key(self.source, a.source_item_id): a.source_item_id for a in articles}
            paid = await session.scalars(
                select(AppSetting.key).where(AppSetting.key.in_(keys.keys()))
            )
            return {keys[key] for key in paid} | set(
                await session.scalars(
                    select(NewsArticle.source_item_id).where(
                        NewsArticle.source == self.source,
                        NewsArticle.source_item_id.in_([item.source_item_id for item in articles]),
                        NewsArticle.content_status == "discarded",
                    )
                )
            )

    async def save(self, articles, checkpoint, start_at, continuation=None):
        # 短事务锁定同一任务的有效租约；取消、过期或旧代次一律不能提交新闻或断点。
        async with self.resources.sessions.begin() as session:
            job, state = await self.locked(session, start_at)
            invalidated_days = set()
            changed_ids = []
            saved = 0
            for item in articles:
                digest = content_hash(item)
                values = dict(
                    source=self.source,
                    source_item_id=item.source_item_id,
                    canonical_url=item.source_url,
                    title=item.title,
                    body_text=item.body,
                    published_at=item.published_at,
                    fetched_at=utcnow(),
                    content_status=item.status,
                    content_hash=digest,
                    raw_payload={**item.raw, "author": item.author, "error": item.error},
                )
                statement = insert(NewsArticle).values(**values)
                # 单 source 写锁由领取/进程锁保证，行锁仍负责版本判断。
                existing = (
                    await session.execute(
                        select(NewsArticle)
                        .where(
                            NewsArticle.source == self.source,
                            NewsArticle.source_item_id == item.source_item_id,
                        )
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if existing is not None and existing.content_status == "discarded":
                    continue
                if is_paid(self.source, item.raw, item.error):
                    if existing is not None:
                        invalidated_days.add(existing.published_at.astimezone(SHANGHAI).date())
                    await exclude_paid(session, self.source, item.source_item_id, existing)
                    continue
                saved += 1
                if existing is None:
                    created_id = await session.scalar(statement.returning(NewsArticle.id))
                    changed_ids.append(created_id)
                elif item.status == "pending" and existing.content_status == "ready":
                    # 暂时网络失败不能用列表摘要覆盖已保存的全文。
                    existing.fetched_at = utcnow()
                else:
                    if item.error == "EMPTY_DETAIL":
                        retries = existing.raw_payload.get("empty_retries", 0)
                        if item.count_empty_retry and self.lease.payload.get("empty_only"):
                            retries += 1
                        if retries:
                            values["raw_payload"]["empty_retries"] = retries
                    changed = existing.content_hash != digest
                    # 新增与补齐的新闻没有旧引用，保留已发布日报直至新版原子替换。
                    if changed and existing.content_status == "ready":
                        invalidated_days.update(
                            {
                                existing.published_at.astimezone(SHANGHAI).date(),
                                item.published_at.astimezone(SHANGHAI).date(),
                            }
                        )
                    for name, value in values.items():
                        setattr(existing, name, value)
                    if changed:
                        existing.revision += 1
                        changed_ids.append(existing.id)
                        await session.execute(
                            update(NewsAnalysis)
                            .where(
                                NewsAnalysis.news_id == existing.id,
                                NewsAnalysis.is_current.is_(True),
                            )
                            .values(is_current=False)
                        )
            await session.flush()
            for article_id in changed_ids:
                article = await session.get(NewsArticle, article_id)
                await enqueue_analysis(
                    self.resources, self.queue, session, article, historical=self.historical
                )
            if invalidated_days:
                for day in sorted(invalidated_days):
                    await lock_day(session, day)
                await session.execute(
                    update(DailyReport)
                    .where(
                        DailyReport.report_date.in_(invalidated_days),
                        DailyReport.is_current.is_(True),
                    )
                    .values(is_current=False)
                )
            if checkpoint is not None:
                setattr(state, self.column, checkpoint)
                state.last_error = checkpoint.get("error")
                if checkpoint.get("complete"):
                    state.last_success_at = utcnow()
            state.adapter_ready = True
            job.progress = {"source": self.source, "saved": saved, "checkpoint": checkpoint}
            if continuation:
                # 父任务终态与后继入队原子提交；取消先获得锁时不能产生后继。
                job.status = "succeeded"
                job.result = {"listing_coverage": "continued"}
                job.completed_at = utcnow()
                job.lease_expires_at = None
                payload = dict(self.lease.payload)
                if checkpoint.get("realtime_version"):
                    payload["cycle_id"] = checkpoint["cycle_id"]
                # continuation 去重键来自保存的断点，和新闻写入在同一事务。
                key = (
                    "crawl:continue:"
                    + hashlib.sha256(
                        json.dumps([str(self.lease.id), checkpoint], sort_keys=True).encode()
                    ).hexdigest()
                )
                await session.execute(
                    insert(Job)
                    .values(
                        kind=self.lease.kind,
                        payload=payload,
                        dedupe_key=key,
                        priority=100 if self.historical else 10,
                    )
                    .on_conflict_do_nothing(index_elements=[Job.dedupe_key])
                )

    async def error(self, error: str, start_at: datetime):
        async with self.resources.sessions.begin() as session:
            _, state = await self.locked(session, start_at)
            state.last_error = error
            if self.source == "jin10" and error == "HUMAN_WAIT_EXPIRED":
                auth = await session.get(AppSetting, AUTH_KEY)
                if not auth or auth.value.get("state") != "available":
                    state.login_state = "manual_recovery_required"
