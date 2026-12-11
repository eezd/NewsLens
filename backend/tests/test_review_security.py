import base64
import struct
import zlib
from ipaddress import ip_address
from unittest.mock import AsyncMock

import pytest
from starlette.requests import Request

from app.api.errors import ApiError
from app.api.routes import client_address
from app.core.security import CAPTCHA_FONT, captcha_image, generate_captcha_code


def test_captcha_png_contains_only_pixels():
    image = captcha_image("ABCD")
    assert image.startswith("data:image/png;base64,")
    png = base64.b64decode(image.split(",", 1)[1])
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    offset, kinds, payload = 8, [], b""
    while offset < len(png):
        size = struct.unpack("!I", png[offset : offset + 4])[0]
        kind = png[offset + 4 : offset + 8]
        data = png[offset + 8 : offset + 8 + size]
        assert struct.unpack("!I", png[offset + 8 + size : offset + 12 + size])[0] == zlib.crc32(
            kind + data
        )
        kinds.append(kind)
        if kind == b"IHDR":
            assert struct.unpack("!2I5B", data) == (120, 42, 8, 2, 0, 0, 0)
        if kind == b"IDAT":
            payload += data
        offset += size + 12
    assert kinds == [b"IHDR", b"IDAT", b"IEND"]
    raw = zlib.decompress(payload)
    assert len(raw) == 42 * (1 + 120 * 3)
    assert b"ABCD" not in raw and b"<text" not in png
    for char in CAPTCHA_FONT:
        captcha_image(char * 4)  # 每个可生成字符都有完整字形且不越界。
    assert all(
        len(code := generate_captcha_code()) == 4 and set(code) <= CAPTCHA_FONT.keys()
        for _ in range(50)
    )


def request_for(resource, peer, headers):
    return Request(
        {
            "type": "http",
            "app": type("App", (), {"state": type("State", (), {"resources": resource})()})(),
            "client": (peer, 1234),
            "headers": headers,
        }
    )


@pytest.mark.parametrize(
    "trusted,peer,header,expected",
    [
        (None, "127.0.0.1", b"203.0.113.1", "127.0.0.1"),
        ("127.0.0.1", "203.0.113.5", b"203.0.113.1", "203.0.113.5"),
        ("127.0.0.1", "127.0.0.1", b"203.0.113.1", "203.0.113.1"),
        ("::1", "::1", b"2001:db8::1", "2001:db8::1"),
    ],
)
def test_proxy_identity_is_explicit_and_peer_bound(fake_resources, trusted, peer, header, expected):
    fake_resources.settings.trusted_proxy_ip = trusted
    request = request_for(
        fake_resources,
        peer,
        [(b"x-newslens-client-ip", header), (b"x-forwarded-for", b"192.0.2.1")],
    )
    assert client_address(request) == str(ip_address(expected))


@pytest.mark.parametrize(
    "headers",
    [
        [],
        [(b"x-newslens-client-ip", b"not-an-ip")],
        [(b"x-newslens-client-ip", b"203.0.113.1, 203.0.113.2")],
        [(b"x-newslens-client-ip", b"203.0.113.1"), (b"x-newslens-client-ip", b"203.0.113.2")],
    ],
)
def test_invalid_trusted_proxy_identity_is_rejected(fake_resources, headers):
    fake_resources.settings.trusted_proxy_ip = "127.0.0.1"
    with pytest.raises(ApiError) as error:
        client_address(request_for(fake_resources, "127.0.0.1", headers))
    assert error.value.status == 400


async def test_proxy_visitors_do_not_share_captcha_bucket(client, fake_resources):
    fake_resources.settings.trusted_proxy_ip = "127.0.0.1"
    for _ in range(10):
        assert (
            await client.get(
                "/api/v1/auth/captcha", headers={"X-NewsLens-Client-IP": "203.0.113.1"}
            )
        ).status_code == 200
    assert (
        await client.get("/api/v1/auth/captcha", headers={"X-NewsLens-Client-IP": "203.0.113.1"})
    ).status_code == 429
    response = await client.get(
        "/api/v1/auth/captcha", headers={"X-NewsLens-Client-IP": "203.0.113.2"}
    )
    assert response.status_code == 200
    assert response.json()["data"]["image"].startswith("data:image/png;base64,")


async def test_model_probe_has_one_overall_budget(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from app.api import ai

    entered = []
    original_timeout = asyncio.timeout

    def short_timeout(seconds):
        entered.append(seconds)
        return original_timeout(0)

    async def slow():
        await asyncio.sleep(1)

    store = SimpleNamespace(mark_verified=AsyncMock())
    model = SimpleNamespace(models=slow, probe=slow)
    monkeypatch.setattr(
        ai, "configured", AsyncMock(return_value=(store, {"config_hash": "test"}, model))
    )
    monkeypatch.setattr(ai.asyncio, "timeout", short_timeout)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(resources=None)))
    for endpoint in (ai.models, ai.test):
        with pytest.raises(ApiError) as error:
            await endpoint("realtime", request, "admin")
        assert error.value.status == 502
    assert entered == [180, 180]
    store.mark_verified.assert_not_awaited()


def test_online_migration_rejects_database_override_before_engine(monkeypatch):
    import runpy
    from pathlib import Path
    from types import SimpleNamespace

    import sqlalchemy.ext.asyncio

    from alembic import context

    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+asyncpg://test:SECRET@localhost/newslens?database=postgres"
    )
    engine = AsyncMock(side_effect=AssertionError("must reject before engine construction"))
    monkeypatch.setattr(sqlalchemy.ext.asyncio, "create_async_engine", engine)
    monkeypatch.setattr(context, "is_offline_mode", lambda: False)
    monkeypatch.setattr(context, "config", SimpleNamespace(attributes={}), raising=False)
    with pytest.raises(ValueError) as error:
        runpy.run_path(str(Path(__file__).parents[1] / "alembic/env.py"))
    assert "SECRET" not in str(error.value)
    engine.assert_not_called()


def test_nginx_auth_identity_and_ai_timeout_contract():
    from pathlib import Path

    config = (Path(__file__).parents[2] / "deploy/news.134333.xyz.conf").read_text()
    api_location = config.split("location /api/ {", 1)[1].split("}", 1)[0]
    assert "proxy_set_header X-NewsLens-Client-IP $remote_addr;" in api_location
    assert "proxy_read_timeout 200s;" in api_location
