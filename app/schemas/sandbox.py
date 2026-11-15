import re
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field, field_validator

from app.core.sandbox_runtime import SANDBOX_MAX_TIMEOUT_SECONDS

_MAX_FILES = 100
_MAX_PATH_LENGTH = 255
_MAX_ENV_VARS = 50
_MAX_ENV_VALUE_LENGTH = 4096
_ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class SandboxCreateRequest(BaseModel):
    runtime: str = Field(..., pattern="^(python|node)$")
    command: str = Field(..., min_length=1, max_length=10000)
    files: dict[str, str] = Field(default_factory=dict)
    environment: dict[str, str] = Field(default_factory=dict)
    conversation_id: Optional[int] = Field(default=None, ge=1)
    cpu_limit: Optional[float] = Field(default=None, ge=0.1, le=4.0)
    memory_limit_mb: Optional[int] = Field(default=None, ge=64, le=4096)
    timeout_seconds: int = Field(default=30, ge=1, le=SANDBOX_MAX_TIMEOUT_SECONDS)
    max_output_bytes: int = Field(default=1024 * 1024, ge=1024, le=10 * 1024 * 1024)

    @field_validator("files")
    @classmethod
    def _validate_files(cls, files: dict[str, str]) -> dict[str, str]:
        if len(files) > _MAX_FILES:
            raise ValueError(f"at most {_MAX_FILES} files may be submitted")
        for path in files:
            if not path or len(path) > _MAX_PATH_LENGTH:
                raise ValueError("file paths must be 1-255 characters")
            if "\x00" in path or path.startswith("/"):
                raise ValueError(f"invalid file path: {path!r}")
            # Reject empty, current and parent segments. This is stricter
            # than the worker's own check so the API returns 422 instead
            # of silently skipping a submitted file.
            if any(part in ("", ".", "..") for part in path.split("/")):
                raise ValueError(f"invalid file path: {path!r}")
        return files

    @field_validator("environment")
    @classmethod
    def _validate_environment(cls, environment: dict[str, str]) -> dict[str, str]:
        if len(environment) > _MAX_ENV_VARS:
            raise ValueError(f"at most {_MAX_ENV_VARS} environment variables may be set")
        for key, value in environment.items():
            if not _ENV_KEY.fullmatch(key):
                raise ValueError(f"invalid environment variable name: {key!r}")
            if len(value) > _MAX_ENV_VALUE_LENGTH:
                raise ValueError(
                    f"environment variable {key!r} exceeds "
                    f"{_MAX_ENV_VALUE_LENGTH} characters"
                )
        return environment


class SandboxResponse(BaseModel):
    id: int
    project_id: int
    user_id: int
    conversation_id: Optional[int]
    status: str
    runtime: str
    command: str
    files: dict
    environment: dict
    stdout: Optional[str]
    stderr: Optional[str]
    exit_code: Optional[int]
    started_at: Optional[datetime]
    completed_at: Optional[datetime]
    created_at: datetime
    updated_at: datetime
    cpu_limit: Optional[float]
    memory_limit_mb: Optional[int]
    timeout_seconds: int
    max_output_bytes: int

    model_config = {"from_attributes": True}


class SandboxEventResponse(BaseModel):
    sandbox_id: int
    sequence: int
    event_type: str
    payload: dict
    created_at: datetime

    model_config = {"from_attributes": True}


class SandboxTerminateRequest(BaseModel):
    pass