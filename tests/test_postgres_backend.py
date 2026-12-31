# -*- coding: utf-8 -*-
"""Run the suite against PostgreSQL, proving the dialect layer really works.

These tests are skipped unless ``TEST_POSTGRES_DSN`` is set, so the default
SQLite run is unaffected. Point it at a scratch database, e.g.::

    TEST_POSTGRES_DSN=postgresql://xui:pw@host:5432/zk_test python -m pytest tests

Each test truncates every table afterwards, so the database can be reused.
"""

import os
import tempfile
import unittest
from pathlib import Path

from zankode import db as dbmod
from zankode import storage

DSN = os.environ.get("TEST_POSTGRES_DSN", "").strip()


def _pg_available() -> bool:
    if not DSN:
        return False
    try:
        import psycopg            # noqa: F401
    except ImportError:
        return False
    try:
        conn = dbmod.connect_postgres(DSN)
    except Exception:
        return False
    conn.close()
    return True


PG = _pg_available()

class _FakeUser:
    """Minimal stand-in for telegram.User, which is what upsert_user expects."""

    def __init__(self, uid, username, full_name):
        self.id = uid
        self.username = username
        self.full_name = full_name
        self.first_name = full_name
        self.last_name = ""


def _user(uid, username, full_name):
    return _FakeUser(uid, username, full_name)




@unittest.skipUnless(PG, "TEST_POSTGRES_DSN not set or psycopg/database unavailable")
class PostgresBackendTests(unittest.TestCase):
    """The schema and the hot write paths must work on PostgreSQL."""

    @classmethod
    def setUpClass(cls):
        cls._old_backend = os.environ.get("DB_BACKEND")
        cls._old_dsn = os.environ.get("DB_DSN")
        cls._old_path = storage.DB_PATH
        os.environ["DB_BACKEND"] = "postgres"
        os.environ["DB_DSN"] = DSN
        # DB_PATH stays a Path because maintenance helpers touch it as a file;
        # the postgres branch reads DB_DSN instead.
        cls._tmpdir = tempfile.TemporaryDirectory()
        storage.DB_PATH = Path(cls._tmpdir.name) / "unused.db"
        storage.init_db()

    @classmethod
    def tearDownClass(cls):
        os.environ["DB_BACKEND"] = cls._old_backend or "sqlite"
        if cls._old_dsn is None:
            os.environ.pop("DB_DSN", None)
        else:
            os.environ["DB_DSN"] = cls._old_dsn
        storage.DB_PATH = cls._old_path
        cls._tmpdir.cleanup()
        if cls._old_backend:
            os.environ["DB_BACKEND"] = cls._old_backend
        else:
            os.environ.pop("DB_BACKEND", None)

    def tearDown(self):
        # leave the scratch DB clean for the next test
        with storage.db() as c:
            tables = [
                "payment_cards",
                # ledger tables: the backup test creates them in this database
                "payment_event", "invoice", "address_lease", "chain_cursor",
                "sweep_record", "audit_log", "schema_meta",
                "test_claims", "test_inventory", "test_reviews", "user_notes",
                "admin_alerts",
                "wallet_transactions", "wallet_topups", "gift_codes",
                "xui_services", "referral_commissions", "referral_rewards",
                "referrals", "stock_alerts", "audit", "actions", "tickets",
                "orders", "coupon_uses", "coupons", "inventory", "plans",
                "products", "plan_categories", "broadcast_jobs", "settings", "users",
            ]
            for t in tables:
                try:
                    c.execute(f"DELETE FROM {t}")
                except Exception:
                    pass

    def test_backend_is_postgres(self):
        self.assertTrue(dbmod.is_postgres())

    def test_schema_created_on_postgres(self):
        with storage.db() as c:
            cols = c.table_columns("users")
        self.assertIn("user_id", cols)
        self.assertIn("language", cols)
        with storage.db() as c:
            cols = c.table_columns("orders")
        self.assertIn("plan_title", cols)

    def test_user_language_roundtrip_on_postgres(self):
        storage.upsert_user(_user(8011, "pg_lang", "PG Lang"))
        storage.set_user_language(8011, "en")
        self.assertEqual(storage.user_language(8011), "en")

    def test_identity_columns_are_usable(self):
        """AUTOINCREMENT -> identity: inserting and reading id back must work."""
        storage.upsert_user(_user(8001, "pg_user", "PG Tester"))
        self.assertIsNotNone(storage.get_user(8001))
        plan = {
            "id": 1, "title": "t", "price": 1000, "duration_days": 30,
            "provision_mode": "inventory", "xui_inbound_ids": "",
            "xui_traffic_gb": 0, "xui_ip_limit": 1,
        }
        oid = storage.create_order(uid=8001, plan=plan)
        self.assertIsInstance(oid, int)
        self.assertGreater(oid, 0)
        order = storage.get_order(oid)
        self.assertEqual(order["plan_title"], "t")

    def test_settings_upsert_is_portable(self):
        storage.set_setting("pg_probe", "one")
        storage.set_setting("pg_probe", "two")
        self.assertEqual(storage.setting("pg_probe"), "two")

    def test_table_columns_reports_types(self):
        with storage.db() as c:
            cols = c.table_columns("test_claims")
        self.assertIn("inventory_id", cols)
        self.assertFalse(cols["inventory_id"]["notnull"],
                         "inventory_id must be nullable for xui-mode claims")

    def test_xui_mode_test_claim_inserts(self):
        """The exact case that failed on SQLite: NULL inventory_id."""
        storage.upsert_user(_user(8002, "claimer", "Claimer"))
        storage.record_test_claim_xui(
            8002, email="test-8002", sub_id="sub", config_text="cfg")
        claim = storage.get_test_claim(8002)
        self.assertIsNotNone(claim)
        self.assertEqual(claim["mode"], "xui")
        self.assertIsNone(claim["inventory_id"])

    def test_inventory_claim_still_works(self):
        storage.upsert_user(_user(8003, "inv_claimer", "Inv"))
        storage.add_test_stock(["cfgA", "cfgB"])
        got = storage.pop_test_stock_for_user(8003)
        self.assertEqual(got, "cfgA")

    def test_row_supports_name_and_index(self):
        storage.upsert_user(_user(8004, "rowy", "Rowy"))
        with storage.db() as c:
            row = c.execute("SELECT user_id, full_name FROM users WHERE user_id=?",
                            (8004,)).fetchone()
        self.assertEqual(row["user_id"], 8004)
        self.assertEqual(row[0], 8004)
        self.assertEqual(row.get("missing", "d"), "d")

    def test_startup_integrity_check_runs_on_postgres(self):
        """main() calls this before polling; PRAGMA quick_check crashed it."""
        storage.database_integrity_check()

    def test_referral_screen_queries_work_on_postgres(self):
        """Grouping with a bound parameter is SQLite-only.

        ``referral_locked_rates`` used ``GROUP BY COALESCE(rate_percent, ?)``,
        which PostgreSQL rejects ("column must appear in the GROUP BY clause"),
        so the 🎁 دعوت دوستان screen and the claim button did nothing on a
        Postgres deployment. The rates are grouped in Python now.
        """
        from zankode import ui

        # The class-level tearDown wipes `settings`; init_db() re-seeds the
        # defaults (DO NOTHING), which is exactly what a restart does.
        storage.init_db()
        with storage.db() as c:
            plan = c.execute("SELECT * FROM plans ORDER BY price LIMIT 1").fetchone()
        storage.upsert_user(_user(8101, "ref_owner", "Owner"))
        storage.upsert_user(_user(8102, "ref_friend", "Friend"))
        storage.upsert_user(_user(8103, "ref_friend2", "Friend2"))

        storage.register_referral(8102, 8101)                # frozen at the default
        self.assertEqual(storage.referral_locked_rates(8101), [{"rate": 10, "count": 1}])

        storage.set_setting("referral_commission_percent", "4")
        storage.register_referral(8103, 8101)                # frozen at 4%
        self.assertEqual(
            storage.referral_locked_rates(8101),
            [{"rate": 4, "count": 1}, {"rate": 10, "count": 1}],
        )

        # A legacy row with no stored rate falls back to the live setting.
        with storage.db() as c:
            c.execute("UPDATE referrals SET rate_percent=NULL WHERE referred_user_id=8102")
        storage.set_setting("referral_commission_percent", "10")
        self.assertEqual(
            storage.referral_locked_rates(8101),
            [{"rate": 4, "count": 1}, {"rate": 10, "count": 1}],
        )

        text = ui.referral_text(8101, "zankodebot")
        self.assertIn("?start=ref_8101", text)
        self.assertIn("🔒", text)

        oid = storage.create_order(8103, plan)
        storage.update_status(oid, storage.COMPLETED, completed=True)
        reward = storage.apply_referral_wallet_rewards(oid)
        self.assertEqual(reward["rate"], 4)
        self.assertEqual(reward["commission"], int(plan["price"]) * 4 // 100)

    def test_admin_alerts_record_and_resolve_on_postgres(self):
        """`record_admin_alert` needs RETURNING id, and the resolve UPDATE must
        report a row count — both differ from SQLite."""
        alert_id = storage.record_admin_alert("receipt", 77, 900, 900, 1234, has_photo=1)
        self.assertIsInstance(alert_id, int)
        self.assertGreater(alert_id, 0)

        rows = storage.unresolved_admin_alerts("receipt", 77)
        self.assertEqual(len(rows), 1)
        self.assertEqual(int(rows[0]["message_id"]), 1234)
        self.assertEqual(int(rows[0]["has_photo"]), 1)

        self.assertEqual(storage.mark_admin_alerts_resolved([alert_id], 900), 1)
        self.assertEqual(storage.mark_admin_alerts_resolved([alert_id], 900), 0)
        self.assertEqual(storage.unresolved_admin_alerts("receipt", 77), [])
        self.assertIsNotNone(storage.admin_alert_resolution("receipt", 77))

    def test_missing_ledger_database_is_created_on_postgres(self):
        """A clean server has no `payments` database; startup must create it.

        `payments_core.init_schema` only creates tables inside an existing
        database, so without this a fresh deploy kept logging
        `database "payments" does not exist` and crypto stayed disabled.
        """
        import os

        import psycopg

        from zankode.payments import crypto as crypto_pay

        name = "zk_ledger_probe"
        base = os.environ["TEST_POSTGRES_DSN"]
        admin = base.rsplit("/", 1)[0] + "/postgres"
        with psycopg.connect(admin, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{name}"')

        old = os.environ.get("PAYMENTS_DB_URL")
        os.environ["PAYMENTS_DB_URL"] = base.rsplit("/", 1)[0] + "/" + name
        try:
            self.assertEqual(crypto_pay.ensure_ledger_database(), "")
            with psycopg.connect(admin) as c:
                row = c.execute(
                    "SELECT 1 FROM pg_database WHERE datname=%s", (name,)
                ).fetchone()
            self.assertIsNotNone(row, "the ledger database was not created")
            # idempotent: a second startup finds it and does nothing
            self.assertEqual(crypto_pay.ensure_ledger_database(), "")
        finally:
            if old is None:
                os.environ.pop("PAYMENTS_DB_URL", None)
            else:
                os.environ["PAYMENTS_DB_URL"] = old
            with psycopg.connect(admin, autocommit=True) as c:
                c.execute(f'DROP DATABASE IF EXISTS "{name}"')

    def test_backup_dump_works_on_postgres(self):
        """The admin backup used sqlite3.backup(), which does not exist here."""
        from zankode import services
        path, name = services._dump_postgres_backup()
        try:
            import zipfile
            with zipfile.ZipFile(path) as zf:
                names = zf.namelist()
            self.assertTrue(name.endswith(".zip"))
            self.assertIn("README.txt", names)
            self.assertIn("users.csv", names)
        finally:
            import os
            os.remove(path)

    def test_backup_includes_the_ledger_database(self):
        """The ledger is a separate database; the shop dump cannot reach it.

        Without this the archive looks complete while holding none of the invoices
        or address leases — the two things the bot cannot rebuild from the chain.
        """
        import zipfile
        from payments_core.db import init_schema, make_engine
        from zankode import services

        ledger_url = DSN.replace("postgresql://", "postgresql+psycopg://", 1)
        old = os.environ.get("PAYMENTS_DB_URL")
        os.environ["PAYMENTS_DB_URL"] = ledger_url
        engine = make_engine(ledger_url)
        try:
            init_schema(engine)
            path, _name = services._dump_postgres_backup()
            try:
                with zipfile.ZipFile(path) as zf:
                    names = set(zf.namelist())
                    header = zf.read("payments/invoice.csv").decode().splitlines()[0]
                self.assertIn("payments/invoice.csv", names)
                self.assertIn("payments/address_lease.csv", names)
                self.assertNotIn("payments/ERROR.txt", names)
                self.assertIn("id", header)
                self.assertIn("users.csv", names, "the shop's tables must still be there")
            finally:
                os.remove(path)
        finally:
            engine.dispose()
            if old is None:
                os.environ.pop("PAYMENTS_DB_URL", None)
            else:
                os.environ["PAYMENTS_DB_URL"] = old

    def test_integrity_errors_are_caught_on_postgres(self):
        """Duplicate keys must raise something callers actually catch."""
        storage.upsert_user(_user(8009, "dup", "Dup"))
        with storage.db() as c:
            c.execute("INSERT INTO coupons(code,kind,value,created_at) "
                      "VALUES('DUP1','percent',10,'n')")
        from zankode.db import INTEGRITY_ERRORS
        with self.assertRaises(INTEGRITY_ERRORS):
            with storage.db() as c:
                c.execute("INSERT INTO coupons(code,kind,value,created_at) "
                          "VALUES('DUP1','percent',10,'n')")

    def test_identity_sequences_are_synced(self):
        """After an import with explicit ids the sequence must not restart at 1."""
        storage.upsert_user(_user(8010, "seq", "Seq"))
        with storage.db() as c:
            # emulate an import: write a high id explicitly
            c.execute("INSERT INTO audit(id,actor_id,action,details,created_at) "
                      "VALUES(?,?,?,?,?)", (9999, None, "seqprobe", "", "n"))
        storage.init_db()               # startup path must heal the sequence
        with storage.db() as c:
            # lastrowid does not exist on Postgres; use the app's helper.
            new_id = storage._insert_returning_id(
                c, "INSERT INTO audit(actor_id,action,details,created_at) "
                   "VALUES(?,?,?,?)", (None, "seqprobe2", "", "n"))
        self.assertGreater(int(new_id), 9999,
                           f"sequence not synced: got id {new_id} after 9999")

    def test_legacy_card_import_runs_on_postgres(self):
        """main() imports the legacy card setting; it must not need lastrowid.

        This is the path that crash-looped production: Postgres has no
        cursor.lastrowid, so add_card() raised TypeError out of main() before
        the bot could start. The insert must go through the RETURNING helper.
        """
        from zankode.payments import cards
        storage.set_setting("card_number", "6037991155442233")
        storage.set_setting("card_holder", "PG Holder")
        try:
            new_id = cards.ensure_legacy_card()
            self.assertIsInstance(new_id, int)
            self.assertIsNotNone(cards.get_card(new_id))
            self.assertEqual(cards.count_cards(), 1)
            self.assertIsNone(cards.ensure_legacy_card(),
                              "the import must stay idempotent")
        finally:
            storage.set_setting("card_number", "")
            storage.set_setting("card_holder", "")

    def test_broadcast_job_and_blocked_flag_on_postgres(self):
        storage.upsert_user(_user(8011, "bc_user", "Broadcast User"))
        ids = storage.broadcast_recipient_ids()
        self.assertIn(8011, ids)
        job_id = storage.create_broadcast_job(
            8011, "segment", "plan_1", 8011, 9, ids, status_chat_id=8011
        )
        self.assertIsInstance(job_id, int)
        storage.update_broadcast_job_progress(job_id, 1, 1, 0, 0)
        self.assertTrue(storage.request_broadcast_cancel(job_id))
        row = storage.get_broadcast_job(job_id)
        self.assertEqual(row["status"], "cancelling")
        self.assertEqual(int(row["cursor"]), 1)
        self.assertEqual(storage.flag_users_blocked([8011]), 1)
        self.assertNotIn(8011, storage.broadcast_recipient_ids())
        storage.finish_broadcast_job(job_id, "cancelled")
        self.assertEqual(storage.get_broadcast_job(job_id)["status"], "cancelled")
        self.assertIsNotNone(storage.get_broadcast_job(job_id)["finished_at"])

    def test_general_product_catalog_on_postgres(self):
        storage.upsert_user(_user(8010, "catalog", "Catalog Tester"))
        cid = storage.create_plan_category("دسته PG")
        pid = storage.create_product("محصول PG", category_id=cid, kind="license", description="توضیح")
        n = storage.now()
        with storage.db() as c:
            c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "product_id,no_expiry,allow_renew,is_active,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,1,?,?)",
                ("سالانه", 50000, "", 30, "manual", pid, 1, 0, n, n),
            )
            vid = int(c.execute(
                "SELECT id FROM plans WHERE product_id=? ORDER BY id DESC LIMIT 1", (pid,)
            ).fetchone()["id"])
        plan = storage.get_plan(vid)
        self.assertEqual(plan["display_title"], "محصول PG — سالانه")
        self.assertEqual(storage.catalog_categories()[0]["id"], cid)
        oid = storage.create_order(8010, plan)
        order = storage.get_order(oid)
        self.assertEqual(order["plan_title"], "محصول PG — سالانه")
        self.assertEqual(int(order["no_expiry_snapshot"]), 1)
        self.assertTrue(storage.order_is_manual(order))
        self.assertFalse(storage.order_allows_renew(order))

        storage.update_status(oid, storage.APPROVED, approved=True)
        staged = storage.stage_delivery_payload(oid, "متن", "FILE-PG", "document")
        self.assertEqual(staged["file_id"], "FILE-PG")
        self.assertTrue(storage.finalize_service_delivery(oid, "متن", owner_uid=8010))
        final = storage.get_order(oid)
        self.assertEqual(final["status"], storage.COMPLETED)
        self.assertIsNone(final["expires_at"])
        self.assertEqual(final["delivered_file_id"], "FILE-PG")

    def test_fractional_values_survive(self):  # noqa: D401
        storage.upsert_user(_user(8005, "frac", "Frac"))
        plan = {
            "id": 1, "title": "t", "price": 1000, "duration_days": 0.5,
            "provision_mode": "inventory", "xui_inbound_ids": "",
            "xui_traffic_gb": 0.48828125, "xui_ip_limit": 1,
        }
        plan["xui_traffic_gb"] = 0.48828125
        oid = storage.create_order(uid=8005, plan=plan)
        order = storage.get_order(oid)
        self.assertAlmostEqual(float(order["duration_days"]), 0.5,
                               msg=f"duration actually stored: {order['duration_days']!r}")
        snap = order["xui_traffic_gb_snapshot"]
        self.assertAlmostEqual(float(snap), 0.48828125,
                               msg=f"traffic snapshot actually stored: {snap!r}")


class SqlTranslationUnitTests(unittest.TestCase):
    """Pure functions, no database needed."""

    def test_placeholders_outside_quotes_only(self):
        self.assertEqual(dbmod.to_pg_sql("SELECT ?"), "SELECT %s")
        self.assertEqual(dbmod.to_pg_sql("SELECT '?'"), "SELECT '?'")
        self.assertEqual(dbmod.to_pg_sql("SELECT 'it''s ?' , ?"), "SELECT 'it''s ?' , %s")

    def test_begin_immediate(self):
        self.assertEqual(dbmod.to_pg_sql("BEGIN IMMEDIATE"), "BEGIN")

    def test_autoincrement(self):
        out = dbmod.to_pg_sql("id INTEGER PRIMARY KEY AUTOINCREMENT")
        self.assertIn("IDENTITY", out)
        self.assertNotIn("AUTOINCREMENT", out)

    def test_script_split_respects_quotes(self):
        parts = dbmod.to_pg_sql and dbmod._split_statements(
            "CREATE TABLE a(x); INSERT INTO a VALUES('x;y'); SELECT 1")
        self.assertEqual(len(parts), 3)
        self.assertIn("'x;y'", parts[1])


if __name__ == "__main__":
    unittest.main()
