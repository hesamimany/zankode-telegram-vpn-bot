# -*- coding: utf-8 -*-
"""Bulk inbound re-application per plan, and user-facing 3X-UI leakage."""

import base64
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from zankode import services, storage, ui
from zankode.xui import XUIClient, XUISettings


class _RecordingXUI:
    configured = True
    calls: list = []
    fail_for: set = set()

    def __init__(self, *args, **kwargs):
        pass

    async def reconcile_inbounds(self, email, desired_inbound_ids):
        ids = [int(x) for x in desired_inbound_ids]
        type(self).calls.append((email, tuple(ids)))
        if email in type(self).fail_for:
            raise RuntimeError("panel rejected the attach")
        return ids


class PlanBulkInboundTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = storage.DB_PATH
        self.old_svc_db = services.DB_PATH
        db_path = Path(self.tmp.name) / "bulk.db"
        storage.DB_PATH = db_path
        services.DB_PATH = db_path
        storage.init_db()
        self.old_client_cls = services.XUIClient
        services.XUIClient = _RecordingXUI
        _RecordingXUI.calls = []
        _RecordingXUI.fail_for = set()

        with storage.db() as c:
            c.execute("DELETE FROM plans")
            n = storage.now()
            c.executemany(
                "INSERT INTO users(user_id,username,full_name,is_blocked,created_at,last_seen) "
                "VALUES(?,?,?,?,?,?)",
                [(100, "a", "A", 0, n, n), (101, "b", "B", 0, n, n)],
            )
            self.pid_a = c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,is_active,created_at,updated_at) "
                "VALUES('Plan A',100000,'a',30,'xui','1,2',50,2,1,?,?)",
                (n, n),
            ).lastrowid
            self.pid_b = c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,is_active,created_at,updated_at) "
                "VALUES('Plan B',200000,'b',30,'xui','9',50,2,1,?,?)",
                (n, n),
            ).lastrowid
        self.plan_a = storage.get_plan(self.pid_a)
        self.plan_b = storage.get_plan(self.pid_b)

        self.order_a1 = storage.create_order(100, self.plan_a)
        self.order_a2 = storage.create_order(101, self.plan_a)
        self.order_a_deleted = storage.create_order(100, self.plan_a)
        self.order_b = storage.create_order(100, self.plan_b)
        storage.upsert_xui_service(
            self.order_a1, 100, self.pid_a, "zk_100_1", "uuid-1", "sub-1", [1, 2],
            0, 0, 2, remote_status="active",
        )
        storage.upsert_xui_service(
            self.order_a2, 101, self.pid_a, "zk_101_2", "uuid-2", "sub-2", [1, 2],
            0, 0, 2, remote_status="disabled",
        )
        storage.upsert_xui_service(
            self.order_a_deleted, 100, self.pid_a, "zk_100_3", "uuid-3", "sub-3", [1, 2],
            0, 0, 2, remote_status="deleted",
        )
        storage.upsert_xui_service(
            self.order_b, 100, self.pid_b, "zk_100_4", "uuid-4", "sub-4", [9],
            0, 0, 2, remote_status="active",
        )

    async def asyncTearDown(self):
        services.XUIClient = self.old_client_cls
        storage.DB_PATH = self.old_db
        services.DB_PATH = self.old_svc_db
        self.tmp.cleanup()

    async def test_bulk_apply_reconciles_every_live_client_of_the_plan(self):
        result = await services.bulk_apply_plan_inbounds(self.pid_a, [3, 4])

        self.assertEqual(result["total"], 2)
        self.assertEqual(result["ok"], 2)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(
            sorted(_RecordingXUI.calls),
            [("zk_100_1", (3, 4)), ("zk_101_2", (3, 4))],
        )
        # Local mapping follows the remote change for live clients only.
        self.assertEqual(storage.xui_service_for_order(self.order_a1)["inbound_ids"], "3,4")
        self.assertEqual(storage.xui_service_for_order(self.order_a2)["inbound_ids"], "3,4")
        self.assertEqual(storage.xui_service_for_order(self.order_a_deleted)["inbound_ids"], "1,2")
        self.assertEqual(storage.xui_service_for_order(self.order_b)["inbound_ids"], "9")
        # Plan default follows so future purchases inherit the new set.
        self.assertEqual(storage.get_plan(self.pid_a)["xui_inbound_ids"], "3,4")
        self.assertEqual(storage.get_plan(self.pid_b)["xui_inbound_ids"], "9")

    async def test_failed_client_is_reported_and_does_not_block_the_rest(self):
        _RecordingXUI.fail_for = {"zk_100_1"}

        result = await services.bulk_apply_plan_inbounds(self.pid_a, [7])

        self.assertEqual(result["ok"], 1)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["inbound_ids"], [7])
        self.assertTrue(result["errors"])
        failed_svc = storage.xui_service_for_order(self.order_a1)
        self.assertEqual(failed_svc["inbound_ids"], "1,2")
        self.assertIn("panel rejected", failed_svc["last_error"])
        self.assertEqual(storage.xui_service_for_order(self.order_a2)["inbound_ids"], "7")

    async def test_bulk_apply_rejects_non_xui_plan_and_empty_ids(self):
        with storage.db() as c:
            c.execute("UPDATE plans SET provision_mode='inventory' WHERE id=?", (self.pid_b,))
        with self.assertRaises(Exception):
            await services.bulk_apply_plan_inbounds(self.pid_b, [5])
        with self.assertRaises(Exception):
            await services.bulk_apply_plan_inbounds(self.pid_a, [])
        self.assertEqual(_RecordingXUI.calls, [])


if __name__ == "__main__":
    unittest.main()
