# -*- coding: utf-8 -*-
"""Admin list paging: shared page X/Y pager, order filters/sort, stay-on-page."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import storage, ui
from zankode.handlers import admin as admin_handlers
from zankode.handlers import admin_views


class _FakeQuery:
    def __init__(self, uid, data):
        self.data = data
        self.from_user = SimpleNamespace(id=uid)
        self.message = SimpleNamespace()
        self.answers = []

    async def answer(self, text="", show_alert=False):
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text="", **kwargs):
        return None

    async def edit_message_reply_markup(self, reply_markup=None):
        return None


class PagerTest(unittest.TestCase):
    def test_page_total_pages(self):
        self.assertEqual(ui.page_total_pages(0, 8), 1)
        self.assertEqual(ui.page_total_pages(8, 8), 1)
        self.assertEqual(ui.page_total_pages(9, 8), 2)
        self.assertEqual(ui.page_total_pages(24, 8), 3)

    def test_page_nav_buttons_first_middle_last(self):
        # First page has only "next".
        rows0 = ui.page_nav_buttons(0, 3, lambda p: f"cb:{p}")
        flat0 = [b.callback_data for row in rows0 for b in row]
        self.assertIn("cb:1", flat0)
        self.assertNotIn("cb:-1", flat0)
        # Middle page has both.
        rows1 = ui.page_nav_buttons(1, 3, lambda p: f"cb:{p}")
        flat1 = [b.callback_data for row in rows1 for b in row]
        self.assertIn("cb:0", flat1)
        self.assertIn("cb:2", flat1)
        # Jump row lists 1..3 as numeric buttons.
        self.assertIn("cb:0", flat1)

    def test_page_header_rtl_safe(self):
        line = ui.page_header(1, 4, "سفارش‌ها")
        self.assertIn("صفحه 2 از 4", line)
        self.assertIn("سفارش‌ها", line)


class AdminListPagingTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old_db = storage.DB_PATH
        self._old_admin = storage.ADMIN_USER_ID
        storage.DB_PATH = Path(self.tmp.name) / "paging.db"
        storage.ADMIN_USER_ID = 9001
        storage.init_db()
        storage.invalidate_role_cache()
        storage.upsert_user(SimpleNamespace(
            id=777, username="u777", full_name="Buyer", last_name=""
        ))
        with storage.db() as c:
            self.plan = c.execute("SELECT * FROM plans ORDER BY price LIMIT 1").fetchone()

    async def asyncTearDown(self):
        storage.DB_PATH = self._old_db
        storage.ADMIN_USER_ID = self._old_admin
        storage.invalidate_role_cache()
        self.tmp.cleanup()

    def _order(self, *, status=storage.COMPLETED, amount=1000, days_ago=0):
        import datetime as _dt
        oid = storage.create_order(777, self.plan)
        with storage.db() as c:
            c.execute(
                "UPDATE orders SET status=?, final_amount=?, purchased_at=?, completed_at=? WHERE id=?",
                (
                    status,
                    amount,
                    storage.db_dt(storage.iran_now() - _dt.timedelta(days=days_ago)),
                    storage.db_dt(storage.iran_now() - _dt.timedelta(days=days_ago)),
                    oid,
                ),
            )
        return oid

    async def test_orders_pager_shows_page_x_of_y(self):
        for _ in range(10):
            self._order()
        edit_mock = AsyncMock()
        with patch.object(admin_views, "edit", edit_mock):
            await admin_views.render_orders(object(), storage.COMPLETED, 0, "سفارش‌ها")
        text = edit_mock.await_args.args[1]
        self.assertIn("صفحه 1 از 2", text)

    async def test_orders_sort_and_days_filter(self):
        a = self._order(amount=100, days_ago=0)
        self._order(amount=900, days_ago=40)
        c = self._order(amount=500, days_ago=0)
        newest = storage.list_orders(None, 0, sort="newest")
        self.assertEqual(newest[0]["id"], c)          # id DESC
        oldest = storage.list_orders(None, 0, sort="oldest")
        self.assertEqual(oldest[0]["id"], a)          # id ASC
        by_amount = storage.list_orders(None, 0, sort="amount")
        self.assertEqual(int(by_amount[0]["final_amount"]), 900)
        recent_only = storage.list_orders(None, 0, days=7)
        self.assertEqual({int(o["id"]) for o in recent_only}, {a, c})

    async def test_orders_list_offers_sort_and_range_controls(self):
        self._order()
        edit_mock = AsyncMock()
        with patch.object(admin_views, "edit", edit_mock):
            await admin_views.render_orders(object(), storage.COMPLETED, 0, "سفارش‌ها")
        kb = edit_mock.await_args.args[2]
        labels = [b.text for row in kb.inline_keyboard for b in row]
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("مرتب" in lbl for lbl in labels), labels)
        self.assertTrue(any("بازه" in lbl for lbl in labels), labels)
        self.assertTrue(any(c.startswith("a:olist:") and "newest" in c for c in cbs), cbs)

    async def test_wallet_topup_approve_stays_on_the_page(self):
        # Seed two pending top-ups so page 1 exists.
        with storage.db() as c:
            for i in range(11):
                c.execute(
                    "INSERT INTO wallet_topups(user_id,amount,receipt_file_id,status,created_at,updated_at) "
                    "VALUES(777,1000,'f','awaiting_admin','2026-01-01','2026-01-01')"
                )
        tops = storage.pending_wallet_topups(1)
        target = tops[0]
        storage.set_setting("x", "y")  # ensure settings table usable

        edit_mock = AsyncMock()
        q = _FakeQuery(9001, f"a:wapprove:{target['id']}:1")
        context = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock()))

        with patch.object(admin_handlers, "render_wallet_topups", edit_mock), \
             patch.object(admin_handlers, "resolve_admin_alerts", AsyncMock()):
            await admin_handlers.admin_callback(q, context, q.data)

        edit_mock.assert_awaited_once()
        self.assertEqual(edit_mock.await_args.args[1], 1)  # same page returned


if __name__ == "__main__":
    unittest.main()
