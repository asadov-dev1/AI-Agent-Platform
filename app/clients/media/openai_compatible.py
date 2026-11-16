"""Speech and vision over OpenAI-compatible HTTP APIs.

Works with any provider exposing ``/audio/transcriptions`` (with
``verbose_json``), ``/audio/speech`` and chat completions with
``image_url`` parts (OpenAI, Groq, OpenRouter, self-hosted gateways).
Provider error bodies are never surfaced to API clients.
"""
import asyncio
import base64

import httpx

from app.clients.llm.exceptions import ProviderRateLimitError
from app.clients.llm.openrouter_client import OpenRouterClient
from app.clients.media.base import ImageInput, Transcript, TranscriptSegment
from app.core.config import Settings
from app.core.exceptions import ProviderError, ProviderTimeoutError
from app.core.logging import get_logger

logger = get_logger(__name__)


async def _post(settings: Settings, url: str, api_key: str, **kwargs) -> httpx.Response:
    timeout = settings.media_provider_timeout_seconds
    try:
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(
                    url, headers={"Authorization": f"Bearer {api_key}"}, **kwargs
                )
    except TimeoutError as exc:
        raise ProviderTimeoutError("Media provider request exceeded its deadline") from exc
    except httpx.HTTPError as exc:
        logger.warning("media_provider_network_error", exc_info=True)
        raise ProviderError("Media provider network error") from exc
    if response.status_code == 429:
        raise ProviderRateLimitError("Media provider rate limit exceeded")
    if response.status_code >= 400:
        logger.warning("media_provider_error_status", extra={"status": response.status_code})
        raise ProviderError(f"Media provider returned status {response.status_code}")
    return response


class OpenAICompatibleSTT:
    def __init__(self, settings: Settings):
        self._s = settings

    async def transcribe(
        self, audio: bytes, filename: str, content_type: str, language: str | None = None
    ) -> Transcript:
        data = {"model": self._s.stt_model, "response_format": "verbose_json"}
        if language:
            data["language"] = language
        response = await _post(
            self._s, self._s.stt_base_url, self._s.stt_api_key,
            data=data, files={"file": (filename, audio, content_type)},
        )
        try:
            body = response.json()
            text = body["text"]
        except (ValueError, KeyError, TypeError) as exc:
            raise ProviderError("Speech provider returned a malformed response") from exc
        if not isinstance(text, str):
            raise ProviderError("Speech provider returned a malformed response")
        segments: list[TranscriptSegment] = []
        for raw in body.get("segments") or []:
            try:
                segments.append(
                    TranscriptSegment(float(raw["start"]), float(raw["end"]), str(raw["text"]).strip())
                )
            except (KeyError, TypeError, ValueError):
                continue
        duration = body.get("duration")
        return Transcript(
            text=text.strip(),
            language=body.get("language") if isinstance(body.get("language"), str) else None,
            duration=float(duration) if isinstance(duration, (int, float)) else None,
            segments=segments,
        )


class OpenAICompatibleTTS:
    def __init__(self, settings: Settings):
        self._s = settings

    async def synthesize(self, text: str, voice: str | None = None) -> bytes:
        response = await _post(
            self._s, self._s.tts_base_url, self._s.tts_api_key,
            json={
                "model": self._s.tts_model,
                "input": text,
                "voice": voice or self._s.tts_voice,
                "response_format": "mp3",
            },
        )
        if not response.content:
            raise ProviderError("Speech provider returned no audio")
        return response.content


class ChatCompletionsVision:
    """Vision through the platform's own LLM client (OpenRouterClient is an
    OpenAI-compatible chat-completions client, so timeouts, deadlines and
    error mapping are not re-implemented)."""

    def __init__(self, settings: Settings):
        overrides = {}
        if settings.vision_base_url:
            overrides["openrouter_base_url"] = settings.vision_base_url
        if settings.vision_api_key:
            overrides["openrouter_api_key"] = settings.vision_api_key
        self._model = settings.vision_model
        self._client = OpenRouterClient(
            settings.model_copy(update=overrides) if overrides else settings,
            total_timeout_seconds=settings.media_provider_timeout_seconds,
        )

    async def describe(self, images: list[ImageInput], prompt: str) -> str:
        content: list[dict] = [{"type": "text", "text": prompt}]
        for image in images:
            encoded = base64.b64encode(image.data).decode("ascii")
            content.append(
                {"type": "image_url",
                 "image_url": {"url": f"data:{image.content_type};base64,{encoded}"}}
            )
        text, _usage = await self._client.complete(
            [{"role": "user", "content": content}],  # type: ignore[list-item]
            model=self._model,
            max_tokens=1500,
        )
        return text.strip()
