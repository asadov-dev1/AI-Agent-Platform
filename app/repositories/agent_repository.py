from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.org_scope import shared_visible_ids
from app.domain.agents.models import (
    AgentInstall,
    AgentReviewStatus,
    AgentVisibility,
    CustomAgent,
)

_PUBLISHED = (
    CustomAgent.visibility == AgentVisibility.public.value,
    CustomAgent.review_status == AgentReviewStatus.approved.value,
)


class AgentRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def add(self, **fields) -> CustomAgent:
        agent = CustomAgent(**fields)
        self._session.add(agent)
        await self._session.flush()
        return agent

    async def get(self, agent_id: int) -> CustomAgent | None:
        result = await self._session.execute(
            select(CustomAgent)
            .where(CustomAgent.id == agent_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_owned(self, agent_id: int, owner_id: int) -> CustomAgent | None:
        result = await self._session.execute(
            select(CustomAgent)
            .where(CustomAgent.id == agent_id, CustomAgent.owner_id == owner_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_usable(self, agent_id: int, user_id: int) -> CustomAgent | None:
        """The agent, if ``user_id`` may run it: it is their own, or it is
        published (public AND approved) and they installed it."""
        installed = (
            select(AgentInstall.agent_id)
            .where(AgentInstall.agent_id == agent_id, AgentInstall.user_id == user_id)
            .exists()
        )
        result = await self._session.execute(
            select(CustomAgent).where(
                CustomAgent.id == agent_id,
                or_(
                    CustomAgent.owner_id == user_id,
                    and_(*_PUBLISHED, installed),
                    CustomAgent.id.in_(shared_visible_ids(user_id, "agent")),
                ),
            )
        )
        return result.scalar_one_or_none()

    async def count_owned(self, owner_id: int) -> int:
        result = await self._session.execute(
            select(func.count(CustomAgent.id)).where(CustomAgent.owner_id == owner_id)
        )
        return int(result.scalar_one())

    async def list_owned(self, owner_id: int) -> list[CustomAgent]:
        result = await self._session.execute(
            select(CustomAgent).where(CustomAgent.owner_id == owner_id).order_by(CustomAgent.id.desc())
        )
        return list(result.scalars().all())

    async def list_org_shared(self, user_id: int) -> list[CustomAgent]:
        result = await self._session.execute(
            select(CustomAgent)
            .where(CustomAgent.id.in_(shared_visible_ids(user_id, "agent")))
            .order_by(CustomAgent.id.desc())
        )
        return list(result.scalars().all())

    async def list_installed(self, user_id: int) -> list[CustomAgent]:
        result = await self._session.execute(
            select(CustomAgent)
            .join(AgentInstall, AgentInstall.agent_id == CustomAgent.id)
            .where(AgentInstall.user_id == user_id, *_PUBLISHED)
            .order_by(CustomAgent.id.desc())
        )
        return list(result.scalars().all())

    async def installed_ids(self, user_id: int) -> set[int]:
        result = await self._session.execute(
            select(AgentInstall.agent_id).where(AgentInstall.user_id == user_id)
        )
        return set(result.scalars().all())

    async def list_marketplace(
        self, *, search: str | None, offset: int, limit: int
    ) -> list[CustomAgent]:
        statement = select(CustomAgent).where(*_PUBLISHED)
        if search:
            escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pattern = f"%{escaped}%"
            statement = statement.where(
                CustomAgent.name.ilike(pattern, escape="\\")
                | CustomAgent.description.ilike(pattern, escape="\\")
            )
        result = await self._session.execute(
            statement.order_by(CustomAgent.install_count.desc(), CustomAgent.id.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(result.scalars().all())

    async def list_pending_review(self, limit: int) -> list[CustomAgent]:
        result = await self._session.execute(
            select(CustomAgent)
            .where(CustomAgent.review_status == AgentReviewStatus.pending.value)
            .order_by(CustomAgent.id)
            .limit(limit)
        )
        return list(result.scalars().all())

    async def install(self, user_id: int, agent_id: int) -> bool:
        result = await self._session.execute(
            pg_insert(AgentInstall)
            .values(user_id=user_id, agent_id=agent_id)
            .on_conflict_do_nothing(index_elements=["user_id", "agent_id"])
        )
        if result.rowcount == 1:
            await self._session.execute(
                update(CustomAgent)
                .where(CustomAgent.id == agent_id)
                .values(
                    install_count=CustomAgent.install_count + 1,
                    updated_at=CustomAgent.updated_at,
                )
            )
            return True
        return False

    async def uninstall(self, user_id: int, agent_id: int) -> bool:
        result = await self._session.execute(
            delete(AgentInstall).where(
                AgentInstall.user_id == user_id, AgentInstall.agent_id == agent_id
            )
        )
        if result.rowcount == 1:
            await self._session.execute(
                update(CustomAgent)
                .where(CustomAgent.id == agent_id, CustomAgent.install_count > 0)
                .values(
                    install_count=CustomAgent.install_count - 1,
                    updated_at=CustomAgent.updated_at,
                )
            )
            return True
        return False

    async def delete(self, agent_id: int) -> None:
        await self._session.execute(delete(CustomAgent).where(CustomAgent.id == agent_id))
