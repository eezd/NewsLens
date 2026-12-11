from urllib.parse import parse_qsl, urlsplit

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


def validate_database_url(value: str) -> None:
    """同时约束路径和驱动可覆盖的数据库参数，不读取任何环境配置。"""
    try:
        url = make_url(value)
    except ArgumentError:
        raise ValueError("DATABASE_URL 格式无效") from None
    if (
        url.drivername != "postgresql+asyncpg"
        or url.database not in ("newslens", "newslens_test")
        or any(
            key == "database" for key, _ in parse_qsl(urlsplit(value).query, keep_blank_values=True)
        )
    ):
        raise ValueError("只允许专用 newslens/newslens_test 库，禁止查询参数覆盖数据库")
