# -*- coding: utf-8 -*-
"""Daily panel/DB reconcile: detects missing clients, one summary per day."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from zankode import storage
from zankode.features import reconcile
from zankode.utils import now


class _FakeXUI:
    configured = True

    def __init__(self, missing=()):
        self.missing = set(missing)
        self.checked = []

    async def get_client_optional(self, email):
        self.checked.append(email)
        if email in self.missing:
            return None
        return {"client": {"email": email}}


class _BrokenXUI(_FakeXUI):
    async def get_client_optional(self, email):
        raise RuntimeError("panel down")


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text))


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        self.uid = 998
        storage.upsert_user(SimpleNamespace(id=self.uid, username="ru", full_name="RU"))
        ts = now()
        with storage.db() as c:
            self.pid = int(c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("plan-rc", 100000, "", 30, "xui", "1", 0, 1, ts, ts),
            ).lastrowid)

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def _service(self, email, title="plan-rc"):
        oid = int(storage.create_order(self.uid, storage.get_plan(self.pid)))
        storage.update_status(oid, storage.COMPLETED, completed=True, approved=True)
        storage.upsert_xui_service(oid, self.uid, self.pid, email, "u", "s", [1], 0, 0, 1)
        return oid


class ReconcileTests(_Base):
    def test_detects_the_missing_client(self):
        oid = self._service("zk_998_1")
        self._service("zk_998_2")
        report = asyncio.run(reconcile.reconcile_once(_FakeXUI(missing={"zk_998_1"})))
        self.assertTrue(report["ok"])
        self.assertEqual(report["checked"], 2)
        self.assertEqual(len(report["missing"]), 1)
        self.assertEqual(report["missing"][0][0], oid)

    def test_clean_run_reports_nothing_missing(self):
        self._service("zk_998_1")
        report = asyncio.run(reconcile.reconcile_once(_FakeXUI()))
        self.assertEqual(report["missing"], [])

    def test_panel_error_aborts_the_pass(self):
        self._service("zk_998_1")
        report = asyncio.run(reconcile.reconcile_once(_BrokenXUI()))
        self.assertFalse(report["ok"])
        self.assertIn("panel down", report["error"])

    def test_report_text_names_the_orders(self):
        oid = self._service("zk_998_1")
        report = {"ok": True, "checked": 1, "missing": [(oid, "zk_998_1", "plan-rc")]}
        text = reconcile.report_text(report)
        self.assertIn(f"#{oid}", text)
        self.assertIn("روی پنل پیدا نشد", text)

    def test_daily_pass_sends_one_summary_and_marks_the_day(self):
        self._service("zk_998_1")
        bot = _Bot()
        with patch("zankode.config.ADMIN_USER_ID", 900):
            first = asyncio.run(reconcile.process_reconcile(bot, xui=_FakeXUI(missing={"zk_998_1"})))
            second = asyncio.run(reconcile.process_reconcile(bot, xui=_FakeXUI(missing={"zk_998_1"})))
        self.assertEqual(first, 1)
        self.assertEqual(second, 0)
        self.assertEqual(len(bot.sent), 1)
        self.assertEqual(bot.sent[0][0], 900)

    def test_silent_when_everything_matches(self):
        self._service("zk_998_1")
        bot = _Bot()
        with patch("zankode.config.ADMIN_USER_ID", 900):
            missing = asyncio.run(reconcile.process_reconcile(bot, xui=_FakeXUI()))
        self.assertEqual(missing, 0)
        self.assertEqual(bot.sent, [])

    def test_unconfigured_panel_is_skipped(self):
        class _Off(_FakeXUI):
            configured = False

        report = asyncio.run(reconcile.reconcile_once(_Off()))
        self.assertFalse(report["ok"])
        self.assertEqual(report["error"], "xui-not-configured")


if __name__ == "__main__":
    unittest.main()
