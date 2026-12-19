"""明确付费内容不进入新闻库。未知访问限制与空正文保留记录，隐藏展示。"""

from sqlalchemy import and_, func, not_, or_

from app.db.models import NewsArticle

PAID_ERRORS = ("PAID_CONTENT", "PAID_CONTENT_EXCLUDED")


def is_paid(source, raw, error=None) -> bool:
    if (error or raw.get("error")) in PAID_ERRORS:
        return True
    if source == "wallstreetcn":
        return raw.get("is_paid") is True
    if source == "cls":
        return raw.get("isFree") is False
    return source == "jin10" and (
        raw.get("products_required") is True
        or (isinstance(raw.get("products"), list) and bool(raw["products"]))
    )


def in_news_scope(article) -> bool:
    return article.content_status != "discarded" and not is_paid(
        article.source, article.raw_payload or {}
    )


def paid_clause():
    raw = NewsArticle.raw_payload
    source = NewsArticle.source

    def flag(name, expected):
        return and_(func.jsonb_typeof(raw[name]) == "boolean", raw[name].astext == expected)

    products = or_(
        flag("products_required", "true"),
        and_(func.jsonb_typeof(raw["products"]) == "array", raw["products"].as_string() != "[]"),
    )
    return func.coalesce(
        or_(
            *(raw["error"].astext == code for code in PAID_ERRORS),
            and_(source == "wallstreetcn", flag("is_paid", "true")),
            and_(source == "cls", flag("isFree", "false")),
            and_(source == "jin10", products),
        ),
        False,
    )


def visible_news_clause():
    return and_(
        NewsArticle.content_status != "restricted",
        ~and_(
            NewsArticle.content_status == "pending",
            NewsArticle.raw_payload["error"].astext.is_not_distinct_from("EMPTY_DETAIL"),
        ),
    )


def news_scope_clause(*, include_discarded=False):
    scope = not_(paid_clause())
    return scope if include_discarded else and_(NewsArticle.content_status != "discarded", scope)
