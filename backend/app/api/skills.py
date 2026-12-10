from fastapi import APIRouter, Query

from app.ai.skill_store import RollbackSkill, SaveSkill, SkillPurpose, SkillStore
from app.api.errors import success
from app.api.routes import Admin, Database, Page, PageSize

router = APIRouter(prefix="/api/v1/admin/skills")


@router.get("/{purpose}")
async def current(purpose: SkillPurpose, _admin: Admin, session: Database):
    return success(await SkillStore(session).current(purpose))


@router.get("/{purpose}/versions")
async def versions(
    purpose: SkillPurpose,
    _admin: Admin,
    session: Database,
    page: Page = 1,
    page_size: PageSize = 20,
):
    return success(await SkillStore(session).versions(purpose, page, page_size))


@router.get("/{purpose}/versions/{revision}")
async def version(purpose: SkillPurpose, revision: int, _admin: Admin, session: Database):
    return success(await SkillStore(session).version(purpose, revision))


@router.get("/{purpose}/diff")
async def diff(
    purpose: SkillPurpose,
    _admin: Admin,
    session: Database,
    from_revision: int = Query(ge=0),
    to_revision: int = Query(ge=0),
):
    return success(await SkillStore(session).diff(purpose, from_revision, to_revision))


@router.post("/{purpose}/versions")
async def save(purpose: SkillPurpose, body: SaveSkill, username: Admin, session: Database):
    async with session.begin():
        result = await SkillStore(session).save(purpose, body, username)
    return success(result)


@router.post("/{purpose}/rollback")
async def rollback(purpose: SkillPurpose, body: RollbackSkill, username: Admin, session: Database):
    async with session.begin():
        result = await SkillStore(session).rollback(purpose, body, username)
    return success(result)


@router.delete("/{purpose}/versions/{revision}")
async def delete(purpose: SkillPurpose, revision: int, _admin: Admin, session: Database):
    async with session.begin():
        await SkillStore(session).delete(purpose, revision)
    return success()
