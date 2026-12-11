import asyncio
import contextlib
import json
import logging
import secrets
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Header, Request, WebSocket, WebSocketDisconnect
from redis.exceptions import RedisError
from sqlalchemy import select

from app.api.errors import ApiError, success
from app.api.routes import Admin, resources
from app.api.schemas import BrowserCommand, BrowserTicket, CrawlRequest, Source
from app.core.security import digest_secret
from app.core.time import utcnow
from app.crawling.browser import LOGIN_CHECK_STATES
from app.crawling.jin10_auth import Jin10CredentialStore
from app.crawling.service import enqueue_source, make_queue
from app.crawling.transport import CrawlError
from app.db.models import Job, SourceState

router = APIRouter(prefix="/api/v1/admin")
logger = logging.getLogger("newslens.browser")


async def browser_state(resource):
    value = await resource.redis.get(resource.prefix + "browser:jin10")
    if value is None:
        return None
    state = json.loads(value)
    async with resource.sessions() as session:
        owned = await session.scalar(
            select(Job.id).where(
                Job.id == UUID(state["job_id"]),
                Job.owner_id == state["owner_id"],
                Job.lease_version == state["version"],
                Job.status.in_(["running", "waiting_human"]),
                Job.lease_expires_at > utcnow(),
            )
        )
    return state if owned else None


@router.post("/sources/{source}/crawl")
async def crawl(source: Source, body: CrawlRequest, request: Request, _admin: Admin):
    try:
        job = await enqueue_source(resources(request), source.value, body.mode)
    except CrawlError as error:
        raise ApiError(409, str(error)) from error
    return success({"job_id": str(job)})


@router.post("/jobs/{job_id}/cancel")
async def cancel(job_id: UUID, request: Request, _admin: Admin):
    if not await make_queue(resources(request)).cancel(job_id):
        raise ApiError(409, "任务已结束或不存在")
    return success()


@router.get("/sources/jin10/auth")
async def jin10_auth(request: Request, _admin: Admin):
    return success(await Jin10CredentialStore(resources(request)).public())


@router.post("/browser/jin10/start")
async def start_browser(request: Request, _admin: Admin):
    resource = resources(request)
    try:
        Jin10CredentialStore(resource).check_key()
    except CrawlError as error:
        raise ApiError(409, "金十采集凭据主密钥不可用", str(error)) from error
    async with resource.sessions.begin() as session:
        state = await session.get(SourceState, "jin10", with_for_update=True)
        if state is None or not state.enabled:
            raise ApiError(409, "来源已禁用")
        existing = await session.scalar(
            select(Job.id)
            .where(
                Job.kind == "browser_login", Job.status.in_(["queued", "running", "waiting_human"])
            )
            .limit(1)
        )
        job = existing or await make_queue(resource).enqueue(
            "browser_login", {}, "browser:login:" + secrets.token_hex(16), session=session
        )
    return success({"job_id": str(job)})


@router.get("/browser/jin10")
async def get_browser(request: Request, _admin: Admin):
    state = await browser_state(resources(request))
    if state is None:
        return success(None)
    check = state.get("login_check")
    return success(
        {
            "session_id": state["session_id"],
            "mode": state["mode"],
            "login_check": check if check in LOGIN_CHECK_STATES else None,
        }
    )


@router.post("/browser/jin10/command")
async def command(body: BrowserCommand, request: Request, _admin: Admin):
    resource = resources(request)
    state = await browser_state(resource)
    if state is None or state["session_id"] != body.session_id:
        raise ApiError(409, "浏览器会话已失效")
    if body.action == "takeover" and state["mode"] not in ("running", "waiting_human"):
        raise ApiError(409, "正在暂停或接管，请等待确认")
    if body.action == "resume" and state["mode"] not in ("paused", "waiting_human"):
        raise ApiError(409, "当前不能恢复采集")
    if not await resource.redis.set(
        resource.prefix + "browser:command:" + body.session_id, body.action, ex=10, nx=True
    ):
        raise ApiError(409, "上一条命令尚未确认")
    return success({"requested": body.action})


@router.post("/browser/jin10/ticket")
async def ticket(
    body: BrowserTicket, request: Request, _admin: Admin, authorization: str = Header()
):
    resource = resources(request)
    state = await browser_state(resource)
    if state is None or state["session_id"] != body.session_id:
        raise ApiError(409, "浏览器会话已失效")
    if body.mode == "control" and state["mode"] != "paused":
        raise ApiError(409, "worker 尚未确认暂停，不允许输入")
    value = secrets.token_urlsafe(32)
    await resource.redis.set(
        resource.prefix + "browser:ticket:" + digest_secret(value),
        json.dumps(
            {
                "session_id": body.session_id,
                "mode": body.mode,
                "token_hash": digest_secret(authorization[7:]),
            }
        ),
        ex=30,
    )
    return success({"ticket": value})


@router.websocket("/browser/jin10/ws")
async def bridge(websocket: WebSocket):
    resource = resources(websocket)
    # 票据放子协议，不放 URL（避免访问日志记录）；只接固定本机 VNC。
    protocols = websocket.scope.get("subprotocols", [])
    origin = websocket.headers.get("origin")
    public = urlsplit(resource.settings.public_base_url)
    expected_origin = f"{public.scheme}://{public.netloc}"
    if len(protocols) != 2 or protocols[0] != "newslens-vnc" or origin != expected_origin:
        await websocket.close(code=1008)
        return
    writer = None
    tasks = []
    connection_id = secrets.token_hex(16)
    controller_key = resource.prefix + "browser:controller"
    credentials = None
    try:
        raw = await resource.redis.getdel(
            resource.prefix + "browser:ticket:" + digest_secret(protocols[1])
        )
        if not raw:
            await websocket.close(code=1008)
            return
        credentials = json.loads(raw)

        async def authorized():
            state = await browser_state(resource)
            valid = await resource.redis.get(
                resource.prefix + "session:" + credentials["token_hash"]
            )
            if (
                not state
                or state["session_id"] != credentials["session_id"]
                or valid != resource.settings.admin_username
            ):
                return False
            if credentials["mode"] == "control":
                pending = await resource.redis.get(
                    resource.prefix + "browser:command:" + credentials["session_id"]
                )
                if state["mode"] != "paused" or pending is not None:
                    return False
                if await resource.redis.get(controller_key) != connection_id:
                    return False
                await resource.redis.expire(controller_key, 45)
            return True

        if credentials["mode"] == "control":
            if not await resource.redis.set(controller_key, connection_id, nx=True, ex=45):
                await websocket.close(code=1008)
                return
        if not await authorized():
            await websocket.close(code=1008)
            return
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", 15043 if credentials["mode"] == "control" else 15042
        )
        await websocket.accept(subprotocol="newslens-vnc")

        async def upstream():
            while True:
                data = await websocket.receive_bytes()
                if len(data) > 1024 * 1024 or not await authorized():
                    return
                # 只读连接的输入由独立 x11vnc -viewonly 在服务端拒绝。
                writer.write(data)
                await writer.drain()

        async def downstream():
            while data := await reader.read(65536):
                await websocket.send_bytes(data)

        async def watchdog():
            while True:
                if not await authorized():
                    return
                await asyncio.sleep(1)

        tasks = [asyncio.create_task(fn()) for fn in (upstream, downstream, watchdog)]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            await task
    except (WebSocketDisconnect, OSError):
        pass
    except Exception as error:
        # 不输出票据、Cookie、Profile、原始网络异常；故障关闭连接而不恢复浏览器。
        logger.error("浏览器桥接失败", extra={"error_type": type(error).__name__})
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if writer:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
        try:
            if credentials and credentials["mode"] == "control":
                if await resource.redis.get(controller_key) == connection_id:
                    await resource.redis.delete(controller_key)
                    await resource.redis.set(
                        resource.prefix + "browser:command:" + credentials["session_id"],
                        "release",
                        ex=10,
                        nx=True,
                    )
        except RedisError as error:
            logger.error("浏览器控制权清理失败", extra={"error_type": type(error).__name__})
        finally:
            with contextlib.suppress(RuntimeError):
                await websocket.close(code=1000)
