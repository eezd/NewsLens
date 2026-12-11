import json
from datetime import date, timedelta
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import String, cast, func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.ai.client import MAX_INPUT_CHARS, AIClient
from app.ai.config import AIConfig, AIError, CredentialStore, digest
from app.ai.skills import (
    ANALYSIS_CONTRACT,
    DailyReportResult,
    NewsAnalysisResult,
    NewsAnalysisResultV2,
    ReadableNewsAnalysisResult,
)
from app.ai.source_weights import WEIGHT_GUIDANCE, load_source_weight, load_source_weight_snapshot
from app.api.errors import ApiError
from app.core.time import SHANGHAI, day_window, report_due_at, utcnow
from app.crawling.coverage import completed_ranges, merge_ranges
from app.db.models import DailyReport, Job, NewsAnalysis, NewsArticle, SourceState
from app.services.jobs import Handler, JobQueue
from app.services.news_scope import in_news_scope, news_scope_clause
from app.services.public import current_analyses
from app.services.reports import Coverage, require_publishable


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


async def lock_day(session, day):
    # 与采集失效、逐条发布共用短事务锁，不在网络等待期间占用连接。
    await session.execute(select(func.pg_advisory_xact_lock(2402, day.toordinal())))


async def owned(session, lease):
    job = await session.scalar(select(Job).where(JobQueue.owned(lease)).with_for_update())
    if not job:
        raise AIError("LEASE_LOST")
    return job


async def enqueue_analysis(resources, queue, session, article, *, historical=False, pinned=None):
    if article.content_status != "ready" or not article.body_text or not in_news_scope(article):
        return None
    pin = (
        pinned if pinned is not None else await CredentialStore(resources).pin("realtime", session)
    )
    if not pin:
        return None
    payload = {
        "news_id": str(article.id),
        "news_revision": article.revision,
        "historical": historical,
        **pin,
    }
    return await queue.enqueue(
        "analyze_news", payload, "analysis:" + digest(payload), session=session
    )


async def report_inputs(session, day: date):
    start, end = day_window(day)
    states = list(
        (
            await session.scalars(
                select(SourceState)
                .where(SourceState.enabled.is_(True))
                .order_by(SourceState.source)
            )
        ).all()
    )
    scanned = []
    for state in states:
        ranges = merge_ranges(
            [
                *completed_ranges(state.incremental_checkpoint),
                *completed_ranges(state.backfill_checkpoint),
            ]
        )
        if state.backfill_start_at <= start and any(
            lower <= start and upper >= end for lower, upper in ranges
        ):
            scanned.append(state.source)
    articles = list(
        (
            await session.scalars(
                select(NewsArticle)
                .where(
                    NewsArticle.published_at >= start,
                    NewsArticle.published_at < end,
                    news_scope_clause(),
                )
                .order_by(NewsArticle.id)
            )
        ).all()
    )
    pairs = await current_analyses(session, start, end)
    pair_ids = {article.id for _, article in pairs}
    coverage = Coverage(
        enabled_sources=[s.source for s in states],
        scanned_sources=scanned,
        pending_details=sum(a.content_status not in ("ready", "restricted") for a in articles),
        restricted_articles=sum(a.content_status == "restricted" for a in articles),
        missing_analyses=sum(a.id not in pair_ids for a in articles),
    )
    weights = {
        source: await load_source_weight_snapshot(session, source)
        for source in sorted({article.source for _, article in pairs})
    }
    snapshot = [
        {
            "analysis_id": str(analysis.id),
            "news_id": str(article.id),
            "news_revision": article.revision,
            **weights[article.source],
        }
        for analysis, article in sorted(pairs, key=lambda pair: str(pair[0].id))
    ]
    inputs = [
        {
            "analysis_id": str(analysis.id),
            "source": article.source,
            "source_weight": weights[article.source]["source_weight"],
            "published_at": article.published_at.isoformat(),
            "result": ReadableNewsAnalysisResult.model_validate(analysis.result).model_dump(),
        }
        for analysis, article in sorted(pairs, key=lambda pair: str(pair[0].id))
    ]
    return coverage, snapshot, inputs


def references(snapshot):
    return {UUID(row["analysis_id"]) for row in snapshot}


def batches(nodes, budget):
    """稳定按输入顺序分批，不截断单项；超限明确失败。"""
    result = []
    group = []
    for node in nodes:
        if len(encode([node])) > budget:
            raise AIError("SINGLE_INPUT_TOO_LARGE")
        if group and len(encode([*group, node])) > budget:
            result.append(group)
            group = []
        group.append(node)
    if group:
        result.append(group)
    return result


class AIService:
    def __init__(self, resources, queue):
        self.resources = resources
        self.queue = queue
        self.credentials = CredentialStore(resources)

    async def context(self, payload, purpose):
        value = await self.credentials.snapshot(payload["config_hash"])
        if value["purpose"] != purpose or value["skill"]["hash"] != payload["skill_hash"]:
            raise AIError("CONFIG_SNAPSHOT_MISMATCH")
        client = AIClient(
            AIConfig.model_validate(value["config"]), self.credentials.decrypt(value, purpose)
        )
        return value, client

    async def analyze(self, lease, payload):
        value, client = await self.context(payload, "realtime")
        news_id = UUID(payload["news_id"])
        async with self.resources.sessions() as session:
            article = await session.get(NewsArticle, news_id)
            if not article or article.revision != payload["news_revision"]:
                raise AIError("ARTICLE_CHANGED")
            if (
                article.content_status != "ready"
                or not article.body_text
                or not in_news_scope(article)
            ):
                raise AIError("ARTICLE_NOT_READY")
            statement = select(NewsAnalysis).where(
                NewsAnalysis.news_id == news_id,
                NewsAnalysis.news_revision == article.revision,
                NewsAnalysis.skill_hash == payload["skill_hash"],
                NewsAnalysis.config_hash == payload["config_hash"],
                NewsAnalysis.status == "published",
            )
            existing = await session.scalar(statement)
            if existing and existing.is_current:
                return {"analysis_id": str(existing.id), "already_published": True}
            data = {
                "title": article.title,
                "source": article.source,
                "source_weight": (await load_source_weight(session, article.source)).weight,
                "published_at": article.published_at.isoformat(),
                "body": article.body_text,
            }
        schema = (
            NewsAnalysisResultV2
            if value.get("analysis_schema_version") == 2
            else NewsAnalysisResult
        )
        system = value["skill"]["content"] + "\n" + WEIGHT_GUIDANCE
        if schema is NewsAnalysisResultV2:
            system += "\n" + ANALYSIS_CONTRACT
        response = await client.complete(system, encode(data))
        try:
            result = schema.model_validate_json(response.text).model_dump(mode="json")
        except ValidationError as error:
            raise AIError("ANALYSIS_SCHEMA_INVALID") from error
        async with self.resources.sessions.begin() as session:
            await owned(session, lease)
            current = await session.get(NewsArticle, news_id, with_for_update=True)
            if (
                not current
                or current.revision != payload["news_revision"]
                or current.content_status != "ready"
                or not in_news_scope(current)
            ):
                raise AIError("ARTICLE_CHANGED")
            day = current.published_at.astimezone(SHANGHAI).date()
            await lock_day(session, day)
            await session.execute(
                update(NewsAnalysis)
                .where(NewsAnalysis.news_id == news_id, NewsAnalysis.is_current.is_(True))
                .values(is_current=False)
            )
            values = dict(
                news_id=news_id,
                news_revision=current.revision,
                skill_hash=payload["skill_hash"],
                config_hash=payload["config_hash"],
                model_id=value["config"]["model_id"],
                reasoning_effort=value["config"]["reasoning_effort"],
                result=result,
                usage=response.usage,
                status="published",
                is_current=True,
                generated_at=utcnow(),
            )
            statement = insert(NewsAnalysis).values(**values)
            analysis_id = await session.scalar(
                statement.on_conflict_do_update(
                    constraint="uq_analysis_version", set_=values
                ).returning(NewsAnalysis.id)
            )
            await session.execute(
                update(DailyReport)
                .where(DailyReport.report_date == day, DailyReport.is_current.is_(True))
                .values(is_current=False)
            )
        return {"analysis_id": str(analysis_id)}

    async def daily(self, lease, payload):
        day = date.fromisoformat(payload["report_date"])
        if utcnow() < report_due_at(day):
            raise AIError("REPORT_NOT_DUE")
        value, client = await self.context(payload, "daily")
        async with self.resources.sessions() as session:
            coverage, snapshot, inputs = await report_inputs(session, day)
            require_publishable(coverage, references(snapshot), references(snapshot))
            job = await session.get(Job, lease.id)
            progress = dict(job.progress)
        input_hash = digest(snapshot)
        if progress and progress.get("input_hash") != input_hash:
            raise AIError("REPORT_INPUT_CHANGED")
        # 每层节点携带原始 analysis_ids。已完成批次持久化，可由显式重试复用。
        nodes = progress.get("nodes") or [
            {
                "analysis_ids": [item["analysis_id"]],
                "analysis": item,
                "source_weights": {item["analysis_id"]: item["source_weight"]},
            }
            for item in inputs
        ]
        level = progress.get("level", 0)
        completed = progress.get("completed", [])
        system = value["skill"]["content"] + "\n" + WEIGHT_GUIDANCE
        budget = MAX_INPUT_CHARS - len(system) - 256
        usage = progress.get("usage", [])
        while True:
            groups = batches(nodes, budget)
            if level and len(groups) == len(nodes) and len(nodes) > 1:
                raise AIError("REPORT_CANNOT_REDUCE_WITHOUT_LOSS")
            for index in range(len(completed), len(groups)):
                group = groups[index]
                response = await client.complete(
                    system, encode({"date": str(day), "inputs": group})
                )
                subset = {UUID(item_id) for node in group for item_id in node["analysis_ids"]}
                try:
                    result = DailyReportResult.model_validate_json(response.text)
                    result.validate_references(subset)
                except (ValueError, ValidationError) as error:
                    raise AIError("REPORT_SCHEMA_OR_REFERENCES_INVALID") from error
                completed.append(
                    {
                        "analysis_ids": sorted(map(str, subset)),
                        "source_weights": {
                            analysis_id: weight
                            for node in group
                            for analysis_id, weight in node["source_weights"].items()
                        },
                        "result": result.model_dump(mode="json"),
                    }
                )
                usage.append(response.usage)
                if not await self.queue.progress(
                    lease,
                    {
                        "input_hash": input_hash,
                        "nodes": nodes,
                        "level": level,
                        "completed": completed,
                        "usage": usage,
                    },
                ):
                    raise AIError("LEASE_LOST")
            if len(completed) == 1:
                final = DailyReportResult.model_validate(completed[0]["result"])
                final.validate_references(references(snapshot))
                break
            nodes, completed = completed, []
            level += 1
            if not await self.queue.progress(
                lease,
                {
                    "input_hash": input_hash,
                    "nodes": nodes,
                    "level": level,
                    "completed": [],
                    "usage": usage,
                },
            ):
                raise AIError("LEASE_LOST")
        async with self.resources.sessions.begin() as session:
            await owned(session, lease)
            await session.scalars(
                select(SourceState).order_by(SourceState.source).with_for_update()
            )
            await lock_day(session, day)
            current_coverage, current_snapshot, _ = await report_inputs(session, day)
            require_publishable(
                current_coverage, references(snapshot), references(current_snapshot)
            )
            if digest(current_snapshot) != input_hash:
                raise AIError("REPORT_INPUT_CHANGED")
            revision = (
                await session.scalar(
                    select(func.max(DailyReport.revision)).where(DailyReport.report_date == day)
                )
            ) or 0
            await session.execute(
                update(DailyReport)
                .where(DailyReport.report_date == day, DailyReport.is_current.is_(True))
                .values(is_current=False)
            )
            values = dict(
                report_date=day,
                revision=revision + 1,
                input_snapshot=snapshot,
                input_hash=input_hash,
                skill_hash=payload["skill_hash"],
                config_hash=payload["config_hash"],
                model_id=value["config"]["model_id"],
                result=final.model_dump(mode="json"),
                coverage=current_coverage.model_dump(mode="json"),
                usage={"requests": usage},
                status="published",
                is_current=True,
                generated_at=utcnow(),
                published_at=utcnow(),
            )
            statement = insert(DailyReport).values(**values)
            report_id = await session.scalar(
                statement.on_conflict_do_update(
                    constraint="uq_report_input",
                    set_={k: v for k, v in values.items() if k != "revision"},
                ).returning(DailyReport.id)
            )
        return {"report_id": str(report_id), "inputs": len(snapshot)}

    async def tick(self):
        """独立 worker 的短事务补漏；只有管理员显式启用的链路才入队。"""
        async with self.resources.sessions.begin() as session:
            rt = await self.credentials.current("realtime", session=session)
            rt_pin = (
                await self.credentials.pin("realtime", session) if rt and rt["enabled"] else None
            )
            if rt_pin:
                rows = (
                    await session.scalars(
                        select(NewsArticle)
                        .where(
                            NewsArticle.content_status == "ready",
                            news_scope_clause(),
                            NewsArticle.fetched_at >= self.credentials.activated(rt),
                            ~select(Job.id)
                            .where(
                                Job.kind == "analyze_news",
                                Job.payload["news_id"].astext == cast(NewsArticle.id, String),
                                Job.payload["news_revision"].as_integer() == NewsArticle.revision,
                                Job.payload["config_hash"].astext == rt_pin["config_hash"],
                                Job.payload["skill_hash"].astext == rt_pin["skill_hash"],
                            )
                            .exists(),
                            ~select(NewsAnalysis.id)
                            .where(
                                NewsAnalysis.news_id == NewsArticle.id,
                                NewsAnalysis.news_revision == NewsArticle.revision,
                                NewsAnalysis.is_current.is_(True),
                                NewsAnalysis.status == "published",
                            )
                            .exists(),
                        )
                        .order_by(NewsArticle.fetched_at, NewsArticle.id)
                        .limit(100)
                    )
                ).all()
                for article in rows:
                    await enqueue_analysis(
                        self.resources, self.queue, session, article, pinned=rt_pin
                    )
            daily = await self.credentials.current("daily", session=session)
            if not daily or not daily["enabled"]:
                return
            daily_pin = await self.credentials.pin("daily", session)
            if not daily_pin:
                return
            earliest = await session.scalar(
                select(func.min(SourceState.backfill_start_at)).where(SourceState.enabled.is_(True))
            )
            if earliest is None:
                return
            start = earliest.astimezone(SHANGHAI).date()
            today = utcnow().astimezone(SHANGHAI).date()
            day = start
            count = 0
            while day < today and count < 8:
                if utcnow() >= report_due_at(day):
                    coverage, snapshot, _ = await report_inputs(session, day)
                    if coverage.complete and snapshot:
                        current = await session.scalar(
                            select(DailyReport).where(
                                DailyReport.report_date == day,
                                DailyReport.is_current.is_(True),
                                DailyReport.status == "published",
                            )
                        )
                        if not current or current.input_hash != digest(snapshot):
                            data = daily_payload(day, daily_pin)
                            existing = await session.scalar(
                                select(Job.id).where(
                                    Job.dedupe_key.in_(
                                        [
                                            "daily:"
                                            + digest([{**data, "historical": historical}, snapshot])
                                            for historical in (False, True)
                                        ]
                                    )
                                )
                            )
                            if existing is None:
                                await enqueue_daily(
                                    self.resources,
                                    self.queue,
                                    session,
                                    day,
                                    snapshot,
                                    pinned=daily_pin,
                                )
                                count += 1
                day += timedelta(days=1)


def daily_payload(day, pin):
    return {
        "report_date": str(day),
        "historical": day < utcnow().astimezone(SHANGHAI).date() - timedelta(days=1),
        **pin,
    }


async def enqueue_daily(resources, queue, session, day, snapshot=None, *, pinned=None):
    # 与来源设置串行化，并在锁内重新判定，不信任按钮或锁前检查。
    await session.scalars(select(SourceState).order_by(SourceState.source).with_for_update())
    if utcnow() < report_due_at(day):
        raise ApiError(409, "未到次日 08:00，不能生成正式日报")
    coverage, current_snapshot, _ = await report_inputs(session, day)
    if not coverage.complete or not current_snapshot:
        raise ApiError(409, "来源覆盖、全文或逐条分析不完整，不能生成正式日报")
    if snapshot is not None and snapshot != current_snapshot:
        raise ApiError(409, "日报输入快照已变化，请重新检查")
    snapshot = current_snapshot
    pin = pinned if pinned is not None else await CredentialStore(resources).pin("daily", session)
    if not pin:
        raise AIError("AI_NOT_ENABLED")
    data = daily_payload(day, pin)
    return await queue.enqueue(
        "build_daily_report", data, "daily:" + digest([data, snapshot]), session=session
    )


def register_ai(resources, queue):
    service = AIService(resources, queue)
    queue.handlers.update(
        {"analyze_news": Handler(service.analyze), "build_daily_report": Handler(service.daily)}
    )
    return service
