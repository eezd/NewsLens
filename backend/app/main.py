import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException

from app.ai.skills import load_skill
from app.api.errors import ApiError
from app.api.routes import router
from app.core.config import Settings
from app.core.logging import configure_logging, request_id
from app.db.session import Resources

logger = logging.getLogger("newslens")


def create_app(settings: Settings | None = None, *, supplied_resources=None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        resource = supplied_resources or Resources(settings or Settings())
        app.state.resources = resource
        for name in ("news-analysis", "daily-report"):
            load_skill(name)
        try:
            yield
        finally:
            if supplied_resources is None:
                await resource.close()

    configure_logging()
    app = FastAPI(title="NewsLens", version="0.1.0", lifespan=lifespan)
    from app.api.ai import router as ai_router
    from app.api.crawling import router as crawling_router
    from app.api.skills import router as skills_router

    app.include_router(router)
    app.include_router(crawling_router)
    app.include_router(ai_router)
    app.include_router(skills_router)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        identity = str(uuid.uuid4())
        token = request_id.set(identity)
        started = time.monotonic()
        try:
            try:
                response = await call_next(request)
            except Exception as error:
                logger.error("请求处理失败", extra={"error_type": type(error).__name__})
                response = error_response(500, 500, "内部处理失败，请凭请求 ID 检查服务日志")
            response.headers["X-Request-ID"] = identity
            return response
        finally:
            logger.info(
                "HTTP 请求完成", extra={"duration_ms": round((time.monotonic() - started) * 1000)}
            )
            request_id.reset(token)

    def error_response(status: int, code: int | str, message: str) -> JSONResponse:
        return JSONResponse(
            status_code=status,
            content=jsonable_encoder({"code": code, "data": None, "message": message}),
        )

    @app.exception_handler(ApiError)
    async def api_error(_request: Request, error: ApiError):
        return error_response(error.status, error.code, error.message)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, error: RequestValidationError):
        # 仅对白名单中的固定业务错误提供原因，绝不回传 input/ctx 或用户请求体。
        safe_reasons = {
            "该本地 Qwen 模型仅允许 OpenAI Chat 且必须关闭思考",
            "Anthropic effort 不支持 xhigh，不自动映射为其他强度",
            "上游地址必须为无凭据、无查询参数的 HTTPS 地址；本机回环允许 HTTP",
            "上游端口无效",
        }
        if _request.url.path.startswith("/api/v1/admin/ai/settings/"):
            for item in error.errors():
                cause = str(item.get("ctx", {}).get("error", ""))
                if cause in safe_reasons:
                    return error_response(422, 422, cause)
        fields = ", ".join(".".join(str(part) for part in item["loc"]) for item in error.errors())
        return error_response(422, 422, f"请求参数无效：{fields}")

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, error: HTTPException):
        return error_response(error.status_code, error.status_code, "请求未找到或不被允许")

    @app.exception_handler(RedisError)
    @app.exception_handler(SQLAlchemyError)
    async def dependency_error(_request: Request, error: Exception):
        logger.error("基础依赖请求失败", extra={"error_type": type(error).__name__})
        return error_response(503, 503, "数据库或 Redis 暂不可用")

    return app


app = create_app()
