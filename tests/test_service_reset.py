# -*- coding: utf-8 -*-
"""Customer-initiated link reset: panel call, cooldown, audit, ticket gate."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import storage
from zankode.features import service_reset
from zankode.features.ticket_store import create_ticket
from zankode.utils import now


class _FakeXUI:
    configured = True
    calls: list = []

    def __init__(self, *args, **kwargs):
        pass

    def subscription_url(self, sub_id, email=""):
        return f"https://sub.example/sub/{sub_id}"

    async def update_client(self, email, **changes):
        _FakeXUI.calls.append((email, changes))
        return {"success": True}


class _FailingXUI(_FakeXUI):
    async def update_client(self, email, **changes):
        raise RuntimeError("panel down")


class _ResetBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        _FakeXUI.calls = []
        storage.upsert_user(SimpleNamespace(id=601, username="u", full_name="U"))
        ts = now()
        with storage.db() as c:
            cur = c.execute(
                "INSERT INTO plans(title,price,description,duration_days,created_at,updated_at,"
                "provision_mode,xui_inbound_ids,xui_traffic_gb,xui_ip_limit) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("Plan", 100000, "", 30, ts, ts, "xui", "1", 0, 1),
            )
            self.pid = int(cur.lastrowid)
        self.oid = int(storage.create_order(601, storage.get_plan(self.pid)))
        storage.update_status(self.oid, storage.COMPLETED, completed=True, approved=True)
        storage.upsert_xui_service(
            self.oid, 601, self.pid, "zk_601_1", "old-uuid", "sub123", [1], 0, 0, 1
        )

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    async def _reset(self, xui_cls=_FakeXUI, oid=None):
        with patch("zankode.xui.XUIClient", new=xui_cls), \
             patch("zankode.services.restamp_xui_comment", new=AsyncMock(return_value=True)):
            return await service_reset.reset_service_link(oid or self.oid, 601)


class ResetFlowTests(_ResetBase):
    def test_happy_path_updates_panel_and_row(self):
        import asyncio

        ok, message = asyncio.run(self._reset())
        self.assertTrue(ok, message)
        self.assertEqual(len(_FakeXUI.calls), 1)
        email, changes = _FakeXUI.calls[0]
        self.assertEqual(email, "zk_601_1")
        self.assertTrue(changes["uuid"])
        self.assertTrue(changes["subId"])
        self.assertNotEqual(changes["subId"], "sub123")
        row = storage.xui_service_for_order(self.oid)
        self.assertEqual(str(row["client_uuid"]), changes["uuid"])
        self.assertEqual(str(row["sub_id"]), changes["subId"])

    def test_subscription_url_in_delivered_config_is_rewritten(self):
        import asyncio

        with storage.db() as c:
            c.execute(
                "UPDATE orders SET delivered_config=? WHERE id=?",
                ("https://sub.example/sub/sub123", self.oid),
            )
        ok, message = asyncio.run(self._reset())
        self.assertTrue(ok, message)
        row = storage.xui_service_for_order(self.oid)
        order = storage.get_order(self.oid)
        self.assertEqual(
            str(order["delivered_config"]),
            f"https://sub.example/sub/{row['sub_id']}",
        )
        self.assertIn("لینک اشتراک قبلی", message)

    def test_raw_config_text_is_not_rewritten(self):
        import asyncio

        with storage.db() as c:
            c.execute(
                "UPDATE orders SET delivered_config=? WHERE id=?",
                ("vless://uuid@host:443#x", self.oid),
            )
        asyncio.run(self._reset())
        self.assertEqual(
            str(storage.get_order(self.oid)["delivered_config"]),
            "vless://uuid@host:443#x",
        )

    def test_audit_row_is_written(self):
        import asyncio

        asyncio.run(self._reset())
        with storage.db() as c:
            row = c.execute(
                "SELECT details FROM audit WHERE action=? ORDER BY id DESC LIMIT 1",
                (service_reset.RESET_ACTION,),
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertIn(f"root={self.oid}", row["details"])

    def test_second_reset_within_24h_is_refused(self):
        import asyncio

        asyncio.run(self._reset())
        ok, message = asyncio.run(self._reset())
        self.assertFalse(ok)
        self.assertIn("۲۴ ساعت", message)
        self.assertEqual(len(_FakeXUI.calls), 1)

    def test_open_ticket_blocks_reset(self):
        import asyncio

        create_ticket(601, "service")
        ok, message = asyncio.run(self._reset())
        self.assertFalse(ok)
        self.assertIn("تیکت", message)
        self.assertEqual(_FakeXUI.calls, [])

    def test_panel_failure_keeps_old_credentials(self):
        import asyncio

        ok, message = asyncio.run(self._reset(xui_cls=_FailingXUI))
        self.assertFalse(ok)
        self.assertIn("لینک قبلی", message)
        row = storage.xui_service_for_order(self.oid)
        self.assertEqual(str(row["client_uuid"]), "old-uuid")
        self.assertIsNone(service_reset.last_reset_at(self.oid))

    def test_gift_order_cannot_be_reset(self):
        import asyncio

        with storage.db() as c:
            c.execute("UPDATE orders SET is_gift=1 WHERE id=?", (self.oid,))
        ok, _ = asyncio.run(self._reset())
        self.assertFalse(ok)

    def test_can_reset_reports_time_left(self):
        from datetime import timedelta

        import zankode.features.service_reset as sr
        from zankode.utils import iran_now

        with patch.object(
            sr, "last_reset_at", return_value=iran_now() - timedelta(hours=2)
        ):
            ok, reason = sr.can_reset(self.oid)
        self.assertFalse(ok)
        self.assertIn("ساعت", reason)

    def test_can_reset_allows_after_window(self):
        from datetime import timedelta

        import zankode.features.service_reset as sr
        from zankode.utils import iran_now

        with patch.object(
            sr, "last_reset_at", return_value=iran_now() - timedelta(hours=25)
        ):
            ok, reason = sr.can_reset(self.oid)
        self.assertTrue(ok)
        self.assertEqual(reason, "")


if __name__ == "__main__":
    unittest.main()
