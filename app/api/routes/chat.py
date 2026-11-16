from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import ConversationIdPath
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.database.session import get_db_session
from app.domain.users.models import User
from app.schemas.chat import MessageResponse, SendMessageRequest
from app.services.chat_factory import build_chat_service

router = APIRouter(prefix="/api/v1/conversations", tags=["chat"])

_settings = get_settings()


@router.post(
    "/{conversation_id}/messages",
    response_model=MessageResponse,
    status_code=202,
)
async def send_message(
    conversation_id: ConversationIdPath,
    payload: SendMessageRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(rate_limiter("chat", _settings.rate_limit_chat_per_minute)),
) -> MessageResponse:
    service = build_chat_service(session, _settings)
    pending_reply = await service.send_message(
        conversation_id,
        current_user.id,
        payload.content,
        preferred_model=payload.preferred_model,
        preferred_agent_id=payload.preferred_agent_id,
        file_ids=payload.file_ids,
    )
    return MessageResponse.model_validate(pending_reply)
