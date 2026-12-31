# -*- coding: utf-8 -*-
"""Orders list screen + order status labels follow the customer's language."""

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
            id=uid, first_name="O", full_name="O U", last_name="", username="o"
        )
        self.data = data
        self.message = SimpleNamespace(chat=SimpleNamespace(id=uid))

    async def edit_message_text(self, *a, **kw):
        return None

    async def answer(self, *a, **kw):
        return None


class OrdersScreenLanguageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        storage.set_setting("ui_language", "fa")
        self.uid = 995
        storage.upsert_user(SimpleNamespace(id=self.uid, username="o", full_name="O U"))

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

    def test_empty_orders_state_follows_language(self):
        edit_mock = self._press("u:orders")
        self.assertIn("هنوز سفارشی نداری", edit_mock.await_args.args[1])
        storage.set_user_language(self.uid, "en")
        edit_mock = self._press("u:orders")
        self.assertIn("no orders yet", edit_mock.await_args.args[1])

    def test_status_labels_localized(self):
        self.assertEqual(ui.status_label("completed"), "🎉 تکمیل شده")
        self.assertEqual(ui.status_label("completed", self.uid), "🎉 تکمیل شده")
        storage.set_user_language(self.uid, "en")
        self.assertEqual(ui.status_label("completed", self.uid), "🎉 Completed")
        self.assertEqual(ui.status_label("unknown_x", self.uid), "unknown_x")


if __name__ == "__main__":
    unittest.main()
