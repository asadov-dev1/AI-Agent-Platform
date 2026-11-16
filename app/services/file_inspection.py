"""Decides what an uploaded file really is, and extracts its text.

The type is determined from the CONTENT (magic bytes / successful UTF-8
decoding). The client's filename and Content-Type header are never
trusted: the extension is only used to refuse names that contradict the
detected content, so a PDF cannot be stored as ``notes.txt`` (or the
other way round) and later served under a misleading name.

Only an explicit allow-list of types is accepted. Text extraction is
pure Python on bounded input; PDF parsing (the one parser of a complex
binary format here) additionally runs in the background worker under a
deadline, never in the request path.
"""
import io
import os
import re
import unicodedata
from dataclasses import dataclass

from app.core.exceptions import UnsupportedMediaTypeError, ValidationAppError

_TEXT_EXTENSIONS = {
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".json": "application/json",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".xml": "application/xml",
    ".html": "text/html",
    ".log": "text/plain",
    ".py": "text/x-python",
    ".js": "text/javascript",
    ".ts": "text/typescript",
    ".tsx": "text/typescript",
    ".jsx": "text/javascript",
    ".sql": "application/sql",
    ".sh": "text/x-shellscript",
    ".css": "text/css",
    ".toml": "application/toml",
    ".ini": "text/plain",
    ".rst": "text/plain",
}
_BINARY_SIGNATURES = (
    (b"%PDF-", "application/pdf", (".pdf",)),
    (b"\x89PNG\r\n\x1a\n", "image/png", (".png",)),
    (b"\xff\xd8\xff", "image/jpeg", (".jpg", ".jpeg")),
    (b"GIF87a", "image/gif", (".gif",)),
    (b"GIF89a", "image/gif", (".gif",)),
    (b"fLaC", "audio/flac", (".flac",)),
    (b"OggS", "audio/ogg", (".ogg", ".oga", ".opus")),
    (b"\x1a\x45\xdf\xa3", "video/webm", (".webm", ".mkv")),
    (b"ID3", "audio/mpeg", (".mp3",)),
)
_MP3_SYNC = (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2", b"\xff\xe3")
MEDIA_PREFIXES = ("image/", "audio/", "video/")


def media_kind(content_type: str) -> str | None:
    """"image" | "audio" | "video" for multimodal types, else None.
    (WebM/Ogg containers are reported as their declared kind here; the
    worker decides audio vs video from the probed streams.)"""
    for prefix in MEDIA_PREFIXES:
        if content_type.startswith(prefix):
            return prefix[:-1]
    return None


def _sniff_container(data: bytes) -> tuple[str, tuple[str, ...]] | None:
    """RIFF (wav / webp), ISO-BMFF (mp4 / m4a / mov) and bare MP3 frames,
    which have no single fixed-offset signature."""
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio/wav", (".wav",)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", (".webp",)
    if data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand == b"M4A ":
            return "audio/mp4", (".m4a",)
        if brand == b"qt  ":
            return "video/quicktime", (".mov",)
        return "video/mp4", (".mp4", ".m4v", ".m4a")
    if data[:2] in _MP3_SYNC:
        return "audio/mpeg", (".mp3",)
    return None
TEXT_EXTRACTABLE_PREFIXES = ("text/", "application/json", "application/yaml",
                             "application/xml", "application/sql", "application/toml")

_MAX_FILENAME_LENGTH = 255
_PDF_MAX_PAGES = 200


@dataclass(frozen=True)
class InspectedFile:
    filename: str
    content_type: str


def sanitize_filename(raw: str | None) -> str:
    """A display name that is safe to store, show and put in a
    Content-Disposition header. Never used as a filesystem path."""
    name = unicodedata.normalize("NFKC", raw or "")
    # Drop any directory part a client may send (both separators).
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ch.isprintable() and ch not in '<>:"|?*\x7f')
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name:
        raise ValidationAppError("A file name is required")
    if len(name) > _MAX_FILENAME_LENGTH:
        stem, ext = os.path.splitext(name)
        name = stem[: _MAX_FILENAME_LENGTH - len(ext)] + ext
    return name


def _looks_like_text(data: bytes) -> bool:
    if b"\x00" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def inspect_upload(raw_filename: str | None, data: bytes) -> InspectedFile:
    """Validates name + content and returns the stored name and the
    server-determined content type. Raises 415 for anything outside the
    allow-list or whose extension contradicts its content."""
    filename = sanitize_filename(raw_filename)
    extension = os.path.splitext(filename)[1].lower()
    if not data:
        raise ValidationAppError("The file is empty")

    for signature, content_type, extensions in _BINARY_SIGNATURES:
        if data.startswith(signature):
            if extension not in extensions:
                raise UnsupportedMediaTypeError(
                    f"File content is {content_type} but the name ends in "
                    f"'{extension or '(none)'}'"
                )
            return InspectedFile(filename, content_type)

    sniffed = _sniff_container(data)
    if sniffed is not None:
        content_type, extensions = sniffed
        if extension not in extensions:
            raise UnsupportedMediaTypeError(
                f"File content is {content_type} but the name ends in "
                f"'{extension or '(none)'}'"
            )
        return InspectedFile(filename, content_type)

    if extension in _TEXT_EXTENSIONS and _looks_like_text(data):
        return InspectedFile(filename, _TEXT_EXTENSIONS[extension])

    raise UnsupportedMediaTypeError(
        "Unsupported file type. Allowed: UTF-8 text formats "
        "(txt, md, csv, json, yaml, xml, html, source code), PDF, images "
        "(PNG, JPEG, WebP, GIF), audio (MP3, WAV, M4A, OGG, FLAC) and video (MP4, MOV, WebM)."
    )


def is_text_extractable(content_type: str) -> bool:
    return content_type == "application/pdf" or content_type.startswith(
        TEXT_EXTRACTABLE_PREFIXES
    )


def extract_text(content_type: str, data: bytes, max_chars: int) -> str | None:
    """Text of the file, truncated to ``max_chars``; None for types with
    no text (images). Raises ValueError on a malformed document."""
    if content_type == "application/pdf":
        return _extract_pdf_text(data, max_chars)
    if content_type.startswith(TEXT_EXTRACTABLE_PREFIXES):
        return data.decode("utf-8", errors="replace").replace("\x00", "")[:max_chars]
    return None


def _extract_pdf_text(data: bytes, max_chars: int) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ValueError("The PDF is encrypted")
        parts: list[str] = []
        total = 0
        for index, page in enumerate(reader.pages):
            if index >= _PDF_MAX_PAGES or total >= max_chars:
                break
            text = (page.extract_text() or "").replace("\x00", "")
            parts.append(text)
            total += len(text)
    except ValueError:
        raise
    except (PyPdfError, RecursionError, KeyError, TypeError, IndexError, OSError, AttributeError, AssertionError, ZeroDivisionError) as exc:
        # pypdf surfaces malformed documents through several exception
        # types; all of them mean the same thing to a caller.
        raise ValueError("The PDF could not be parsed") from exc
    return "\n".join(parts)[:max_chars]
