"""Builds the code index of a checkout: files, symbols, import and
reference edges, text chunks (+ best-effort embeddings) and the
architecture summary.

Incremental where it is cheap to be: unchanged files keep their chunks
and embeddings (content hash); symbols and edges are rebuilt every run
because import resolution depends on the whole file set.
"""
import asyncio
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.embedding_client import EmbeddingClient
from app.code.architecture import build_architecture, render_architecture
from app.code.parsing import chunk_lines, parse_source, resolve_import
from app.code.paths import language_of
from app.code.workspace import ScannedFile, scan_files
from app.core.config import Settings
from app.core.logging import get_logger
from app.domain.code.models import CodeChunk, CodeEdge, CodeFile, CodeProject, CodeSymbol
from app.repositories.code_repository import CodeRepository

logger = get_logger(__name__)

_MAX_REF_EDGES = 150_000
_EMBED_CONCURRENCY = 4
_MANIFEST_NAMES = {"requirements.txt", "package.json"}


def _parse_all(files: list[ScannedFile]):
    return {f.path: (language_of(f.path), parse_source(language_of(f.path), f.text)) for f in files}


async def index_checkout(
    session: AsyncSession, settings: Settings, project: CodeProject, checkout: Path, commit: str
) -> dict:
    repo = CodeRepository(session)
    files, skipped = await asyncio.to_thread(
        scan_files, checkout, settings.code_max_indexed_files, settings.code_max_file_bytes
    )
    parsed = await asyncio.to_thread(_parse_all, files)
    existing = await repo.indexed_files(project.id)
    scanned_paths = {f.path for f in files}

    await repo.delete_files([row.id for path, row in existing.items() if path not in scanned_paths])
    await repo.clear_ref_edges(project.id)
    await repo.clear_import_edges(project.id)
    await session.execute(CodeSymbol.__table__.delete().where(CodeSymbol.code_project_id == project.id))

    file_rows: dict[str, CodeFile] = {}
    changed: list[ScannedFile] = []
    for f in files:
        language, parse = parsed[f.path]
        row = existing.get(f.path)
        lines = f.text.count("\n") + 1
        if row is None:
            row = await repo.add_file(
                code_project_id=project.id, path=f.path, language=language, size_bytes=f.size,
                line_count=lines, content_sha256=f.sha256, syntax_error=parse.syntax_error,
            )
            changed.append(f)
        else:
            if row.content_sha256 != f.sha256:
                changed.append(f)
                await session.execute(CodeChunk.__table__.delete().where(CodeChunk.file_id == row.id))
            row.language, row.size_bytes, row.line_count = language, f.size, lines
            row.content_sha256, row.syntax_error = f.sha256, parse.syntax_error
        file_rows[f.path] = row
    await session.flush()

    known = set(file_rows)
    symbols: list[CodeSymbol] = []
    for path, (language, parse) in parsed.items():
        for s in parse.symbols:
            symbols.append(CodeSymbol(
                code_project_id=project.id, file_id=file_rows[path].id, name=s.name[:200], qualname=s.qualname[:400],
                kind=s.kind, line=s.line, end_line=max(s.end_line, s.line), signature=s.signature[:320], doc=s.doc[:220],
            ))
    await repo.add_all(symbols)
    defined_names = {s.name for s in symbols}

    edges: list[CodeEdge] = []
    for path, (language, parse) in parsed.items():
        file_id = file_rows[path].id
        for imp in parse.imports:
            target = resolve_import(language, path, imp, known)
            edges.append(CodeEdge(
                code_project_id=project.id, file_id=file_id, kind="import", name=imp.module[:300],
                target_file_id=file_rows[target].id if target else None, line=imp.line,
            ))
        for ref in parse.refs:
            if ref.name in defined_names and len(edges) < _MAX_REF_EDGES:
                edges.append(CodeEdge(
                    code_project_id=project.id, file_id=file_id, kind="ref", name=ref.name[:300],
                    line=ref.line, container=ref.container[:400],
                ))
    await repo.add_all(edges)

    chunks: list[CodeChunk] = []
    for f in changed:
        for start, end, content in chunk_lines(f.text):
            chunks.append(CodeChunk(
                code_project_id=project.id, file_id=file_rows[f.path].id, path=f.path,
                start_line=start, end_line=end, content=content[:6000],
            ))
    await repo.add_all(chunks)
    embedded = await _embed_pending(session, settings, repo, project.id)

    manifests = {f.path: f.text for f in files if f.path.rsplit("/", 1)[-1] in _MANIFEST_NAMES and f.path.count("/") <= 2}
    symbol_count = len(symbols)
    architecture = build_architecture(
        sorted(scanned_paths), await repo.language_stats(project.id),
        await repo.import_hubs(project.id, 10), manifests, symbol_count,
    )
    project.file_count = len(files)
    project.symbol_count = symbol_count
    project.chunk_count = await repo.count_rows(CodeChunk, project.id)
    project.embedded_chunks = await repo.count_embedded(project.id)
    project.architecture = architecture
    project.indexed_commit = commit
    logger.info("code_indexed", extra={
        "code_project_id": project.id, "files": len(files), "skipped": skipped, "symbols": symbol_count,
        "embedded_now": embedded,
    })
    return {"files": len(files), "skipped": skipped, "symbols": symbol_count, "architecture_text": render_architecture(architecture)}


async def _embed_pending(session: AsyncSession, settings: Settings, repo: CodeRepository, project_id: int) -> int:
    """Embeds not-yet-embedded chunks up to the per-run budget. A provider
    outage leaves them to full-text search; it never fails the index."""
    budget = settings.code_max_embedded_chunks
    if budget <= 0 or not settings.resolved_embedding_api_key:
        return 0
    client = EmbeddingClient(settings)
    pending = await repo.unembedded_chunks(project_id, budget)
    semaphore = asyncio.Semaphore(_EMBED_CONCURRENCY)
    done = 0

    async def one(chunk: CodeChunk) -> None:
        nonlocal done
        async with semaphore:
            vector = await client.embed(f"{chunk.path}\n{chunk.content}")
        if vector is not None:
            chunk.embedding = vector
            done += 1

    await asyncio.gather(*(one(c) for c in pending))
    await session.flush()
    return done
