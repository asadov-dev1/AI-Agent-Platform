"""File type detection, filename sanitizing, text extraction, storage keys."""
import pytest

from app.core.exceptions import UnsupportedMediaTypeError, ValidationAppError
from app.services.file_inspection import (
    extract_text,
    inspect_upload,
    is_text_extractable,
    sanitize_filename,
)
from app.services.file_storage import FileStorageError, LocalFileStorage

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def minimal_pdf(text: str = "Hello PDF World") -> bytes:
    """A small, valid single-page PDF containing ``text``."""
    stream = f"BT /F1 24 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode() + b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("report.txt", "report.txt"),
        ("../../etc/passwd.txt", "passwd.txt"),
        ("C:\\Users\\me\\notes.md", "notes.md"),
        ("  spaced   name .txt ", "spaced name .txt"),
        ('bad<>:"|?*name.txt', "badname.txt"),
        ("nul\x00byte\x1f.txt", "nulbyte.txt"),
    ],
)
def test_sanitize_filename(raw, expected):
    assert sanitize_filename(raw) == expected


@pytest.mark.parametrize("raw", ["", None, "...", "/", "   "])
def test_sanitize_filename_rejects_empty(raw):
    with pytest.raises(ValidationAppError):
        sanitize_filename(raw)


def test_long_filename_keeps_its_extension():
    name = sanitize_filename("a" * 400 + ".md")
    assert len(name) == 255 and name.endswith(".md")


def test_type_is_decided_by_content_not_by_the_client():
    assert inspect_upload("notes.md", b"# hi").content_type == "text/markdown"
    assert inspect_upload("data.json", b'{"a": 1}').content_type == "application/json"
    assert inspect_upload("doc.pdf", minimal_pdf()).content_type == "application/pdf"
    assert inspect_upload("pic.png", PNG).content_type == "image/png"
    assert inspect_upload("pic.JPG", b"\xff\xd8\xff\xe0rest").content_type == "image/jpeg"


@pytest.mark.parametrize(
    "name, data",
    [
        ("notes.txt", minimal_pdf()),  # PDF disguised as text
        ("doc.pdf", b"just some text"),  # text disguised as PDF
        ("pic.png", b"\xff\xd8\xff\xe0jpeg"),  # JPEG named .png
        ("tool.exe", b"MZ\x90\x00\x03"),  # executable
        ("archive.zip", b"PK\x03\x04data"),
        ("noext", b"plain text"),  # no allow-listed extension
        ("binary.txt", b"abc\x00def"),  # NUL byte: not text
        ("latin.txt", b"caf\xe9"),  # not valid UTF-8
        ("page.svg", b"<svg onload=alert(1)>"),
    ],
)
def test_disallowed_or_mismatched_uploads_are_rejected(name, data):
    with pytest.raises(UnsupportedMediaTypeError):
        inspect_upload(name, data)


def test_empty_upload_is_rejected():
    with pytest.raises(ValidationAppError):
        inspect_upload("empty.txt", b"")


def test_text_extraction_is_bounded():
    assert extract_text("text/plain", b"abcdefgh", 3) == "abc"
    assert extract_text("image/png", PNG, 100) is None
    assert is_text_extractable("application/pdf") and not is_text_extractable("image/png")


def test_pdf_text_is_extracted():
    assert "Hello PDF World" in extract_text("application/pdf", minimal_pdf(), 1000)


def test_malformed_pdf_raises_value_error_not_a_parser_exception():
    with pytest.raises(ValueError):
        extract_text("application/pdf", b"%PDF-1.4\ngarbage that is not a pdf", 1000)


async def test_local_storage_round_trip_and_permissions(tmp_path):
    storage = LocalFileStorage(str(tmp_path))
    key = storage.new_key()
    await storage.write(key, b"payload")
    assert await storage.read(key) == b"payload"
    assert (tmp_path / key).stat().st_mode & 0o777 == 0o600
    await storage.delete(key)
    await storage.delete(key)  # idempotent
    with pytest.raises(FileStorageError):
        await storage.read(key)


@pytest.mark.parametrize(
    "key", ["../../etc/passwd", "/etc/passwd", "ab/cd/../../x", "ab/cd/short", "", "AB/CD/" + "f" * 32]
)
async def test_storage_rejects_any_key_it_did_not_generate(tmp_path, key):
    storage = LocalFileStorage(str(tmp_path))
    for operation in (storage.read(key), storage.write(key, b"x"), storage.delete(key)):
        with pytest.raises(FileStorageError):
            await operation


async def test_storage_never_overwrites_an_existing_key(tmp_path):
    storage = LocalFileStorage(str(tmp_path))
    key = storage.new_key()
    await storage.write(key, b"first")
    (tmp_path / key).with_suffix(".part").write_bytes(b"stale")
    with pytest.raises(FileStorageError):
        await storage.write(key, b"second")
    assert await storage.read(key) == b"first"


def test_storage_root_must_be_absolute():
    with pytest.raises(ValueError):
        LocalFileStorage("relative/path")
