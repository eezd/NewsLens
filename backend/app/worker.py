import argparse
import asyncio
import logging
import signal
import uuid

from app.ai.concurrency import load_analysis_concurrency
from app.ai.config import AIError
from app.ai.service import AIService
from app.core.config import Settings
from app.core.logging import configure_logging
from app.core.time import utcnow
from app.crawling.realtime import RealtimeScheduler
from app.crawling.service import make_queue
from app.crawling.transport import CrawlError
from app.db.session import resources_context
from app.services.jobs import JobQueue, Lease, ai_retry_reason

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
        if isinstance(error, AIError) and ai_retry_reason(lease.kind, reason):
            await queue.finish(lease, error=reason)
        else:
            await queue.finish(lease, error=f"任务执行失败: {reason}")
    finally:
        work.cancel()
        pulse.cancel()
        await asyncio.gather(work, pulse, return_exceptions=True)


async def run(*, once: bool = False) -> None:
    owner = str(uuid.uuid4())
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    def terminate():
        # 信号只通知退出，由下方统一取消通道，避免打断任务已经开始的清理。
        stop.set()

    loop.add_signal_handler(signal.SIGTERM, terminate)
    async with resources_context(Settings()) as resources:
        # 自动采集仅安排增量；历史回补仍须管理员显式入队。
        queue = make_queue(resources)
        scheduler = RealtimeScheduler(resources, queue)
        ai = AIService(resources, queue)
        last_ai_tick = loop.time() - 15

        async def worker_pulse() -> None:
            while True:
                await resources.redis.set(
                    resources.prefix + "worker:heartbeat", utcnow().isoformat(), ex=45
                )
                await asyncio.sleep(15)

        async def lane_loop(lane):
            nonlocal last_ai_tick
            while not stop.is_set():
                await resources.redis.ping()
                if once and loop.time() - last_ai_tick >= 15:
                    await ai.tick()
                    last_ai_tick = loop.time()
                lease = await queue.claim(owner + ":" + lane, lane=lane)
                if stop.is_set():
                    return
                if lease:
                    try:
                        await execute(queue, lease)
                    except asyncio.CancelledError:
                        if not stop.is_set():
                            raise
                if once:
                    return
                try:
                    await asyncio.wait_for(stop.wait(), timeout=1)
                except TimeoutError:
                    pass

        async def collection_loop():
            while not stop.is_set():
                await scheduler.tick()
                try:
                    await asyncio.wait_for(stop.wait(), timeout=15)
                except TimeoutError:
                    pass

        async def analysis_loop():
            nonlocal last_ai_tick
            tasks = set()
            try:
                while not stop.is_set():
                    for task in list(tasks):
                        if task.done():
                            tasks.remove(task)
                            task.result()  # 执行基础设施失败须传递到 worker 统一清理。
                    await resources.redis.ping()
                    if loop.time() - last_ai_tick >= 15:
                        await ai.tick()
                        last_ai_tick = loop.time()
                    async with resources.sessions() as session:
                        limit = (await load_analysis_concurrency(session)).max_concurrency
                    # 降低上限不取消在途任务；完成释放后才继续领取。
                    while len(tasks) < limit and not stop.is_set():
                        lease = await queue.claim(owner + ":analysis", lane="analysis")
                        if lease is None:
                            break
                        tasks.add(asyncio.create_task(execute(queue, lease)))
                    if tasks:
                        await asyncio.wait(tasks, timeout=1, return_when=asyncio.FIRST_COMPLETED)
                    else:
                        try:
                            await asyncio.wait_for(stop.wait(), timeout=1)
                        except TimeoutError:
                            pass
            finally:
                # 清理已因本通道故障开始时，外层退出仍可能取消本通道；不能再传递给子任务。
                for task in tasks:
                    task.cancel()
                cleanup = asyncio.gather(*tasks, return_exceptions=True)
                while not cleanup.done():
                    try:
                        await asyncio.shield(cleanup)
                    except asyncio.CancelledError:
                        # 保留原始故障/取消，退出 finally 前必须等资源清理完毕。
                        continue

        pulse = asyncio.create_task(worker_pulse())
        lanes = [
            asyncio.create_task(lane_loop(lane))
            for lane in (["all"] if once else ["general", "login"])
        ]
        if not once:
            lanes.extend(
                [
                    asyncio.create_task(analysis_loop()),
                    asyncio.create_task(collection_loop()),
                ]
            )
        stopped = asyncio.create_task(stop.wait())
        try:
            done, _ = await asyncio.wait(
                [pulse, stopped, *lanes], return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                await task  # 通道或全局心跳基础设施失败时，退出并清理所有活动任务。
        finally:
            stop.set()
            for task in [pulse, stopped, *lanes]:
                task.cancel()
            await asyncio.gather(pulse, stopped, *lanes, return_exceptions=True)
            loop.remove_signal_handler(signal.SIGTERM)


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
