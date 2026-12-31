# -*- coding: utf-8 -*-
"""Services list screen follows the customer's language."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import storage


class _Query:
    def __init__(self, uid, data):
        self.from_user = SimpleNamespace(
            id=uid, first_name="S", full_name="S U", last_name="", username="s"
        )
        self.data = data
        self.message = SimpleNamespace(chat=SimpleNamespace(id=uid))

    async def edit_message_text(self, *a, **kw):
        return None

    async def answer(self, *a, **kw):
        return None


class ServicesScreenLanguageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        storage.set_setting("ui_language", "fa")
        self.uid = 996
        storage.upsert_user(SimpleNamespace(id=self.uid, username="s", full_name="S U"))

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

    def test_persian_empty_services_screen(self):
        edit_mock = self._press("u:services")
        text = edit_mock.await_args.args[1]
        self.assertIn("سرویس‌های فعال شما", text)
        kb = edit_mock.await_args.args[2]
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("خرید سرویس" in lbl for lbl in labels), labels)

    def test_english_empty_services_screen(self):
        storage.set_user_language(self.uid, "en")
        edit_mock = self._press("u:services")
        text = edit_mock.await_args.args[1]
        self.assertIn("Your active services", text)
        self.assertIn("no delivered services", text)


if __name__ == "__main__":
    unittest.main()
