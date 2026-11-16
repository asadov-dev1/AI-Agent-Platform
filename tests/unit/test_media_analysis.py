"""Media pipeline against real ffmpeg with fake providers (no network)."""
import shutil
import subprocess

import pytest

from app.clients.media.base import Transcript, TranscriptSegment
from app.core.config import get_settings
from app.core.exceptions import ValidationAppError
from app.media.analysis import MediaAnalyzer, format_time
from app.services.file_inspection import inspect_upload, media_kind

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


class FakeSTT:
    async def transcribe(self, audio, filename, content_type, language=None):
        assert audio[:3] in (b"ID3", b"\xff\xfb") or audio[:2] == b"\xff\xf3"
        return Transcript("hello world", "en", 2.0, [TranscriptSegment(0.0, 1.0, "hello world")])


class FakeVision:
    def __init__(self):
        self.calls = 0

    async def describe(self, images, prompt):
        self.calls += 1
        assert images and images[0].data
        return "a test pattern"


class FakeLLM:
    async def complete(self, messages, **kw):
        assert "untrusted" in messages[0]["content"]
        return "summary text", None


def _make(tmp_path, args, name):
    out = tmp_path / name
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args, str(out)], check=True)
    return out.read_bytes()


@pytest.fixture
def analyzer():
    vision = FakeVision()
    return MediaAnalyzer(get_settings(), FakeSTT(), vision, FakeLLM()), vision


async def test_audio_is_transcribed_and_summarised(tmp_path, analyzer):
    data = _make(tmp_path, ["-f", "lavfi", "-i", "sine=frequency=440:duration=2"], "a.wav")
    result = await analyzer[0].analyze("audio", data)
    assert result.kind == "audio" and result.segments[0]["text"] == "hello world"
    assert "summary text" in result.text and "[00:00-00:01] hello world" in result.text


async def test_video_gets_frames_and_timestamps(tmp_path, analyzer):
    data = _make(
        tmp_path,
        ["-f", "lavfi", "-i", "testsrc=duration=12:size=160x120:rate=5",
         "-f", "lavfi", "-i", "sine=duration=12", "-shortest", "-pix_fmt", "yuv420p"],
        "v.mp4",
    )
    result = await analyzer[0].analyze("video", data)
    assert result.kind == "video" and len(result.frames) == 3 and analyzer[1].calls == 3
    assert result.frames[0]["t"] == 2.0 and "Frame descriptions" in result.text


async def test_garbage_media_is_rejected(analyzer):
    with pytest.raises(ValidationAppError):
        await analyzer[0].analyze("audio", b"ID3" + b"\x00" * 64)


def test_inspection_and_helpers():
    assert media_kind("audio/mpeg") == "audio" and media_kind("application/pdf") is None
    assert inspect_upload("a.wav", b"RIFF\x00\x00\x00\x00WAVEfmt ").content_type == "audio/wav"
    assert format_time(3725) == "1:02:05"
