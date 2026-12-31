# -*- coding: utf-8 -*-
"""Home screen + main menu follow the customer's language."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from zankode import storage, ui


class HomeScreenLanguageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        storage.set_setting("ui_language", "fa")
        self.uid = 992
        storage.upsert_user(SimpleNamespace(id=self.uid, username="h", full_name="Home User"))

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def test_persian_home_is_unchanged(self):
        text = ui.home_text(self.uid)
        self.assertIn("💰 موجودی:", text)
        self.assertIn("💎 سرویس فعال:", text)

    def test_english_home_uses_english_labels(self):
        storage.set_user_language(self.uid, "en")
        text = ui.home_text(self.uid)
        self.assertIn("Balance:", text)
        self.assertIn("Active services:", text)
        self.assertNotIn("موجودی", text)

    def test_main_menu_follows_the_language(self):
        storage.set_user_language(self.uid, "en")
        kb = ui.main_kb(self.uid)
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("Buy a plan" in lbl for lbl in labels), labels)
        self.assertTrue(any("My account" in lbl for lbl in labels), labels)

    def test_persian_menu_still_persian(self):
        kb = ui.main_kb(self.uid)
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("خرید سرویس" in lbl for lbl in labels), labels)

    def test_test_button_title_both_languages(self):
        self.assertEqual(ui._test_button_title(self.uid).startswith("اکانت تست"), True)
        storage.set_user_language(self.uid, "en")
        self.assertTrue(ui._test_button_title(self.uid).startswith("Free test"))


if __name__ == "__main__":
    unittest.main()
