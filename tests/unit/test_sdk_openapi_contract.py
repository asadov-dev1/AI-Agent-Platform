"""The handwritten SDKs must only call operations the API really exposes.

SDK models are not generated, so drift is caught here: every (method, path)
the Python sync/async clients, the TypeScript client and the session-auth
management client use must exist in the app's OpenAPI document; the
API-key SDK calls must additionally be in the public document served to
developers (/api/v1/developer/openapi.json), i.e. callable with an API key.
"""
import re
from pathlib import Path

import pytest

from app.api.routes.developer import build_public_openapi
from app.main import app

ROOT = Path(__file__).resolve().parents[2]
PY = ROOT / "sdks" / "python" / "aiagent_platform"
TS = ROOT / "sdks" / "typescript" / "src" / "client.ts"
_CALL = re.compile(r"""["'`](GET|POST|PUT|PATCH|DELETE)["'`]\s*,\s*f?["'`](/api/v1/[^"'`]*)["'`]""")
_STREAM = re.compile(r"""stream(?:_sse|Sse)\(\s*f?["'`](/api/v1/[^"'`]*)["'`]""")


def _norm(p: str) -> str:
    p = p.split("?")[0]
    return re.sub(r"\$?\{[^}]*\}", "{}", p)


def _calls(path: Path) -> set[tuple[str, str]]:
    src = path.read_text()
    return {(m.group(1), _norm(m.group(2))) for m in _CALL.finditer(src)}


def _streams(path: Path) -> set[str]:
    return {_norm(m.group(1)) for m in _STREAM.finditer(path.read_text())}


def _ops(doc: dict) -> set[tuple[str, str]]:
    return {(m.upper(), _norm(p)) for p, item in doc["paths"].items() for m in item
            if m.upper() in {"GET", "POST", "PUT", "PATCH", "DELETE"}}


FULL = app.openapi()
PUBLIC = build_public_openapi(FULL)
API_KEY_SOURCES = [PY / "client.py", PY / "async_client.py", TS]


@pytest.mark.parametrize("src", API_KEY_SOURCES, ids=lambda p: p.name)
def test_api_key_sdk_calls_exist_in_the_public_openapi(src):
    calls = _calls(src)
    assert len(calls) > 15, f"extraction found too few calls in {src.name}: {len(calls)}"
    missing = sorted(calls - _ops(PUBLIC))
    assert not missing, f"{src.name} calls operations an API key cannot use: {missing}"


@pytest.mark.parametrize("src", API_KEY_SOURCES, ids=lambda p: p.name)
def test_streaming_paths_exist_in_the_public_openapi(src):
    streams = _streams(src)
    assert streams, f"no streaming call found in {src.name}"
    paths = {p for _, p in _ops(PUBLIC)}
    assert streams <= paths, sorted(streams - paths)


def test_management_client_calls_exist_in_the_full_openapi():
    calls = _calls(PY / "management.py")
    assert len(calls) >= 8, calls
    assert not sorted(calls - _ops(FULL)), sorted(calls - _ops(FULL))


def test_python_sync_and_async_clients_cover_the_same_operations():
    assert _calls(PY / "client.py") == _calls(PY / "async_client.py")


def test_typescript_client_covers_every_python_operation():
    py, ts = _calls(PY / "client.py"), _calls(TS)
    assert not sorted(py - ts), f"in the Python SDK but not the TypeScript SDK: {sorted(py - ts)}"
