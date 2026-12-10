import contextvars
import json
import logging
from datetime import UTC, datetime

request_id = contextvars.ContextVar("request_id", default=None)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # 不串行化异常原文/堆栈及任意 extra，避免连接串、响应正文进入日志。
        return json.dumps(
            {
                "time": datetime.now(UTC).isoformat(),
                "level": record.levelname,
                "event": record.getMessage(),
                "request_id": request_id.get(),
                "job_id": getattr(record, "job_id", None),
                "source": getattr(record, "source", None),
                "duration_ms": getattr(record, "duration_ms", None),
                "error_type": getattr(record, "error_type", None),
                "request_host": getattr(record, "request_host", None),
                "resource_type": getattr(record, "resource_type", None),
                "failure_reason": getattr(record, "failure_reason", None),
            },
            ensure_ascii=False,
        )


def configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("newslens")
    logger.handlers = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False
