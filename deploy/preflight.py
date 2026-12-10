"""部署前只读检查：不创建数据库、不迁移、不接触新闻站。"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))

from app.core.config import Settings
from app.db.session import Resources


async def main():
    resource = None
    try:
        settings = Settings()
        if settings.public_base_url != "https://news.134333.xyz":
            raise ValueError("PUBLIC_BASE_URL 未配置为正式域名")
        resource = Resources(settings)
        status = await resource.readiness()
        if not all(status.values()):
            raise RuntimeError("数据库/Redis/迁移版本尚未就绪")
        print("正式配置与数据库/Redis 只读就绪检查通过")
    except Exception as error:
        # 连接原始异常/验证输入可能包含秘密，仅输出类型。
        print(f"部署前检查失败：{type(error).__name__}", file=sys.stderr)
        raise SystemExit(1) from None
    finally:
        if resource:
            await resource.close()


asyncio.run(main())
