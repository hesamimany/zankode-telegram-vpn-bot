# -*- coding: utf-8 -*-
"""Monthly invoice export: Jalali month windows, CSV scoping, handler wiring."""

from __future__ import annotations

import csv
import io
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import storage
from zankode.features import invoices as inv
from zankode.utils import db_dt, iran_now, now


class _User:
    def __init__(self, uid):
        self.id = uid
        self.username = f"u{uid}"
        self.full_name = f"User {uid}"


class _Query:
    def __init__(self, uid, data):
        self.from_user = _User(uid)
        self.data = data
        self.message = SimpleNamespace(chat=SimpleNamespace(id=uid))

    async def edit_message_text(self, text, **kwargs):
        return None

    async def answer(self, text="", alert=False):
        return None


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        self.uid = 950
        storage.upsert_user(_User(self.uid))
        ts = now()
        with storage.db() as c:
            self.pid = int(c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("plan-fa", 100000, "", 30, "inventory", "", 0, 1, ts, ts),
            ).lastrowid)
        storage.set_setting("auto_delivery", "0")

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def _order_at(self, when: str, uid=None, title="plan-fa"):
        oid = int(storage.create_order(int(uid or self.uid), storage.get_plan(self.pid)))
        with storage.db() as c:
            c.execute(
                "UPDATE orders SET status=?, created_at=?, updated_at=?, plan_title=? WHERE id=?",
                (storage.COMPLETED, when, when, title, oid),
            )
        return oid


class MonthKeyTests(unittest.TestCase):
    def test_key_and_options_shape(self):
        now_dt = datetime(2026, 12, 31, 12, 0, 0, tzinfo=iran_now().tzinfo)
        key = inv.month_key(now_dt)
        self.assertEqual(len(key), 7)
        self.assertEqual(key[4], "-")
        opts = inv.month_options(3, now_dt)
        self.assertEqual(len(opts), 3)
        self.assertEqual(opts[0][0], key)
        self.assertEqual(len({k for k, _ in opts}), 3)

    def test_option_labels_are_persian_month_names(self):
        now_dt = datetime(2026, 12, 31, 12, 0, 0, tzinfo=iran_now().tzinfo)
        for _key, label in inv.month_options(3, now_dt):
            self.assertTrue(any(m in label for m in inv.JALALI_MONTHS), label)

    def test_bounds_are_ordered(self):
        key = inv.month_key()
        start, end = inv.month_bounds(key)
        self.assertLess(start, end)

    def test_bad_key_is_rejected(self):
        with self.assertRaises(ValueError):
            inv.month_bounds("2026-13")
        with self.assertRaises(ValueError):
            inv.month_bounds("nope")


class CsvContentTests(_Base):
    def _rows(self, blob: bytes):
        text = blob.decode("utf-8-sig")
        return list(csv.reader(io.StringIO(text)))

    def test_orders_and_wallet_rows_for_this_month_only(self):
        key = inv.month_key()
        start, _end = inv.month_bounds(key)
        inside = start[:10] + " 10:00:00"
        self._order_at(inside)
        self._order_at("2020-01-02 10:00:00")           # another month
        storage.change_wallet(self.uid, 50000, "admin_adjust", note="شارژ دستی")
        blob, filename = inv.build_invoice_csv(self.uid, key)
        rows = self._rows(blob)
        self.assertEqual(rows[0], list(inv.HEADER))
        types = [r[0] for r in rows[1:]]
        self.assertIn("سفارش", types)
        self.assertEqual(types.count("سفارش"), 1)
        self.assertIn("کیف پول", types)
        self.assertEqual(filename, f"zankode-invoice-{key}.csv")

    def test_other_users_rows_are_excluded(self):
        key = inv.month_key()
        start, _ = inv.month_bounds(key)
        inside = start[:10] + " 11:00:00"
        storage.upsert_user(_User(951))
        self._order_at(inside, uid=951, title="other-user-plan")
        blob, _ = inv.build_invoice_csv(self.uid, key)
        self.assertNotIn("other-user-plan", blob.decode("utf-8-sig"))

    def test_formula_cells_are_quoted(self):
        self.assertEqual(inv._safe("=SUM(A1)"), "'=SUM(A1)")
        self.assertEqual(inv._safe("-5"), "'-5")
        self.assertEqual(inv._safe("safe"), "safe")

    def test_empty_month_still_returns_header(self):
        blob, _ = inv.build_invoice_csv(self.uid, "1399-01")
        rows = self._rows(blob)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0], list(inv.HEADER))


class HandlerTests(_Base):
    def _press(self, data):
        import asyncio

        from zankode.handlers import user as user_handlers

        bot = SimpleNamespace(send_document=AsyncMock())
        q = _Query(self.uid, data)
        context = SimpleNamespace(bot=bot, application=SimpleNamespace(bot_data={}))
        edit_mock = AsyncMock()
        answer_mock = AsyncMock()
        with patch.object(user_handlers, "edit", edit_mock), \
             patch.object(user_handlers, "answer", answer_mock):
            asyncio.run(user_handlers.user_callback(q, context, data))
        return edit_mock, answer_mock, bot

    def test_picker_lists_three_months(self):
        edit_mock, _, _ = self._press("u:invoice")
        kb = edit_mock.await_args.args[2]
        callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
        month_cbs = [c for c in callbacks if c.startswith("u:invoice:")]
        self.assertEqual(len(month_cbs), 3)
        self.assertIn("u:account", callbacks)

    def test_month_selection_sends_a_csv_document(self):
        key = inv.month_key()
        _, answer_mock, bot = self._press(f"u:invoice:{key}")
        self.assertEqual(bot.send_document.await_count, 1)
        kwargs = bot.send_document.await_args.kwargs
        self.assertEqual(kwargs["chat_id"], self.uid)
        self.assertTrue(kwargs["filename"].endswith(f"{key}.csv"))
        self.assertIsInstance(kwargs["document"], bytes)

    def test_numeric_id_still_opens_the_single_order_invoice(self):
        oid = self._order_at(now())
        edit_mock, _, bot = self._press(f"u:invoice:{oid}")
        self.assertEqual(bot.send_document.await_count, 0)
        self.assertTrue(edit_mock.await_args)
        self.assertIn("فاکتور", edit_mock.await_args.args[1])


if __name__ == "__main__":
    unittest.main()
