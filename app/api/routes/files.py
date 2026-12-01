"""Project files: upload, list, metadata, download, extracted text,
delete. Authorization (project role) lives in FileService."""
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Header, Path, Query, Request, Response, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX, BeforeIdQuery
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.core.exceptions import PayloadTooLargeError
from app.database.session import get_db_session
from app.domain.users.models import User
from app.schemas.files import (
    FileResponse,
    FileTextResponse,
    KnowledgeHitResponse,
    KnowledgeSearchResponse,
)
from app.services.file_service import FileService
from app.services.project_knowledge_service import ProjectKnowledgeService, excerpt

project_files_router = APIRouter(prefix="/api/v1/projects", tags=["files"])
router = APIRouter(prefix="/api/v1/files", tags=["files"])
_settings = get_settings()

ProjectIdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]
FileIdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]

_READ_CHUNK = 64 * 1024
_TEXT_PREVIEW_CHARS = 50_000


async def _read_bounded(upload: UploadFile, limit: int) -> bytes:
    """Reads the upload, stopping as soon as it exceeds ``limit`` -- the
    body-size middleware bounds the whole request, this bounds the file
    part itself."""
    chunks: list[bytes] = []
    total = 0
    while chunk := await upload.read(_READ_CHUNK):
        total += len(chunk)
        if total > limit:
            raise PayloadTooLargeError(f"File exceeds the {limit} byte limit")
        chunks.append(chunk)
    return b"".join(chunks)


@project_files_router.post(
    "/{project_id}/files", response_model=FileResponse, status_code=status.HTTP_201_CREATED
)
async def upload_file(
    project_id: ProjectIdPath,
    request: Request,
    file: UploadFile = File(...),
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", pattern=r"^[A-Za-z0-9_-]{16,64}$")
    ] = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(
        rate_limiter("file_upload", _settings.rate_limit_file_upload_per_minute)
    ),
) -> FileResponse:
    data = await _read_bounded(
        file, max(_settings.max_upload_bytes, _settings.media_max_upload_bytes)
    )
    stored = await FileService(session).upload(
        project_id, current_user.id, file.filename, data, request=request,
        upload_key=idempotency_key,
    )
    return FileResponse.from_model(stored)


@project_files_router.get("/{project_id}/files", response_model=list[FileResponse])
async def list_files(
    project_id: ProjectIdPath,
    before_id: BeforeIdQuery = None,
    limit: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[FileResponse]:
    files = await FileService(session).list_files(
        project_id, current_user.id, before_id, limit
    )
    return [FileResponse.from_model(f) for f in files]


@router.get("/{file_id}", response_model=FileResponse)
async def get_file(
    file_id: FileIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> FileResponse:
    return FileResponse.from_model(await FileService(session).get_file(file_id, current_user.id))


@router.get("/{file_id}/text", response_model=FileTextResponse)
async def get_file_text(
    file_id: FileIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> FileTextResponse:
    """The text extracted from the file (a bounded preview)."""
    file = await FileService(session).get_file(file_id, current_user.id)
    text = file.extracted_text or ""
    return FileTextResponse(
        id=file.id,
        filename=file.filename,
        status=file.status,
        text=text[:_TEXT_PREVIEW_CHARS],
        truncated=len(text) > _TEXT_PREVIEW_CHARS,
    )


@router.get("/{file_id}/content")
async def download_file(
    file_id: FileIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    """The stored bytes. Always served as a download
    (``Content-Disposition: attachment``) with ``nosniff`` and a
    restrictive CSP, so an uploaded HTML/SVG-like document can never be
    rendered as a page on the API's origin."""
    file, data = await FileService(session).read_content(file_id, current_user.id)
    ascii_name = file.filename.encode("ascii", "replace").decode().replace('"', "_").replace("\\", "_")
    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": (
                f"attachment; filename=\"{ascii_name}\"; "
                f"filename*=UTF-8''{quote(file.filename, safe='')}"
            ),
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "private, no-store",
        },
    )


@router.delete("/{file_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_file(
    file_id: FileIdPath,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    await FileService(session).delete(file_id, current_user.id, request=request)


@project_files_router.get(
    "/{project_id}/knowledge/search", response_model=KnowledgeSearchResponse
)
async def search_project_knowledge(
    project_id: ProjectIdPath,
    q: str = Query(min_length=2, max_length=500),
    limit: int = Query(default=10, ge=1, le=25),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(
        rate_limiter("knowledge_search", _settings.rate_limit_knowledge_search_per_minute)
    ),
) -> KnowledgeSearchResponse:
    """Hybrid (semantic + keyword) search over this project's documents."""
    hits = await ProjectKnowledgeService(session).search(project_id, current_user.id, q, limit)
    return KnowledgeSearchResponse(
        query=q,
        results=[
            KnowledgeHitResponse(
                file_id=h.file_id, filename=h.filename, chunk_index=h.chunk_index,
                excerpt=excerpt(h.content), match=h.match, score=h.score,
            )
            for h in hits
        ],
    )


@router.post("/{file_id}/reprocess", response_model=FileResponse)
async def reprocess_file(
    file_id: FileIdPath,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> FileResponse:
    """Re-extracts and re-indexes a failed (or ready) document."""
    file = await ProjectKnowledgeService(session).reprocess(file_id, current_user.id, request=request)
    return FileResponse.from_model(file)
