# -*- coding: utf-8 -*-
"""/start auto-detects the language for customers only — never for admins."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import storage
from zankode.handlers import commands


class _Message:
    def __init__(self):
        self.sent = []

    async def reply_text(self, text, **kwargs):
        self.sent.append(text)
        return SimpleNamespace(message_id=1)


def _update(uid, language_code="en"):
    user = SimpleNamespace(
        id=uid, first_name="X", full_name="X Y", last_name="", username="x",
        language_code=language_code,
    )
    return SimpleNamespace(
        effective_user=user,
        effective_chat=SimpleNamespace(id=uid, type="private"),
        effective_message=_Message(),
        update_id=1,
    )


class StartLanguageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        storage.set_setting("ui_language", "fa")

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def _run_start(self, uid, *, is_admin=False, language_code="en"):
        update = _update(uid, language_code)
        context = SimpleNamespace(bot=AsyncMock(), application=SimpleNamespace(bot_data={}), args=[])
        with patch.object(commands, "access_ok", AsyncMock(return_value=True)), \
             patch.object(commands, "is_admin", return_value=is_admin):
            asyncio.run(commands.start(update, context))
        return update

    def test_customer_language_is_auto_detected(self):
        self._run_start(1201, language_code="en-US")
        self.assertEqual(storage.user_language(1201), "en")

    def test_admin_keeps_the_shop_default(self):
        self._run_start(1202, is_admin=True, language_code="en-US")
        self.assertEqual(storage.user_language(1202), "")
        from zankode.i18n import language_for

        self.assertEqual(language_for(1202), "fa")

    def test_admin_can_still_choose_explicitly(self):
        from zankode.i18n import language_for

        self._run_start(1203, is_admin=True, language_code="en-US")
        storage.set_user_language(1203, "en")
        self.assertEqual(language_for(1203), "en")


if __name__ == "__main__":
    unittest.main()
