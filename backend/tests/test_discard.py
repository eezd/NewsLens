from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.dialects.postgresql import dialect

from app.crawling.store import CrawlStore
from app.db.models import NewsArticle, SourceState
from app.services.admin_queries import news_query
from app.services.discard import DiscardNews, discard_news
from app.services.news_scope import in_news_scope, news_scope_clause


@pytest.mark.parametrize("reason", ["", "   ", "x" * 501])
def test_discard_requires_explicit_reason(reason):
    with pytest.raises(ValidationError):
        DiscardNews(reason=reason)


async def test_admin_discard_retains_content_and_invalidates_current_results():
    article = SimpleNamespace(
        id=uuid4(),
        source="cls",
        content_status="pending",
        revision=1,
        published_at=datetime(2026, 12, 11, tzinfo=UTC),
        body_text="保留已存正文",
        raw_payload={},
    )
    order = []

    async def get(model, identity, **kwargs):
        assert kwargs["with_for_update"]
        order.append(model)
        return article if model is NewsArticle else object()

    session = SimpleNamespace(scalar=AsyncMock(return_value="cls"), get=get, execute=AsyncMock())
    await discard_news(session, article.id, "管理员已确认原文下架")
    assert order == [SourceState, NewsArticle]
    assert article.content_status == "discarded" and article.revision == 2
    assert article.body_text == "保留已存正文"
    assert article.raw_payload["discard_reason"] == "管理员已确认原文下架"
    assert not in_news_scope(article)
    sql = [
        str(c.args[0].compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
        for c in session.execute.call_args_list
    ]
    assert any("UPDATE news_analyses" in s and "is_current=false" in s for s in sql)
    assert any("UPDATE daily_reports" in s and "is_current=false" in s for s in sql)
    session.execute.reset_mock()
    await discard_news(session, article.id, "重复确认")
    assert article.revision == 2
    session.execute.assert_not_awaited()


async def test_listing_rescan_cannot_revive_discarded_article(monkeypatch):
    from app.core.time import utcnow
    from app.crawling.adapters import Article

    old = SimpleNamespace(
        content_status="discarded",
        revision=2,
        body_text="保留正文",
        raw_payload={"discard_reason": "已确认废稿"},
    )
    session = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: old)),
        flush=AsyncMock(),
    )

    @asynccontextmanager
    async def begin():
        yield session

    job, state = SimpleNamespace(), SimpleNamespace()
    resources = SimpleNamespace(sessions=SimpleNamespace(begin=begin))
    store = CrawlStore(resources, None, SimpleNamespace(kind="crawl_incremental"), "cls")
    monkeypatch.setattr(store, "locked", AsyncMock(return_value=(job, state)))
    item = Article(
        "1", "https://www.cls.cn/detail/1", "标题", utcnow(), body="新正文", status="ready"
    )
    await store.save([item], None, utcnow())
    assert old.content_status == "discarded" and old.revision == 2
    assert old.body_text == "保留正文"
    assert old.raw_payload == {"discard_reason": "已确认废稿"}


def test_discarded_excluded_from_business_scope_but_admin_can_find_it():
    business = str(
        news_scope_clause().compile(dialect=dialect(), compile_kwargs={"literal_binds": True})
    )
    query, _ = news_query()
    admin = str(query.compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
    assert "content_status != 'discarded'" in business
    assert "THEN 'discarded'" in admin
    assert "content_status != 'discarded'" not in admin


async def test_unauthenticated_discard_is_forbidden(client):
    response = await client.post(f"/api/v1/admin/news/{uuid4()}/discard", json={"reason": "已核实"})
    assert response.status_code == 401
