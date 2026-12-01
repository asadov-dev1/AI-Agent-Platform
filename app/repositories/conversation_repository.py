from sqlalchemy import delete, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.conversations.models import Conversation, Execution
from app.domain.workspaces.models import Project, Workspace
from app.repositories.org_scope import org_visible

def _tenant_visible(user_id: int):
    """A conversation inside an organization's project is reachable only
    while its owner is still an active member of that organization."""
    org_of_conversation = (
        select(Workspace.organization_id)
        .join(Project, Project.workspace_id == Workspace.id)
        .where(Project.id == Conversation.project_id)
        # Explicit: this subquery is used inside org_visible's EXISTS, where
        # auto-correlation would add ``conversations`` to its own FROM and
        # return one row per project conversation of every user.
        .correlate(Conversation)
        .scalar_subquery()
    )
    return or_(Conversation.project_id.is_(None), org_visible(org_of_conversation, user_id))


class ConversationRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def create(
        self, user_id: int, title: str | None = None, project_id: int | None = None
    ) -> Conversation:
        conversation = Conversation(user_id=user_id, title=title, project_id=project_id)
        self._session.add(conversation)
        await self._session.flush()
        return conversation

    async def get_owned(self, conversation_id: int, user_id: int) -> Conversation | None:
        """Loads a conversation ONLY if it belongs to user_id.

        This is the IDOR guard: callers never fetch by id alone.
        """
        result = await self._session.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.user_id == user_id,
                _tenant_visible(user_id),
            )
        )
        return result.scalar_one_or_none()

    async def lock_owned(self, conversation_id: int, user_id: int) -> Conversation | None:
        """Like get_owned, but takes a row lock (FOR UPDATE) so a concurrent
        message insert (whose FK check needs FOR KEY SHARE on this row)
        waits until the caller's transaction ends."""
        result = await self._session.execute(
            select(Conversation)
            .where(
                Conversation.id == conversation_id,
                Conversation.user_id == user_id,
                _tenant_visible(user_id),
            )
            .with_for_update(of=Conversation)
        )
        return result.scalar_one_or_none()

    async def has_open_execution(self, conversation_id: int) -> bool:
        result = await self._session.execute(
            select(
                exists().where(
                    Execution.conversation_id == conversation_id,
                    Execution.status.in_(("pending", "running")),
                )
            )
        )
        return bool(result.scalar())

    async def set_title(self, conversation: Conversation, title: str | None) -> Conversation:
        conversation.title = title
        await self._session.flush()
        return conversation

    async def delete(self, conversation_id: int) -> None:
        """Deletes the conversation; messages, executions and their events
        go with it through ON DELETE CASCADE. usage_records keep their rows
        (FK SET NULL) so quota and billing totals are unchanged."""
        await self._session.execute(
            delete(Conversation).where(Conversation.id == conversation_id)
        )

    async def list_page_for_user(
        self, user_id: int, before_id: int | None, limit: int
    ) -> list[Conversation]:
        """One page of the user's conversations, newest first.

        Keyset pagination: no OFFSET, and the row count is always capped
        by `limit` in SQL -- there is no code path that loads a user's
        whole conversation history. Ordered by id (a unique, monotonic
        key) rather than created_at so the cursor is a total order:
        created_at can tie and would skip or repeat rows across pages.
        `limit` is required on purpose, so a caller cannot forget it.
        """
        statement = select(Conversation).where(
            Conversation.user_id == user_id, _tenant_visible(user_id)
        )
        if before_id is not None:
            statement = statement.where(Conversation.id < before_id)
        result = await self._session.execute(
            statement.order_by(Conversation.id.desc()).limit(limit)
        )
        return list(result.scalars().all())

    async def list_page_for_user_in_project(
        self, user_id: int, project_id: int, before_id: int | None, limit: int
    ) -> list[Conversation]:
        """One page of the user's conversations in a specific project, newest first."""
        statement = select(Conversation).where(
            Conversation.user_id == user_id, Conversation.project_id == project_id,
            _tenant_visible(user_id),
        )
        if before_id is not None:
            statement = statement.where(Conversation.id < before_id)
        result = await self._session.execute(
            statement.order_by(Conversation.id.desc()).limit(limit)
        )
        return list(result.scalars().all())
