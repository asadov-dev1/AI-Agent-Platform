from pydantic import BaseModel
from typing import Tuple


class ModelCatalogEntry(BaseModel):
    model_id: str
    display_name: str


class AgentCatalogEntry(BaseModel):
    agent_id: str
    display_name: str
    description: str
    capabilities: Tuple[str, ...]