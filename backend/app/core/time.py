from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")
BACKFILL_START = datetime(2026, 11, 1, tzinfo=SHANGHAI)


def utcnow() -> datetime:
    return datetime.now(UTC)


def day_window(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, SHANGHAI)
    return start.astimezone(UTC), (start + timedelta(days=1)).astimezone(UTC)


def report_due_at(day: date) -> datetime:
    return datetime.combine(day + timedelta(days=1), time(8), SHANGHAI).astimezone(UTC)
