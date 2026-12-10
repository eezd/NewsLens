from contextlib import asynccontextmanager

from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import SQLAlchemyError

from app.main import create_app


async def test_unexpected_error_is_private_and_has_request_id(fake_resources):
    app = create_app(supplied_resources=fake_resources)

    @app.get("/test-error")
    async def error():
        raise ValueError("DO_NOT_LEAK")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/test-error")
    assert response.status_code == 500
    assert response.headers["x-request-id"]
    assert response.json()["code"] == 500
    assert "DO_NOT_LEAK" not in response.text


async def test_database_failure_is_not_reported_as_empty_data(client, fake_resources):
    @asynccontextmanager
    async def fail():
        raise SQLAlchemyError("postgresql://user:DO_NOT_LEAK@localhost/db")
        yield  # 为异步上下文管理器声明生成器协议。

    fake_resources.sessions = fail
    response = await client.get("/api/v1/public/calendar", params={"month": "2026-11"})
    assert response.status_code == 503
    assert response.json()["data"] is None
    assert "DO_NOT_LEAK" not in response.text
