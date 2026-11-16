"""Multimodal: capabilities, voice input (STT), voice output (TTS),
per-file media analysis / visual Q&A, and privacy preferences.
Media upload itself is the existing file upload route."""
from typing import Annotated

from fastapi import APIRouter, Depends, File, Path, Response, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.core.exceptions import PayloadTooLargeError
from app.database.session import get_db_session
from app.domain.users.models import User
from app.schemas.media import (
    AskRequest, AskResponse, CapabilitiesResponse, MediaAssetResponse, PreferencesPayload,
    PreferencesResponse, SpeakRequest, TranscribeResponse,
)
from app.services.media_service import MediaService

router = APIRouter(prefix="/api/v1/media", tags=["media"])
_settings = get_settings()
FileIdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]
_voice_limit = rate_limiter("voice", _settings.rate_limit_voice_per_minute)


@router.get("/capabilities", response_model=CapabilitiesResponse)
async def capabilities(
    _user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)
):
    return MediaService(session).capabilities()


@router.get("/preferences", response_model=PreferencesResponse)
async def get_preferences(
    user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)
):
    return await MediaService(session).get_preferences(user.id)


@router.put("/preferences", response_model=PreferencesResponse)
async def put_preferences(
    payload: PreferencesPayload,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    return await MediaService(session).set_preferences(user.id, **payload.model_dump())


@router.post("/transcribe", response_model=TranscribeResponse)
async def transcribe(
    audio: UploadFile = File(...),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rl: None = Depends(_voice_limit),
):
    limit = _settings.media_max_voice_clip_bytes
    data = await audio.read(limit + 1)
    if len(data) > limit:
        raise PayloadTooLargeError(f"Recording exceeds the {limit} byte limit")
    return await MediaService(session).transcribe_clip(
        user.id, data, (audio.content_type or "").split(";")[0].strip().lower()
    )


@router.post("/speak")
async def speak(
    payload: SpeakRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rl: None = Depends(_voice_limit),
):
    audio = await MediaService(session).speak(user.id, payload.text, payload.voice)
    return Response(
        content=audio, media_type="audio/mpeg",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/files/{file_id}", response_model=MediaAssetResponse)
async def get_media(
    file_id: FileIdPath,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    return await MediaService(session).get_asset(file_id, user.id)


@router.post("/files/{file_id}/ask", response_model=AskResponse)
async def ask(
    file_id: FileIdPath,
    payload: AskRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rl: None = Depends(_voice_limit),
):
    answer = await MediaService(session).ask(
        file_id, user.id, payload.question, payload.timestamp_seconds
    )
    return AskResponse(answer=answer)
