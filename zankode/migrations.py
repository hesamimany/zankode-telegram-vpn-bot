# -*- coding: utf-8 -*-
"""Versioned schema migrations.

`init_db()` still owns the original v1 schema (it has to, for databases that
predate this table). Everything newer is expressed as an ordered migration here
and recorded in ``schema_migrations``. Each migration is idempotent and uses
portable SQL/helpers so SQLite and PostgreSQL run the same code.

Adding a feature:
1. append a ``(version, name, fn)`` tuple to :data:`MIGRATIONS` (versions are
   strictly increasing);
2. write ``fn(c)`` using ``ensure_column`` for columns and ``c.executescript``
   for tables (``db.to_pg_sql`` translates AUTOINCREMENT/INTEGER for Postgres);
3. call ``ensure_column``/table creation in the feature module only if you need
   to read the row before migration ran on a test fixture.
"""

from __future__ import annotations

from typing import Callable

from .utils import now

Migration = tuple[int, str, Callable]


def _ensure_column(c, table: str, column: str, ddl: str) -> None:
    """Local copy of storage.ensure_column to avoid an import cycle."""
    if hasattr(c, "table_columns"):
        cols = set(c.table_columns(table))
    else:
        try:
            cols = {r["name"] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
        except Exception:
            cols = set()
    if column not in cols:
        c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


# ---- v2: expiry reminders, auto-renew, usage alerts -------------------------

def _v2_lifecycle(c) -> None:
    _ensure_column(c, "orders", "auto_renew", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(c, "orders", "auto_renew_attempt_at", "TEXT")
    _ensure_column(c, "orders", "expiry_remind_stage", "TEXT NOT NULL DEFAULT ''")
    c.executescript("""
        CREATE TABLE IF NOT EXISTS usage_alerts(
            order_id INTEGER NOT NULL,
            stage TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY(order_id, stage)
        );
        CREATE TABLE IF NOT EXISTS quota_addons(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            gb DOUBLE PRECISION NOT NULL DEFAULT 0,
            amount INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_quota_addons_order ON quota_addons(order_id, created_at);
    """)


# ---- v3: loyalty points / cashback -----------------------------------------

def _v3_loyalty(c) -> None:
    c.executescript("""
        CREATE TABLE IF NOT EXISTS loyalty_accounts(
            user_id INTEGER PRIMARY KEY,
            points INTEGER NOT NULL DEFAULT 0,
            lifetime_points INTEGER NOT NULL DEFAULT 0,
            tier TEXT NOT NULL DEFAULT 'bronze',
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS loyalty_ledger(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            points INTEGER NOT NULL,
            kind TEXT NOT NULL,
            reference_type TEXT NOT NULL DEFAULT '',
            reference_id INTEGER,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_loyalty_ledger_user ON loyalty_ledger(user_id, id DESC);
        CREATE UNIQUE INDEX IF NOT EXISTS uq_loyalty_order_award
            ON loyalty_ledger(reference_type, reference_id, kind)
            WHERE reference_type='order' AND kind='earn' AND reference_id IS NOT NULL;
    """)


# ---- v4: campaign promo links ----------------------------------------------

def _v4_campaigns(c) -> None:
    _ensure_column(c, "orders", "campaign_id", "INTEGER")
    _ensure_column(c, "orders", "campaign_code", "TEXT NOT NULL DEFAULT ''")
    c.executescript("""
        CREATE TABLE IF NOT EXISTS campaigns(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL DEFAULT '',
            coupon_code TEXT NOT NULL DEFAULT '',
            discount_percent INTEGER NOT NULL DEFAULT 0,
            max_redemptions INTEGER NOT NULL DEFAULT 0,
            redemptions INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS campaign_visits(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            campaign_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(campaign_id, user_id)
        );
        CREATE INDEX IF NOT EXISTS idx_campaign_visits_campaign ON campaign_visits(campaign_id);
        CREATE TABLE IF NOT EXISTS campaign_attributions(
            user_id INTEGER PRIMARY KEY,
            campaign_id INTEGER NOT NULL,
            campaign_code TEXT NOT NULL DEFAULT '',
            coupon_code TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
    """)


# ---- v5: ticket tags -------------------------------------------------------

def _v5_ticket_tags(c) -> None:
    _ensure_column(c, "tickets", "tags", "TEXT NOT NULL DEFAULT ''")


# ---- v6: config portal tokens ----------------------------------------------

def _v6_portal(c) -> None:
    c.executescript("""
        CREATE TABLE IF NOT EXISTS portal_tokens(
            token TEXT PRIMARY KEY,
            order_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_portal_tokens_order ON portal_tokens(order_id);
    """)


# ---- v7: backup audit ------------------------------------------------------

def _v7_backup_runs(c) -> None:
    c.executescript("""
        CREATE TABLE IF NOT EXISTS backup_runs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT NOT NULL DEFAULT '',
            sha256 TEXT NOT NULL DEFAULT '',
            size INTEGER NOT NULL DEFAULT 0,
            encrypted INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'ok',
            detail TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
    """)


# ---- v8: loyalty redemption / settings seed --------------------------------

def _v8_portal_touch(c) -> None:
    _ensure_column(c, "portal_tokens", "last_viewed_at", "TEXT")


# ---- v9: customer-named services -------------------------------------------

def _v9_service_alias(c) -> None:
    _ensure_column(c, "orders", "service_alias", "TEXT NOT NULL DEFAULT ''")


def _v10_user_language(c) -> None:
    """Per-user interface language ("" = follow the global ui_language setting)."""
    _ensure_column(c, "users", "language", "TEXT NOT NULL DEFAULT ''")


def _v11_loyalty_streaks(c) -> None:
    """Daily check-in streak per user (see features/loyalty.py)."""
    c.executescript("""
        CREATE TABLE IF NOT EXISTS loyalty_streaks(
            user_id INTEGER PRIMARY KEY,
            last_day TEXT NOT NULL,
            streak INTEGER NOT NULL DEFAULT 0
        );
    """)


def _v13_user_reminders(c) -> None:
    """Per-user switch for proactive reminders (expiry, win-back, trial nudge)."""
    _ensure_column(c, "users", "reminders_enabled", "INTEGER NOT NULL DEFAULT 1")


def _v12_provision_queue(c) -> None:
    """Retry outbox for paid orders whose 3X-UI provisioning failed."""
    c.executescript("""
        CREATE TABLE IF NOT EXISTS provision_queue(
            order_id INTEGER PRIMARY KEY,
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at TEXT NOT NULL,
            last_error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
    """)


MIGRATIONS: list[Migration] = [
    (2, "lifecycle_auto_renew_usage", _v2_lifecycle),
    (3, "loyalty_program", _v3_loyalty),
    (4, "campaign_promo_links", _v4_campaigns),
    (5, "ticket_tags", _v5_ticket_tags),
    (6, "config_portal_tokens", _v6_portal),
    (7, "backup_runs", _v7_backup_runs),
    (8, "portal_last_viewed", _v8_portal_touch),
    (9, "service_alias", _v9_service_alias),
    (10, "user_language", _v10_user_language),
    (11, "loyalty_streaks", _v11_loyalty_streaks),
    (12, "provision_queue", _v12_provision_queue),
    (13, "user_reminders", _v13_user_reminders),
]

BASELINE_VERSION = 1
LATEST_VERSION = max(v for v, _, _ in MIGRATIONS)


def applied_versions(c) -> set[int]:
    """Versions already recorded, tolerating a database without the table."""
    try:
        rows = c.execute("SELECT version FROM schema_migrations").fetchall()
    except Exception:
        return set()
    return {int(r["version"] if hasattr(r, "keys") else r[0]) for r in rows}


def ensure_migration_table(c) -> None:
    c.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations("
        "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
    )


def apply_migrations(c) -> list[int]:
    """Run every pending migration and return the versions applied this call.

    A freshly-created database already has the v1 schema from ``init_db()``;
    the baseline row is recorded before the newer migrations run. Calling this
    twice is a no-op for the versions already present.
    """
    ensure_migration_table(c)
    done = applied_versions(c)
    applied: list[int] = []
    if BASELINE_VERSION not in done:
        c.execute(
            "INSERT INTO schema_migrations(version,name,applied_at) VALUES(?,?,?)",
            (BASELINE_VERSION, "baseline_schema", now()),
        )
        done.add(BASELINE_VERSION)
        applied.append(BASELINE_VERSION)
    for version, name, fn in MIGRATIONS:
        if version in done:
            continue
        fn(c)
        c.execute(
            "INSERT INTO schema_migrations(version,name,applied_at) VALUES(?,?,?)",
            (version, name, now()),
        )
        applied.append(version)
    return applied
