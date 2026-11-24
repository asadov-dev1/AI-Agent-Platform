"""Async PostgreSQL engine and session factory.

This module owns the connection pool. Every other module obtains a
session through get_db_session() (FastAPI dependency) or
new_session_context() (used by Celery tasks and scripts, where there
is no request-scoped dependency injection).
"""
from contextlib import asynccontextmanager
from typing import AsyncIterator

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings, get_settings

# Import every ORM model unconditionally when this module loads, so the
# SQLAlchemy mapper registry is fully populated regardless of which
# process (FastAPI, Celery worker, a script) imports session.py first.
import app.database.models  # noqa: F401

_engine = None
_session_factory = None


def init_engine(settings: Settings | None = None):
    """Creates the process-wide async engine + pooled session factory.

    Called once at application startup (FastAPI lifespan) or lazily by
    Celery workers on first use. Idempotent.
    """
    global _engine, _session_factory
    if _engine is not None:
        return _engine

    settings = settings or get_settings()
    _engine = create_async_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_seconds,
        pool_pre_ping=True,
        pool_recycle=settings.db_pool_recycle_seconds,
    )
    from app.database.query_monitor import install_query_monitor

    install_query_monitor(_engine, settings.db_slow_query_ms)
    _session_factory = async_sessionmaker(
        bind=_engine, expire_on_commit=False, class_=AsyncSession
    )
    return _engine


def get_session_factory() -> async_sessionmaker:
    if _session_factory is None:
        init_engine()
    return _session_factory


async def get_db_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one session per request, always closed."""
    factory = get_session_factory()
    async with factory() as session:
        yield session


@asynccontextmanager
async def new_session_context() -> AsyncIterator[AsyncSession]:
    """Used outside of FastAPI's DI system (Celery tasks, scripts).

    Guarantees the session is created and closed within a single,
    bounded scope so nothing can leak between Celery task executions.
    """
    factory = get_session_factory()
    async with factory() as session:
        yield session


def get_engine():
    """The process engine, or None before init (ops introspection only)."""
    return _engine


async def dispose_engine() -> None:
    global _engine
    if _engine is not None:
        await _engine.dispose()
        _engine = None


@asynccontextmanager
async def new_worker_session_context() -> AsyncIterator[AsyncSession]:
    """Used exclusively by Celery tasks (via async_bridge.run_async).

    Celery's threads pool runs each task in its own OS thread, and
    async_bridge.run_async() gives each task execution a brand-new
    event loop (asyncio.run()). asyncpg connections are bound to the
    loop that created them, so a *shared, pooled* engine (correct for
    FastAPI's single long-lived event loop) is UNSAFE here: a
    connection checked out on thread A's loop can be handed back to
    thread B's loop by the pool, and asyncpg rejects it at ping time
    ("attached to a different loop").

    The fix is NullPool: every task gets a fresh connection, created
    and torn down entirely within its own run_async() call, never
    reused across loops/threads. This is deliberately a different
    engine construction path from init_engine()/get_session_factory(),
    which remain correct and unchanged for the FastAPI process.
    """
    async with worker_session_factory() as factory:
        async with factory() as session:
            yield session


@asynccontextmanager
async def worker_session_factory() -> AsyncIterator[async_sessionmaker]:
    """A session factory on a NullPool engine owned by the current
    run_async() loop, for worker code that opens several sessions (e.g.
    concurrently). Same loop-safety reasoning as
    new_worker_session_context(); the engine is disposed on exit."""
    from sqlalchemy.pool import NullPool

    settings = get_settings()
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    from app.database.query_monitor import install_query_monitor

    install_query_monitor(engine, settings.db_slow_query_ms)
    try:
        yield async_sessionmaker(bind=engine, expire_on_commit=False, class_=AsyncSession)
    finally:
        await engine.dispose()
