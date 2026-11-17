"""Knowledge-graph persistence. Every query is scoped to one user; the
service layer is responsible for validating project membership."""
import re

from sqlalchemy import delete, func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.knowledge.models import KgEntity, KgEvidence, KgRelation, MemoryEntityLink
from app.repositories.memory_repository import text_query_terms
from app.repositories.org_scope import shared_visible_ids


def normalize_name(name: str) -> str:
    return re.sub(r"\s+", " ", name.replace("\x00", "")).strip().lower()[:200]


class KnowledgeRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    # --- entities -------------------------------------------------------
    async def find_entity(
        self, user_id: int, project_id: int | None, type_: str, normalized: str
    ) -> KgEntity | None:
        result = await self._session.execute(
            select(KgEntity).where(
                KgEntity.user_id == user_id,
                KgEntity.type == type_,
                KgEntity.normalized_name == normalized,
                KgEntity.project_id.is_(None) if project_id is None else KgEntity.project_id == project_id,
            )
        )
        return result.scalar_one_or_none()

    async def find_entity_by_name(
        self, user_id: int, project_id: int | None, normalized: str
    ) -> KgEntity | None:
        """An entity of any type with this name, preferring the project's
        own over a user-wide one."""
        result = await self._session.execute(
            select(KgEntity)
            .where(
                KgEntity.user_id == user_id,
                KgEntity.normalized_name == normalized,
                KgEntity.status == "active",
                KgEntity.project_id.is_(None)
                if project_id is None
                else or_(KgEntity.project_id.is_(None), KgEntity.project_id == project_id),
            )
            .order_by(KgEntity.project_id.is_(None), KgEntity.id)
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def find_shared_entity_by_name(self, user_id: int, normalized: str) -> KgEntity | None:
        """An active entity another member shared into an ACTIVE organization
        ``user_id`` currently belongs to (org_scope.shared_visible_ids). The
        caller's own entities are excluded: they are found by the owner path."""
        result = await self._session.execute(
            select(KgEntity)
            .where(
                KgEntity.id.in_(shared_visible_ids(user_id, "knowledge")),
                KgEntity.user_id != user_id,
                KgEntity.normalized_name == normalized,
                KgEntity.status == "active",
            )
            .order_by(KgEntity.id)
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def add_entity(self, **fields) -> KgEntity:
        entity = KgEntity(**fields)
        self._session.add(entity)
        await self._session.flush()
        return entity

    async def get_entity(self, entity_id: int, user_id: int) -> KgEntity | None:
        result = await self._session.execute(
            select(KgEntity).where(KgEntity.id == entity_id, KgEntity.user_id == user_id)
        )
        return result.scalar_one_or_none()

    async def get_entities(self, ids: list[int], user_id: int) -> list[KgEntity]:
        if not ids:
            return []
        result = await self._session.execute(
            select(KgEntity).where(KgEntity.id.in_(ids), KgEntity.user_id == user_id)
        )
        return list(result.scalars().all())

    async def count_entities(self, user_id: int) -> int:
        result = await self._session.execute(
            select(func.count(KgEntity.id)).where(KgEntity.user_id == user_id)
        )
        return int(result.scalar_one())

    async def list_entities(
        self,
        user_id: int,
        *,
        before_id: int | None,
        limit: int,
        type_: str | None = None,
        project_id: int | None = None,
        query: str | None = None,
        status: str | None = "active",
    ) -> list[KgEntity]:
        statement = select(KgEntity).where(KgEntity.user_id == user_id)
        if status is not None:
            statement = statement.where(KgEntity.status == status)
        if type_ is not None:
            statement = statement.where(KgEntity.type == type_)
        if project_id is not None:
            statement = statement.where(KgEntity.project_id == project_id)
        if before_id is not None:
            statement = statement.where(KgEntity.id < before_id)
        if query:
            terms = text_query_terms(query)
            like = normalize_name(query).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            conditions = [KgEntity.normalized_name.like(f"%{like}%", escape="\\")]
            if terms:
                conditions.append(
                    KgEntity.search_tsv.op("@@")(func.to_tsquery("simple", " | ".join(terms)))
                )
            statement = statement.where(or_(*conditions))
        result = await self._session.execute(statement.order_by(KgEntity.id.desc()).limit(limit))
        return list(result.scalars().all())

    async def match_entities_in_text(
        self, user_id: int, project_id: int | None, terms: list[str], phrase: str, limit: int
    ) -> list[KgEntity]:
        """Active entities whose name is a word of the query or occurs in
        it as a phrase -- the seeds for relationship-based retrieval."""
        if not terms and not phrase:
            return []
        scope = (
            KgEntity.project_id.is_(None)
            if project_id is None
            else or_(KgEntity.project_id.is_(None), KgEntity.project_id == project_id)
        )
        conditions = []
        if terms:
            conditions.append(KgEntity.normalized_name.in_(terms))
        if phrase:
            conditions.append(
                func.strpos(phrase, KgEntity.normalized_name) > 0
            )
        result = await self._session.execute(
            select(KgEntity)
            .where(
                KgEntity.user_id == user_id,
                KgEntity.status == "active",
                scope,
                func.length(KgEntity.normalized_name) >= 3,
                or_(*conditions),
            )
            .order_by(KgEntity.confidence.desc(), KgEntity.id)
            .limit(limit)
        )
        return list(result.scalars().all())

    async def delete_entity(self, entity_id: int, user_id: int) -> bool:
        result = await self._session.execute(
            delete(KgEntity).where(KgEntity.id == entity_id, KgEntity.user_id == user_id)
        )
        return result.rowcount == 1

    async def delete_all(self, user_id: int) -> int:
        result = await self._session.execute(delete(KgEntity).where(KgEntity.user_id == user_id))
        return result.rowcount

    # --- relations ------------------------------------------------------
    async def find_relation(
        self, user_id: int, source_id: int, target_id: int, relation_type: str
    ) -> KgRelation | None:
        result = await self._session.execute(
            select(KgRelation).where(
                KgRelation.user_id == user_id,
                KgRelation.source_entity_id == source_id,
                KgRelation.target_entity_id == target_id,
                KgRelation.relation_type == relation_type,
            )
        )
        return result.scalar_one_or_none()

    async def add_relation(self, **fields) -> KgRelation:
        relation = KgRelation(**fields)
        self._session.add(relation)
        await self._session.flush()
        return relation

    async def get_relation(self, relation_id: int, user_id: int) -> KgRelation | None:
        result = await self._session.execute(
            select(KgRelation).where(KgRelation.id == relation_id, KgRelation.user_id == user_id)
        )
        return result.scalar_one_or_none()

    async def count_relations(self, user_id: int) -> int:
        result = await self._session.execute(
            select(func.count(KgRelation.id)).where(KgRelation.user_id == user_id)
        )
        return int(result.scalar_one())

    async def delete_relation(self, relation_id: int, user_id: int) -> bool:
        result = await self._session.execute(
            delete(KgRelation).where(KgRelation.id == relation_id, KgRelation.user_id == user_id)
        )
        return result.rowcount == 1

    async def edges_touching(
        self, user_id: int, entity_ids: list[int], *, limit: int, relation_types: list[str] | None = None
    ) -> list[KgRelation]:
        """Active relations with either endpoint in ``entity_ids``."""
        if not entity_ids:
            return []
        statement = select(KgRelation).where(
            KgRelation.user_id == user_id,
            KgRelation.status == "active",
            or_(
                KgRelation.source_entity_id.in_(entity_ids),
                KgRelation.target_entity_id.in_(entity_ids),
            ),
        )
        if relation_types:
            statement = statement.where(KgRelation.relation_type.in_(relation_types))
        result = await self._session.execute(
            statement.order_by(KgRelation.confidence.desc(), KgRelation.id).limit(limit)
        )
        return list(result.scalars().all())

    async def edges_among(self, user_id: int, entity_ids: list[int]) -> list[KgRelation]:
        if not entity_ids:
            return []
        result = await self._session.execute(
            select(KgRelation).where(
                KgRelation.user_id == user_id,
                KgRelation.status == "active",
                KgRelation.source_entity_id.in_(entity_ids),
                KgRelation.target_entity_id.in_(entity_ids),
            )
        )
        return list(result.scalars().all())

    async def list_relations_page(self, user_id: int, *, after_id: int, limit: int) -> list[KgRelation]:
        result = await self._session.execute(
            select(KgRelation)
            .where(KgRelation.user_id == user_id, KgRelation.id > after_id)
            .order_by(KgRelation.id)
            .limit(limit)
        )
        return list(result.scalars().all())

    async def list_entities_page(self, user_id: int, *, after_id: int, limit: int) -> list[KgEntity]:
        result = await self._session.execute(
            select(KgEntity)
            .where(KgEntity.user_id == user_id, KgEntity.id > after_id)
            .order_by(KgEntity.id)
            .limit(limit)
        )
        return list(result.scalars().all())

    # --- evidence & links ----------------------------------------------
    async def add_evidence(
        self,
        user_id: int,
        source_type: str,
        *,
        entity_id: int | None = None,
        relation_id: int | None = None,
        memory_id: int | None = None,
        source_id: int | None = None,
        source_ref: str | None = None,
        excerpt: str | None = None,
    ) -> KgEvidence:
        row = KgEvidence(
            user_id=user_id, entity_id=entity_id, relation_id=relation_id, memory_id=memory_id,
            source_type=source_type, source_id=source_id,
            source_ref=(source_ref or None) and source_ref[:500],
            excerpt=(excerpt or None) and excerpt[:1000],
        )
        self._session.add(row)
        await self._session.flush()
        return row

    async def evidence_for(
        self, user_id: int, *, entity_id: int | None = None, relation_id: int | None = None
    ) -> list[KgEvidence]:
        condition = (
            KgEvidence.entity_id == entity_id if entity_id is not None
            else KgEvidence.relation_id == relation_id
        )
        result = await self._session.execute(
            select(KgEvidence)
            .where(KgEvidence.user_id == user_id, condition)
            .order_by(KgEvidence.id)
            .limit(50)
        )
        return list(result.scalars().all())

    async def has_evidence(
        self, *, entity_id: int | None, relation_id: int | None, source_type: str, source_id: int | None
    ) -> bool:
        result = await self._session.execute(
            select(func.count(KgEvidence.id)).where(
                KgEvidence.entity_id.is_(None) if entity_id is None else KgEvidence.entity_id == entity_id,
                KgEvidence.relation_id.is_(None) if relation_id is None else KgEvidence.relation_id == relation_id,
                KgEvidence.source_type == source_type,
                KgEvidence.source_id.is_(None) if source_id is None else KgEvidence.source_id == source_id,
            )
        )
        return result.scalar_one() > 0

    async def link_memory(self, memory_id: int, entity_id: int) -> None:
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        await self._session.execute(
            pg_insert(MemoryEntityLink)
            .values(memory_id=memory_id, entity_id=entity_id)
            .on_conflict_do_nothing()
        )

    async def entities_of_memory(self, memory_id: int, user_id: int) -> list[KgEntity]:
        result = await self._session.execute(
            select(KgEntity)
            .join(MemoryEntityLink, MemoryEntityLink.entity_id == KgEntity.id)
            .where(MemoryEntityLink.memory_id == memory_id, KgEntity.user_id == user_id)
            .order_by(KgEntity.name)
        )
        return list(result.scalars().all())

    async def memory_ids_of_entity(self, entity_id: int, limit: int) -> list[int]:
        result = await self._session.execute(
            select(MemoryEntityLink.memory_id)
            .where(MemoryEntityLink.entity_id == entity_id)
            .order_by(MemoryEntityLink.memory_id.desc())
            .limit(limit)
        )
        return [row[0] for row in result.all()]

    async def links_page(
        self, user_id: int, *, after: tuple[int, int], limit: int
    ) -> list[MemoryEntityLink]:
        """Keyset page over (memory_id, entity_id)."""
        result = await self._session.execute(
            select(MemoryEntityLink)
            .join(KgEntity, KgEntity.id == MemoryEntityLink.entity_id)
            .where(
                KgEntity.user_id == user_id,
                tuple_(MemoryEntityLink.memory_id, MemoryEntityLink.entity_id) > tuple_(*after),
            )
            .order_by(MemoryEntityLink.memory_id, MemoryEntityLink.entity_id)
            .limit(limit)
        )
        return list(result.scalars().all())
