import base64
import hashlib
import json
import os
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import Field, SecretStr, field_validator, model_validator
from sqlalchemy import select

from app.ai.skill_store import SkillStore
from app.api.errors import ApiError
from app.api.schemas import StrictModel
from app.core.time import utcnow
from app.db.models import AppSetting

Purpose = Literal["realtime", "daily"]
Effort = Literal["off", "low", "medium", "high", "xhigh", "max"]
Protocol = Literal["openai_responses", "openai_chat", "anthropic_messages"]


class AIError(Exception):
    """只使用固定错误码，禁止携带上游正文、Key 或请求地址。"""


def digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


class AIConfig(StrictModel):
    protocol: Protocol = "openai_chat"
    base_url: str = Field(max_length=2048)
    model_id: str = Field(default="", max_length=256)
    reasoning_effort: Effort = "off"

    @field_validator("base_url")
    @classmethod
    def endpoint(cls, value):
        url = urlsplit(value)
        if (
            url.scheme not in ("https", "http")
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
            or (url.scheme == "http" and url.hostname not in ("localhost", "127.0.0.1", "::1"))
        ):
            raise ValueError("上游地址必须为无凭据、无查询参数的 HTTPS 地址；本机回环允许 HTTP")
        try:
            _ = url.port
        except ValueError as error:
            raise ValueError("上游端口无效") from error
        return value.rstrip("/")

    @model_validator(mode="after")
    def compatible(self):
        if "qwen3.5:2b-q4_k_m" in self.model_id.lower():
            if self.protocol != "openai_chat" or self.reasoning_effort != "off":
                raise ValueError("该本地 Qwen 模型仅允许 OpenAI Chat 且必须关闭思考")
        if self.protocol == "anthropic_messages" and self.reasoning_effort == "xhigh":
            raise ValueError("Anthropic effort 不支持 xhigh，不自动映射为其他强度")
        return self


class SaveAIConfig(AIConfig):
    api_key: SecretStr | None = Field(default=None, max_length=8192)


class EnableAI(StrictModel):
    enabled: bool


def snapshot_version(purpose, config_hash, skill_hash):
    parts = [config_hash, skill_hash]
    if purpose == "realtime":
        parts.append({"analysis_schema_version": 4})
    return digest(parts)


class CredentialStore:
    def __init__(self, resources):
        self.resources = resources

    def cipher(self):
        master = self.resources.settings.ai_master_key
        if master is None:
            raise ApiError(503, "未设置 AI_MASTER_KEY，不能保存或使用上游 Key")
        try:
            raw = base64.b64decode(master.get_secret_value(), validate=True)
            if len(raw) != 32:
                raise ValueError
            return AESGCM(raw)
        except ValueError as error:
            raise ApiError(503, "AI_MASTER_KEY 必须是 Base64 编码的 32 字节密钥") from error

    def encrypt(self, key: str, purpose: str) -> str:
        nonce = os.urandom(12)
        return base64.b64encode(
            nonce + self.cipher().encrypt(nonce, key.encode(), purpose.encode())
        ).decode()

    def decrypt(self, value: dict, purpose: str) -> str:
        try:
            data = base64.b64decode(value["key_ciphertext"], validate=True)
            return self.cipher().decrypt(data[:12], data[12:], purpose.encode()).decode()
        except (ValueError, InvalidTag, UnicodeError, KeyError) as error:
            raise ApiError(503, "上游 Key 解密失败，请检查主密钥；不会使用明文或默认值") from error

    async def current(self, purpose: Purpose, *, session=None):
        if session is not None:
            row = await session.get(AppSetting, "ai:" + purpose)
            return dict(row.value) if row else None
        async with self.resources.sessions() as session:
            return await self.current(purpose, session=session)

    async def snapshot(self, config_hash: str):
        async with self.resources.sessions() as session:
            row = await session.get(AppSetting, config_hash)
            if not row:
                raise AIError("CONFIG_SNAPSHOT_MISSING")
            return dict(row.value)

    @staticmethod
    def public(value):
        if not value:
            return {"configured": False, "enabled": False, "verified": False}
        return {
            "configured": True,
            "enabled": value["enabled"],
            "verified": bool(value.get("verified_at")),
            "verified_at": value.get("verified_at"),
            "config": value["config"],
            "config_hash": value["config_hash"],
            "has_key": True,
        }

    async def save(self, purpose: Purpose, body: SaveAIConfig):
        self.cipher()  # 缺主密钥时连禁用草稿也不落明文。
        async with self.resources.sessions.begin() as session:
            row = await session.scalar(
                select(AppSetting).where(AppSetting.key == "ai:" + purpose).with_for_update()
            )
            previous = dict(row.value) if row else None
            if body.api_key and body.api_key.get_secret_value():
                key = body.api_key.get_secret_value()
            elif previous:
                key = self.decrypt(previous, purpose)
            else:
                raise ApiError(422, "首次配置必须提供上游 Key")
            config = AIConfig.model_validate(body.model_dump(exclude={"api_key"})).model_dump()
            skill = await SkillStore(session).skill(purpose)
            config_hash = digest([purpose, config, hashlib.sha256(key.encode()).hexdigest(), 1])
            unchanged = previous and previous["config_hash"] == config_hash
            value = {
                "purpose": purpose,
                "config": config,
                "key_ciphertext": self.encrypt(key, purpose),
                "config_hash": config_hash,
                "enabled": previous["enabled"] if unchanged else False,
                "activated_at": previous.get("activated_at") if unchanged else None,
                "verified_at": previous.get("verified_at") if unchanged else None,
                "skill": {"content": skill.content, "hash": skill.hash},
            }
            if row:
                row.value = value
                row.version += 1
                row.updated_at = utcnow()
            else:
                session.add(AppSetting(key="ai:" + purpose, value=value))
        return self.public(value)

    async def mark_verified(self, purpose, config_hash):
        async with self.resources.sessions.begin() as session:
            row = await session.get(AppSetting, "ai:" + purpose, with_for_update=True)
            if not row or row.value["config_hash"] != config_hash:
                raise ApiError(409, "测试期间配置已变化，请重新测试")
            row.value = {**row.value, "verified_at": utcnow().isoformat()}
        return self.public(row.value)

    async def enable(self, purpose: Purpose, enabled: bool):
        async with self.resources.sessions.begin() as session:
            row = await session.get(AppSetting, "ai:" + purpose, with_for_update=True)
            if not row:
                raise ApiError(409, "请先保存配置")
            value = dict(row.value)
            if enabled and not value.get("verified_at"):
                raise ApiError(409, "请先执行模型与思考强度配置测试")
            value["enabled"] = enabled
            if enabled and not row.value["enabled"]:
                value["activated_at"] = utcnow().isoformat()
            row.value = value
        return self.public(value)

    async def pin(self, purpose, session):
        value = await self.current(purpose, session=session)
        if not value or not value["enabled"] or not value.get("verified_at"):
            return None
        # 不可变配置版本和 SKILL 内容随任务固定；换配置不篡改已排队任务。
        skill = await SkillStore(session).skill(purpose)
        schema = {"analysis_schema_version": 4} if purpose == "realtime" else {}
        version = snapshot_version(purpose, value["config_hash"], skill.hash)
        from sqlalchemy.dialects.postgresql import insert

        await session.execute(
            insert(AppSetting)
            .values(
                key=version,
                value={**value, **schema, "skill": {"content": skill.content, "hash": skill.hash}},
            )
            .on_conflict_do_nothing(index_elements=[AppSetting.key])
        )
        return {"config_hash": version, "skill_hash": skill.hash}

    @staticmethod
    def activated(value) -> datetime:
        return datetime.fromisoformat(value["activated_at"])
