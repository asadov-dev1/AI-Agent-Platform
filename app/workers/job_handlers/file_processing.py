"""Extracts the text of an uploaded file (job type ``file_process``).

Runs in the worker, under the job deadline, so a slow or hostile
document can never tie up an API request. The parse itself is
synchronous CPU work, so it runs in a thread: the job's event loop stays
free to heartbeat and the deadline can still fire.
"""
import asyncio

from app.core.config import get_settings
from app.core.logging import get_logger
from app.domain.files.models import FileStatus
from app.repositories.file_repository import FileRepository
from app.services.file_inspection import extract_text
from app.services.file_service import FILE_PROCESS_JOB
from app.services.file_storage import FileStorageError, get_file_storage
from app.services.notification_service import NotificationService
from app.services.project_knowledge_service import ProjectKnowledgeService
from app.workers.jobs import JobHandler, register_job_handler

logger = get_logger(__name__)


async def _run(session, job) -> None:
    settings = get_settings()
    file_id = job.payload.get("file_id")
    files = FileRepository(session)
    file = await files.get_by_id(file_id) if isinstance(file_id, int) else None
    if file is None:
        return  # deleted before processing started: nothing to do

    claimed = await files.set_status(
        file.id, FileStatus.processing.value, expected=(FileStatus.uploaded.value,)
    )
    await session.commit()
    if not claimed:
        return

    try:
        data = await get_file_storage(settings).read(file.storage_key)
        text = await asyncio.to_thread(
            extract_text, file.content_type, data, settings.max_extracted_text_chars
        )
    except (FileStorageError, ValueError) as exc:
        await fail_file(session, file.id, file.user_id, file.filename, str(exc))
        return

    # Knowledge-base index, committed atomically with the ready status: a
    # file is never ready without its chunks. An indexing error propagates,
    # so the job framework fails the job and _on_failure marks the file
    # failed (with a retry available through the reprocess endpoint).
    chunks, embedded = 0, 0
    if settings.enable_project_knowledge and text:
        chunks, embedded = await ProjectKnowledgeService(session, settings).index_file(file, text)
    changed = await files.set_status(
        file.id,
        FileStatus.ready.value,
        expected=(FileStatus.processing.value,),
        extracted_text=text or "",
        processed=True,
    )
    if not changed:
        # Deleted or reset while we worked: do not leave chunks behind.
        await session.rollback()
        return
    await session.commit()
    logger.info(
        "file_processed",
        extra={"file_id": file.id, "chars": len(text or ""), "chunks": chunks, "embedded": embedded},
    )


async def fail_file(session, file_id: int, user_id: int, filename: str, error: str) -> None:
    changed = await FileRepository(session).set_status(
        file_id,
        FileStatus.failed.value,
        expected=(FileStatus.uploaded.value, FileStatus.processing.value),
        error=error[:500],
        processed=True,
    )
    if changed:
        await NotificationService(session).notify(
            user_id,
            kind="file.failed",
            title="File could not be processed",
            body=f"{filename}: {error[:300]}",
            resource_type="file",
            resource_id=file_id,
        )
    await session.commit()


async def _on_failure(session, job, status: str, error: str) -> None:
    file_id = job.payload.get("file_id")
    file = await FileRepository(session).get_by_id(file_id) if isinstance(file_id, int) else None
    if file is not None:
        await fail_file(session, file.id, file.user_id, file.filename, error)


register_job_handler(
    FILE_PROCESS_JOB,
    JobHandler(
        run=_run,
        on_failure=_on_failure,
        timeout_seconds=lambda: get_settings().file_processing_timeout_seconds,
    ),
)
