"""核验两个实际进程对应候选产物、API 就绪及切换后的真实 worker 心跳。"""

import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

candidate = Path(sys.argv[1]).resolve()
started = time.time()
last_error = None
for _attempt in range(30):
    try:
        for role in ("api", "worker"):
            unit = f"newslens-{role}.service"
            subprocess.run(["systemctl", "is-active", "--quiet", unit], check=True)
            pid = int(
                subprocess.check_output(["systemctl", "show", unit, "-p", "MainPID", "--value"])
            )
            if Path(f"/proc/{pid}/cwd").resolve() != candidate / "backend":
                raise RuntimeError("进程与候选构建不一致")
        # 不使用调用者代理，永远只检查固定回环地址。
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:15040/api/v1/health/ready", timeout=3) as response:
            if json.load(response)["code"] != 0:
                raise RuntimeError("API 未就绪")
        check = subprocess.run(
            [
                str(candidate / "backend/.venv/bin/python"),
                "-c",
                """
import asyncio
from datetime import datetime
from app.core.config import Settings
from redis.asyncio import Redis
async def main():
    r=Redis.from_url(Settings().redis_url.get_secret_value(),decode_responses=True)
    try:
        value=await r.get('newslens:worker:heartbeat')
        print(datetime.fromisoformat(value).timestamp() if value else 0)
    finally:
        await r.aclose()
try:
    asyncio.run(main())
except Exception:
    raise SystemExit(1) from None
""",
            ],
            cwd=candidate / "backend",
            capture_output=True,
            text=True,
        )
        if check.returncode or float(check.stdout) < started:
            raise RuntimeError("等待本次运行的 worker 新心跳")
        print("构建身份/API 就绪/worker 新心跳验证通过：" + candidate.name)
        break
    except Exception as error:
        last_error = type(error).__name__
        time.sleep(1)
else:
    raise SystemExit(f"运行验证失败：{last_error}")
