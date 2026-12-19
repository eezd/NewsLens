from datetime import date, datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from app.core.time import utcnow


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Source(StrEnum):
    WALLSTREETCN = "wallstreetcn"
    CLS = "cls"
    JIN10 = "jin10"


class LoginRequest(StrictModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)
    captcha_id: UUID
    code: str = Field(min_length=1, max_length=16)


class BackfillSettings(StrictModel):
    start_at: AwareDatetime

    @field_validator("start_at")
    @classmethod
    def not_future(cls, value: datetime) -> datetime:
        if value > utcnow():
            raise ValueError("回补起点不能晚于当前时间")
        return value


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_HUMAN = "waiting_human"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class CrawlIncrementalPayload(StrictModel):
    kind: Literal["crawl_incremental"] = "crawl_incremental"
    source: Source
    cycle_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")


class CrawlBackfillPayload(StrictModel):
    kind: Literal["crawl_backfill"] = "crawl_backfill"
    source: Source
    start_at: AwareDatetime


class BrowserLoginPayload(StrictModel):
    kind: Literal["browser_login"] = "browser_login"
    source: Literal["jin10"] = "jin10"


class CrawlSamplePayload(StrictModel):
    kind: Literal["crawl_sample"] = "crawl_sample"
    source: Source


class CrawlDetailsPayload(StrictModel):
    kind: Literal["crawl_details"] = "crawl_details"
    source: Source
    empty_only: bool = False


class CrawlRequest(StrictModel):
    mode: Literal["incremental", "backfill", "details", "sample"]


class BrowserCommand(StrictModel):
    session_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    action: Literal["takeover", "resume", "release"]


class BrowserTicket(StrictModel):
    session_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    mode: Literal["view", "control"] = "view"


class AnalyzeNewsPayload(StrictModel):
    kind: Literal["analyze_news"] = "analyze_news"
    news_id: UUID
    news_revision: int = Field(ge=1)
    historical: bool = False
    config_hash: str = Field(default="", pattern=r"^[a-f0-9]{64}$|^$")
    skill_hash: str = Field(default="", pattern=r"^[a-f0-9]{64}$|^$")


class BuildDailyReportPayload(StrictModel):
    kind: Literal["build_daily_report"] = "build_daily_report"
    report_date: date
    input_hash: str = Field(default="", pattern=r"^[a-f0-9]{64}$|^$")
    historical: bool = False
    config_hash: str = Field(default="", pattern=r"^[a-f0-9]{64}$|^$")
    skill_hash: str = Field(default="", pattern=r"^[a-f0-9]{64}$|^$")
