import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urlencode

from lxml import html

from app.core.time import SHANGHAI
from app.crawling.jin10 import Jin10AccessDenied, news_id
from app.crawling.transport import CrawlError
from app.services.news_scope import PAID_ERRORS


@dataclass
class Article:
    source_item_id: str
    source_url: str
    title: str
    published_at: datetime
    author: str | None = None
    body: str | None = None
    status: str = "pending"
    error: str | None = None
    raw: dict = field(default_factory=dict)
    count_empty_retry: bool = True

    @property
    def paid(self):
        return self.error in PAID_ERRORS

    def __post_init__(self):
        if (
            not isinstance(self.source_item_id, str)
            or not self.source_item_id.strip()
            or not isinstance(self.title, str)
            or not self.title.strip()
            or not self.source_url
            or self.published_at.tzinfo is None
        ):
            raise CrawlError("INVALID_ARTICLE_METADATA")


@dataclass
class Listing:
    articles: list[Article]
    cursor: str | int | None
    exhausted: bool = False
    history_supported: bool = True


def text_content(markup: str) -> str:
    root = html.fragment_fromstring(markup, create_parent="div")
    for element in root.xpath(".//script|.//style|.//iframe"):
        element.drop_tree()
    return "\n".join(t.strip() for t in root.itertext() if t.strip())


def stamp(value) -> datetime:
    if isinstance(value, (float, int)):
        return datetime.fromtimestamp(value, UTC)
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return result.replace(tzinfo=SHANGHAI) if result.tzinfo is None else result


class WallstreetAdapter:
    source = "wallstreetcn"

    async def listing(self, http, browser, cursor=None) -> Listing:
        query = {"channel": "global", "limit": 20}
        if cursor:
            query["cursor"] = cursor
        data = await http.json(
            "https://api.wscn.net/apiv1/content/information-flow?" + urlencode(query)
        )
        if data.get("code") != 20000:
            raise CrawlError("LISTING_REJECTED")
        try:
            result = data["data"]
            items = result["items"]
            if not isinstance(items, list) or result["item_count"] != len(items):
                raise CrawlError("INVALID_LISTING")
            articles = []
            for item in items:
                if item["resource_type"] != "article":
                    continue
                row = item["resource"]
                paid = any(
                    row.get(key) is True
                    for key in ("is_paid", "is_need_pay", "is_priced", "is_trial")
                )
                articles.append(
                    Article(
                        str(row["id"]),
                        f"https://wallstreetcn.com/articles/{row['id']}",
                        row["title"],
                        stamp(row["display_time"]),
                        author=row.get("author", {}).get("display_name"),
                        status="restricted" if paid else "pending",
                        raw={"is_paid": paid},
                    )
                )
            next_cursor = result.get("next_cursor")
            return Listing(articles, next_cursor, exhausted=not next_cursor)
        except (KeyError, TypeError, ValueError) as error:
            raise CrawlError("INVALID_LISTING") from error

    async def detail(self, http, browser, article: Article) -> Article:
        if article.status == "restricted":
            if article.raw.get("is_paid") is True:
                article.error = "PAID_CONTENT"
            article.body = None
            return article
        data = await http.json(
            f"https://api.wscn.net/apiv1/content/articles/{article.source_item_id}?extract=1"
        )
        if data.get("code") != 20000:
            # 未确认的业务错误不能等同撤稿，也不能用摘要冒充正文。
            raise CrawlError("DETAIL_REJECTED")
        try:
            row = data["data"]
            if str(row["id"]) != article.source_item_id:
                raise CrawlError("DETAIL_ID_MISMATCH")
            flags = ("is_need_pay", "is_priced", "is_trial", "unshow_content_short")
            if any(type(row.get(key)) is not bool for key in flags):
                raise CrawlError("DETAIL_STRUCTURE_CHANGED")
            if any(row[key] for key in flags) or row.get("is_paid") is True:
                paid = any(row[key] for key in flags[:3]) or row.get("is_paid") is True
                article.status = "restricted"
                article.error = "PAID_CONTENT" if paid else "ACCESS_RESTRICTED"
                article.body = None
                return article
            article.title = row["title"]
            if not isinstance(article.title, str) or not article.title.strip():
                raise CrawlError("DETAIL_STRUCTURE_CHANGED")
            article.body = text_content(row["content"])
            if not article.body:
                raise CrawlError("EMPTY_DETAIL")
            article.status = "ready"
            return article
        except (KeyError, TypeError, ValueError) as error:
            raise CrawlError("DETAIL_STRUCTURE_CHANGED") from error


class ClsAdapter:
    source = "cls"

    async def listing(self, http, browser, cursor=None) -> Listing:
        data = await browser.cls_listing(int(cursor or 1))
        articles = []
        for row in data:
            if row.get("is_ad"):
                continue
            paid = row.get("isFree") is False or row.get("is_free") is False
            # 外链文章也保存可追踪的本站详情；未验证外站不自动扩展访问范围。
            articles.append(
                Article(
                    str(row["id"]),
                    f"https://www.cls.cn/detail/{row['id']}",
                    row["title"],
                    stamp(row["ctime"]),
                    author=row.get("source"),
                    error="PAID_CONTENT" if paid else None,
                    status="restricted" if paid else "pending",
                )
            )
        return Listing(articles, int(cursor or 1) + 1, exhausted=not data)

    async def detail(self, http, browser, article: Article) -> Article:
        if article.paid:
            return article
        _, content = await http.get(article.source_url)
        root = html.fromstring(content)
        nodes = root.xpath('//script[@id="__NEXT_DATA__"]/text()')
        try:
            row = json.loads(nodes[0])["props"]["pageProps"]["articleDetail"]
            if str(row["id"]) != article.source_item_id:
                raise CrawlError("DETAIL_ID_MISMATCH")
            article.title = row["title"]
            article.published_at = stamp(row["ctime"])
            if row.get("isFree") is not True:
                article.status = "restricted"
                article.error = (
                    "PAID_CONTENT" if row.get("isFree") is False else "ACCESS_RESTRICTED"
                )
            else:
                article.body = text_content(row["content"])
                if not article.body:
                    raise CrawlError("EMPTY_DETAIL")
                article.status = "ready"
            return article
        except (IndexError, KeyError, TypeError, ValueError) as error:
            raise CrawlError("DETAIL_STRUCTURE_CHANGED") from error


class Jin10Adapter:
    source = "jin10"

    @staticmethod
    def products_required(row):
        access = row.get("access", {})
        if not isinstance(access, dict):
            raise CrawlError("DETAIL_STRUCTURE_CHANGED")
        flags = [row.get(name) for name in ("vip", "elite_vip", "super_vip", "plus")]
        flags.append(access.get("has_products"))
        products = access.get("products", [])
        if (
            any(
                value is not None and (type(value) not in (bool, int) or value not in (0, 1))
                for value in flags
            )
            or not isinstance(products, list)
            or any(not isinstance(p, str) or not p.strip() for p in products)
        ):
            raise CrawlError("DETAIL_STRUCTURE_CHANGED")
        return any(flags) or bool(products)

    @staticmethod
    def exclude_paid(article):
        article.raw["products_required"] = True
        article.status, article.error, article.body = "restricted", "PAID_CONTENT_EXCLUDED", None
        return article

    def __init__(self, client=None):
        self.client = client

    async def listing(self, http, browser, cursor=None) -> Listing:
        page = int(cursor or 1)
        if page < 1:
            raise CrawlError("INVALID_CURSOR")
        data = await self.client.listing(page)
        rows = [*data.get("top_articles", []), *data["list"]] if page == 1 else data["list"]
        articles, seen = [], set()
        try:
            for row in rows:
                if row.get("type") != "news":
                    continue
                item_id = news_id(row["id"])
                if not isinstance(row["title"], str) or not row["title"].strip():
                    raise CrawlError("LISTING_STRUCTURE_CHANGED")
                if item_id in seen:
                    continue
                seen.add(item_id)
                articles.append(
                    Article(
                        item_id,
                        f"https://xnews.jin10.com/details/{item_id}",
                        row["title"],
                        stamp(row["display_datetime"]),
                        raw={"products_required": self.products_required(row)},
                    )
                )
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise CrawlError("LISTING_STRUCTURE_CHANGED") from error
        return Listing(
            articles, page + 1, exhausted=page * 20 >= data["total"] or len(data["list"]) < 20
        )

    async def detail(self, http, browser, article: Article) -> Article:
        # 列表已明确 VIP/PLUS 时不请求正文，但仍保留发布时间用于分页覆盖判定。
        if article.raw.get("products_required"):
            return self.exclude_paid(article)
        try:
            row, credential = await self.client.detail(article.source_item_id)
        except Jin10AccessDenied as error:
            article.raw = {"auth_generation": error.generation}
            article.status, article.error = "restricted", "ACCESS_RESTRICTED"
            return article
        article.raw = {"auth_generation": credential.generation}
        try:
            if news_id(row["id"]) != article.source_item_id:
                raise CrawlError("DETAIL_ID_MISMATCH")
            access = row["access"]
            if (
                row["type"] != "news"
                or type(row["more"]) is not bool
                or not isinstance(access, dict)
                or type(access.get("has_products")) is not bool
                or not isinstance(access.get("products"), list)
                or any(not isinstance(p, str) for p in access["products"])
                or not isinstance(row["content"], str)
            ):
                raise CrawlError("DETAIL_STRUCTURE_CHANGED")
            paid = self.products_required(row)
            article.title, article.published_at = row["title"], stamp(row["display_datetime"])
            if not isinstance(article.title, str) or not article.title.strip():
                raise CrawlError("DETAIL_STRUCTURE_CHANGED")
            article.raw.update(products=access["products"], more=row["more"])
            if paid:
                return self.exclude_paid(article)
            if row["more"]:
                article.status, article.error = "restricted", "ENTITLEMENT_UNVERIFIED"
            else:
                article.body = text_content(row["content"])
                if not article.body:
                    raise CrawlError("EMPTY_DETAIL")
                article.status = "ready"
            return article
        except (KeyError, TypeError, ValueError) as error:
            raise CrawlError("DETAIL_STRUCTURE_CHANGED") from error


ADAPTERS = {
    adapter.source: adapter for adapter in (WallstreetAdapter(), ClsAdapter(), Jin10Adapter())
}
