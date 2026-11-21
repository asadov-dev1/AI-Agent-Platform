"""Seed a DISPOSABLE database (at Alembic head) and file-storage directory for drills.

    DATABASE_URL=postgresql+asyncpg://...disposable... \
      python scripts/drill_seed.py --files-root /abs/dir [--users 20] [--files 60]

Rows are created through the application's ORM models, and blobs through the
application's ``LocalFileStorage`` (its key generator, 0700/0600 modes and
atomic write), so the result has the same shape as production data. Refuses to
run unless the database name starts with ``drill`` or ``aiagent_drill``: it is
never pointed at a real database.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--files-root", required=True)
    ap.add_argument("--users", type=int, default=20)
    ap.add_argument("--files", type=int, default=60)
    args = ap.parse_args()

    url = make_url(os.environ["DATABASE_URL"])
    if not (url.database or "").startswith(("drill", "aiagent_drill")):
        print(f"drill_seed: refusing database '{url.database}' (not a drill database)", file=sys.stderr)
        return 2

    import app.database.models  # noqa: F401  -- registers ALL ORM models
    from app.domain.files.models import ProjectFile
    from app.domain.users.models import User
    from app.domain.workspaces.models import Project, ProjectMember, Workspace
    from app.services.file_storage import LocalFileStorage

    storage = LocalFileStorage(str(Path(args.files_root).resolve()))
    engine = create_async_engine(url)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with Session() as s:
        users = [User(username=f"drill_user_{i}", password_hash="!drill-not-a-hash") for i in range(args.users)]
        s.add_all(users); await s.flush()
        projects = []
        for u in users:
            ws = Workspace(owner_id=u.id, name=f"ws {u.username}"); s.add(ws); await s.flush()
            p = Project(workspace_id=ws.id, owner_id=u.id, name=f"proj {u.username}"); s.add(p); await s.flush()
            s.add(ProjectMember(project_id=p.id, user_id=u.id, role="owner"))
            projects.append((p, u))
        await s.flush()
        for i in range(args.files):
            p, u = projects[i % len(projects)]
            # mixed sizes, including empty and >64 KiB, binary content
            size = [0, 17, 4096, 70_000, 1_000][i % 5]
            data = os.urandom(size)
            key = storage.new_key()
            await storage.write(key, data)
            s.add(ProjectFile(project_id=p.id, user_id=u.id, filename=f"f{i}.bin",
                              content_type="application/octet-stream", size_bytes=len(data),
                              sha256=hashlib.sha256(data).hexdigest(), storage_key=key, status="ready"))
        await s.commit()
    await engine.dispose()
    print(f"drill_seed: users={args.users} projects={args.users} files={args.files}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
