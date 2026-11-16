"""Untrusted-media handling through ffmpeg / ffprobe.

Uploaded media is parsed by complex native decoders, so it never touches
the API event loop's process memory: every call is a subprocess that
runs in its own session, with a cleared environment, a fixed working
directory, address-space / CPU / output-size rlimits and a wall-clock
deadline (the whole process group is killed on expiry). Only the
``file`` protocol is allowed, so a crafted playlist cannot make ffmpeg
open network URLs (SSRF) or other local files by reference. Inputs and
outputs live in a caller-owned temporary directory.
"""
import asyncio
import json
import os
import resource
import signal
from dataclasses import dataclass
from pathlib import Path

from app.core.config import Settings
from app.core.exceptions import ValidationAppError
from app.core.logging import get_logger

logger = get_logger(__name__)

_MAX_OUTPUT_BYTES = 64 * 1024 * 1024


class MediaToolError(ValidationAppError):
    """The media could not be decoded (malformed, unsupported, too long)."""


@dataclass(frozen=True)
class MediaInfo:
    duration: float
    has_audio: bool
    has_video: bool


def _limits(memory: int, cpu_seconds: int):
    def apply() -> None:
        os.setsid()
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
        resource.setrlimit(resource.RLIMIT_FSIZE, (_MAX_OUTPUT_BYTES, _MAX_OUTPUT_BYTES))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    return apply


async def _run(settings: Settings, args: list[str], workdir: Path) -> bytes:
    timeout = settings.media_ffmpeg_timeout_seconds
    process = await asyncio.create_subprocess_exec(
        *args,
        cwd=str(workdir),
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        preexec_fn=_limits(settings.media_ffmpeg_memory_bytes, int(timeout) + 5),
    )
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except (TimeoutError, asyncio.CancelledError):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await process.wait()
        raise MediaToolError("Media processing timed out") from None
    if process.returncode != 0:
        raise MediaToolError("The media file could not be decoded")
    return stdout


_COMMON_IN = ["-hide_banner", "-nostdin", "-protocol_whitelist", "file"]


async def probe(settings: Settings, source: Path, workdir: Path) -> MediaInfo:
    out = await _run(
        settings,
        ["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-print_format", "json",
         "-show_format", "-show_streams", str(source)],
        workdir,
    )
    try:
        data = json.loads(out)
        streams = data.get("streams") or []
        duration = float((data.get("format") or {}).get("duration") or 0)
    except (ValueError, TypeError, AttributeError) as exc:
        raise MediaToolError("The media file could not be decoded") from exc
    # Attached cover art is reported as a video stream; it is not video.
    has_video = any(
        s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")
        for s in streams
    )
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    if duration <= 0 or not (has_video or has_audio):
        raise MediaToolError("The file contains no playable audio or video")
    return MediaInfo(duration=duration, has_audio=has_audio, has_video=has_video)


async def extract_audio(
    settings: Settings, source: Path, dest: Path, workdir: Path, max_seconds: float
) -> None:
    """Mono 16 kHz MP3 (~6 KB/s): small enough for provider upload limits
    and a re-encode, so the provider never receives the raw upload."""
    await _run(
        settings,
        ["ffmpeg", *_COMMON_IN, "-y", "-i", str(source), "-vn", "-sn", "-dn",
         "-t", f"{max_seconds:.0f}", "-ac", "1", "-ar", "16000",
         "-c:a", "libmp3lame", "-b:a", "48k", "-threads", "2", str(dest)],
        workdir,
    )
    if not dest.exists() or dest.stat().st_size == 0:
        raise MediaToolError("No audio could be extracted")


async def extract_frames(
    settings: Settings, source: Path, outdir: Path, duration: float, count: int
) -> list[tuple[float, Path]]:
    """``count`` JPEG frames evenly spread over the video; returns
    (timestamp seconds, path). Frame i is taken at (i + 0.5) * duration / count."""
    fps = count / duration
    await _run(
        settings,
        ["ffmpeg", *_COMMON_IN, "-y", "-i", str(source), "-an", "-sn", "-dn",
         "-vf", f"fps={fps:.8f},scale='min(1024,iw)':-2", "-frames:v", str(count),
         "-q:v", "4", "-threads", "2", str(outdir / "frame_%03d.jpg")],
        outdir,
    )
    frames = sorted(outdir.glob("frame_*.jpg"))
    step = duration / count
    return [((i + 0.5) * step, path) for i, path in enumerate(frames)]


async def extract_frame_at(
    settings: Settings, source: Path, dest: Path, workdir: Path, timestamp: float
) -> None:
    await _run(
        settings,
        ["ffmpeg", *_COMMON_IN, "-y", "-ss", f"{timestamp:.3f}", "-i", str(source),
         "-an", "-sn", "-dn", "-frames:v", "1",
         "-vf", "scale='min(1024,iw)':-2", "-q:v", "3", str(dest)],
        workdir,
    )
    if not dest.exists() or dest.stat().st_size == 0:
        raise MediaToolError("No frame exists at that timestamp")
