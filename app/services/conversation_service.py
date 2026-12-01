from app.core.exceptions import ConflictError, NotFoundError
from app.domain.conversations.models import Conversation, Message
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.message_repository import MessageRepository


class ConversationService:
    def __init__(
        self,
        conversation_repository: ConversationRepository,
        message_repository: MessageRepository,
    ):
        self._conversations = conversation_repository
        self._messages = message_repository

    async def create_conversation(
        self, user_id: int, title: str | None = None, project_id: int | None = None
    ) -> Conversation:
        return await self._conversations.create(
            user_id=user_id, title=title, project_id=project_id
        )

    async def list_conversations(
        self, user_id: int, before_id: int | None, limit: int
    ) -> list[Conversation]:
        return await self._conversations.list_page_for_user(
            user_id, before_id=before_id, limit=limit
        )

    async def list_conversations_in_project(
        self, user_id: int, project_id: int, before_id: int | None, limit: int
    ) -> list[Conversation]:
        return await self._conversations.list_page_for_user_in_project(
            user_id, project_id, before_id=before_id, limit=limit
        )

    async def get_owned_conversation(self, conversation_id: int, user_id: int) -> Conversation:
        conversation = await self._conversations.get_owned(conversation_id, user_id)
        if conversation is None:
            # Deliberately identical to a "doesn't exist" response -- never
            # reveal whether a conversation exists but belongs to someone else.
            raise NotFoundError("Conversation not found")
        return conversation

    async def list_messages(
        self, conversation_id: int, user_id: int, after_id: int = 0, limit: int = 50
    ) -> list[Message]:
        await self.get_owned_conversation(conversation_id, user_id)
        return await self._messages.list_page(conversation_id, after_id=after_id, limit=limit)

    async def rename_conversation(
        self, conversation_id: int, user_id: int, title: str | None
    ) -> Conversation:
        conversation = await self.get_owned_conversation(conversation_id, user_id)
        return await self._conversations.set_title(conversation, title)

    async def delete_conversation(self, conversation_id: int, user_id: int) -> Conversation:
        """Refuses while a reply is still being generated: the worker would
        otherwise lose its execution row mid-run. Cancel it first."""
        conversation = await self._conversations.lock_owned(conversation_id, user_id)
        if conversation is None:
            raise NotFoundError("Conversation not found")
        if await self._conversations.has_open_execution(conversation_id):
            raise ConflictError(
                "A reply is still being generated in this conversation; cancel it before deleting"
            )
        await self._conversations.delete(conversation_id)
        return conversation
