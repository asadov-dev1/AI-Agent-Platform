"""Memory intelligence: learning from finished work, consolidating what
is stored, resolving contradictions, and exporting everything.

* ``ingest_*`` turns completed work (goal runs, research sessions,
  conversations, files, repositories) into memories, entities and
  relations, each with provenance. Uncertain claims stay uncertain.
* ``consolidate`` keeps the store healthy: archives expired memories,
  merges near-duplicates (history kept), flags contradictions, and
  embeds memories saved while the embedding provider was down.
* ``resolve_conflict`` applies the user's decision; the losing memory
  is *superseded*, never deleted, so history and provenance survive.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.embedding_client import EmbeddingClient
from app.core.config import Settings, get_settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.core.logging import get_logger
from app.domain.code.models import CodeProject
from app.domain.conversations.models import Conversation
from app.domain.files.models import ProjectFile
from app.domain.memory.models import Memory, MemoryConflict
from app.domain.research.models import ResearchSession
from app.domain.workflows.models import WorkflowRun
from app.memory.conflicts import is_near_duplicate
from app.memory.extraction import Extraction, MemoryExtractor
from app.memory.types import SourceRef
from app.repositories.knowledge_repository import KnowledgeRepository, normalize_name
from app.repositories.memory_meta_repository import MemoryMetaRepository
from app.repositories.memory_repository import MemoryRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.research_repository import ResearchRepository
from app.services.knowledge_graph_service import KnowledgeGraphService
from app.services.memory_conflict_service import MemoryConflictDetector
from app.services.memory_service import MemoryService

logger = get_logger(__name__)

_CONVERSATION_MESSAGES = 30
_REEMBED_PER_RUN = 25
EXPORT_FORMAT = "ai-agent-platform.memory-export.v1"
MEMORY_INGEST_JOB = "memory_ingest"
MEMORY_CONSOLIDATE_JOB = "memory_consolidate"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class IngestResult:
    memories_created: int = 0
    memories_merged: int = 0
    entities_created: int = 0
    relations_created: int = 0
    skipped: str | None = None


@dataclass
class ConsolidationReport:
    expired_archived: int = 0
    retention_archived: int = 0
    duplicates_merged: int = 0
    conflicts_flagged: int = 0
    re_embedded: int = 0
    stale_candidates: int = 0
    scanned: int = 0
    notes: list[str] = field(default_factory=list)


class MemoryIntelligenceService:
    def __init__(
        self,
        session: AsyncSession,
        settings: Settings | None = None,
        extractor: MemoryExtractor | None = None,
        embedding_client: EmbeddingClient | None = None,
    ):
        self._session = session
        self._settings = settings or get_settings()
        self._extractor = extractor
        self._embedder = embedding_client or EmbeddingClient(self._settings)
        self._memories = MemoryService(session, self._settings, self._embedder)
        self._repo = MemoryRepository(session)
        self._meta = MemoryMetaRepository(session)
        self._graph_repo = KnowledgeRepository(session)
        self._graph = KnowledgeGraphService(session, self._settings)

    # ------------------------------------------------------------------
    # Ingestion
    # ------------------------------------------------------------------
    async def should_auto_extract(self, user_id: int) -> bool:
        if not await self._memories.is_enabled(user_id):
            return False
        row = await self._meta.get_settings(user_id)
        return row is None or row.auto_extract

    async def assert_source_owned(self, user_id: int, source_type: str, source_id: int) -> None:
        """Raises NotFoundError unless the user owns the source."""
        models = {
            "goal_run": (WorkflowRun, "user_id"),
            "research": (ResearchSession, "owner_id"),
            "conversation": (Conversation, "user_id"),
            "file": (ProjectFile, "user_id"),
            "code_project": (CodeProject, "owner_id"),
        }
        if source_type not in models:
            raise ValidationAppError("Unknown source type")
        model, owner_field = models[source_type]
        row = await self._session.get(model, source_id)
        if row is None or getattr(row, owner_field) != user_id:
            raise NotFoundError("Source not found")

    async def ingest_extraction(
        self,
        user_id: int,
        extraction: Extraction,
        *,
        provenance: SourceRef,
        project_id: int | None,
        tier: str = "long_term",
    ) -> IngestResult:
        """Stores an already-validated extraction."""
        result = IngestResult()
        entity_ids: dict[str, int] = {}
        for item in extraction.entities:
            entity, created = await self._graph.upsert_entity(
                user_id, item.name, type=item.type, description=item.description,
                project_id=project_id, certainty="inferred", provenance=provenance,
                check_project=False,
            )
            entity_ids[item.name] = entity.id
            result.entities_created += int(created)
        for item in extraction.memories:
            memory, created = await self._memories.save(
                user_id, item.content, kind=item.kind, source="agent", project_id=project_id,
                tier=tier, certainty=item.certainty, confidence=item.confidence,
                provenance=provenance,
                entity_ids=[entity_ids[n] for n in item.entities if n in entity_ids],
            )
            result.memories_created += int(created)
            result.memories_merged += int(not created)
        for rel in extraction.relations:
            source_id, target_id = entity_ids.get(rel.source), entity_ids.get(rel.target)
            if source_id is None or target_id is None:
                continue
            try:
                _, created = await self._graph.add_relation(
                    user_id, source_id, target_id, rel.type, certainty="inferred",
                    provenance=provenance,
                )
            except (ValidationAppError, ConflictError):
                continue  # e.g. cross-project pair or limit: skip that edge only
            result.relations_created += int(created)
        return result

    async def _extract(self, text: str) -> Extraction:
        if self._extractor is None:
            raise ValidationAppError("No extraction model is configured")
        extraction, _usage = await self._extractor.extract(
            text, max_items=self._settings.memory_extraction_max_items,
            input_chars=self._settings.memory_extraction_input_chars,
        )
        return extraction

    async def ingest_goal_run(self, user_id: int, run_id: int) -> IngestResult:
        run = await self._session.get(WorkflowRun, run_id)
        if run is None or run.user_id != user_id:
            raise NotFoundError("Run not found")
        if run.status != "completed" or not run.output:
            return IngestResult(skipped="the run has no completed output")
        if await self._meta.source_exists(user_id, "goal_run", run.id):
            return IngestResult(skipped="already learned from this run")
        text = f"Goal: {(run.goal or run.input)[:1500]}\n\nResult:\n{run.output}"
        provenance = SourceRef("goal_run", run.id, f"Goal run #{run.id}", (run.goal or run.input)[:300])
        extraction = await self._extract(text)
        return await self.ingest_extraction(
            user_id, extraction, provenance=provenance, project_id=run.project_id, tier="long_term"
        )

    async def ingest_conversation(self, user_id: int, conversation_id: int) -> IngestResult:
        conversation = await self._session.get(Conversation, conversation_id)
        if conversation is None or conversation.user_id != user_id:
            raise NotFoundError("Conversation not found")
        messages = await MessageRepository(self._session).list_recent_completed(
            conversation_id, _CONVERSATION_MESSAGES
        )
        text = "\n\n".join(f"{m.role}: {m.content}" for m in messages if m.content.strip())
        if not text:
            return IngestResult(skipped="the conversation has no completed messages")
        provenance = SourceRef(
            "conversation", conversation.id, f"Conversation: {conversation.title or conversation.id}"[:500]
        )
        # Re-ingesting a conversation is allowed (it grows); duplicates merge.
        extraction = await self._extract(text)
        return await self.ingest_extraction(
            user_id, extraction, provenance=provenance, project_id=conversation.project_id,
            tier="episodic",
        )

    async def ingest_file(self, user_id: int, file_id: int) -> IngestResult:
        file = await self._session.get(ProjectFile, file_id)
        if file is None or file.user_id != user_id:
            raise NotFoundError("File not found")
        if file.status != "ready" or not file.extracted_text:
            return IngestResult(skipped="the file has no extracted text yet")
        if await self._meta.source_exists(user_id, "file", file.id):
            return IngestResult(skipped="already learned from this file")
        provenance = SourceRef("file", file.id, file.filename[:500])
        extraction = await self._extract(f"Document: {file.filename}\n\n{file.extracted_text}")
        result = await self.ingest_extraction(
            user_id, extraction, provenance=provenance, project_id=file.project_id, tier="semantic"
        )
        entity, created = await self._graph.upsert_entity(
            user_id, file.filename, type="document", project_id=file.project_id,
            certainty="stated", provenance=provenance, check_project=False,
        )
        result.entities_created += int(created)
        return result

    async def ingest_research(self, user_id: int, research_id: int) -> IngestResult:
        """Claims the research verified become memories; the rest of the
        report feeds the graph. Source URLs and quotes are the provenance."""
        research = await ResearchRepository(self._session).get_owned(research_id, user_id)
        if research is None:
            raise NotFoundError("Research session not found")
        if research.report_status != "ready":
            return IngestResult(skipped="the research report is not ready")
        if await self._meta.source_exists(user_id, "research", research.id):
            return IngestResult(skipped="already learned from this research")
        repo = ResearchRepository(self._session)
        sources = {s.id: s for s in await repo.list_sources(research.id, user_id)}
        claims = await repo.list_claims(research.id, user_id)
        result = IngestResult()
        entity_ids: dict[str, int] = {}
        base = SourceRef("research", research.id, f"Research: {research.title}"[:500])

        extraction = None
        if self._extractor is not None and research.report_markdown:
            try:
                extraction = await self._extract(research.report_markdown)
            except Exception:
                logger.warning("research_graph_extraction_failed", exc_info=True,
                               extra={"research_id": research.id})
        if extraction is not None:
            graph_only = Extraction(entities=extraction.entities, relations=extraction.relations)
            graph_result = await self.ingest_extraction(
                user_id, graph_only, provenance=base, project_id=research.project_id
            )
            result.entities_created += graph_result.entities_created
            result.relations_created += graph_result.relations_created
            for entity in extraction.entities:
                found = await self._graph_repo.find_entity_by_name(
                    user_id, research.project_id, normalize_name(entity.name)
                )
                if found is not None:
                    entity_ids[entity.name] = found.id

        for claim in claims:
            if claim.status not in ("verified", "single_source"):
                continue  # contradicted / outdated / unsupported claims are not remembered
            supporting = (claim.supporting or [])[:1]
            source = sources.get(supporting[0]["source_id"]) if supporting else None
            provenance = SourceRef(
                "research", research.id,
                (source.url if source else base.source_ref), (supporting[0].get("quote") if supporting else None),
            )
            mentioned = [i for n, i in entity_ids.items() if n.lower() in claim.claim_text.lower()]
            verified = claim.status == "verified"
            memory, created = await self._memories.save(
                user_id, claim.claim_text, kind="fact" if verified else "note", source="agent",
                project_id=research.project_id, tier="semantic",
                certainty="stated" if verified else "inferred",
                confidence=0.9 if verified else 0.6, provenance=provenance, entity_ids=mentioned,
            )
            result.memories_created += int(created)
            result.memories_merged += int(not created)
        # Make the research itself a document entity the claims hang off.
        doc, created = await self._graph.upsert_entity(
            user_id, research.title, type="document", project_id=research.project_id,
            certainty="stated", provenance=base, check_project=False,
        )
        result.entities_created += int(created)
        return result

    async def ingest_code_project(self, user_id: int, code_project_id: int) -> IngestResult:
        """Deterministic: the repository becomes an entity attached to its
        project, linked to the architecture summary already in memory."""
        code = await self._session.get(CodeProject, code_project_id)
        if code is None or code.owner_id != user_id:
            raise NotFoundError("Repository not found")
        provenance = SourceRef("code_project", code.id, f"{code.host}/{code.repo_path}"[:500])
        result = IngestResult()
        repo_entity, created = await self._graph.upsert_entity(
            user_id, f"{code.host}/{code.repo_path}", type="repository",
            description=f"Git repository {code.name} (default branch {code.default_branch})",
            project_id=code.project_id, certainty="stated", provenance=provenance, check_project=False,
        )
        result.entities_created += int(created)
        from app.domain.workspaces.models import Project

        project = await self._session.get(Project, code.project_id)
        if project is not None:
            project_entity, created = await self._graph.upsert_entity(
                user_id, project.name, type="project", description=(project.description or "")[:500],
                project_id=code.project_id, certainty="stated",
                provenance=SourceRef("manual", None, f"Project #{project.id}"), check_project=False,
            )
            result.entities_created += int(created)
            _, created = await self._graph.add_relation(
                user_id, project_entity.id, repo_entity.id, "has_repository", certainty="stated",
                provenance=provenance,
            )
            result.relations_created += int(created)
        architecture = await self._find_architecture_memory(user_id, code)
        if architecture is not None:
            await self._graph_repo.link_memory(architecture.id, repo_entity.id)
        return result

    async def _find_architecture_memory(self, user_id: int, code: CodeProject) -> Memory | None:
        prefix = f"Repository {code.host}/{code.repo_path} architecture:"
        for memory in await self._repo.list_page(
            user_id, before_id=None, limit=50, project_id=code.project_id, kind="summary"
        ):
            if memory.content.startswith(prefix):
                return memory
        return None

    # ------------------------------------------------------------------
    # Consolidation
    # ------------------------------------------------------------------
    async def consolidate(self, user_id: int) -> ConsolidationReport:
        """Idempotent housekeeping for one user; safe to run repeatedly."""
        report = ConsolidationReport()
        report.expired_archived = await self._repo.archive_expired(user_id)
        prefs = await self._meta.get_settings(user_id)
        if prefs and prefs.episodic_retention_days:
            report.retention_archived = await self._repo.archive_episodic_older_than(
                user_id, prefs.episodic_retention_days
            )
        # Recover memories saved while the embedding provider was down.
        for memory in await self._repo.without_embedding(user_id, limit=_REEMBED_PER_RUN):
            vector = await self._embedder.embed(memory.content)
            if vector is None:
                report.notes.append("Embedding provider unavailable; skipped re-embedding.")
                break
            memory.embedding, memory.embedding_model = vector, self._embedder.model
            report.re_embedded += 1
        await self._session.flush()

        detector = MemoryConflictDetector(self._session, self._settings)
        scanned = await self._repo.recent_active(user_id, limit=self._settings.memory_consolidation_scan_limit)
        report.scanned = len(scanned)
        merged_away: set[int] = set()
        for memory in scanned:
            if memory.id in merged_away or memory.embedding is None:
                continue
            for other, _distance in await self._repo.nearest_in_scope(
                user_id=user_id, embedding=list(memory.embedding), scope=memory.scope,
                project_id=memory.project_id, workspace_id=memory.workspace_id,
                agent_id=memory.agent_id, exclude_id=memory.id,
                max_distance=self._settings.memory_dedupe_distance, limit=3,
            ):
                if other.id in merged_away or not is_near_duplicate(memory.content, other.content):
                    continue
                keep, drop = _preferred(memory, other)
                await self._supersede(drop, keep, "merged duplicate")
                merged_away.add(drop.id)
                report.duplicates_merged += 1
                if drop.id == memory.id:
                    break
        for memory in scanned:
            if memory.id not in merged_away:
                report.conflicts_flagged += await detector.scan(memory)
        report.stale_candidates = len(await self._repo.list_stale(user_id, limit=500))
        await self._session.flush()
        logger.info("memory_consolidated", extra={"user_id": user_id, **report.__dict__})
        return report

    async def _supersede(self, old: Memory, new: Memory, reason: str) -> None:
        """``old`` becomes history pointing at ``new``; its provenance and
        entity links move to ``new``."""
        await self._meta.add_version(old, reason=reason, changed_by="system")
        for source in await self._meta.list_sources(old.id, old.user_id):
            if not await self._meta.has_source(new.id, source.source_type, source.source_id):
                await self._meta.add_source(
                    new.id, new.user_id, source.source_type, source_id=source.source_id,
                    source_ref=source.source_ref, excerpt=source.excerpt,
                )
        for entity in await self._graph_repo.entities_of_memory(old.id, old.user_id):
            await self._graph_repo.link_memory(new.id, entity.id)
        old.status, old.superseded_by_id = "superseded", new.id
        old.version += 1
        old.updated_at = _utcnow()

    # ------------------------------------------------------------------
    # Conflicts
    # ------------------------------------------------------------------
    async def resolve_conflict(self, user_id: int, conflict_id: int, resolution: str) -> MemoryConflict:
        """``keep_first`` / ``keep_second`` supersede the other memory;
        ``keep_both`` and ``dismiss`` close the flag without changes."""
        conflict = await self._meta.get_conflict(conflict_id, user_id)
        if conflict is None:
            raise NotFoundError("Conflict not found")
        if conflict.status != "open":
            raise ConflictError("This conflict is already closed")
        if resolution not in ("keep_first", "keep_second", "keep_both", "dismiss"):
            raise ValidationAppError("Unknown resolution")
        first = await self._repo.get_owned(conflict.memory_id, user_id)
        second = await self._repo.get_owned(conflict.other_memory_id, user_id)
        if resolution in ("keep_first", "keep_second"):
            if first is None or second is None:
                raise ConflictError("One of the memories no longer exists")
            keep, drop = (first, second) if resolution == "keep_first" else (second, first)
            if drop.status == "active":
                await self._supersede(drop, keep, f"superseded by memory #{keep.id} (conflict resolved)")
            conflict.status = "resolved"
        else:
            conflict.status = "dismissed"
        conflict.resolved_at = _utcnow()
        await self._session.flush()
        return conflict

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------
    async def export_all(self, user_id: int) -> dict:
        """Everything the platform remembers about the user, as plain
        JSON: memories (all statuses) with provenance and history, and the
        knowledge graph with its evidence."""
        memories: list[dict] = []
        after = 0
        while True:
            page = await self._repo.iter_owned(user_id, after_id=after, limit=200)
            if not page:
                break
            for m in page:
                memories.append(
                    {
                        "id": m.id, "content": m.content, "kind": m.kind, "scope": m.scope,
                        "tier": m.tier, "status": m.status, "certainty": m.certainty,
                        "confidence": m.confidence, "source": m.source, "version": m.version,
                        "project_id": m.project_id, "workspace_id": m.workspace_id,
                        "agent_id": m.agent_id, "superseded_by_id": m.superseded_by_id,
                        "expires_at": _iso(m.expires_at), "created_at": _iso(m.created_at),
                        "updated_at": _iso(m.updated_at),
                        "sources": [
                            {"type": s.source_type, "id": s.source_id, "ref": s.source_ref,
                             "excerpt": s.excerpt, "at": _iso(s.created_at)}
                            for s in await self._meta.list_sources(m.id, user_id)
                        ],
                        "versions": [
                            {"version": v.version, "content": v.content, "kind": v.kind,
                             "certainty": v.certainty, "reason": v.change_reason,
                             "changed_by": v.changed_by, "at": _iso(v.created_at)}
                            for v in await self._meta.list_versions(m.id, user_id)
                        ],
                    }
                )
            after = page[-1].id
        entities, after = [], 0
        while True:
            page = await self._graph_repo.list_entities_page(user_id, after_id=after, limit=500)
            if not page:
                break
            for e in page:
                evidence = await self._graph_repo.evidence_for(user_id, entity_id=e.id)
                entities.append(
                    {"id": e.id, "name": e.name, "type": e.type, "description": e.description,
                     "project_id": e.project_id, "status": e.status, "certainty": e.certainty,
                     "confidence": e.confidence, "created_at": _iso(e.created_at),
                     "evidence": [_evidence(x) for x in evidence]}
                )
            after = page[-1].id
        relations, after = [], 0
        while True:
            page = await self._graph_repo.list_relations_page(user_id, after_id=after, limit=500)
            if not page:
                break
            for r in page:
                evidence = await self._graph_repo.evidence_for(user_id, relation_id=r.id)
                relations.append(
                    {"id": r.id, "source_entity_id": r.source_entity_id,
                     "target_entity_id": r.target_entity_id, "type": r.relation_type,
                     "status": r.status, "certainty": r.certainty, "confidence": r.confidence,
                     "evidence": [_evidence(x) for x in evidence]}
                )
            after = page[-1].id
        links, cursor = [], (0, 0)
        while True:
            page = await self._graph_repo.links_page(user_id, after=cursor, limit=1000)
            if not page:
                break
            links.extend({"memory_id": x.memory_id, "entity_id": x.entity_id} for x in page)
            cursor = (page[-1].memory_id, page[-1].entity_id)
        prefs = await self._meta.get_settings(user_id)
        return {
            "format": EXPORT_FORMAT,
            "exported_at": _utcnow().isoformat(),
            "settings": None if prefs is None else {
                "enabled": prefs.enabled, "auto_extract": prefs.auto_extract,
                "short_term_ttl_hours": prefs.short_term_ttl_hours,
                "episodic_retention_days": prefs.episodic_retention_days,
            },
            "memories": memories,
            "entities": entities,
            "relations": relations,
            "memory_entity_links": links,
        }


def _preferred(a: Memory, b: Memory) -> tuple[Memory, Memory]:
    """(keep, drop) for two duplicates: the more certain, then more
    confident, then older memory is kept."""
    rank = {"stated": 2, "inferred": 1, "uncertain": 0}
    ka = (rank[a.certainty], a.confidence, -a.id)
    kb = (rank[b.certainty], b.confidence, -b.id)
    return (a, b) if ka >= kb else (b, a)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _evidence(row) -> dict:
    return {"type": row.source_type, "id": row.source_id, "ref": row.source_ref,
            "excerpt": row.excerpt, "at": _iso(row.created_at)}
