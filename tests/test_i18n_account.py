# -*- coding: utf-8 -*-
"""Account screen follows the customer's language (Task 7.8 conversion)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from zankode import storage, ui


class AccountScreenLanguageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        self.uid = 991
        storage.upsert_user(SimpleNamespace(id=self.uid, username="lang", full_name="Lang User"))

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def _user(self):
        return SimpleNamespace(id=self.uid, username="lang", full_name="Lang User")

    def test_default_language_is_persian_and_unchanged(self):
        text = ui.account_text(self._user())
        self.assertIn("حساب کاربری شما", text)
        self.assertIn("موجودی کیف پول", text)

    def test_english_user_sees_english_labels(self):
        storage.set_user_language(self.uid, "en")
        text = ui.account_text(self._user())
        self.assertIn("Your account", text)
        self.assertIn("Wallet balance", text)
        self.assertNotIn("موجودی کیف پول", text)

    def test_keyboard_follows_the_language(self):
        storage.set_user_language(self.uid, "en")
        kb = ui.account_kb(self.uid)
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("My services" in lbl for lbl in labels), labels)
        self.assertTrue(any("Support" in lbl for lbl in labels), labels)

    def test_persian_keyboard_still_uses_the_persian_labels(self):
        kb = ui.account_kb(self.uid)
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("سرویس‌های من" in lbl for lbl in labels), labels)

    def test_every_used_key_exists_in_both_catalogs(self):
        from zankode.i18n import CATALOG

        keys = [k for k in CATALOG["fa"] if k.startswith("account.") or k.startswith("btn.")]
        self.assertTrue(keys)
        for key in keys:
            self.assertIn(key, CATALOG["en"], key)


if __name__ == "__main__":
    unittest.main()
