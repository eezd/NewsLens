import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urlencode

from lxml import etree, html

from app.core.time import SHANGHAI
from app.crawling.transport import CrawlError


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
                articles.append(
                    Article(
                        str(row["id"]),
                        f"https://wallstreetcn.com/articles/{row['id']}",
                        row["title"],
                        stamp(row["display_time"]),
                        author=row.get("author", {}).get("display_name"),
                        status="restricted" if row.get("is_paid") else "pending",
                        raw={"is_paid": bool(row.get("is_paid"))},
                    )
                )
            next_cursor = result.get("next_cursor")
            return Listing(articles, next_cursor, exhausted=not next_cursor)
        except (KeyError, TypeError, ValueError) as error:
            raise CrawlError("INVALID_LISTING") from error

    async def detail(self, http, browser, article: Article) -> Article:
        if article.status == "restricted":
            article.error = "PAID_CONTENT"
            return article
        _, content = await http.get(article.source_url)
        root = html.fromstring(content)
        body = root.xpath('//article/section[contains(concat(" ", @class, " "), " article ")]')
        titles = root.xpath("//article/header/h1/text()")
        if not body or not titles:
            raise CrawlError("DETAIL_STRUCTURE_CHANGED")
        article.body = text_content(etree.tostring(body[0], encoding="unicode"))
        if not article.body or any(t in article.body for t in ("付费后阅读", "开通会员阅读")):
            article.body = None
            article.status = "restricted"
            article.error = "ACCESS_RESTRICTED"
        else:
            article.title = titles[0].strip()
            article.status = "ready"
        return article


class ClsAdapter:
    source = "cls"

    async def listing(self, http, browser, cursor=None) -> Listing:
        data = await browser.cls_listing(int(cursor or 1))
        articles = []
        for row in data:
            if row.get("is_ad"):
                continue
            # 外链文章也保存可追踪的本站详情；未验证外站不自动扩展访问范围。
            articles.append(
                Article(
                    str(row["id"]),
                    f"https://www.cls.cn/detail/{row['id']}",
                    row["title"],
                    stamp(row["ctime"]),
                    author=row.get("source"),
                )
            )
        return Listing(articles, int(cursor or 1) + 1, exhausted=not data)

    async def detail(self, http, browser, article: Article) -> Article:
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
                article.error = "ACCESS_RESTRICTED"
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

    async def listing(self, http, browser, cursor=None) -> Listing:
        page = int(cursor or 1)
        data = await browser.jin10_listing(page)
        if not isinstance(data, list):
            raise CrawlError("INVALID_LISTING")
        articles = []
        for row in data:
            if row.get("type") != "news":
                continue
            articles.append(
                Article(
                    str(row["id"]),
                    f"https://xnews.jin10.com/details/{row['id']}",
                    row["title"],
                    stamp(row["display_datetime"]),
                    raw={"products": row.get("access", {}).get("products", [])},
                )
            )
        return Listing(articles, page + 1, exhausted=len(data) < 20)

    async def detail(self, http, browser, article: Article) -> Article:
        row = await browser.jin10_detail(article.source_url)
        if row is None:
            article.status = "restricted"
            article.error = "ACCESS_RESTRICTED"
            return article
        if str(row["id"]) != article.source_item_id:
            raise CrawlError("DETAIL_ID_MISMATCH")
        # 付费权益字段尚未验证前拒绝把预览当全文；不绕过权益检查。
        if row.get("access", {}).get("products") or row.get("more"):
            article.status = "restricted"
            article.error = "ENTITLEMENT_UNVERIFIED"
        else:
            article.body = text_content(row.get("content", ""))
            if not article.body:
                raise CrawlError("EMPTY_DETAIL")
            article.status = "ready"
            article.title = row["title"]
            article.published_at = stamp(row["display_datetime"])
        return article


ADAPTERS = {
    adapter.source: adapter for adapter in (WallstreetAdapter(), ClsAdapter(), Jin10Adapter())
}
