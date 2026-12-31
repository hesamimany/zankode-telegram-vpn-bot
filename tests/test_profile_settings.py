# -*- coding: utf-8 -*-
"""Profile & settings screen: own data, reminder switch, personal data export."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import services, storage, ui
from zankode.features import profile, winback
from zankode.utils import db_dt, iran_now, now


class _Bot:
    def __init__(self):
        self.sent = []
        self.docs = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text))

    async def send_document(self, **kwargs):
        self.docs.append(kwargs)


class _Query:
    def __init__(self, uid, data):
        self.from_user = SimpleNamespace(
            id=uid, first_name="P", full_name="P U", last_name="", username="p"
        )
        self.data = data
        self.message = SimpleNamespace(chat=SimpleNamespace(id=uid))

    async def edit_message_text(self, *a, **kw):
        return None

    async def answer(self, *a, **kw):
        return None


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        self.uid = 993
        storage.upsert_user(SimpleNamespace(id=self.uid, username="p", full_name="P User"))
        ts = now()
        with storage.db() as c:
            self.pid = int(c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("plan-p", 50000, "", 30, "inventory", "", 0, 1, ts, ts),
            ).lastrowid)
        storage.set_setting("auto_delivery", "0")

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def _completed_order(self, days_from_now: float = 30):
        oid = int(storage.create_order(self.uid, storage.get_plan(self.pid)))
        storage.update_status(oid, storage.COMPLETED, completed=True, approved=True)
        with storage.db() as c:
            c.execute(
                "UPDATE orders SET expires_at=? WHERE id=?",
                (db_dt(iran_now() + timedelta(days=days_from_now)), oid),
            )
        return oid

    def _press(self, data):
        from zankode.handlers import user as user_handlers

        bot = _Bot()
        q = _Query(self.uid, data)
        context = SimpleNamespace(bot=bot, application=SimpleNamespace(bot_data={}))
        edit_mock = AsyncMock()
        answer_mock = AsyncMock()
        with patch.object(user_handlers, "edit", edit_mock), \
             patch.object(user_handlers, "answer", answer_mock):
            asyncio.run(user_handlers.user_callback(q, context, data))
        return edit_mock, answer_mock, bot


class ProfileTextTests(_Base):
    def test_persian_profile_screen(self):
        text = profile.profile_text(self.uid)
        self.assertIn("پروفایل و تنظیمات", text)
        self.assertIn("موجودی کیف پول", text)
        self.assertIn("یادآوری‌ها", text)

    def test_english_profile_screen(self):
        storage.set_user_language(self.uid, "en")
        text = profile.profile_text(self.uid)
        self.assertIn("Profile & settings", text)
        self.assertIn("Wallet balance", text)

    def test_keyboard_has_expected_actions(self):
        kb = profile.profile_kb(self.uid)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("u:settings:reminders", cbs)
        self.assertIn("u:settings:export", cbs)
        self.assertIn("u:lang", cbs)


class ReminderSwitchTests(_Base):
    def test_default_is_on(self):
        self.assertTrue(storage.user_wants_reminders(self.uid))

    def test_toggle_persists_and_audits(self):
        _, answer_mock, _ = self._press("u:settings:reminders")
        self.assertFalse(storage.user_wants_reminders(self.uid))
        with storage.db() as c:
            row = c.execute(
                "SELECT details FROM audit WHERE action='user_reminders' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        self.assertEqual(row["details"], "off")
        self.assertTrue(answer_mock.await_args)
        _, _, _ = self._press("u:settings:reminders")
        self.assertTrue(storage.user_wants_reminders(self.uid))

    def test_expiry_reminder_is_skipped_when_switched_off(self):
        self._completed_order(days_from_now=3)
        storage.set_user_reminders(self.uid, False)
        bot = _Bot()
        asyncio.run(services.process_expiry_notifications(bot))
        self.assertEqual(bot.sent, [])
        storage.set_user_reminders(self.uid, True)
        asyncio.run(services.process_expiry_notifications(bot))
        self.assertEqual(len(bot.sent), 1)

    def test_winback_is_skipped_when_switched_off(self):
        storage.set_setting("winback_enabled", "1")
        oid = self._completed_order()
        with storage.db() as c:
            c.execute(
                "UPDATE orders SET expires_at=? WHERE id=?",
                (db_dt(iran_now() - timedelta(days=4)), oid),
            )
        storage.set_user_reminders(self.uid, False)
        bot = _Bot()
        with patch("zankode.ui.is_admin", return_value=False):
            self.assertEqual(asyncio.run(winback.process_winback(bot)), 0)


class ExportTests(_Base):
    def test_export_has_customer_data_and_no_panel_fields(self):
        self._completed_order()
        storage.change_wallet(self.uid, 70000, "admin_adjust", note="test")
        blob, filename = profile.export_user_data(self.uid)
        data = json.loads(blob.decode("utf-8"))
        self.assertEqual(filename, f"zankode-account-{self.uid}.json")
        self.assertEqual(data["profile"]["user_id"], self.uid)
        self.assertGreaterEqual(len(data["orders"]), 1)
        self.assertGreaterEqual(len(data["wallet"]["transactions"]), 1)
        raw = blob.decode("utf-8")
        for forbidden in ("client_email", "client_uuid", "sub_id", "zk_"):
            self.assertNotIn(forbidden, raw)

    def test_export_screen_sends_a_document(self):
        edit_mock, _, bot = self._press("u:settings:export")
        self.assertEqual(len(bot.docs), 1)
        self.assertEqual(bot.docs[0]["chat_id"], self.uid)
        self.assertTrue(bot.docs[0]["filename"].endswith(".json"))
        self.assertIsInstance(bot.docs[0]["document"], bytes)

    def test_settings_screen_has_profile_button(self):
        kb = ui.account_kb(self.uid)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("u:settings", cbs)

    def test_main_menu_has_settings_entry(self):
        for admin_flag in (False, True):
            with patch("zankode.ui.is_admin", return_value=admin_flag):
                kb = ui.main_kb(self.uid)
            cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
            self.assertIn("u:settings", cbs, f"admin={admin_flag}")


if __name__ == "__main__":
    unittest.main()
