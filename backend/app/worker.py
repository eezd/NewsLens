import argparse
import asyncio
import logging
import signal
import uuid

from app.ai.config import AIError
from app.ai.service import AIService
from app.core.config import Settings
from app.core.logging import configure_logging
from app.core.time import utcnow
from app.crawling.service import make_queue
from app.crawling.transport import CrawlError
from app.db.session import resources_context
from app.services.jobs import JobQueue, Lease

logger = logging.getLogger("newslens")


async def execute(queue: JobQueue, lease: Lease) -> None:
    handler = queue.handlers.get(lease.kind)
    if handler is None:
        await queue.finish(lease, error="FEATURE_NOT_READY: 任务处理器尚未实现")
        return

    async def heartbeat() -> None:
        while True:
            await asyncio.sleep(15)
            if not await queue.heartbeat(lease):
                raise RuntimeError("任务所有权已失效")

    work = asyncio.create_task(handler.run(lease, lease.payload))
    pulse = asyncio.create_task(heartbeat())
    try:
        done, _ = await asyncio.wait([work, pulse], return_when=asyncio.FIRST_COMPLETED)
        if pulse in done:
            await pulse
        result = await work
        await queue.finish(lease, result=result)
    except asyncio.CancelledError:
        # 停机不伪造成功；租约到期后按处理器的安全恢复策略处理。
        raise
    except Exception as error:
        logger.error(
            "任务执行失败", extra={"job_id": str(lease.id), "error_type": type(error).__name__}
        )
        reason = str(error) if isinstance(error, (CrawlError, AIError)) else type(error).__name__
        await queue.finish(lease, error=f"任务执行失败: {reason}")
    finally:
        work.cancel()
        pulse.cancel()
        await asyncio.gather(work, pulse, return_exceptions=True)


async def run(*, once: bool = False) -> None:
    owner = str(uuid.uuid4())
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    active_task = None

    def terminate():
        stop.set()
        if active_task:
            active_task.cancel()

    loop.add_signal_handler(signal.SIGTERM, terminate)
    async with resources_context(Settings()) as resources:
        # 采集仍显式入队；AI 补漏仅在管理员已测试并启用配置后运行。
        queue = make_queue(resources)
        ai = AIService(resources, queue)
        last_ai_tick = loop.time() - 15

        async def worker_pulse() -> None:
            while True:
                await resources.redis.set(
                    resources.prefix + "worker:heartbeat", utcnow().isoformat(), ex=45
                )
                await asyncio.sleep(15)

        pulse = asyncio.create_task(worker_pulse())
        try:
            while not stop.is_set():
                await resources.redis.ping()
                if pulse.done():
                    await pulse  # 心跳故障不得继续领取任务。
                if loop.time() - last_ai_tick >= 15:
                    await ai.tick()
                    last_ai_tick = loop.time()
                lease = await queue.claim(owner)
                if stop.is_set():
                    return
                if lease:
                    active_task = asyncio.create_task(execute(queue, lease))
                    try:
                        await active_task
                    except asyncio.CancelledError:
                        if not stop.is_set():
                            raise
                    finally:
                        active_task = None
                else:
                    logger.info("无可执行任务")
                if once:
                    return
                try:
                    await asyncio.wait_for(stop.wait(), timeout=1)
                except TimeoutError:
                    pass
        finally:
            pulse.cancel()
            await asyncio.gather(pulse, return_exceptions=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="NewsLens 独立任务进程")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    configure_logging()
    try:
        asyncio.run(run(once=args.once))
    except KeyboardInterrupt:
        pass
    except Exception as error:
        logger.error("worker 启动或运行失败", extra={"error_type": type(error).__name__})
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
