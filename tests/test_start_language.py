# -*- coding: utf-8 -*-
"""/start asks the language on first contact (fa default) and replaces the home screen with it."""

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
        self.kwargs = []

    async def reply_text(self, text, **kwargs):
        self.sent.append(text)
        self.kwargs.append(kwargs)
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

    def test_first_start_asks_language_instead_of_guessing(self):
        update = self._run_start(1201, language_code="en-US")
        self.assertEqual(storage.user_language(1201), "")
        msgs = update.effective_message
        # The picker replaces the home screen: a single message, no home keyboard.
        self.assertEqual(len(msgs.sent), 1, msgs.sent)
        self.assertIn("Choose your language", msgs.sent[0])
        kb = msgs.kwargs[0].get("reply_markup")
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("u:setlang:fa", cbs)
        self.assertIn("u:setlang:en", cbs)
        # default shop language stays fa until the customer chooses
        from zankode.i18n import language_for

        self.assertEqual(language_for(1201), "fa")

    def test_admin_is_asked_too_and_default_is_fa(self):
        from zankode.i18n import language_for

        self._run_start(1202, is_admin=True, language_code="en-US")
        self.assertEqual(storage.user_language(1202), "")
        self.assertEqual(language_for(1202), "fa")

    def test_after_language_is_chosen_start_shows_home_only(self):
        storage.upsert_user(SimpleNamespace(id=1204, username="y", full_name="Y"))
        storage.set_user_language(1204, "fa")
        update = self._run_start(1204)
        msgs = update.effective_message
        self.assertEqual(len(msgs.sent), 1, msgs.sent)
        self.assertNotIn("Choose your language", msgs.sent[0])
        cbs = [
            b.callback_data
            for row in msgs.kwargs[0]["reply_markup"].inline_keyboard
            for b in row
        ]
        self.assertIn("u:settings", cbs)

    def test_already_started_user_gets_home_without_picker(self):
        # Legacy row: exists in DB, never picked a language.
        storage.upsert_user(SimpleNamespace(id=1205, username="z", full_name="Z"))
        self.assertEqual(storage.user_language(1205), "")
        update = self._run_start(1205, language_code="en-US")
        msgs = update.effective_message
        self.assertEqual(len(msgs.sent), 1, msgs.sent)
        self.assertNotIn("Choose your language", msgs.sent[0])
        self.assertEqual(storage.user_language(1205), "fa")

    def test_choosing_language_persists_and_opens_home(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch

        from zankode.handlers import user as user_handlers

        storage.upsert_user(SimpleNamespace(id=1203, username="x", full_name="X"))
        q = SimpleNamespace(
            from_user=SimpleNamespace(id=1203, first_name="X", full_name="X", last_name="", username="x"),
            data="u:setlang:en",
            message=SimpleNamespace(chat=SimpleNamespace(id=1203)),
            edit_message_text=AsyncMock(),
            answer=AsyncMock(),
        )
        context = SimpleNamespace(bot=AsyncMock(), application=SimpleNamespace(bot_data={}))
        edit_mock = AsyncMock()
        with patch.object(user_handlers, "edit", edit_mock), \
             patch.object(user_handlers, "answer", AsyncMock()):
            asyncio.run(user_handlers.user_callback(q, context, "u:setlang:en"))
        self.assertEqual(storage.user_language(1203), "en")
        self.assertTrue(edit_mock.await_args)
        kb = edit_mock.await_args.args[2]
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("Buy a plan" in lbl for lbl in labels), labels)


if __name__ == "__main__":
    unittest.main()
