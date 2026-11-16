"""Provider-neutral contracts for speech and vision.

Services depend on these Protocols, never on a vendor. A new provider is
one new class implementing a Protocol plus a line in ``factory.py``.
"""
from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class TranscriptSegment:
    start: float
    end: float
    text: str


@dataclass
class Transcript:
    text: str
    language: str | None = None
    duration: float | None = None
    segments: list[TranscriptSegment] = field(default_factory=list)


@dataclass(frozen=True)
class ImageInput:
    data: bytes
    content_type: str  # image/png | image/jpeg | image/webp | image/gif


class SpeechToText(Protocol):
    async def transcribe(
        self, audio: bytes, filename: str, content_type: str, language: str | None = None
    ) -> Transcript: ...


class TextToSpeech(Protocol):
    async def synthesize(self, text: str, voice: str | None = None) -> bytes:
        """MP3 bytes."""


class VisionModel(Protocol):
    async def describe(self, images: list[ImageInput], prompt: str) -> str: ...
