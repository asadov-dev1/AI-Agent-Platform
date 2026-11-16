from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.code.models import (
    LIVE_TASK_STATUSES,
    CodeChunk,
    CodeCommand,
    CodeEdge,
    CodeFile,
    CodeProject,
    CodeReview,
    CodeSymbol,
    CodeTask,
    GitConnection,
)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")


class CodeRepository:
    """Connections, code projects, the code index, tasks, reviews and
    command records. Every read that serves a user is scoped by
    ``owner_id``; index tables are reached only through an owned project."""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def _add(self, row):
        self._session.add(row)
        await self._session.flush()
        return row

    # --- connections ---------------------------------------------------------
    async def add_connection(self, **fields) -> GitConnection:
        return await self._add(GitConnection(**fields))

    async def get_connection(self, connection_id: int, owner_id: int) -> GitConnection | None:
        result = await self._session.execute(
            select(GitConnection).where(GitConnection.id == connection_id, GitConnection.owner_id == owner_id)
        )
        return result.scalar_one_or_none()

    async def find_connection(self, owner_id: int, host: str, account: str) -> GitConnection | None:
        result = await self._session.execute(
            select(GitConnection).where(
                GitConnection.owner_id == owner_id, GitConnection.host == host, GitConnection.account_login == account
            )
        )
        return result.scalar_one_or_none()

    async def list_connections(self, owner_id: int) -> list[GitConnection]:
        result = await self._session.execute(
            select(GitConnection).where(GitConnection.owner_id == owner_id).order_by(GitConnection.id)
        )
        return list(result.scalars())

    async def count_connections(self, owner_id: int) -> int:
        return (await self._session.execute(
            select(func.count()).select_from(GitConnection).where(GitConnection.owner_id == owner_id)
        )).scalar_one()

    async def delete(self, row) -> None:
        await self._session.delete(row)
        await self._session.flush()

    # --- projects ------------------------------------------------------------
    async def add_project(self, **fields) -> CodeProject:
        return await self._add(CodeProject(**fields))

    async def get_project(self, code_project_id: int, owner_id: int) -> CodeProject | None:
        result = await self._session.execute(
            select(CodeProject)
            .where(CodeProject.id == code_project_id, CodeProject.owner_id == owner_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_project_unscoped(self, code_project_id: int) -> CodeProject | None:
        """Worker use only: the caller has already established ownership."""
        return await self._session.get(CodeProject, code_project_id, populate_existing=True)

    async def find_project(self, owner_id: int, host: str, repo_path: str) -> CodeProject | None:
        result = await self._session.execute(
            select(CodeProject).where(
                CodeProject.owner_id == owner_id, CodeProject.host == host, CodeProject.repo_path == repo_path
            )
        )
        return result.scalar_one_or_none()

    async def list_projects(self, owner_id: int, before_id: int | None, limit: int) -> list[CodeProject]:
        statement = select(CodeProject).where(CodeProject.owner_id == owner_id)
        if before_id is not None:
            statement = statement.where(CodeProject.id < before_id)
        result = await self._session.execute(statement.order_by(CodeProject.id.desc()).limit(limit))
        return list(result.scalars())

    async def count_projects(self, owner_id: int) -> int:
        return (await self._session.execute(
            select(func.count()).select_from(CodeProject).where(CodeProject.owner_id == owner_id)
        )).scalar_one()

    # --- index ---------------------------------------------------------------
    async def indexed_files(self, code_project_id: int) -> dict[str, CodeFile]:
        result = await self._session.execute(select(CodeFile).where(CodeFile.code_project_id == code_project_id))
        return {f.path: f for f in result.scalars()}

    async def add_file(self, **fields) -> CodeFile:
        return await self._add(CodeFile(**fields))

    async def delete_files(self, file_ids: list[int]) -> None:
        if file_ids:
            await self._session.execute(delete(CodeFile).where(CodeFile.id.in_(file_ids)))

    async def clear_file_derived(self, file_id: int) -> None:
        for model in (CodeSymbol, CodeEdge, CodeChunk):
            await self._session.execute(delete(model).where(model.file_id == file_id))

    async def add_all(self, rows: list) -> None:
        self._session.add_all(rows)
        await self._session.flush()

    async def clear_ref_edges(self, code_project_id: int) -> None:
        await self._session.execute(
            delete(CodeEdge).where(CodeEdge.code_project_id == code_project_id, CodeEdge.kind == "ref")
        )

    async def clear_import_edges(self, code_project_id: int) -> None:
        await self._session.execute(
            delete(CodeEdge).where(CodeEdge.code_project_id == code_project_id, CodeEdge.kind == "import")
        )

    async def all_symbol_names(self, code_project_id: int) -> set[str]:
        result = await self._session.execute(
            select(CodeSymbol.name).where(CodeSymbol.code_project_id == code_project_id).distinct()
        )
        return set(result.scalars())

    async def count_rows(self, model, code_project_id: int) -> int:
        return (await self._session.execute(
            select(func.count()).select_from(model).where(model.code_project_id == code_project_id)
        )).scalar_one()

    async def count_embedded(self, code_project_id: int) -> int:
        return (await self._session.execute(
            select(func.count()).select_from(CodeChunk).where(
                CodeChunk.code_project_id == code_project_id, CodeChunk.embedding.is_not(None)
            )
        )).scalar_one()

    async def unembedded_chunks(self, code_project_id: int, limit: int) -> list[CodeChunk]:
        result = await self._session.execute(
            select(CodeChunk)
            .where(CodeChunk.code_project_id == code_project_id, CodeChunk.embedding.is_(None))
            .order_by(CodeChunk.id).limit(limit)
        )
        return list(result.scalars())

    async def get_file(self, code_project_id: int, path: str) -> CodeFile | None:
        result = await self._session.execute(
            select(CodeFile).where(CodeFile.code_project_id == code_project_id, CodeFile.path == path)
        )
        return result.scalar_one_or_none()

    async def list_files(self, code_project_id: int) -> list[CodeFile]:
        result = await self._session.execute(
            select(CodeFile).where(CodeFile.code_project_id == code_project_id).order_by(CodeFile.path)
        )
        return list(result.scalars())

    async def language_stats(self, code_project_id: int) -> list[tuple[str | None, int, int]]:
        result = await self._session.execute(
            select(CodeFile.language, func.count(), func.coalesce(func.sum(CodeFile.line_count), 0))
            .where(CodeFile.code_project_id == code_project_id)
            .group_by(CodeFile.language).order_by(func.sum(CodeFile.line_count).desc())
        )
        return [(r[0], r[1], int(r[2])) for r in result.all()]

    async def search_chunks_text(self, code_project_id: int, query: str, limit: int) -> list[CodeChunk]:
        tsq = func.websearch_to_tsquery("simple", query)
        result = await self._session.execute(
            select(CodeChunk)
            .where(CodeChunk.code_project_id == code_project_id, CodeChunk.search_tsv.op("@@")(tsq))
            .order_by(func.ts_rank(CodeChunk.search_tsv, tsq).desc(), CodeChunk.id)
            .limit(limit)
        )
        return list(result.scalars())

    async def search_chunks_vector(
        self, code_project_id: int, embedding: list[float], limit: int, max_distance: float
    ) -> list[tuple[CodeChunk, float]]:
        await self._session.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))
        distance = CodeChunk.embedding.cosine_distance(embedding)
        result = await self._session.execute(
            select(CodeChunk, distance.label("distance"))
            .where(CodeChunk.code_project_id == code_project_id, CodeChunk.embedding.is_not(None))
            .order_by(distance).limit(limit)
        )
        return [(c, float(d)) for c, d in result.all() if d is not None and d <= max_distance]

    async def find_symbols(
        self, code_project_id: int, name: str, kind: str | None, limit: int
    ) -> list[tuple[CodeSymbol, str]]:
        like = _escape_like(name)
        statement = (
            select(CodeSymbol, CodeFile.path)
            .join(CodeFile, CodeFile.id == CodeSymbol.file_id)
            .where(
                CodeSymbol.code_project_id == code_project_id,
                or_(CodeSymbol.name == name, CodeSymbol.qualname == name,
                    CodeSymbol.name.ilike(f"{like}%", escape="\\")),
            )
        )
        if kind:
            statement = statement.where(CodeSymbol.kind == kind)
        exact = (CodeSymbol.name == name).desc()
        result = await self._session.execute(statement.order_by(exact, CodeSymbol.name, CodeFile.path).limit(limit))
        return [(s, p) for s, p in result.all()]

    async def file_symbols(self, file_id: int) -> list[CodeSymbol]:
        result = await self._session.execute(
            select(CodeSymbol).where(CodeSymbol.file_id == file_id).order_by(CodeSymbol.line)
        )
        return list(result.scalars())

    async def references(self, code_project_id: int, name: str, limit: int) -> list[tuple[CodeEdge, str]]:
        result = await self._session.execute(
            select(CodeEdge, CodeFile.path)
            .join(CodeFile, CodeFile.id == CodeEdge.file_id)
            .where(CodeEdge.code_project_id == code_project_id, CodeEdge.kind == "ref", CodeEdge.name == name)
            .order_by(CodeFile.path, CodeEdge.line).limit(limit)
        )
        return [(e, p) for e, p in result.all()]

    async def imports_of(self, file_id: int) -> list[tuple[CodeEdge, str | None]]:
        from sqlalchemy.orm import aliased

        target = aliased(CodeFile)
        result = await self._session.execute(
            select(CodeEdge, target.path)
            .outerjoin(target, target.id == CodeEdge.target_file_id)
            .where(CodeEdge.file_id == file_id, CodeEdge.kind == "import").order_by(CodeEdge.line)
        )
        return [(e, p) for e, p in result.all()]

    async def importers_of(self, file_id: int, limit: int) -> list[tuple[CodeEdge, str]]:
        result = await self._session.execute(
            select(CodeEdge, CodeFile.path)
            .join(CodeFile, CodeFile.id == CodeEdge.file_id)
            .where(CodeEdge.target_file_id == file_id, CodeEdge.kind == "import")
            .order_by(CodeFile.path).limit(limit)
        )
        return [(e, p) for e, p in result.all()]

    async def import_hubs(self, code_project_id: int, limit: int) -> list[tuple[str, int]]:
        result = await self._session.execute(
            select(CodeFile.path, func.count(CodeEdge.id))
            .join(CodeEdge, CodeEdge.target_file_id == CodeFile.id)
            .where(CodeFile.code_project_id == code_project_id, CodeEdge.kind == "import")
            .group_by(CodeFile.path).order_by(func.count(CodeEdge.id).desc(), CodeFile.path).limit(limit)
        )
        return [(p, int(n)) for p, n in result.all()]

    # --- tasks ---------------------------------------------------------------
    async def add_task(self, **fields) -> CodeTask:
        return await self._add(CodeTask(**fields))

    async def get_task(self, task_id: int, owner_id: int) -> CodeTask | None:
        result = await self._session.execute(
            select(CodeTask).where(CodeTask.id == task_id, CodeTask.owner_id == owner_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_task_unscoped(self, task_id: int) -> CodeTask | None:
        return await self._session.get(CodeTask, task_id, populate_existing=True)

    async def get_task_by_run(self, run_id: int) -> CodeTask | None:
        result = await self._session.execute(
            select(CodeTask).where(CodeTask.run_id == run_id).execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def list_tasks(
        self, owner_id: int, code_project_id: int | None, before_id: int | None, limit: int
    ) -> list[CodeTask]:
        statement = select(CodeTask).where(CodeTask.owner_id == owner_id)
        if code_project_id is not None:
            statement = statement.where(CodeTask.code_project_id == code_project_id)
        if before_id is not None:
            statement = statement.where(CodeTask.id < before_id)
        result = await self._session.execute(statement.order_by(CodeTask.id.desc()).limit(limit))
        return list(result.scalars())

    async def count_live_tasks(self, owner_id: int) -> int:
        return (await self._session.execute(
            select(func.count()).select_from(CodeTask).where(
                CodeTask.owner_id == owner_id, CodeTask.status.in_(LIVE_TASK_STATUSES)
            )
        )).scalar_one()

    async def live_tasks_of_project(self, code_project_id: int, exclude_task_id: int) -> list[CodeTask]:
        result = await self._session.execute(
            select(CodeTask).where(
                CodeTask.code_project_id == code_project_id, CodeTask.id != exclude_task_id,
                CodeTask.status.in_(LIVE_TASK_STATUSES),
            )
        )
        return list(result.scalars())

    async def live_task_count_for_project(self, code_project_id: int) -> int:
        return (await self._session.execute(
            select(func.count()).select_from(CodeTask).where(
                CodeTask.code_project_id == code_project_id, CodeTask.status.in_(LIVE_TASK_STATUSES)
            )
        )).scalar_one()

    # --- reviews / commands ----------------------------------------------------
    async def add_review(self, **fields) -> CodeReview:
        return await self._add(CodeReview(**fields))

    async def list_reviews(self, task_id: int, limit: int = 20) -> list[CodeReview]:
        result = await self._session.execute(
            select(CodeReview).where(CodeReview.task_id == task_id).order_by(CodeReview.id.desc()).limit(limit)
        )
        return list(result.scalars())

    async def latest_review(self, task_id: int) -> CodeReview | None:
        rows = await self.list_reviews(task_id, 1)
        return rows[0] if rows else None

    async def add_command(self, **fields) -> CodeCommand:
        return await self._add(CodeCommand(**fields))

    async def list_commands(self, task_id: int, limit: int = 30) -> list[CodeCommand]:
        result = await self._session.execute(
            select(CodeCommand).where(CodeCommand.task_id == task_id).order_by(CodeCommand.id.desc()).limit(limit)
        )
        return list(result.scalars())
