"""公开阅读/RSS 的真实专库验证；测试内容仅写随机 schema。"""

from datetime import date, timedelta
from email.utils import parsedate_to_datetime
from uuid import uuid4
from xml.etree import ElementTree as ET

import pytest
from sqlalchemy import update

from app.core.time import day_window, utcnow
from app.db.models import DailyReport, NewsAnalysis, NewsArticle

pytestmark = pytest.mark.integration


def article(**values):
    return NewsArticle(
        source="cls",
        source_item_id=str(uuid4()),
        canonical_url="https://www.cls.cn/detail/1",
        title="PRIVATE_RAW_TITLE",
        body_text="PRIVATE_RAW_BODY",
        raw_payload={"credential": "PRIVATE_RAW_PAYLOAD"},
        published_at=values.pop("published_at", utcnow()),
        content_status=values.pop("content_status", "ready"),
        **values,
    )


def analysis(news, **values):
    return NewsAnalysis(
        news_id=news.id,
        news_revision=values.pop("news_revision", 1),
        skill_hash="a" * 64,
        config_hash=values.pop("config_hash", "b" * 64),
        model_id="PRIVATE_MODEL_ID",
        reasoning_effort="off",
        usage={"private": "PRIVATE_USAGE"},
        result={
            "title": "分析 <&> 标题",
            "summary": "<script>alert(1)</script> & 正文",
            "key_points": ["事实 <b>非 HTML</b>"],
            "impact": ["影响"],
            "uncertainties": ["未知"],
            "tags": [],
        },
        status=values.pop("status", "published"),
        is_current=values.pop("is_current", True),
        **values,
    )


def report(day, references, **values):
    return DailyReport(
        report_date=day,
        input_snapshot=[str(value) for value in references],
        input_hash=uuid4().hex * 2,
        skill_hash="a" * 64,
        config_hash="b" * 64,
        model_id="PRIVATE_MODEL_ID",
        result={
            "title": "日报 <&> 标题",
            "overview": "当日归纳 <img src=x onerror=alert(1)>",
            "sections": [
                {
                    "heading": "市场",
                    "items": [
                        {"text": "正文", "analysis_ids": [str(value) for value in references]}
                    ],
                }
            ],
            "risks": ["风险"],
        },
        coverage=values.pop(
            "coverage",
            {
                "enabled_sources": ["cls"],
                "scanned_sources": ["cls"],
                "pending_details": 0,
                "restricted_articles": 0,
                "missing_analyses": 0,
            },
        ),
        status=values.pop("status", "published"),
        is_current=values.pop("is_current", True),
        published_at=values.pop("published_at", utcnow()),
        **values,
    )


async def test_empty_feeds_are_valid_anonymous_rss(integration_client):
    for kind in ("analyses", "daily"):
        response = await integration_client.get(f"/api/v1/rss/{kind}.xml")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/rss+xml")
        root = ET.fromstring(response.content)
        assert root.tag == "rss" and root.attrib["version"] == "2.0"
        assert root.findtext("channel/link").startswith("http")
        assert root.findall("channel/item") == []


async def test_analysis_feed_uses_publication_gate_and_stable_guid(
    integration_resources, integration_client
):
    factory = integration_resources.sessions
    async with factory.begin() as session:
        valid = article()
        session.add(valid)
        await session.flush()
        current = analysis(valid)
        session.add(current)
        for values, analysis_values in (
            ({}, {"status": "draft"}),
            ({}, {"is_current": False}),
            ({"revision": 2}, {"news_revision": 1}),
            ({"content_status": "restricted"}, {}),
            ({"content_status": "pending"}, {}),
        ):
            news = article(**values)
            session.add(news)
            await session.flush()
            session.add(analysis(news, **analysis_values))
        orphan = article()
        orphan.id = uuid4()
        session.add(analysis(orphan))  # 不用外键；公开层自行过滤孤立引用。
    response = await integration_client.get("/api/v1/rss/analyses.xml")
    root = ET.fromstring(response.content)
    items = root.findall("channel/item")
    assert len(items) == 1
    item = items[0]
    assert item.findtext("title") == "分析 <&> 标题"
    assert (
        item.findtext("link")
        == f"{integration_resources.settings.public_base_url}/#/analysis/{current.id}"
    )
    guid = item.findtext("guid")
    assert guid == f"urn:newslens:analysis:{valid.id}"
    assert item.find("guid").attrib["isPermaLink"] == "false"
    assert parsedate_to_datetime(item.findtext("pubDate")).tzinfo is not None
    assert "&lt;script&gt;" in item.findtext("description")
    assert item.find("description/script") is None
    assert all(
        value not in response.text
        for value in (
            "PRIVATE_RAW",
            "PRIVATE_MODEL",
            "PRIVATE_USAGE",
            "skill_hash",
            "reasoning_effort",
        )
    )
    async with factory.begin() as session:
        await session.execute(
            update(NewsAnalysis).where(NewsAnalysis.id == current.id).values(is_current=False)
        )
        revised = analysis(valid, config_hash="c" * 64)
        session.add(revised)
    changed = ET.fromstring((await integration_client.get("/api/v1/rss/analyses.xml")).content)
    assert changed.findtext("channel/item/guid") == guid
    assert changed.findtext("channel/item/link").endswith(f"/#/analysis/{revised.id}")


async def test_public_day_paging_timezone_and_rss_limit(integration_resources, integration_client):
    start, end = day_window(date(2026, 11, 30))
    async with integration_resources.sessions.begin() as session:
        for index in range(102):
            # 两条在沪日边界外，100条在当天；等时间排序以分析 UUID 稳定。
            moment = start - timedelta(seconds=1) if index == 0 else end if index == 101 else start
            news = article(published_at=moment)
            session.add(news)
            await session.flush()
            session.add(analysis(news))
    client = integration_client
    first = (
        await client.get(
            "/api/v1/public/analyses", params={"date": "2026-11-30", "page": 1, "page_size": 20}
        )
    ).json()["data"]
    second = (
        await client.get(
            "/api/v1/public/analyses", params={"date": "2026-11-30", "page": 2, "page_size": 20}
        )
    ).json()["data"]
    assert first["total"] == second["total"] == 100
    ids = [row["id"] for row in first["items"] + second["items"]]
    assert len(set(ids)) == 40
    assert ids == sorted(ids, reverse=True)
    assert (
        await client.get("/api/v1/public/analyses", params={"date": "2026-11-30", "page": 6})
    ).json()["data"]["items"] == []
    calendar = (await client.get("/api/v1/public/calendar", params={"month": "2026-11"})).json()[
        "data"
    ]
    assert calendar["days"][-1]["analysis_count"] == 100
    items = ET.fromstring((await client.get("/api/v1/rss/analyses.xml")).content).findall(
        "channel/item"
    )
    assert len(items) == 100
    # RSS 按新闻发布时间倒序：跨日的最新新闻排首。
    latest = (await client.get("/api/v1/public/analyses", params={"date": "2026-12-01"})).json()[
        "data"
    ]["items"][0]
    assert items[0].findtext("link").endswith(latest["id"])


async def test_daily_feed_gate_references_limit_and_revision(
    integration_resources, integration_client
):
    references = [uuid4()]
    incomplete = {
        "enabled_sources": ["cls", "jin10"],
        "scanned_sources": ["cls"],
        "pending_details": 0,
        "restricted_articles": 0,
        "missing_analyses": 0,
    }
    async with integration_resources.sessions.begin() as session:
        for index in range(105):
            session.add(report(date(2026, 5, 1) + timedelta(days=index), references))
        for index, values in enumerate(
            (
                {"status": "draft"},
                {"is_current": False},
                {"coverage": incomplete},
                {"published_at": None},
            )
        ):
            session.add(report(date(2026, 11, 1) + timedelta(days=index), references, **values))
    client = integration_client
    response = await client.get("/api/v1/rss/daily.xml")
    items = ET.fromstring(response.content).findall("channel/item")
    assert len(items) == 100
    latest_day = date(2026, 5, 1) + timedelta(days=104)
    assert items[0].findtext("guid") == f"urn:newslens:daily:{latest_day}"
    assert items[0].findtext("link").endswith(f"/#/daily/{latest_day}")
    assert "&lt;img" in items[0].findtext("description")
    assert "PRIVATE_MODEL" not in response.text and "input_snapshot" not in response.text
    data = (await client.get(f"/api/v1/public/reports/{latest_day}")).json()["data"]
    assert data["result"]["sections"][0]["items"][0]["analysis_ids"] == [
        str(value) for value in references
    ]
    assert (await client.get("/api/v1/public/reports/2026-11-03")).status_code == 404
    async with integration_resources.sessions.begin() as session:
        await session.execute(
            update(DailyReport)
            .where(DailyReport.report_date == latest_day)
            .values(is_current=False)
        )
        session.add(report(latest_day, references, revision=2))
    revised = ET.fromstring((await client.get("/api/v1/rss/daily.xml")).content).find(
        "channel/item"
    )
    assert revised.findtext("guid") == items[0].findtext("guid")
    assert (await client.get(f"/api/v1/public/reports/{latest_day}")).json()["data"][
        "revision"
    ] == 2
