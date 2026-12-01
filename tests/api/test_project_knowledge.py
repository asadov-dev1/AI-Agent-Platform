"""Project knowledge base: indexing on processing, project-scoped search,
cross-project isolation, retry of failed documents, prompt retrieval."""
from sqlalchemy import select

import app.workers.tasks  # noqa: F401  (registers job handlers)
from app.clients.embedding_client import EmbeddingClient
from app.domain.files.models import ProjectFileChunk
from app.domain.jobs.models import BackgroundJob
from app.services.project_knowledge_service import ProjectKnowledgeService, chunk_text
from app.workers.jobs import run_job
from tests.platform_helpers import create_project, register_and_login, user_id_of


async def _no_embedding(self, text):  # keyword-only: no provider in tests
    return None


async def _upload_and_process(client, session, headers, project_id, name, data):
    response = await client.post(
        f"/api/v1/projects/{project_id}/files", files={"file": (name, data, "text/plain")}, headers=headers
    )
    assert response.status_code == 201, response.text
    file_id = response.json()["id"]
    jobs = (await session.execute(select(BackgroundJob).where(BackgroundJob.status == "queued"))).scalars().all()
    for job in jobs:
        await run_job(job.id)
    return file_id


def test_chunk_text_bounds_and_overlap():
    text = ("Sentence number %d is here. " * 400) % tuple(range(400))
    chunks = chunk_text(text, 500, 100)
    assert len(chunks) > 1 and all(len(c) <= 500 for c in chunks)
    assert chunk_text("   ", 500, 100) == []


async def test_index_search_isolation_and_retrieval(independent_session_client, independent_session, monkeypatch):
    monkeypatch.setattr(EmbeddingClient, "embed", _no_embedding)
    client, session = independent_session_client, independent_session
    owner = await register_and_login(client, "kb_owner")
    stranger = await register_and_login(client, "kb_stranger")
    project_a = await create_project(client, owner)
    project_b = await create_project(client, owner)

    file_a = await _upload_and_process(
        client, session, owner, project_a, "a.txt", b"The quarterly budget for zephyrium mining is large."
    )
    await _upload_and_process(client, session, owner, project_b, "b.txt", b"zephyrium belongs to project B only")

    info = (await client.get(f"/api/v1/files/{file_a}", headers=owner)).json()
    assert info["status"] == "ready" and info["chunk_count"] == 1 and info["embedded_chunks"] == 0

    found = await client.get(f"/api/v1/projects/{project_a}/knowledge/search?q=zephyrium", headers=owner)
    assert found.status_code == 200, found.text
    results = found.json()["results"]
    assert [r["file_id"] for r in results] == [file_a] and results[0]["match"] == "keyword"

    # A non-member cannot search the project at all.
    denied = await client.get(f"/api/v1/projects/{project_a}/knowledge/search?q=zephyrium", headers=stranger)
    assert denied.status_code == 404

    # Prompt retrieval sees only the conversation's project.
    owner_id = await user_id_of(client, owner)
    hits = await ProjectKnowledgeService(session).retrieve_for_prompt(project_a, owner_id, "zephyrium budget")
    assert {h.file_id for h in hits} == {file_a}
    stranger_id = await user_id_of(client, stranger)
    assert await ProjectKnowledgeService(session).retrieve_for_prompt(project_a, stranger_id, "zephyrium") == []

    # Reindex: chunks are cleared and the file is not served until ready again.
    response = await client.post(f"/api/v1/files/{file_a}/reprocess", headers=owner)
    assert response.status_code == 200 and response.json()["status"] == "uploaded"
    assert (await client.post(f"/api/v1/files/{file_a}/reprocess", headers=owner)).status_code == 409
    empty = await client.get(f"/api/v1/projects/{project_a}/knowledge/search?q=zephyrium", headers=owner)
    assert empty.json()["results"] == []
    for job in (await session.execute(select(BackgroundJob).where(BackgroundJob.status == "queued"))).scalars():
        await run_job(job.id)
    again = await client.get(f"/api/v1/projects/{project_a}/knowledge/search?q=zephyrium", headers=owner)
    assert [r["file_id"] for r in again.json()["results"]] == [file_a]

    # Deleting the file removes its chunks.
    assert (await client.delete(f"/api/v1/files/{file_a}", headers=owner)).status_code == 204
    left = (await session.execute(select(ProjectFileChunk.project_id))).scalars().all()
    assert left == [project_b]
