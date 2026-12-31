# -*- coding: utf-8 -*-
"""Per-user language: detection, storage, i18n lookup and the u:lang screen."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import i18n, storage


class _FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, *args, **kwargs):
        self.sent.append((args, kwargs))


class _FakeQuery:
    def __init__(self, uid, data):
        self.from_user = SimpleNamespace(id=uid, first_name="X", username="x")
        self.data = data
        self.message = SimpleNamespace(chat=SimpleNamespace(id=uid))
        self.edited = []
        self.answers = []
        self.bot = _FakeBot()

    async def edit_message_text(self, text, **kwargs):
        self.edited.append((text, kwargs))

    async def answer(self, text="", alert=False):
        self.answers.append((text, alert))


class _DBBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()


class LanguageDetectionTests(unittest.TestCase):
    def test_known_codes(self):
        self.assertEqual(i18n.detect_language("fa"), "fa")
        self.assertEqual(i18n.detect_language("en"), "en")
        self.assertEqual(i18n.detect_language("en-US"), "en")
        self.assertEqual(i18n.detect_language("fa_IR"), "fa")

    def test_unknown_or_empty_returns_blank(self):
        self.assertEqual(i18n.detect_language("de-DE"), "")
        self.assertEqual(i18n.detect_language(""), "")
        self.assertEqual(i18n.detect_language(None), "")

    def test_translation_falls_back_to_fa_then_key(self):
        self.assertEqual(i18n.t("lang.en", lang="en"), "English")
        self.assertEqual(i18n.t("lang.en", lang="fa"), "English")
        self.assertEqual(i18n.t("no.such.key", lang="en"), "no.such.key")


class UserLanguageStorageTests(_DBBase):
    def test_default_is_blank_and_follows_setting(self):
        storage.upsert_user(SimpleNamespace(id=501, username="u", full_name="U"))
        self.assertEqual(storage.user_language(501), "")
        storage.set_setting("ui_language", "fa")
        self.assertEqual(i18n.language_for(501), "fa")

    def test_roundtrip_and_override(self):
        storage.upsert_user(SimpleNamespace(id=502, username="u", full_name="U"))
        storage.set_user_language(502, "EN")
        self.assertEqual(storage.user_language(502), "en")
        self.assertEqual(i18n.language_for(502), "en")
        self.assertEqual(i18n.t_user(502, "lang.en"), "English")

    def test_unknown_stored_value_is_ignored(self):
        storage.upsert_user(SimpleNamespace(id=503, username="u", full_name="U"))
        storage.set_user_language(503, "zz")
        storage.set_setting("ui_language", "fa")
        self.assertEqual(i18n.language_for(503), "fa")

    def test_unknown_user_falls_back_to_setting(self):
        storage.set_setting("ui_language", "en")
        self.assertEqual(i18n.language_for(999999), "en")

    def test_legacy_database_gains_the_column(self):
        with storage.db() as c:
            cols = c.table_columns("users")
        self.assertIn("language", cols)


class LanguageScreenTests(_DBBase):
    async def _press(self, uid, data):
        from zankode.handlers import user as user_handlers

        q = _FakeQuery(uid, data)
        context = SimpleNamespace(bot=_FakeBot(), application=SimpleNamespace(bot_data={}))
        with patch.object(user_handlers, "answer", AsyncMock()), \
             patch.object(user_handlers, "edit", AsyncMock()) as edit_mock:
            await user_handlers.user_callback(q, context, data)
        return edit_mock

    def test_lang_screen_lists_both_languages(self):
        import asyncio

        storage.upsert_user(SimpleNamespace(id=510, username="u", full_name="U"))
        edit_mock = asyncio.run(self._press(510, "u:lang"))
        self.assertTrue(edit_mock.await_args)
        kb = edit_mock.await_args.args[2]
        callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("u:lang:fa", callbacks)
        self.assertIn("u:lang:en", callbacks)
        self.assertIn("u:account", callbacks)

    def test_choosing_en_persists_and_confirms(self):
        import asyncio

        storage.upsert_user(SimpleNamespace(id=511, username="u", full_name="U"))
        edit_mock = asyncio.run(self._press(511, "u:lang:en"))
        self.assertEqual(storage.user_language(511), "en")
        text = edit_mock.await_args.args[1]
        self.assertIn("Language switched", text)

    def test_unknown_language_is_refused(self):
        import asyncio

        storage.upsert_user(SimpleNamespace(id=512, username="u", full_name="U"))
        called = []

        async def fake_answer(q, text="", alert=False):
            called.append((text, alert))

        from zankode.handlers import user as user_handlers

        q = _FakeQuery(512, "u:lang:zz")
        context = SimpleNamespace(bot=_FakeBot(), application=SimpleNamespace(bot_data={}))
        with patch.object(user_handlers, "answer", fake_answer):
            asyncio.run(user_handlers.user_callback(q, context, "u:lang:zz"))
        self.assertTrue(called and called[-1][1] is True)
        self.assertEqual(storage.user_language(512), "")


if __name__ == "__main__":
    unittest.main()
