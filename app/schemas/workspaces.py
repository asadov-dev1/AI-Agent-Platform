from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, Field, model_validator, ValidationInfo


class WorkspaceCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = Field(default=None, max_length=1000)


class WorkspaceUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=255)
    description: Optional[str] = Field(default=None, max_length=1000)


class WorkspaceMemberAddRequest(BaseModel):
    user_id: int
    role: str = Field(default="member", pattern="^(owner|admin|member)$")


class WorkspaceResponse(BaseModel):
    id: int
    name: str
    description: Optional[str]
    instructions: Optional[str] = None
    default_agent_id: Optional[str] = None
    default_model: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    owner_id: int
    member_role: Optional[str] = None

    model_config = {"from_attributes": True}

    @model_validator(mode="after")
    def set_member_role(self, info: ValidationInfo) -> "WorkspaceResponse":
        if info.context and "member_role" in info.context:
            self.member_role = info.context["member_role"]
        return self


class WorkspaceMemberResponse(BaseModel):
    user_id: int
    username: str
    role: str
    created_at: datetime

    model_config = {"from_attributes": True}


class ProjectCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = Field(default=None, max_length=1000)


class ProjectUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=255)
    description: Optional[str] = Field(default=None, max_length=1000)
    # Project context and agent configuration. Omitted = unchanged;
    # explicit null or "" = cleared.
    instructions: Optional[str] = Field(default=None, max_length=8000)
    default_agent_id: Optional[str] = Field(default=None, max_length=64)
    default_model: Optional[str] = Field(default=None, max_length=128)


class ProjectMemberAddRequest(BaseModel):
    user_id: int
    role: str = Field(default="member", pattern="^(owner|admin|member|viewer)$")


class ProjectResponse(BaseModel):
    id: int
    workspace_id: int
    name: str
    description: Optional[str]
    instructions: Optional[str] = None
    default_agent_id: Optional[str] = None
    default_model: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    owner_id: int
    member_role: Optional[str] = None

    model_config = {"from_attributes": True}

    @model_validator(mode="after")
    def set_member_role(self, info: ValidationInfo) -> "ProjectResponse":
        if info.context and "member_role" in info.context:
            self.member_role = info.context["member_role"]
        return self


class ProjectMemberResponse(BaseModel):
    user_id: int
    username: str
    role: str
    created_at: datetime

    model_config = {"from_attributes": True}