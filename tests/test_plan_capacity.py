# -*- coding: utf-8 -*-
"""Per-plan sales capacity for auto (3X-UI) plans.

A plan may define a stock limit; once that many slots are sold the plan must
stop being purchasable, without touching renewals of existing services.
"""

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from zankode import storage


class PlanCapacityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = storage.DB_PATH
        storage.DB_PATH = Path(self.tmp.name) / "capacity.db"
        storage.init_db()
        with storage.db() as c:
            c.execute("DELETE FROM plans")
            n = storage.now()
            c.executemany(
                "INSERT INTO users(user_id,username,full_name,is_blocked,created_at,last_seen) "
                "VALUES(?,?,?,?,?,?)",
                [(300, "a", "A", 0, n, n), (301, "b", "B", 0, n, n), (302, "c", "C", 0, n, n)],
            )
        self.pid = self._plan("Capped", stock_limit=2)
        self.free_pid = self._plan("Uncapped", stock_limit=0)

    def tearDown(self):
        storage.DB_PATH = self.old_db
        self.tmp.cleanup()

    def _plan(self, title, *, stock_limit):
        with storage.db() as c:
            n = storage.now()
            return c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,stock_limit,is_active,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (title, 100000, "", 30, "xui", "1", 50, 2, stock_limit, 1, n, n),
            ).lastrowid

    def test_uncapped_plan_reports_no_limit(self):
        state = storage.plan_capacity_state(storage.get_plan(self.free_pid))
        self.assertEqual(state["limit"], 0)
        self.assertIsNone(state["left"])
        self.assertFalse(state["sold_out"])
        self.assertIsNone(storage.plan_capacity_left(storage.get_plan(self.free_pid)))

    def test_each_new_order_consumes_one_slot(self):
        storage.create_order(300, storage.get_plan(self.pid))
        state = storage.plan_capacity_state(storage.get_plan(self.pid))
        self.assertEqual(state["sold"], 1)
        self.assertEqual(state["left"], 1)
        self.assertFalse(state["sold_out"])

        storage.create_order(301, storage.get_plan(self.pid))
        state = storage.plan_capacity_state(storage.get_plan(self.pid))
        self.assertEqual(state["sold"], 2)
        self.assertEqual(state["left"], 0)
        self.assertTrue(state["sold_out"])

    def test_cancelled_and_rejected_orders_release_the_slot(self):
        oid = storage.create_order(300, storage.get_plan(self.pid))
        storage.update_status(oid, storage.CANCELLED)
        self.assertEqual(storage.plan_capacity_state(storage.get_plan(self.pid))["sold"], 0)

        oid2 = storage.create_order(301, storage.get_plan(self.pid))
        storage.update_status(oid2, storage.REJECTED, reason="no receipt")
        self.assertEqual(storage.plan_capacity_state(storage.get_plan(self.pid))["sold"], 0)

    def test_renewals_do_not_consume_capacity(self):
        root = storage.create_order(300, storage.get_plan(self.pid))
        storage.update_status(root, storage.COMPLETED, completed=True)
        storage.create_order(301, storage.get_plan(self.pid), renew_parent_order_id=root)

        state = storage.plan_capacity_state(storage.get_plan(self.pid))
        self.assertEqual(state["sold"], 1)
        self.assertEqual(state["left"], 1)

    def test_capacity_is_per_plan(self):
        storage.create_order(300, storage.get_plan(self.pid))
        storage.create_order(301, storage.get_plan(self.pid))
        storage.create_order(302, storage.get_plan(self.free_pid))
        self.assertTrue(storage.plan_capacity_state(storage.get_plan(self.pid))["sold_out"])
        self.assertFalse(storage.plan_capacity_state(storage.get_plan(self.free_pid))["sold_out"])

    def test_expired_service_releases_its_slot(self):
        oid = storage.create_order(300, storage.get_plan(self.pid))
        storage.update_status(oid, storage.COMPLETED, completed=True)
        with storage.db() as c:
            c.execute(
                "UPDATE orders SET expires_at=? WHERE id=?",
                (storage.db_dt(storage.iran_now() - timedelta(days=1)), oid),
            )
        state = storage.plan_capacity_state(storage.get_plan(self.pid))
        self.assertEqual(state["sold"], 0)
        self.assertFalse(state["sold_out"])

    def test_live_service_keeps_its_slot(self):
        oid = storage.create_order(300, storage.get_plan(self.pid))
        storage.update_status(oid, storage.COMPLETED, completed=True)
        with storage.db() as c:
            c.execute(
                "UPDATE orders SET expires_at=? WHERE id=?",
                (storage.db_dt(storage.iran_now() + timedelta(days=10)), oid),
            )
        state = storage.plan_capacity_state(storage.get_plan(self.pid))
        self.assertEqual(state["sold"], 1)
        self.assertEqual(state["left"], 1)

    def test_undelivered_completed_order_without_expiry_still_holds_a_slot(self):
        oid = storage.create_order(300, storage.get_plan(self.pid))
        storage.update_status(oid, storage.COMPLETED, completed=True)
        self.assertEqual(storage.plan_capacity_state(storage.get_plan(self.pid))["sold"], 1)

    def test_existing_database_gains_the_column(self):
        with storage.db() as c:
            cols = {r["name"] for r in c.execute("PRAGMA table_info(plans)").fetchall()}
        self.assertIn("stock_limit", cols)


if __name__ == "__main__":
    unittest.main()
