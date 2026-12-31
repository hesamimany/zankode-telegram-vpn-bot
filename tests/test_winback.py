# -*- coding: utf-8 -*-
"""Staged win-back: one nudge per stage, coupon issued, skipped after a purchase."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from zankode import storage
from zankode.features import winback
from zankode.utils import db_dt, iran_now, now


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text, kwargs))


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        self.uid = 960
        self._user(self.uid)
        ts = now()
        with storage.db() as c:
            self.pid = int(c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("plan-wb", 120000, "", 30, "inventory", "", 0, 1, ts, ts),
            ).lastrowid)
        storage.set_setting("auto_delivery", "0")
        storage.set_setting("winback_enabled", "1")

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def _user(self, uid):
        storage.upsert_user(SimpleNamespace(id=uid, username=f"u{uid}", full_name=f"U{uid}"))

    def _expired_order(self, uid=None, days_ago=4):
        uid = int(uid or self.uid)
        oid = int(storage.create_order(uid, storage.get_plan(self.pid)))
        storage.update_status(oid, storage.COMPLETED, completed=True, approved=True)
        with storage.db() as c:
            c.execute(
                "UPDATE orders SET expires_at=? WHERE id=?",
                (db_dt(iran_now() - timedelta(days=days_ago)), oid),
            )
        return oid

    def _run(self, **kwargs):
        bot = _Bot()
        with patch("zankode.ui.is_admin", return_value=kwargs.get("is_admin", False)):
            count = asyncio.run(winback.process_winback(bot))
        return count, bot


class WinbackTests(_Base):
    def test_disabled_by_default_sends_nothing(self):
        storage.set_setting("winback_enabled", "0")
        self._expired_order()
        count, bot = self._run()
        self.assertEqual(count, 0)
        self.assertEqual(bot.sent, [])

    def test_stage_fires_once_with_a_personal_coupon(self):
        self._expired_order(days_ago=4)
        count, bot = self._run()
        self.assertEqual(count, 1)
        self.assertEqual(bot.sent[0][0], self.uid)
        body = bot.sent[0][1]
        self.assertIn("کد تخفیف", body)
        with storage.db() as c:
            row = c.execute(
                "SELECT code, kind, value, max_uses, owner_user_id FROM coupons "
                "WHERE owner_user_id=? ORDER BY id DESC LIMIT 1",
                (self.uid,),
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["kind"], "percent")
        self.assertEqual(int(row["value"]), 10)
        self.assertEqual(int(row["max_uses"]), 1)
        self.assertIn(str(row["code"]), body)

    def test_second_run_does_not_repeat(self):
        self._expired_order(days_ago=4)
        self._run()
        count, bot = self._run()
        self.assertEqual(count, 0)
        self.assertEqual(bot.sent, [])

    def test_young_expiry_below_first_stage_is_skipped(self):
        self._expired_order(days_ago=1)
        count, _ = self._run()
        self.assertEqual(count, 0)

    def test_purchase_after_expiry_stops_the_sequence(self):
        self._expired_order(days_ago=12)
        # A new completed order after the old expiry means the customer returned.
        self._expired_order(days_ago=1)
        count, _ = self._run()
        self.assertEqual(count, 0)

    def test_next_stage_fires_after_the_first_one(self):
        self._expired_order(days_ago=4)
        self._run()
        self.assertEqual(winback.sent_stages(self.uid), {3})
        with storage.db() as c:
            c.execute("UPDATE orders SET expires_at=? WHERE user_id=?",
                      (db_dt(iran_now() - timedelta(days=12)), self.uid))
        count, bot = self._run()
        self.assertEqual(count, 1)
        self.assertEqual(winback.sent_stages(self.uid), {3, 10})

    def test_blocked_user_is_skipped(self):
        self._expired_order(days_ago=4)
        with storage.db() as c:
            c.execute("UPDATE users SET is_blocked=1 WHERE user_id=?", (self.uid,))
        count, _ = self._run()
        self.assertEqual(count, 0)

    def test_admin_is_never_nudged(self):
        self._expired_order(days_ago=4)
        count, bot = self._run(is_admin=True)
        self.assertEqual(count, 0)
        self.assertEqual(bot.sent, [])

    def test_expired_gift_order_is_skipped_when_never_redeemed(self):
        oid = self._expired_order(days_ago=4)
        with storage.db() as c:
            c.execute("UPDATE orders SET is_gift=1 WHERE id=?", (oid,))
        count, _ = self._run()
        self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main()
