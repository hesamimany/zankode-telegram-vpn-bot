# -*- coding: utf-8 -*-
"""Admin dashboard: sparklines, reports ranges, live refresh toggle/loop."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import roles, services, storage, ui
from zankode.handlers import admin as admin_handlers

OWNER_ID = 9001


class _FakeQuery:
    def __init__(self, uid, data, message=None):
        self.data = data
        self.from_user = SimpleNamespace(id=uid)
        self.message = message or SimpleNamespace(
            chat=SimpleNamespace(id=uid), message_id=100
        )
        self.answers = []

    async def answer(self, text="", show_alert=False):
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text="", **kwargs):
        return None

    async def edit_message_reply_markup(self, reply_markup=None):
        return None


class SparklineTest(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(ui.sparkline([]), "")

    def test_all_zero_is_flat_but_visible(self):
        self.assertEqual(ui.sparkline([0, 0, 0]), "▁▁▁")

    def test_peak_maps_to_top_block(self):
        line = ui.sparkline([0, 5, 10])
        self.assertEqual(len(line), 3)
        self.assertEqual(line[0], "▁")
        self.assertEqual(line[-1], "█")


class DashboardDataTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old_db = storage.DB_PATH
        self._old_admin = storage.ADMIN_USER_ID
        storage.DB_PATH = Path(self.tmp.name) / "dash.db"
        storage.ADMIN_USER_ID = OWNER_ID
        storage.init_db()
        storage.invalidate_role_cache()

    def tearDown(self):
        storage.DB_PATH = self._old_db
        storage.ADMIN_USER_ID = self._old_admin
        storage.invalidate_role_cache()
        self.tmp.cleanup()

    def test_daily_revenue_length_and_bucket(self):
        ser = storage.daily_revenue(7)
        self.assertEqual(len(ser), 7)
        self.assertTrue(all(isinstance(v, int) for v in ser))

    def test_dashboard_text_contains_sparkline(self):
        text = ui.admin_stats_text()
        self.assertIn("داشبورد", text)
        self.assertTrue(any(ch in text for ch in "▁▂▃▄▅▆▇█"), text)

    def test_dashboard_kb_has_live_toggle(self):
        kb = ui.admin_stats_kb(OWNER_ID)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("a:statslive", cbs)
        self.assertIn("a:stats", cbs)
        # A support role (granted) keeps the dashboard toggle too.
        storage.grant_admin(9003, storage.ROLE_SUPPORT, actor=OWNER_ID)
        kb2 = ui.admin_stats_kb(9003)
        cbs2 = [b.callback_data for row in kb2.inline_keyboard for b in row]
        self.assertIn("a:statslive", cbs2)

    def test_rolling_report_text(self):
        report = storage.rolling_report_text(7)
        self.assertIn("روز اخیر", report)
        self.assertIn("فروش", report)


class LiveDashboardToggleTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old_db = storage.DB_PATH
        self._old_admin = storage.ADMIN_USER_ID
        storage.DB_PATH = Path(self.tmp.name) / "live.db"
        storage.ADMIN_USER_ID = OWNER_ID
        storage.init_db()
        storage.invalidate_role_cache()
        self.app = SimpleNamespace(bot_data={})

    async def asyncTearDown(self):
        storage.DB_PATH = self._old_db
        storage.ADMIN_USER_ID = self._old_admin
        storage.invalidate_role_cache()
        self.tmp.cleanup()

    def _context(self):
        return SimpleNamespace(bot=SimpleNamespace(), application=self.app)

    async def test_toggle_on_registers_device_message(self):
        q = _FakeQuery(OWNER_ID, "a:statslive")
        with patch.object(admin_handlers, "edit", AsyncMock()):
            await admin_handlers.admin_callback(q, self._context(), q.data)
        store = self.app.bot_data.get("live_dashboards")
        self.assertIn(OWNER_ID, store)
        self.assertEqual(store[OWNER_ID]["message_id"], 100)

    async def test_toggle_off_unregisters(self):
        q = _FakeQuery(OWNER_ID, "a:statslive")
        with patch.object(admin_handlers, "edit", AsyncMock()):
            await admin_handlers.admin_callback(q, self._context(), q.data)
            await admin_handlers.admin_callback(q, self._context(), q.data)
        self.assertNotIn(OWNER_ID, self.app.bot_data.get("live_dashboards", {}))

    async def test_navigating_away_stops_live_refresh(self):
        q = _FakeQuery(OWNER_ID, "a:statslive")
        with patch.object(admin_handlers, "edit", AsyncMock()):
            await admin_handlers.admin_callback(q, self._context(), q.data)
        self.assertIn(OWNER_ID, self.app.bot_data["live_dashboards"])
        # Any other admin callback drops the live entry.
        with patch.object(admin_handlers, "edit", AsyncMock()):
            await admin_handlers.admin_callback(
                _FakeQuery(OWNER_ID, "a:panel"), self._context(), "a:panel"
            )
        self.assertNotIn(OWNER_ID, self.app.bot_data["live_dashboards"])

    async def test_loop_edits_registered_dashboard(self):
        edits = []

        async def fake_edit(**kwargs):
            edits.append(kwargs)

        app = SimpleNamespace(
            bot_data={
                "live_dashboards": {
                    OWNER_ID: {"chat_id": OWNER_ID, "message_id": 100}
                }
            },
            bot=SimpleNamespace(edit_message_text=fake_edit),
        )
        # Run one iteration of the loop then stop.
        with patch.object(services.asyncio, "sleep", AsyncMock(side_effect=Exception("stop"))):
            with self.assertRaises(Exception):
                await services.dashboard_watch_loop(app)
        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0]["chat_id"], OWNER_ID)
        self.assertEqual(edits[0]["message_id"], 100)
        self.assertIn("statslive", str(edits[0]["reply_markup"].inline_keyboard))


if __name__ == "__main__":
    unittest.main()
