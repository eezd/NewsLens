"""金十单账号凭据；仅保存独立 AAD 的密文，不导出浏览器资料。"""

import re
from dataclasses import dataclass, field
from urllib.parse import unquote
from uuid import uuid4

from sqlalchemy import select

from app.ai.config import CredentialStore
from app.api.errors import ApiError
from app.core.time import utcnow
from app.crawling.transport import CrawlError
from app.db.models import AppSetting

AUTH_KEY = "crawl:auth:jin10"
AUTH_AAD = "crawl:auth:jin10:v1"


def decode_token(value: str) -> str:
    if re.search(r"%(?![0-9a-fA-F]{2})", value):
        raise CrawlError("JIN10_TOKEN_INVALID")
    try:
        token = unquote(value, errors="strict")
    except UnicodeError as error:
        raise CrawlError("JIN10_TOKEN_INVALID") from error
    if not token or len(token) > 4096 or any(not 33 <= ord(c) <= 126 for c in token):
        raise CrawlError("JIN10_TOKEN_INVALID")
    return token


@dataclass(frozen=True)
class Credential:
    token: str | None = field(default=None, repr=False)
    generation: str = "anonymous"


class Jin10CredentialStore:
    def __init__(self, resources):
        self.resources = resources
        self.crypto = CredentialStore(resources)

    def check_key(self):
        try:
            self.crypto.cipher()
        except ApiError as error:
            raise CrawlError("JIN10_AUTH_KEY_UNAVAILABLE") from error

    async def current(self):
        async with self.resources.sessions() as session:
            row = await session.get(AppSetting, AUTH_KEY)
            return dict(row.value) if row else None

    async def public(self):
        value = await self.current()
        result = {
            "status": "missing",
            "saved_at": value.get("saved_at") if value else None,
            "verified_at": value.get("verified_at") if value else None,
            "last_error": None,
        }
        try:
            self.check_key()
            if value:
                self.crypto.decrypt(value, AUTH_AAD)
        except (ApiError, CrawlError):
            result.update(status="unavailable", last_error="JIN10_AUTH_KEY_UNAVAILABLE")
            return result
        if value:
            result.update(
                status=value["state"],
                last_error="JIN10_AUTH_EXPIRED" if value["state"] == "expired" else None,
            )
        return result

    async def credential(self) -> Credential:
        value = await self.current()
        if not value or value["state"] != "available":
            return Credential()
        try:
            return Credential(self.crypto.decrypt(value, AUTH_AAD), value["generation"])
        except ApiError:
            # 管理端会明确显示不可用；匿名公开内容仍允许采集。
            return Credential()

    async def save(self, token: str, session):
        ciphertext = self.crypto.encrypt(token, AUTH_AAD)
        row = await session.scalar(
            select(AppSetting).where(AppSetting.key == AUTH_KEY).with_for_update()
        )
        now = utcnow().isoformat()
        value = {
            "schema_version": 1,
            "key_ciphertext": ciphertext,
            "generation": str(uuid4()),
            "state": "available",
            "saved_at": now,
            "verified_at": now,
            "last_error": None,
        }
        if row:
            row.value = value
            row.version += 1
        else:
            session.add(AppSetting(key=AUTH_KEY, value=value))

    async def expire(self, generation: str, store, start_at):
        async with self.resources.sessions.begin() as session:
            _, state = await store.locked(session, start_at)
            row = await session.scalar(
                select(AppSetting).where(AppSetting.key == AUTH_KEY).with_for_update()
            )
            if row and row.value.get("generation") == generation:
                row.value = {**row.value, "state": "expired", "last_error": "JIN10_AUTH_EXPIRED"}
                row.version += 1
                state.login_state = "manual_recovery_required"
