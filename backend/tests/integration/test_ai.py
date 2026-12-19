import json
from datetime import date, datetime, timedelta

import pytest
from aiohttp import web
from sqlalchemy import func, select

from app.ai.client import AIClient
from app.ai.config import AIConfig, CredentialStore, SaveAIConfig, digest
from app.ai.service import AIService, enqueue_analysis, enqueue_daily, register_ai, report_inputs
from app.core.time import SHANGHAI, day_window, utcnow
from app.db.models import AppSetting, DailyReport, Job, NewsAnalysis, NewsArticle, SourceState
from app.services.jobs import JobQueue
from app.worker import execute
from tests.test_auth import login

pytestmark = pytest.mark.integration


@pytest.fixture
async def mock_upstream(unused_tcp_port):
    calls = []

    async def models(_request):
        return web.json_response(
            {
                "data": [
                    {"id": "test-model"},
                    {"id": "qwen3.5:2b-q4_K_M"},
                ],
                "has_more": False,
            }
        )

    async def chat(request):
        body = await request.json()
        calls.append({"body": body, "authorization": request.headers.get("Authorization")})
        user = body["messages"][-1]["content"]
        if user == "请返回指定对象。":
            output = {"ok": True}
        else:
            request_data = json.loads(user)
            if "inputs" in request_data:
                ids = sorted(
                    {item_id for node in request_data["inputs"] for item_id in node["analysis_ids"]}
                )
                output = {
                    "title": "2026-12-08 财经日报",
                    "overview": "当日输入摘要",
                    "sections": [
                        {
                            "heading": "市场",
                            "items": [{"text": "根据输入归纳。", "analysis_ids": ids}],
                        }
                    ],
                    "risks": [],
                }
            else:
                output = {
                    "title": "分析标题",
                    "summary": "分析摘要",
                    "key_points": ["要点"],
                    "impact": [],
                    "uncertainties": [],
                    "tags": [],
                    "importance": 5,
                    "content_importance": 5,
                    "keywords": ["市场", "指数", "上涨"],
                    "event": {
                        "subject": "指数",
                        "action": "上涨",
                        "object": "点位",
                        "time": "",
                        "stage": "confirmed",
                    },
                    "category": "markets",
                }
        return web.json_response(
            {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": json.dumps(output, ensure_ascii=False)},
                    }
                ],
                "usage": {
                    "prompt_tokens": 12,
                    "completion_tokens": 8,
                    "completion_tokens_details": {"reasoning_tokens": 0},
                },
            }
        )

    app = web.Application()
    app.router.add_get("/v1/models", models)
    app.router.add_post("/v1/chat/completions", chat)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", unused_tcp_port)
    await site.start()
    try:
        yield f"http://127.0.0.1:{unused_tcp_port}/v1", calls
    finally:
        await runner.cleanup()


@pytest.fixture
async def mock_anthropic(unused_tcp_port):
    calls = []

    async def models(request):
        calls.append((request.path, dict(request.query), request.headers.get("x-api-key")))
        return web.json_response(
            {"data": [{"id": "claude-test"}], "has_more": False, "last_id": "claude-test"}
        )

    async def message(request):
        body = await request.json()
        calls.append((request.path, body, request.headers.get("x-api-key")))
        return web.json_response(
            {
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": '{"ok":true}'}],
                "usage": {"input_tokens": 10, "output_tokens": 4, "thinking_tokens": 0},
            }
        )

    app = web.Application()
    app.router.add_get("/v1/models", models)
    app.router.add_post("/v1/messages", message)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", unused_tcp_port)
    await site.start()
    try:
        yield f"http://127.0.0.1:{unused_tcp_port}", calls
    finally:
        await runner.cleanup()


async def configure(store, purpose, base_url, model="test-model"):
    body = SaveAIConfig.model_validate(
        {
            "protocol": "openai_chat",
            "base_url": base_url,
            "model_id": model,
            "reasoning_effort": "off",
            "api_key": "secret-upstream-key",
        }
    )
    await store.save(purpose, body)
    value = await store.current(purpose)
    await store.mark_verified(purpose, value["config_hash"])
    await store.enable(purpose, True)


async def test_ai_model_listing_encrypted_key_probe_and_enable(
    integration_resources, integration_client, mock_upstream
):
    base_url, calls = mock_upstream
    response, _ = await login(integration_client)
    headers = {"Authorization": "Bearer " + response.json()["data"]["token"]}
    body = {
        "protocol": "openai_chat",
        "base_url": base_url,
        "model_id": "",
        "reasoning_effort": "off",
        "api_key": "secret-upstream-key",
    }
    saved = await integration_client.put(
        "/api/v1/admin/ai/settings/realtime", headers=headers, json=body
    )
    assert saved.status_code == 200 and saved.json()["data"]["has_key"]
    assert "secret-upstream-key" not in saved.text
    listed = await integration_client.post(
        "/api/v1/admin/ai/settings/realtime/models", headers=headers
    )
    assert listed.json()["data"] == [
        {"id": "test-model"},
        {"id": "qwen3.5:2b-q4_K_M"},
    ]
    body["model_id"] = "test-model"
    assert (
        await integration_client.put(
            "/api/v1/admin/ai/settings/realtime", headers=headers, json=body
        )
    ).status_code == 200
    before = await integration_client.post(
        "/api/v1/admin/ai/settings/realtime/enable",
        headers=headers,
        json={"enabled": True},
    )
    assert before.status_code == 409
    tested = await integration_client.post(
        "/api/v1/admin/ai/settings/realtime/test", headers=headers
    )
    assert tested.status_code == 200
    enabled = await integration_client.post(
        "/api/v1/admin/ai/settings/realtime/enable",
        headers=headers,
        json={"enabled": True},
    )
    assert enabled.json()["data"]["enabled"] is True
    assert calls[0]["body"]["reasoning_effort"] == "none"
    async with integration_resources.sessions() as session:
        setting = await session.get(AppSetting, "ai:realtime")
        assert "secret-upstream-key" not in json.dumps(setting.value)
        assert setting.value["key_ciphertext"]
    assert (
        await integration_client.get("/api/v1/admin/ai/settings", headers=headers)
    ).status_code == 200


async def test_anthropic_model_and_disabled_message_paths(mock_anthropic):
    base_url, calls = mock_anthropic
    config = AIConfig(
        protocol="anthropic_messages",
        base_url=base_url,
        model_id="claude-test",
        reasoning_effort="off",
    )
    client = AIClient(config, "secret-anthropic-key")
    assert await client.models() == [{"id": "claude-test"}]
    completion = await client.complete("rules", "request")
    assert completion.text == '{"ok":true}'
    assert calls[0][0] == "/v1/models"
    assert calls[0][2] == "secret-anthropic-key"
    assert calls[1][0] == "/v1/messages"
    assert calls[1][1]["thinking"] == {"type": "disabled"}
    assert "output_config" not in calls[1][1]
    assert calls[1][2] == "secret-anthropic-key"
    assert completion.usage["reasoning_tokens"] == 0


async def test_anthropic_v1_base_url_does_not_duplicate_path(mock_anthropic):
    root_url, calls = mock_anthropic
    base_url = root_url + "/v1"
    config = AIConfig(protocol="anthropic_messages", base_url=base_url, model_id="claude-test")
    client = AIClient(config, "key")
    assert await client.models() == [{"id": "claude-test"}]
    assert calls[0][0] == "/v1/models"


async def test_qwen_requires_explicit_off_and_nonthinking_evidence(mock_upstream):
    base_url, _ = mock_upstream
    config = AIConfig(
        protocol="openai_chat",
        base_url=base_url,
        model_id="qwen3.5:2b-q4_K_M",
        reasoning_effort="off",
    )
    client = AIClient(config, "secret-upstream-key")
    result = await client.probe()
    assert result["reasoning_tokens"] == 0
    with pytest.raises(ValueError):
        AIConfig(
            protocol="openai_chat",
            base_url=base_url,
            model_id="qwen3.5:2b-q4_K_M",
            reasoning_effort="low",
        )
    with pytest.raises(ValueError):
        AIConfig(
            protocol="openai_responses",
            base_url=base_url,
            model_id="qwen3.5:2b-q4_K_M",
            reasoning_effort="off",
        )


async def test_analysis_and_daily_publish_through_fenced_jobs(integration_resources, mock_upstream):
    base_url, calls = mock_upstream
    store = CredentialStore(integration_resources)
    await configure(store, "realtime", base_url)
    await configure(store, "daily", base_url)
    queue = JobQueue(integration_resources.sessions, {})
    from app.ai.service import register_ai

    register_ai(integration_resources, queue)

    day = date(2026, 12, 8)
    start, end = day_window(day)
    async with integration_resources.sessions.begin() as session:
        article = NewsArticle(
            source="cls",
            source_item_id="ai-test",
            canonical_url="https://www.cls.cn/detail/ai-test",
            title="原始财经新闻",
            body_text="隔离测试新闻正文",
            published_at=start + timedelta(hours=3),
            fetched_at=utcnow(),
            content_status="ready",
        )
        session.add(article)
        for state in (await session.scalars(select(SourceState))).all():
            state.backfill_start_at = datetime(2026, 11, 1, tzinfo=SHANGHAI)
            state.incremental_checkpoint = {
                "complete": True,
                "scanned_at": end.isoformat(),
                "oldest_at": start.isoformat(),
            }

    async with integration_resources.sessions.begin() as session:
        article = await session.scalar(
            select(NewsArticle).where(NewsArticle.source_item_id == "ai-test")
        )
        job_id = await enqueue_analysis(integration_resources, queue, session, article)
    lease = await queue.claim("ai-test-worker")
    assert lease and str(lease.id) == str(job_id)
    await execute(queue, lease)
    async with integration_resources.sessions() as session:
        article = await session.scalar(
            select(NewsArticle).where(NewsArticle.source_item_id == "ai-test")
        )
        analysis = await session.scalar(
            select(NewsAnalysis).where(NewsAnalysis.news_id == article.id)
        )
        assert analysis and analysis.status == "published" and analysis.is_current
        assert analysis.result["summary"] == "分析摘要"
        assert "secret-upstream-key" not in json.dumps(analysis.usage)
        coverage, snapshot, _ = await report_inputs(session, day)
        assert coverage.complete and len(snapshot) == 1

    async with integration_resources.sessions.begin() as session:
        snapshot = (await report_inputs(session, day))[1]
        daily_id = await enqueue_daily(integration_resources, queue, session, day, snapshot)
    lease = await queue.claim("daily-test-worker")
    assert lease and str(lease.id) == str(daily_id)
    await execute(queue, lease)
    async with integration_resources.sessions() as session:
        report = await session.scalar(select(DailyReport).where(DailyReport.report_date == day))
        assert report and report.is_current and report.status == "published"
        assert report.input_snapshot[0]["analysis_id"] == snapshot[0]["analysis_id"]
        assert report.result["sections"][0]["items"][0]["analysis_ids"] == [
            snapshot[0]["analysis_id"]
        ]
        report_id = report.id
    # 晚到的低价值新闻完成后，恢复原报告而不增加任务或请求。
    request_count = len(calls)
    async with integration_resources.sessions.begin() as session:
        report = await session.get(DailyReport, report_id)
        report.is_current = False
        late = NewsArticle(
            source="cls",
            source_item_id="ai-late",
            title="任职",
            canonical_url="https://www.cls.cn/detail/ai-late",
            body_text="新闻正文",
            published_at=start + timedelta(hours=4),
            content_status="ready",
        )
        session.add(late)
        await session.flush()
        session.add(
            NewsAnalysis(
                news_id=late.id,
                news_revision=late.revision,
                skill_hash="a" * 64,
                config_hash="b" * 64,
                model_id="test",
                reasoning_effort="off",
                result={**analysis.result, "importance": 5, "content_importance": 4},
                status="published",
                is_current=True,
            )
        )
    async with integration_resources.sessions.begin() as session:
        assert await enqueue_daily(integration_resources, queue, session, day) == daily_id
    async with integration_resources.sessions() as session:
        report = await session.get(DailyReport, report_id)
        assert report.is_current and report.coverage["filtered"] == 1
        assert report.input_snapshot == snapshot
        jobs = await session.scalar(
            select(func.count()).select_from(Job).where(Job.kind == "build_daily_report")
        )
        assert jobs == 1
    assert len(calls) == request_count
    assert all(call["authorization"] == "Bearer secret-upstream-key" for call in calls)


async def test_incomplete_coverage_cannot_enqueue_daily(integration_resources, integration_client):
    response, _ = await login(integration_client)
    headers = {"Authorization": "Bearer " + response.json()["data"]["token"]}
    coverage = await integration_client.get(
        "/api/v1/admin/ai/reports/2026-12-08/coverage", headers=headers
    )
    assert coverage.status_code == 200
    assert coverage.json()["data"]["complete"] is False
    report = await integration_client.post("/api/v1/admin/ai/reports/2026-12-08", headers=headers)
    assert report.status_code == 409
    assert "暂无符合条件" in report.json()["message"]
    async with integration_resources.sessions() as session:
        count = await session.scalar(select(func.count()).select_from(Job))
    assert count == 0


async def test_encrypted_key_is_not_returned_or_stored_as_plaintext(integration_resources):
    store = CredentialStore(integration_resources)
    body = SaveAIConfig.model_validate(
        {
            "protocol": "openai_chat",
            "base_url": "http://127.0.0.1:9000/v1",
            "model_id": "test-model",
            "reasoning_effort": "off",
            "api_key": "secret-upstream-key",
        }
    )
    saved = await store.save("realtime", body)
    assert saved["has_key"] and "secret-upstream-key" not in json.dumps(saved)
    async with integration_resources.sessions() as session:
        row = await session.get(AppSetting, "ai:realtime")
        assert "secret-upstream-key" not in json.dumps(row.value)
        assert row.value["key_ciphertext"]


async def test_tick_only_queues_realtime_after_explicit_enable(
    integration_resources, mock_upstream
):
    base_url, _ = mock_upstream
    store = CredentialStore(integration_resources)
    body = SaveAIConfig.model_validate(
        {
            "protocol": "openai_chat",
            "base_url": base_url,
            "model_id": "test-model",
            "reasoning_effort": "off",
            "api_key": "secret-upstream-key",
        }
    )
    await store.save("realtime", body)
    queue = JobQueue(integration_resources.sessions, {})
    register_ai(integration_resources, queue)
    service = AIService(integration_resources, queue)
    article_id = None
    async with integration_resources.sessions.begin() as session:
        article = NewsArticle(
            source="cls",
            source_item_id="tick-realtime",
            canonical_url="https://www.cls.cn/detail/tick-realtime",
            title="tick 新闻",
            body_text="tick 新闻正文",
            published_at=utcnow(),
            fetched_at=utcnow(),
            content_status="ready",
        )
        session.add(article)
        await session.flush()
        article_id = article.id
    await service.tick()
    async with integration_resources.sessions() as session:
        assert (
            await session.scalar(
                select(func.count()).select_from(Job).where(Job.kind == "analyze_news")
            )
            == 0
        )

    value = await store.current("realtime")
    await store.mark_verified("realtime", value["config_hash"])
    await store.enable("realtime", True)
    # 采集早于启用，仍应自动补齐最近48小时；不再靠重写 fetched_at 才入队。
    await service.tick()
    async with integration_resources.sessions() as session:
        jobs = list((await session.scalars(select(Job).where(Job.kind == "analyze_news"))).all())
        assert len(jobs) == 1
        assert jobs[0].payload["news_id"] == str(article_id)
        assert jobs[0].payload["news_revision"] == 1


async def test_tick_queues_due_daily_by_publication_time_without_full_coverage(
    integration_resources, mock_upstream, monkeypatch
):
    import app.ai.service as ai_service_module

    base_url, _ = mock_upstream
    today = utcnow().astimezone(SHANGHAI).date()
    fixed_now = day_window(today)[0] + timedelta(hours=9)
    report_day = today - timedelta(days=1)
    await configure(CredentialStore(integration_resources), "daily", base_url)
    start, end = day_window(report_day)
    async with integration_resources.sessions.begin() as session:
        for state in (await session.scalars(select(SourceState))).all():
            state.backfill_start_at = start
            state.incremental_checkpoint = {}
        for status in ("pending", "restricted", "ready"):
            session.add(
                NewsArticle(
                    source="cls",
                    source_item_id=f"skip-{status}",
                    canonical_url=f"https://www.cls.cn/detail/skip-{status}",
                    title="跳过",
                    body_text="待分析" if status == "ready" else None,
                    published_at=end - timedelta(seconds=1),
                    fetched_at=fixed_now,
                    content_status=status,
                )
            )
        article = NewsArticle(
            source="cls",
            source_item_id="tick-daily",
            canonical_url="https://www.cls.cn/detail/tick-daily",
            title="tick 日报新闻",
            body_text="tick 日报正文",
            published_at=start,
            fetched_at=fixed_now,
            content_status="ready",
        )
        session.add(article)
        await session.flush()
        session.add(
            NewsAnalysis(
                news_id=article.id,
                news_revision=article.revision,
                skill_hash="a" * 64,
                config_hash="b" * 64,
                model_id="test-model",
                reasoning_effort="off",
                result={
                    "title": "分析",
                    "summary": "摘要",
                    "key_points": [],
                    "impact": [],
                    "uncertainties": [],
                    "tags": [],
                },
                status="published",
                is_current=True,
            )
        )
    async with integration_resources.sessions() as session:
        coverage, snapshot, _ = await report_inputs(session, report_day)
        assert coverage.publishable and not coverage.complete and len(snapshot) == 1
        assert coverage.pending_details == coverage.restricted_articles == 1
        assert coverage.missing_analyses == 3
        assert not (await report_inputs(session, today))[1]
    monkeypatch.setattr(ai_service_module, "utcnow", lambda: fixed_now)
    queue = JobQueue(integration_resources.sessions, {})
    register_ai(integration_resources, queue)
    await AIService(integration_resources, queue).tick()
    async with integration_resources.sessions() as session:
        jobs = list(
            (await session.scalars(select(Job).where(Job.kind == "build_daily_report"))).all()
        )
        assert len(jobs) == 1
        assert jobs[0].payload["report_date"] == report_day.isoformat()
        assert not jobs[0].payload["historical"]
        assert jobs[0].payload["config_hash"]
        assert jobs[0].payload["skill_hash"]
        assert "secret-upstream-key" not in json.dumps(jobs[0].payload)


async def test_realtime_tick_advances_past_one_hundred_attempted_articles(
    integration_resources, mock_upstream
):
    base_url, _ = mock_upstream
    store = CredentialStore(integration_resources)
    await configure(store, "realtime", base_url)
    queue = JobQueue(integration_resources.sessions, {})
    register_ai(integration_resources, queue)
    base = utcnow() - timedelta(minutes=10)
    article_ids = []
    async with integration_resources.sessions.begin() as session:
        pinned = await store.pin("realtime", session)
        for i in range(102):
            article = NewsArticle(
                source="cls",
                source_item_id=f"queue-{i}",
                canonical_url=f"https://www.cls.cn/detail/queue-{i}",
                title="新闻",
                body_text="正文",
                published_at=base,
                fetched_at=base + timedelta(seconds=i),
                content_status="ready",
            )
            session.add(article)
            await session.flush()
            article_ids.append(str(article.id))
            if i < 100:
                job_id = await enqueue_analysis(
                    integration_resources,
                    queue,
                    session,
                    article,
                    historical=bool(i % 2),
                    pinned=pinned,
                )
                job = await session.get(Job, job_id)
                job.status = [
                    "failed",
                    "cancelled",
                    "queued",
                    "running",
                    "waiting_human",
                    "succeeded",
                ][i % 6]
    service = AIService(integration_resources, queue)
    await service.tick()
    await service.tick()
    async with integration_resources.sessions() as session:
        jobs = (await session.scalars(select(Job).where(Job.kind == "analyze_news"))).all()
        assert len(jobs) == 102
        assert {job.payload["news_id"] for job in jobs} == set(article_ids)
        assert all(
            job.status == "queued" for job in jobs if job.payload["news_id"] in article_ids[100:]
        )


async def test_daily_tick_advances_past_eight_failed_snapshots(
    integration_resources, mock_upstream, monkeypatch
):
    import app.ai.service as module

    base_url, _ = mock_upstream
    store = CredentialStore(integration_resources)
    await configure(store, "daily", base_url)
    queue = JobQueue(integration_resources.sessions, {})
    register_ai(integration_resources, queue)
    first = date(2026, 11, 1)
    start, _ = day_window(first)
    _, end = day_window(first + timedelta(days=9))
    async with integration_resources.sessions.begin() as session:
        for state in (await session.scalars(select(SourceState))).all():
            state.backfill_start_at = start
            state.incremental_checkpoint = {
                "complete": True,
                "oldest_at": start.isoformat(),
                "scanned_at": end.isoformat(),
            }
        for i in range(10):
            article = NewsArticle(
                source="cls",
                source_item_id=f"daily-{i}",
                canonical_url=f"https://www.cls.cn/detail/daily-{i}",
                title="新闻",
                body_text="正文",
                published_at=start + timedelta(days=i, hours=4),
                content_status="ready",
            )
            session.add(article)
            await session.flush()
            session.add(
                NewsAnalysis(
                    news_id=article.id,
                    news_revision=article.revision,
                    skill_hash="a" * 64,
                    config_hash="b" * 64,
                    model_id="test-model",
                    reasoning_effort="off",
                    result={
                        "title": "分析",
                        "summary": "摘要",
                        "key_points": [],
                        "impact": [],
                        "uncertainties": [],
                        "tags": [],
                    },
                    status="published",
                    is_current=True,
                )
            )
    for i in range(8):
        async with integration_resources.sessions.begin() as session:
            _, snapshot, _ = await report_inputs(session, first + timedelta(days=i))
            pin = await store.pin("daily", session)
            data = {"report_date": str(first + timedelta(days=i)), "historical": bool(i % 2), **pin}
            job_id = await queue.enqueue(
                "build_daily_report", data, "daily:" + digest([data, snapshot]), session=session
            )
            job = await session.get(Job, job_id)
            job.status = "failed" if i % 2 else "cancelled"
    monkeypatch.setattr(module, "utcnow", lambda: end + timedelta(hours=9))
    service = AIService(integration_resources, queue)
    await service.tick()
    await service.tick()
    async with integration_resources.sessions() as session:
        jobs = (await session.scalars(select(Job).where(Job.kind == "build_daily_report"))).all()
        assert len(jobs) == 10
        assert {job.payload["report_date"] for job in jobs if job.status == "queued"} == {
            (first + timedelta(days=i)).isoformat() for i in (8, 9)
        }
