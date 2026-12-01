from pydantic import BaseModel, ConfigDict, Field

from app.schemas.catalog import ModelCatalogEntry


class ProviderStatus(BaseModel):
    provider_id: str
    display_name: str
    configured: bool
    circuit_state: str
    consecutive_failures: int
    available: bool
    model_count: int


class ProviderModelStatus(ModelCatalogEntry):
    circuit_state: str
    available: bool
    calls: int
    failure_rate: float
    latency_ms: int | None = None
    last_error: str | None = None


class ModelPreferences(BaseModel):
    default_model: str | None
    fallback_models: list[str] | None
    effective_default_model: str | None
    effective_fallback_models: list[str] | None
    withdrawn_models: list[str]


class ProviderOverview(BaseModel):
    providers: list[ProviderStatus]
    models: list[ProviderModelStatus]
    platform_default_model: str
    platform_fallbacks: list[str]
    preferences: ModelPreferences


class ModelPreferencesUpdate(BaseModel):
    """Only model ids: no URL, key or other provider setting is accepted."""

    model_config = ConfigDict(extra="forbid")

    default_model: str | None = Field(default=None, min_length=1, max_length=128)
    # None = platform fallback chain; [] = no fallback.
    fallback_models: list[str] | None = Field(default=None, max_length=5)
