from pydantic import BaseModel


class ModelCatalogEntry(BaseModel):
    model_id: str
    display_name: str
    provider: str = "openrouter"
    tiers: list[str] = []
    is_default: bool = False
    input_per_token_usd: str | None = None
    output_per_token_usd: str | None = None
    fallbacks: list[str] = []


class AgentCatalogEntry(BaseModel):
    agent_id: str
    display_name: str
    description: str
    capabilities: tuple[str, ...]
    # "builtin" | "custom" (your own) | "installed" (from the marketplace)
    source: str = "builtin"


class ToolCatalogEntry(BaseModel):
    tool_id: str
    description: str
    risk_level: str
    requires_approval: bool
