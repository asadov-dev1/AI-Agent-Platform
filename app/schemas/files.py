from datetime import datetime

from pydantic import BaseModel


class FileResponse(BaseModel):
    id: int
    project_id: int
    user_id: int
    filename: str
    content_type: str
    size_bytes: int
    sha256: str
    status: str
    error: str | None
    has_text: bool
    created_at: datetime
    processed_at: datetime | None

    @classmethod
    def from_model(cls, file) -> "FileResponse":
        return cls(
            id=file.id,
            project_id=file.project_id,
            user_id=file.user_id,
            filename=file.filename,
            content_type=file.content_type,
            size_bytes=file.size_bytes,
            sha256=file.sha256,
            status=file.status,
            error=file.error,
            has_text=bool(file.extracted_text),
            created_at=file.created_at,
            processed_at=file.processed_at,
        )


class FileTextResponse(BaseModel):
    id: int
    filename: str
    status: str
    text: str
    truncated: bool
