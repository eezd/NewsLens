"""新闻范围：金十明确付费内容只留元数据，不参与分析与日报。"""

from sqlalchemy import and_, func, not_, or_

from app.db.models import NewsArticle


def in_news_scope(article) -> bool:
    if article.content_status == "discarded":
        return False
    if article.source != "jin10":
        return True
    raw = article.raw_payload or {}
    return not (
        raw.get("products_required") is True
        or (isinstance(raw.get("products"), list) and bool(raw["products"]))
    )


def news_scope_clause(*, include_discarded=False):
    raw = NewsArticle.raw_payload
    paid = or_(
        and_(
            func.jsonb_typeof(raw["products_required"]) == "boolean",
            raw["products_required"].as_string() == "true",
        ),
        and_(
            func.jsonb_typeof(raw["products"]) == "array",
            raw["products"].as_string() != "[]",
        ),
    )
    scope = not_(and_(NewsArticle.source == "jin10", func.coalesce(paid, False)))
    return scope if include_discarded else and_(NewsArticle.content_status != "discarded", scope)
