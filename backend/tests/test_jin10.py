"""金十 HTTP 与凭据边界；所有响应、凭据、数据库均为隔离夹具。"""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import dialect

from app.ai.config import CredentialStore
from app.api.errors import ApiError
from app.core.time import utcnow
from app.crawling.adapters import Article, Jin10Adapter
from app.crawling.browser import BrowserRuntime
from app.crawling.jin10 import API_ORIGIN, Jin10ApiClient
from app.crawling.jin10_auth import (
    AUTH_AAD,
    Credential,
    Jin10CredentialStore,
    decode_token,
)
from app.crawling.transport import CrawlError, HttpTransport
from app.db.models import AppSetting


def row(item_id=12, **changes):
    return {
        "id": item_id,
        "type": "news",
        "title": "测试新闻",
        "display_datetime": "2026-12-10 12:00:00",
        "content": "<p>完整正文</p>",
        "more": False,
        "access": {"has_products": False, "products": []},
        **changes,
    }


def api(http=None, credential=None):
    credential = credential or Credential()
    credentials = SimpleNamespace(credential=AsyncMock(return_value=credential), expire=AsyncMock())
    return Jin10ApiClient(
        http or SimpleNamespace(json=AsyncMock()), credentials, object(), utcnow()
    )


async def test_two_pages_pins_filter_deduplicate_and_end():
    client = api()
    client.http.json.side_effect = [
        {
            "status": 200,
            "data": {
                "page": 1,
                "page_size": 20,
                "total": 21,
                "list": [row(n) for n in range(1, 20)] + [row(20, type="video")],
                "top_articles": [row(1), row(100)],
            },
        },
        {
            "status": 200,
            "data": {
                "page": 2,
                "page_size": 20,
                "total": 21,
                "list": [row(21)],
                "top_articles": [row(100)],
            },
        },
    ]
    adapter = Jin10Adapter(client)
    first = await adapter.listing(None, None)
    second = await adapter.listing(None, None, first.cursor)
    assert first.cursor == 2 and not first.exhausted and second.exhausted
    assert len({a.source_item_id for a in first.articles}) == len(first.articles) == 20
    assert second.articles[0].source_item_id == "21"
    assert second.articles[0].published_at == datetime(2026, 12, 10, 4, tzinfo=UTC)
    for call in client.http.json.call_args_list:
        assert "nav_bar_id=53&page_size=20&page=" in call.args[0]
        assert call.kwargs["headers"]["Referer"] == "https://xnews.jin10.com/53"
        assert "x-token" not in call.kwargs["headers"]


@pytest.mark.parametrize(
    "change", [{"page": 2}, {"page_size": 1}, {"total": True}, {"list": {}}, {"top_articles": None}]
)
async def test_bad_listing_is_not_empty_success(change):
    client = api()
    client.http.json.return_value = {
        "status": 200,
        "data": {"page": 1, "page_size": 20, "total": 0, "list": [], **change},
    }
    with pytest.raises(CrawlError, match="LISTING_STRUCTURE_CHANGED"):
        await Jin10Adapter(client).listing(None, None)


@pytest.mark.parametrize("title", ["", " ", None, 12])
async def test_listing_requires_nonempty_title(title):
    client = api()
    client.http.json.return_value = {
        "status": 200,
        "data": {"page": 1, "page_size": 20, "total": 1, "list": [row(title=title)]},
    }
    with pytest.raises(CrawlError, match="LISTING_STRUCTURE_CHANGED"):
        await Jin10Adapter(client).listing(None, None)


@pytest.mark.parametrize(
    "paid,token,more,status",
    [
        (False, False, False, "ready"),
        (True, False, False, "restricted"),
        (True, True, False, "restricted"),
        (True, True, True, "restricted"),
    ],
)
async def test_fulltext_requires_real_completeness_and_entitlement(paid, token, more, status):
    client = api(credential=Credential("fixture-token", "g1") if token else Credential())
    client.http.json.return_value = {
        "status": 200,
        "data": row(access={"has_products": paid, "products": ["vip"] if paid else []}, more=more),
    }
    item = Article("12", "https://xnews.jin10.com/details/12", "标题", utcnow())
    await Jin10Adapter(client).detail(None, None, item)
    assert item.status == status
    assert (item.body == "完整正文") == (status == "ready")
    assert "fixture-token" not in json.dumps(item.raw)
    assert item.raw["auth_generation"] == ("g1" if token else "anonymous")
    if paid:
        assert item.raw["products_required"] is True
        assert item.error == "PAID_CONTENT_EXCLUDED"


@pytest.mark.parametrize(
    "change,error",
    [
        ({"id": 13}, "DETAIL_ID_MISMATCH"),
        ({"more": None}, "DETAIL_STRUCTURE_CHANGED"),
        ({"access": {}}, "DETAIL_STRUCTURE_CHANGED"),
        ({"content": ""}, "EMPTY_DETAIL"),
    ],
)
async def test_invalid_detail_cannot_become_ready(change, error):
    client = api()
    client.http.json.return_value = {"status": 200, "data": row(**change)}
    with pytest.raises(CrawlError, match=error):
        await Jin10Adapter(client).detail(None, None, Article("12", "url", "标题", utcnow()))


@pytest.mark.parametrize("code", [401, 403, 429])
async def test_401_only_one_anonymous_read_other_denials_no_fallback(code):
    client = api(credential=Credential("fixture-token", "old"))
    client.http.json.side_effect = [{"status": code}, {"status": 200, "data": row()}]
    item = Article("12", "url", "标题", utcnow())
    if code == 429:
        with pytest.raises(CrawlError, match="JIN10_API_REJECTED"):
            await Jin10Adapter(client).detail(None, None, item)
    else:
        await Jin10Adapter(client).detail(None, None, item)
        assert item.status == ("ready" if code == 401 else "restricted")
    assert client.http.json.await_count == (2 if code == 401 else 1)
    assert client.credentials.expire.await_count == (1 if code == 401 else 0)
    if code == 401:
        assert "x-token" not in client.http.json.call_args.kwargs["headers"]
    else:
        assert item.raw.get("auth_generation", "old") == "old"


class MemorySettings:
    def __init__(self):
        self.row = None
        self.session = SimpleNamespace(
            get=AsyncMock(side_effect=lambda *_: self.row),
            scalar=AsyncMock(side_effect=lambda *_: self.row),
            add=self.add,
        )

    def add(self, row):
        row.version = 1
        self.row = row

    @asynccontextmanager
    async def begin(self):
        yield self.session

    def __call__(self):
        return self.begin()


async def test_encryption_public_whitelist_aad_and_generation_race(fake_resources):
    memory = MemorySettings()
    fake_resources.sessions = memory
    store = Jin10CredentialStore(fake_resources)
    assert (await store.public())["status"] == "missing"
    await store.save("fixture-token", memory.session)
    old = await store.credential()
    assert old.token == "fixture-token" and "fixture-token" not in repr(old)
    assert "fixture-token" not in json.dumps(memory.row.value)
    with pytest.raises(ApiError):
        CredentialStore(fake_resources).decrypt(memory.row.value, "realtime")
    assert CredentialStore(fake_resources).decrypt(memory.row.value, AUTH_AAD) == "fixture-token"
    public = await store.public()
    assert set(public) == {"status", "saved_at", "verified_at", "last_error"}
    assert public["status"] == "available"
    locked = SimpleNamespace(locked=AsyncMock(return_value=(None, SimpleNamespace())))
    await store.save("new-token", memory.session)
    generation = memory.row.value["generation"]
    await store.expire(old.generation, locked, utcnow())
    assert memory.row.value["state"] == "available" and memory.row.value["generation"] == generation
    await store.expire(generation, locked, utcnow())
    assert (await store.public())["status"] == "expired"
    assert (await store.credential()).token is None
    await store.save("latest-token", memory.session)
    locked.locked.side_effect = CrawlError("LEASE_LOST")
    with pytest.raises(CrawlError, match="LEASE_LOST"):
        await store.expire(memory.row.value["generation"], locked, utcnow())
    assert memory.row.value["state"] == "available"


async def test_missing_or_lost_master_key_is_anonymous_not_plaintext(fake_resources):
    memory = MemorySettings()
    fake_resources.sessions = memory
    store = Jin10CredentialStore(fake_resources)
    await store.save("fixture-token", memory.session)
    fake_resources.settings.ai_master_key = None
    assert (await store.public())["status"] == "unavailable"
    assert (await store.credential()).token is None
    with pytest.raises(CrawlError, match="JIN10_AUTH_KEY_UNAVAILABLE"):
        store.check_key()
    assert "fixture-token" not in json.dumps(memory.row.value)


@pytest.mark.parametrize(
    "cookies,error",
    [
        ([], "JIN10_TOKEN_MISSING"),
        (
            [{"name": "x-token", "value": "a"}, {"name": "x-token", "value": "b"}],
            "JIN10_TOKEN_AMBIGUOUS",
        ),
        ([{"name": "x-token", "value": "%0A"}], "JIN10_TOKEN_INVALID"),
        ([{"name": "x-token", "value": "%GG"}], "JIN10_TOKEN_INVALID"),
        ([{"name": "x-token", "value": "%E0%A4"}], "JIN10_TOKEN_INVALID"),
    ],
)
async def test_export_token_rejects_missing_ambiguous_or_invalid(fake_resources, cookies, error):
    browser = BrowserRuntime(fake_resources, "jin10", None, None, None)
    browser.context = SimpleNamespace(cookies=AsyncMock(return_value=cookies))
    with pytest.raises(CrawlError, match=error):
        await browser.export_token()
    browser.context.cookies.assert_awaited_once_with("https://xnews.jin10.com/")
    assert decode_token("a%2Fb") == "a/b"


async def test_auth_api_never_returns_credential(client, fake_resources):
    from app.core.security import digest_secret

    await fake_resources.redis.set(
        fake_resources.prefix + "session:" + digest_secret("fixture-session"), "admin", ex=300
    )
    assert (await client.get("/api/v1/admin/sources/jin10/auth")).status_code == 401
    response = await client.get(
        "/api/v1/admin/sources/jin10/auth", headers={"Authorization": "Bearer fixture-session"}
    )
    assert response.status_code == 200
    assert response.json()["data"] == {
        "status": "missing",
        "saved_at": None,
        "verified_at": None,
        "last_error": None,
    }
    fake_resources.settings.ai_master_key = None
    assert (
        await client.post(
            "/api/v1/admin/browser/jin10/start", headers={"Authorization": "Bearer fixture-session"}
        )
    ).status_code == 409


async def test_transport_drops_token_on_redirect_even_after_retry(monkeypatch):
    captured = []
    responses = iter([(302, {"Location": "https://jin10.com/redirect"}), (503, {}), (200, {})])

    class Response:
        def __init__(self):
            self.status, self.headers = next(responses)
            self.content = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def iter_chunked(self, size):
            yield b"{}"

    def get(url, **kwargs):
        captured.append((url, dict(kwargs["headers"])))
        return Response()

    limiter = SimpleNamespace(acquire=AsyncMock(), cooldown=AsyncMock())
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    transport = HttpTransport(SimpleNamespace(get=get), limiter, "jin10")
    await transport.json(API_ORIGIN + "/reference", headers={"x-token": "fixture-token"})
    assert "x-token" in captured[0][1]
    assert all("x-token" not in headers for _, headers in captured[1:])
    assert limiter.acquire.await_count == 3
    assert "x-token" not in str(select(AppSetting).compile(dialect=dialect()).params)


@pytest.mark.parametrize("denial_format", ["http", "json"])
@pytest.mark.parametrize("route", ["direct", "foreign", "retry", "roundtrip", "anonymous"])
async def test_401_expires_only_credential_used_by_response(monkeypatch, route, denial_format):
    denial = (401, {}, {}) if denial_format == "http" else (200, {}, {"status": 401})
    redirect = (302, {"Location": "https://jin10.com/redirect"}, {})
    success = (200, {}, {"status": 200, "data": row()})
    scripts = {
        "direct": [denial, success],
        "foreign": [redirect, denial],
        "retry": [redirect, (503, {}, {}), denial],
        "roundtrip": [redirect, (302, {"Location": API_ORIGIN + "/reference/getOne"}, {}), denial],
        "anonymous": [denial],
    }
    responses = iter(scripts[route])
    captured = []

    class Response:
        def __init__(self):
            self.status, self.headers, body = next(responses)
            self.body = json.dumps(body).encode()
            self.content = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def iter_chunked(self, size):
            yield self.body

    def get(url, **kwargs):
        captured.append((url, dict(kwargs["headers"])))
        return Response()

    limiter = SimpleNamespace(acquire=AsyncMock(), cooldown=AsyncMock())
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    credential = Credential() if route == "anonymous" else Credential("fixture-token", "old")
    client = api(HttpTransport(SimpleNamespace(get=get), limiter, "jin10"), credential)
    item = await Jin10Adapter(client).detail(None, None, Article("12", "url", "标题", utcnow()))
    if route == "direct":
        assert item.status == "ready"
        client.credentials.expire.assert_awaited_once_with("old", client.store, client.start_at)
        assert len(captured) == 2
    else:
        assert item.status == "restricted"
        assert item.raw["auth_generation"] == credential.generation
        client.credentials.expire.assert_not_awaited()
    assert bool(captured[0][1].get("x-token")) == (route != "anonymous")
    assert all("x-token" not in headers for _, headers in captured[1:])
    assert limiter.acquire.await_count == len(captured)
