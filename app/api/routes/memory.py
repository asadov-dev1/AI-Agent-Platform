"""Long-term memory: the user reviews, adds, searches and deletes what
the platform remembers about them. Strictly per-user."""
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX, BeforeIdQuery
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.core.exceptions import NotFoundError
from app.database.session import get_db_session
from app.domain.users.models import User
from app.repositories.memory_repository import MemoryRepository
from app.schemas.memory import (
    MemoryCreateRequest,
    MemoryResponse,
    MemorySearchHit,
    MemorySearchRequest,
)
from app.services.audit_service import AuditService
from app.services.memory_service import MemoryService

router = APIRouter(prefix="/api/v1/memories", tags=["memory"])
_settings = get_settings()

MemoryIdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]
# Saving and searching each make one embedding call.
_memory_rate_limit = rate_limiter("memory", _settings.rate_limit_chat_per_minute)


@router.get("", response_model=list[MemoryResponse])
async def list_memories(
    before_id: BeforeIdQuery = None,
    limit: int = Query(default=50, ge=1, le=100),
    project_id: int | None = Query(default=None, ge=1, le=POSTGRES_INTEGER_MAX),
    kind: str | None = Query(default=None, pattern="^(fact|preference|note|summary)$"),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[MemoryResponse]:
    memories = await MemoryRepository(session).list_page(
        current_user.id, before_id=before_id, limit=limit, project_id=project_id, kind=kind
    )
    return [MemoryResponse.from_model(m) for m in memories]


@router.post("", response_model=MemoryResponse)
async def create_memory(
    payload: MemoryCreateRequest,
    response: Response,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(_memory_rate_limit),
) -> MemoryResponse:
    """201 when stored; 200 with the existing memory when the same text
    is already remembered in that scope."""
    memory, created = await MemoryService(session).save(
        current_user.id, payload.content, kind=payload.kind, project_id=payload.project_id
    )
    result = MemoryResponse.from_model(memory)
    await session.commit()
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return result


@router.post("/search", response_model=list[MemorySearchHit])
async def search_memories(
    payload: MemorySearchRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(_memory_rate_limit),
) -> list[MemorySearchHit]:
    hits = await MemoryService(session).search(
        current_user.id, payload.query, project_id=payload.project_id, limit=payload.limit
    )
    result = [
        MemorySearchHit(memory=MemoryResponse.from_model(h.memory), match=h.match, score=h.score)
        for h in hits
    ]
    await session.commit()
    return result


@router.delete("/{memory_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_memory(
    memory_id: MemoryIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    if not await MemoryRepository(session).delete_owned(memory_id, current_user.id):
        raise NotFoundError("Memory not found")
    await session.commit()


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
async def delete_all_memories(
    confirm: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    """Forgets everything about the caller. Requires ?confirm=true."""
    if not confirm:
        from app.core.exceptions import ValidationAppError

        raise ValidationAppError("Pass confirm=true to delete all memories")
    deleted = await MemoryRepository(session).delete_all(current_user.id)
    await AuditService(session).record(
        "memory.delete_all", actor_user_id=current_user.id, details={"deleted": deleted}
    )
    await session.commit()
