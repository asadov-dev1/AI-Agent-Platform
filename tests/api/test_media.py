"""Multimodal API: upload -> media job -> text for chat/memory, voice
endpoints, privacy controls, limits. Providers are faked at the
``build_analyzer`` seam; ffmpeg decoding is real."""
import subprocess

from sqlalchemy import select

from app.clients.media.base import Transcript, TranscriptSegment
from app.core.config import get_settings
from app.domain.jobs.models import BackgroundJob
from app.media.analysis import MediaAnalyzer
from app.services import media_service
from app.workers import job_handlers  # noqa: F401
from app.workers.jobs import run_job
from tests.platform_helpers import create_project, register_and_login


class _STT:
    async def transcribe(self, audio, filename, content_type, language=None):
        return Transcript("the code word is marmalade", "en", 2.0,
                          [TranscriptSegment(0.0, 2.0, "the code word is marmalade")])


class _LLM:
    async def complete(self, messages, **kw):
        return "A short note about marmalade.", None


def _wav(tmp_path) -> bytes:
    out = tmp_path / "a.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=duration=2", str(out)], check=True)
    return out.read_bytes()


def _enable(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "stt_api_key", "k")
    monkeypatch.setattr(s, "tts_api_key", "k")
    monkeypatch.setattr(
        media_service, "build_analyzer", lambda settings: MediaAnalyzer(settings, _STT(), None, _LLM())
    )
    from app.workers.job_handlers import media_processing
    monkeypatch.setattr(media_processing, "build_analyzer", media_service.build_analyzer)


async def test_audio_upload_is_analysed_and_isolated(independent_session_client, independent_session, monkeypatch, tmp_path):
    client = independent_session_client
    _enable(monkeypatch)
    h = await register_and_login(client, "media_a")
    other = await register_and_login(client, "media_b")
    project_id = await create_project(client, h)

    caps = (await client.get("/api/v1/media/capabilities", headers=h)).json()
    assert caps["speech_to_text"] and caps["text_to_speech"]

    r = await client.post(f"/api/v1/projects/{project_id}/files", headers=h,
                          files={"file": ("memo.wav", _wav(tmp_path), "audio/wav")})
    assert r.status_code == 201, r.text
    file_id = r.json()["id"]
    job = (await independent_session.execute(select(BackgroundJob))).scalar_one()
    assert job.job_type == "media_process"
    assert await run_job(job.id) == "completed"

    text = (await client.get(f"/api/v1/files/{file_id}/text", headers=h)).json()["text"]
    assert "marmalade" in text and "[00:00-00:02]" in text and "short note" in text
    asset = (await client.get(f"/api/v1/media/files/{file_id}", headers=h)).json()
    assert asset["kind"] == "audio" and asset["status"] == "ready" and asset["segments"]

    # Another user can neither read the analysis nor ask about the file.
    assert (await client.get(f"/api/v1/media/files/{file_id}", headers=other)).status_code == 404
    ask = await client.post(f"/api/v1/media/files/{file_id}/ask", headers=other, json={"question": "x"})
    assert ask.status_code == 404


async def test_privacy_opt_out_skips_provider(independent_session_client, independent_session, monkeypatch, tmp_path):
    client = independent_session_client
    _enable(monkeypatch)
    h = await register_and_login(client, "media_p")
    project_id = await create_project(client, h)
    put = await client.put("/api/v1/media/preferences", headers=h, json={
        "allow_external_processing": False, "delete_source_after_processing": False})
    assert put.status_code == 200 and put.json()["allow_external_processing"] is False
    r = await client.post(f"/api/v1/projects/{project_id}/files", headers=h,
                          files={"file": ("memo.wav", _wav(tmp_path), "audio/wav")})
    assert r.status_code == 201 and r.json()["status"] == "ready"
    asset = (await client.get(f"/api/v1/media/files/{r.json()['id']}", headers=h)).json()
    assert asset["status"] == "skipped"
    voice = await client.post("/api/v1/media/speak", headers=h, json={"text": "hi"})
    assert voice.status_code == 403


async def test_voice_endpoints_and_limits(independent_session_client, monkeypatch, tmp_path):
    client = independent_session_client
    h = await register_and_login(client, "media_v")
    project_id = await create_project(client, h)
    # Without providers: audio uploads are refused up front, never left stuck.
    r = await client.post(f"/api/v1/projects/{project_id}/files", headers=h,
                          files={"file": ("m.wav", _wav(tmp_path), "audio/wav")})
    assert r.status_code == 422
    assert (await client.post("/api/v1/media/speak", headers=h, json={"text": "hi"})).status_code == 422

    _enable(monkeypatch)
    ok = await client.post("/api/v1/media/transcribe", headers=h,
                           files={"audio": ("c.wav", _wav(tmp_path), "audio/wav")})
    assert ok.status_code == 200 and ok.json()["text"] == "the code word is marmalade"
    bad = await client.post("/api/v1/media/transcribe", headers=h,
                            files={"audio": ("c.wav", b"RIFF" + b"\x00" * 40, "audio/wav")})
    assert bad.status_code == 422
    monkeypatch.setattr(get_settings(), "media_max_voice_clip_bytes", 100)
    big = await client.post("/api/v1/media/transcribe", headers=h,
                            files={"audio": ("c.wav", _wav(tmp_path), "audio/wav")})
    assert big.status_code in (413, 422)
