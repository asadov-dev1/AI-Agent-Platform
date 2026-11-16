"""Memory background jobs.

``memory_ingest``  -- learn from one finished piece of work
                      (payload: ``source_type`` + ``source_id``).
``memory_consolidate`` -- housekeeping for one user.

Both are idempotent: ingestion records which source it learned from and
skips it the next time; consolidation only ever moves the store toward a
cleaner state. A job that fails leaves nothing half-written (one
transaction), and is not retried automatically -- extraction spends model
budget, so a re-run is the user's decision.
"""
from app.clients.llm.fallback_client import FallbackLLMClient
from app.clients.llm.openrouter_client import OpenRouterClient
from app.core.config import get_settings
from app.core.logging import get_logger
from app.memory.extraction import ExtractionError, MemoryExtractor
from app.repositories.research_repository import ResearchRepository
from app.services.memory_intelligence_service import (
    MEMORY_CONSOLIDATE_JOB,
    MEMORY_INGEST_JOB,
    IngestResult,
    MemoryIntelligenceService,
)
from app.workers.jobs import JobHandler, register_job_handler

logger = get_logger(__name__)

INGEST_SOURCES = ("goal_run", "research", "conversation", "file", "code_project")


def build_extractor(settings) -> MemoryExtractor:
    return MemoryExtractor(
        FallbackLLMClient(OpenRouterClient(settings), settings),
        model=settings.model_for_low_complexity,
        max_tokens=settings.memory_extraction_max_tokens,
    )


async def _ingest_run(session, job) -> None:
    settings = get_settings()
    user_id = job.user_id
    source_type, source_id = job.payload.get("source_type"), job.payload.get("source_id")
    if user_id is None or source_type not in INGEST_SOURCES or not isinstance(source_id, int):
        logger.warning("memory_ingest_bad_payload", extra={"job_id": job.id})
        return
    service = MemoryIntelligenceService(session, settings, extractor=build_extractor(settings))
    deterministic = source_type == "code_project"
    # Automatic triggers respect the user's switch; an explicit request
    # from the Memory page (``explicit``) does not need auto-extract.
    if not job.payload.get("explicit") and not await service.should_auto_extract(user_id):
        return
    if job.payload.get("explicit") and not await service._memories.is_enabled(user_id):
        return
    try:
        if source_type == "goal_run":
            research = await ResearchRepository(session).get_by_run(source_id)
            result: IngestResult = (
                await service.ingest_research(user_id, research.id)
                if research is not None and research.owner_id == user_id
                else await service.ingest_goal_run(user_id, source_id)
            )
        elif source_type == "research":
            result = await service.ingest_research(user_id, source_id)
        elif source_type == "conversation":
            result = await service.ingest_conversation(user_id, source_id)
        elif source_type == "file":
            result = await service.ingest_file(user_id, source_id)
        else:
            result = await service.ingest_code_project(user_id, source_id)
    except ExtractionError as exc:
        if deterministic:
            raise
        logger.warning("memory_extraction_failed", extra={"job_id": job.id, "error": str(exc)})
        await session.rollback()
        return
    await session.commit()
    logger.info("memory_ingested", extra={"job_id": job.id, "source_type": source_type, **result.__dict__})


async def _consolidate_run(session, job) -> None:
    settings = get_settings()
    if job.user_id is None:
        return
    service = MemoryIntelligenceService(session, settings)
    await service.consolidate(job.user_id)
    await session.commit()


async def _no_domain_row(session, job, status: str, error: str) -> None:
    logger.warning("memory_job_failed", extra={"job_id": job.id, "status": status, "error": error[:200]})


register_job_handler(
    MEMORY_INGEST_JOB,
    JobHandler(run=_ingest_run, on_failure=_no_domain_row,
               timeout_seconds=lambda: get_settings().memory_job_timeout_seconds),
)
register_job_handler(
    MEMORY_CONSOLIDATE_JOB,
    JobHandler(run=_consolidate_run, on_failure=_no_domain_row,
               timeout_seconds=lambda: get_settings().memory_job_timeout_seconds),
)
