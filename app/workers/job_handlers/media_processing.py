"""Analyses an uploaded image / audio / video file (job type ``media_process``).

Runs in the worker under the job deadline. The result is written to
``ProjectFile.extracted_text`` -- the field chat attachments, agent file
tools and memory ingestion already read -- plus structured detail on
``MediaAsset``.
"""
from app.core.config import get_settings
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.domain.files.models import FileStatus
from app.repositories.file_repository import FileRepository
from app.repositories.media_repository import MediaRepository
from app.services.file_service import MEDIA_PROCESS_JOB
from app.services.file_storage import FileStorageError, get_file_storage
from app.services.media_service import build_analyzer
from app.workers.job_handlers.file_processing import fail_file
from app.workers.jobs import JobHandler, register_job_handler

logger = get_logger(__name__)


async def _run(session, job) -> None:
    settings = get_settings()
    file_id = job.payload.get("file_id")
    files = FileRepository(session)
    media = MediaRepository(session)
    file = await files.get_by_id(file_id) if isinstance(file_id, int) else None
    if file is None:
        return
    claimed = await files.set_status(
        file.id, FileStatus.processing.value, expected=(FileStatus.uploaded.value,)
    )
    if claimed:
        await media.update_asset(file.id, status="processing")
    await session.commit()
    if not claimed:
        return

    asset = await media.get_by_file(file.id)
    kind = asset.kind if asset else "audio"
    storage = get_file_storage(settings)
    try:
        prefs = await media.get_preferences(file.user_id)
        if not prefs.allow_external_processing:
            await files.set_status(
                file.id, FileStatus.ready.value, expected=(FileStatus.processing.value,), processed=True
            )
            await media.update_asset(file.id, status="skipped")
            await session.commit()
            return
        data = await storage.read(file.storage_key)
        analysis = await build_analyzer(settings).analyze(kind, data)
    except (FileStorageError, AppError, ValueError) as exc:
        await _fail(session, file, str(exc))
        return

    await media.update_asset(
        file.id, kind=analysis.kind, status="ready", duration_seconds=analysis.duration,
        language=analysis.language, transcript=analysis.transcript, segments=analysis.segments,
        frames=analysis.frames, summary=analysis.summary, error=None,
        processed_at=_now(),
    )
    await files.set_status(
        file.id, FileStatus.ready.value, expected=(FileStatus.processing.value,),
        extracted_text=analysis.text[: settings.max_extracted_text_chars], processed=True,
    )
    await session.commit()
    if prefs.delete_source_after_processing:
        try:
            await storage.delete(file.storage_key)
            await media.update_asset(file.id, source_deleted=True)
            await session.commit()
        except FileStorageError:
            logger.error("media_source_delete_failed", extra={"file_id": file.id})
    logger.info("media_processed", extra={"file_id": file.id, "kind": analysis.kind})


def _now():
    from datetime import UTC, datetime

    return datetime.now(UTC)


async def _fail(session, file, error: str) -> None:
    await MediaRepository(session).update_asset(file.id, status="failed", error=error[:500])
    await fail_file(session, file.id, file.user_id, file.filename, error)


async def _on_failure(session, job, status: str, error: str) -> None:
    file_id = job.payload.get("file_id")
    file = await FileRepository(session).get_by_id(file_id) if isinstance(file_id, int) else None
    if file is not None:
        await _fail(session, file, error)


register_job_handler(
    MEDIA_PROCESS_JOB,
    JobHandler(
        run=_run,
        on_failure=_on_failure,
        timeout_seconds=lambda: get_settings().media_processing_timeout_seconds,
    ),
)
