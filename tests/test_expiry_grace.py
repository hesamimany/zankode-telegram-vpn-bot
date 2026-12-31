# -*- coding: utf-8 -*-
"""Expiry grace window: keep the panel client alive, notify once, then expire."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from zankode import services, storage
from zankode.utils import db_dt, iran_now, now


class _FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text, kwargs))


class _FakeXUI:
    configured = True
    calls: list = []

    def __init__(self, *args, **kwargs):
        pass

    async def update_client(self, email, **changes):
        _FakeXUI.calls.append((email, changes))
        return {"success": True}


class _FailingXUI(_FakeXUI):
    async def update_client(self, email, **changes):
        raise RuntimeError("panel down")


class _GraceBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        _FakeXUI.calls = []
        from types import SimpleNamespace

        storage.upsert_user(SimpleNamespace(id=501, username="u", full_name="U"))
        ts = now()
        with storage.db() as c:
            cur = c.execute(
                "INSERT INTO plans(title,price,description,duration_days,created_at,updated_at,"
                "provision_mode,xui_inbound_ids,xui_traffic_gb,xui_ip_limit) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("Plan", 100000, "", 30, ts, ts, "xui", "1", 0, 1),
            )
            self.pid = int(cur.lastrowid)
        self.oid = int(storage.create_order(501, storage.get_plan(self.pid)))
        storage.update_status(self.oid, storage.COMPLETED, completed=True, approved=True)
        storage.upsert_xui_service(
            self.oid, 501, self.pid, "zk_501_1", "uuid-1", "sub1", [1], 0, 0, 1
        )
        # Silence the other jobs that read the same tables.
        storage.set_setting("auto_renew_enabled", "0")

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def _expire(self, hours_ago: float):
        with storage.db() as c:
            c.execute(
                "UPDATE orders SET expires_at=?, expired_notified_at=NULL, "
                "expiry_remind_stage='' WHERE id=?",
                (db_dt(iran_now() - timedelta(hours=hours_ago)), self.oid),
            )

    def _run(self, xui_cls=_FakeXUI):
        bot = _FakeBot()
        with patch("zankode.services.XUIClient", new=xui_cls):
            asyncio.run(services.process_expiry_notifications(bot))
        return bot

    def _stage(self):
        return str(storage.get_order(self.oid)["expiry_remind_stage"] or "")


class GraceDisabledTests(_GraceBase):
    def test_zero_grace_keeps_the_hard_cutoff(self):
        storage.set_setting("expiry_grace_hours", "0")
        self._expire(1)
        bot = self._run()
        self.assertEqual(len(bot.sent), 1)
        self.assertIn("به پایان رسید", bot.sent[0][1])
        self.assertEqual(_FakeXUI.calls, [])


class GraceEnabledTests(_GraceBase):
    def test_within_grace_extends_panel_and_notifies_once(self):
        storage.set_setting("expiry_grace_hours", "6")
        self._expire(2)
        bot = self._run()
        self.assertEqual(len(bot.sent), 1)
        self.assertIn("مهلت تمدید", bot.sent[0][1])
        self.assertIn("grace", self._stage())
        self.assertEqual(len(_FakeXUI.calls), 1)
        email, changes = _FakeXUI.calls[0]
        self.assertEqual(email, "zk_501_1")
        self.assertTrue(changes["enable"])
        self.assertGreater(int(changes["expiryTime"]), int(iran_now().timestamp() * 1000))

    def test_second_pass_inside_grace_is_silent(self):
        storage.set_setting("expiry_grace_hours", "6")
        self._expire(2)
        self._run()
        bot = self._run()
        self.assertEqual(bot.sent, [])
        self.assertEqual(len(_FakeXUI.calls), 1)

    def test_after_grace_the_expiry_notice_fires(self):
        storage.set_setting("expiry_grace_hours", "6")
        self._expire(7)
        bot = self._run()
        self.assertEqual(len(bot.sent), 1)
        self.assertIn("به پایان رسید", bot.sent[0][1])
        self.assertEqual(_FakeXUI.calls, [])

    def test_panel_failure_still_notifies_and_records_stage(self):
        storage.set_setting("expiry_grace_hours", "6")
        self._expire(2)
        bot = self._run(xui_cls=_FailingXUI)
        self.assertEqual(len(bot.sent), 1)
        self.assertIn("مهلت تمدید", bot.sent[0][1])
        self.assertIn("grace", self._stage())


if __name__ == "__main__":
    unittest.main()
