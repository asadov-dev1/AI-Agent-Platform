"""S3FileStorage against moto (an in-process S3), plus the shared
storage-contract and the local -> S3 migration tool."""
import hashlib

import boto3
import pytest
from moto import mock_aws
from sqlalchemy import select

from app.core.config import Settings, ensure_valid_runtime_config, get_settings
from app.domain.files.models import ProjectFile
from app.maintenance import migrate_file_storage
from app.services.file_storage import (
    FileStorageError,
    LocalFileStorage,
    S3FileStorage,
    get_file_storage,
)
from tests.platform_helpers import create_project, register_and_login, user_id_of

BUCKET = "test-bucket"


def s3_settings(**overrides) -> Settings:
    base = get_settings().model_copy(
        update={
            "file_storage_backend": "s3",
            "s3_bucket": BUCKET,
            "s3_access_key_id": "testing",
            "s3_secret_access_key": "testing",
            **overrides,
        }
    )
    return base


@pytest.fixture
def s3():
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        yield client


@pytest.fixture(params=["local", "s3"])
def storage(request, tmp_path, s3):
    if request.param == "local":
        return LocalFileStorage(str(tmp_path / "blobs"))
    return S3FileStorage(s3_settings(), client=s3)


# ---- contract: identical behaviour for every backend -----------------------


async def test_contract_roundtrip_overwrite_and_delete(storage):
    key = storage.new_key()
    await storage.write(key, b"hello")
    assert await storage.read(key) == b"hello"
    await storage.delete(key)
    await storage.delete(key)  # deleting a missing blob is not an error
    with pytest.raises(FileStorageError):
        await storage.read(key)


async def test_contract_binary_and_empty_payloads(storage):
    key, empty = storage.new_key(), storage.new_key()
    payload = bytes(range(256)) * 100
    await storage.write(key, payload)
    await storage.write(empty, b"")
    assert await storage.read(key) == payload
    assert await storage.read(empty) == b""


@pytest.mark.parametrize(
    "bad", ["../etc/passwd", "ab/cd/" + "0" * 31, "AB/cd/" + "0" * 32, "/abs", "", "ab/cd/" + "g" * 32]
)
async def test_contract_rejects_malformed_keys(storage, bad):
    for call in (storage.read(bad), storage.write(bad, b"x"), storage.delete(bad)):
        with pytest.raises(FileStorageError):
            await call


async def test_contract_new_keys_are_unique_and_well_formed(storage):
    keys = {storage.new_key() for _ in range(50)}
    assert len(keys) == 50
    for key in keys:
        await storage.write(key, b"x")


# ---- S3 specifics -----------------------------------------------------------


async def test_prefix_and_sse_are_applied(s3):
    storage = S3FileStorage(
        s3_settings(s3_key_prefix="tenant-a/files/", s3_server_side_encryption="AES256"), client=s3
    )
    key = storage.new_key()
    await storage.write(key, b"data")
    head = s3.head_object(Bucket=BUCKET, Key=f"tenant-a/files/{key}")
    assert head["ServerSideEncryption"] == "AES256"
    assert head["ContentType"] == "application/octet-stream"
    assert s3.list_objects_v2(Bucket=BUCKET)["KeyCount"] == 1


async def test_backend_errors_are_generic_and_do_not_leak_details(s3):
    storage = S3FileStorage(s3_settings(s3_bucket="no-such-bucket-xyz"), client=s3)
    key = storage.new_key()
    with pytest.raises(FileStorageError) as write_error:
        await storage.write(key, b"x")
    with pytest.raises(FileStorageError) as read_error:
        await storage.read(key)
    for error in (write_error.value, read_error.value):
        assert "no-such-bucket-xyz" not in str(error)
        assert "amazonaws" not in str(error).lower()


def test_factory_selects_backend_and_reuses_the_s3_client(s3, tmp_path):
    local = get_file_storage(get_settings().model_copy(update={"file_storage_root": str(tmp_path)}))
    assert isinstance(local, LocalFileStorage)
    settings = s3_settings()
    first, second = get_file_storage(settings), get_file_storage(settings)
    assert isinstance(first, S3FileStorage) and first is second


# ---- configuration validation ------------------------------------------------


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"s3_bucket": ""}, "S3_BUCKET"),
        ({"s3_secret_access_key": ""}, "together"),
        ({"s3_endpoint_url": "http://minio:9000", "s3_access_key_id": "", "s3_secret_access_key": ""}, "requires"),
        ({"s3_key_prefix": "../x"}, "S3_KEY_PREFIX"),
        ({"s3_key_prefix": "/abs"}, "S3_KEY_PREFIX"),
    ],
)
def test_invalid_s3_config_fails_startup(overrides, message):
    with pytest.raises(RuntimeError, match=message):
        ensure_valid_runtime_config(s3_settings(**overrides))


def test_s3_config_validation_accepts_valid_settings_and_local_ignores_s3():
    ensure_valid_runtime_config(s3_settings())
    ensure_valid_runtime_config(s3_settings(s3_endpoint_url="http://minio:9000"))  # dev: http ok
    ensure_valid_runtime_config(get_settings().model_copy(update={"file_storage_backend": "local", "s3_bucket": ""}))


def test_production_requires_https_endpoint():
    settings = s3_settings(s3_endpoint_url="http://minio:9000", environment="production")
    with pytest.raises(RuntimeError, match="https"):
        ensure_valid_runtime_config(settings)
    ensure_valid_runtime_config(s3_settings(s3_endpoint_url="https://minio.internal", environment="production"))
    ensure_valid_runtime_config(
        s3_settings(
            s3_endpoint_url="http://minio:9000", environment="production", s3_allow_insecure_endpoint=True
        )
    )


# ---- local -> S3 migration -----------------------------------------------------


async def _add_file(session, owner_id, project_id, local, content: bytes, *, store=True, sha=None):
    key = local.new_key()
    if store:
        await local.write(key, content)
    row = ProjectFile(
        project_id=project_id,
        user_id=owner_id,
        filename=f"f{key[-4:]}.txt",
        content_type="text/plain",
        size_bytes=len(content),
        sha256=sha or hashlib.sha256(content).hexdigest(),
        storage_key=key,
        status="ready",
    )
    session.add(row)
    await session.flush()
    return key


async def test_migration_copies_verifies_and_is_idempotent(independent_session_client, independent_session, s3, tmp_path, capsys):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "migrator")
    project_id = await create_project(client, headers)
    me = {"id": await user_id_of(client, headers)}

    local = LocalFileStorage(str(tmp_path / "src"))
    good = await _add_file(session, me["id"], project_id, local, b"alpha")
    missing = await _add_file(session, me["id"], project_id, local, b"beta", store=False)
    await session.commit()
    destination = S3FileStorage(s3_settings(), client=s3)

    dry = await migrate_file_storage.copy_blobs(local, destination, dry_run=True)
    assert dry["copied"] == 1 and dry["missing"] == 1
    assert s3.list_objects_v2(Bucket=BUCKET)["KeyCount"] == 0

    first = await migrate_file_storage.copy_blobs(local, destination)
    assert first == {"copied": 1, "skipped": 0, "missing": 1, "failed": 0}
    assert await destination.read(good) == b"alpha"
    assert await local.read(good) == b"alpha"  # source untouched
    with pytest.raises(FileStorageError):
        await destination.read(missing)

    second = await migrate_file_storage.copy_blobs(local, destination)
    assert second["copied"] == 0 and second["skipped"] == 1


async def test_migration_refuses_blobs_that_do_not_match_the_recorded_hash(
    independent_session_client, independent_session, s3, tmp_path, capsys
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "migrator2")
    project_id = await create_project(client, headers)
    me = {"id": await user_id_of(client, headers)}
    local = LocalFileStorage(str(tmp_path / "src"))
    key = await _add_file(session, me["id"], project_id, local, b"tampered", sha="0" * 64)
    await session.commit()
    destination = S3FileStorage(s3_settings(), client=s3)
    counts = await migrate_file_storage.copy_blobs(local, destination)
    assert counts["failed"] == 1 and counts["copied"] == 0
    with pytest.raises(FileStorageError):
        await destination.read(key)
