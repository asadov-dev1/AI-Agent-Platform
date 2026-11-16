from app.clients.media.base import SpeechToText, TextToSpeech, VisionModel
from app.clients.media.openai_compatible import (
    ChatCompletionsVision, OpenAICompatibleSTT, OpenAICompatibleTTS,
)
from app.core.config import Settings
from app.core.exceptions import ValidationAppError


def build_stt(settings: Settings) -> SpeechToText:
    if not settings.stt_enabled:
        raise ValidationAppError("Speech-to-text is not configured on this server")
    return OpenAICompatibleSTT(settings)


def build_tts(settings: Settings) -> TextToSpeech:
    if not settings.tts_enabled:
        raise ValidationAppError("Text-to-speech is not configured on this server")
    return OpenAICompatibleTTS(settings)


def build_vision(settings: Settings) -> VisionModel:
    if not settings.vision_enabled:
        raise ValidationAppError("Image understanding is not configured on this server")
    return ChatCompletionsVision(settings)
