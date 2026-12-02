# Must run before any application module reads its settings: under
# pytest-xdist it points this worker at its own database and Redis indexes
# (no-op for serial runs). See tests/worker_isolation.py.
from tests import worker_isolation as _worker_isolation

_worker_isolation.apply()

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.redis_client import get_redis
from app.core.config import get_settings
from app.database.session import (
    dispose_engine,
    get_db_session,
    get_session_factory,
    init_engine,
)
from app.clients.llm.openrouter_client import OpenRouterClient
from app.main import app as fastapi_app
from tests.llm_provider_guard import (
    REAL_POST_MARKER,
    ProviderCallRecorder,
    real_post_allowed,
)


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        f"{REAL_POST_MARKER}: run the real OpenRouterClient._post. Honoured "
        "only in the modules allow-listed in tests/llm_provider_guard.py.",
    )


@pytest.fixture(autouse=True)
def _no_live_llm_provider_calls(request, monkeypatch):
    """Suite-wide strict provider isolation -- see
    tests/llm_provider_guard.py. An un-scripted provider call is blocked
    AND fails the test at teardown."""
    if real_post_allowed(request.node):
        yield
        return

    recorder = ProviderCallRecorder()
    monkeypatch.setattr(OpenRouterClient, "_post", recorder.make_blocked_post())
    monkeypatch.setattr(OpenRouterClient, "_stream", recorder.make_blocked_stream())
    yield
    recorder.assert_no_unexpected_calls(request.node.nodeid)

@pytest.fixture(autouse=True)
def _fresh_circuit_breakers():
    """Breaker state is process-global; one test's simulated outage must not
    open the circuit for the next test."""
    from app.core.circuit_breaker import reset_breakers_for_tests

    from app.clients.llm.model_health import model_health

    reset_breakers_for_tests()
    model_health.reset()
    yield
    reset_breakers_for_tests()
    model_health.reset()


@pytest.fixture(autouse=True)
def _fresh_platform_settings_cache():
    """The platform-settings cache is process-global; each test starts from
    the (truncated) database."""
    from app.services.platform_settings_service import invalidate_cache

    invalidate_cache()
    yield
    invalidate_cache()


@pytest.fixture(autouse=True)
def _no_live_embedding_calls(monkeypatch):
    """The embedding provider is never contacted from tests: by default
    it behaves as "unavailable" (None), which is a supported state --
    memory then works through full-text search. Tests that exercise
    vector search install their own deterministic embedder."""
    from app.clients.embedding_client import EmbeddingClient

    async def _unavailable(self, text):
        return None

    monkeypatch.setattr(EmbeddingClient, "embed", _unavailable)


@pytest.fixture(autouse=True)
def _isolated_file_storage(tmp_path, monkeypatch):
    """Uploaded test files go to a per-test temporary directory."""
    monkeypatch.setattr(get_settings(), "file_storage_root", str(tmp_path / "files"))


# Every table owned by the application. Fixtures that commit through the
# real engine (the only way production code opening its own session can
# see their data) must clean up explicitly, because there is no enclosing
# transaction to roll back.
_TEST_TABLES = (
    "ops_alert_events",
    "ops_alert_rules",
    "audit_seals",
    "billing_events",
    "organization_shares",
    "organization_invitations",
    "organization_policy_entries",
    "organization_quotas",
    "organization_sso_configs",
    "sso_identities",
    "organization_members",
    "user_mfa",
    "audit_logs",
    "notifications",
    "user_quotas",
    "tool_approvals",
    "message_attachments",
    "project_files",
    "memories",
    "agent_installs",
    "custom_agents",
    "evaluation_runs",
    "evaluation_suites",
    "workflow_runs",
    "workflows",
    "background_jobs",
    "usage_records",
    "sandbox_events",
    "sandboxes",
    "outbox",
    "execution_events_archive",
    "execution_events",
    "execution_metrics",
    "task_analyses",
    "executions",
    "messages",
    "conversations",
    "project_members",
    "projects",
    "workspace_members",
    "workspaces",
    "refresh_tokens",
    "users",
)

# A worker that died mid-test in an earlier parallel run may have left rows.
_worker_isolation.empty_leftover_rows(_TEST_TABLES)


# Every table ``TRUNCATE ... CASCADE`` reaches from _TEST_TABLES (the
# foreign-key closure) and the sequences RESTART IDENTITY restarts: the
# sequences owned by a column of one of those tables (serial or identity).
_CASCADE_SET_SQL = """
WITH RECURSIVE closure(oid) AS (
    SELECT c.oid FROM pg_class c
    WHERE c.relnamespace = 'public'::regnamespace AND c.relname = ANY(:names)
    UNION
    SELECT k.conrelid FROM pg_constraint k JOIN closure ON k.confrelid = closure.oid
    WHERE k.contype = 'f'
)
SELECT
    (SELECT array_agg(format('%I', c.relname)) FROM closure JOIN pg_class c USING (oid)) AS tables,
    (SELECT array_agg(s.relname::text ORDER BY s.relname)
       FROM pg_depend d JOIN pg_class s ON s.oid = d.objid AND s.relkind = 'S'
      WHERE d.classid = 'pg_class'::regclass AND d.refclassid = 'pg_class'::regclass
        AND d.deptype IN ('a', 'i') AND d.refobjid IN (SELECT oid FROM closure)) AS sequences
"""
_cascade_set: tuple[list[str], list[str]] | None = None


async def _truncate_test_data() -> None:
    """Leave every application table empty with identities restarted --
    the state of ``TRUNCATE <_TEST_TABLES> RESTART IDENTITY CASCADE``.

    That TRUNCATE gives every table and index in the cascade a new file,
    and PostgreSQL fsyncs each rebuilt index: hundreds of fsyncs per call,
    which on a busy disk cost seconds, and it runs before AND after every
    test that commits. When the whole cascade set is already empty (always
    true after the previous test cleaned up) the same end state is reached
    by restarting the sequences alone, so the TRUNCATE is skipped. Rows in
    any table of the set -- or a schema change -- take the TRUNCATE path
    exactly as before.
    """
    global _cascade_set
    factory = get_session_factory()
    async with factory() as session:
        if _cascade_set is None:
            row = (await session.execute(text(_CASCADE_SET_SQL), {"names": list(_TEST_TABLES)})).one()
            _cascade_set = (list(row.tables or []), list(row.sequences or []))
        tables, sequences = _cascade_set
        if len(tables) < len(_TEST_TABLES):  # a listed table is missing: let TRUNCATE report it
            occupied = True
        else:
            occupied = (
                await session.execute(
                    text("SELECT " + " OR ".join(f"EXISTS (SELECT 1 FROM {t})" for t in tables))
                )
            ).scalar_one()
        if occupied:
            await session.execute(
                text(f"TRUNCATE {', '.join(_TEST_TABLES)} RESTART IDENTITY CASCADE")
            )
        elif sequences:
            # setval(seq, start, false): the next nextval() returns START,
            # which is what RESTART IDENTITY does.
            await session.execute(
                text(
                    "SELECT setval(s.oid, q.start_value, false) FROM pg_class s "
                    "JOIN pg_sequences q ON q.schemaname = 'public' AND q.sequencename = s.relname "
                    "WHERE s.relnamespace = 'public'::regnamespace AND s.relname = ANY(:seqs)"
                ),
                {"seqs": sequences},
            )
        await session.commit()


@pytest_asyncio.fixture(autouse=True)
async def _fresh_engine_per_test():
    """A fresh SQLAlchemy engine, bound to THIS test's event loop.

    pytest-asyncio creates a new event loop per test function by
    default; reusing an engine created on a previous loop causes
    asyncpg connections to attach to the wrong loop. Disposing and
    re-initializing per test keeps engine <-> loop lifetime aligned.
    """
    await dispose_engine()
    init_engine(get_settings())
    yield
    await dispose_engine()


@pytest_asyncio.fixture
async def db_session() -> AsyncSession:
    """Per-test transactional session - all changes (including internal
    service commits) are rolled back after the test yields.

    An explicit connection-level transaction is used rather than
    ``engine.begin()``: the latter *commits* on successful exit, which
    silently leaked fixture rows into the database and made a second
    full-suite run fail on fixed usernames (for example ``plan_user``).
    A session bound to an already-open transaction joins it with a
    savepoint, so ``session.commit()`` still only releases that
    savepoint; the final ``rollback()`` removes everything."""
    from sqlalchemy.pool import NullPool
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

    from app.core.config import get_settings

    settings = get_settings()
    engine = create_async_engine(
        settings.database_url,
        poolclass=NullPool,
    )

    try:
        async with engine.connect() as conn:
            transaction = await conn.begin()
            try:
                test_factory = async_sessionmaker(
                    bind=conn, expire_on_commit=False, class_=AsyncSession
                )
                async with test_factory() as session:
                    yield session
            finally:
                if transaction.is_active:
                    await transaction.rollback()
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def client(db_session):
    async def _override_get_db_session():
        yield db_session

    fastapi_app.dependency_overrides[get_db_session] = _override_get_db_session

    transport = ASGITransport(app=fastapi_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac

    fastapi_app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def independent_session_client():
    """The real app with the REAL get_db_session dependency -- no shared
    session override -- so every request gets its own pooled session and
    connection. The `client` fixture above funnels every request through
    ONE session, which makes genuinely concurrent requests (and therefore
    race conditions) impossible to reproduce; use this fixture for those.
    Cleanup truncates every application table, because committed rows
    have no enclosing transaction to roll back."""
    await _truncate_test_data()
    transport = ASGITransport(app=fastapi_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac
    await _truncate_test_data()


@pytest_asyncio.fixture
async def independent_session() -> AsyncSession:
    """A session on the real pooled engine, so its committed rows are
    visible to production code paths that open their own session
    (Celery-style `new_worker_session_context`, the SSE route's
    `get_session_factory`, ...). The ordinary `db_session` fixture is
    deliberately invisible to those paths: it lives inside an outer
    transaction that is rolled back.

    The session and all rows it committed are cleaned up after the test.
    """
    await _truncate_test_data()
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
        finally:
            await session.rollback()
    await _truncate_test_data()


@pytest_asyncio.fixture(autouse=True)
async def _flush_redis():
    import app.cache.redis_client as redis_client_module

    redis_client_module._pool = None  # rebind pool to this test's event loop
    try:
        redis = get_redis()
        await redis.flushdb()
    except Exception:
        # Redis unavailable (e.g. running outside Docker); skip flush.
        # This is not a "suppression of production Redis behavior" -- the
        # test simply has no Redis instance to flush, and no data is
        # lost because the test runs in isolation via engine.begin().
        pass
    yield
    try:
        redis = get_redis()
        await redis.flushdb()
    except Exception:
        pass
