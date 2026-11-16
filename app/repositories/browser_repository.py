from datetime import datetime, timezone

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.domain.browser.models import BrowserAction, BrowserSession
from app.domain.sandbox.models import Sandbox

_OPEN = ("queued", "running")


class BrowserRepository:
    """Every lookup is owner-scoped: another user's id is simply "not found"."""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def add_session(self, **fields) -> BrowserSession:
        obj = BrowserSession(**fields)
        self._session.add(obj)
        await self._session.flush()
        return obj

    async def get_session(self, session_id: int, owner_id: int, *, with_state: bool = False) -> BrowserSession | None:
        stmt = select(BrowserSession).where(BrowserSession.id == session_id, BrowserSession.owner_id == owner_id)
        stmt = stmt.options(undefer(BrowserSession.last_elements))
        if with_state:
            stmt = stmt.options(undefer(BrowserSession.storage_state_enc))
        return (await self._session.execute(stmt.execution_options(populate_existing=True))).scalar_one_or_none()

    async def list_sessions(self, owner_id: int, limit: int, before_id: int | None) -> list[BrowserSession]:
        stmt = select(BrowserSession).where(BrowserSession.owner_id == owner_id)
        if before_id:
            stmt = stmt.where(BrowserSession.id < before_id)
        return list((await self._session.execute(stmt.order_by(BrowserSession.id.desc()).limit(limit))).scalars())

    async def count_active_sessions(self, owner_id: int) -> int:
        return (await self._session.execute(
            select(func.count()).select_from(BrowserSession)
            .where(BrowserSession.owner_id == owner_id, BrowserSession.status == "active")
        )).scalar_one()

    async def find_scoped_session(self, owner_id: int, project_id: int, scope_key: str) -> BrowserSession | None:
        stmt = (
            select(BrowserSession)
            .where(BrowserSession.owner_id == owner_id, BrowserSession.project_id == project_id,
                   BrowserSession.scope_key == scope_key, BrowserSession.status == "active")
            .order_by(BrowserSession.id.desc()).limit(1).options(undefer(BrowserSession.last_elements))
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def add_action(self, **fields) -> BrowserAction:
        obj = BrowserAction(**fields)
        self._session.add(obj)
        await self._session.flush()
        return obj

    async def get_action(self, action_id: int, owner_id: int, *, detail: bool = False) -> BrowserAction | None:
        stmt = select(BrowserAction).where(BrowserAction.id == action_id, BrowserAction.owner_id == owner_id)
        if detail:
            stmt = stmt.options(undefer(BrowserAction.page_text), undefer(BrowserAction.elements))
        return (await self._session.execute(stmt.execution_options(populate_existing=True))).scalar_one_or_none()

    async def get_action_by_sandbox(self, sandbox_id: int) -> BrowserAction | None:
        return (await self._session.execute(
            select(BrowserAction).where(BrowserAction.sandbox_id == sandbox_id).execution_options(populate_existing=True)
        )).scalar_one_or_none()

    async def list_actions(self, session_id: int, owner_id: int, limit: int, before_id: int | None) -> list[BrowserAction]:
        stmt = select(BrowserAction).where(BrowserAction.session_id == session_id, BrowserAction.owner_id == owner_id)
        if before_id:
            stmt = stmt.where(BrowserAction.id < before_id)
        return list((await self._session.execute(stmt.order_by(BrowserAction.id.desc()).limit(limit))).scalars())

    async def screenshot(self, action_id: int, owner_id: int) -> bytes | None:
        return (await self._session.execute(
            select(BrowserAction.screenshot).where(BrowserAction.id == action_id, BrowserAction.owner_id == owner_id)
        )).scalar_one_or_none()

    async def count_open_actions(self, owner_id: int) -> int:
        return (await self._session.execute(
            select(func.count()).select_from(BrowserAction)
            .where(BrowserAction.owner_id == owner_id, BrowserAction.status.in_(_OPEN))
        )).scalar_one()

    async def open_action_for_session(self, session_id: int) -> BrowserAction | None:
        return (await self._session.execute(
            select(BrowserAction).where(BrowserAction.session_id == session_id, BrowserAction.status.in_(_OPEN)).limit(1)
        )).scalar_one_or_none()

    async def claim_for_finalize(self, action_id: int, status: str) -> bool:
        """Compare-and-set from an open status: exactly one finaliser wins."""
        result = await self._session.execute(
            update(BrowserAction).where(BrowserAction.id == action_id, BrowserAction.status.in_(_OPEN))
            .values(status=status, completed_at=datetime.now(timezone.utc))
        )
        return result.rowcount == 1

    async def sandbox(self, sandbox_id: int) -> Sandbox | None:
        return (await self._session.execute(
            select(Sandbox).where(Sandbox.id == sandbox_id).execution_options(populate_existing=True)
        )).scalar_one_or_none()
