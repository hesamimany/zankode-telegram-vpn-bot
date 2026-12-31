# -*- coding: utf-8 -*-
"""Wallet screen + transaction labels follow the customer's language."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import storage, ui


class _Query:
    def __init__(self, uid, data):
        self.from_user = SimpleNamespace(
            id=uid, first_name="W", full_name="W U", last_name="", username="w"
        )
        self.data = data
        self.message = SimpleNamespace(chat=SimpleNamespace(id=uid))

    async def edit_message_text(self, *a, **kw):
        return None

    async def answer(self, *a, **kw):
        return None


class WalletScreenLanguageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        storage.set_setting("ui_language", "fa")
        self.uid = 994
        storage.upsert_user(SimpleNamespace(id=self.uid, username="w", full_name="W User"))
        storage.change_wallet(self.uid, 50000, "admin_adjust", note="t")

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

    def test_persian_wallet_text_unchanged(self):
        edit_mock = self._press("u:wallet")
        text = edit_mock.await_args.args[1]
        self.assertIn("موجودی فعلی", text)
        self.assertIn("آخرین تراکنش‌ها", text)
        self.assertIn("شارژ حساب", edit_mock.await_args.args[2].inline_keyboard[0][0].text)

    def test_english_wallet_text_and_buttons(self):
        storage.set_user_language(self.uid, "en")
        edit_mock = self._press("u:wallet")
        text = edit_mock.await_args.args[1]
        self.assertIn("Current balance", text)
        self.assertIn("Recent transactions", text)
        kb = edit_mock.await_args.args[2]
        self.assertIn("Top up", kb.inline_keyboard[0][0].text)

    def test_transaction_label_localized(self):
        self.assertEqual(ui.tx_label("admin_adjust"), "تنظیم توسط پشتیبانی")
        self.assertEqual(ui.tx_label("admin_adjust", self.uid), "تنظیم توسط پشتیبانی")
        storage.set_user_language(self.uid, "en")
        self.assertEqual(ui.tx_label("admin_adjust", self.uid), "Adjusted by support")
        # unknown types still fall back to a readable slug
        self.assertEqual(ui.tx_label("mystery_type", self.uid), "mystery type")


if __name__ == "__main__":
    unittest.main()
