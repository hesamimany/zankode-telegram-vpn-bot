# -*- coding: utf-8 -*-
"""Trial follow-up: one coupon message after the free test ends."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from zankode import storage
from zankode.features import trial_followup as tf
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
        self.uid = 970
        storage.upsert_user(SimpleNamespace(id=self.uid, username="tu", full_name="TU"))
        ts = now()
        with storage.db() as c:
            self.pid = int(c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("plan-ts", 100000, "", 30, "inventory", "", 0, 1, ts, ts),
            ).lastrowid)
        storage.set_setting("auto_delivery", "0")

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def _claim(self, days_ago=5, mode="inventory", uid=None):
        uid = int(uid or self.uid)
        with storage.db() as c:
            c.execute(
                "INSERT INTO test_claims(user_id,inventory_id,config_text,claimed_at,"
                "client_email,sub_id,mode) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET claimed_at=excluded.claimed_at, mode=excluded.mode",
                (uid, None, "cfg", db_dt(iran_now() - timedelta(days=days_ago)),
                 "test-1" if mode == "xui" else None, "sub" if mode == "xui" else None, mode),
            )

    def _bought(self, uid=None):
        uid = int(uid or self.uid)
        oid = int(storage.create_order(uid, storage.get_plan(self.pid)))
        storage.update_status(oid, storage.COMPLETED, completed=True, approved=True)
        return oid

    def _run(self, is_admin=False):
        bot = _Bot()
        with patch("zankode.ui.is_admin", return_value=is_admin):
            count = asyncio.run(tf.process_trial_followup(bot))
        return count, bot


class TrialFollowupTests(_Base):
    def test_percent_zero_disables_the_pass(self):
        storage.set_setting("trial_followup_percent", "0")
        self._claim(days_ago=5)
        count, bot = self._run()
        self.assertEqual(count, 0)
        self.assertEqual(bot.sent, [])

    def test_eligible_claim_gets_one_message_with_a_coupon(self):
        self._claim(days_ago=5)
        count, bot = self._run()
        self.assertEqual(count, 1)
        self.assertEqual(bot.sent[0][0], self.uid)
        body = bot.sent[0][1]
        self.assertIn("کد تخفیف", body)
        with storage.db() as c:
            row = c.execute(
                "SELECT code, kind, value, max_uses FROM coupons "
                "WHERE owner_user_id=? ORDER BY id DESC LIMIT 1",
                (self.uid,),
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["kind"], "percent")
        self.assertTrue(str(row["code"]).startswith("TS"), row["code"])
        self.assertIn(str(row["code"]), body)

    def test_running_trial_is_not_nudged(self):
        self._claim(days_ago=1)
        count, _ = self._run()
        self.assertEqual(count, 0)

    def test_second_pass_is_silent(self):
        self._claim(days_ago=5)
        self._run()
        count, bot = self._run()
        self.assertEqual(count, 0)
        self.assertEqual(bot.sent, [])

    def test_purchase_skips_the_follow_up(self):
        self._claim(days_ago=5)
        self._bought()
        count, _ = self._run()
        self.assertEqual(count, 0)

    def test_xui_trial_window_includes_the_trial_duration(self):
        storage.set_setting("test_mode", "xui")
        storage.set_setting("test_xui_days", "2")
        self._claim(days_ago=3, mode="xui")      # 3 < 2 + 2 -> not yet
        count, _ = self._run()
        self.assertEqual(count, 0)
        self._claim(days_ago=5, mode="xui")      # 5 >= 4 -> eligible
        count, _ = self._run()
        self.assertEqual(count, 1)

    def test_admin_is_skipped(self):
        self._claim(days_ago=5)
        count, bot = self._run(is_admin=True)
        self.assertEqual(count, 0)
        self.assertEqual(bot.sent, [])


if __name__ == "__main__":
    unittest.main()
