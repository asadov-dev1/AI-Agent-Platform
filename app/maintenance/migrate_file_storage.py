"""Copies uploaded-file blobs from the local volume to the configured S3
bucket, so FILE_STORAGE_BACKEND can be switched from ``local`` to ``s3``
without losing files.

    docker compose exec api python -m app.maintenance.migrate_file_storage [--dry-run] [--source-root DIR]

Run it with FILE_STORAGE_BACKEND=s3 (and the S3_* settings) in the
environment and the local volume still mounted. Procedure (DEPLOYMENT.md):
run it, switch the backend, restart api/worker, run it again to pick up
uploads made in between, then keep the local volume until verified.

Safe by construction: the source is only ever read; every copied object is
read back and its SHA-256 compared with the database value; blobs already
present and matching are skipped (idempotent); nothing is deleted anywhere.
Exit status is 1 if any file is missing or fails verification.
"""
import argparse
import asyncio
import hashlib
import sys

from sqlalchemy import select

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.database.session import dispose_engine, get_session_factory
from app.domain.files.models import ProjectFile
from app.services.file_storage import FileStorage, FileStorageError, LocalFileStorage

_PAGE = 200


async def _matches(destination: FileStorage, key: str, sha256: str) -> bool:
    try:
        return hashlib.sha256(await destination.read(key)).hexdigest() == sha256
    except FileStorageError:
        return False


async def copy_blobs(
    source: FileStorage, destination: FileStorage, *, dry_run: bool = False
) -> dict[str, int]:
    counts = {"copied": 0, "skipped": 0, "missing": 0, "failed": 0}
    factory = get_session_factory()
    last_id = 0
    while True:
        async with factory() as session:
            rows = (
                await session.execute(
                    select(ProjectFile.id, ProjectFile.storage_key, ProjectFile.sha256)
                    .where(ProjectFile.id > last_id)
                    .order_by(ProjectFile.id)
                    .limit(_PAGE)
                )
            ).all()
        if not rows:
            return counts
        for file_id, key, sha256 in rows:
            last_id = file_id
            if await _matches(destination, key, sha256):
                counts["skipped"] += 1
                continue
            try:
                data = await source.read(key)
            except FileStorageError:
                print(f"file {file_id}: not present in the source storage", file=sys.stderr)
                counts["missing"] += 1
                continue
            if hashlib.sha256(data).hexdigest() != sha256:
                print(f"file {file_id}: source bytes do not match the recorded hash", file=sys.stderr)
                counts["failed"] += 1
                continue
            if dry_run:
                counts["copied"] += 1
                continue
            try:
                await destination.write(key, data)
            except FileStorageError:
                counts["failed"] += 1
                print(f"file {file_id}: write to the destination failed", file=sys.stderr)
                continue
            if await _matches(destination, key, sha256):
                counts["copied"] += 1
            else:
                counts["failed"] += 1
                print(f"file {file_id}: read-back verification failed", file=sys.stderr)


async def _run(args: argparse.Namespace) -> int:
    from app.services.file_storage import get_file_storage

    settings = get_settings()
    if settings.file_storage_backend != "s3":
        print("set FILE_STORAGE_BACKEND=s3 (and S3_*) so the destination is the bucket", file=sys.stderr)
        return 2
    source = LocalFileStorage(args.source_root or settings.file_storage_root)
    counts = await copy_blobs(source, get_file_storage(settings), dry_run=args.dry_run)
    print(("dry run: " if args.dry_run else "") + ", ".join(f"{k}={v}" for k, v in counts.items()))
    return 1 if counts["missing"] or counts["failed"] else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--source-root", help="local blob directory (default FILE_STORAGE_ROOT)")
    args = parser.parse_args()
    configure_logging()

    async def runner() -> int:
        try:
            return await _run(args)
        finally:
            await dispose_engine()

    return asyncio.run(runner())


if __name__ == "__main__":
    sys.exit(main())
