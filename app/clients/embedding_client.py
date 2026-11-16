"""Text embeddings from an OpenAI-compatible ``/embeddings`` endpoint.

Used only by long-term memory. Embedding is an enhancement, never a
requirement: ``embed`` returns None when the provider is unreachable,
answers with an error, or returns a vector of the wrong width, and the
memory layer then stores/finds the text by full-text search instead.
Nothing here raises to the caller for a provider problem.
"""
import asyncio
import math

import httpx

from app.core.config import Settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_MAX_INPUT_CHARS = 8000


class EmbeddingClient:
    def __init__(self, settings: Settings, timeout_seconds: float | None = None):
        self._url = settings.embedding_base_url
        self._model = settings.embedding_model
        self._api_key = settings.resolved_embedding_api_key
        self._dimensions = settings.embedding_dimensions
        self._timeout = timeout_seconds or settings.embedding_timeout_seconds

    @property
    def model(self) -> str:
        return self._model

    async def embed(self, text: str) -> list[float] | None:
        try:
            async with asyncio.timeout(self._timeout):
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    response = await client.post(
                        self._url,
                        headers={"Authorization": f"Bearer {self._api_key}"},
                        json={"model": self._model, "input": text[:_MAX_INPUT_CHARS]},
                    )
        except (TimeoutError, httpx.HTTPError):
            logger.warning("embedding_request_failed")
            return None
        if response.status_code >= 400:
            logger.warning("embedding_error_status", extra={"status": response.status_code})
            return None
        try:
            vector = response.json()["data"][0]["embedding"]
        except (ValueError, KeyError, IndexError, TypeError):
            logger.warning("embedding_malformed_response")
            return None
        if (
            not isinstance(vector, list)
            or len(vector) != self._dimensions
            or not all(
                isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
                for x in vector
            )
        ):
            logger.warning(
                "embedding_unexpected_shape",
                extra={"expected_dimensions": self._dimensions},
            )
            return None
        return [float(x) for x in vector]
