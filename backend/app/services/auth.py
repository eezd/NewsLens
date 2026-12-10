import asyncio
import hmac
import secrets
import uuid

from app.api.errors import ApiError
from app.api.schemas import LoginRequest
from app.core.security import captcha_image, digest_secret, verify_password
from app.db.session import Resources

# 原子计数+首次过期，进程中断不会留下永久限流键。
LIMIT_SCRIPT = """
local n = redis.call('INCR', KEYS[1])
if n == 1 then redis.call('EXPIRE', KEYS[1], 300) end
return n
"""


class AuthService:
    def __init__(self, resources: Resources):
        self.resources = resources
        self.redis = resources.redis
        self.prefix = resources.prefix

    async def limit(self, scope: str, identifier: str) -> None:
        key = f"{self.prefix}auth:limit:{scope}:{digest_secret(identifier)}"
        attempts = await self.redis.eval(LIMIT_SCRIPT, 1, key)
        if attempts > 10:
            raise ApiError(429, "尝试过于频繁，请稍后再试")

    async def captcha(self, client: str) -> dict:
        # 验证码本身也限流，避免匿名请求无限创建 Redis 键。
        await self.limit("captcha", client)
        code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(4))
        captcha_id = str(uuid.uuid4())
        await self.redis.set(f"{self.prefix}captcha:{captcha_id}", digest_secret(code), ex=120)
        return {"captcha_id": captcha_id, "image": captcha_image(code)}

    async def login(self, data: LoginRequest, client: str) -> dict:
        await self.limit("client", client)
        await self.limit("username", data.username)
        expected = await self.redis.getdel(f"{self.prefix}captcha:{data.captcha_id}")
        if expected is None or not hmac.compare_digest(expected, digest_secret(data.code.upper())):
            raise ApiError(401, "验证码错误或已过期")
        settings = self.resources.settings
        valid_password = await asyncio.to_thread(
            verify_password, data.password, settings.admin_password_hash.get_secret_value()
        )
        if (
            not hmac.compare_digest(data.username.encode(), settings.admin_username.encode())
            or not valid_password
        ):
            raise ApiError(401, "用户名或密码错误")
        token = secrets.token_urlsafe(32)
        await self.redis.set(
            f"{self.prefix}session:{digest_secret(token)}", settings.admin_username, ex=43200
        )
        return {"token": token}

    async def authenticate(self, authorization: str | None) -> str:
        if not authorization or not authorization.startswith("Bearer "):
            raise ApiError(401, "请先登录")
        token = authorization[7:]
        if len(token) > 256 or not token:
            raise ApiError(401, "会话无效")
        username = await self.redis.get(f"{self.prefix}session:{digest_secret(token)}")
        if username != self.resources.settings.admin_username:
            raise ApiError(401, "会话无效或已过期")
        return username

    async def logout(self, authorization: str) -> None:
        await self.redis.delete(f"{self.prefix}session:{digest_secret(authorization[7:])}")
