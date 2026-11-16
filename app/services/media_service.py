"""Voice and media features exposed to the API.

Authorization for files is FileService's (project membership); voice
endpoints are user-scoped. Privacy: when the user has turned off external
processing, nothing is sent to a provider and the call is refused.
"""
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.llm.fallback_client import FallbackLLMClient
from app.clients.llm.openrouter_client import OpenRouterClient
from app.clients.media.factory import build_stt, build_tts, build_vision
from app.core.config import Settings, get_settings
from app.core.exceptions import AuthorizationError, NotFoundError, QuotaExceededError, ValidationAppError
from app.domain.media.models import MediaAsset
from app.media.analysis import MediaAnalyzer, format_time
from app.repositories.media_repository import MediaRepository
from app.services.file_inspection import media_kind
from app.services.file_service import FileService

_VOICE_TYPES = ("audio/", "video/webm", "video/mp4", "audio/mp4")


def build_analyzer(settings: Settings) -> MediaAnalyzer:
    """Providers that are not configured are simply absent."""
    return MediaAnalyzer(
        settings,
        build_stt(settings) if settings.stt_enabled else None,
        build_vision(settings) if settings.vision_enabled else None,
        FallbackLLMClient(OpenRouterClient(settings), settings),
    )


class MediaService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._s = settings or get_settings()
        self._repo = MediaRepository(session)

    def capabilities(self) -> dict:
        s = self._s
        return {
            "speech_to_text": s.stt_enabled, "text_to_speech": s.tts_enabled,
            "vision": s.vision_enabled, "max_image_bytes": s.max_upload_bytes,
            "max_media_bytes": s.media_max_upload_bytes,
            "max_voice_clip_bytes": s.media_max_voice_clip_bytes,
            "max_voice_clip_seconds": s.media_max_voice_clip_seconds,
            "max_audio_seconds": s.media_max_audio_seconds,
            "max_video_seconds": s.media_max_video_seconds,
            "max_tts_chars": s.media_max_tts_chars, "daily_file_limit": s.media_daily_file_limit,
        }

    async def _require_external_allowed(self, user_id: int):
        prefs = await self._repo.get_preferences(user_id)
        if not prefs.allow_external_processing:
            raise AuthorizationError(
                "External media processing is turned off in your privacy settings"
            )
        return prefs

    async def get_preferences(self, user_id: int):
        return await self._repo.get_preferences(user_id)

    async def set_preferences(self, user_id: int, **values):
        saved = await self._repo.save_preferences(user_id, **values)
        await self._session.commit()
        return saved

    async def enforce_daily_limit(self, user_id: int) -> None:
        since = datetime.now(UTC) - timedelta(hours=24)
        if await self._repo.count_since(user_id, since) >= self._s.media_daily_file_limit:
            raise QuotaExceededError(
                f"Daily media limit of {self._s.media_daily_file_limit} files reached"
            )

    async def transcribe_clip(self, user_id: int, data: bytes, content_type: str) -> dict:
        """Voice input: a short recorded clip -> text (not stored)."""
        if not self._s.stt_enabled:
            raise ValidationAppError("Speech-to-text is not configured on this server")
        if not data:
            raise ValidationAppError("The recording is empty")
        if len(data) > self._s.media_max_voice_clip_bytes:
            raise ValidationAppError("The recording is too large")
        if not content_type.startswith(_VOICE_TYPES):
            raise ValidationAppError("Unsupported recording format")
        await self._require_external_allowed(user_id)
        transcript, duration = await build_analyzer(self._s).transcribe(
            data, self._s.media_max_voice_clip_seconds
        )
        return {"text": transcript.text, "language": transcript.language, "duration_seconds": duration}

    async def speak(self, user_id: int, text: str, voice: str | None) -> bytes:
        text = text.strip()
        if not text:
            raise ValidationAppError("There is nothing to read aloud")
        prefs = await self._require_external_allowed(user_id)
        # Long replies are read in full up to the cap, never silently cut mid-word.
        clipped = text[: self._s.media_max_tts_chars]
        if len(text) > len(clipped):
            clipped = clipped.rsplit(" ", 1)[0] or clipped
        return await build_tts(self._s).synthesize(clipped, voice or prefs.tts_voice)

    async def get_asset(self, file_id: int, user_id: int) -> MediaAsset:
        await FileService(self._session).get_file(file_id, user_id)  # authorization
        asset = await self._repo.get_by_file(file_id)
        if asset is None:
            raise NotFoundError("No media analysis exists for this file")
        return asset

    async def ask(self, file_id: int, user_id: int, question: str, timestamp: float | None) -> str:
        await self._require_external_allowed(user_id)
        file = await FileService(self._session).get_file(file_id, user_id)
        asset = await self._repo.get_by_file(file_id)
        kind = media_kind(file.content_type)
        if asset is None or kind is None:
            raise ValidationAppError("This file is not a media file")
        analyzer = build_analyzer(self._s)
        if kind == "audio" or (asset.kind == "audio" and asset.status == "ready"):
            if not file.extracted_text:
                raise ValidationAppError("The audio has not been analysed yet")
            return await analyzer.ask_text(file.extracted_text, question)
        if asset.source_deleted:
            # Only the derived description remains.
            if not file.extracted_text:
                raise ValidationAppError("The original media was deleted and no analysis exists")
            return await analyzer.ask_text(file.extracted_text, question)
        _, data = await FileService(self._session).read_content(file_id, user_id)
        if asset.kind == "video" or kind == "video":
            if timestamp is None:
                if not file.extracted_text:
                    raise ValidationAppError("Give a timestamp_seconds, or wait for analysis")
                return await analyzer.ask_text(file.extracted_text, question)
            answer = await analyzer.ask_frame(data, timestamp, question)
            return f"[{format_time(timestamp)}] {answer}"
        return await analyzer.ask_image(data, question)
