from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field


class CapabilitiesResponse(BaseModel):
    speech_to_text: bool
    text_to_speech: bool
    vision: bool
    max_image_bytes: int
    max_media_bytes: int
    max_voice_clip_bytes: int
    max_voice_clip_seconds: int
    max_audio_seconds: int
    max_video_seconds: int
    max_tts_chars: int
    daily_file_limit: int


class PreferencesPayload(BaseModel):
    allow_external_processing: bool
    delete_source_after_processing: bool
    tts_voice: Annotated[str | None, Field(default=None, pattern=r"^[a-zA-Z0-9_\-]{1,40}$")] = None


class PreferencesResponse(PreferencesPayload):
    model_config = {"from_attributes": True}


class TranscribeResponse(BaseModel):
    text: str
    language: str | None = None
    duration_seconds: float


class SpeakRequest(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)
    voice: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_\-]{1,40}$")


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    timestamp_seconds: float | None = Field(default=None, ge=0, le=86_400)


class AskResponse(BaseModel):
    answer: str


class MediaAssetResponse(BaseModel):
    file_id: int
    kind: str
    status: str
    duration_seconds: float | None
    language: str | None
    transcript: str | None
    segments: list[dict]
    frames: list[dict]
    summary: str | None
    source_deleted: bool
    error: str | None
    processed_at: datetime | None

    model_config = {"from_attributes": True}
