"""Project file API: upload, processing job, download, authorization."""
from sqlalchemy import select

from app.core.config import get_settings
from app.domain.audit.models import AuditLog
from app.domain.conversations.models import Outbox
from app.domain.files.models import ProjectFile
from app.domain.jobs.models import BackgroundJob
from app.domain.workspaces.models import ProjectMember
from app.workers.jobs import run_job
from tests.platform_helpers import create_project, register_and_login, user_id_of
from tests.unit.test_file_inspection_and_storage import PNG, minimal_pdf


def _upload(name: str, data: bytes, content_type: str = "application/octet-stream"):
    return {"file": (name, data, content_type)}


async def test_upload_process_download_delete_round_trip(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "files_owner")
    project_id = await create_project(client, headers)

    # The client lies about the content type; the server decides.
    response = await client.post(
        f"/api/v1/projects/{project_id}/files",
        files=_upload("../../notes.md", b"# Title\nthe launch code word is marmalade", "image/png"),
        headers=headers,
    )
    assert response.status_code == 201, response.text
    file = response.json()
    assert file["filename"] == "notes.md"
    assert file["content_type"] == "text/markdown"
    assert file["status"] == "uploaded" and file["has_text"] is False
    assert "storage_key" not in file

    # Accepted work is durable: a job and its outbox row exist.
    job = (await session.execute(select(BackgroundJob))).scalar_one()
    assert job.job_type == "file_process" and job.status == "queued"
    outbox = (await session.execute(select(Outbox).where(Outbox.job_id == job.id))).scalar_one()
    assert outbox.task_type == "job" and {k: v for k, v in outbox.payload.items() if k != "traceparent"} == {"job_id": job.id}  # traceparent: Phase 15 trace propagation

    assert await run_job(job.id) == "completed"
    assert await run_job(job.id) == "skipped"  # duplicate delivery is a no-op

    ready = (await client.get(f"/api/v1/files/{file['id']}", headers=headers)).json()
    assert ready["status"] == "ready" and ready["has_text"] is True
    text = (await client.get(f"/api/v1/files/{file['id']}/text", headers=headers)).json()
    assert "marmalade" in text["text"] and text["truncated"] is False

    download = await client.get(f"/api/v1/files/{file['id']}/content", headers=headers)
    assert download.status_code == 200
    assert download.content == b"# Title\nthe launch code word is marmalade"
    assert download.headers["content-type"] == "application/octet-stream"
    assert download.headers["content-disposition"].startswith('attachment; filename="notes.md"')
    assert download.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in download.headers["content-security-policy"]

    listed = await client.get(f"/api/v1/projects/{project_id}/files", headers=headers)
    assert [f["id"] for f in listed.json()] == [file["id"]]

    stored = (await session.execute(select(ProjectFile))).scalar_one()
    storage_path = f"{get_settings().file_storage_root}/{stored.storage_key}"
    import os

    assert os.path.exists(storage_path)
    assert (await client.delete(f"/api/v1/files/{file['id']}", headers=headers)).status_code == 204
    assert not os.path.exists(storage_path)
    assert (await client.get(f"/api/v1/files/{file['id']}", headers=headers)).status_code == 404

    session.expire_all()
    actions = (await session.execute(select(AuditLog.action))).scalars().all()
    assert "file.upload" in actions and "file.delete" in actions


async def test_pdf_is_extracted_and_images_need_no_processing(independent_session_client, independent_session, monkeypatch):
    # With no vision provider configured an image is stored as-is (with one,
    # it is analysed by the media job: see tests/api/test_media.py).
    monkeypatch.setattr(get_settings(), "vision_model", "")
    client = independent_session_client
    headers = await register_and_login(client, "files_pdf")
    project_id = await create_project(client, headers)

    pdf = await client.post(
        f"/api/v1/projects/{project_id}/files", files=_upload("doc.pdf", minimal_pdf("Quarterly Zebra")), headers=headers
    )
    assert pdf.status_code == 201
    image = await client.post(
        f"/api/v1/projects/{project_id}/files", files=_upload("pic.png", PNG), headers=headers
    )
    assert image.status_code == 201 and image.json()["status"] == "ready"

    jobs = (await independent_session.execute(select(BackgroundJob))).scalars().all()
    assert len(jobs) == 1  # only the PDF needs text extraction
    assert await run_job(jobs[0].id) == "completed"
    text = (await client.get(f"/api/v1/files/{pdf.json()['id']}/text", headers=headers)).json()
    assert "Quarterly Zebra" in text["text"]


async def test_unparseable_pdf_fails_the_file_and_notifies_the_owner(independent_session_client, independent_session):
    client = independent_session_client
    headers = await register_and_login(client, "files_badpdf")
    project_id = await create_project(client, headers)
    response = await client.post(
        f"/api/v1/projects/{project_id}/files",
        files=_upload("broken.pdf", b"%PDF-1.4\nnot really a pdf"),
        headers=headers,
    )
    assert response.status_code == 201
    job = (await independent_session.execute(select(BackgroundJob))).scalar_one()
    # The handler recorded the failure on the file; the job itself ran fine.
    assert await run_job(job.id) == "completed"

    file = (await client.get(f"/api/v1/files/{response.json()['id']}", headers=headers)).json()
    assert file["status"] == "failed" and "could not be parsed" in file["error"]
    notifications = (await client.get("/api/v1/notifications", headers=headers)).json()
    assert notifications[0]["kind"] == "file.failed"
    assert notifications[0]["resource_id"] == file["id"]


async def test_rejected_uploads(client, monkeypatch):
    headers = await register_and_login(client, "files_reject")
    project_id = await create_project(client, headers)
    url = f"/api/v1/projects/{project_id}/files"

    spoofed = await client.post(url, files=_upload("notes.txt", minimal_pdf()), headers=headers)
    assert spoofed.status_code == 415 and spoofed.json()["error"] == "unsupported_media_type"
    assert (await client.post(url, files=_upload("x.exe", b"MZ\x90"), headers=headers)).status_code == 415
    assert (await client.post(url, files=_upload("empty.txt", b""), headers=headers)).status_code == 422
    assert (await client.post(url, headers=headers)).status_code == 422  # no file part

    monkeypatch.setattr(get_settings(), "max_upload_bytes", 10)
    too_big = await client.post(url, files=_upload("big.txt", b"x" * 11), headers=headers)
    assert too_big.status_code == 413

    monkeypatch.setattr(get_settings(), "max_upload_bytes", 1000)
    monkeypatch.setattr(get_settings(), "max_files_per_project", 1)
    assert (await client.post(url, files=_upload("a.txt", b"a"), headers=headers)).status_code == 201
    assert (await client.post(url, files=_upload("b.txt", b"b"), headers=headers)).status_code == 409

    assert (await client.get(f"/api/v1/projects/{project_id}/files", headers=headers)).json()[0][
        "filename"
    ] == "a.txt"


async def test_upload_route_accepts_bodies_above_the_global_limit_but_other_routes_do_not(client):
    settings = get_settings()
    headers = await register_and_login(client, "files_bodylimit")
    project_id = await create_project(client, headers)
    payload = b"a" * (settings.max_request_body_bytes + 1000)
    assert len(payload) < settings.max_upload_bytes

    upload = await client.post(
        f"/api/v1/projects/{project_id}/files", files=_upload("big.txt", payload), headers=headers
    )
    assert upload.status_code == 201

    # The override is anchored to the upload route only.
    other = await client.post(
        f"/api/v1/projects/{project_id}/files/extra", content=payload, headers=headers
    )
    assert other.status_code == 413
    memories = await client.post("/api/v1/memories", content=payload, headers=headers)
    assert memories.status_code == 413


async def test_files_are_invisible_to_non_members(client):
    owner = await register_and_login(client, "files_idor_owner")
    stranger = await register_and_login(client, "files_idor_stranger")
    project_id = await create_project(client, owner)
    file_id = (
        await client.post(
            f"/api/v1/projects/{project_id}/files", files=_upload("secret.txt", b"top secret"), headers=owner
        )
    ).json()["id"]

    for path in (f"/api/v1/files/{file_id}", f"/api/v1/files/{file_id}/content", f"/api/v1/files/{file_id}/text"):
        assert (await client.get(path, headers=stranger)).status_code == 404, path
    assert (await client.delete(f"/api/v1/files/{file_id}", headers=stranger)).status_code == 404
    assert (await client.get(f"/api/v1/projects/{project_id}/files", headers=stranger)).status_code == 404
    assert (
        await client.post(
            f"/api/v1/projects/{project_id}/files", files=_upload("x.txt", b"x"), headers=stranger
        )
    ).status_code == 404
    assert (await client.get(f"/api/v1/files/{file_id}")).status_code in (401, 403)
    # Still there for the owner.
    assert (await client.get(f"/api/v1/files/{file_id}", headers=owner)).status_code == 200


async def test_project_roles_govern_upload_and_delete(client, db_session):
    owner = await register_and_login(client, "files_role_owner")
    viewer = await register_and_login(client, "files_role_viewer")
    member = await register_and_login(client, "files_role_member")
    project_id = await create_project(client, owner)
    db_session.add_all(
        [
            ProjectMember(project_id=project_id, user_id=await user_id_of(client, viewer), role="viewer"),
            ProjectMember(project_id=project_id, user_id=await user_id_of(client, member), role="member"),
        ]
    )
    await db_session.commit()
    url = f"/api/v1/projects/{project_id}/files"

    owner_file = (await client.post(url, files=_upload("o.txt", b"o"), headers=owner)).json()["id"]
    # Viewer: read yes, write no.
    assert (await client.get(f"/api/v1/files/{owner_file}/content", headers=viewer)).status_code == 200
    assert (await client.post(url, files=_upload("v.txt", b"v"), headers=viewer)).status_code == 403
    assert (await client.delete(f"/api/v1/files/{owner_file}", headers=viewer)).status_code == 403
    # Member: may upload and delete their own upload, not someone else's.
    member_file = (await client.post(url, files=_upload("m.txt", b"m"), headers=member)).json()["id"]
    assert (await client.delete(f"/api/v1/files/{owner_file}", headers=member)).status_code == 403
    assert (await client.delete(f"/api/v1/files/{member_file}", headers=member)).status_code == 204
    # Owner may delete anything.
    assert (await client.delete(f"/api/v1/files/{owner_file}", headers=owner)).status_code == 204


async def test_out_of_range_ids_are_422(client):
    headers = await register_and_login(client, "files_ids")
    assert (await client.get("/api/v1/files/0", headers=headers)).status_code == 422
    assert (await client.get(f"/api/v1/files/{2**31}", headers=headers)).status_code == 422
