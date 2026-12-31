# -*- coding: utf-8 -*-
"""Support hub + ticket categories/status labels follow the customer's language."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import storage, ui
from zankode.features.ticket_store import create_ticket


class _Query:
    def __init__(self, uid, data):
        self.from_user = SimpleNamespace(
            id=uid, first_name="T", full_name="T U", last_name="", username="t"
        )
        self.data = data
        self.message = SimpleNamespace(chat=SimpleNamespace(id=uid))

    async def edit_message_text(self, *a, **kw):
        return None

    async def answer(self, *a, **kw):
        return None


class SupportScreenLanguageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        storage.set_setting("ui_language", "fa")
        self.uid = 997
        storage.upsert_user(SimpleNamespace(id=self.uid, username="t", full_name="T U"))

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def _press(self, data):
        from zankode.handlers import user as user_handlers

        q = _Query(self.uid, data)
        context = SimpleNamespace(bot=AsyncMock(), application=SimpleNamespace(bot_data={}))
        edit_mock = AsyncMock()
        with patch.object(user_handlers, "edit", edit_mock), \
             patch.object(user_handlers, "answer", AsyncMock()):
            asyncio.run(user_handlers.user_callback(q, context, data))
        return edit_mock

    def test_persian_category_picker(self):
        edit_mock = self._press("u:support")
        self.assertIn("موضوع تیکت", edit_mock.await_args.args[1])
        kb = edit_mock.await_args.args[2]
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("سفارش و خرید" in lbl for lbl in labels), labels)

    def test_english_category_picker(self):
        storage.set_user_language(self.uid, "en")
        edit_mock = self._press("u:support")
        self.assertIn("Pick a topic", edit_mock.await_args.args[1])
        kb = edit_mock.await_args.args[2]
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("Orders & purchases" in lbl for lbl in labels), labels)
        self.assertTrue(any("Main menu" in lbl for lbl in labels), labels)

    def test_open_ticket_hub_english(self):
        create_ticket(self.uid, "billing")
        storage.set_user_language(self.uid, "en")
        edit_mock = self._press("u:support")
        text = edit_mock.await_args.args[1]
        self.assertIn("Your open ticket", text)
        self.assertIn("Billing & payments", text)
        self.assertIn("Status: open", text)
        kb = edit_mock.await_args.args[2]
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("Continue chat" in lbl for lbl in labels), labels)

    def test_ticket_text_helpers_default_to_persian(self):
        t = {"category": "config", "status": "open"}
        self.assertEqual(ui.ticket_category_text(t), "کانفیگ و اتصال")
        self.assertEqual(ui.ticket_status_text(t), "باز")
        storage.set_user_language(self.uid, "en")
        self.assertEqual(ui.ticket_category_text(t, self.uid), "Config & connection")
        self.assertEqual(ui.ticket_status_text(t, self.uid), "open")


class TicketThreadLanguageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        storage.set_setting("ui_language", "fa")
        self.uid = 998
        storage.upsert_user(SimpleNamespace(id=self.uid, username="t", full_name="T U"))

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def test_customer_transcript_and_keyboard_localized(self):
        from zankode.features.ticket_store import add_ticket_message, get_ticket, ticket_messages

        tid = create_ticket(self.uid, "technical")
        add_ticket_message(tid, sender_id=self.uid, direction="in", body="hello support")
        storage.set_user_language(self.uid, "en")
        t = get_ticket(tid)
        text = ui.ticket_transcript_text(t, ticket_messages(tid, 8), uid=self.uid)
        self.assertIn("Ticket #", text)
        self.assertIn("Technical issue", text)
        self.assertIn("You", text)
        self.assertIn("Send your next message", text)
        kb = ui.ticket_thread_kb(t, self.uid)
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("Write a message" in lbl for lbl in labels), labels)
        # Persian default unchanged when no uid is given
        fa_text = ui.ticket_transcript_text(t, ticket_messages(tid, 8))
        self.assertIn("تیکت #", fa_text)
        self.assertIn("موضوع", fa_text)
        # admin view stays Persian even with a uid
        admin_text = ui.ticket_transcript_text(t, ticket_messages(tid, 8), for_admin=True, uid=self.uid)
        self.assertIn("تیکت #", admin_text)


if __name__ == "__main__":
    unittest.main()
