"""
Async database engine + session management (SQLAlchemy 2.0 style).

Works out of the box with SQLite (aiosqlite) and, if `DATABASE_URL` is
pointed at Postgres, with asyncpg — no code changes required.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from config import get_settings

settings = get_settings()
# Plain print (not logger) on purpose: this runs at import time, before
# setup_logging() has configured any handlers, so a logger call here could
# be silently dropped. This line exists specifically so `DATABASE_URL`
# mismatches (relative vs absolute paths) are impossible to miss in
# `docker compose logs backend`.
print(f"[database.session] Using DATABASE_URL={settings.database_url}")  # noqa: T201

_connect_args = {"check_same_thread": False, "timeout": 30} if settings.database_url.startswith("sqlite") else {}

engine = create_async_engine(
    settings.database_url,
    echo=False,
    pool_pre_ping=True,
    connect_args=_connect_args,
)

if settings.database_url.startswith("sqlite"):
    from sqlalchemy import event

    @event.listens_for(engine.sync_engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record) -> None:  # pragma: no cover - trivial
        # WAL: readers (dashboard) never block the writer (poller) and commits
        # are much cheaper. synchronous=NORMAL is safe with WAL.
        cur = dbapi_conn.cursor()
        for pragma in (
            "journal_mode=WAL", "synchronous=NORMAL", "busy_timeout=30000", "temp_store=MEMORY",
            "cache_size=-131072",   # 128 MB page cache
            "mmap_size=536870912",  # 512 MB memory-mapped reads
        ):
            cur.execute(f"PRAGMA {pragma}")
        cur.close()

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    expire_on_commit=False,
    autoflush=False,
)


class Base(DeclarativeBase):
    """Shared declarative base for all ORM models."""


async def init_db() -> None:
    """Create all tables if they don't exist yet.

    For a hobby / single-Pi deployment this is intentionally simpler than
    wiring up Alembic migrations. If the schema needs to evolve later,
    introducing Alembic is the recommended next step (see docs/API.md).
    """
    # Import models so they're registered on Base.metadata before create_all.
    from database import models  # noqa: F401

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_add_missing_columns)


def _add_missing_columns(sync_conn) -> None:
    """Tiny forward-only migration: `create_all` never alters existing
    tables, so columns added in later versions are added here if missing."""
    from sqlalchemy import inspect, text

    inspector = inspect(sync_conn)
    existing = {c["name"] for c in inspector.get_columns("search_filters")}
    if "source_url" not in existing:
        sync_conn.execute(
            text("ALTER TABLE search_filters ADD COLUMN source_url VARCHAR(2048) NOT NULL DEFAULT ''")
        )
    if "autobuy_enabled" not in existing:
        sync_conn.execute(text("ALTER TABLE search_filters ADD COLUMN autobuy_enabled BOOLEAN NOT NULL DEFAULT 0"))
    if "autobuy_discord_user_id" not in existing:
        sync_conn.execute(text("ALTER TABLE search_filters ADD COLUMN autobuy_discord_user_id VARCHAR(32) NOT NULL DEFAULT ''"))
    if "autobuy_max_price" not in existing:
        sync_conn.execute(text("ALTER TABLE search_filters ADD COLUMN autobuy_max_price FLOAT"))
    if "discord_owner_id" not in existing:
        sync_conn.execute(text("ALTER TABLE search_filters ADD COLUMN discord_owner_id VARCHAR(32) NOT NULL DEFAULT ''"))

    # Hot path: "was this (filter, listing) already notified?" runs for every match.
    sync_conn.execute(text("CREATE INDEX IF NOT EXISTS ix_notifications_filter_listing "
                           "ON notifications (filter_id, listing_id)"))


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency yielding a request-scoped session.

    Commits automatically once the request handler returns without raising;
    rolls back on any exception. Endpoint code should use `db.add()` /
    `db.flush()` (flush is enough to get e.g. an autoincrement id back) and
    NOT call `db.commit()` itself - this is the single place that owns the
    transaction boundary for the whole request.
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


@asynccontextmanager
async def session_scope() -> AsyncGenerator[AsyncSession, None]:
    """Context manager for use outside of request handling (e.g. the poller)."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
