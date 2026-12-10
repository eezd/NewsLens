"""两份 SKILL 的不可变版本；仅显式管理操作写入，不修改任务快照。"""

from difflib import unified_diff
from hashlib import sha256
from typing import Literal

from pydantic import Field, field_validator
from sqlalchemy import func, select

from app.ai.skills import Skill, load_skill
from app.api.errors import ApiError
from app.api.schemas import StrictModel
from app.core.time import utcnow
from app.db.models import AppSetting

SkillPurpose = Literal["realtime", "daily"]
NAMES = {"realtime": "news-analysis", "daily": "daily-report"}


class SaveSkill(StrictModel):
    content: str = Field(min_length=1, max_length=20000)
    change_note: str = Field(min_length=1, max_length=200)
    expected_revision: int = Field(ge=0, strict=True)

    @field_validator("content", "change_note")
    @classmethod
    def not_blank(cls, value):
        if not value.strip():
            raise ValueError("内容和提交说明不能为空")
        return value


class RollbackSkill(StrictModel):
    target_revision: int = Field(ge=0, strict=True)
    expected_revision: int = Field(ge=0, strict=True)
    change_note: str = Field(min_length=1, max_length=200)

    @field_validator("change_note")
    @classmethod
    def not_blank(cls, value):
        return SaveSkill.not_blank(value)


class SkillStore:
    def __init__(self, session):
        self.session = session

    @staticmethod
    def prefix(purpose):
        return "skill:" + purpose + ":"

    async def version(self, purpose, revision):
        row = await self.session.get(AppSetting, self.prefix(purpose) + "v" + str(revision))
        if row:
            return dict(row.value)
        if revision == 0:
            skill = load_skill(NAMES[purpose])
            return {
                "revision": 0,
                "content": skill.content,
                "hash": skill.hash,
                "created_at": None,
                "created_by": None,
                "change_note": "系统内置",
                "rollback_from": None,
                "deleted_at": None,
                "origin": "builtin",
            }
        raise ApiError(404, "SKILL 版本不存在")

    async def current(self, purpose):
        head = await self.session.get(AppSetting, self.prefix(purpose) + "head")
        return await self.version(purpose, head.value["active_revision"] if head else 0)

    async def skill(self, purpose):
        value = await self.current(purpose)
        return Skill(content=value["content"], hash=value["hash"])

    async def versions(self, purpose, page, page_size):
        current = await self.current(purpose)
        rows = (
            await self.session.scalars(
                select(AppSetting).where(AppSetting.key.startswith(self.prefix(purpose) + "v"))
            )
        ).all()
        values = [dict(row.value) for row in rows] or [await self.version(purpose, 0)]
        values.sort(key=lambda value: value["revision"], reverse=True)
        return {
            "items": [
                {
                    **{k: v for k, v in value.items() if k != "content"},
                    "is_current": value["revision"] == current["revision"],
                }
                for value in values[(page - 1) * page_size : page * page_size]
            ],
            "total": len(values),
            "page": page,
            "page_size": page_size,
        }

    async def lock(self, purpose):
        # 首次保存还没有 head 行，因此使用用途级事务锁而不是只锁已有行。
        await self.session.execute(
            select(func.pg_advisory_xact_lock(2404, 1 if purpose == "realtime" else 2))
        )
        self.session.expire_all()

    async def save(self, purpose, body, username, *, rollback_from=None):
        await self.lock(purpose)
        current = await self.current(purpose)
        if current["revision"] != body.expected_revision:
            raise ApiError(409, "SKILL 已被其他操作更新，请对比后重新提交")
        if current["content"] == body.content:
            raise ApiError(409, "内容未变化，不创建空版本")
        head_key = self.prefix(purpose) + "head"
        head = await self.session.get(AppSetting, head_key)
        revision = head.value["next_revision"] if head else 1
        if not head:
            self.session.add(AppSetting(key=self.prefix(purpose) + "v0", value=current))
            head = AppSetting(key=head_key, value={})
            self.session.add(head)
        value = {
            "revision": revision,
            "content": body.content,
            "hash": sha256(body.content.encode()).hexdigest(),
            "created_at": utcnow().isoformat(),
            "created_by": username,
            "change_note": body.change_note,
            "rollback_from": rollback_from,
            "deleted_at": None,
            "origin": "custom",
        }
        self.session.add(AppSetting(key=self.prefix(purpose) + "v" + str(revision), value=value))
        head.value = {"active_revision": revision, "next_revision": revision + 1}
        head.version = (head.version or 0) + 1
        head.updated_at = utcnow()
        return value

    async def rollback(self, purpose, body, username):
        await self.lock(purpose)
        target = await self.version(purpose, body.target_revision)
        if target["deleted_at"]:
            raise ApiError(409, "不能回滚已删除版本")
        return await self.save(
            purpose,
            SaveSkill(
                content=target["content"],
                change_note=body.change_note,
                expected_revision=body.expected_revision,
            ),
            username,
            rollback_from=body.target_revision,
        )

    async def delete(self, purpose, revision):
        await self.lock(purpose)
        current = await self.current(purpose)
        if revision in (0, current["revision"]):
            raise ApiError(409, "不能删除内置版本或当前版本")
        value = await self.version(purpose, revision)
        if value["deleted_at"]:
            raise ApiError(409, "版本已删除")
        row = await self.session.get(AppSetting, self.prefix(purpose) + "v" + str(revision))
        row.value = {**value, "deleted_at": utcnow().isoformat()}

    async def diff(self, purpose, before, after):
        left = await self.version(purpose, before)
        right = await self.version(purpose, after)
        return {
            "from_revision": before,
            "to_revision": after,
            "diff": "".join(
                unified_diff(
                    left["content"].splitlines(keepends=True),
                    right["content"].splitlines(keepends=True),
                    fromfile=f"v{before}",
                    tofile=f"v{after}",
                )
            ),
        }
