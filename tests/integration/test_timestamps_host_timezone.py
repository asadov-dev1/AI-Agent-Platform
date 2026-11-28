"""Timestamps written by the application are correct whatever the host
process's local timezone.

A naive ``datetime.utcnow()`` bound to a ``timestamptz`` column is read by
asyncpg as LOCAL time: in a process running at UTC+05 every such value
was stored five hours early (reproduced 2026-11-28; containers run in UTC,
which masked it, the host-run E2E stack did not). Writes now use aware
UTC datetimes.
"""
import os
import re
import time
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select

from app.database.session import new_worker_session_context
from app.domain.conversations.models import Outbox
from app.domain.jobs.models import BackgroundJob
from app.repositories.job_repository import JobRepository
from app.repositories.outbox_repository import OutboxRepository

pytestmark = pytest.mark.asyncio


@pytest.fixture
def host_at_utc_plus_5():
    previous = os.environ.get("TZ")
    os.environ["TZ"] = "Etc/GMT-5"  # POSIX sign: GMT-5 is UTC+05
    time.tzset()
    yield
    if previous is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = previous
    time.tzset()


async def test_delivered_at_matches_the_database_clock_off_utc(host_at_utc_plus_5):
    async with new_worker_session_context() as session:
        job = await JobRepository(session).enqueue("evaluation_run", {}, None)
        await session.commit()
        repo = OutboxRepository(session)
        row = (await session.execute(select(Outbox).where(Outbox.job_id == job.id))).scalar_one()
        await repo.claim_pending(row.outbox_id)
        assert await repo.mark_delivered(row.outbox_id)
        await session.commit()
        skew = (
            await session.execute(
                select(func.extract("epoch", func.now() - Outbox.delivered_at)).where(
                    Outbox.outbox_id == row.outbox_id
                )
            )
        ).scalar_one()
        await session.execute(delete(Outbox).where(Outbox.job_id == job.id))
        await session.execute(delete(BackgroundJob).where(BackgroundJob.id == job.id))
        await session.commit()
    assert abs(float(skew)) < 60, f"delivered_at is {float(skew):.0f}s off the database clock"


def test_application_code_never_uses_naive_utcnow():
    root = Path(__file__).resolve().parents[2] / "app"
    offenders = [
        f"{path.relative_to(root.parent)}:{number}"
        for path in root.rglob("*.py")
        for number, line in enumerate(path.read_text().splitlines(), 1)
        if re.search(r"\bdatetime\.utcnow\(", line)
    ]
    assert offenders == [], "naive datetime.utcnow() found: " + ", ".join(offenders)
