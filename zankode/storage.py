# -*- coding: utf-8 -*-
"""SQLite schema, migrations, repositories, and transactional domain operations."""

from .config import *
from .utils import *
from . import db as _dbmod
import json
from . import wheel as wheelmod
from .db import (Row, connect, is_postgres, INTEGRITY_ERRORS,
                 DATABASE_ERRORS, SYNC_SEQUENCES_SQL)


class _ManagedSQLiteConnection(sqlite3.Connection):
    """Commit/rollback like sqlite3.Connection, then actually close after `with`."""

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def db():
    """Open a connection on the configured backend (SQLite by default)."""
    if is_postgres():
        return connect(DB_PATH)
    c = _dbmod.connect_sqlite(DB_PATH, factory=_ManagedSQLiteConnection, timeout=20)
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA busy_timeout=20000")
    c.execute("PRAGMA synchronous=FULL")
    c.execute("PRAGMA secure_delete=ON")
    c.execute("PRAGMA temp_store=MEMORY")
    return c

def ensure_column(c, table: str, column: str, ddl: str):
    """Add a column when missing, on either backend."""
    if hasattr(c, "table_columns"):
        cols = set(c.table_columns(table))
    else:
        try:
            cols = {r["name"] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
        except Exception:
            cols = set()
    if column not in cols:
        c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

def _backfill_products(c) -> None:
    """Give every pre-catalog plan a product row so the two-level model is total.

    Legacy plans keep their old title/description; those move to the product and
    the plan keeps an empty variant label. Idempotent: only plans with no
    product_id are touched, so plans created directly by old code paths stay
    readable through the display-title fallback.
    """
    rows = c.execute(
        "SELECT id,title,description,is_active,created_at FROM plans "
        "WHERE product_id IS NULL ORDER BY id"
    ).fetchall()
    for r in rows:
        n = now()
        created = r["created_at"] or n
        product_id = _insert_returning_id(
            c,
            "INSERT INTO products(title,category_id,kind,description,is_active,sort_order,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                str(r["title"] or "")[:200], None, "vpn",
                str(r["description"] or "")[:2000],
                1 if r["is_active"] is None else int(r["is_active"]),
                int(r["id"]), created, n,
            ),
        )
        c.execute(
            "UPDATE plans SET product_id=?,updated_at=? WHERE id=?",
            (product_id, n, int(r["id"])),
        )


def _migrate_test_claims_nullable(c: sqlite3.Connection) -> None:
    """Allow xui-mode test claims, which have no inventory row.

    The original schema declares inventory_id NOT NULL with a FK to
    test_inventory, so a 3x-ui-mode claim (inventory_id 0/NULL) violates it.
    SQLite cannot drop NOT NULL or a FK in place, so rebuild the table.

    Runs with foreign_keys=OFF on purpose: the rebuild temporarily drops the
    rows the FK would otherwise protect, and PRAGMA foreign_keys is a no-op
    inside a transaction, so this must be called before one starts.
    """
    cols = {r["name"]: r for r in c.execute("PRAGMA table_info(test_claims)").fetchall()}
    if not cols or not cols.get("inventory_id"):
        return
    if not cols["inventory_id"]["notnull"]:
        return                                  # already migrated

    c.executescript("""
        PRAGMA foreign_keys=OFF;
        BEGIN;
        CREATE TABLE IF NOT EXISTS test_claims_new(
            user_id INTEGER PRIMARY KEY,
            inventory_id INTEGER,
            config_text TEXT NOT NULL,
            claimed_at TEXT NOT NULL,
            client_email TEXT,
            sub_id TEXT,
            mode TEXT NOT NULL DEFAULT 'inventory',
            FOREIGN KEY(user_id) REFERENCES users(user_id)
        );
        INSERT INTO test_claims_new
            (user_id, inventory_id, config_text, claimed_at, client_email, sub_id, mode)
        SELECT user_id, inventory_id, config_text, claimed_at,
               %s, %s, %s
        FROM test_claims;
        DROP TABLE test_claims;
        ALTER TABLE test_claims_new RENAME TO test_claims;
        COMMIT;
        PRAGMA foreign_keys=ON;
    """ % (
        "client_email" if "client_email" in cols else "NULL",
        "sub_id" if "sub_id" in cols else "NULL",
        "COALESCE(mode,'inventory')" if "mode" in cols else "'inventory'",
    ))


def _run_migrations_postgres() -> None:
    """Backend-specific upgrades for PostgreSQL.

    init_db() already runs dialect-aware ``ensure_column`` calls, which covers
    added columns. The statements below cover the cases SQLite expresses
    differently (AUTOINCREMENT -> identity, nullable inventory_id).
    """
    with connect(DB_PATH) as c:
        cols = c.table_columns("test_claims")
        if cols.get("inventory_id", {}).get("notnull"):
            try:
                c.execute("ALTER TABLE test_claims ALTER COLUMN inventory_id DROP NOT NULL")
            except Exception as exc:      # pragma: no cover - depends on state
                log.warning("could not drop NOT NULL on test_claims.inventory_id: %s", exc)

        # SQLite INTEGER is 64-bit and stores Telegram ids (~10^10) and byte
        # counters; Postgres INTEGER is 32-bit and raises
        # NumericValueOutOfRange. Widen any column the old schema left narrow.
        for table in c.table_names():
            for col, meta in c.table_columns(table).items():
                if str(meta.get("type", "")).lower() in {"integer", "smallint"}:
                    try:
                        c.execute(f"ALTER TABLE {table} ALTER COLUMN {col} TYPE BIGINT")
                    except Exception as exc:      # pragma: no cover
                        log.warning("could not widen %s.%s: %s", table, col, exc)

        # Self-heal after any manual import: sequences left pointing at 1
        # make the next INSERT fail with a duplicate key.
        try:
            c.execute(SYNC_SEQUENCES_SQL)
        except Exception as exc:          # pragma: no cover
            log.warning("could not sync identity sequences: %s", exc)

        # Fractional durations and quotas (0.5 days = 12h, 0.48828125 GB =
        # 500 MB) need a floating type on a strict engine.
        for table, col in (
            ("plans", "duration_days"), ("plans", "xui_traffic_gb"),
            ("orders", "duration_days"), ("orders", "xui_traffic_gb_snapshot"),
        ):
            current = c.table_columns(table).get(col, {}).get("type", "")
            if current and current.lower() in {"integer", "bigint", "smallint"}:
                try:
                    c.execute(f"ALTER TABLE {table} ALTER COLUMN {col} TYPE DOUBLE PRECISION")
                except Exception as exc:  # pragma: no cover
                    log.warning("could not widen %s.%s: %s", table, col, exc)


def _insert_returning_id(c, sql: str, params=()) -> int:
    """INSERT returning the new row id, on either backend.

    SQLite exposes cursor.lastrowid; Postgres needs RETURNING id.
    """
    if hasattr(c, "insert_returning_id"):
        return int(c.insert_returning_id(sql, params))
    cur = c.execute(sql, params)
    return int(cur.lastrowid)


def init_db():
    # Schema upgrades run before the main transaction. Each engine has its own
    # path: SQLite cannot alter columns in place, Postgres can.
    if is_postgres():
        _run_migrations_postgres()
    else:
        _c = sqlite3.connect(DB_PATH, timeout=20)
        _c.row_factory = sqlite3.Row
        try:
            _migrate_test_claims_nullable(_c)
        finally:
            _c.close()

    with db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            full_name TEXT NOT NULL,
            is_blocked INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            test_review_required INTEGER NOT NULL DEFAULT 0,
            test_review_reason TEXT,
            wallet_balance INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS settings(
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS plans(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            price INTEGER NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            duration_days INTEGER NOT NULL DEFAULT 30,
            provision_mode TEXT NOT NULL DEFAULT 'inventory',
            xui_inbound_ids TEXT NOT NULL DEFAULT '',
            xui_traffic_gb INTEGER NOT NULL DEFAULT 0,
            xui_ip_limit INTEGER NOT NULL DEFAULT 1,
            stock_limit INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            product_id INTEGER,
            no_expiry INTEGER NOT NULL DEFAULT 0,
            allow_renew INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS plan_categories(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS products(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            category_id INTEGER,
            kind TEXT NOT NULL DEFAULT 'vpn',
            description TEXT NOT NULL DEFAULT '',
            is_active INTEGER NOT NULL DEFAULT 1,
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(category_id) REFERENCES plan_categories(id) ON DELETE SET NULL
        );
        CREATE TABLE IF NOT EXISTS inventory(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            plan_id INTEGER NOT NULL,
            config_text TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'available',
            order_id INTEGER,
            created_at TEXT NOT NULL,
            used_at TEXT,
            FOREIGN KEY(plan_id) REFERENCES plans(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS coupons(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            kind TEXT NOT NULL,
            value INTEGER NOT NULL,
            max_uses INTEGER NOT NULL DEFAULT 0,
            used_count INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            expires_at TEXT,
            min_amount INTEGER NOT NULL DEFAULT 0,
            max_discount INTEGER NOT NULL DEFAULT 0,
            scope_type TEXT NOT NULL DEFAULT 'all',
            scope_id INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS coupon_uses(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            coupon_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            order_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(coupon_id,user_id),
            FOREIGN KEY(coupon_id) REFERENCES coupons(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS wheel_spins(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            sector INTEGER NOT NULL,
            prize_label TEXT NOT NULL,
            prize_kind TEXT NOT NULL,
            prize_value INTEGER NOT NULL DEFAULT 0,
            cost INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS orders(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            plan_id INTEGER,
            plan_title TEXT NOT NULL,
            base_amount INTEGER NOT NULL,
            discount_amount INTEGER NOT NULL DEFAULT 0,
            final_amount INTEGER NOT NULL,
            coupon_code TEXT,
            status TEXT NOT NULL,
            receipt_file_id TEXT,
            rejection_reason TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            approved_at TEXT,
            completed_at TEXT,
            duration_days INTEGER NOT NULL DEFAULT 30,
            purchased_at TEXT,
            service_activated_at TEXT,
            expires_at TEXT,
            time_source TEXT,
            renew_parent_order_id INTEGER,
            service_root_order_id INTEGER,
            service_owner_user_id INTEGER,
            provision_mode_snapshot TEXT NOT NULL DEFAULT 'inventory',
            xui_inbound_ids_snapshot TEXT NOT NULL DEFAULT '',
            xui_traffic_gb_snapshot INTEGER NOT NULL DEFAULT 0,
            xui_ip_limit_snapshot INTEGER NOT NULL DEFAULT 1,
            remote_applied_at TEXT,
            expiry_warned_at TEXT,
            expired_notified_at TEXT,
            receipt_unique_id TEXT,
            delivered_config TEXT,
            delivered_file_id TEXT,
            delivered_file_type TEXT,
            delivery_attempts INTEGER NOT NULL DEFAULT 0,
            no_expiry_snapshot INTEGER NOT NULL DEFAULT 0,
            is_gift INTEGER NOT NULL DEFAULT 0,
            payer_card TEXT,
            payer_card_bank TEXT,
            payment_method TEXT NOT NULL DEFAULT 'card',
            card_id INTEGER,
            card_number_snapshot TEXT,
            card_holder_snapshot TEXT,
            crypto_invoice_id TEXT,
            crypto_chain TEXT,
            crypto_asset TEXT,
            crypto_amount TEXT,
            crypto_address TEXT,
            crypto_expected_atoms TEXT,
            crypto_expires_at TEXT,
            crypto_network TEXT NOT NULL DEFAULT 'mainnet',
            crypto_status TEXT,
            crypto_settled_at TEXT,
            FOREIGN KEY(user_id) REFERENCES users(user_id),
            FOREIGN KEY(service_owner_user_id) REFERENCES users(user_id)
        );
        CREATE TABLE IF NOT EXISTS tickets(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            category TEXT NOT NULL DEFAULT 'other',
            subject TEXT,
            priority TEXT NOT NULL DEFAULT 'normal',
            assigned_to INTEGER,
            unread_admin INTEGER NOT NULL DEFAULT 0,
            unread_user INTEGER NOT NULL DEFAULT 0,
            first_response_at TEXT,
            ack_at TEXT,
            escalated_at TEXT,
            nudged_at TEXT,
            closed_by INTEGER,
            rating INTEGER,
            rating_comment TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            closed_at TEXT,
            FOREIGN KEY(user_id) REFERENCES users(user_id)
        );
        CREATE TABLE IF NOT EXISTS ticket_messages(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ticket_id INTEGER NOT NULL,
            sender_id INTEGER,
            direction TEXT NOT NULL DEFAULT 'in',
            kind TEXT NOT NULL DEFAULT 'text',
            body TEXT,
            file_id TEXT,
            tg_message_id INTEGER,
            created_at TEXT NOT NULL,
            seen_at TEXT,
            FOREIGN KEY(ticket_id) REFERENCES tickets(id)
        );
        CREATE TABLE IF NOT EXISTS actions(
            user_id INTEGER PRIMARY KEY,
            action TEXT NOT NULL,
            payload TEXT,
            created_ts INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS admin_undo(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            admin_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            entity INTEGER NOT NULL,
            payload TEXT,
            created_ts INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS admin_batch(
            admin_id INTEGER PRIMARY KEY,
            order_ids TEXT NOT NULL,
            updated_ts INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS audit(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor_id INTEGER,
            action TEXT NOT NULL,
            details TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS referrals(
            -- One referrer per user: whoever's link they first joined with.
            referred_user_id INTEGER PRIMARY KEY,
            referrer_user_id INTEGER NOT NULL,
            joined_at TEXT NOT NULL,
            qualified_at TEXT,
            -- Commission rate frozen at join time; later setting changes only
            -- affect new joins.
            rate_percent INTEGER,
            FOREIGN KEY(referred_user_id) REFERENCES users(user_id),
            FOREIGN KEY(referrer_user_id) REFERENCES users(user_id)
        );
        CREATE TABLE IF NOT EXISTS referral_rewards(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_user_id INTEGER NOT NULL,
            milestone INTEGER NOT NULL,
            coupon_code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            created_at TEXT NOT NULL,
            used_at TEXT,
            UNIQUE(owner_user_id, milestone),
            FOREIGN KEY(owner_user_id) REFERENCES users(user_id)
        );
        CREATE TABLE IF NOT EXISTS referral_commissions(
            order_id INTEGER PRIMARY KEY,
            referrer_user_id INTEGER NOT NULL,
            referred_user_id INTEGER NOT NULL,
            purchase_amount INTEGER NOT NULL,
            commission_amount INTEGER NOT NULL,
            buyer_bonus_amount INTEGER NOT NULL DEFAULT 0,
            -- The frozen rate this payout used, for reconciliation.
            rate_percent INTEGER,
            created_at TEXT NOT NULL,
            FOREIGN KEY(order_id) REFERENCES orders(id),
            FOREIGN KEY(referrer_user_id) REFERENCES users(user_id),
            FOREIGN KEY(referred_user_id) REFERENCES users(user_id)
        );
        CREATE TABLE IF NOT EXISTS stock_alerts(
            plan_id INTEGER PRIMARY KEY,
            last_level INTEGER NOT NULL,
            alerted_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS test_inventory(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            config_text TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'available',
            claimed_by INTEGER,
            created_at TEXT NOT NULL,
            claimed_at TEXT,
            FOREIGN KEY(claimed_by) REFERENCES users(user_id)
        );
        CREATE TABLE IF NOT EXISTS broadcast_jobs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor_id INTEGER,
            kind TEXT NOT NULL DEFAULT 'all',
            label TEXT NOT NULL DEFAULT '',
            from_chat_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            recipients TEXT NOT NULL DEFAULT '[]',
            cursor INTEGER NOT NULL DEFAULT 0,
            sent INTEGER NOT NULL DEFAULT 0,
            blocked INTEGER NOT NULL DEFAULT 0,
            failed INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'running',
            status_chat_id INTEGER,
            status_message_id INTEGER,
            last_error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            finished_at TEXT
        );
        CREATE TABLE IF NOT EXISTS test_claims(
            user_id INTEGER PRIMARY KEY,
            -- nullable: 3x-ui-mode claims have no inventory row
            inventory_id INTEGER REFERENCES test_inventory(id),
            config_text TEXT NOT NULL,
            claimed_at TEXT NOT NULL,
            FOREIGN KEY(user_id) REFERENCES users(user_id)
        );
        CREATE TABLE IF NOT EXISTS user_notes(
            user_id INTEGER PRIMARY KEY,
            note TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS test_reviews(
            user_id INTEGER PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'pending',
            reason TEXT,
            requested_at TEXT NOT NULL,
            reviewed_at TEXT,
            reviewed_by INTEGER,
            FOREIGN KEY(user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS wallet_transactions(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            tx_type TEXT NOT NULL,
            reference_type TEXT,
            reference_id INTEGER,
            note TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY(user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS wallet_topups(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'awaiting_receipt',
            receipt_file_id TEXT,
            receipt_unique_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            approved_at TEXT,
            rejection_reason TEXT,
            FOREIGN KEY(user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS gift_codes(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL UNIQUE,
            buyer_user_id INTEGER NOT NULL,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            status TEXT NOT NULL DEFAULT 'active',
            recipient_user_id INTEGER,
            created_at TEXT NOT NULL,
            redeemed_at TEXT,
            FOREIGN KEY(order_id) REFERENCES orders(id) ON DELETE CASCADE,
            FOREIGN KEY(buyer_user_id) REFERENCES users(user_id),
            FOREIGN KEY(recipient_user_id) REFERENCES users(user_id)
        );

        CREATE TABLE IF NOT EXISTS xui_services(
            order_id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            plan_id INTEGER,
            client_email TEXT NOT NULL,
            client_uuid TEXT,
            sub_id TEXT,
            inbound_ids TEXT NOT NULL DEFAULT '',
            total_bytes INTEGER NOT NULL DEFAULT 0,
            expiry_ms INTEGER NOT NULL DEFAULT 0,
            ip_limit INTEGER NOT NULL DEFAULT 0,
            remote_status TEXT NOT NULL DEFAULT 'active',
            last_used_bytes INTEGER NOT NULL DEFAULT 0,
            last_sync_at TEXT,
            last_error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(order_id) REFERENCES orders(id) ON DELETE CASCADE,
            FOREIGN KEY(user_id) REFERENCES users(user_id),
            FOREIGN KEY(plan_id) REFERENCES plans(id)
        );
        CREATE INDEX IF NOT EXISTS idx_xui_services_user ON xui_services(user_id,updated_at);
        CREATE INDEX IF NOT EXISTS idx_xui_services_email ON xui_services(client_email);

        CREATE TABLE IF NOT EXISTS admins(
            user_id INTEGER PRIMARY KEY,
            role TEXT NOT NULL DEFAULT 'support',
            granted_by INTEGER,
            created_at TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1
        );

        -- Where every admin work card went. A review card (receipt, wallet
        -- top-up, ticket, manual-delivery request) is fanned out as one message
        -- per admin; without this row nothing can update or retire the other
        -- admins' copies, which is how two people ended up acting on the same
        -- payment. `resolve_admin_alerts()` retires them.
        CREATE TABLE IF NOT EXISTS admin_alerts(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            entity_id INTEGER NOT NULL,
            admin_id INTEGER NOT NULL,
            chat_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            has_photo INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            resolved_at TEXT,
            resolved_by INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_admin_alerts_target ON admin_alerts(kind,entity_id,resolved_at);

        -- Card-to-card destination cards. Exactly one row may be active: the
        -- partial unique index below is the invariant, not a convention.
        CREATE TABLE IF NOT EXISTS payment_cards(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            card_number TEXT NOT NULL,
            holder TEXT NOT NULL DEFAULT '',
            bank TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            is_active INTEGER NOT NULL DEFAULT 0,
            in_shuffle INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS uq_payment_cards_number ON payment_cards(card_number);
        CREATE UNIQUE INDEX IF NOT EXISTS uq_payment_cards_active ON payment_cards(is_active) WHERE is_active=1;

        CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
        CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id);
        CREATE INDEX IF NOT EXISTS idx_stock ON inventory(plan_id,status);
        CREATE INDEX IF NOT EXISTS idx_tickets ON tickets(status);
        CREATE INDEX IF NOT EXISTS idx_tickets_user_status ON tickets(user_id,status);
        CREATE INDEX IF NOT EXISTS idx_ticket_messages_ticket ON ticket_messages(ticket_id,id);
        CREATE INDEX IF NOT EXISTS idx_referrals_referrer ON referrals(referrer_user_id);
        CREATE INDEX IF NOT EXISTS idx_referral_rewards_owner ON referral_rewards(owner_user_id);
        CREATE INDEX IF NOT EXISTS idx_referral_commissions_referrer ON referral_commissions(referrer_user_id,created_at);
        CREATE INDEX IF NOT EXISTS idx_referral_commissions_referred ON referral_commissions(referred_user_id,created_at);
        """)

        # Safe migrations for existing config_shop.db
        # Fractional quotas and durations (0.5 GB, 0.5 days) are stored as REAL.
        #
        # No schema change is needed: these columns are declared INTEGER, but
        # SQLite's type affinity keeps a value that cannot be losslessly
        # converted to an integer as REAL, so 0.5 persists alongside existing
        # whole numbers. (SQLite has no ALTER COLUMN TYPE; a table rebuild would
        # be the only way to change the declaration, which is not worth it.)
        # tests/test_decimals.py::SqliteAffinityTests proves this holds.

        ensure_column(c, "test_claims", "client_email", "TEXT")
        ensure_column(c, "test_claims", "sub_id", "TEXT")
        ensure_column(c, "test_claims", "mode", "TEXT NOT NULL DEFAULT 'inventory'")
        ensure_column(c, "plans", "duration_days", "INTEGER NOT NULL DEFAULT 30")
        ensure_column(c, "plans", "provision_mode", "TEXT NOT NULL DEFAULT 'inventory'")
        ensure_column(c, "plans", "xui_inbound_ids", "TEXT NOT NULL DEFAULT ''")
        ensure_column(c, "plans", "xui_traffic_gb", "INTEGER NOT NULL DEFAULT 0")
        ensure_column(c, "plans", "xui_ip_limit", "INTEGER NOT NULL DEFAULT 1")
        ensure_column(c, "plans", "stock_limit", "INTEGER NOT NULL DEFAULT 0")
        ensure_column(c, "plans", "product_id", "INTEGER")
        ensure_column(c, "plans", "no_expiry", "INTEGER NOT NULL DEFAULT 0")
        ensure_column(c, "plans", "allow_renew", "INTEGER NOT NULL DEFAULT 1")
        ensure_column(c, "orders", "duration_days", "INTEGER NOT NULL DEFAULT 30")
        ensure_column(c, "orders", "purchased_at", "TEXT")
        ensure_column(c, "orders", "service_activated_at", "TEXT")
        ensure_column(c, "orders", "expires_at", "TEXT")
        ensure_column(c, "orders", "time_source", "TEXT")
        ensure_column(c, "orders", "renew_parent_order_id", "INTEGER")
        ensure_column(c, "orders", "service_root_order_id", "INTEGER")
        ensure_column(c, "orders", "service_owner_user_id", "INTEGER")
        ensure_column(c, "orders", "provision_mode_snapshot", "TEXT NOT NULL DEFAULT 'inventory'")
        ensure_column(c, "orders", "xui_inbound_ids_snapshot", "TEXT NOT NULL DEFAULT ''")
        ensure_column(c, "orders", "xui_traffic_gb_snapshot", "INTEGER NOT NULL DEFAULT 0")
        ensure_column(c, "orders", "xui_ip_limit_snapshot", "INTEGER NOT NULL DEFAULT 1")
        ensure_column(c, "orders", "remote_applied_at", "TEXT")
        ensure_column(c, "orders", "expiry_warned_at", "TEXT")
        ensure_column(c, "orders", "expired_notified_at", "TEXT")
        ensure_column(c, "orders", "receipt_unique_id", "TEXT")
        ensure_column(c, "orders", "delivered_config", "TEXT")
        ensure_column(c, "orders", "delivered_file_id", "TEXT")
        ensure_column(c, "orders", "delivered_file_type", "TEXT")
        ensure_column(c, "orders", "no_expiry_snapshot", "INTEGER NOT NULL DEFAULT 0")
        ensure_column(c, "orders", "delivery_attempts", "INTEGER NOT NULL DEFAULT 0")
        ensure_column(c, "users", "test_review_required", "INTEGER NOT NULL DEFAULT 0")
        ensure_column(c, "users", "test_review_reason", "TEXT")
        ensure_column(c, "users", "wallet_balance", "INTEGER NOT NULL DEFAULT 0")
        # Per-referral frozen commission rate (see register_referral).
        ensure_column(c, "referrals", "rate_percent", "INTEGER")
        ensure_column(c, "referral_commissions", "rate_percent", "INTEGER")
        # Referrals that predate per-join locking: there is no history of what
        # the rate was when they joined, so today's rate becomes their locked
        # rate — otherwise every old referral would pay whatever the operator
        # sets next, which is exactly what the freeze is meant to prevent.
        try:
            rate_row = c.execute(
                "SELECT value FROM settings WHERE key='referral_commission_percent'"
            ).fetchone()
            legacy_rate = to_int(rate_row["value"]) if rate_row else None
            if legacy_rate is None:
                legacy_rate = REFERRAL_COMMISSION_PERCENT
            c.execute(
                "UPDATE referrals SET rate_percent=? WHERE rate_percent IS NULL",
                (max(0, min(100, int(legacy_rate))),)
            )
        except Exception:                    # pragma: no cover - defensive
            log.warning("could not backfill referrals.rate_percent", exc_info=True)
        # Support ticket conversation columns (existing databases predate them).
        ensure_column(c, "tickets", "category", "TEXT NOT NULL DEFAULT 'other'")
        ensure_column(c, "tickets", "subject", "TEXT")
        ensure_column(c, "tickets", "priority", "TEXT NOT NULL DEFAULT 'normal'")
        ensure_column(c, "tickets", "assigned_to", "INTEGER")
        ensure_column(c, "tickets", "unread_admin", "INTEGER NOT NULL DEFAULT 0")
        ensure_column(c, "tickets", "unread_user", "INTEGER NOT NULL DEFAULT 0")
        ensure_column(c, "tickets", "first_response_at", "TEXT")
        ensure_column(c, "tickets", "ack_at", "TEXT")
        ensure_column(c, "tickets", "escalated_at", "TEXT")
        ensure_column(c, "tickets", "nudged_at", "TEXT")
        ensure_column(c, "tickets", "closed_by", "INTEGER")
        ensure_column(c, "tickets", "rating", "INTEGER")
        ensure_column(c, "tickets", "rating_comment", "TEXT")
        ensure_column(c, "orders", "is_gift", "INTEGER NOT NULL DEFAULT 0")
        # Card-to-card payer proof + frozen destination snapshot. The snapshot
        # is what the buyer was actually told to pay; editing the card list must
        # never rewrite it.
        ensure_column(c, "orders", "payer_card", "TEXT")
        ensure_column(c, "orders", "payer_card_bank", "TEXT")
        ensure_column(c, "orders", "payment_method", "TEXT NOT NULL DEFAULT 'card'")
        ensure_column(c, "orders", "card_id", "INTEGER")
        ensure_column(c, "orders", "card_number_snapshot", "TEXT")
        ensure_column(c, "orders", "card_holder_snapshot", "TEXT")
        # Random card rotation for card-to-card destinations.
        ensure_column(c, "payment_cards", "in_shuffle", "INTEGER NOT NULL DEFAULT 0")
        # Crypto invoice binding (see zankode/payments/crypto.py).
        ensure_column(c, "orders", "crypto_invoice_id", "TEXT")
        ensure_column(c, "orders", "crypto_chain", "TEXT")
        ensure_column(c, "orders", "crypto_asset", "TEXT")
        ensure_column(c, "orders", "crypto_amount", "TEXT")
        ensure_column(c, "orders", "crypto_address", "TEXT")
        ensure_column(c, "orders", "crypto_expected_atoms", "TEXT")
        ensure_column(c, "orders", "crypto_expires_at", "TEXT")
        ensure_column(c, "orders", "crypto_network", "TEXT NOT NULL DEFAULT 'mainnet'")
        ensure_column(c, "orders", "crypto_status", "TEXT")
        ensure_column(c, "orders", "crypto_settled_at", "TEXT")
        # Coupon/bonus-code limits that did not exist in the first schema.
        # expires_at keeps a promo code from paying forever; min_amount and
        # max_discount stop a percentage code from zeroing a whole order.
        ensure_column(c, "coupons", "expires_at", "TEXT")
        ensure_column(c, "coupons", "min_amount", "INTEGER NOT NULL DEFAULT 0")
        ensure_column(c, "coupons", "max_discount", "INTEGER NOT NULL DEFAULT 0")
        # A code issued to one person (referral reward, wheel prize). Empty for
        # the public codes anybody can use.
        ensure_column(c, "coupons", "owner_user_id", "INTEGER")
        # Product/category/plan targeting for discount codes. Existing rows are
        # general ('all') so nothing changes for codes created before this.
        ensure_column(c, "coupons", "scope_type", "TEXT NOT NULL DEFAULT 'all'")
        ensure_column(c, "coupons", "scope_id", "INTEGER NOT NULL DEFAULT 0")
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_wheel_spins_user "
            "ON wheel_spins(user_id,created_at)"
        )
        c.execute("CREATE INDEX IF NOT EXISTS idx_orders_expiry ON orders(status,expires_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_orders_service_root ON orders(service_root_order_id,status)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_orders_service_owner ON orders(service_owner_user_id,status,expires_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_wallet_tx_user ON wallet_transactions(user_id,created_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_wallet_topup_status ON wallet_topups(status,created_at)")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_wallet_topup_receipt ON wallet_topups(receipt_unique_id) WHERE receipt_unique_id IS NOT NULL")
        c.execute("CREATE INDEX IF NOT EXISTS idx_gift_status ON gift_codes(status,created_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_receipt_unique ON orders(receipt_unique_id)")

        duplicate_receipts = c.execute(
            "SELECT receipt_unique_id,MIN(id) keep_id FROM orders "
            "WHERE receipt_unique_id IS NOT NULL AND receipt_unique_id<>'' "
            "GROUP BY receipt_unique_id HAVING COUNT(*)>1"
        ).fetchall()
        for d in duplicate_receipts:
            c.execute(
                "UPDATE orders SET receipt_unique_id=NULL "
                "WHERE receipt_unique_id=? AND id<>?",
                (d["receipt_unique_id"], d["keep_id"])
            )
        c.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_receipt_unique "
            "ON orders(receipt_unique_id) WHERE receipt_unique_id IS NOT NULL"
        )

        c.execute(
            "DELETE FROM inventory WHERE status='available' AND id NOT IN ("
            "SELECT MIN(id) FROM inventory WHERE status='available' GROUP BY plan_id,config_text"
            ")"
        )
        c.execute(
            "DELETE FROM test_inventory WHERE status='available' AND id NOT IN ("
            "SELECT MIN(id) FROM test_inventory WHERE status='available' GROUP BY config_text"
            ")"
        )

        for k, v in DEFAULTS.items():
            c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO NOTHING", (k, v))
        c.execute(
            "UPDATE settings SET value='Zankode VPN' "
            "WHERE key='shop_name' AND value IN ('⚡ فروشگاه کانفیگ','ZabKode VPN')"
        )
        c.execute(
            "UPDATE settings SET value=? WHERE key='welcome_text' AND value=?",
            (
                'لطفاً سرویس مدنظرتون رو انتخاب کنید، پس از پرداخت و ارسال فیش، سفارش شما سریعاً بررسی و تحویل داده میشه 🚀',
                'سرویس رو انتخاب کن، پرداخت کن و فیش رو بفرست؛ نتیجه همینجا اعلام می‌شه.'
            )
        )

        if c.execute("SELECT COUNT(*) FROM plans").fetchone()[0] == 0:
            n = now()
            c.executemany(
                "INSERT INTO plans(title,price,description,duration_days,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                [
                    ("پلن اقتصادی ۱ ماهه", 100000, "۳۰ روز اعتبار • مناسب مصرف روزمره", 30, n, n),
                    ("پلن حرفه‌ای ۲ ماهه", 180000, "۶۰ روز اعتبار • اقتصادی‌تر", 60, n, n),
                    ("پلن ویژه ۳ ماهه", 250000, "۹۰ روز اعتبار • پیشنهاد محبوب", 90, n, n),
                ],
            )

        # Backfill known old plans.
        c.execute(
            "UPDATE plans SET duration_days=60 WHERE duration_days=30 "
            "AND (title LIKE '%۲ ماه%' OR title LIKE '%2 ماه%' OR description LIKE '%۶۰ روز%' OR description LIKE '%60 روز%')"
        )
        c.execute(
            "UPDATE plans SET duration_days=90 WHERE duration_days=30 "
            "AND (title LIKE '%۳ ماه%' OR title LIKE '%3 ماه%' OR description LIKE '%۹۰ روز%' OR description LIKE '%90 روز%')"
        )
        c.execute(
            "UPDATE orders SET duration_days=COALESCE((SELECT duration_days FROM plans WHERE plans.id=orders.plan_id),30) "
            "WHERE duration_days IS NULL OR duration_days<=0"
        )

        # v2.2.1 snapshots the technical plan settings at order creation.  Existing
        # orders are backfilled exactly once so future plan edits never change an
        # already-paid order's provisioning contract.
        snapshot_migrated = c.execute(
            "SELECT value FROM settings WHERE key='migration_v221_order_snapshots'"
        ).fetchone()
        if not snapshot_migrated:
            c.execute(
                "UPDATE orders SET "
                "provision_mode_snapshot=COALESCE((SELECT provision_mode FROM plans WHERE plans.id=orders.plan_id),'inventory'),"
                "xui_inbound_ids_snapshot=COALESCE((SELECT xui_inbound_ids FROM plans WHERE plans.id=orders.plan_id),''),"
                "xui_traffic_gb_snapshot=COALESCE((SELECT xui_traffic_gb FROM plans WHERE plans.id=orders.plan_id),0),"
                "xui_ip_limit_snapshot=COALESCE((SELECT xui_ip_limit FROM plans WHERE plans.id=orders.plan_id),1)"
            )
            c.execute(
                "INSERT INTO settings(key,value) VALUES('migration_v221_order_snapshots','1') "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
            )

        # Build a stable root for every service.  Renewal orders remain financial
        # transactions, while the root order is the single canonical service row.
        root_by_id: dict[int, int] = {}
        order_rows = c.execute(
            "SELECT id,user_id,renew_parent_order_id,is_gift,provision_mode_snapshot FROM orders ORDER BY id"
        ).fetchall()
        for row in order_rows:
            oid = int(row["id"])
            parent = int(row["renew_parent_order_id"]) if row["renew_parent_order_id"] else 0
            mode = str(row["provision_mode_snapshot"] or "inventory").lower()
            # Only remotely managed XUI renewals are the same underlying service.
            # Inventory renewal delivers a new credential and therefore gets a new root.
            root = root_by_id.get(parent, parent) if (parent and mode == "xui") else oid
            if root <= 0:
                root = oid
            root_by_id[oid] = root
            owner = None if int(row["is_gift"] or 0) and not parent else int(row["user_id"])
            c.execute(
                "UPDATE orders SET service_root_order_id=?,"
                "service_owner_user_id=COALESCE(service_owner_user_id,?) WHERE id=?",
                (root, owner, oid),
            )

        # Redeemed gifts belong operationally to the recipient even though the
        # original purchase transaction remains attached to the buyer.
        c.execute(
            "UPDATE orders SET service_owner_user_id=("
            "SELECT recipient_user_id FROM gift_codes g WHERE g.order_id=orders.id AND g.status='redeemed'"
            ") WHERE is_gift=1 AND EXISTS("
            "SELECT 1 FROM gift_codes g WHERE g.order_id=orders.id AND g.status='redeemed' AND g.recipient_user_id IS NOT NULL"
            ")"
        )

        # Legacy completed rows used purchased_at as both payment and activation
        # time. Preserve that history while new orders use service_activated_at.
        c.execute(
            "UPDATE orders SET service_activated_at=purchased_at "
            "WHERE status=? AND service_activated_at IS NULL AND purchased_at IS NOT NULL AND expires_at IS NOT NULL",
            (COMPLETED,),
        )

        # A renewal extends the canonical root service.  Bring old databases into
        # that model by promoting the furthest completed expiry to the root row.
        roots = c.execute(
            "SELECT service_root_order_id root_id,MAX(expires_at) max_exp "
            "FROM orders WHERE status=? AND service_root_order_id IS NOT NULL AND expires_at IS NOT NULL "
            "GROUP BY service_root_order_id",
            (COMPLETED,),
        ).fetchall()
        for item in roots:
            c.execute(
                "UPDATE orders SET expires_at=?,expiry_warned_at=NULL,expired_notified_at=NULL "
                "WHERE id=? AND (expires_at IS NULL OR expires_at<?)",
                (item["max_exp"], int(item["root_id"]), item["max_exp"]),
            )

        # Collapse legacy per-renewal XUI rows into one row per canonical service.
        # Older v2.2.0 builds recorded the same remote client once for every renewal.
        xrows = c.execute(
            "SELECT xs.*,COALESCE(o.service_root_order_id,o.id) root_id,"
            "COALESCE(o.service_owner_user_id,o.user_id) owner_id "
            "FROM xui_services xs JOIN orders o ON o.id=xs.order_id ORDER BY xs.updated_at,xs.order_id"
        ).fetchall()
        grouped: dict[int, list[sqlite3.Row]] = {}
        for row in xrows:
            grouped.setdefault(int(row["root_id"]), []).append(row)
        for root_id, items in grouped.items():
            latest = items[-1]
            if int(latest["order_id"]) != root_id:
                c.execute(
                    "INSERT INTO xui_services(order_id,user_id,plan_id,client_email,client_uuid,sub_id,inbound_ids,total_bytes,"
                    "expiry_ms,ip_limit,remote_status,last_used_bytes,last_sync_at,last_error,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(order_id) DO UPDATE SET user_id=excluded.user_id,plan_id=excluded.plan_id,"
                    "client_email=excluded.client_email,client_uuid=excluded.client_uuid,sub_id=excluded.sub_id,"
                    "inbound_ids=excluded.inbound_ids,total_bytes=excluded.total_bytes,expiry_ms=excluded.expiry_ms,"
                    "ip_limit=excluded.ip_limit,remote_status=excluded.remote_status,last_used_bytes=excluded.last_used_bytes,"
                    "last_sync_at=excluded.last_sync_at,last_error=excluded.last_error,updated_at=excluded.updated_at",
                    (root_id,int(latest["owner_id"]),latest["plan_id"],latest["client_email"],latest["client_uuid"],
                     latest["sub_id"],latest["inbound_ids"],latest["total_bytes"],latest["expiry_ms"],latest["ip_limit"],
                     latest["remote_status"],latest["last_used_bytes"],latest["last_sync_at"],latest["last_error"],
                     latest["created_at"],latest["updated_at"]),
                )
            else:
                c.execute(
                    "UPDATE xui_services SET user_id=? WHERE order_id=?",
                    (int(latest["owner_id"]), root_id),
                )
            c.execute(
                "DELETE FROM xui_services WHERE order_id IN (" + ",".join("?" for _ in items) + ") AND order_id<>?",
                tuple(int(x["order_id"]) for x in items) + (root_id,),
            )

        # Recover configs for legacy orders that were fulfilled from automatic inventory.
        c.execute(
            "UPDATE orders SET delivered_config=("
            "SELECT inventory.config_text FROM inventory "
            "WHERE inventory.order_id=orders.id "
            "ORDER BY inventory.id DESC LIMIT 1"
            ") WHERE delivered_config IS NULL AND EXISTS("
            "SELECT 1 FROM inventory WHERE inventory.order_id=orders.id"
            ")"
        )

        # Only completed legacy rows need purchase timestamps backfilled.  Pending
        # orders must never start consuming service time before activation.
        old_rows = c.execute(
            "SELECT id,created_at,duration_days,expires_at FROM orders "
            "WHERE purchased_at IS NULL AND status=?",
            (COMPLETED,),
        ).fetchall()
        for row in old_rows:
            pdt = parse_db_dt(row["created_at"])
            if not pdt:
                continue
            _days = float(row["duration_days"] or 30)
            exp = parse_db_dt(row["expires_at"]) or (pdt + timedelta(days=max(0.5, _days)))
            c.execute(
                "UPDATE orders SET purchased_at=?,service_activated_at=COALESCE(service_activated_at,?),"
                "expires_at=COALESCE(expires_at,?),time_source=COALESCE(time_source,?) WHERE id=?",
                (db_dt(pdt), db_dt(pdt), db_dt(exp), "legacy", row["id"])
            )

        # Two-level catalog: existing plans become one product each.
        _backfill_products(c)

    try:
        if os.name != "nt":
            for path in (DB_PATH, Path(str(DB_PATH) + "-wal"), Path(str(DB_PATH) + "-shm")):
                if path.exists():
                    os.chmod(path, 0o600)
    except OSError:
        pass

def database_integrity_check():
    """Sanity-check the database at startup.

    SQLite needs an explicit pragma because it does not enforce or verify
    anything by itself. PostgreSQL enforces foreign keys natively, so the
    equivalent check is a real query against the catalogue.
    """
    with db() as c:
        if is_postgres():
            c.execute("SELECT 1").fetchone()
            return
        quick = c.execute("PRAGMA quick_check").fetchone()[0]
        if str(quick).lower() != "ok":
            raise RuntimeError(f"SQLite quick_check failed: {quick}")
        fk_errors = c.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise RuntimeError(f"SQLite foreign_key_check failed: {len(fk_errors)} issue(s)")

def audit(actor: Optional[int], action: str, details: str = ""):
    with db() as c:
        c.execute(
            "INSERT INTO audit(actor_id,action,details,created_at) VALUES(?,?,?,?)",
            (actor, action[:100], details[:1000], now())
        )

def record_admin_alert(
    kind: str,
    entity_id: int,
    admin_id: int,
    chat_id: int,
    message_id: int,
    has_photo: int = 0,
) -> int:
    """Remember one delivered admin work card so it can be retired later."""
    with db() as c:
        return _insert_returning_id(
            c,
            "INSERT INTO admin_alerts("
            "kind,entity_id,admin_id,chat_id,message_id,has_photo,created_at"
            ") VALUES(?,?,?,?,?,?,?)",
            (
                str(kind)[:40], int(entity_id), int(admin_id), int(chat_id),
                int(message_id), 1 if has_photo else 0, now(),
            ),
        )

def unresolved_admin_alerts(kind: str, entity_id: int):
    with db() as c:
        return c.execute(
            "SELECT * FROM admin_alerts WHERE kind=? AND entity_id=? "
            "AND resolved_at IS NULL ORDER BY id",
            (str(kind)[:40], int(entity_id)),
        ).fetchall()

def mark_admin_alerts_resolved(alert_ids, actor: Optional[int]) -> int:
    """Retire the given cards; a second call resolves nothing."""
    ids = [int(a) for a in alert_ids or []]
    if not ids:
        return 0
    stamp = now()
    done = 0
    with db() as c:
        for alert_id in ids:
            cur = c.execute(
                "UPDATE admin_alerts SET resolved_at=?,resolved_by=? "
                "WHERE id=? AND resolved_at IS NULL",
                (stamp, actor, alert_id),
            )
            done += max(0, int(cur.rowcount or 0))
    return done

def admin_alert_resolution(kind: str, entity_id: int):
    """First resolution recorded for a work item, for a stale-button answer."""
    with db() as c:
        return c.execute(
            "SELECT resolved_by,resolved_at FROM admin_alerts "
            "WHERE kind=? AND entity_id=? AND resolved_at IS NOT NULL "
            "ORDER BY resolved_at LIMIT 1",
            (str(kind)[:40], int(entity_id)),
        ).fetchone()

def setting(k: str, default: str = "") -> str:
    with db() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", (k,)).fetchone()
    return r["value"] if r else default

def set_setting(k: str, v: str):
    with db() as c:
        c.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (k, v)
        )

def setting_on(k: str) -> bool:
    return setting(k, "0") == "1"

def upsert_user(u):
    if not u:
        return
    with db() as c:
        c.execute("""
            INSERT INTO users(user_id,username,full_name,created_at,last_seen)
            VALUES(?,?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET
                username=excluded.username,
                full_name=excluded.full_name,
                last_seen=excluded.last_seen
        """, (u.id, u.username or "", u.full_name or str(u.id), now(), now()))

def get_user(uid: int):
    with db() as c:
        return c.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()

def blocked(uid: int) -> bool:
    r = get_user(uid)
    return bool(r and r["is_blocked"])

def set_block(uid: int, value: bool):
    with db() as c:
        c.execute("UPDATE users SET is_blocked=? WHERE user_id=?", (1 if value else 0, uid))

# ======================== Admin roles ========================
# The env ADMIN_USER_ID is the immutable owner and is never stored as a row, so
# a bad row can never lock the owner out. Everyone else is a row in `admins`.

ROLE_OWNER = "owner"
ROLE_ADMIN = "admin"
ROLE_SUPPORT = "support"
ADMIN_ROLES = (ROLE_OWNER, ROLE_ADMIN, ROLE_SUPPORT)

# role_of() runs on every callback and every admin message, so it is cached.
# Every writer below invalidates the cache; the TTL is only a safety net for a
# second process writing to the same database.
_ROLE_CACHE_TTL = 30.0
_role_cache: dict[int, tuple[float, Optional[str]]] = {}


def invalidate_role_cache(uid: Optional[int] = None) -> None:
    if uid is None:
        _role_cache.clear()
        return
    try:
        _role_cache.pop(int(uid), None)
    except (TypeError, ValueError):
        _role_cache.clear()


def role_of(uid) -> Optional[str]:
    """Effective role: 'owner' | 'admin' | 'support' | None.

    Fails closed: any database error means "no role", never "admin".
    """
    if uid is None:
        return None
    try:
        uid = int(uid)
    except (TypeError, ValueError):
        return None
    if uid <= 0:
        return None

    if ADMIN_USER_ID and uid == int(ADMIN_USER_ID):
        return ROLE_OWNER

    hit = _role_cache.get(uid)
    if hit and (time.monotonic() - hit[0]) < _ROLE_CACHE_TTL:
        return hit[1]

    role = None
    try:
        with db() as c:
            row = c.execute(
                "SELECT role FROM admins WHERE user_id=? AND is_active=1", (uid,)
            ).fetchone()
        if row and str(row["role"]) in ADMIN_ROLES:
            role = str(row["role"])
    except DATABASE_ERRORS:
        role = None

    _role_cache[uid] = (time.monotonic(), role)
    return role


def admin_role(uid) -> Optional[str]:
    """Alias kept for readability at call sites that expect a stored role."""
    return role_of(uid)


def is_admin_role(uid) -> bool:
    return role_of(uid) is not None


def grant_admin(uid: int, role: str, actor: Optional[int] = None) -> bool:
    """Grant or change a role. Returns False when the request is invalid."""
    try:
        uid = int(uid)
    except (TypeError, ValueError):
        return False
    if str(role) not in ADMIN_ROLES:
        return False
    # The owner is defined by configuration and cannot be granted or replaced.
    if uid == int(ADMIN_USER_ID or 0):
        return False
    with db() as c:
        c.execute(
            "INSERT INTO admins(user_id,role,granted_by,created_at,is_active) "
            "VALUES(?,?,?,?,1) "
            "ON CONFLICT(user_id) DO UPDATE SET role=excluded.role,"
            "granted_by=excluded.granted_by,created_at=excluded.created_at,is_active=1",
            (uid, str(role), actor, now()),
        )
    invalidate_role_cache(uid)
    return True


def revoke_admin(uid: int, actor: Optional[int] = None) -> bool:
    """Deactivate a granted role. The configured owner cannot be revoked."""
    try:
        uid = int(uid)
    except (TypeError, ValueError):
        return False
    if uid == int(ADMIN_USER_ID or 0):
        return False
    with db() as c:
        cur = c.execute(
            "UPDATE admins SET is_active=0 WHERE user_id=? AND is_active=1", (uid,)
        )
        changed = cur.rowcount
    invalidate_role_cache(uid)
    return bool(changed)


def list_admins() -> list:
    """Active granted roles, newest first, with the owning user's display data."""
    with db() as c:
        return c.execute(
            "SELECT a.user_id,a.role,a.granted_by,a.created_at,"
            "u.full_name,u.username "
            "FROM admins a LEFT JOIN users u ON u.user_id=a.user_id "
            "WHERE a.is_active=1 ORDER BY a.created_at DESC"
        ).fetchall()

def find_user(q: str):
    q = q.strip()
    with db() as c:
        if q.startswith("@"):
            return c.execute("SELECT * FROM users WHERE username=? COLLATE NOCASE", (q[1:],)).fetchone()
        n = to_int(q)
        if n is not None:
            return c.execute("SELECT * FROM users WHERE user_id=?", (n,)).fetchone()
        return c.execute(
            "SELECT * FROM users WHERE full_name LIKE ? OR username LIKE ? COLLATE NOCASE "
            "ORDER BY last_seen DESC LIMIT 1",
            (f"%{q}%", f"%{q}%")
        ).fetchone()

def get_user_note(uid: int) -> str:
    with db() as c:
        row = c.execute(
            "SELECT note FROM user_notes WHERE user_id=?",
            (uid,)
        ).fetchone()
    return str(row["note"]) if row else ""

def set_user_note(uid: int, note: str):
    note = str(note or "").strip()[:1200]
    with db() as c:
        if not note:
            c.execute("DELETE FROM user_notes WHERE user_id=?", (uid,))
            return
        c.execute(
            "INSERT INTO user_notes(user_id,note,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET note=excluded.note,updated_at=excluded.updated_at",
            (uid, note, now())
        )

def set_test_review_required(uid: int, required: bool, reason: str = ""):
    with db() as c:
        c.execute(
            "UPDATE users SET test_review_required=?,test_review_reason=? WHERE user_id=?",
            (1 if required else 0, reason.strip()[:500] if required else None, uid)
        )

def get_test_review(uid: int):
    with db() as c:
        return c.execute(
            "SELECT * FROM test_reviews WHERE user_id=?",
            (uid,)
        ).fetchone()

def pending_test_review_count() -> int:
    with db() as c:
        return int(c.execute(
            "SELECT COUNT(*) FROM test_reviews WHERE status='pending'"
        ).fetchone()[0])

def pending_test_reviews(page: int, per_page: int = 10):
    off = max(0, page) * per_page
    with db() as c:
        return c.execute(
            "SELECT tr.*,u.full_name,u.username "
            "FROM test_reviews tr JOIN users u ON u.user_id=tr.user_id "
            "WHERE tr.status='pending' ORDER BY tr.requested_at ASC "
            "LIMIT ? OFFSET ?",
            (per_page + 1, off)
        ).fetchall()

def ensure_test_review(uid: int, reason: str) -> bool:
    with db() as c:
        old = c.execute(
            "SELECT status FROM test_reviews WHERE user_id=?",
            (uid,)
        ).fetchone()
        if old and old["status"] == "pending":
            return False
        c.execute(
            "INSERT INTO test_reviews(user_id,status,reason,requested_at,reviewed_at,reviewed_by) "
            "VALUES(?,'pending',?,?,NULL,NULL) "
            "ON CONFLICT(user_id) DO UPDATE SET "
            "status='pending',reason=excluded.reason,requested_at=excluded.requested_at,"
            "reviewed_at=NULL,reviewed_by=NULL",
            (uid, reason[:500], now())
        )
        return True

def finish_test_review(uid: int, status: str, reviewer: int):
    with db() as c:
        c.execute(
            "UPDATE test_reviews SET status=?,reviewed_at=?,reviewed_by=? WHERE user_id=?",
            (status, now(), reviewer, uid)
        )

def reset_test_review(uid: int):
    with db() as c:
        c.execute("DELETE FROM test_reviews WHERE user_id=?", (uid,))

def _normalized_person_name(value: str) -> str:
    return " ".join(str(value or "").strip().casefold().split())

def automatic_test_risk_reason(uid: int) -> str:
    """
    Conservative heuristic: never auto-rejects; only sends to manual review.
    Device ID/IP is not available here, so false positives must stay review-only.
    """
    u = get_user(uid)
    if not u:
        return ""

    if int(u["test_review_required"] or 0):
        return str(u["test_review_reason"] or "علامت‌گذاری دستی ادمین برای بررسی تست")

    name = _normalized_person_name(u["full_name"])
    if len(name) < 6 or " " not in name:
        return ""

    with db() as c:
        claimed = c.execute(
            "SELECT u.user_id,u.full_name FROM test_claims tc "
            "JOIN users u ON u.user_id=tc.user_id "
            "WHERE u.user_id<>? ORDER BY tc.claimed_at DESC LIMIT 500",
            (uid,)
        ).fetchall()
        pending = c.execute(
            "SELECT u.user_id,u.full_name FROM test_reviews tr "
            "JOIN users u ON u.user_id=tr.user_id "
            "WHERE tr.status='pending' AND u.user_id<>? LIMIT 200",
            (uid,)
        ).fetchall()

    for row in list(claimed) + list(pending):
        if _normalized_person_name(row["full_name"]) == name:
            return (
                "نام نمایشی این حساب با حساب دیگری که قبلاً تست گرفته "
                "یا در صف بررسی تست است یکسان است."
            )
    return ""

def wallet_balance(uid: int) -> int:
    with db() as c:
        row = c.execute("SELECT wallet_balance FROM users WHERE user_id=?", (uid,)).fetchone()
    return int(row["wallet_balance"] or 0) if row else 0

def wallet_transactions(uid: int, limit: int = 12):
    with db() as c:
        return c.execute(
            "SELECT * FROM wallet_transactions WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (uid, max(1, min(limit, 50)))
        ).fetchall()

def change_wallet(
    uid: int,
    amount: int,
    tx_type: str,
    *,
    reference_type: str = "",
    reference_id: Optional[int] = None,
    note: str = "",
    allow_negative: bool = False,
) -> tuple[bool, int]:
    amount = int(amount)
    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT wallet_balance FROM users WHERE user_id=?", (uid,)).fetchone()
        if not row:
            c.rollback()
            return False, 0
        old = int(row["wallet_balance"] or 0)
        new = old + amount
        if new < 0 and not allow_negative:
            c.rollback()
            return False, old
        c.execute("UPDATE users SET wallet_balance=? WHERE user_id=?", (new, uid))
        c.execute(
            "INSERT INTO wallet_transactions(user_id,amount,tx_type,reference_type,reference_id,note,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (uid, amount, tx_type[:50], reference_type[:50], reference_id, note[:500], now())
        )
        c.commit()
        return True, new
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()

def create_wallet_topup(uid: int, amount: int) -> int:
    n = now()
    with db() as c:
        return _insert_returning_id(
            c,
            "INSERT INTO wallet_topups(user_id,amount,status,created_at,updated_at) VALUES(?,?, 'awaiting_receipt', ?, ?)",
            (uid, int(amount), n, n)
        )

def open_wallet_topup(uid: int):
    with db() as c:
        return c.execute(
            "SELECT * FROM wallet_topups WHERE user_id=? AND status IN ('awaiting_receipt','awaiting_admin') ORDER BY id DESC LIMIT 1",
            (uid,)
        ).fetchone()

def wallet_topup_open_count(uid: int) -> int:
    with db() as c:
        return int(c.execute(
            "SELECT COUNT(*) FROM wallet_topups WHERE user_id=? AND status IN ('awaiting_receipt','awaiting_admin')",
            (uid,)
        ).fetchone()[0])

def get_wallet_topup(tid: int):
    with db() as c:
        return c.execute(
            "SELECT wt.*,u.full_name,u.username FROM wallet_topups wt "
            "JOIN users u ON u.user_id=wt.user_id WHERE wt.id=?", (tid,)
        ).fetchone()

def pending_wallet_topups(page: int = 0, per_page: int = 10):
    off = max(0, page) * per_page
    with db() as c:
        return c.execute(
            "SELECT wt.*,u.full_name,u.username FROM wallet_topups wt "
            "JOIN users u ON u.user_id=wt.user_id WHERE wt.status='awaiting_admin' "
            "ORDER BY wt.id LIMIT ? OFFSET ?", (per_page + 1, off)
        ).fetchall()

def approve_wallet_topup(tid: int, actor: int) -> tuple[bool, Optional[sqlite3.Row], int]:
    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")
        top = c.execute("SELECT * FROM wallet_topups WHERE id=?", (tid,)).fetchone()
        if not top or top["status"] != "awaiting_admin" or not top["receipt_file_id"]:
            c.rollback()
            return False, top, 0
        uid, amount = int(top["user_id"]), int(top["amount"])
        row = c.execute("SELECT wallet_balance FROM users WHERE user_id=?", (uid,)).fetchone()
        if not row:
            c.rollback()
            return False, top, 0
        new = int(row["wallet_balance"] or 0) + amount
        c.execute("UPDATE users SET wallet_balance=? WHERE user_id=?", (new, uid))
        c.execute(
            "INSERT INTO wallet_transactions(user_id,amount,tx_type,reference_type,reference_id,note,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (uid, amount, "topup", "wallet_topup", tid, f"تأیید شارژ توسط ادمین {actor}", now())
        )
        c.execute(
            "UPDATE wallet_topups SET status='approved',approved_at=?,updated_at=? WHERE id=? AND status='awaiting_admin'",
            (now(), now(), tid)
        )
        c.commit()
        return True, top, new
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()

def reject_wallet_topup(tid: int, reason: str) -> bool:
    with db() as c:
        cur = c.execute(
            "UPDATE wallet_topups SET status='rejected',rejection_reason=?,updated_at=? "
            "WHERE id=? AND status='awaiting_admin'",
            (reason[:500], now(), tid)
        )
        return cur.rowcount == 1

def vip_tier(uid: int) -> tuple[str, int, int]:
    with db() as c:
        n = int(c.execute(
            "SELECT COUNT(*) FROM orders WHERE user_id=? AND status=?", (uid, COMPLETED)
        ).fetchone()[0])
    vip_min = max(1, to_int(setting("vip_min_purchases", "8")) or 8)
    special_min = max(1, to_int(setting("special_min_purchases", "4")) or 4)
    if n >= vip_min:
        return "👑 VIP", n, vip_min
    if n >= special_min:
        return "💎 ویژه", n, vip_min
    if n >= 1:
        return "🟢 مشتری", n, special_min
    return "🌱 تازه‌وارد", n, 1

def vip_progress_text(uid: int) -> str:
    tier, purchases, next_goal = vip_tier(uid)
    if tier.startswith("👑"):
        return f"{tier}\n✅ شما در بالاترین سطح باشگاه هستید.\n🛒 خریدهای موفق: {purchases}"
    left = max(0, next_goal - purchases)
    return f"{tier}\n🛒 خرید موفق: {purchases}\n🎯 تا سطح بعدی: {left} خرید"

def generate_gift_code() -> str:
    for _ in range(20):
        code = "ZKG-" + secrets.token_hex(8).upper()
        with db() as c:
            if not c.execute("SELECT 1 FROM gift_codes WHERE code=?", (code,)).fetchone():
                return code
    raise RuntimeError("gift code generation failed")

def ensure_gift_code(oid: int) -> str:
    o = get_order(oid)
    if not o:
        raise ValueError("order not found")
    with db() as c:
        old = c.execute("SELECT code FROM gift_codes WHERE order_id=?", (oid,)).fetchone()
        if old:
            return str(old["code"])
    code = generate_gift_code()
    with db() as c:
        c.execute(
            "INSERT INTO gift_codes(order_id,buyer_user_id,code,status,created_at) VALUES(?,?,?,'active',?)",
            (oid, int(o["user_id"]), code, now())
        )
    return code

def gift_for_order(oid: int):
    with db() as c:
        return c.execute("SELECT * FROM gift_codes WHERE order_id=?", (oid,)).fetchone()

def reserve_gift_redeem(uid: int, code: str):
    """Atomically reserve a gift for one recipient, allowing same-user crash resume."""
    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")
        g = c.execute(
            "SELECT g.*,o.delivered_config,o.delivered_file_id,o.delivered_file_type,o.plan_title,"
            "o.status order_status,o.provision_mode_snapshot,"
            "o.xui_inbound_ids_snapshot,o.xui_traffic_gb_snapshot,o.xui_ip_limit_snapshot,o.duration_days "
            "FROM gift_codes g JOIN orders o ON o.id=g.order_id "
            "WHERE g.code=? COLLATE NOCASE", (code.strip(),)
        ).fetchone()
        if not g or g["order_status"] != COMPLETED:
            c.rollback()
            return None
        is_xui = str(g["provision_mode_snapshot"] or "inventory").lower() == "xui"
        if not is_xui and not g["delivered_config"] and not g["delivered_file_id"]:
            c.rollback()
            return None
        status = str(g["status"] or "")
        if status == "redeeming" and int(g["recipient_user_id"] or 0) == int(uid):
            c.commit()
            return g
        if status != "active":
            c.rollback()
            return None
        cur = c.execute(
            "UPDATE gift_codes SET status='redeeming',recipient_user_id=? WHERE id=? AND status='active'",
            (uid, g["id"])
        )
        if cur.rowcount != 1:
            c.rollback()
            return None
        c.commit()
        return c.execute(
            "SELECT g.*,o.delivered_config,o.delivered_file_id,o.delivered_file_type,o.plan_title,"
            "o.status order_status,o.provision_mode_snapshot,"
            "o.xui_inbound_ids_snapshot,o.xui_traffic_gb_snapshot,o.xui_ip_limit_snapshot,o.duration_days "
            "FROM gift_codes g JOIN orders o ON o.id=g.order_id WHERE g.id=?",
            (g["id"],),
        ).fetchone()
    except Exception:
        c.rollback(); raise
    finally:
        c.close()

def finish_gift_redeem(gid: int, success: bool):
    with db() as c:
        if success:
            c.execute(
                "UPDATE gift_codes SET status='redeemed',redeemed_at=? WHERE id=? AND status='redeeming'",
                (now(), gid)
            )
        else:
            c.execute(
                "UPDATE gift_codes SET status='active',recipient_user_id=NULL WHERE id=? AND status='redeeming'",
                (gid,)
            )

def recover_incomplete_gift_redemptions() -> int:
    """Recover gift claims without stealing ownership or inventing delivery.

    If a credential is already durable, finalizing the claim is safe because the
    recipient can retrieve it from "My services" after restart.  XUI claims that
    crashed before credential persistence remain `redeeming` so the same recipient
    can resume with the same code and deterministic remote client.
    """
    with db() as c:
        cur = c.execute(
            "UPDATE gift_codes SET status='redeemed',redeemed_at=COALESCE(redeemed_at,?) "
            "WHERE status='redeeming' AND recipient_user_id IS NOT NULL "
            "AND EXISTS(SELECT 1 FROM orders o WHERE o.id=gift_codes.order_id AND "
            "(COALESCE(o.delivered_config,'')<>'' OR COALESCE(o.delivered_file_id,'')<>''))",
            (now(),)
        )
        return int(cur.rowcount or 0)


def received_gifts(uid: int):
    with db() as c:
        return c.execute(
            "SELECT g.*,o.plan_title,o.expires_at,o.delivered_config,o.delivered_file_id,o.delivered_file_type,"
            "o.id order_id,xs.remote_status AS xui_remote_status "
            "FROM gift_codes g JOIN orders o ON o.id=g.order_id "
            "LEFT JOIN xui_services xs ON xs.order_id=COALESCE(o.service_root_order_id,o.id) "
            "WHERE g.recipient_user_id=? AND g.status='redeemed' ORDER BY g.redeemed_at DESC",
            (uid,)
        ).fetchall()

def received_gift(gid: int, uid: int):
    with db() as c:
        return c.execute(
            "SELECT g.*,o.plan_title,o.expires_at,o.delivered_config,o.delivered_file_id,o.delivered_file_type,"
            "o.id order_id,xs.remote_status AS xui_remote_status "
            "FROM gift_codes g JOIN orders o ON o.id=g.order_id "
            "LEFT JOIN xui_services xs ON xs.order_id=COALESCE(o.service_root_order_id,o.id) "
            "WHERE g.id=? AND g.recipient_user_id=? AND g.status='redeemed'",
            (gid,uid)
        ).fetchone()

def broadcast_recipient_ids() -> list[int]:
    """Every active (not flagged blocked) chat that can receive a broadcast.

    Admin accounts (owner + granted roles) are left out so a shop-wide blast
    never pings the operators themselves.
    """
    admin_ids: set[int] = set()
    try:
        if ADMIN_USER_ID:
            admin_ids.add(int(ADMIN_USER_ID))
    except (TypeError, ValueError):
        pass
    with db() as c:
        try:
            for r in c.execute(
                "SELECT user_id FROM admins WHERE is_active=1"
            ).fetchall():
                admin_ids.add(int(r["user_id"]))
        except DATABASE_ERRORS:
            pass
        rows = c.execute(
            "SELECT user_id FROM users WHERE is_blocked=0 ORDER BY user_id"
        ).fetchall()
    return [
        int(r["user_id"]) for r in rows
        if int(r["user_id"]) not in admin_ids
    ]

def flag_users_blocked(uids) -> int:
    """Mark chats Telegram reports as blocked/deleted so future sends skip them."""
    clean = [int(u) for u in uids if u]
    if not clean:
        return 0
    total = 0
    with db() as c:
        for i in range(0, len(clean), 100):
            chunk = clean[i:i + 100]
            ph = ",".join("?" for _ in chunk)
            cur = c.execute(
                f"UPDATE users SET is_blocked=1 WHERE user_id IN ({ph}) AND is_blocked=0",
                chunk,
            )
            total += int(cur.rowcount or 0)
    return total

def create_broadcast_job(actor_id: int, kind: str, label: str, from_chat_id: int,
                         message_id: int, recipients: list[int], *,
                         status_chat_id: Optional[int] = None) -> int:
    n = now()
    payload = json.dumps([int(x) for x in recipients])
    with db() as c:
        return _insert_returning_id(
            c,
            "INSERT INTO broadcast_jobs(actor_id,kind,label,from_chat_id,message_id,recipients,"
            "cursor,sent,blocked,failed,status,status_chat_id,status_message_id,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,0,0,0,0,'running',?,NULL,?,?)",
            (int(actor_id), str(kind)[:40], str(label or "")[:120], int(from_chat_id),
             int(message_id), payload,
             int(status_chat_id) if status_chat_id else None, n, n),
        )

def get_broadcast_job(jid: int):
    with db() as c:
        return c.execute("SELECT * FROM broadcast_jobs WHERE id=?", (int(jid),)).fetchone()

def set_broadcast_job_status_message(jid: int, message_id: int):
    with db() as c:
        c.execute(
            "UPDATE broadcast_jobs SET status_message_id=?,updated_at=? WHERE id=?",
            (int(message_id), now(), int(jid)),
        )

def update_broadcast_job_progress(jid: int, cursor: int, sent: int, blocked: int, failed: int):
    with db() as c:
        c.execute(
            "UPDATE broadcast_jobs SET cursor=?,sent=?,blocked=?,failed=?,updated_at=? WHERE id=?",
            (int(cursor), int(sent), int(blocked), int(failed), now(), int(jid)),
        )

def finish_broadcast_job(jid: int, status: str, last_error: str = ""):
    with db() as c:
        c.execute(
            "UPDATE broadcast_jobs SET status=?,last_error=?,finished_at=?,updated_at=? WHERE id=?",
            (str(status)[:40], str(last_error or "")[:500], now(), now(), int(jid)),
        )

def request_broadcast_cancel(jid: int) -> bool:
    """Flag a running job for cancellation; the engine stops at the next check."""
    with db() as c:
        cur = c.execute(
            "UPDATE broadcast_jobs SET status='cancelling',updated_at=? "
            "WHERE id=? AND status='running'",
            (now(), int(jid)),
        )
        return cur.rowcount == 1

def unfinished_broadcast_jobs():
    with db() as c:
        return c.execute(
            "SELECT * FROM broadcast_jobs WHERE status IN ('running','cancelling') "
            "ORDER BY id LIMIT 5"
        ).fetchall()

def broadcast_job_status(jid: int) -> str:
    with db() as c:
        r = c.execute("SELECT status FROM broadcast_jobs WHERE id=?", (int(jid),)).fetchone()
        return str(r["status"] or "") if r else ""

def segment_user_ids(segment: str) -> list[int]:
    lost_days = max(1, to_int(setting("lost_customer_days", "60")) or 60)
    cutoff_lost = db_dt(iran_now() - timedelta(days=lost_days))
    soon = db_dt(iran_now() + timedelta(days=3))
    n = now()
    with db() as c:
        if segment == "all":
            rows = c.execute("SELECT user_id FROM users WHERE is_blocked=0").fetchall()
        elif segment == "buyers":
            rows = c.execute(
                "SELECT DISTINCT u.user_id FROM users u JOIN orders o ON o.user_id=u.user_id "
                "WHERE u.is_blocked=0 AND o.status=?", (COMPLETED,)
            ).fetchall()
        elif segment == "no_purchase":
            rows = c.execute(
                "SELECT u.user_id FROM users u WHERE u.is_blocked=0 AND NOT EXISTS("
                "SELECT 1 FROM orders o WHERE o.user_id=u.user_id AND o.status=?)", (COMPLETED,)
            ).fetchall()
        elif segment == "active":
            rows = c.execute(
                "SELECT DISTINCT u.user_id FROM users u JOIN orders o ON COALESCE(o.service_owner_user_id,o.user_id)=u.user_id "
                "WHERE u.is_blocked=0 AND o.status=? AND o.id=COALESCE(o.service_root_order_id,o.id) AND o.expires_at>?", (COMPLETED, n)
            ).fetchall()
        elif segment == "expiring3":
            rows = c.execute(
                "SELECT DISTINCT u.user_id FROM users u JOIN orders o ON COALESCE(o.service_owner_user_id,o.user_id)=u.user_id "
                "WHERE u.is_blocked=0 AND o.status=? AND o.id=COALESCE(o.service_root_order_id,o.id) "
                "AND o.expires_at>? AND o.expires_at<=?",
                (COMPLETED, n, soon)
            ).fetchall()
        elif segment == "vip":
            vip_min = max(1, to_int(setting("vip_min_purchases", "8")) or 8)
            rows = c.execute(
                "SELECT u.user_id FROM users u JOIN orders o ON o.user_id=u.user_id "
                "WHERE u.is_blocked=0 AND o.status=? GROUP BY u.user_id HAVING COUNT(o.id)>=?",
                (COMPLETED, vip_min)
            ).fetchall()
        elif segment == "loyal":
            rows = c.execute(
                "SELECT u.user_id FROM users u JOIN orders o ON o.user_id=u.user_id "
                "WHERE u.is_blocked=0 AND o.status=? GROUP BY u.user_id HAVING COUNT(o.id)>=3",
                (COMPLETED,)
            ).fetchall()
        elif segment == "lost":
            rows = c.execute(
                "SELECT u.user_id FROM users u JOIN orders o ON o.user_id=u.user_id "
                "WHERE u.is_blocked=0 AND o.status=? GROUP BY u.user_id HAVING MAX(o.completed_at)<=?",
                (COMPLETED, cutoff_lost)
            ).fetchall()
        elif segment == "suspicious":
            rows = c.execute(
                "SELECT user_id FROM users WHERE is_blocked=0 AND test_review_required=1"
            ).fetchall()
        elif segment.startswith("plan_"):
            pid = to_int(segment[5:])
            rows = c.execute(
                "SELECT DISTINCT u.user_id FROM users u JOIN orders o ON o.user_id=u.user_id "
                "WHERE u.is_blocked=0 AND o.status=? AND o.plan_id=?", (COMPLETED, pid)
            ).fetchall() if pid else []
        else:
            rows = []
    return [int(r["user_id"]) for r in rows]

def segment_rows(kind: str, page: int, per_page: int = 10):
    ids = segment_user_ids(kind)
    start = max(0, page) * per_page
    chosen = ids[start:start + per_page + 1]
    if not chosen:
        return []
    placeholders = ",".join("?" for _ in chosen)
    with db() as c:
        rows = c.execute(
            f"SELECT user_id,full_name,username FROM users WHERE user_id IN ({placeholders})",
            chosen
        ).fetchall()
    order = {uid: i for i, uid in enumerate(chosen)}
    return sorted(rows, key=lambda r: order.get(int(r["user_id"]), 99999))

def notification_counts() -> dict[str, int]:
    soon = db_dt(iran_now() + timedelta(days=3))
    n = now()
    threshold_raw = to_int(setting("low_stock_threshold", "3"))
    threshold = max(0, threshold_raw if threshold_raw is not None else 3)
    with db() as c:
        return {
            "pending_receipts": int(c.execute("SELECT COUNT(*) FROM orders WHERE status=?", (AWAIT_ADMIN,)).fetchone()[0]),
            "wallet_topups": int(c.execute("SELECT COUNT(*) FROM wallet_topups WHERE status='awaiting_admin'").fetchone()[0]),
            "test_reviews": int(c.execute("SELECT COUNT(*) FROM test_reviews WHERE status='pending'").fetchone()[0]),
            "tickets": int(c.execute("SELECT COUNT(*) FROM tickets WHERE status='open'").fetchone()[0]),
            "flagged": int(c.execute("SELECT COUNT(*) FROM users WHERE test_review_required=1").fetchone()[0]),
            "expiring": int(c.execute(
                "SELECT COUNT(*) FROM orders WHERE status=? AND id=COALESCE(service_root_order_id,id) "
                "AND expires_at>? AND expires_at<=?", (COMPLETED, n, soon)
            ).fetchone()[0]),
            "low_plans": int(c.execute(
                "SELECT COUNT(*) FROM plans p WHERE p.is_active=1 "
                "AND COALESCE(p.provision_mode,'inventory')='inventory' "
                "AND (p.product_id IS NULL OR COALESCE((SELECT pr.is_active FROM products pr WHERE pr.id=p.product_id),1)=1) "
                "AND (SELECT COUNT(*) FROM inventory i WHERE i.plan_id=p.id AND i.status='available')<=?",
                (threshold,)
            ).fetchone()[0]),
            "test_stock": int(c.execute("SELECT COUNT(*) FROM test_inventory WHERE status='available'").fetchone()[0]),
        }

def fraud_candidates(page: int, per_page: int = 10):
    off = max(0, page) * per_page
    cutoff = db_dt(iran_now() - timedelta(days=7))
    with db() as c:
        return c.execute(
            "SELECT u.user_id,u.full_name,u.username,u.test_review_required,"
            "(SELECT COUNT(*) FROM orders o WHERE o.user_id=u.user_id AND o.status=? AND o.updated_at>=?) cancelled7,"
            "(SELECT COUNT(*) FROM referrals r WHERE r.referrer_user_id=u.user_id) refs,"
            "EXISTS(SELECT 1 FROM test_reviews tr WHERE tr.user_id=u.user_id AND tr.status='pending') pending_test "
            "FROM users u WHERE u.test_review_required=1 "
            "OR EXISTS(SELECT 1 FROM test_reviews tr WHERE tr.user_id=u.user_id AND tr.status='pending') "
            "OR (SELECT COUNT(*) FROM orders o WHERE o.user_id=u.user_id AND o.status=? AND o.updated_at>=?)>=3 "
            "OR (SELECT COUNT(*) FROM referrals r WHERE r.referrer_user_id=u.user_id)>=15 "
            "ORDER BY pending_test DESC,u.test_review_required DESC,cancelled7 DESC,refs DESC "
            "LIMIT ? OFFSET ?",
            (CANCELLED, cutoff, CANCELLED, cutoff, per_page + 1, off)
        ).fetchall()

def dashboard_metrics() -> dict[str, Any]:
    n = iran_now()
    d7 = db_dt(n - timedelta(days=7))
    d30 = db_dt(n - timedelta(days=30))
    now_s = db_dt(n)
    with db() as c:
        users = int(c.execute("SELECT COUNT(*) FROM users").fetchone()[0])
        orders = int(c.execute("SELECT COUNT(*) FROM orders").fetchone()[0])
        completed = int(c.execute("SELECT COUNT(*) FROM orders WHERE status=?", (COMPLETED,)).fetchone()[0])
        revenue = int(c.execute("SELECT COALESCE(SUM(final_amount),0) FROM orders WHERE status=?", (COMPLETED,)).fetchone()[0])
        rev7 = int(c.execute("SELECT COALESCE(SUM(final_amount),0) FROM orders WHERE status=? AND completed_at>=?", (COMPLETED, d7)).fetchone()[0])
        rev30 = int(c.execute("SELECT COALESCE(SUM(final_amount),0) FROM orders WHERE status=? AND completed_at>=?", (COMPLETED, d30)).fetchone()[0])
        repeat = int(c.execute(
            "SELECT COUNT(*) FROM (SELECT user_id FROM orders WHERE status=? GROUP BY user_id HAVING COUNT(*)>=2)", (COMPLETED,)
        ).fetchone()[0])
        buyers = int(c.execute("SELECT COUNT(DISTINCT user_id) FROM orders WHERE status=?", (COMPLETED,)).fetchone()[0])
        active = int(c.execute(
            "SELECT COUNT(*) FROM orders WHERE status=? AND id=COALESCE(service_root_order_id,id) AND expires_at>?",
            (COMPLETED, now_s),
        ).fetchone()[0])
        renewals = int(c.execute("SELECT COUNT(*) FROM orders WHERE status=? AND renew_parent_order_id IS NOT NULL", (COMPLETED,)).fetchone()[0])
        wallet_total = int(c.execute("SELECT COALESCE(SUM(wallet_balance),0) FROM users").fetchone()[0])
        top = c.execute(
            "SELECT plan_title,COUNT(*) n FROM orders WHERE status=? GROUP BY plan_title ORDER BY n DESC LIMIT 1", (COMPLETED,)
        ).fetchone()
    conversion = (completed / orders * 100.0) if orders else 0.0
    return {
        "users": users, "orders": orders, "completed": completed, "revenue": revenue,
        "rev7": rev7, "rev30": rev30, "repeat": repeat, "buyers": buyers,
        "active": active, "renewals": renewals, "wallet_total": wallet_total,
        "conversion": conversion, "top": f"{top['plan_title']} ({top['n']})" if top else "—",
    }

def daily_revenue(days: int = 30) -> list[int]:
    """Revenue per day for the trailing ``days`` days (oldest -> newest).

    A missing day is 0, so the sparkline keeps a steady x-axis instead of
    collapsing quiet days.
    """
    days = max(1, min(int(days or 30), 366))
    n = iran_now()
    start = n.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    start_s = db_dt(start)
    buckets = {}
    with db() as c:
        for row in c.execute(
            "SELECT substr(completed_at,1,10) d, COALESCE(SUM(final_amount),0) s "
            "FROM orders WHERE status=? AND completed_at>=? GROUP BY d",
            (COMPLETED, start_s),
        ):
            buckets[str(row["d"])] = int(row["s"] or 0)
    out = []
    for i in range(days):
        key = (start + timedelta(days=i)).strftime("%Y-%m-%d")
        out.append(buckets.get(key, 0))
    return out

def global_search(term: str) -> dict[str, list[Any]]:
    term = term.strip()
    out: dict[str, list[Any]] = {"users": [], "orders": [], "coupons": [], "configs": []}
    if not term:
        return out
    n = to_int(term.lstrip("#"))
    with db() as c:
        if n is not None:
            u = c.execute("SELECT * FROM users WHERE user_id=?", (n,)).fetchone()
            if u: out["users"].append(u)
            o = c.execute("SELECT * FROM orders WHERE id=?", (n,)).fetchone()
            if o: out["orders"].append(o)
        if term.startswith("@"):
            rows = c.execute("SELECT * FROM users WHERE username=? COLLATE NOCASE LIMIT 5", (term[1:],)).fetchall()
        else:
            like = f"%{term[:100]}%"
            rows = c.execute(
                "SELECT * FROM users WHERE full_name LIKE ? OR username LIKE ? COLLATE NOCASE LIMIT 5", (like, like)
            ).fetchall()
        for r in rows:
            if not any(int(x["user_id"]) == int(r["user_id"]) for x in out["users"]): out["users"].append(r)
        cps = c.execute("SELECT * FROM coupons WHERE code LIKE ? COLLATE NOCASE LIMIT 5", (f"%{term}%",)).fetchall()
        out["coupons"].extend(cps)
    if len(term) >= 4:
        out["configs"] = search_config_records(term, limit=5)
    return out

def set_action(uid: int, action: str, payload: str = ""):
    with db() as c:
        c.execute("""
            INSERT INTO actions(user_id,action,payload,created_ts) VALUES(?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET
                action=excluded.action,payload=excluded.payload,created_ts=excluded.created_ts
        """, (uid, action, payload, ts()))

def clear_action(uid: int):
    with db() as c:
        c.execute("DELETE FROM actions WHERE user_id=?", (uid,))

def get_action(uid: int):
    with db() as c:
        r = c.execute("SELECT * FROM actions WHERE user_id=?", (uid,)).fetchone()
    if r and ts() - int(r["created_ts"]) > ACTION_TTL:
        clear_action(uid)
        return None
    return r


# ======================== Admin undo ========================

UNDO_TTL_SECONDS = 300


def admin_undo_push(admin_id: int, kind: str, entity: int, payload: str = ""):
    """Remember one reversible admin action for a short window."""
    with db() as c:
        c.execute(
            "INSERT INTO admin_undo(admin_id,kind,entity,payload,created_ts) VALUES(?,?,?,?,?)",
            (int(admin_id), str(kind), int(entity), str(payload or ""), ts()),
        )


def admin_undo_recent(admin_id: int, max_age_seconds: int = UNDO_TTL_SECONDS):
    cutoff = ts() - max_age_seconds
    with db() as c:
        return c.execute(
            "SELECT * FROM admin_undo WHERE admin_id=? AND created_ts>=? "
            "ORDER BY id DESC LIMIT 10",
            (int(admin_id), cutoff),
        ).fetchall()


def admin_undo_pop(entry_id: int, admin_id: int):
    """Claim one undo row for this admin, or None when it is not theirs."""
    with db() as c:
        r = c.execute(
            "SELECT * FROM admin_undo WHERE id=? AND admin_id=?",
            (int(entry_id), int(admin_id)),
        ).fetchone()
        if not r:
            return None
        c.execute("DELETE FROM admin_undo WHERE id=?", (int(entry_id),))
        return r


# ======================== Admin batch ========================


def batch_selection(admin_id: int) -> list[int]:
    with db() as c:
        r = c.execute(
            "SELECT order_ids FROM admin_batch WHERE admin_id=?", (int(admin_id),)
        ).fetchone()
    if not r:
        return []
    out: list[int] = []
    for part in str(r["order_ids"] or "").split(","):
        try:
            out.append(int(part))
        except ValueError:
            continue
    return out


def batch_toggle(admin_id: int, oid: int) -> bool:
    """Toggle one order in this admin's batch selection. Returns selected state."""
    sel = batch_selection(admin_id)
    if oid in sel:
        sel.remove(oid)
        selected = False
    else:
        sel.append(oid)
        selected = True
    with db() as c:
        c.execute(
            "INSERT INTO admin_batch(admin_id,order_ids,updated_ts) VALUES(?,?,?) "
            "ON CONFLICT(admin_id) DO UPDATE SET order_ids=excluded.order_ids,updated_ts=excluded.updated_ts",
            (int(admin_id), ",".join(str(x) for x in sel), ts()),
        )
    return selected


def batch_clear(admin_id: int):
    with db() as c:
        c.execute("DELETE FROM admin_batch WHERE admin_id=?", (int(admin_id),))


def batch_count(admin_id: int) -> int:
    return len(batch_selection(admin_id))

def _row_get(row, key: str, default=None):
    """Read a column from a dict, Row or raw sqlite3.Row without raising."""
    if row is None:
        return default
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        if key in row.keys():
            return row[key]
    except Exception:
        pass
    return default


_PLAN_FROM_SQL = (
    "FROM plans p "
    "LEFT JOIN products pr ON pr.id=p.product_id "
    "LEFT JOIN plan_categories pc ON pc.id=pr.category_id "
)
_PLAN_TITLE_SQL = (
    "CASE "
    "WHEN pr.title IS NOT NULL AND pr.title<>'' "
    "AND (p.title IS NULL OR p.title='' OR p.title=pr.title) THEN pr.title "
    "WHEN pr.title IS NOT NULL AND pr.title<>'' THEN pr.title || ' — ' || p.title "
    "ELSE p.title END AS display_title"
)
_PLAN_COLS_SQL = (
    "p.*, pr.title AS product_title, pr.description AS product_description, "
    "pr.kind AS product_kind, pr.category_id AS product_category_id, "
    "pr.is_active AS product_is_active, pr.sort_order AS product_sort_order, "
    "pc.title AS category_title, " + _PLAN_TITLE_SQL
)
_PLAN_ORDER_SQL = "ORDER BY COALESCE(pr.sort_order, 999999), COALESCE(pr.id, 0), p.id"


def active_plans():
    with db() as c:
        return c.execute(
            f"SELECT {_PLAN_COLS_SQL} {_PLAN_FROM_SQL} "
            "WHERE p.is_active=1 AND (p.product_id IS NULL OR COALESCE(pr.is_active,1)=1) "
            + _PLAN_ORDER_SQL
        ).fetchall()

def all_plans():
    with db() as c:
        return c.execute(
            f"SELECT {_PLAN_COLS_SQL} {_PLAN_FROM_SQL} " + _PLAN_ORDER_SQL
        ).fetchall()

def get_plan(pid: int):
    with db() as c:
        return c.execute(
            f"SELECT {_PLAN_COLS_SQL} {_PLAN_FROM_SQL} WHERE p.id=?",
            (int(pid),),
        ).fetchone()

def plan_display_title(plan) -> str:
    """Human title of a plan = product title + optional variant label."""
    if not plan:
        return ""
    title = str(_row_get(plan, "title", "") or "")
    product_title = str(_row_get(plan, "product_title", "") or "")
    if not product_title and _row_get(plan, "product_id"):
        pr = get_product(int(_row_get(plan, "product_id")))
        product_title = str(pr["title"] or "") if pr else ""
    if product_title and title and title != product_title:
        return f"{product_title} — {title}"
    return product_title or title


# ----------------------- Catalog: categories & products -----------------------

def list_plan_categories(active_only: bool = False):
    with db() as c:
        where = " WHERE is_active=1" if active_only else ""
        return c.execute(
            f"SELECT * FROM plan_categories{where} ORDER BY sort_order, id"
        ).fetchall()

def get_plan_category(cid: int):
    with db() as c:
        return c.execute(
            "SELECT * FROM plan_categories WHERE id=?", (int(cid),)
        ).fetchone()

def create_plan_category(title: str) -> int:
    n = now()
    with db() as c:
        row = c.execute(
            "SELECT COALESCE(MAX(sort_order),0) m FROM plan_categories"
        ).fetchone()
        sort_order = int(row["m"] or 0) + 1
        return _insert_returning_id(
            c,
            "INSERT INTO plan_categories(title,sort_order,is_active,created_at,updated_at) "
            "VALUES(?,?,1,?,?)",
            (str(title)[:100], sort_order, n, n),
        )

def update_plan_category(cid: int, *, title: Optional[str] = None,
                         is_active: Optional[int] = None,
                         sort_order: Optional[int] = None) -> bool:
    fields, vals = [], []
    if title is not None:
        fields.append("title=?"); vals.append(str(title)[:100])
    if is_active is not None:
        fields.append("is_active=?"); vals.append(1 if is_active else 0)
    if sort_order is not None:
        fields.append("sort_order=?"); vals.append(int(sort_order))
    if not fields:
        return False
    fields.append("updated_at=?"); vals.append(now())
    vals.append(int(cid))
    with db() as c:
        cur = c.execute(
            f"UPDATE plan_categories SET {', '.join(fields)} WHERE id=?", vals
        )
        return cur.rowcount > 0

def delete_plan_category(cid: int) -> bool:
    with db() as c:
        c.execute("UPDATE products SET category_id=NULL,updated_at=? WHERE category_id=?",
                  (now(), int(cid)))
        cur = c.execute("DELETE FROM plan_categories WHERE id=?", (int(cid),))
        return cur.rowcount > 0

def move_plan_category(cid: int, direction: int) -> bool:
    """Swap sort_order with the neighbouring category (direction -1 up, +1 down)."""
    items = list_plan_categories()
    idx = next((i for i, r in enumerate(items) if int(r["id"]) == int(cid)), None)
    if idx is None:
        return False
    other = idx + (1 if direction > 0 else -1)
    if other < 0 or other >= len(items):
        return False
    n = now()
    # Normalize first so equal sort_order values still swap deterministically.
    order = [int(r["id"]) for r in items]
    order[idx], order[other] = order[other], order[idx]
    with db() as c:
        for pos, row_id in enumerate(order, start=1):
            c.execute(
                "UPDATE plan_categories SET sort_order=?,updated_at=? WHERE id=?",
                (pos, n, row_id),
            )
    return True


def list_products(active_only: bool = False, category_id: Optional[int] = None):
    where, params = [], []
    if active_only:
        where.append("pr.is_active=1")
    if category_id == 0:
        where.append("pr.category_id IS NULL")
    elif category_id is not None:
        where.append("pr.category_id=?")
        params.append(int(category_id))
    sql = (
        "SELECT pr.*, pc.title AS category_title "
        "FROM products pr LEFT JOIN plan_categories pc ON pc.id=pr.category_id "
        + ("WHERE " + " AND ".join(where) + " " if where else "")
        + "ORDER BY pr.sort_order, pr.id"
    )
    with db() as c:
        return c.execute(sql, params).fetchall()

def get_product(pid: int):
    with db() as c:
        return c.execute(
            "SELECT pr.*, pc.title AS category_title "
            "FROM products pr LEFT JOIN plan_categories pc ON pc.id=pr.category_id "
            "WHERE pr.id=?",
            (int(pid),),
        ).fetchone()

def create_product(title: str, *, category_id: Optional[int] = None,
                   kind: str = "vpn", description: str = "") -> int:
    n = now()
    kind = kind if kind in PLAN_KINDS else "vpn"
    with db() as c:
        row = c.execute("SELECT COALESCE(MAX(sort_order),0) m FROM products").fetchone()
        sort_order = int(row["m"] or 0) + 1
        return _insert_returning_id(
            c,
            "INSERT INTO products(title,category_id,kind,description,is_active,sort_order,created_at,updated_at) "
            "VALUES(?,?,?,?,1,?,?,?)",
            (str(title)[:200], category_id, kind, str(description or "")[:2000], sort_order, n, n),
        )

def update_product(pid: int, *, title: Optional[str] = None,
                   category_id="keep",
                   kind: Optional[str] = None,
                   description: Optional[str] = None,
                   is_active: Optional[int] = None) -> bool:
    fields, vals = [], []
    if title is not None:
        fields.append("title=?"); vals.append(str(title)[:200])
    if category_id != "keep":
        fields.append("category_id=?"); vals.append(int(category_id) if category_id else None)
    if kind is not None:
        fields.append("kind=?"); vals.append(kind if kind in PLAN_KINDS else "vpn")
    if description is not None:
        fields.append("description=?"); vals.append(str(description)[:2000])
    if is_active is not None:
        fields.append("is_active=?"); vals.append(1 if is_active else 0)
    if not fields:
        return False
    fields.append("updated_at=?"); vals.append(now())
    vals.append(int(pid))
    with db() as c:
        cur = c.execute(f"UPDATE products SET {', '.join(fields)} WHERE id=?", vals)
        return cur.rowcount > 0

def products_with_plans(active_only: bool = True, category_id: Optional[int] = None):
    """Products that have at least one active plan, ordered for the catalog."""
    where: list[str] = []
    if active_only:
        where.append("pr.is_active=1")
    params: list[Any] = []
    if category_id == 0:
        where.append("pr.category_id IS NULL")
    elif category_id is not None:
        where.append("pr.category_id=?")
        params.append(int(category_id))
    where_sql = ("WHERE " + " AND ".join(where) + " ") if where else "WHERE "
    with db() as c:
        return c.execute(
            "SELECT pr.*, pc.title AS category_title, "
            "(SELECT COUNT(*) FROM plans p WHERE p.product_id=pr.id AND p.is_active=1) plan_count "
            "FROM products pr LEFT JOIN plan_categories pc ON pc.id=pr.category_id "
            + where_sql +
            "AND EXISTS(SELECT 1 FROM plans p WHERE p.product_id=pr.id AND p.is_active=1) "
            "ORDER BY pr.sort_order, pr.id",
            params,
        ).fetchall()

def plans_for_product(product_id: int, active_only: bool = True):
    where = ["p.product_id=?"]
    if active_only:
        where.append("p.is_active=1")
    with db() as c:
        return c.execute(
            f"SELECT {_PLAN_COLS_SQL} {_PLAN_FROM_SQL} WHERE " + " AND ".join(where) +
            " ORDER BY p.price, p.id",
            (int(product_id),),
        ).fetchall()

def orphan_active_plans():
    """Active plans not attached to any product (legacy/manual inserts)."""
    with db() as c:
        return c.execute(
            f"SELECT {_PLAN_COLS_SQL} {_PLAN_FROM_SQL} "
            "WHERE p.is_active=1 AND p.product_id IS NULL ORDER BY p.id"
        ).fetchall()

def catalog_categories():
    """Active categories plus uncategorized products for the user catalog."""
    cats = list_plan_categories(active_only=True)
    out = []
    for cat in cats:
        items = products_with_plans(active_only=True, category_id=int(cat["id"]))
        if items:
            out.append({"id": int(cat["id"]), "title": str(cat["title"]), "products": items})
    loose = products_with_plans(active_only=True, category_id=0)
    if loose:
        out.append({"id": 0, "title": "سایر", "products": loose})
    return out


def parse_inbound_ids(value: str) -> list[int]:
    out: list[int] = []
    for part in str(value or "").replace(";", ",").split(","):
        n = to_int(part.strip())
        if n is not None and n > 0 and n not in out:
            out.append(n)
    return out[:50]

def plan_is_xui(plan) -> bool:
    return bool(plan and str(plan["provision_mode"] or "inventory").lower() == "xui")

def plan_uses_inventory(plan) -> bool:
    """Only inventory-mode plans draw from config stock and need low-stock alerts."""
    return bool(plan and str(_row_get(plan, "provision_mode", "inventory") or "inventory").strip().lower() == "inventory")

def plan_is_manual(plan) -> bool:
    return bool(plan and str(_row_get(plan, "provision_mode", "inventory") or "inventory").lower() == "manual")

def plan_allows_renew(plan) -> bool:
    """Renewal switch: default 1 so every pre-existing plan keeps renewing."""
    value = _row_get(plan, "allow_renew", 1)
    return bool(1 if value is None else int(value))

def plan_has_no_expiry(plan) -> bool:
    return bool(int(_row_get(plan, "no_expiry", 0) or 0))

def xui_service_for_order(oid: int):
    root_id = service_root_id(int(oid))
    with db() as c:
        return c.execute("SELECT * FROM xui_services WHERE order_id=?", (root_id,)).fetchone()

def xui_parent_service(oid: int):
    """Backward-compatible alias for the canonical XUI service of a renewal."""
    o = get_order(int(oid))
    if not o or not o["renew_parent_order_id"]:
        return None
    return xui_service_for_order(int(o["renew_parent_order_id"]))

def upsert_xui_service(
    oid: int, uid: int, plan_id: Optional[int], client_email: str, client_uuid: str,
    sub_id: str, inbound_ids: list[int], total_bytes: int, expiry_ms: int, ip_limit: int,
    *, remote_status: str = "active", used_bytes: int = 0, last_error: str = ""
):
    n = now()
    inbound_text = ",".join(str(int(x)) for x in inbound_ids if int(x) > 0)
    with db() as c:
        c.execute(
            """INSERT INTO xui_services(
                order_id,user_id,plan_id,client_email,client_uuid,sub_id,inbound_ids,total_bytes,
                expiry_ms,ip_limit,remote_status,last_used_bytes,last_sync_at,last_error,created_at,updated_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(order_id) DO UPDATE SET
                client_email=excluded.client_email,client_uuid=excluded.client_uuid,sub_id=excluded.sub_id,
                inbound_ids=excluded.inbound_ids,total_bytes=excluded.total_bytes,expiry_ms=excluded.expiry_ms,
                ip_limit=excluded.ip_limit,remote_status=excluded.remote_status,
                last_used_bytes=excluded.last_used_bytes,last_sync_at=excluded.last_sync_at,
                last_error=excluded.last_error,updated_at=excluded.updated_at""",
            (oid,uid,plan_id,client_email,client_uuid,sub_id,inbound_text,int(total_bytes),int(expiry_ms),
             int(ip_limit),remote_status,int(used_bytes),n,last_error[:500],n,n)
        )

def update_xui_service_sync(oid: int, *, total_bytes: int, expiry_ms: int, ip_limit: int, used_bytes: int, enabled: bool, last_error: str = ""):
    root_id = service_root_id(int(oid))
    with db() as c:
        c.execute(
            "UPDATE xui_services SET total_bytes=?,expiry_ms=?,ip_limit=?,last_used_bytes=?,remote_status=?,last_sync_at=?,last_error=?,updated_at=? WHERE order_id=?",
            (int(total_bytes),int(expiry_ms),int(ip_limit),int(used_bytes),"active" if enabled else "disabled",now(),last_error[:500],now(),root_id)
        )

def xui_services_for_user(uid: int):
    with db() as c:
        return c.execute(
            "SELECT xs.*,o.plan_title,o.status,o.expires_at FROM xui_services xs JOIN orders o ON o.id=xs.order_id "
            "WHERE xs.user_id=? ORDER BY xs.order_id DESC LIMIT 30", (uid,)
        ).fetchall()

def xui_services_for_plan(pid: int):
    """Live 3X-UI clients of one plan; deleted remotes are excluded."""
    with db() as c:
        return c.execute(
            "SELECT xs.*,o.plan_title,o.status,o.expires_at FROM xui_services xs "
            "JOIN orders o ON o.id=xs.order_id "
            "WHERE xs.plan_id=? AND xs.remote_status IN ('active','disabled') "
            "ORDER BY xs.order_id",
            (int(pid),),
        ).fetchall()

def set_xui_service_inbounds(oid: int, inbound_ids: list[int]):
    root_id = service_root_id(int(oid))
    text = ",".join(str(int(x)) for x in inbound_ids if int(x) > 0)
    with db() as c:
        c.execute(
            "UPDATE xui_services SET inbound_ids=?,updated_at=? WHERE order_id=?",
            (text, now(), root_id),
        )

def set_xui_service_error(oid: int, message: str):
    root_id = service_root_id(int(oid))
    with db() as c:
        c.execute(
            "UPDATE xui_services SET last_error=?,updated_at=? WHERE order_id=?",
            (str(message)[:500], now(), root_id),
        )

def set_plan_inbound_ids(pid: int, inbound_ids: list[int]):
    text = ",".join(str(int(x)) for x in inbound_ids if int(x) > 0)
    with db() as c:
        c.execute(
            "UPDATE plans SET xui_inbound_ids=?,updated_at=? WHERE id=?",
            (text, now(), int(pid)),
        )

def xui_dashboard_metrics() -> dict[str, int]:
    with db() as c:
        total = int(c.execute("SELECT COUNT(*) FROM xui_services").fetchone()[0])
        active = int(c.execute("SELECT COUNT(*) FROM xui_services WHERE remote_status='active'").fetchone()[0])
        disabled = int(c.execute("SELECT COUNT(*) FROM xui_services WHERE remote_status='disabled'").fetchone()[0])
        errors = int(c.execute("SELECT COUNT(*) FROM xui_services WHERE last_error IS NOT NULL AND last_error<>''").fetchone()[0])
        traffic = int(c.execute("SELECT COALESCE(SUM(last_used_bytes),0) FROM xui_services").fetchone()[0])
    return {"total": total, "active": active, "disabled": disabled, "errors": errors, "used_bytes": traffic}

def stock_count(pid: int) -> int:
    with db() as c:
        return c.execute(
            "SELECT COUNT(*) FROM inventory WHERE plan_id=? AND status='available'", (pid,)
        ).fetchone()[0]

def plan_stock_limit(plan) -> int:
    """Sales cap configured on the plan; 0 means unlimited."""
    try:
        value = plan["stock_limit"]
    except (KeyError, IndexError, TypeError):
        return 0
    return max(0, int(value or 0))

def plan_sold_count(pid: int) -> int:
    """Slots currently consumed on a plan.

    A renewal extends an existing service so it never consumes a slot. Every
    other non-cancelled order holds one: reserved at purchase, kept while the
    delivered service is still valid, and released once the order is
    rejected/cancelled or its service has expired.
    """
    with db() as c:
        return int(c.execute(
            "SELECT COUNT(*) FROM orders WHERE plan_id=? "
            "AND COALESCE(renew_parent_order_id,0)=0 "
            "AND status NOT IN (?,?) "
            "AND (status<>? OR expires_at IS NULL OR expires_at>?)",
            (int(pid), REJECTED, CANCELLED, COMPLETED, now()),
        ).fetchone()[0])

def plan_capacity_left(plan) -> Optional[int]:
    """Remaining sellable slots; None when the plan has no cap."""
    limit = plan_stock_limit(plan)
    if limit <= 0:
        return None
    return max(0, limit - plan_sold_count(int(plan["id"])))

def plan_capacity_state(plan) -> dict[str, Any]:
    limit = plan_stock_limit(plan)
    sold = plan_sold_count(int(plan["id"])) if limit > 0 else 0
    return {
        "limit": limit,
        "sold": sold,
        "left": None if limit <= 0 else max(0, limit - sold),
        "sold_out": limit > 0 and sold >= limit,
    }

def add_stock(pid: int, configs: list[str]) -> int:
    clean = list(dict.fromkeys(x.strip() for x in configs if x.strip()))[:500]
    if not clean:
        return 0

    added = 0
    with db() as c:
        for cfg in clean:
            exists = c.execute(
                "SELECT 1 FROM inventory WHERE config_text=? LIMIT 1",
                (cfg,)
            ).fetchone()
            if exists:
                continue
            c.execute(
                "INSERT INTO inventory(plan_id,config_text,status,created_at) "
                "VALUES(?,?,'available',?)",
                (pid, cfg, now())
            )
            added += 1
    return added

def pop_stock(pid: int, oid: int) -> Optional[str]:
    """Atomically reserve one config. Mark used only after successful Telegram delivery."""
    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")
        r = c.execute(
            "SELECT id,config_text FROM inventory "
            "WHERE plan_id=? AND status='available' ORDER BY id LIMIT 1",
            (pid,)
        ).fetchone()
        if not r:
            c.rollback()
            return None

        cur = c.execute(
            "UPDATE inventory SET status='reserved',order_id=?,used_at=? "
            "WHERE id=? AND status='available'",
            (oid, now(), r["id"])
        )
        if cur.rowcount != 1:
            c.rollback()
            return None

        c.commit()
        return r["config_text"]
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()

def commit_stock_for_order(oid: int):
    with db() as c:
        c.execute(
            "UPDATE inventory SET status='used',used_at=? "
            "WHERE order_id=? AND status='reserved'",
            (now(), oid)
        )

def release_stock_for_order(oid: int):
    """
    Release only a genuinely undelivered reservation.
    Completed orders or orders with delivered_config must never make their
    credential available for sale again.
    """
    with db() as c:
        c.execute(
            "UPDATE inventory SET status='available',order_id=NULL,used_at=NULL "
            "WHERE order_id=? AND status='reserved' "
            "AND NOT EXISTS("
            "SELECT 1 FROM orders o WHERE o.id=? "
            "AND (o.status=? OR COALESCE(o.delivered_config,'')<>'')"
            ")",
            (oid, oid, COMPLETED)
        )

def recover_stale_reservations():
    cutoff = db_dt(iran_now() - timedelta(minutes=RESERVATION_STALE_MINUTES))
    with db() as c:
        rows = c.execute(
            "SELECT i.id,i.order_id,i.used_at,o.status,o.delivered_config "
            "FROM inventory i LEFT JOIN orders o ON o.id=i.order_id "
            "WHERE i.status='reserved' AND (i.used_at IS NULL OR i.used_at<=?)",
            (cutoff,)
        ).fetchall()

        for r in rows:
            if r["order_id"] and r["delivered_config"]:
                # A staged credential is permanently bound to this order. Consume
                # the inventory item, but keep an APPROVED order pending until a
                # Telegram delivery retry succeeds and activates service validity.
                c.execute(
                    "UPDATE inventory SET status='used',used_at=? WHERE id=?",
                    (now(), r["id"])
                )
            elif r["order_id"] and r["status"] == COMPLETED:
                c.execute(
                    "UPDATE inventory SET status='used',used_at=? WHERE id=?",
                    (now(), r["id"])
                )
            else:
                c.execute(
                    "UPDATE inventory SET status='available',order_id=NULL,used_at=NULL WHERE id=?",
                    (r["id"],)
                )

def test_stock_count() -> int:
    with db() as c:
        return int(c.execute(
            "SELECT COUNT(*) FROM test_inventory WHERE status='available'"
        ).fetchone()[0])

def add_test_stock(configs: list[str]) -> int:
    clean = list(dict.fromkeys(x.strip() for x in configs if x.strip()))[:500]
    if not clean:
        return 0

    added = 0
    with db() as c:
        for cfg in clean:
            exists = c.execute(
                "SELECT 1 FROM test_inventory WHERE config_text=? LIMIT 1",
                (cfg,)
            ).fetchone()
            if exists:
                continue
            c.execute(
                "INSERT INTO test_inventory(config_text,status,created_at) "
                "VALUES(?,'available',?)",
                (cfg, now())
            )
            added += 1
    return added

def clear_test_stock() -> int:
    with db() as c:
        n = int(c.execute(
            "SELECT COUNT(*) FROM test_inventory WHERE status='available'"
        ).fetchone()[0])
        c.execute("DELETE FROM test_inventory WHERE status='available'")
        return n

def test_referral_count(uid: int) -> int:
    """Distinct, non-blocked referrals that are at least N hours old."""
    cutoff = db_dt(iran_now() - timedelta(hours=TEST_REFERRAL_MATURITY_HOURS))
    with db() as c:
        return int(c.execute(
            "SELECT COUNT(DISTINCT r.referred_user_id) "
            "FROM referrals r JOIN users u ON u.user_id=r.referred_user_id "
            "WHERE r.referrer_user_id=? AND r.joined_at<=? AND u.is_blocked=0",
            (uid, cutoff)
        ).fetchone()[0])

def get_test_claim(uid: int):
    with db() as c:
        return c.execute(
            "SELECT * FROM test_claims WHERE user_id=?",
            (uid,)
        ).fetchone()

def record_test_claim_xui(uid: int, *, email: str, sub_id: str, config_text: str) -> None:
    """Record a 3x-ui-mode test claim. inventory_id is 0 for this mode."""
    with db() as c:
        c.execute(
            "INSERT INTO test_claims"
            "(user_id,inventory_id,config_text,claimed_at,client_email,sub_id,mode) "
            "VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET "
            "inventory_id=excluded.inventory_id, config_text=excluded.config_text, "
            "claimed_at=excluded.claimed_at, client_email=excluded.client_email, "
            "sub_id=excluded.sub_id, mode=excluded.mode",
            (uid, None, config_text, now(), email, sub_id, "xui"),
        )


def pop_test_stock_for_user(uid: int) -> Optional[str]:
    """
    Issue a free test immediately. No referral or purchase is required.
    Permanent limit: one free test per Telegram user ID.
    """
    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")

        old = c.execute(
            "SELECT config_text FROM test_claims WHERE user_id=?",
            (uid,)
        ).fetchone()
        if old:
            c.rollback()
            return old["config_text"]

        row = c.execute(
            "SELECT id,config_text FROM test_inventory "
            "WHERE status='available' ORDER BY id LIMIT 1"
        ).fetchone()
        if not row:
            c.rollback()
            return None

        n = now()
        cur = c.execute(
            "UPDATE test_inventory SET status='used',claimed_by=?,claimed_at=? "
            "WHERE id=? AND status='available'",
            (uid, n, row["id"])
        )
        if cur.rowcount != 1:
            c.rollback()
            return None

        c.execute(
            "INSERT INTO test_claims(user_id,inventory_id,config_text,claimed_at) "
            "VALUES(?,?,?,?)",
            (uid, row["id"], row["config_text"], n)
        )
        c.commit()
        return row["config_text"]
    except INTEGRITY_ERRORS:
        c.rollback()
        old = get_test_claim(uid)
        return old["config_text"] if old else None
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()

def count_open_orders(uid: int) -> int:
    with db() as c:
        return int(c.execute(
            "SELECT COUNT(*) FROM orders WHERE user_id=? AND status IN (?,?,?)",
            (uid, AWAIT_RECEIPT, AWAIT_ADMIN, APPROVED)
        ).fetchone()[0])

def reusable_open_order(uid: int, pid: int):
    with db() as c:
        return c.execute(
            "SELECT * FROM orders WHERE user_id=? AND plan_id=? "
            "AND renew_parent_order_id IS NULL AND COALESCE(is_gift,0)=0 AND status IN (?,?,?) "
            "ORDER BY id DESC LIMIT 1",
            (uid, pid, AWAIT_RECEIPT, AWAIT_ADMIN, APPROVED)
        ).fetchone()

def inventory_available_rows(pid: int, page: int, per_page: int = 10):
    off = max(0, page) * per_page
    with db() as c:
        return c.execute(
            "SELECT id,plan_id,config_text,status,created_at "
            "FROM inventory WHERE plan_id=? AND status='available' "
            "ORDER BY id ASC LIMIT ? OFFSET ?",
            (pid, per_page + 1, off)
        ).fetchall()

def inventory_item(iid: int):
    with db() as c:
        return c.execute(
            "SELECT i.*,p.title plan_title FROM inventory i "
            "LEFT JOIN plans p ON p.id=i.plan_id WHERE i.id=?",
            (iid,)
        ).fetchone()

def delete_inventory_item(iid: int, pid: int) -> bool:
    with db() as c:
        cur = c.execute(
            "DELETE FROM inventory WHERE id=? AND plan_id=? AND status='available'",
            (iid, pid)
        )
        return cur.rowcount == 1

def test_inventory_rows(page: int, per_page: int = 10):
    off = max(0, page) * per_page
    with db() as c:
        return c.execute(
            "SELECT id,config_text,status,created_at FROM test_inventory "
            "WHERE status='available' ORDER BY id ASC LIMIT ? OFFSET ?",
            (per_page + 1, off)
        ).fetchall()

def test_inventory_item(iid: int):
    with db() as c:
        return c.execute(
            "SELECT * FROM test_inventory WHERE id=?",
            (iid,)
        ).fetchone()

def delete_test_inventory_item(iid: int) -> bool:
    with db() as c:
        cur = c.execute(
            "DELETE FROM test_inventory WHERE id=? AND status='available'",
            (iid,)
        )
        return cur.rowcount == 1

def _like_contains(value: str) -> str:
    value = str(value or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{value}%"

def search_config_records(term: str, limit: int = 20) -> list[dict[str, Any]]:
    term = term.strip()
    if len(term) < 4:
        return []

    pat = _like_contains(term)
    results: list[dict[str, Any]] = []

    with db() as c:
        normal = c.execute(
            "SELECT i.id inventory_id,i.plan_id,i.config_text,i.status,i.order_id,"
            "p.title plan_title,o.user_id,u.full_name,u.username "
            "FROM inventory i "
            "LEFT JOIN plans p ON p.id=i.plan_id "
            "LEFT JOIN orders o ON o.id=i.order_id "
            "LEFT JOIN users u ON u.user_id=o.user_id "
            "WHERE i.config_text LIKE ? ESCAPE '\\' "
            "ORDER BY i.id DESC LIMIT ?",
            (pat, limit)
        ).fetchall()

        for r in normal:
            results.append({
                "kind": "normal",
                "inventory_id": int(r["inventory_id"]),
                "plan_id": int(r["plan_id"]),
                "config": r["config_text"],
                "status": r["status"],
                "order_id": r["order_id"],
                "user_id": r["user_id"],
                "full_name": r["full_name"],
                "username": r["username"],
                "plan_title": r["plan_title"],
            })

        manual = c.execute(
            "SELECT o.id order_id,o.user_id,o.plan_id,o.plan_title,o.delivered_config,"
            "u.full_name,u.username "
            "FROM orders o JOIN users u ON u.user_id=o.user_id "
            "WHERE o.status=? AND o.delivered_config LIKE ? ESCAPE '\\' "
            "AND NOT EXISTS(SELECT 1 FROM inventory i WHERE i.order_id=o.id) "
            "ORDER BY o.id DESC LIMIT ?",
            (COMPLETED, pat, limit)
        ).fetchall()

        for r in manual:
            results.append({
                "kind": "manual",
                "inventory_id": None,
                "plan_id": r["plan_id"],
                "config": r["delivered_config"],
                "status": "used",
                "order_id": int(r["order_id"]),
                "user_id": int(r["user_id"]),
                "full_name": r["full_name"],
                "username": r["username"],
                "plan_title": r["plan_title"],
            })

        tests = c.execute(
            "SELECT ti.id inventory_id,ti.config_text,ti.status,ti.claimed_by,"
            "u.full_name,u.username "
            "FROM test_inventory ti "
            "LEFT JOIN users u ON u.user_id=ti.claimed_by "
            "WHERE ti.config_text LIKE ? ESCAPE '\\' "
            "ORDER BY ti.id DESC LIMIT ?",
            (pat, limit)
        ).fetchall()

        for r in tests:
            results.append({
                "kind": "test",
                "inventory_id": int(r["inventory_id"]),
                "plan_id": None,
                "config": r["config_text"],
                "status": r["status"],
                "order_id": None,
                "user_id": r["claimed_by"],
                "full_name": r["full_name"],
                "username": r["username"],
                "plan_title": "Test",
            })

    return results[:limit]

def plan_detailed_stats(pid: int):
    with db() as c:
        return c.execute(
            "SELECT p.id," + _PLAN_TITLE_SQL.replace(" AS display_title", " AS title") + ",p.price,p.duration_days,"
            "(SELECT COUNT(*) FROM inventory i WHERE i.plan_id=p.id AND i.status='available') available_n,"
            "(SELECT COUNT(*) FROM inventory i WHERE i.plan_id=p.id AND i.status='reserved') reserved_n,"
            "(SELECT COUNT(*) FROM inventory i WHERE i.plan_id=p.id AND i.status='used') used_n,"
            "(SELECT COUNT(*) FROM orders o WHERE o.plan_id=p.id AND o.status=?) completed_n,"
            "(SELECT COUNT(DISTINCT o.user_id) FROM orders o WHERE o.plan_id=p.id AND o.status=?) buyers_n,"
            "(SELECT COALESCE(SUM(o.final_amount),0) FROM orders o WHERE o.plan_id=p.id AND o.status=?) revenue,"
            "(SELECT COUNT(*) FROM orders o WHERE o.plan_id=p.id AND o.status=? AND o.renew_parent_order_id IS NOT NULL) renewals_n,"
            "(SELECT MAX(o.completed_at) FROM orders o WHERE o.plan_id=p.id AND o.status=?) last_sale "
            + _PLAN_FROM_SQL + "WHERE p.id=?",
            (COMPLETED, COMPLETED, COMPLETED, COMPLETED, COMPLETED, pid)
        ).fetchone()

def delivery_history_rows(page: int, per_page: int = 10):
    """Normal delivered services, newest first."""
    off = max(0, page) * per_page
    with db() as c:
        return c.execute(
            "SELECT o.id order_id,o.user_id,o.plan_id,o.plan_title,o.delivered_config,"
            "o.delivered_file_id,o.delivered_file_type,"
            "o.completed_at,o.updated_at,u.full_name,u.username,"
            "EXISTS(SELECT 1 FROM inventory i WHERE i.order_id=o.id AND i.status='used') auto_delivery "
            "FROM orders o JOIN users u ON u.user_id=o.user_id "
            "WHERE o.status=? AND (COALESCE(o.delivered_config,'')<>'' OR COALESCE(o.delivered_file_id,'')<>'') "
            "ORDER BY COALESCE(o.completed_at,o.updated_at) DESC,o.id DESC "
            "LIMIT ? OFFSET ?",
            (COMPLETED, per_page + 1, off)
        ).fetchall()

def delivery_history_item(oid: int):
    with db() as c:
        return c.execute(
            "SELECT o.id order_id,o.user_id,o.plan_id,o.plan_title,o.delivered_config,"
            "o.delivered_file_id,o.delivered_file_type,"
            "o.completed_at,o.updated_at,o.final_amount,u.full_name,u.username,"
            "EXISTS(SELECT 1 FROM inventory i WHERE i.order_id=o.id AND i.status='used') auto_delivery "
            "FROM orders o JOIN users u ON u.user_id=o.user_id "
            "WHERE o.id=? AND o.status=? AND (COALESCE(o.delivered_config,'')<>'' OR COALESCE(o.delivered_file_id,'')<>'')",
            (oid, COMPLETED)
        ).fetchone()

def test_delivery_history_rows(page: int, per_page: int = 10):
    """Issued test accounts, newest first."""
    off = max(0, page) * per_page
    with db() as c:
        return c.execute(
            "SELECT tc.user_id,tc.inventory_id,tc.config_text,tc.claimed_at,"
            "u.full_name,u.username "
            "FROM test_claims tc JOIN users u ON u.user_id=tc.user_id "
            "ORDER BY tc.claimed_at DESC,tc.inventory_id DESC "
            "LIMIT ? OFFSET ?",
            (per_page + 1, off)
        ).fetchall()

def test_delivery_history_item(uid: int):
    with db() as c:
        return c.execute(
            "SELECT tc.user_id,tc.inventory_id,tc.config_text,tc.claimed_at,"
            "u.full_name,u.username "
            "FROM test_claims tc JOIN users u ON u.user_id=tc.user_id "
            "WHERE tc.user_id=?",
            (uid,)
        ).fetchone()

def buyer_rows(page: int, per_page: int = 10):
    off = max(0, page) * per_page
    with db() as c:
        return c.execute(
            "SELECT u.user_id,u.full_name,u.username,"
            "COUNT(o.id) purchase_count,COALESCE(SUM(o.final_amount),0) spent,"
            "MAX(o.completed_at) last_purchase "
            "FROM orders o JOIN users u ON u.user_id=o.user_id "
            "WHERE o.status=? "
            "GROUP BY u.user_id,u.full_name,u.username "
            "ORDER BY last_purchase DESC LIMIT ? OFFSET ?",
            (COMPLETED, per_page + 1, off)
        ).fetchall()

def buyer_orders(uid: int, page: int, per_page: int = 10):
    off = max(0, page) * per_page
    with db() as c:
        return c.execute(
            "SELECT * FROM orders WHERE user_id=? AND status=? "
            "ORDER BY completed_at DESC,id DESC LIMIT ? OFFSET ?",
            (uid, COMPLETED, per_page + 1, off)
        ).fetchall()

def service_root_id(oid: int) -> int:
    """Return the canonical root order for a service/renewal chain."""
    current = int(oid)
    seen: set[int] = set()
    with db() as c:
        for _ in range(64):
            if current in seen:
                break
            seen.add(current)
            row = c.execute(
                "SELECT id,service_root_order_id,renew_parent_order_id FROM orders WHERE id=?",
                (current,),
            ).fetchone()
            if not row:
                return int(oid)
            if row["service_root_order_id"]:
                return int(row["service_root_order_id"])
            if not row["renew_parent_order_id"]:
                return int(row["id"])
            current = int(row["renew_parent_order_id"])
    return int(oid)


def service_root_order(oid: int):
    return get_order(service_root_id(oid))


def order_provision_mode(o) -> str:
    if not o:
        return "inventory"
    try:
        value = o["provision_mode_snapshot"]
    except (KeyError, IndexError):
        value = None
    if value:
        return str(value).strip().lower()
    if o["plan_id"]:
        plan = get_plan(int(o["plan_id"]))
        if plan:
            return str(plan["provision_mode"] or "inventory").strip().lower()
    return "inventory"


def order_is_xui(o) -> bool:
    return order_provision_mode(o) == "xui"


def order_is_manual(o) -> bool:
    return order_provision_mode(o) == "manual"


def order_allows_renew(o) -> bool:
    """Whether the order's plan (or snapshot) permits renewal."""
    if not o:
        return False
    pid = _row_get(o, "plan_id", None)
    plan = get_plan(int(pid)) if pid else None
    if plan:
        return plan_allows_renew(plan)
    # Plan deleted: prefer the snapshotted behavior (manual products are usually
    # one-off; keep renewal allowed only for legacy plans with no snapshot).
    return True


def order_xui_inbound_ids(o) -> list[int]:
    if not o:
        return []
    try:
        value = o["xui_inbound_ids_snapshot"]
    except (KeyError, IndexError):
        value = ""
    return parse_inbound_ids(str(value or ""))


def order_xui_traffic_gb(o) -> int:
    try:
        return max(0.0, float(o["xui_traffic_gb_snapshot"] or 0))
    except (TypeError, ValueError, KeyError, IndexError):
        return 0


def order_xui_ip_limit(o) -> int:
    try:
        return max(0, int(o["xui_ip_limit_snapshot"] or 0))
    except (TypeError, ValueError, KeyError, IndexError):
        return 0


def mark_order_paid(oid: int, *, approved_at: Optional[datetime] = None, source: str = "server-tehran") -> bool:
    """Persist the successful payment timestamp without starting service validity."""
    dt = approved_at or iran_now()
    n = db_dt(dt)
    with db() as c:
        cur = c.execute(
            "UPDATE orders SET purchased_at=COALESCE(purchased_at,?),time_source=COALESCE(time_source,?),updated_at=? WHERE id=?",
            (n, source, now(), int(oid)),
        )
        return cur.rowcount == 1


def order_has_no_expiry(o) -> bool:
    """Order-level no-expiry snapshot; falls back to the plan for legacy rows."""
    if not o:
        return False
    snap = _row_get(o, "no_expiry_snapshot", None)
    if snap is not None:
        return bool(int(snap or 0))
    pid = _row_get(o, "plan_id", None)
    plan = get_plan(int(pid)) if pid else None
    return plan_has_no_expiry(plan)


def _activation_window_in_tx(c: sqlite3.Connection, o, *, owner_uid: Optional[int], activation_dt: Optional[datetime]):
    """Prepare a deterministic service window inside an existing transaction.

    Returns (activation, expiry); expiry is None for no-expiry orders.
    """
    no_expiry = order_has_no_expiry(o)
    activation = parse_db_dt(o["service_activated_at"]) if o["service_activated_at"] else None
    expiry = parse_db_dt(o["expires_at"]) if o["expires_at"] else None
    if activation and (expiry or no_expiry):
        return activation, (None if no_expiry else expiry)

    activation = (activation_dt or iran_now()).replace(microsecond=0)
    duration = max(0.5, float(o["duration_days"] or 30))
    root_id = int(o["service_root_order_id"] or o["id"])
    base = activation
    if not no_expiry and int(o["renew_parent_order_id"] or 0) and root_id != int(o["id"]):
        root = c.execute("SELECT expires_at FROM orders WHERE id=?", (root_id,)).fetchone()
        root_exp = parse_db_dt(root["expires_at"]) if root and root["expires_at"] else None
        if root_exp and root_exp > base:
            base = root_exp
    expiry = None if no_expiry else (base + timedelta(days=duration))

    if owner_uid is None:
        if o["service_owner_user_id"]:
            owner_uid = int(o["service_owner_user_id"])
        elif not int(o["is_gift"] or 0):
            owner_uid = int(o["user_id"])

    purchased = o["purchased_at"] or o["approved_at"] or db_dt(activation)
    c.execute(
        "UPDATE orders SET purchased_at=COALESCE(purchased_at,?),service_activated_at=?,expires_at=?,"
        "service_owner_user_id=COALESCE(?,service_owner_user_id),time_source=COALESCE(time_source,'server-tehran'),updated_at=? WHERE id=?",
        (purchased, db_dt(activation), db_dt(expiry) if expiry else None, owner_uid, now(), int(o["id"])),
    )
    return activation, expiry


def prepare_service_activation(oid: int, *, owner_uid: Optional[int] = None, activation_dt: Optional[datetime] = None) -> tuple[datetime, datetime]:
    """Persist a deterministic activation/expiry target before remote provisioning.

    This does not extend the canonical root service yet.  The root is updated only
    after delivery succeeds, so a failed renewal cannot grant unpaid/unfulfilled time.
    """
    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")
        o = c.execute("SELECT * FROM orders WHERE id=?", (int(oid),)).fetchone()
        if not o:
            raise ValueError("order not found")
        if o["status"] not in (APPROVED, COMPLETED):
            raise ValueError("order is not approved for activation")
        result = _activation_window_in_tx(c, o, owner_uid=owner_uid, activation_dt=activation_dt)
        c.commit()
        return result
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def stage_delivery_payload(oid: int, text: str = "", file_id: str = "", file_type: str = "") -> dict:
    """Durably bind one delivery payload (text and/or photo/document) to an order.

    First staged payload wins: recovery/retries resend exactly what was bound,
    never a substituted credential or replacement file.
    """
    value = str(text or "").strip()
    fid = str(file_id or "").strip()
    ftype = str(file_type or "").strip().lower()
    if ftype not in ("photo", "document"):
        ftype = "document" if fid else ""
    if not value and not fid:
        raise ValueError("empty delivery payload")
    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute(
            "SELECT delivered_config,delivered_file_id,delivered_file_type,status FROM orders WHERE id=?",
            (int(oid),),
        ).fetchone()
        if not row:
            raise ValueError("order not found")
        if row["status"] not in (APPROVED, COMPLETED):
            raise ValueError("order is not approved for delivery")
        existing_text = str(row["delivered_config"] or "").strip()
        existing_file = str(row["delivered_file_id"] or "").strip()
        existing_type = str(row["delivered_file_type"] or "").strip()
        if existing_text or existing_file:
            c.commit()
            return {"text": existing_text, "file_id": existing_file, "file_type": existing_type}
        c.execute(
            "UPDATE orders SET delivered_config=?,delivered_file_id=?,delivered_file_type=?,updated_at=? WHERE id=?",
            (value, fid, ftype, now(), int(oid)),
        )
        c.commit()
        return {"text": value, "file_id": fid, "file_type": ftype}
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def stage_delivery_config(oid: int, config: str) -> str:
    """Durably bind one text credential to an order *before* sending it.

    This closes the crash window where an inventory credential could be sent and
    then accidentally returned to stock before the database recorded delivery.
    Once staged, a different credential is never substituted for the same order.
    """
    return stage_delivery_payload(oid, config)["text"]


def finalize_service_delivery(oid: int, config: str, *, owner_uid: Optional[int] = None) -> bool:
    """Atomically persist a delivered service and promote renewal expiry to its root."""
    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")
        o = c.execute("SELECT * FROM orders WHERE id=?", (int(oid),)).fetchone()
        if not o:
            c.rollback()
            return False
        if o["status"] not in (APPROVED, COMPLETED):
            c.rollback()
            return False
        activation, expiry = _activation_window_in_tx(c, o, owner_uid=owner_uid, activation_dt=None)
        root_id = int(o["service_root_order_id"] or o["id"])
        effective_owner = owner_uid
        if effective_owner is None:
            effective_owner = int(o["service_owner_user_id"] or o["user_id"])
        n = now()
        c.execute(
            "UPDATE orders SET delivered_config=?,status=?,completed_at=COALESCE(completed_at,?),updated_at=?,"
            "service_owner_user_id=COALESCE(?,service_owner_user_id),delivery_attempts=0 WHERE id=?",
            (str(config), COMPLETED, n, n, effective_owner, int(oid)),
        )
        # The root is the one visible active service. Renewal rows stay as financial
        # history while the root carries the authoritative current expiry.
        c.execute(
            "UPDATE orders SET expires_at=?,service_owner_user_id=COALESCE(?,service_owner_user_id),"
            "expiry_warned_at=NULL,expired_notified_at=NULL,updated_at=? WHERE id=?",
            (db_dt(expiry) if expiry else None, effective_owner, n, root_id),
        )
        c.execute(
            "UPDATE xui_services SET user_id=?,expiry_ms=CASE WHEN expiry_ms>0 THEN ? ELSE expiry_ms END,updated_at=? WHERE order_id=?",
            (effective_owner, int(expiry.timestamp() * 1000) if expiry else 0, n, root_id),
        )
        c.commit()
        return True
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def create_order(
    uid: int,
    plan,
    purchase_dt: Optional[datetime] = None,
    time_source: str = "server-tehran",
    renew_parent_order_id: Optional[int] = None,
    is_gift: bool = False,
) -> int:
    """Create an order with a frozen commercial + technical plan snapshot.

    Service validity intentionally starts later, on actual provisioning/delivery.
    `purchase_dt` is accepted for backward call compatibility but is not used as a
    service start timestamp.
    """
    duration = max(0.5, float(plan["duration_days"] or 30))
    n = now()
    mode = str(plan["provision_mode"] or "inventory").strip().lower()
    inbounds = str(plan["xui_inbound_ids"] or "")
    traffic = max(0.0, float(plan["xui_traffic_gb"] or 0))
    ip_limit = max(0, int(plan["xui_ip_limit"] or 0))
    snapshot_title = plan_display_title(plan) or str(plan["title"] or "")
    no_expiry_snapshot = 1 if plan_has_no_expiry(plan) else 0
    root_id: Optional[int] = None
    owner_uid: Optional[int] = None if is_gift else int(uid)
    if renew_parent_order_id:
        if mode == "xui":
            root_id = service_root_id(int(renew_parent_order_id))
            root = get_order(root_id)
            if root and root["service_owner_user_id"]:
                owner_uid = int(root["service_owner_user_id"])
            else:
                owner_uid = int(uid)
        else:
            # Inventory renewals deliver a new credential. Keep the parent link for
            # purchase history, but model the delivered credential as a new service.
            root_id = None
            owner_uid = int(uid)

    # Freeze the destination card onto the order. The buyer is told this number;
    # an admin switching the active card (or the shuffle pool) afterwards must
    # not change what an open order says. Imported lazily: payments.cards reads
    # storage at import time.
    card: Optional[dict[str, Any]] = None
    try:
        from .payments.cards import destination_card_for_order
        card = destination_card_for_order()
    except Exception:                       # pragma: no cover - defensive
        log.warning("could not read the active payment card", exc_info=True)

    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")
        oid = _insert_returning_id(
            c,"""
            INSERT INTO orders(
                user_id,plan_id,plan_title,base_amount,discount_amount,final_amount,
                status,created_at,updated_at,duration_days,purchased_at,service_activated_at,expires_at,
                time_source,renew_parent_order_id,service_root_order_id,service_owner_user_id,
                provision_mode_snapshot,xui_inbound_ids_snapshot,xui_traffic_gb_snapshot,xui_ip_limit_snapshot,
                no_expiry_snapshot,
                is_gift,payment_method,card_id,card_number_snapshot,card_holder_snapshot
            ) VALUES(?,?,?,?,0,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            uid, plan["id"], snapshot_title, plan["price"], plan["price"],
            AWAIT_RECEIPT, n, n, duration, None, None, None,
            None, renew_parent_order_id, root_id, owner_uid,
            mode, inbounds, traffic, ip_limit, no_expiry_snapshot, 1 if is_gift else 0,
            "card", card["id"] if card else None,
            card["card_number"] if card else "", card["holder"] if card else "",
        )
        )

        if root_id is None:
            root_id = oid
            c.execute("UPDATE orders SET service_root_order_id=? WHERE id=?", (oid, oid))
        c.commit()
        return oid
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()

def pending_renewal(uid: int, parent_oid: int):
    with db() as c:
        return c.execute(
            "SELECT * FROM orders WHERE user_id=? AND renew_parent_order_id=? "
            "AND status IN (?,?,?) ORDER BY id DESC LIMIT 1",
            (uid, parent_oid, AWAIT_RECEIPT, AWAIT_ADMIN, APPROVED)
        ).fetchone()

def get_order(oid: int):
    with db() as c:
        return c.execute("""
            SELECT o.*,u.username,u.full_name,u.is_blocked
            FROM orders o JOIN users u ON u.user_id=o.user_id
            WHERE o.id=?
        """, (oid,)).fetchone()

def update_status(oid: int, status: str, reason: Optional[str] = None,
                  approved: bool = False, completed: bool = False):
    n = now()
    fields = ["status=?", "updated_at=?"]
    vals: list[Any] = [status, n]
    if reason is not None:
        fields.append("rejection_reason=?")
        vals.append(reason)
    if approved:
        fields.extend([
            "approved_at=?",
            "purchased_at=COALESCE(purchased_at,?)",
            "time_source=COALESCE(time_source,?)",
        ])
        vals.extend([n, n, "server-tehran"])
    if completed:
        fields.append("completed_at=?")
        vals.append(n)
    vals.append(oid)
    with db() as c:
        c.execute(f"UPDATE orders SET {','.join(fields)} WHERE id=?", vals)

def user_orders(uid: int):
    with db() as c:
        return c.execute(
            "SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 15", (uid,)
        ).fetchall()

def undo_reject_order(oid: int) -> bool:
    """Put a rejected order back into the admin queue (undo of a rejection)."""
    with db() as c:
        cur = c.execute(
            "UPDATE orders SET status=?, updated_at=?, rejection_reason=NULL "
            "WHERE id=? AND status=?",
            (AWAIT_ADMIN, now(), int(oid), REJECTED),
        )
        return cur.rowcount == 1

# ======================== Payment method, payer card, crypto ========================
# Card-to-card needs one extra fact the old flow never captured: the *payer's*
# own card, so an admin can match the incoming transfer instead of guessing
# between two receipts of the same amount. Crypto needs the invoice binding.

def set_payer_card(oid: int, card_number: str, bank: str = "") -> bool:
    """Attach the payer's card to an open order, once.

    Guarded on the empty value so a later message cannot overwrite the card the
    buyer already committed to; the admin needs the one that produced the money.
    """
    with db() as c:
        cur = c.execute(
            "UPDATE orders SET payer_card=?,payer_card_bank=?,updated_at=? "
            "WHERE id=? AND status IN (?,?) AND COALESCE(payer_card,'')=''",
            (str(card_number or "")[:32], str(bank or "")[:60], now(), oid,
             AWAIT_RECEIPT, REJECTED)
        )
        return cur.rowcount == 1


def set_payment_method(oid: int, method: str) -> bool:
    with db() as c:
        cur = c.execute(
            "UPDATE orders SET payment_method=?,updated_at=? WHERE id=? AND status IN (?,?)",
            (str(method or "card")[:16], now(), oid, AWAIT_RECEIPT, REJECTED)
        )
        return cur.rowcount == 1


def set_order_crypto_invoice(
    oid: int,
    *,
    invoice_id: str,
    chain: str,
    network: str,
    asset: str,
    amount: str,
    address: str,
    expected_atoms: int,
    expires_at: str,
) -> bool:
    """Bind (or re-bind, after an expiry) a crypto invoice to an open order.

    The network is stored with the binding: an invoice created on a testnet must
    never be presented as a mainnet payment (or vice versa) if the environment
    changes while the order is still open.
    """
    with db() as c:
        cur = c.execute(
            "UPDATE orders SET payment_method='crypto',crypto_invoice_id=?,crypto_chain=?,"
            "crypto_network=?,crypto_asset=?,crypto_amount=?,crypto_address=?,"
            "crypto_expected_atoms=?,crypto_expires_at=?,crypto_status='pending',"
            "crypto_settled_at=NULL,updated_at=? "
            "WHERE id=? AND status IN (?,?)",
            (invoice_id, chain, str(network or "mainnet")[:16], asset, str(amount), address,
             str(int(expected_atoms)), str(expires_at or ""), now(), oid,
             AWAIT_RECEIPT, REJECTED)
        )
        return cur.rowcount == 1


def set_crypto_status(oid: int, status: str) -> bool:
    """Persist the last observed crypto status. True when it actually changed,
    so the user is told once instead of on every watcher pass."""
    value = str(status or "")[:24]
    with db() as c:
        row = c.execute(
            "SELECT crypto_status FROM orders WHERE id=?", (oid,)
        ).fetchone()
        previous = str(row["crypto_status"] or "") if row else ""
        if previous == value:
            return False
        c.execute(
            "UPDATE orders SET crypto_status=?,updated_at=? WHERE id=?", (value, now(), oid)
        )
        return True


def crypto_open_orders() -> list:
    """Orders whose crypto invoice still needs a settlement pass.

    Selected by the *invoice* state, not the order state: a payment that lands
    on an order that was cancelled in the meantime must still be seen, so it can
    be escalated to a human instead of vanishing.
    """
    with db() as c:
        return c.execute(
            "SELECT * FROM orders WHERE COALESCE(crypto_invoice_id,'')<>'' "
            "AND COALESCE(crypto_status,'pending') NOT IN "
            "('paid','overpaid','expired','expired_paid','cancelled','refunded') "
            "ORDER BY id"
        ).fetchall()


def crypto_settled_orders(limit: int = 20) -> list:
    with db() as c:
        return c.execute(
            "SELECT * FROM orders WHERE COALESCE(crypto_invoice_id,'')<>'' "
            "AND crypto_status IN ('paid','overpaid') ORDER BY id DESC LIMIT ?",
            (int(limit),)
        ).fetchall()


def approve_crypto_order(oid: int, *, chain: str, amount: str) -> bool:
    """Mark a chain-confirmed crypto order paid. Atomic on the open status, so a
    duplicate watcher pass can never approve (and therefore deliver) twice."""
    stamp = now()
    with db() as c:
        cur = c.execute(
            "UPDATE orders SET status=?,approved_at=?,purchased_at=COALESCE(purchased_at,?),"
            "time_source=COALESCE(time_source,'server-tehran'),crypto_chain=?,"
            "crypto_status='paid',crypto_settled_at=?,updated_at=? "
            "WHERE id=? AND status IN (?,?)",
            (APPROVED, stamp, stamp, str(chain or "")[:16], stamp, stamp, oid,
             AWAIT_RECEIPT, REJECTED)
        )
        return cur.rowcount == 1


def account_stats(uid: int) -> dict[str, Any]:
    with db() as c:
        total_orders = c.execute(
            "SELECT COUNT(*) FROM orders WHERE user_id=?", (uid,)
        ).fetchone()[0]
        successful = c.execute(
            "SELECT COUNT(*) FROM orders WHERE user_id=? AND status=?",
            (uid, COMPLETED)
        ).fetchone()[0]
        delivered = c.execute(
            "SELECT COUNT(*) FROM orders o WHERE COALESCE(o.service_owner_user_id,o.user_id)=? AND o.status=? "
            "AND o.id=COALESCE(o.service_root_order_id,o.id) AND o.expires_at IS NOT NULL AND o.expires_at>? "
            "AND NOT EXISTS(SELECT 1 FROM xui_services xs WHERE xs.order_id=o.id AND xs.remote_status<>'active')",
            (uid, COMPLETED, now())
        ).fetchone()[0]
        pending = c.execute(
            "SELECT COUNT(*) FROM orders WHERE user_id=? AND status IN (?,?,?)",
            (uid, AWAIT_RECEIPT, AWAIT_ADMIN, APPROVED)
        ).fetchone()[0]
        spent = c.execute(
            "SELECT COALESCE(SUM(final_amount),0) FROM orders WHERE user_id=? AND status=?",
            (uid, COMPLETED)
        ).fetchone()[0]
        last_order = c.execute(
            "SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 1", (uid,)
        ).fetchone()
    return {
        "total_orders": int(total_orders),
        "successful": int(successful),
        "delivered": int(delivered),
        "pending": int(pending),
        "spent": int(spent or 0),
        "last_order": last_order,
    }

def delivered_services(uid: int):
    """Return one row per directly-owned service (renewal transactions are hidden)."""
    with db() as c:
        return c.execute(
            "SELECT o.*,xs.remote_status AS xui_remote_status FROM orders o "
            "LEFT JOIN xui_services xs ON xs.order_id=o.id "
            "WHERE COALESCE(o.service_owner_user_id,o.user_id)=? AND o.status=? "
            "AND o.id=COALESCE(o.service_root_order_id,o.id) AND COALESCE(o.is_gift,0)=0 "
            "ORDER BY COALESCE(o.expires_at,o.completed_at) DESC, o.id DESC LIMIT 20",
            (uid, COMPLETED)
        ).fetchall()

def service_remaining_days(o) -> int:
    exp = parse_db_dt(o["expires_at"])
    if not exp:
        return 0
    seconds = (exp - iran_now()).total_seconds()
    if seconds <= 0:
        return 0
    return max(1, int((seconds + 86399) // 86400))

def service_state(o) -> str:
    try:
        remote = o["xui_remote_status"] if "xui_remote_status" in o.keys() else None
    except Exception:
        remote = None
    if remote == "deleted":
        return "حذف‌شده ⛔"
    if remote == "disabled":
        return "غیرفعال ⛔"
    exp = parse_db_dt(o["expires_at"])
    if not exp:
        return "تحویل‌شده"
    return "فعال ✅" if exp > iran_now() else "منقضی ⛔"

def customer_level(successful: int) -> str:
    if successful >= 8:
        return "👑 مشتری VIP"
    if successful >= 4:
        return "💎 مشتری ویژه"
    if successful >= 1:
        return "🟢 مشتری"
    return "🌱 تازه‌وارد"

def list_orders(
    status: Optional[str],
    page: int,
    *,
    sort: str = "newest",
    days: int = 0,
):
    off = max(0, page) * PAGE_SIZE
    order = {
        "newest": "o.id DESC",
        "oldest": "o.id ASC",
        "amount": "o.final_amount DESC, o.id DESC",
    }.get(sort, "o.id DESC")
    where, params = "", []
    if status is not None:
        where += "WHERE o.status=? "
        params.append(status)
    if days and days > 0:
        d = db_dt(iran_now() - timedelta(days=days))
        if where:
            where += "AND o.purchased_at>=? "
        else:
            where += "WHERE o.purchased_at>=? "
        params.append(d)
    with db() as c:
        return c.execute(f"""
            SELECT o.*,u.full_name,u.username FROM orders o
            JOIN users u ON u.user_id=o.user_id
            {where}ORDER BY {order} LIMIT ? OFFSET ?
        """, (*params, PAGE_SIZE + 1, off)).fetchall()

def count_orders(status: Optional[str] = None, *, days: int = 0) -> int:
    """Total rows for :func:`list_orders` (for page X of Y)."""
    where, params = "", []
    if status is not None:
        where = "WHERE status=? "
        params.append(status)
    if days and days > 0:
        d = db_dt(iran_now() - timedelta(days=days))
        if where:
            where += "AND purchased_at>=? "
        else:
            where += "WHERE purchased_at>=? "
        params.append(d)
    with db() as c:
        return int(c.execute(
            f"SELECT COUNT(*) FROM orders {where}", params
        ).fetchone()[0])

def count_pending_wallet_topups() -> int:
    with db() as c:
        return int(c.execute(
            "SELECT COUNT(*) FROM wallet_topups WHERE status='awaiting_admin'"
        ).fetchone()[0])

def count_buyers() -> int:
    with db() as c:
        return int(c.execute(
            "SELECT COUNT(*) FROM (SELECT 1 FROM orders WHERE status=? GROUP BY user_id)",
            (COMPLETED,),
        ).fetchone()[0])

def count_coupons() -> int:
    with db() as c:
        return int(c.execute("SELECT COUNT(*) FROM coupons").fetchone()[0])

def count_tickets(status: str = "open", category: Optional[str] = None) -> int:
    status = status if status in ("open", "closed") else "open"
    where = ["status=?"]
    params: list[Any] = [status]
    if category and category in TICKET_CATEGORIES:
        where.append("category=?")
        params.append(category)
    with db() as c:
        return int(c.execute(
            "SELECT COUNT(*) FROM tickets WHERE " + " AND ".join(where), params
        ).fetchone()[0])

def count_fraud_candidates() -> int:
    cutoff = db_dt(iran_now() - timedelta(days=7))
    with db() as c:
        return int(c.execute(
            "SELECT COUNT(*) FROM users u WHERE u.test_review_required=1 "
            "OR EXISTS(SELECT 1 FROM test_reviews tr WHERE tr.user_id=u.user_id AND tr.status='pending') "
            "OR (SELECT COUNT(*) FROM orders o WHERE o.user_id=u.user_id AND o.status=? AND o.updated_at>=?)>=3 "
            "OR (SELECT COUNT(*) FROM referrals r WHERE r.referrer_user_id=u.user_id)>=15",
            (CANCELLED, cutoff),
        ).fetchone()[0])

def count_buyer_orders(uid: int) -> int:
    with db() as c:
        return int(c.execute(
            "SELECT COUNT(*) FROM orders WHERE user_id=? AND status=?", (uid, COMPLETED)
        ).fetchone()[0])

def count_delivery_history() -> int:
    with db() as c:
        return int(c.execute(
            "SELECT COUNT(*) FROM orders WHERE id=COALESCE(service_root_order_id,id) "
            "AND delivered_config IS NOT NULL AND delivered_config<>''"
        ).fetchone()[0])

def count_test_delivery_history() -> int:
    with db() as c:
        return int(c.execute("SELECT COUNT(*) FROM test_claims").fetchone()[0])

def register_referral(referred_uid: int, referrer_uid: int) -> bool:
    """Record who invited a user. Only the join counts.

    A user is referred by exactly one person: whoever's link they first joined
    the bot with. A later click on someone else's link is ignored, so this is
    insert-once per ``referred_user_id``.

    The commission percentage is frozen here, on the referral row: raising or
    lowering ``referral_commission_percent`` afterwards only affects people who
    join after the change.
    """
    referred_uid = int(referred_uid)
    referrer_uid = int(referrer_uid)
    if referred_uid == referrer_uid:
        return False
    referrer = get_user(referrer_uid)
    if not referrer or int(referrer["is_blocked"] or 0):
        return False
    rate = int(referral_settings()["percent"])
    try:
        with db() as c:
            c.execute(
                "INSERT INTO referrals(referred_user_id,referrer_user_id,joined_at,rate_percent) "
                "VALUES(?,?,?,?)",
                (referred_uid, referrer_uid, now(), rate)
            )
    except INTEGRITY_ERRORS:
        # Already has a referrer (or the referrer vanished between the checks).
        return False
    audit(referred_uid, "referral_join", f"referrer={referrer_uid};rate={rate}")
    return True

def referral_settings() -> dict[str, Any]:
    """The referral program's current configuration (settings table + defaults).

    Read once, so the payout path, the user screens and the admin panel can
    never disagree about the numbers.
    """
    def num(key: str, default: int, high: int) -> int:
        raw = to_int(setting(key, str(default)))
        return max(0, min(high, default if raw is None else raw))

    return {
        "enabled": setting_on("referral_enabled"),
        # Rate applied to *new* joins; every referral keeps the rate it froze.
        "percent": num("referral_commission_percent", REFERRAL_COMMISSION_PERCENT, 100),
        "buyer_bonus_cap": num("referral_buyer_bonus", REFERRAL_BUYER_BONUS, 100_000_000),
        "buyer_bonus_percent": num("referral_buyer_bonus_percent", 100, 100),
        # How many invited friends a referrer is paid for. 0 = unlimited.
        "max_invites": num("referral_max_invites", REFERRAL_MAX_INVITES, 1_000_000),
        "milestone_enabled": setting_on("referral_milestone_enabled"),
        "milestone_invites": num("referral_milestone_invites", REFERRAL_JOIN_TARGET, 10_000),
        "milestone_buys": num("referral_milestone_buys", REFERRAL_BUY_TARGET, 10_000),
        "milestone_percent": num("referral_milestone_percent", REFERRAL_REWARD_PERCENT, 100),
    }

def referral_wallet_stats(uid: int) -> dict[str, int]:
    """Commission counters for one referrer. Blocked invitees are not counted."""
    cfg = referral_settings()
    with db() as c:
        invited = int(c.execute(
            "SELECT COUNT(*) FROM referrals r JOIN users u ON u.user_id=r.referred_user_id "
            "WHERE r.referrer_user_id=? AND u.is_blocked=0",
            (uid,)
        ).fetchone()[0])
        buyers = int(c.execute(
            "SELECT COUNT(DISTINCT referred_user_id) FROM referral_commissions "
            "WHERE referrer_user_id=? AND commission_amount>0",
            (uid,)
        ).fetchone()[0])
        orders = int(c.execute(
            "SELECT COUNT(*) FROM referral_commissions "
            "WHERE referrer_user_id=? AND commission_amount>0",
            (uid,)
        ).fetchone()[0])
        earned = int(c.execute(
            "SELECT COALESCE(SUM(commission_amount),0) FROM referral_commissions "
            "WHERE referrer_user_id=?",
            (uid,)
        ).fetchone()[0])
        bonus = int(c.execute(
            "SELECT COALESCE(SUM(amount),0) FROM wallet_transactions "
            "WHERE user_id=? AND tx_type IN ('referral_welcome_bonus','bonus_code')",
            (uid,)
        ).fetchone()[0])
    max_invites = int(cfg["max_invites"])
    return {
        "invited": invited,
        "buyers": buyers,
        "orders": orders,
        "earned": earned,
        "bonus": bonus,
        "max_invites": max_invites,
        # Invites that still earn commission (the first `max_invites` of them).
        "earning": invited if max_invites <= 0 else min(invited, max_invites),
    }

def referral_locked_rates(uid: int) -> list[dict[str, int]]:
    """The rates this referrer's invites froze, one entry per distinct rate.

    Grouped in Python on purpose: PostgreSQL refuses a bound parameter inside a
    ``COALESCE(...)`` that appears in ``GROUP BY`` ("column must appear in the
    GROUP BY clause"), and that failure only shows up on the Postgres backend.
    """
    fallback = int(referral_settings()["percent"])
    with db() as c:
        rows = c.execute(
            "SELECT rate_percent,COUNT(*) n FROM referrals "
            "WHERE referrer_user_id=? GROUP BY rate_percent",
            (uid,)
        ).fetchall()
    groups: dict[int, int] = {}
    for row in rows:
        raw = row["rate_percent"]
        rate = fallback if raw is None else int(raw)
        groups[rate] = groups.get(rate, 0) + int(row["n"] or 0)
    return [{"rate": rate, "count": count} for rate, count in sorted(groups.items())]

def _referral_earning_slot(c, referrer_uid: int, referred_uid: int) -> int:
    """1-based position of a referral among its referrer's invites, oldest first."""
    row = c.execute(
        "SELECT joined_at FROM referrals WHERE referred_user_id=?", (int(referred_uid),)
    ).fetchone()
    if not row:
        return 0
    joined = row["joined_at"]
    count = c.execute(
        "SELECT COUNT(*) n FROM referrals WHERE referrer_user_id=? "
        "AND (joined_at<? OR (joined_at=? AND referred_user_id<=?))",
        (int(referrer_uid), joined, joined, int(referred_uid))
    ).fetchone()
    return int(count["n"] or 0)

def apply_referral_wallet_rewards(order_id: int) -> Optional[dict[str, Any]]:
    """Idempotent per completed order.

      - The referrer earns **their frozen rate** of the purchase, not the live
        setting. A referrer is paid only for their first ``referral_max_invites``
        invites (0 = no limit).
      - The buyer gets a one-time wallet bonus on their first successful
        purchase, capped by ``referral_buyer_bonus`` and scaled by
        ``referral_buyer_bonus_percent``. The bonus is the buyer's, so it is paid
        even when the referrer is blocked or out of invite slots.
    """
    cfg = referral_settings()
    if not cfg["enabled"]:
        return None

    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")

        order = c.execute(
            "SELECT id,user_id,final_amount,status FROM orders WHERE id=?",
            (order_id,)
        ).fetchone()
        if not order or order["status"] != COMPLETED or int(order["final_amount"] or 0) <= 0:
            c.rollback()
            return None

        referred_uid = int(order["user_id"])
        rel = c.execute(
            "SELECT referrer_user_id,rate_percent FROM referrals WHERE referred_user_id=?",
            (referred_uid,)
        ).fetchone()
        if not rel:
            c.rollback()
            return None

        referrer_uid = int(rel["referrer_user_id"])
        if referrer_uid == referred_uid:
            c.rollback()
            return None

        # One transaction pays or pays nothing: any row for this order means the
        # payout already happened.
        if c.execute(
            "SELECT 1 FROM referral_commissions WHERE order_id=? LIMIT 1", (order_id,)
        ).fetchone():
            c.rollback()
            return None

        referrer = c.execute(
            "SELECT is_blocked,wallet_balance FROM users WHERE user_id=?",
            (referrer_uid,)
        ).fetchone()
        buyer = c.execute(
            "SELECT wallet_balance FROM users WHERE user_id=?",
            (referred_uid,)
        ).fetchone()
        if not buyer:
            c.rollback()
            return None

        purchase_amount = int(order["final_amount"])
        # The frozen rate is authoritative; a row created before per-join
        # locking existed falls back to the live setting.
        rate = rel["rate_percent"]
        rate = int(cfg["percent"] if rate is None else rate)
        rate = max(0, min(100, rate))

        commission = 0
        capped = ""
        if referrer is None or int(referrer["is_blocked"] or 0):
            capped = "blocked"
        elif int(cfg["max_invites"]) > 0:
            slot = _referral_earning_slot(c, referrer_uid, referred_uid)
            if slot <= 0 or slot > int(cfg["max_invites"]):
                capped = "invite_cap"
        if not capped:
            commission = (purchase_amount * rate) // 100

        # Buyer bonus belongs to their actual first successful paid purchase.
        prior_paid = c.execute(
            "SELECT 1 FROM orders WHERE user_id=? AND status=? AND final_amount>0 AND id<>? LIMIT 1",
            (referred_uid, COMPLETED, order_id)
        ).fetchone()
        buyer_bonus = 0
        if not prior_paid and int(cfg["buyer_bonus_percent"]) > 0:
            scaled = (purchase_amount * int(cfg["buyer_bonus_percent"])) // 100
            buyer_bonus = min(int(cfg["buyer_bonus_cap"]), scaled)

        stamp = now()
        referrer_balance = 0
        if referrer is not None:
            referrer_balance = int(referrer["wallet_balance"] or 0)
        if commission > 0:
            referrer_balance += commission
            c.execute(
                "UPDATE users SET wallet_balance=? WHERE user_id=?",
                (referrer_balance, referrer_uid)
            )
            c.execute(
                "INSERT INTO wallet_transactions("
                "user_id,amount,tx_type,reference_type,reference_id,note,created_at"
                ") VALUES(?,?,?,?,?,?,?)",
                (
                    referrer_uid, commission, "referral_commission",
                    "order", order_id,
                    f"{rate}% کمیسیون خرید کاربر معرفی‌شده {referred_uid}",
                    stamp
                )
            )

        c.execute(
            "INSERT INTO referral_commissions("
            "order_id,referrer_user_id,referred_user_id,purchase_amount,"
            "commission_amount,buyer_bonus_amount,rate_percent,created_at"
            ") VALUES(?,?,?,?,?,?,?,?)",
            (
                order_id, referrer_uid, referred_uid, purchase_amount,
                commission, buyer_bonus, rate, stamp
            )
        )

        if buyer_bonus > 0:
            buyer_balance = int(buyer["wallet_balance"] or 0) + buyer_bonus
            c.execute(
                "UPDATE users SET wallet_balance=? WHERE user_id=?",
                (buyer_balance, referred_uid)
            )
            c.execute(
                "INSERT INTO wallet_transactions("
                "user_id,amount,tx_type,reference_type,reference_id,note,created_at"
                ") VALUES(?,?,?,?,?,?,?)",
                (
                    referred_uid, buyer_bonus, "referral_welcome_bonus",
                    "order", order_id,
                    "هدیه اولین خرید از طریق لینک دعوت",
                    stamp
                )
            )
        else:
            buyer_balance = int(buyer["wallet_balance"] or 0)

        c.execute(
            "UPDATE referrals SET qualified_at=COALESCE(qualified_at,?) "
            "WHERE referred_user_id=?",
            (stamp, referred_uid)
        )

        c.commit()
        return {
            "referrer_uid": referrer_uid,
            "referred_uid": referred_uid,
            "purchase_amount": purchase_amount,
            "rate": rate,
            "commission": commission,
            "capped": capped,
            "buyer_bonus": buyer_bonus,
            "referrer_balance": referrer_balance,
            "buyer_balance": buyer_balance,
        }
    except INTEGRITY_ERRORS:
        c.rollback()
        return None
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()

def referral_stats(uid: int) -> dict[str, Any]:
    """Milestone progress.

    A milestone unlocks from **either** track: ``milestone_invites`` friends
    joined, or ``milestone_buys`` of them paid. Thresholds are cumulative, so
    milestone 3 needs three times the base target. A track configured as 0 is
    switched off.
    """
    cfg = referral_settings()
    with db() as c:
        joined = int(c.execute(
            "SELECT COUNT(*) FROM referrals r JOIN users u ON u.user_id=r.referred_user_id "
            "WHERE r.referrer_user_id=? AND u.is_blocked=0",
            (uid,)
        ).fetchone()[0])
        qualified = int(c.execute(
            "SELECT COUNT(DISTINCT r.referred_user_id) FROM referrals r "
            "JOIN users u ON u.user_id=r.referred_user_id "
            "WHERE r.referrer_user_id=? AND r.qualified_at IS NOT NULL AND u.is_blocked=0",
            (uid,)
        ).fetchone()[0])
        rewards = int(c.execute(
            "SELECT COUNT(*) FROM referral_rewards WHERE owner_user_id=?", (uid,)
        ).fetchone()[0])

    next_milestone = rewards + 1
    invite_target = int(cfg["milestone_invites"])
    buy_target = int(cfg["milestone_buys"])
    join_goal = next_milestone * invite_target if invite_target > 0 else 0
    buy_goal = next_milestone * buy_target if buy_target > 0 else 0
    invite_hit = bool(join_goal) and joined >= join_goal
    buy_hit = bool(buy_goal) and qualified >= buy_goal
    return {
        "joined": joined,
        "total_joined": joined,
        "qualified": qualified,
        "rewards": rewards,
        "next_milestone": next_milestone,
        "invite_target": invite_target,
        "buy_target": buy_target,
        "join_goal": join_goal,
        "buy_goal": buy_goal,
        "invite_hit": invite_hit,
        "buy_hit": buy_hit,
        "reward_percent": int(cfg["milestone_percent"]),
        "enabled": bool(cfg["enabled"]) and bool(cfg["milestone_enabled"]),
        "claimable": bool(cfg["enabled"]) and bool(cfg["milestone_enabled"])
                     and (invite_hit or buy_hit),
    }

def referral_milestone_hint(stats: dict[str, Any]) -> str:
    """One-line progress note shared by the claim reply and the referral screen."""
    if not stats["enabled"]:
        return "جایزه مرحله‌ای فعلاً غیرفعال است."
    parts: list[str] = []
    if stats["join_goal"]:
        parts.append(f"دعوت‌شده‌ها {stats['joined']}/{stats['join_goal']}")
    if stats["buy_goal"]:
        parts.append(f"خریداران {stats['qualified']}/{stats['buy_goal']}")
    progress = " • ".join(parts) if parts else "هدف مرحله تعریف نشده"
    return (
        f"🎯 مرحله {stats['next_milestone']} (کد تخفیف "
        f"{stats['reward_percent']}٪): {progress}"
    )

def referral_reward_rows(uid: int):
    with db() as c:
        return c.execute(
            "SELECT * FROM referral_rewards WHERE owner_user_id=? ORDER BY milestone DESC",
            (uid,)
        ).fetchall()

def claim_referral_reward(uid: int) -> tuple[bool, str]:
    """Issue one milestone coupon. Re-validates inside the transaction."""
    stats = referral_stats(uid)
    if not stats["enabled"]:
        return False, referral_milestone_hint(stats)
    if not stats["claimable"]:
        return False, "هنوز جایزه‌ای آماده نیست.\n" + referral_milestone_hint(stats)

    cfg = referral_settings()
    percent = int(cfg["milestone_percent"])
    if percent <= 0:
        return False, "درصد جایزه مرحله‌ای تنظیم نشده است."

    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")

        # Recount inside the transaction: two taps must not issue two codes.
        rewards = int(c.execute(
            "SELECT COUNT(*) FROM referral_rewards WHERE owner_user_id=?", (uid,)
        ).fetchone()[0])
        milestone = rewards + 1
        if c.execute(
            "SELECT 1 FROM referral_rewards WHERE owner_user_id=? AND milestone=?",
            (uid, milestone)
        ).fetchone():
            c.rollback()
            return False, "این جایزه قبلاً صادر شده."

        joined = int(c.execute(
            "SELECT COUNT(*) FROM referrals r JOIN users u ON u.user_id=r.referred_user_id "
            "WHERE r.referrer_user_id=? AND u.is_blocked=0",
            (uid,)
        ).fetchone()[0])
        qualified = int(c.execute(
            "SELECT COUNT(DISTINCT r.referred_user_id) FROM referrals r "
            "JOIN users u ON u.user_id=r.referred_user_id "
            "WHERE r.referrer_user_id=? AND r.qualified_at IS NOT NULL AND u.is_blocked=0",
            (uid,)
        ).fetchone()[0])
        invite_target = int(cfg["milestone_invites"])
        buy_target = int(cfg["milestone_buys"])
        invite_hit = bool(invite_target) and joined >= milestone * invite_target
        buy_hit = bool(buy_target) and qualified >= milestone * buy_target
        if not (invite_hit or buy_hit):
            c.rollback()
            return False, "شرایط جایزه هنوز کامل نشده."

        code = f"REF{str(uid)[-5:]}M{milestone}{secrets.token_hex(2).upper()}"
        stamp = now()
        c.execute(
            "INSERT INTO coupons(code,kind,value,max_uses,used_count,is_active,"
            "created_at,expires_at,min_amount,max_discount,owner_user_id) "
            "VALUES(?,'percent',?,1,0,1,?,?,0,0,?)",
            (code, percent, stamp, coupon_expiry_from_days(REFERRAL_REWARD_VALID_DAYS), int(uid))
        )
        c.execute(
            "INSERT INTO referral_rewards(owner_user_id,milestone,coupon_code,created_at) "
            "VALUES(?,?,?,?)",
            (uid, milestone, code, stamp)
        )
        c.commit()
    except INTEGRITY_ERRORS:
        c.rollback()
        return False, "ساخت کد جایزه تکراری شد؛ دوباره تلاش کن."
    finally:
        c.close()

    audit(uid, "referral_reward_claim", f"milestone={milestone},code={code}")
    return True, code

def referral_admin_summary() -> dict[str, Any]:
    """Program totals for the owner panel: what it paid, and to whom."""
    with db() as c:
        referrers = int(c.execute(
            "SELECT COUNT(DISTINCT referrer_user_id) FROM referrals").fetchone()[0])
        invited = int(c.execute(
            "SELECT COUNT(DISTINCT referred_user_id) FROM referrals").fetchone()[0])
        totals = c.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(commission_amount),0) paid, "
            "COALESCE(SUM(buyer_bonus_amount),0) bonuses, "
            "COUNT(DISTINCT referred_user_id) buyers "
            "FROM referral_commissions"
        ).fetchone()
        rewards = int(c.execute("SELECT COUNT(*) FROM referral_rewards").fetchone()[0])
        rates = c.execute(
            "SELECT COALESCE(rate_percent,0) rate,COUNT(*) n FROM referrals "
            "GROUP BY COALESCE(rate_percent,0) ORDER BY rate"
        ).fetchall()
        top = c.execute(
            "SELECT rc.referrer_user_id uid,u.full_name name,u.username,"
            "COALESCE(SUM(rc.commission_amount),0) earned,COUNT(*) orders "
            "FROM referral_commissions rc LEFT JOIN users u ON u.user_id=rc.referrer_user_id "
            "GROUP BY rc.referrer_user_id,u.full_name,u.username "
            "ORDER BY earned DESC LIMIT 5"
        ).fetchall()
    return {
        "referrers": referrers,
        "invited": invited,
        "orders": int(totals["n"] or 0),
        "paid": int(totals["paid"] or 0),
        "bonuses": int(totals["bonuses"] or 0),
        "buyers": int(totals["buyers"] or 0),
        "rewards": rewards,
        "rates": [
            {"rate": int(r["rate"]), "count": int(r["n"])} for r in rates
        ],
        "top": [
            {
                "uid": int(r["uid"]),
                "name": str(r["name"] or ""),
                "username": str(r["username"] or ""),
                "earned": int(r["earned"] or 0),
                "orders": int(r["orders"] or 0),
            }
            for r in top
        ],
    }

def referral_reward_owner(code: str):
    with db() as c:
        return c.execute(
            "SELECT * FROM referral_rewards WHERE coupon_code=? COLLATE NOCASE",
            (code.strip(),)
        ).fetchone()

def mark_referral_reward_used(code: str):
    with db() as c:
        c.execute(
            "UPDATE referral_rewards SET used_at=? WHERE coupon_code=? COLLATE NOCASE AND used_at IS NULL",
            (now(), code.strip())
        )

def sales_report(start_dt: datetime, end_dt: datetime, title: str) -> str:
    start_s, end_s = db_dt(start_dt), db_dt(end_dt)
    with db() as c:
        completed_n = c.execute(
            "SELECT COUNT(*) FROM orders WHERE status=? AND completed_at>=? AND completed_at<?",
            (COMPLETED, start_s, end_s)
        ).fetchone()[0]
        revenue = c.execute(
            "SELECT COALESCE(SUM(final_amount),0) FROM orders WHERE status=? AND completed_at>=? AND completed_at<?",
            (COMPLETED, start_s, end_s)
        ).fetchone()[0]
        buyers = c.execute(
            "SELECT COUNT(DISTINCT user_id) FROM orders WHERE status=? AND completed_at>=? AND completed_at<?",
            (COMPLETED, start_s, end_s)
        ).fetchone()[0]
        renewals = c.execute(
            "SELECT COUNT(*) FROM orders WHERE status=? AND renew_parent_order_id IS NOT NULL AND completed_at>=? AND completed_at<?",
            (COMPLETED, start_s, end_s)
        ).fetchone()[0]
        top = c.execute(
            "SELECT plan_title,COUNT(*) n FROM orders WHERE status=? AND completed_at>=? AND completed_at<? "
            "GROUP BY plan_title ORDER BY n DESC LIMIT 1",
            (COMPLETED, start_s, end_s)
        ).fetchone()
    top_text = f"{top['plan_title']} ({top['n']} فروش)" if top else "—"
    return (
        f"📈 <b>{esc(title)}</b>\n\n"
        f"🧾 سفارش تکمیل‌شده: <b>{completed_n}</b>\n"
        f"👥 خریدار یکتا: <b>{buyers}</b>\n"
        f"🔄 تمدید موفق: <b>{renewals}</b>\n"
        f"💰 فروش: <b>{money(revenue)}</b>\n"
        f"🏆 پرفروش‌ترین: <b>{esc(top_text)}</b>"
    )

def today_report_text() -> str:
    n = iran_now()
    start = n.replace(hour=0, minute=0, second=0, microsecond=0)
    return sales_report(start, start + timedelta(days=1), f"گزارش فروش امروز • {jalali_date(start)}")

def rolling_report_text(days: int) -> str:
    """Sales report over the trailing ``days`` days (incl. today)."""
    days = max(1, min(int(days or 7), 366))
    n = iran_now()
    end = n.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    start = end - timedelta(days=days)
    title = f"گزارش فروش {days} روز اخیر • {jalali_date(start)} تا {jalali_date(end - timedelta(days=1))}"
    return sales_report(start, end, title)

def month_report_text(current: bool = True) -> tuple[str, str]:
    n = iran_now()
    current_start, current_end, current_key = jalali_month_bounds(n)
    if current:
        return sales_report(
            current_start, current_end,
            f"گزارش ماه جاری • {jalali_date(current_start)} تا {jalali_date(current_end - timedelta(days=1))}"
        ), current_key
    previous_point = current_start - timedelta(days=1)
    prev_start, prev_end, prev_key = jalali_month_bounds(previous_point)
    return sales_report(
        prev_start, prev_end,
        f"گزارش ماه قبل • {jalali_date(prev_start)} تا {jalali_date(prev_end - timedelta(days=1))}"
    ), prev_key

def cancel_old_unpaid_orders() -> list[dict[str, Any]]:
    hours = to_int(setting("unpaid_order_expiry_hours", "24"))
    if hours is None or hours <= 0:
        return []

    cutoff = db_dt(iran_now() - timedelta(hours=min(hours, 24 * 365)))
    c = db()
    cancelled: list[dict[str, Any]] = []
    try:
        c.execute("BEGIN IMMEDIATE")
        rows = c.execute(
            "SELECT id,user_id,coupon_code FROM orders "
            "WHERE status=? AND created_at<=? ORDER BY id",
            (AWAIT_RECEIPT, cutoff)
        ).fetchall()

        for row in rows:
            if row["coupon_code"]:
                cp = c.execute(
                    "SELECT id FROM coupons WHERE code=? COLLATE NOCASE",
                    (row["coupon_code"],)
                ).fetchone()
                if cp:
                    deleted = c.execute(
                        "DELETE FROM coupon_uses WHERE coupon_id=? AND user_id=? AND order_id=?",
                        (cp["id"], row["user_id"], row["id"])
                    ).rowcount
                    if deleted:
                        c.execute(
                            "UPDATE coupons SET used_count=MAX(used_count-1,0) WHERE id=?",
                            (cp["id"],)
                        )
                    c.execute(
                        "UPDATE referral_rewards SET used_at=NULL "
                        "WHERE coupon_code=? COLLATE NOCASE",
                        (row["coupon_code"],)
                    )

            cur = c.execute(
                "UPDATE orders SET status=?,updated_at=?,rejection_reason=? "
                "WHERE id=? AND status=?",
                (
                    CANCELLED, now(),
                    f"لغو خودکار: فیش تا {hours} ساعت ارسال نشد.",
                    row["id"], AWAIT_RECEIPT
                )
            )
            if cur.rowcount == 1:
                cancelled.append({
                    "id": int(row["id"]),
                    "user_id": int(row["user_id"]),
                    "hours": hours,
                })

        c.commit()
        return cancelled
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()

# ======================== Support tickets ========================
# A ticket is a persisted two-way conversation, not one forwarded message:
# both sides read the same transcript back, unread counters drive the badges,
# and first_response_at/rating feed the operational stats.

def open_ticket_for_user(uid: int):
    """The user's current open ticket, if any."""
    with db() as c:
        return c.execute(
            "SELECT * FROM tickets WHERE user_id=? AND status='open' ORDER BY id DESC LIMIT 1",
            (uid,),
        ).fetchone()

def create_ticket(uid: int, category: str = "other", subject: str = "") -> int:
    """Open a ticket, or return the one this user already has open."""
    cat = category if category in TICKET_CATEGORIES else "other"
    with db() as c:
        r = c.execute(
            "SELECT id,category FROM tickets WHERE user_id=? AND status='open' ORDER BY id DESC LIMIT 1",
            (uid,),
        ).fetchone()
        if r:
            # A first-contact ticket has no category yet; adopt the one the user
            # just picked instead of silently keeping "other".
            if cat != "other" and str(r["category"] or "other") == "other":
                c.execute("UPDATE tickets SET category=? WHERE id=?", (cat, int(r["id"])))
            return int(r["id"])
        n = now()
        return _insert_returning_id(
            c,
            "INSERT INTO tickets(user_id,status,category,subject,priority,created_at,updated_at) "
            "VALUES(?,'open',?,?,'normal',?,?)",
            (uid, cat, str(subject or "")[:200], n, n),
        )

def get_ticket(tid: int):
    with db() as c:
        return c.execute("""
            SELECT t.*,u.full_name,u.username FROM tickets t
            JOIN users u ON u.user_id=t.user_id WHERE t.id=?
        """, (tid,)).fetchone()

def add_ticket_message(
    tid: int,
    *,
    sender_id: Optional[int],
    direction: str = "in",
    kind: str = "text",
    body: str = "",
    file_id: str = "",
    tg_message_id: int = 0,
) -> tuple[int, bool]:
    """Append one message and update the ticket's counters and priority.

    Returns ``(message_id, priority_raised)``; the flag lets the caller mark an
    escalation in the admin notification it is about to send.
    """
    direction = direction if direction in ("in", "out", "note") else "in"
    body = str(body or "")
    n = now()
    raised = False
    with db() as c:
        t = c.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
        if not t:
            return 0, False
        mid = _insert_returning_id(
            c,
            "INSERT INTO ticket_messages"
            "(ticket_id,sender_id,direction,kind,body,file_id,tg_message_id,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (tid, sender_id, direction, kind, body, file_id, int(tg_message_id or 0), n),
        )
        if direction == "in":
            text = body.lower()
            raised = (
                str(t["priority"] or "normal") != "high"
                and any(word in text for word in TICKET_HIGH_PRIORITY_WORDS)
            )
            if raised:
                c.execute(
                    "UPDATE tickets SET updated_at=?,priority='high',"
                    "unread_admin=COALESCE(unread_admin,0)+1 WHERE id=?",
                    (n, tid),
                )
            else:
                c.execute(
                    "UPDATE tickets SET updated_at=?,"
                    "unread_admin=COALESCE(unread_admin,0)+1 WHERE id=?",
                    (n, tid),
                )
        elif direction == "out":
            c.execute(
                "UPDATE tickets SET updated_at=?,unread_user=COALESCE(unread_user,0)+1,"
                "first_response_at=COALESCE(first_response_at,?) WHERE id=?",
                (n, n, tid),
            )
        else:                                  # internal note: team only
            c.execute("UPDATE tickets SET updated_at=? WHERE id=?", (n, tid))
    return mid, raised

def ticket_messages(tid: int, limit: int = 8, *, include_notes: bool = False) -> list:
    """Newest `limit` messages as an oldest-first transcript."""
    sql = "SELECT * FROM ticket_messages WHERE ticket_id=?"
    if not include_notes:
        sql += " AND direction<>'note'"
    sql += " ORDER BY id DESC LIMIT ?"
    with db() as c:
        rows = c.execute(sql, (tid, int(limit))).fetchall()
    return list(reversed(rows))

def ticket_last_inbound(tid: int):
    with db() as c:
        return c.execute(
            "SELECT * FROM ticket_messages WHERE ticket_id=? AND direction='in' "
            "ORDER BY id DESC LIMIT 1",
            (tid,),
        ).fetchone()

def mark_ticket_seen(tid: int, side: str = "admin") -> None:
    """Clear one side's unread counter and stamp what it covered."""
    column = "unread_admin" if side == "admin" else "unread_user"
    direction = "in" if side == "admin" else "out"
    n = now()
    with db() as c:
        c.execute(f"UPDATE tickets SET {column}=0 WHERE id=?", (tid,))
        c.execute(
            "UPDATE ticket_messages SET seen_at=COALESCE(seen_at,?) "
            "WHERE ticket_id=? AND direction=? AND seen_at IS NULL",
            (n, tid, direction),
        )

def mark_ticket_acknowledged(tid: int) -> None:
    with db() as c:
        c.execute("UPDATE tickets SET ack_at=? WHERE id=? AND ack_at IS NULL", (now(), tid))

def ticket_unread_for_user(uid: int) -> int:
    with db() as c:
        return int(c.execute(
            "SELECT COALESCE(SUM(unread_user),0) FROM tickets WHERE user_id=? AND status='open'",
            (uid,),
        ).fetchone()[0] or 0)

def ticket_unread_admin_total() -> int:
    with db() as c:
        return int(c.execute(
            "SELECT COALESCE(SUM(unread_admin),0) FROM tickets WHERE status='open'"
        ).fetchone()[0] or 0)

def list_tickets(page: int, status: str = "open", category: Optional[str] = None,
                 per_page: int = PAGE_SIZE) -> list:
    """One page of tickets, unread first, then most recently active."""
    status = status if status in ("open", "closed") else "open"
    where = ["t.status=?"]
    params: list[Any] = [status]
    if category and category in TICKET_CATEGORIES:
        where.append("t.category=?")
        params.append(category)
    params += [per_page + 1, max(0, int(page)) * per_page]
    sql = (
        "SELECT t.*,u.full_name,u.username,"
        "(SELECT m.body FROM ticket_messages m WHERE m.ticket_id=t.id AND m.direction<>'note' "
        " ORDER BY m.id DESC LIMIT 1) AS last_body,"
        "(SELECT m.direction FROM ticket_messages m WHERE m.ticket_id=t.id AND m.direction<>'note' "
        " ORDER BY m.id DESC LIMIT 1) AS last_direction "
        "FROM tickets t JOIN users u ON u.user_id=t.user_id "
        "WHERE " + " AND ".join(where) +
        " ORDER BY CASE WHEN t.unread_admin>0 THEN 0 ELSE 1 END, t.updated_at DESC "
        "LIMIT ? OFFSET ?"
    )
    with db() as c:
        return c.execute(sql, tuple(params)).fetchall()

def search_tickets(term: str, per_page: int = PAGE_SIZE) -> list:
    """Find tickets by number, user id, name or username."""
    raw = str(term or "").strip()
    if not raw:
        return []
    base = (
        "SELECT t.*,u.full_name,u.username,"
        "(SELECT m.body FROM ticket_messages m WHERE m.ticket_id=t.id AND m.direction<>'note' "
        " ORDER BY m.id DESC LIMIT 1) AS last_body,"
        "(SELECT m.direction FROM ticket_messages m WHERE m.ticket_id=t.id AND m.direction<>'note' "
        " ORDER BY m.id DESC LIMIT 1) AS last_direction "
        "FROM tickets t JOIN users u ON u.user_id=t.user_id WHERE "
    )
    number = to_int(raw.lstrip("#"))
    with db() as c:
        if number is not None:
            return c.execute(
                base + "(t.id=? OR t.user_id=?) ORDER BY t.updated_at DESC LIMIT ?",
                (number, number, per_page + 1),
            ).fetchall()
        like = f"%{raw}%"
        return c.execute(
            base + "(u.full_name LIKE ? OR u.username LIKE ?) ORDER BY t.updated_at DESC LIMIT ?",
            (like, like, per_page + 1),
        ).fetchall()

def assign_ticket(tid: int, admin_id: int) -> bool:
    with db() as c:
        cur = c.execute(
            "UPDATE tickets SET assigned_to=?,updated_at=? WHERE id=? AND status='open'",
            (int(admin_id), now(), tid),
        )
        return cur.rowcount == 1

def close_ticket(tid: int, actor: Optional[int], reason: str = "") -> bool:
    n = now()
    with db() as c:
        cur = c.execute(
            "UPDATE tickets SET status='closed',closed_at=?,closed_by=?,updated_at=?,"
            "unread_admin=0,subject=COALESCE(NULLIF(?, ''), subject) "
            "WHERE id=? AND status='open'",
            (n, int(actor or 0), n, str(reason or "")[:200], tid),
        )
        return cur.rowcount == 1

def reopen_ticket(tid: int) -> bool:
    """Reopen a closed ticket so the same conversation continues."""
    n = now()
    with db() as c:
        cur = c.execute(
            "UPDATE tickets SET status='open',closed_at=NULL,closed_by=NULL,updated_at=?,"
            "escalated_at=NULL,nudged_at=NULL WHERE id=? AND status='closed'",
            (n, tid),
        )
        return cur.rowcount == 1

def rate_ticket(tid: int, stars: int, comment: Optional[str] = None) -> bool:
    try:
        value = max(1, min(5, int(stars)))
    except (TypeError, ValueError):
        return False
    with db() as c:
        cur = c.execute(
            "UPDATE tickets SET rating=?,rating_comment=COALESCE(?,rating_comment) WHERE id=?",
            (value, (str(comment)[:500] if comment is not None else None), tid),
        )
        return cur.rowcount == 1

def ticket_quick_replies() -> list[tuple[str, str]]:
    """Admin canned replies: the setting, else the built-in defaults."""
    raw = setting("ticket_quick_replies", "").strip()
    if raw:
        out: list[tuple[str, str]] = []
        for chunk in raw.split("||"):
            if "::" not in chunk:
                continue
            label, body = chunk.split("::", 1)
            label, body = label.strip(), body.strip()
            if label and body:
                out.append((label[:24], body[:600]))
        if out:
            return out
    return list(DEFAULT_TICKET_QUICK_REPLIES)

def ticket_stats() -> dict[str, Any]:
    with db() as c:
        open_count = int(c.execute(
            "SELECT COUNT(*) FROM tickets WHERE status='open'").fetchone()[0])
        unread = int(c.execute(
            "SELECT COALESCE(SUM(unread_admin),0) FROM tickets WHERE status='open'"
        ).fetchone()[0] or 0)
        unanswered = int(c.execute(
            "SELECT COUNT(*) FROM tickets WHERE status='open' AND first_response_at IS NULL"
        ).fetchone()[0])
        closed_total = int(c.execute(
            "SELECT COUNT(*) FROM tickets WHERE status='closed'").fetchone()[0])
        rated = c.execute(
            "SELECT COUNT(*),COALESCE(AVG(rating),0) FROM tickets WHERE rating IS NOT NULL"
        ).fetchone()
        rows = c.execute(
            "SELECT created_at,first_response_at,closed_at FROM tickets "
            "WHERE first_response_at IS NOT NULL ORDER BY id DESC LIMIT 200"
        ).fetchall()

    firsts: list[float] = []
    resolves: list[float] = []
    for row in rows:
        opened = parse_db_dt(row["created_at"])
        answered = parse_db_dt(row["first_response_at"])
        if opened and answered:
            firsts.append(max(0.0, (answered - opened).total_seconds()))
        if row["closed_at"] and opened:
            closed = parse_db_dt(row["closed_at"])
            if closed:
                resolves.append(max(0.0, (closed - opened).total_seconds()))
    return {
        "open": open_count,
        "unread": unread,
        "unanswered": unanswered,
        "closed": closed_total,
        "avg_first_minutes": round(sum(firsts) / len(firsts) / 60, 1) if firsts else 0.0,
        "avg_resolve_hours": round(sum(resolves) / len(resolves) / 3600, 1) if resolves else 0.0,
        "rated": int(rated[0] or 0),
        "avg_rating": round(float(rated[1] or 0), 1),
    }

def tickets_to_escalate(minutes: int) -> list:
    """Open tickets nobody answered within the SLA window."""
    cutoff = db_dt(iran_now() - timedelta(minutes=max(1, int(minutes))))
    with db() as c:
        return c.execute(
            "SELECT t.*,u.full_name FROM tickets t JOIN users u ON u.user_id=t.user_id "
            "WHERE t.status='open' AND t.first_response_at IS NULL AND t.escalated_at IS NULL "
            "AND t.created_at<=? ORDER BY t.created_at LIMIT 20",
            (cutoff,),
        ).fetchall()

def mark_ticket_escalated(tid: int) -> None:
    with db() as c:
        c.execute("UPDATE tickets SET escalated_at=? WHERE id=?", (now(), tid))

def tickets_to_nudge(days: int) -> list:
    """Open tickets where the ball is in the user's court and went quiet."""
    cutoff = db_dt(iran_now() - timedelta(days=max(1, int(days))))
    with db() as c:
        return c.execute(
            "SELECT t.*,u.full_name FROM tickets t JOIN users u ON u.user_id=t.user_id "
            "WHERE t.status='open' AND t.nudged_at IS NULL AND t.updated_at<=? "
            "AND (SELECT m.direction FROM ticket_messages m WHERE m.ticket_id=t.id "
            "     AND m.direction<>'note' ORDER BY m.id DESC LIMIT 1)='out' "
            "ORDER BY t.updated_at LIMIT 20",
            (cutoff,),
        ).fetchall()

def mark_ticket_nudged(tid: int) -> None:
    with db() as c:
        c.execute("UPDATE tickets SET nudged_at=? WHERE id=?", (now(), tid))

def tickets_to_autoclose(days: int) -> list:
    """Open tickets idle for `days`, regardless of whose turn it is."""
    cutoff = db_dt(iran_now() - timedelta(days=max(1, int(days))))
    with db() as c:
        return c.execute(
            "SELECT t.*,u.full_name FROM tickets t JOIN users u ON u.user_id=t.user_id "
            "WHERE t.status='open' AND t.updated_at<=? ORDER BY t.updated_at LIMIT 20",
            (cutoff,),
        ).fetchall()

def coupon_by_code(code: str):
    with db() as c:
        return c.execute(
            "SELECT * FROM coupons WHERE code=? COLLATE NOCASE", (code.strip(),)
        ).fetchone()

# Coupon kinds. ``wallet`` is a bonus code: it credits the wallet and is never
# applied to an order, so the order flow must refuse it and vice versa.
KIND_PERCENT = "percent"
KIND_FIXED = "fixed"
KIND_WALLET = "wallet"
COUPON_KINDS = (KIND_PERCENT, KIND_FIXED, KIND_WALLET)

COUPON_KIND_LABELS = {
    KIND_PERCENT: "درصدی",
    KIND_FIXED: "مبلغ ثابت",
    KIND_WALLET: "هدیه نقدی (کیف پول)",
}

# Where a discount code is valid. `all` is the historical behaviour; the other
# scopes pin a code to a product, a product category, or one plan variant.
COUPON_SCOPE_ALL = "all"
COUPON_SCOPE_PRODUCT = "product"
COUPON_SCOPE_CATEGORY = "category"
COUPON_SCOPE_PLAN = "plan"
COUPON_SCOPES = (
    COUPON_SCOPE_ALL, COUPON_SCOPE_PRODUCT, COUPON_SCOPE_CATEGORY, COUPON_SCOPE_PLAN,
)
COUPON_SCOPE_LABELS = {
    COUPON_SCOPE_ALL: "عمومی",
    COUPON_SCOPE_PRODUCT: "محصول",
    COUPON_SCOPE_CATEGORY: "دسته‌بندی",
    COUPON_SCOPE_PLAN: "پلن",
}
_COUPON_SCOPE_TABLES = {
    COUPON_SCOPE_PRODUCT: "products",
    COUPON_SCOPE_CATEGORY: "plan_categories",
    COUPON_SCOPE_PLAN: "plans",
}

# A wallet code without a use cap would be an unlimited money printer, and a
# single redemption above this ceiling is an accounting incident, not a promo.
WALLET_CODE_MIN = 1_000
WALLET_CODE_MAX = 5_000_000


def _coupon_field(row, key: str, default=0):
    """Read a later-added coupon column without breaking older row shapes."""
    try:
        value = row[key]
    except (IndexError, KeyError, TypeError):
        return default
    return default if value is None else value


def coupon_expiry_from_days(days: int) -> str:
    """``expires_at`` for a code that lives ``days`` days; ``""`` means forever."""
    if not days or int(days) <= 0:
        return ""
    return db_dt(iran_now() + timedelta(days=int(days)))


def coupon_limits(cp) -> dict[str, Any]:
    """Later-added limits, safe to read on rows created before they existed."""
    return {
        "expires_at": str(_coupon_field(cp, "expires_at", "") or ""),
        "min_amount": int(_coupon_field(cp, "min_amount", 0) or 0),
        "max_discount": int(_coupon_field(cp, "max_discount", 0) or 0),
        "scope_type": str(_coupon_field(cp, "scope_type", COUPON_SCOPE_ALL) or COUPON_SCOPE_ALL),
        "scope_id": int(_coupon_field(cp, "scope_id", 0) or 0),
    }


def coupon_scope(cp) -> tuple[str, int]:
    """Validated ``(scope_type, scope_id)`` of a coupon row."""
    st = str(_coupon_field(cp, "scope_type", COUPON_SCOPE_ALL) or COUPON_SCOPE_ALL).strip().lower()
    if st not in COUPON_SCOPES:
        st = COUPON_SCOPE_ALL
    try:
        sid = int(_coupon_field(cp, "scope_id", 0) or 0)
    except (TypeError, ValueError):
        sid = 0
    return st, sid


def _coupon_scope_title(c, scope_type: str, scope_id: int) -> str:
    st = str(scope_type or COUPON_SCOPE_ALL).strip().lower()
    if st == COUPON_SCOPE_ALL or st not in COUPON_SCOPES:
        return "عمومی (همه محصولات)"
    sid = int(scope_id or 0)
    title = ""
    variant = ""
    if st == COUPON_SCOPE_PRODUCT:
        row = c.execute("SELECT title FROM products WHERE id=?", (sid,)).fetchone()
        title = str(row["title"] or "") if row else ""
    elif st == COUPON_SCOPE_CATEGORY:
        row = c.execute("SELECT title FROM plan_categories WHERE id=?", (sid,)).fetchone()
        title = str(row["title"] or "") if row else ""
    else:
        row = c.execute(
            "SELECT COALESCE(NULLIF(pr.title,''), p.title) AS title, p.title AS variant "
            "FROM plans p LEFT JOIN products pr ON pr.id=p.product_id WHERE p.id=?",
            (sid,),
        ).fetchone()
        if row:
            title = str(row["title"] or "")
            variant = str(row["variant"] or "")
    if variant and title and variant != title:
        title = f"{title} — {variant}"
    label = COUPON_SCOPE_LABELS.get(st, st)
    return f"{label} «{title}»" if title else f"{label} (نامشخص)"


def coupon_scope_title(scope_type: str, scope_id: int = 0) -> str:
    with db() as c:
        return _coupon_scope_title(c, scope_type, scope_id)


def coupon_scope_label(cp) -> str:
    st, sid = coupon_scope(cp)
    return coupon_scope_title(st, sid)


def normalize_coupon_scope(scope_type, scope_id) -> tuple[Optional[str], Optional[int], str]:
    """Validate a requested scope; returns ``(type, id, error)``."""
    st = str(scope_type or COUPON_SCOPE_ALL).strip().lower()
    if st not in COUPON_SCOPES:
        return None, None, "محدوده کد نامعتبر است."
    if st == COUPON_SCOPE_ALL:
        return st, 0, ""
    try:
        sid = int(scope_id or 0)
    except (TypeError, ValueError):
        sid = 0
    if sid <= 0:
        return None, None, "برای کد محدودشده باید یک مورد را انتخاب کنی."
    table = _COUPON_SCOPE_TABLES[st]
    with db() as c:
        row = c.execute(f"SELECT id FROM {table} WHERE id=?", (sid,)).fetchone()
    if not row:
        return None, None, "محدوده انتخاب‌شده پیدا نشد."
    return st, sid, ""


def parse_coupon_scope_token(token: Any) -> Optional[tuple[str, int]]:
    """Parse the compact text-form scope token: ``all`` or ``product:3``.

    Accepts ``cat``/``category`` and a few Persian aliases; returns ``None``
    for anything unparseable so the caller can refuse the whole form.
    """
    raw = str(token or "").strip().lower()
    if not raw or raw in ("all", "*", "عمومی", "همه"):
        return (COUPON_SCOPE_ALL, 0)
    aliases = {
        "cat": COUPON_SCOPE_CATEGORY,
        "دسته": COUPON_SCOPE_CATEGORY,
        "دسته‌بندی": COUPON_SCOPE_CATEGORY,
        "محصول": COUPON_SCOPE_PRODUCT,
        "پلن": COUPON_SCOPE_PLAN,
    }
    parts = re.split(r"[:=]", raw, maxsplit=1)
    if len(parts) == 2:
        st = aliases.get(parts[0].strip(), parts[0].strip())
        if st in (COUPON_SCOPE_PRODUCT, COUPON_SCOPE_CATEGORY, COUPON_SCOPE_PLAN):
            num = to_int(parts[1].strip())
            if num is not None and num > 0:
                return (st, num)
    return None


def _coupon_scope_error(c, cp, order) -> Optional[str]:
    """Why this coupon cannot apply to this order's plan, or ``None``."""
    st, sid = coupon_scope(cp)
    if st == COUPON_SCOPE_ALL:
        return None
    plan = None
    if order["plan_id"]:
        plan = c.execute(
            "SELECT p.id,p.product_id,pr.category_id AS product_category_id "
            "FROM plans p LEFT JOIN products pr ON pr.id=p.product_id WHERE p.id=?",
            (int(order["plan_id"]),),
        ).fetchone()
    if st == COUPON_SCOPE_PLAN:
        if plan and int(plan["id"]) == sid:
            return None
    elif st == COUPON_SCOPE_PRODUCT:
        if plan and plan["product_id"] and int(plan["product_id"]) == sid:
            return None
    elif st == COUPON_SCOPE_CATEGORY:
        if plan and plan["product_category_id"] and int(plan["product_category_id"]) == sid:
            return None
    return (
        f"این کد فقط برای {_coupon_scope_title(c, st, sid)} است "
        "و برای این سفارش قابل استفاده نیست."
    )


def coupon_expired(cp) -> bool:
    expires_at = str(_coupon_field(cp, "expires_at", "") or "")
    return bool(expires_at) and expires_at <= now()


def coupon_remaining(cp) -> Optional[int]:
    """Uses left, or ``None`` when the code has no cap."""
    max_uses = int(cp["max_uses"] or 0)
    if max_uses <= 0:
        return None
    return max(0, max_uses - int(cp["used_count"] or 0))


def coupon_value_label(cp) -> str:
    kind = str(cp["kind"] or "")
    if kind == KIND_PERCENT:
        return f"{int(cp['value'])}%"
    return money(int(cp["value"]))


COUPON_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _coupon_rule_error(kind: str, value: int, max_uses: int) -> Optional[str]:
    """Why a coupon's kind/value/uses combination is invalid, or None."""
    if kind not in COUPON_KINDS:
        return "نوع کد نامعتبر است."
    if kind == KIND_PERCENT:
        if not (0 < value <= 100):
            return "درصد باید بین ۱ تا ۱۰۰ باشد."
    elif kind == KIND_WALLET:
        if not (WALLET_CODE_MIN <= value <= WALLET_CODE_MAX):
            return (
                f"مبلغ هدیه باید بین {money(WALLET_CODE_MIN)} و {money(WALLET_CODE_MAX)} باشد."
            )
        if max_uses <= 0:
            return "کد هدیه نقدی باید سقف استفاده داشته باشد (حداقل ۱)."
    else:  # KIND_FIXED
        if value <= 0:
            return "مبلغ کد باید بزرگ‌تر از صفر باشد."
    return None


def bulk_create_coupons(
    count: int,
    kind: str,
    value: int,
    max_uses: int,
    *,
    min_len: int = 8,
    max_len: int = 8,
    prefix: str = "",
    expires_at: str = "",
    min_amount: int = 0,
    max_discount: int = 0,
    scope_type: str = COUPON_SCOPE_ALL,
    scope_id: int = 0,
) -> tuple[bool, Any]:
    """Create several random coupon codes in one transaction.

    Lengths can vary per code (`min_len`..`max_len` for the random part); an
    optional prefix is prepended. Returns (True, [codes]) or (False, reason).
    """
    count = int(count or 0)
    if not (1 <= count <= 200):
        return False, "تعداد کد باید بین ۱ تا ۲۰۰ باشد."
    kind = str(kind or "").strip().lower()
    value = int(value or 0)
    max_uses = int(max_uses or 0)
    min_amount = max(0, int(min_amount or 0))
    max_discount = max(0, int(max_discount or 0))
    min_len = int(min_len or 0)
    max_len = int(max_len or 0)
    if min_len > max_len:
        min_len, max_len = max_len, min_len
    prefix = str(prefix or "").strip().upper().replace(" ", "")
    if prefix and not re.fullmatch(r"[A-Z0-9_-]{1,6}", prefix):
        return False, "پیشوند باید ۱ تا ۶ کاراکتر انگلیسی/عدد باشد (مثل ZK یا OFF)."
    if min_len < 2 or max_len > 30 or len(prefix) + max_len > 30:
        return False, "طول بخش تصادفی باید بین ۲ تا ۳۰ (منهای طول پیشوند) باشد."
    rule_error = _coupon_rule_error(kind, value, max_uses)
    if rule_error:
        return False, rule_error
    scope_type, scope_id, scope_error = normalize_coupon_scope(scope_type, scope_id)
    if scope_error:
        return False, scope_error
    if kind == KIND_WALLET and scope_type != COUPON_SCOPE_ALL:
        return False, "کد هدیه نقدی محدوده محصول ندارد؛ محدوده را عمومی بگذار."

    codes: list[str] = []
    seen: set[str] = set()
    with db() as c:
        for _ in range(count):
            created = None
            for _attempt in range(80):
                length = min_len if min_len == max_len else secrets.choice(
                    range(min_len, max_len + 1)
                )
                candidate = prefix + "".join(secrets.choice(COUPON_CODE_ALPHABET) for _ in range(length))
                if candidate in seen:
                    continue
                exists = c.execute("SELECT 1 FROM coupons WHERE code=?", (candidate,)).fetchone()
                if exists:
                    continue
                try:
                    c.execute(
                        "INSERT INTO coupons(code,kind,value,max_uses,used_count,is_active,"
                        "created_at,expires_at,min_amount,max_discount,scope_type,scope_id) "
                        "VALUES(?,?,?,?,0,1,?,?,?,?,?,?)",
                        (candidate, kind, value, max_uses, now(), expires_at or None,
                         min_amount, max_discount, scope_type, scope_id),
                    )
                except INTEGRITY_ERRORS:
                    continue
                created = candidate
                break
            if not created:
                raise RuntimeError("فضای کدهای تصادفی کافی نیست؛ طول یا تعداد را کم کن.")
            seen.add(created)
            codes.append(created)
    return True, codes


def create_coupon(
    code: str,
    kind: str,
    value: int,
    max_uses: int,
    *,
    expires_at: str = "",
    min_amount: int = 0,
    max_discount: int = 0,
    owner_user_id: int = 0,
    scope_type: str = COUPON_SCOPE_ALL,
    scope_id: int = 0,
) -> tuple[bool, str]:
    """Create a coupon/bonus code with the limits its kind actually needs.

    Every rule lives here so the legacy pipe form and the guided admin flow
    cannot create a code that the redemption path would have to reject.
    """
    code = (code or "").strip().replace(" ", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{2,30}", code):
        return False, "کد باید ۲ تا ۳۰ کاراکتر انگلیسی/عدد باشد."
    if kind not in COUPON_KINDS:
        return False, "نوع کد نامعتبر است."

    value = int(value or 0)
    max_uses = int(max_uses or 0)
    min_amount = max(0, int(min_amount or 0))
    max_discount = max(0, int(max_discount or 0))

    rule_error = _coupon_rule_error(kind, value, max_uses)
    if rule_error:
        return False, rule_error
    scope_type, scope_id, scope_error = normalize_coupon_scope(scope_type, scope_id)
    if scope_error:
        return False, scope_error
    if kind == KIND_WALLET and scope_type != COUPON_SCOPE_ALL:
        return False, "کد هدیه نقدی محدوده محصول ندارد؛ محدوده را عمومی بگذار."

    try:
        with db() as c:
            c.execute(
                "INSERT INTO coupons(code,kind,value,max_uses,used_count,is_active,"
                "created_at,expires_at,min_amount,max_discount,owner_user_id,"
                "scope_type,scope_id) "
                "VALUES(?,?,?,?,0,1,?,?,?,?,?,?,?)",
                (code, kind, value, max_uses, now(), expires_at or None,
                 min_amount, max_discount, int(owner_user_id) or None,
                 scope_type, scope_id),
            )
    except INTEGRITY_ERRORS:
        return False, "این کد قبلاً ساخته شده است."
    return True, code


def coupons_overview(limit: int = 30, offset: int = 0) -> list:
    """Coupons with the numbers an admin actually needs to judge a code."""
    with db() as c:
        return c.execute(
            "SELECT cp.*, "
            "COALESCE((SELECT SUM(o.discount_amount) FROM orders o "
            "          WHERE o.coupon_code=cp.code COLLATE NOCASE),0) AS discount_total, "
            "COALESCE((SELECT COUNT(*) FROM coupon_uses cu WHERE cu.coupon_id=cp.id),0) AS redemptions "
            "FROM coupons cp ORDER BY cp.id DESC LIMIT ? OFFSET ?",
            (max(1, int(limit)), max(0, int(offset))),
        ).fetchall()


def redeem_bonus_code(uid: int, code: str) -> tuple[bool, str]:
    """Spend a wallet (bonus) code: credit the wallet exactly once.

    The wallet write happens on this transaction's own connection on purpose:
    ``change_wallet`` opens its own connection and ``BEGIN IMMEDIATE``, which
    would nest and see a stale balance.
    """
    code = (code or "").strip()
    if not code:
        return False, "کد را بفرست."

    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")

        cp = c.execute(
            "SELECT * FROM coupons WHERE code=? COLLATE NOCASE", (code,)
        ).fetchone()
        if not cp or not int(cp["is_active"]):
            c.rollback()
            return False, "کد معتبر نیست."
        if str(cp["kind"]) != KIND_WALLET:
            c.rollback()
            return False, "این کد کد تخفیف سفارش است؛ در صفحه سفارش ثبتش کن."
        if coupon_expired(cp):
            c.rollback()
            return False, "این کد منقضی شده است."
        remaining = coupon_remaining(cp)
        if remaining is not None and remaining <= 0:
            c.rollback()
            return False, "ظرفیت این کد تمام شده است."

        rr = c.execute(
            "SELECT * FROM referral_rewards WHERE coupon_code=? COLLATE NOCASE",
            (cp["code"],),
        ).fetchone()
        owner = int(_coupon_field(cp, "owner_user_id", 0) or 0)
        if owner and owner != int(uid):
            c.rollback()
            return False, "این کد برای حساب شما صادر نشده است."
        if rr and int(rr["owner_user_id"]) != int(uid):
            c.rollback()
            return False, "این کد برای حساب شما صادر نشده است."
        if rr and rr["used_at"]:
            c.rollback()
            return False, "این کد قبلاً استفاده شده است."

        previous = c.execute(
            "SELECT 1 FROM coupon_uses WHERE coupon_id=? AND user_id=?",
            (cp["id"], uid),
        ).fetchone()
        if previous:
            c.rollback()
            return False, "قبلاً از این کد استفاده کردی."

        row = c.execute(
            "SELECT wallet_balance FROM users WHERE user_id=?", (uid,)
        ).fetchone()
        if not row:
            c.rollback()
            return False, "حساب کاربری پیدا نشد."

        amount = int(cp["value"])
        new_balance = int(row["wallet_balance"] or 0) + amount
        c.execute("UPDATE users SET wallet_balance=? WHERE user_id=?", (new_balance, uid))
        c.execute(
            "INSERT INTO wallet_transactions(user_id,amount,tx_type,reference_type,"
            "reference_id,note,created_at) VALUES(?,?,?,?,?,?,?)",
            (uid, amount, "bonus_code", "coupon", int(cp["id"]),
             f"کد هدیه {cp['code']}", now()),
        )
        # order_id 0 marks a redemption that has no order behind it.
        c.execute(
            "INSERT INTO coupon_uses(coupon_id,user_id,order_id,created_at) VALUES(?,?,0,?)",
            (cp["id"], uid, now()),
        )
        c.execute(
            "UPDATE coupons SET used_count=used_count+1 WHERE id=?", (cp["id"],)
        )
        if rr:
            c.execute(
                "UPDATE referral_rewards SET used_at=? "
                "WHERE coupon_code=? COLLATE NOCASE AND used_at IS NULL",
                (now(), cp["code"]),
            )
        c.commit()
        return True, f"{money(amount)} به کیف پول شما اضافه شد."

    except INTEGRITY_ERRORS:
        c.rollback()
        return False, "این کد همین حالا استفاده شد؛ دوباره تلاش کن."
    except Exception:
        c.rollback()
        log.exception("bonus code redeem failed uid=%s code=%s", uid, code[:30])
        return False, "خطای موقت در ثبت کد؛ دوباره تلاش کن."
    finally:
        c.close()

def apply_coupon(uid: int, oid: int, code: str) -> tuple[bool, str]:
    code = code.strip()
    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")

        order = c.execute(
            "SELECT * FROM orders WHERE id=? AND user_id=?",
            (oid, uid)
        ).fetchone()
        if not order or order["status"] != AWAIT_RECEIPT:
            c.rollback()
            return False, "سفارش قابل تخفیف نیست."
        if order["coupon_code"]:
            c.rollback()
            return False, "قبلاً روی این سفارش تخفیف اعمال شده."

        cp = c.execute(
            "SELECT * FROM coupons WHERE code=? COLLATE NOCASE",
            (code,)
        ).fetchone()
        if not cp or not cp["is_active"]:
            c.rollback()
            return False, "کد تخفیف معتبر نیست."
        if str(cp["kind"]) == KIND_WALLET:
            c.rollback()
            return False, "این کد هدیه نقدی است؛ از کیف پول ثبتش کن."
        if coupon_expired(cp):
            c.rollback()
            return False, "این کد تخفیف منقضی شده است."

        rr = c.execute(
            "SELECT * FROM referral_rewards WHERE coupon_code=? COLLATE NOCASE",
            (cp["code"],)
        ).fetchone()
        owner = int(_coupon_field(cp, "owner_user_id", 0) or 0)
        if owner and owner != int(uid):
            c.rollback()
            return False, "این کد برای حساب شما صادر نشده است."
        if rr and int(rr["owner_user_id"]) != int(uid):
            c.rollback()
            return False, "این کد جایزه شخصی است و برای حساب شما صادر نشده."
        if rr and rr["used_at"]:
            c.rollback()
            return False, "این کد جایزه قبلاً استفاده شده."

        scope_error = _coupon_scope_error(c, cp, order)
        if scope_error:
            c.rollback()
            return False, scope_error

        if cp["max_uses"] > 0 and cp["used_count"] >= cp["max_uses"]:
            c.rollback()
            return False, "ظرفیت کد تخفیف تمام شده."

        previous = c.execute(
            "SELECT 1 FROM coupon_uses WHERE coupon_id=? AND user_id=?",
            (cp["id"], uid)
        ).fetchone()
        if previous:
            c.rollback()
            return False, "قبلاً از این کد استفاده کردی."

        base = int(order["base_amount"])
        min_amount = int(_coupon_field(cp, "min_amount", 0) or 0)
        if min_amount and base < min_amount:
            c.rollback()
            return False, f"این کد برای سفارش‌های بالای {money(min_amount)} است."

        if cp["kind"] == KIND_PERCENT:
            discount = int(base * min(max(int(cp["value"]), 0), 100) / 100)
            cap = int(_coupon_field(cp, "max_discount", 0) or 0)
            if cap:
                discount = min(discount, cap)
        elif cp["kind"] == KIND_FIXED:
            discount = min(max(int(cp["value"]), 0), base)
        else:
            c.rollback()
            return False, "نوع کد تخفیف معتبر نیست."

        final = max(0, base - discount)

        cur = c.execute(
            "UPDATE orders SET discount_amount=?,final_amount=?,coupon_code=?,updated_at=? "
            "WHERE id=? AND user_id=? AND status=? AND coupon_code IS NULL",
            (discount, final, cp["code"], now(), oid, uid, AWAIT_RECEIPT)
        )
        if cur.rowcount != 1:
            c.rollback()
            return False, "وضعیت سفارش تغییر کرده؛ دوباره تلاش کن."

        c.execute(
            "INSERT INTO coupon_uses(coupon_id,user_id,order_id,created_at) VALUES(?,?,?,?)",
            (cp["id"], uid, oid, now())
        )
        c.execute(
            "UPDATE coupons SET used_count=used_count+1 WHERE id=?",
            (cp["id"],)
        )

        if rr:
            c.execute(
                "UPDATE referral_rewards SET used_at=? "
                "WHERE coupon_code=? COLLATE NOCASE AND used_at IS NULL",
                (now(), cp["code"])
            )

        c.commit()
        return True, f"{money(discount)} تخفیف اعمال شد."

    except INTEGRITY_ERRORS:
        c.rollback()
        return False, "این کد قبلاً استفاده یا رزرو شده."
    except Exception:
        c.rollback()
        log.exception("coupon apply failed uid=%s order=%s", uid, oid)
        return False, "خطای موقت در اعمال کد؛ دوباره تلاش کن."
    finally:
        c.close()


# ============================ Wheel of fortune ============================
# Every spin is one transaction: entry fee out of the wallet, draw, prize in,
# and a wheel_spins row so the result can be audited like any other payout.

def wheel_settings() -> dict[str, Any]:
    """Current wheel configuration, with prizes already validated."""
    return {
        "enabled": setting_on("wheel_enabled"),
        "cost": max(0, to_int(setting("wheel_cost", "0")) or 0),
        "cooldown_hours": max(0, to_int(setting("wheel_cooldown_hours", "24")) or 0),
        "prizes": wheelmod.normalize_prizes(setting("wheel_prizes", "")),
    }


def wheel_set_prizes(prizes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Persist a validated prize table; returns what was actually stored."""
    clean = wheelmod.normalize_prizes(prizes)
    set_setting("wheel_prizes", wheelmod.dump_prizes(clean))
    return clean


def wheel_last_spin(uid: int):
    with db() as c:
        return c.execute(
            "SELECT * FROM wheel_spins WHERE user_id=? ORDER BY id DESC LIMIT 1",
            (uid,),
        ).fetchone()


def _wait_label(seconds: int) -> str:
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes = rest // 60
    if hours:
        return f"{hours} ساعت و {minutes} دقیقه"
    if minutes:
        return f"{minutes} دقیقه"
    return "کمتر از یک دقیقه"


def human_wait(seconds: int) -> str:
    """Short Persian label for a remaining wait, used in user-facing text."""
    return _wait_label(seconds)


def wheel_cooldown_remaining(uid: int, cooldown_hours: Optional[int] = None) -> int:
    """Seconds until this user may spin again (0 when ready)."""
    hours = wheel_settings()["cooldown_hours"] if cooldown_hours is None else int(cooldown_hours)
    if hours <= 0:
        return 0
    last = wheel_last_spin(uid)
    if not last:
        return 0
    last_dt = parse_db_dt(str(last["created_at"]))
    if not last_dt:
        return 0
    delta = (last_dt + timedelta(hours=hours) - iran_now()).total_seconds()
    return max(0, int(delta))


def spin_wheel(uid: int) -> tuple[bool, str, dict[str, Any]]:
    """Run one spin. Returns (ok, error_message, result_payload)."""
    cfg = wheel_settings()
    if not cfg["enabled"]:
        return False, "گردونه شانس فعلاً غیرفعال است.", {}

    prizes = cfg["prizes"]
    cost = int(cfg["cost"])
    wait = wheel_cooldown_remaining(uid, cfg["cooldown_hours"])
    if wait > 0:
        return False, f"تا چرخش بعدی {_wait_label(wait)} مانده.", {"wait": wait}

    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute(
            "SELECT wallet_balance FROM users WHERE user_id=?", (uid,)
        ).fetchone()
        if not row:
            c.rollback()
            return False, "حساب کاربری پیدا نشد.", {}

        balance = int(row["wallet_balance"] or 0)
        if cost > balance:
            c.rollback()
            return False, f"برای چرخش {money(cost)} موجودی کیف پول لازم است.", {}

        stamp = now()
        if cost:
            balance -= cost
            c.execute("UPDATE users SET wallet_balance=? WHERE user_id=?", (balance, uid))
            c.execute(
                "INSERT INTO wallet_transactions(user_id,amount,tx_type,reference_type,"
                "reference_id,note,created_at) VALUES(?,?,?,?,?,?,?)",
                (uid, -cost, "wheel_cost", "wheel", None, "هزینه چرخش گردونه", stamp),
            )

        sector = wheelmod.pick_prize(prizes)
        prize = prizes[sector]
        coupon_code = ""
        if prize["kind"] == wheelmod.PRIZE_KIND_WALLET:
            balance += int(prize["value"])
            c.execute("UPDATE users SET wallet_balance=? WHERE user_id=?", (balance, uid))
            c.execute(
                "INSERT INTO wallet_transactions(user_id,amount,tx_type,reference_type,"
                "reference_id,note,created_at) VALUES(?,?,?,?,?,?,?)",
                (uid, int(prize["value"]), "wheel_prize", "wheel", None,
                 f"جایزه گردونه: {prize['label']}", stamp),
            )
        elif prize["kind"] == wheelmod.PRIZE_KIND_COUPON:
            # A personal code: owner-bound, one use, seven days to spend.
            coupon_code = f"WHEEL-{secrets.token_hex(3).upper()}"
            c.execute(
                "INSERT INTO coupons(code,kind,value,max_uses,used_count,is_active,"
                "created_at,expires_at,min_amount,max_discount,owner_user_id) "
                "VALUES(?,?,?,?,0,1,?,?,0,0,?)",
                (coupon_code, KIND_PERCENT, int(prize["value"]), 1, stamp,
                 coupon_expiry_from_days(7), int(uid)),
            )

        c.execute(
            "INSERT INTO wheel_spins(user_id,sector,prize_label,prize_kind,prize_value,"
            "cost,created_at) VALUES(?,?,?,?,?,?,?)",
            (uid, sector, str(prize["label"])[:40], str(prize["kind"]),
             int(prize["value"]), cost, stamp),
        )
        c.commit()
        return True, "", {
            "prize": prize,
            "sector": sector,
            "prizes": prizes,
            "coupon_code": coupon_code,
            "balance": balance,
            "cost": cost,
        }

    except INTEGRITY_ERRORS:
        c.rollback()
        return False, "چرخش ثبت نشد؛ دوباره تلاش کن.", {}
    except Exception:
        c.rollback()
        log.exception("wheel spin failed uid=%s", uid)
        return False, "خطای موقت در چرخش گردونه؛ دوباره تلاش کن.", {}
    finally:
        c.close()


def wheel_stats() -> dict[str, Any]:
    """Owner-facing numbers: how many spins, and what they have paid out."""
    with db() as c:
        row = c.execute(
            "SELECT COUNT(*) AS spins, "
            "COALESCE(SUM(CASE WHEN prize_kind='wallet' THEN prize_value ELSE 0 END),0) AS paid, "
            "COALESCE(SUM(cost),0) AS charged, "
            "COUNT(DISTINCT user_id) AS players "
            "FROM wheel_spins"
        ).fetchone()
    return {
        "spins": int(row["spins"] or 0),
        "paid": int(row["paid"] or 0),
        "charged": int(row["charged"] or 0),
        "players": int(row["players"] or 0),
    }
