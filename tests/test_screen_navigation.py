# -*- coding: utf-8 -*-
"""Every top-level user screen keeps a way out (dead-end sweep).

Drives the user callback router over the main screens on a fresh database and
asserts the rendered keyboard still carries at least one navigation target: a
screen a customer cannot leave is a support ticket waiting to happen.
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import storage

NAV_PREFIXES = (
    "u:home", "u:account", "u:orders", "u:plans", "u:services",
    "u:support", "u:wallet", "u:back", "u:cancel", "u:menu",
)


class _Query:
    def __init__(self, uid, data):
        self.from_user = SimpleNamespace(
            id=uid, first_name="X", full_name="X", last_name="", username="x"
        )
        self.data = data
        self.message = SimpleNamespace(chat=SimpleNamespace(id=uid), message_id=1)

    async def edit_message_text(self, text, **kwargs):
        return None

    async def answer(self, text="", alert=False):
        return None


class ScreenNavigationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        self.uid = 997
        storage.upsert_user(SimpleNamespace(id=self.uid, username="nu", full_name="NU"))
        self.context = SimpleNamespace(
            bot=SimpleNamespace(
                username="zankode_bot",
                get_me=AsyncMock(return_value=SimpleNamespace(username="zankode_bot")),
            ),
            application=SimpleNamespace(bot_data={}),
        )

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def _press(self, data):
        from zankode.handlers import user as user_handlers

        q = _Query(self.uid, data)
        edit_mock = AsyncMock()
        answer_mock = AsyncMock()
        with patch.object(user_handlers, "edit", edit_mock), \
             patch.object(user_handlers, "answer", answer_mock):
            asyncio.run(user_handlers.user_callback(q, self.context, data))
        return edit_mock, answer_mock

    def _callbacks(self, edit_mock):
        if not edit_mock.await_args or len(edit_mock.await_args.args) < 3:
            return []
        kb = edit_mock.await_args.args[2]
        return [
            getattr(b, "callback_data", "") or ""
            for row in kb.inline_keyboard for b in row
        ]

    def test_main_screens_have_a_way_back(self):
        screens = [
            "u:home", "u:account", "u:plans", "u:services", "u:orders",
            "u:wallet", "u:support", "u:referral", "u:lang", "u:install",
            "u:invoice", "u:test", "u:gift", "u:refrewards",
        ]
        for data in screens:
            with self.subTest(screen=data):
                edit_mock, _ = self._press(data)
                cbs = self._callbacks(edit_mock)
                self.assertTrue(
                    any(c.startswith(NAV_PREFIXES) for c in cbs),
                    f"{data} has no navigation button: {cbs}",
                )


if __name__ == "__main__":
    unittest.main()
