from uuid import UUID

from pydantic import Field

from app.api.schemas import Source, StrictModel


class Coverage(StrictModel):
    enabled_sources: list[Source]
    scanned_sources: list[Source]
    pending_details: int = Field(ge=0)
    restricted_articles: int = Field(ge=0)
    missing_analyses: int = Field(ge=0)
    # 历史日报没有保存此项，不能把未知当作零。
    filtered: int | None = Field(default=None, ge=0)

    @property
    def complete(self) -> bool:
        return (
            bool(self.enabled_sources)
            and set(self.enabled_sources) <= set(self.scanned_sources)
            and self.pending_details == self.restricted_articles == self.missing_analyses == 0
        )


def require_publishable(coverage: Coverage, snapshot: set[UUID], current: set[UUID]) -> None:
    if not coverage.complete:
        raise ValueError("日报覆盖不完整，不得正式发布")
    if not snapshot:
        raise ValueError("当日无可汇总新闻，不生成 AI 日报")
    if snapshot != current:
        raise ValueError("日报输入已变化，需要重新生成")
