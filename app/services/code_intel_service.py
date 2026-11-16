"""Code intelligence over a project's index: hybrid semantic/text search,
symbol lookup, call tracing and file dependencies.

Call tracing is name-based (see app/code/parsing.py): "callers" are call
sites of any function with that name, so results for very common names
can include unrelated definitions. Every response says so.
"""
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.embedding_client import EmbeddingClient
from app.core.config import Settings, get_settings
from app.core.exceptions import NotFoundError
from app.domain.code.models import CodeProject
from app.repositories.code_repository import CodeRepository

_SNIPPET_CHARS = 700
_MAX_DISTANCE = 0.6


@dataclass
class SearchHit:
    path: str
    start_line: int
    end_line: int
    snippet: str
    match: str
    score: float | None


class CodeIntelService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None, embedder: EmbeddingClient | None = None):
        self._session = session
        self._settings = settings or get_settings()
        self._repo = CodeRepository(session)
        self._embedder = embedder

    def _require_index(self, project: CodeProject) -> None:
        if project.index_status != "ready" and project.indexed_commit is None:
            raise NotFoundError("The repository has not been indexed yet")

    async def search(self, project: CodeProject, query: str, limit: int = 8) -> list[SearchHit]:
        self._require_index(project)
        query = " ".join(query.split())[:300]
        if len(query) < 2:
            return []
        hits: dict[tuple[str, int], SearchHit] = {}
        if project.embedded_chunks and self._settings.resolved_embedding_api_key:
            vector = await (self._embedder or EmbeddingClient(self._settings)).embed(query)
            if vector is not None:
                for chunk, distance in await self._repo.search_chunks_vector(project.id, vector, limit, _MAX_DISTANCE):
                    hits[(chunk.path, chunk.start_line)] = SearchHit(
                        chunk.path, chunk.start_line, chunk.end_line, chunk.content[:_SNIPPET_CHARS], "semantic",
                        round(1 - distance, 3),
                    )
        if len(hits) < limit:
            for chunk in await self._repo.search_chunks_text(project.id, query, limit):
                key = (chunk.path, chunk.start_line)
                if key not in hits and len(hits) < limit:
                    hits[key] = SearchHit(
                        chunk.path, chunk.start_line, chunk.end_line, chunk.content[:_SNIPPET_CHARS], "text", None
                    )
        return list(hits.values())

    async def symbols(self, project: CodeProject, name: str, kind: str | None = None, limit: int = 20):
        self._require_index(project)
        return await self._repo.find_symbols(project.id, name.strip(), kind, limit)

    async def trace(self, project: CodeProject, name: str, limit: int = 40) -> dict:
        self._require_index(project)
        name = name.strip().split(".")[-1]
        definitions = await self._repo.find_symbols(project.id, name, None, 10)
        definitions = [(s, p) for s, p in definitions if s.name == name]
        callers = await self._repo.references(project.id, name, limit)
        callees: list[str] = []
        if definitions:
            symbol, path = definitions[0]
            file_row = await self._repo.get_file(project.id, path)
            if file_row is not None:
                from sqlalchemy import select

                from app.domain.code.models import CodeEdge

                result = await self._session.execute(
                    select(CodeEdge.name).where(
                        CodeEdge.file_id == file_row.id, CodeEdge.kind == "ref",
                        CodeEdge.container == symbol.qualname, CodeEdge.line >= symbol.line,
                        CodeEdge.line <= symbol.end_line,
                    ).distinct().limit(40)
                )
                callees = sorted(set(result.scalars()))
        return {"name": name, "definitions": definitions, "callers": callers, "callees": callees}

    async def dependencies(self, project: CodeProject, path: str) -> dict:
        self._require_index(project)
        file_row = await self._repo.get_file(project.id, path)
        if file_row is None:
            raise NotFoundError("File is not in the index")
        imports = await self._repo.imports_of(file_row.id)
        importers = await self._repo.importers_of(file_row.id, 100)
        return {
            "path": path,
            "imports": [
                {"module": edge.name, "path": target, "internal": target is not None, "line": edge.line}
                for edge, target in imports
            ],
            "imported_by": sorted({p for _, p in importers}),
            "symbols": [(s, path) for s in await self._repo.file_symbols(file_row.id)],
        }
