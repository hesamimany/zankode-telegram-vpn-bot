"""Engine/session plumbing that behaves identically on SQLite and PostgreSQL.

Two dialect differences matter enough to handle explicitly:

1. **Atom storage.** An 18-decimal token makes one USDT equal 1e18 atoms, so a
   $1000 BSC invoice is 1e21 — past the int64 ceiling. ``BigInteger`` would
   overflow and SQLite ``NUMERIC`` silently degrades to a float, losing atoms.
   ``AtomAmount`` therefore stores the canonical decimal string and converts in
   Python. All money arithmetic happens in Python; SQL never aggregates atoms.

2. **Write concurrency.** SQLite needs WAL + a busy timeout + ``BEGIN
   IMMEDIATE`` to avoid ``database is locked`` under a watcher and two bots.
   PostgreSQL needs ``SELECT ... FOR UPDATE SKIP LOCKED`` so multiple watcher
   replicas never process the same invoice twice.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import DateTime, Engine, String, TypeDecorator, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

log = logging.getLogger(__name__)


class AtomAmount(TypeDecorator[int]):
    """Exact integer storage for token atom counts, on every dialect."""

    impl = String(78)
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"atom amounts must be int, got {type(value).__name__}")
        return str(value)

    def process_result_value(self, value: Any, dialect: Any) -> int | None:
        if value is None:
            return None
        return int(value)


def _is_sqlite(url: str) -> bool:
    return url.startswith("sqlite")


class UtcDateTime(TypeDecorator[datetime]):
    """Timezone-aware UTC datetimes on every dialect.

    SQLite has no native timezone support and silently returns naive datetimes,
    which makes ``now > invoice.expires_at`` raise once the row has been
    reloaded from disk. Every timestamp in this schema goes through here, so
    comparisons are always aware-vs-aware.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


def make_engine(db_url: str, *, echo: bool = False) -> Engine:
    if db_url.startswith("sqlite"):
        engine = create_engine(
            db_url,
            echo=echo,
            future=True,
            connect_args={"timeout": 30, "check_same_thread": False},
        )

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn: Any, _record: Any) -> None:
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=30000")
            cur.close()

        return engine

    return create_engine(
        db_url,
        echo=echo,
        future=True,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
    )


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


@contextmanager
def write_transaction(session: Session) -> Iterator[Session]:
    """Transaction that takes the write lock up front on SQLite.

    Deferred transactions upgrade to a write lock lazily, which is exactly how
    SQLite produces ``database is locked`` under concurrent writers. Starting
    with ``BEGIN IMMEDIATE`` serialises writers cleanly instead.
    """
    if session.bind is not None and session.bind.dialect.name == "sqlite":
        session.execute(text("BEGIN IMMEDIATE"))
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
    else:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise


def init_schema(engine: Engine) -> None:
    from .models import Base

    Base.metadata.create_all(engine)


def dialect_name(engine: Engine) -> str:
    return engine.dialect.name


__all__ = [
    "AtomAmount",
    "dialect_name",
    "init_schema",
    "make_engine",
    "make_session_factory",
    "write_transaction",
]
