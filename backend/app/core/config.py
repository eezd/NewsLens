from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    database_url: SecretStr
    redis_url: SecretStr
    admin_username: str = Field(min_length=1)
    admin_password_hash: SecretStr
    public_base_url: str = "http://127.0.0.1:15041"
    browser_profile_dir: Path = Path("../var/browser/jin10")
    ai_master_key: SecretStr | None = None

    @field_validator("database_url")
    @classmethod
    def postgres_only(cls, value: SecretStr) -> SecretStr:
        url = urlsplit(value.get_secret_value())
        if url.scheme != "postgresql+asyncpg" or url.path not in ("/newslens", "/newslens_test"):
            raise ValueError("DATABASE_URL 必须使用 postgresql+asyncpg 和专用 newslens 库")
        return value

    @field_validator("redis_url")
    @classmethod
    def redis_db14(cls, value: SecretStr) -> SecretStr:
        url = urlsplit(value.get_secret_value())
        if (
            url.scheme not in ("redis", "rediss")
            or url.path != "/14"
            or any(db != "14" for db in parse_qs(url.query).get("db", []))
        ):
            raise ValueError("REDIS_URL 必须使用 Redis DB14")
        return value

    @field_validator("admin_password_hash")
    @classmethod
    def valid_password_hash(cls, value: SecretStr) -> SecretStr:
        from app.core.security import parse_password_hash

        parse_password_hash(value.get_secret_value())
        return value

    @field_validator("public_base_url")
    @classmethod
    def public_http_url(cls, value: str) -> str:
        url = urlsplit(value)
        if url.scheme not in ("http", "https") or not url.netloc or url.username or url.password:
            raise ValueError("PUBLIC_BASE_URL 必须是不含凭据的 HTTP(S) 站点地址")
        return value.rstrip("/")
