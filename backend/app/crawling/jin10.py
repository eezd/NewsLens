from urllib.parse import urlencode

from app.crawling.jin10_auth import Credential
from app.crawling.transport import CrawlError

API_ORIGIN = "https://reference-api.jin10.com"
ADAPTER_VERSION = "jin10_hot53_v1"
PUBLIC_HEADERS = {
    "x-app-id": "arU9WZF7TC9m7nWn",
    "x-version": "1.0.1",
    "Referer": "https://xnews.jin10.com/53",
}


def news_id(value) -> str:
    result = str(value)
    if not result.isascii() or not result.isdecimal() or int(result) <= 0:
        raise CrawlError("INVALID_NEWS_ID")
    return result


class Jin10AccessDenied(CrawlError):
    def __init__(self, generation: str):
        super().__init__("ACCESS_RESTRICTED")
        self.generation = generation


class Jin10ApiClient:
    def __init__(self, http, credentials, store, start_at):
        self.http = http
        self.credentials = credentials
        self.store = store
        self.start_at = start_at

    async def request(self, path, params, credential=None):
        credential = credential or Credential()
        headers = dict(PUBLIC_HEADERS)
        if credential.token:
            headers["x-token"] = credential.token
        data = await self.http.json(API_ORIGIN + path + "?" + urlencode(params), headers=headers)
        if data.get("status") == 401:
            raise CrawlError("AUTH_EXPIRED")
        if data.get("status") == 403:
            raise CrawlError("ACCESS_RESTRICTED")
        if data.get("status") != 200 or not isinstance(data.get("data"), dict):
            raise CrawlError("JIN10_API_REJECTED")
        return data["data"]

    async def listing(self, page):
        data = await self.request("/reference", {"nav_bar_id": 53, "page_size": 20, "page": page})
        if (
            not isinstance(data.get("list"), list)
            or type(data.get("page")) is not int
            or data["page"] != page
            or type(data.get("page_size")) is not int
            or data["page_size"] != 20
            or type(data.get("total")) is not int
            or data["total"] < 0
            or not isinstance(data.get("top_articles", []), list)
        ):
            raise CrawlError("LISTING_STRUCTURE_CHANGED")
        return data

    async def detail(self, item_id):
        params = {"id": news_id(item_id), "type": "news"}
        credential = await self.credentials.credential()
        try:
            try:
                data = await self.request("/reference/getOne", params, credential)
            except CrawlError as error:
                if str(error) != "AUTH_EXPIRED" or not credential.token:
                    raise
                await self.credentials.expire(credential.generation, self.store, self.start_at)
                credential = Credential()
                data = await self.request("/reference/getOne", params)
        except CrawlError as error:
            if str(error) in ("AUTH_EXPIRED", "ACCESS_RESTRICTED"):
                raise Jin10AccessDenied(credential.generation) from error
            raise
        return data, credential
