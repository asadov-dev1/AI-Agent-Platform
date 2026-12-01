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
    chunk_count: int = 0
    embedded_chunks: int = 0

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
            chunk_count=file.chunk_count or 0,
            embedded_chunks=file.embedded_chunks or 0,
        )


class FileTextResponse(BaseModel):
    id: int
    filename: str
    status: str
    text: str
    truncated: bool


class KnowledgeHitResponse(BaseModel):
    file_id: int
    filename: str
    chunk_index: int
    excerpt: str
    match: str  # "semantic", "keyword" or "both"
    score: float


class KnowledgeSearchResponse(BaseModel):
    query: str
    results: list[KnowledgeHitResponse]
