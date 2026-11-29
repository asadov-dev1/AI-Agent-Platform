"""Guards for tests/worker_isolation.py (parallel pytest-xdist resources)."""
import pytest

from tests import worker_isolation as wi

PG = "postgresql+asyncpg://u:p%40w@10.0.0.2:5432/aiagent_test"


def _env(monkeypatch, worker, url=PG):
    monkeypatch.delenv(wi._DONE_FLAG, raising=False)
    if worker is None:
        monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    else:
        monkeypatch.setenv("PYTEST_XDIST_WORKER", worker)
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("REDIS_URL", "redis://10.0.0.3:6379/14")
    monkeypatch.setenv("CELERY_BROKER_URL", "redis://10.0.0.3:6379/15")


def _no_db(monkeypatch):
    def fail(*a, **k):
        raise AssertionError("must not touch a database")
    monkeypatch.setattr(wi, "_ensure_database", fail)
    monkeypatch.setattr(wi, "_migrate", fail)
    monkeypatch.setattr(wi, "_empty_tables", fail)


def test_serial_run_is_untouched(monkeypatch):
    _env(monkeypatch, None)
    _no_db(monkeypatch)
    wi.apply()
    import os
    assert os.environ["DATABASE_URL"] == PG
    assert os.environ["REDIS_URL"].endswith("/14")


def test_worker_resources_are_distinct_and_avoid_reserved_redis_indexes():
    seen_db, seen_redis = set(), set()
    for k in range(wi.MAX_WORKERS):
        db = wi._with_db(PG, f"aiagent_test_gw{k}")
        assert db.endswith(f"/aiagent_test_gw{k}") and "p%40w@10.0.0.2:5432" in db
        cache, broker = wi.REDIS_FIRST_INDEX + 2 * k, wi.REDIS_FIRST_INDEX + 2 * k + 1
        seen_db.add(db)
        seen_redis.update({cache, broker})
    assert len(seen_db) == wi.MAX_WORKERS
    assert len(seen_redis) == 2 * wi.MAX_WORKERS
    assert seen_redis.isdisjoint({0, 1, 12, 13, 14, 15})  # live, E2E, serial pytest
    assert wi._with_redis_index("redis://h:6379/14", 5) == "redis://h:6379/5"


def test_too_many_workers_is_refused(monkeypatch):
    _env(monkeypatch, f"gw{wi.MAX_WORKERS}")
    _no_db(monkeypatch)
    with pytest.raises(wi.WorkerIsolationError, match="at most"):
        wi.apply()


@pytest.mark.parametrize("db", ["aiagent", "aiagent_test_gw0", "postgres"])
def test_parallel_run_against_another_database_is_refused(monkeypatch, db):
    _env(monkeypatch, "gw0", url=PG.rsplit("/", 1)[0] + "/" + db)
    _no_db(monkeypatch)
    with pytest.raises(wi.WorkerIsolationError, match="refusing"):
        wi.apply()


def test_worker_gets_its_own_database_and_redis_pair(monkeypatch):
    import os
    calls = []
    _env(monkeypatch, "gw1")

    async def ensure(base, db):
        calls.append(("ensure", base, db))

    monkeypatch.setattr(wi, "_ensure_database", ensure)
    monkeypatch.setattr(wi, "_migrate", lambda url: calls.append(("migrate", url)))
    wi.apply()
    assert os.environ["DATABASE_URL"].endswith("/aiagent_test_gw1")
    assert os.environ["REDIS_URL"] == "redis://10.0.0.3:6379/4"
    assert os.environ["CELERY_BROKER_URL"] == "redis://10.0.0.3:6379/5"
    assert [c[0] for c in calls] == ["ensure", "migrate"]
    assert calls[0][1] == PG  # created from the base test database
    wi.apply()  # idempotent
    assert len(calls) == 2

    async def empty(url, tables):
        calls.append(("empty", url, tables))

    monkeypatch.setattr(wi, "_empty_tables", empty)
    wi.empty_leftover_rows(("users",))
    assert calls[-1] == ("empty", os.environ["DATABASE_URL"], ("users",))


def test_leftover_cleanup_is_a_no_op_when_serial(monkeypatch):
    _env(monkeypatch, None)
    _no_db(monkeypatch)
    wi.empty_leftover_rows(("users",))
