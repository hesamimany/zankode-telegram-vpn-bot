# -*- coding: utf-8 -*-
"""Home header shape and the one button-colour pattern.

Two invariants are locked here so neither can drift again:

* the home header is a status card — no ASCII frame, no greeting sentence,
  no instruction line;
* a button's colour comes from the consequence of pressing it: navigation and
  browsing are ``primary``, money-in and confirmations are ``success``, and
  only irreversible actions are ``danger``.
"""

import tempfile
import unittest
from pathlib import Path

from zankode import storage
from zankode import ui
from zankode.config import _premium_style_for_button

UID = 555000111


class _TempDb(unittest.TestCase):
    """Point storage at a throwaway database for the duration of a test."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_path = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()

    def tearDown(self):
        storage.DB_PATH = self._old_path
        self._tmp.cleanup()


class HomeHeaderTest(_TempDb):
    def test_header_shows_status_and_no_chrome(self):
        text = ui.home_text(UID)

        brand = ui.brand()
        self.assertIn(brand, text)
        self.assertIn("موجودی", text)
        self.assertIn("سرویس فعال", text)
        self.assertIn("در انتظار", text)

        # The chrome the header used to carry is gone for good.
        self.assertNotIn("╭", text)
        self.assertNotIn("╮", text)
        self.assertNotIn("خوش آمدید", text)
        self.assertNotIn("خوشحالیم", text)
        self.assertNotIn("جهت شروع کار", text)
        self.assertNotIn("👇", text)
        self.assertNotIn("یکی از گزینه", text)

    def test_ticket_line_only_appears_with_unread_replies(self):
        self.assertNotIn("تیکت باز", ui.home_text(UID))

        now = storage.now()
        with storage.db() as conn:
            conn.execute(
                "INSERT INTO users(user_id,full_name,created_at,last_seen) VALUES(?,?,?,?)",
                (UID, "Test User", now, now),
            )
            conn.execute(
                "INSERT INTO tickets(user_id,status,category,unread_user,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?)",
                (UID, "open", "other", 2, now, now),
            )
        self.assertIn("تیکت باز", ui.home_text(UID))

    def test_intro_is_opt_in_and_appended_last(self):
        intro = "👋 محمد عزیز، خوش آمدی."
        text = ui.home_text(UID, intro=intro)
        self.assertTrue(text.rstrip().endswith(intro))
        self.assertEqual(ui.home_text(UID).count(intro), 0)


class ButtonColourPatternTest(_TempDb):
    def test_navigation_is_never_danger(self):
        for name in dir(ui):
            if not name.endswith("_kb"):
                continue
            factory = getattr(ui, name)
            if not callable(factory):
                continue
            for args in ((), (0,), (None,)):
                try:
                    markup = factory(*args)
                except TypeError:
                    continue
                except Exception:
                    continue
                if markup is None:
                    continue
                for row in markup.inline_keyboard:
                    for button in row:
                        data = getattr(button, "callback_data", "") or ""
                        if data in ("u:home", "a:panel"):
                            self.assertEqual(
                                button.style, "primary",
                                f"{name}: nav button {button.text!r} is {button.style}",
                            )

    def test_pattern_meanings_are_fixed(self):
        self.assertEqual(_premium_style_for_button("خرید سرویس", "u:plans"), "primary")
        self.assertEqual(_premium_style_for_button("حساب من", "u:account"), "primary")
        self.assertEqual(_premium_style_for_button("پشتیبانی", "u:support"), "primary")
        self.assertEqual(_premium_style_for_button("منوی اصلی", "u:home"), "primary")
        self.assertEqual(_premium_style_for_button("بازگشت", "u:plans"), "primary")

        self.assertEqual(_premium_style_for_button("شارژ کیف پول", "u:wtopupmenu"), "success")
        self.assertEqual(_premium_style_for_button("دریافت هدیه", "u:gift"), "success")
        self.assertEqual(_premium_style_for_button("✅ تأیید", "a:approve:1"), "success")

        self.assertEqual(_premium_style_for_button("🗑 حذف", "a:del:1"), "danger")
        self.assertEqual(_premium_style_for_button("❌ انصراف", "u:cancel"), "danger")
        self.assertEqual(_premium_style_for_button("✅ بستن تیکت", "u:tclose:1"), "danger")

    def test_call_site_style_cannot_override_the_pattern(self):
        # The historical bug: the home button was passed style="danger" by hand.
        button = ui.user_menu_button("home", "منوی اصلی", callback_data="u:home", style="danger")
        self.assertEqual(button.style, "primary")

        button = ui.user_button("📉 لغو سفارش", callback_data="u:cancelorder", style="primary")
        self.assertEqual(button.style, "danger")


if __name__ == "__main__":
    unittest.main()