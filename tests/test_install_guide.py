# -*- coding: utf-8 -*-
"""Install wizard: hub screen, per-platform guide, admin override."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import storage
from zankode.features import install_guide as ig


class _FakeQuery:
    def __init__(self, uid, data):
        self.from_user = SimpleNamespace(id=uid, first_name="X", username="x")
        self.data = data
        self.message = SimpleNamespace(chat=SimpleNamespace(id=uid))

    async def edit_message_text(self, text, **kwargs):
        return None

    async def answer(self, text="", alert=False):
        return None


class GuideTextTests(unittest.TestCase):
    def test_every_platform_has_a_guide(self):
        for code in ig.PLATFORMS:
            text = ig.guide_text(code)
            self.assertTrue(text, code)
            self.assertLess(len(text), 3500, code)
            self.assertIn("لینک اشتراک", text, code)

    def test_unknown_platform_is_empty(self):
        self.assertEqual(ig.guide_text("linux"), "")
        self.assertEqual(ig.normalize_platform("Android"), "android")
        self.assertEqual(ig.normalize_platform("beos"), "")

    def test_hub_text_mentions_the_choice(self):
        self.assertIn("راه‌نمای اتصال", ig.hub_text())


class GuideOverrideTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        storage.upsert_user(SimpleNamespace(id=520, username="u", full_name="U"))

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def test_admin_override_wins(self):
        storage.set_setting("install_guide_android", "مرحله‌های سفارشی من")
        self.assertEqual(ig.guide_text("android"), "مرحله‌های سفارشی من")
        self.assertIn("v2rayN", ig.guide_text("windows"))

    def test_hub_screen_lists_platforms(self):
        import asyncio

        from zankode.handlers import user as user_handlers

        q = _FakeQuery(520, "u:install")
        context = SimpleNamespace(bot=SimpleNamespace(), application=SimpleNamespace(bot_data={}))
        with patch.object(user_handlers, "edit", AsyncMock()) as edit_mock, \
             patch.object(user_handlers, "answer", AsyncMock()):
            asyncio.run(user_handlers.user_callback(q, context, "u:install"))
        kb = edit_mock.await_args.args[2]
        callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertEqual(
            callbacks, ["u:install:android", "u:install:ios", "u:install:windows", "u:home"]
        )

    def test_platform_screen_shows_the_guide(self):
        import asyncio

        from zankode.handlers import user as user_handlers

        q = _FakeQuery(520, "u:install:ios")
        context = SimpleNamespace(bot=SimpleNamespace(), application=SimpleNamespace(bot_data={}))
        with patch.object(user_handlers, "edit", AsyncMock()) as edit_mock, \
             patch.object(user_handlers, "answer", AsyncMock()):
            asyncio.run(user_handlers.user_callback(q, context, "u:install:ios"))
        text = edit_mock.await_args.args[1]
        self.assertIn("Streisand", text)

    def test_bad_platform_falls_back_to_hub(self):
        import asyncio

        from zankode.handlers import user as user_handlers

        q = _FakeQuery(520, "u:install:linux")
        context = SimpleNamespace(bot=SimpleNamespace(), application=SimpleNamespace(bot_data={}))
        with patch.object(user_handlers, "edit", AsyncMock()) as edit_mock, \
             patch.object(user_handlers, "answer", AsyncMock()):
            asyncio.run(user_handlers.user_callback(q, context, "u:install:linux"))
        text = edit_mock.await_args.args[1]
        self.assertIn("راه‌نمای اتصال", text)


if __name__ == "__main__":
    unittest.main()
