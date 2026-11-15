"""End-to-end body-size enforcement through the real application stack.

Uses the real app (all middleware + real routes) via the shared `client`
fixture. The limit under test is the real configured
settings.max_request_body_bytes -- nothing is lowered to make tests pass.
"""
import pytest

from app.core.config import get_settings
from app.services.authentication_service import AuthenticationService

pytestmark = pytest.mark.asyncio

REGISTER_URL = "/api/v1/auth/register"
REQUEST_ID = "body-size-test-request-id"
EXPECTED_413 = {"error": "payload_too_large", "message": "Request body too large"}

_PREFIX = b'{"username":"'
_SUFFIX = b'","password":"hunter22222"}'


def _limit() -> int:
    return get_settings().max_request_body_bytes


def _register_json_of_size(size: int) -> bytes:
    """A syntactically valid register payload of EXACTLY `size` bytes
    (padding goes into the username, so it can't pass Pydantic's
    max_length -- the point is only whether the request gets that far)."""
    padding = size - len(_PREFIX) - len(_SUFFIX)
    assert padding > 0
    body = _PREFIX + b"a" * padding + _SUFFIX
    assert len(body) == size
    return body


async def _chunks(body: bytes, chunk_size: int):
    for start in range(0, len(body), chunk_size):
        yield body[start : start + chunk_size]


def _headers(**extra) -> dict:
    return {"content-type": "application/json", "X-Request-ID": REQUEST_ID, **extra}


def _assert_standard_response_headers(resp):
    """Headers the existing middleware stack guarantees on EVERY
    response, including ones rejected by the body-size layer."""
    assert resp.headers["x-request-id"] == REQUEST_ID
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["referrer-policy"] == "no-referrer"


@pytest.fixture
def register_must_not_run(monkeypatch):
    async def _boom(*args, **kwargs):
        raise AssertionError("an oversized request reached the registration service")

    monkeypatch.setattr(AuthenticationService, "register", _boom)


async def test_oversized_content_length_is_rejected_with_413(client, register_must_not_run):
    body = _register_json_of_size(_limit() + 1)

    resp = await client.post(REGISTER_URL, content=body, headers=_headers())

    assert resp.status_code == 413
    assert resp.json() == EXPECTED_413
    _assert_standard_response_headers(resp)


async def test_declared_oversized_content_length_is_rejected_even_with_a_tiny_actual_body(
    client, register_must_not_run
):
    resp = await client.post(
        REGISTER_URL,
        content=b"{}",
        headers=_headers(**{"content-length": str(_limit() + 1)}),
    )

    assert resp.status_code == 413
    assert resp.json() == EXPECTED_413


async def test_oversized_chunked_request_without_content_length_is_rejected_with_413(
    client, register_must_not_run
):
    request = client.build_request(
        "POST",
        REGISTER_URL,
        content=_chunks(_register_json_of_size(_limit() + 1), chunk_size=_limit() + 1),
        headers=_headers(),
    )
    assert "content-length" not in request.headers  # genuinely chunked

    resp = await client.send(request)

    # 413, not 422: Pydantic never saw (or buffered) the oversized body.
    assert resp.status_code == 413
    assert resp.json() == EXPECTED_413
    _assert_standard_response_headers(resp)


async def test_oversized_chunked_request_split_across_many_chunks_is_rejected_with_413(
    client, register_must_not_run
):
    request = client.build_request(
        "POST",
        REGISTER_URL,
        content=_chunks(_register_json_of_size(_limit() + 50_000), chunk_size=64 * 1024),
        headers=_headers(),
    )
    assert "content-length" not in request.headers

    resp = await client.send(request)

    assert resp.status_code == 413
    assert resp.json() == EXPECTED_413
    _assert_standard_response_headers(resp)


async def test_body_exactly_at_limit_is_accepted_by_the_size_layer(client):
    body = _register_json_of_size(_limit())

    resp = await client.post(REGISTER_URL, content=body, headers=_headers())

    # Not rejected for size: it reached normal request validation, which
    # rejects the (deliberately) over-long username with 422.
    assert resp.status_code == 422
    _assert_standard_response_headers(resp)


async def test_chunked_body_exactly_at_limit_is_accepted_by_the_size_layer(client):
    request = client.build_request(
        "POST",
        REGISTER_URL,
        content=_chunks(_register_json_of_size(_limit()), chunk_size=64 * 1024),
        headers=_headers(),
    )
    assert "content-length" not in request.headers

    resp = await client.send(request)

    assert resp.status_code == 422


async def test_body_below_limit_is_accepted_and_processed_normally(client):
    resp = await client.post(
        REGISTER_URL,
        json={"username": "size_ok_user", "password": "hunter22222"},
        headers={"X-Request-ID": REQUEST_ID},
    )

    assert resp.status_code == 201
    assert resp.json()["username"] == "size_ok_user"


async def test_malformed_content_length_is_rejected_with_400(client, register_must_not_run):
    resp = await client.post(
        REGISTER_URL,
        content=b'{"username":"abc","password":"hunter22222"}',
        headers=_headers(**{"content-length": "not-a-number"}),
    )

    assert resp.status_code == 400
    assert resp.json() == {
        "error": "invalid_content_length",
        "message": "Invalid Content-Length header",
    }
    _assert_standard_response_headers(resp)


async def test_limit_applies_to_authenticated_endpoints_too(client):
    await client.post(REGISTER_URL, json={"username": "size_auth_user", "password": "hunter22222"})
    login = await client.post(
        "/api/v1/auth/login", json={"username": "size_auth_user", "password": "hunter22222"}
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}", "content-type": "application/json"}

    request = client.build_request(
        "POST",
        "/api/v1/conversations",
        content=_chunks(b'{"title":"' + b"a" * (_limit() + 1) + b'"}', chunk_size=64 * 1024),
        headers=headers,
    )
    resp = await client.send(request)

    assert resp.status_code == 413
    assert resp.json() == EXPECTED_413
