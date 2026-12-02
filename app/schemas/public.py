from typing import Literal

from pydantic import BaseModel, Field


class PublicConfigResponse(BaseModel):
    registration_mode: str
    registration_message: str
    maintenance: bool
    maintenance_message: str
    announcement: dict | None
    features: dict[str, bool]


class ContactRequest(BaseModel):
    kind: Literal["contact", "support", "feedback", "sales", "security"] = "contact"
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^@\s]{1,64}@[^@\s]{1,189}\.[^@\s.]{2,63}$")
    subject: str = Field(min_length=3, max_length=200)
    message: str = Field(min_length=10, max_length=5000)
    # Honeypot: real visitors never see or fill this field.
    website: str | None = Field(default=None, max_length=200)


class DemoChatRequest(BaseModel):
    agent: Literal["general", "research", "writer", "coder", "database"] = "general"
    message: str = Field(min_length=1, max_length=500)
