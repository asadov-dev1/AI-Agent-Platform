"""Knowledge graph over the user's work: entities (people, projects,
documents, decisions, repositories, concepts...) and typed relationships
between them, each with provenance.

Rules enforced here:
* everything is owned by one user; ids from another user behave as
  "not found";
* an entity or relation is either user-wide (``project_id`` NULL) or
  belongs to one project; a relation may only join two entities of the
  same project or a user-wide one, so a traversal from project A can
  never surface project B's knowledge;
* learning the same thing again adds evidence, never a duplicate, and
  never raises certainty -- only the user does that;
* every traversal is bounded by depth and node count.
"""
import re
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.domain.knowledge.models import ENTITY_TYPES, KgEntity, KgRelation
from app.domain.memory.models import MEMORY_CERTAINTIES, MEMORY_SOURCE_TYPES
from app.memory.types import SourceRef
from app.repositories.knowledge_repository import KnowledgeRepository, normalize_name
from app.repositories.workspace_repository import ProjectMemberRepository

_RELATION_RE = re.compile(r"^[a-z][a-z0-9_]{1,47}$")
_DEFAULT_CONFIDENCE = {"stated": 1.0, "inferred": 0.7, "uncertain": 0.4}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def normalize_relation_type(value: str) -> str:
    cleaned = re.sub(r"[\s\-]+", "_", value.strip().lower())
    if not _RELATION_RE.match(cleaned):
        raise ValidationAppError(
            "Relation type must be 2-48 characters: lowercase letters, digits and underscores"
        )
    return cleaned


@dataclass
class Subgraph:
    nodes: dict[int, KgEntity] = field(default_factory=dict)
    hops: dict[int, int] = field(default_factory=dict)
    edges: list[KgRelation] = field(default_factory=list)
    truncated: bool = False


@dataclass
class GraphPath:
    nodes: list[KgEntity]
    edges: list[KgRelation]


class KnowledgeGraphService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()
        self._repo = KnowledgeRepository(session)

    # ------------------------------------------------------------------
    # Entities
    # ------------------------------------------------------------------
    async def _check_project(self, user_id: int, project_id: int | None) -> None:
        if project_id is not None and await ProjectMemberRepository(self._session).get(
            project_id, user_id
        ) is None:
            raise NotFoundError("Project not found")

    async def upsert_entity(
        self,
        user_id: int,
        name: str,
        *,
        type: str = "concept",
        description: str = "",
        project_id: int | None = None,
        certainty: str = "inferred",
        confidence: float | None = None,
        provenance: SourceRef | None = None,
        memory_id: int | None = None,
        check_project: bool = True,
    ) -> tuple[KgEntity, bool]:
        """Returns (entity, created). An existing entity with the same
        name and type in the same project scope gets the new evidence."""
        display = " ".join(name.replace("\x00", "").split())[:200]
        normalized = normalize_name(display)
        if len(normalized) < 2:
            raise ValidationAppError("Entity name is too short")
        if type not in ENTITY_TYPES:
            raise ValidationAppError(f"Unknown entity type: {type}")
        if certainty not in MEMORY_CERTAINTIES:
            raise ValidationAppError(f"Unknown certainty: {certainty}")
        if check_project:
            await self._check_project(user_id, project_id)
        description = " ".join(description.replace("\x00", "").split())[:1000]
        if confidence is None:
            confidence = _DEFAULT_CONFIDENCE[certainty]
        confidence = max(0.0, min(1.0, confidence))
        if certainty == "uncertain":
            confidence = min(confidence, 0.5)

        entity = await self._repo.find_entity(user_id, project_id, type, normalized)
        created = False
        if entity is None:
            if await self._repo.count_entities(user_id) >= self._settings.max_entities_per_user:
                raise ConflictError(
                    f"Entity limit reached ({self._settings.max_entities_per_user}). "
                    "Delete entities you no longer need."
                )
            try:
                async with self._session.begin_nested():
                    entity = await self._repo.add_entity(
                        user_id=user_id, project_id=project_id, type=type, name=display,
                        normalized_name=normalized, description=description, certainty=certainty,
                        confidence=confidence, status="active",
                        created_at=_utcnow(), updated_at=_utcnow(),
                    )
                created = True
            except IntegrityError:  # a concurrent writer created it first
                entity = await self._repo.find_entity(user_id, project_id, type, normalized)
                if entity is None:
                    raise
        elif description and len(description) > len(entity.description):
            entity.description = description
            entity.updated_at = _utcnow()
            await self._session.flush()
        await self._add_evidence(user_id, entity.id, None, provenance, memory_id)
        if memory_id is not None:
            await self._repo.link_memory(memory_id, entity.id)
        return entity, created

    async def _add_evidence(
        self, user_id: int, entity_id: int | None, relation_id: int | None,
        provenance: SourceRef | None, memory_id: int | None,
    ) -> None:
        if provenance is None:
            return
        if provenance.source_type not in MEMORY_SOURCE_TYPES:
            raise ValidationAppError(f"Unknown source type: {provenance.source_type}")
        if await self._repo.has_evidence(
            entity_id=entity_id, relation_id=relation_id,
            source_type=provenance.source_type, source_id=provenance.source_id,
        ):
            return
        await self._repo.add_evidence(
            user_id, provenance.source_type, entity_id=entity_id, relation_id=relation_id,
            memory_id=memory_id, source_id=provenance.source_id,
            source_ref=provenance.source_ref, excerpt=provenance.excerpt,
        )

    async def get_entity(self, user_id: int, entity_id: int) -> KgEntity:
        entity = await self._repo.get_entity(entity_id, user_id)
        if entity is None:
            raise NotFoundError("Entity not found")
        return entity

    async def update_entity(
        self,
        user_id: int,
        entity_id: int,
        *,
        name: str | None = None,
        description: str | None = None,
        type: str | None = None,
        status: str | None = None,
        certainty: str | None = None,
    ) -> KgEntity:
        entity = await self.get_entity(user_id, entity_id)
        if type is not None and type not in ENTITY_TYPES:
            raise ValidationAppError(f"Unknown entity type: {type}")
        if status is not None and status not in ("active", "archived"):
            raise ValidationAppError("Status must be active or archived")
        if certainty is not None and certainty not in MEMORY_CERTAINTIES:
            raise ValidationAppError(f"Unknown certainty: {certainty}")
        new_name = " ".join(name.split())[:200] if name is not None else entity.name
        new_type = type or entity.type
        normalized = normalize_name(new_name)
        if len(normalized) < 2:
            raise ValidationAppError("Entity name is too short")
        if (normalized, new_type) != (entity.normalized_name, entity.type):
            clash = await self._repo.find_entity(user_id, entity.project_id, new_type, normalized)
            if clash is not None and clash.id != entity.id:
                raise ConflictError("An entity with that name and type already exists")
        entity.name, entity.normalized_name, entity.type = new_name, normalized, new_type
        if description is not None:
            entity.description = " ".join(description.split())[:1000]
        if status is not None:
            entity.status = status
        if certainty is not None:  # an explicit user edit
            entity.certainty = certainty
            entity.confidence = _DEFAULT_CONFIDENCE[certainty]
        entity.updated_at = _utcnow()
        await self._session.flush()
        return entity

    async def delete_entity(self, user_id: int, entity_id: int) -> None:
        if not await self._repo.delete_entity(entity_id, user_id):
            raise NotFoundError("Entity not found")

    # ------------------------------------------------------------------
    # Relations
    # ------------------------------------------------------------------
    async def add_relation(
        self,
        user_id: int,
        source_id: int,
        target_id: int,
        relation_type: str,
        *,
        certainty: str = "inferred",
        confidence: float | None = None,
        provenance: SourceRef | None = None,
        memory_id: int | None = None,
    ) -> tuple[KgRelation, bool]:
        if source_id == target_id:
            raise ValidationAppError("An entity cannot be related to itself")
        relation_type = normalize_relation_type(relation_type)
        if certainty not in MEMORY_CERTAINTIES:
            raise ValidationAppError(f"Unknown certainty: {certainty}")
        source = await self.get_entity(user_id, source_id)
        target = await self.get_entity(user_id, target_id)
        if (
            source.project_id is not None
            and target.project_id is not None
            and source.project_id != target.project_id
        ):
            raise ValidationAppError("Entities of different projects cannot be related")
        confidence = _DEFAULT_CONFIDENCE[certainty] if confidence is None else max(0.0, min(1.0, confidence))
        if certainty == "uncertain":
            confidence = min(confidence, 0.5)

        relation = await self._repo.find_relation(user_id, source_id, target_id, relation_type)
        created = False
        if relation is None:
            if await self._repo.count_relations(user_id) >= self._settings.max_relations_per_user:
                raise ConflictError(
                    f"Relation limit reached ({self._settings.max_relations_per_user})."
                )
            try:
                async with self._session.begin_nested():
                    relation = await self._repo.add_relation(
                        user_id=user_id, source_entity_id=source_id, target_entity_id=target_id,
                        relation_type=relation_type, certainty=certainty, confidence=confidence,
                        status="active", created_at=_utcnow(), updated_at=_utcnow(),
                    )
                created = True
            except IntegrityError:
                relation = await self._repo.find_relation(user_id, source_id, target_id, relation_type)
                if relation is None:
                    raise
        await self._add_evidence(user_id, None, relation.id, provenance, memory_id)
        return relation, created

    async def delete_relation(self, user_id: int, relation_id: int) -> None:
        if not await self._repo.delete_relation(relation_id, user_id):
            raise NotFoundError("Relation not found")

    async def set_relation_status(self, user_id: int, relation_id: int, status: str) -> KgRelation:
        if status not in ("active", "archived"):
            raise ValidationAppError("Status must be active or archived")
        relation = await self._repo.get_relation(relation_id, user_id)
        if relation is None:
            raise NotFoundError("Relation not found")
        relation.status = status
        relation.updated_at = _utcnow()
        await self._session.flush()
        return relation

    # ------------------------------------------------------------------
    # Traversal
    # ------------------------------------------------------------------
    @staticmethod
    def _visible(entity: KgEntity, project_id: int | None) -> bool:
        if entity.status != "active":
            return False
        return project_id is None or entity.project_id in (None, project_id)

    def _bounds(self, depth: int | None, max_nodes: int | None) -> tuple[int, int]:
        depth = min(max(depth or 1, 1), self._settings.graph_max_depth)
        max_nodes = min(max(max_nodes or self._settings.graph_max_nodes, 1), self._settings.graph_max_nodes)
        return depth, max_nodes

    async def traverse(
        self,
        user_id: int,
        start_ids: list[int],
        *,
        depth: int = 1,
        max_nodes: int | None = None,
        project_id: int | None = None,
        relation_types: list[str] | None = None,
    ) -> Subgraph:
        """Breadth-first neighbourhood of ``start_ids`` (both directions),
        bounded by depth and node count; ``project_id`` hides entities of
        other projects."""
        depth, max_nodes = self._bounds(depth, max_nodes)
        graph = Subgraph()
        starts = [
            e for e in await self._repo.get_entities(start_ids[:max_nodes], user_id)
            if self._visible(e, project_id)
        ]
        if not starts:
            return graph
        for entity in starts:
            graph.nodes[entity.id], graph.hops[entity.id] = entity, 0
        relation_types = [normalize_relation_type(t) for t in relation_types] if relation_types else None
        frontier = [e.id for e in starts]
        for hop in range(1, depth + 1):
            if not frontier:
                break
            edges = await self._repo.edges_touching(
                user_id, frontier, limit=max_nodes * 4, relation_types=relation_types
            )
            wanted: list[int] = []
            for edge in edges:
                for node_id in (edge.source_entity_id, edge.target_entity_id):
                    if node_id not in graph.nodes and node_id not in wanted:
                        wanted.append(node_id)
            frontier = []
            for entity in await self._repo.get_entities(wanted, user_id):
                if not self._visible(entity, project_id):
                    continue
                if len(graph.nodes) >= max_nodes:
                    graph.truncated = True
                    break
                graph.nodes[entity.id], graph.hops[entity.id] = entity, hop
                frontier.append(entity.id)
        graph.edges = [
            e for e in await self._repo.edges_among(user_id, list(graph.nodes))
            if not relation_types or e.relation_type in relation_types
        ]
        return graph

    async def find_path(
        self,
        user_id: int,
        from_id: int,
        to_id: int,
        *,
        max_depth: int | None = None,
        project_id: int | None = None,
    ) -> GraphPath | None:
        """Shortest relationship path between two entities, or None."""
        depth, max_nodes = self._bounds(max_depth or self._settings.graph_max_depth, None)
        start = await self.get_entity(user_id, from_id)
        goal = await self.get_entity(user_id, to_id)
        if not (self._visible(start, project_id) and self._visible(goal, project_id)):
            return None
        if from_id == to_id:
            return GraphPath([start], [])
        parent: dict[int, tuple[int, KgRelation]] = {}
        seen = {from_id}
        queue: deque[tuple[int, int]] = deque([(from_id, 0)])
        while queue and len(seen) <= max_nodes * 4:
            level_ids, level = [], queue[0][1]
            while queue and queue[0][1] == level:
                level_ids.append(queue.popleft()[0])
            if level >= depth:
                break
            edges = await self._repo.edges_touching(user_id, level_ids, limit=max_nodes * 8)
            candidates = {
                n for e in edges for n in (e.source_entity_id, e.target_entity_id) if n not in seen
            }
            visible = {e.id for e in await self._repo.get_entities(list(candidates), user_id)
                       if self._visible(e, project_id)}
            for edge in edges:
                for here, there in (
                    (edge.source_entity_id, edge.target_entity_id),
                    (edge.target_entity_id, edge.source_entity_id),
                ):
                    if here in level_ids and there in visible and there not in seen:
                        seen.add(there)
                        parent[there] = (here, edge)
                        queue.append((there, level + 1))
            if to_id in parent:
                break
        if to_id not in parent:
            return None
        node_ids, edges_out, cursor = [to_id], [], to_id
        while cursor != from_id:
            previous, edge = parent[cursor]
            edges_out.append(edge)
            node_ids.append(previous)
            cursor = previous
        node_ids.reverse()
        edges_out.reverse()
        by_id = {e.id: e for e in await self._repo.get_entities(node_ids, user_id)}
        return GraphPath([by_id[i] for i in node_ids], edges_out)

    async def search_entities(
        self,
        user_id: int,
        query: str | None = None,
        *,
        type: str | None = None,
        project_id: int | None = None,
        before_id: int | None = None,
        limit: int = 50,
        status: str | None = "active",
    ) -> list[KgEntity]:
        return await self._repo.list_entities(
            user_id, before_id=before_id, limit=limit, type_=type,
            project_id=project_id, query=query, status=status,
        )

    async def stats(self, user_id: int) -> dict[str, int]:
        return {
            "entities": await self._repo.count_entities(user_id),
            "relations": await self._repo.count_relations(user_id),
        }
