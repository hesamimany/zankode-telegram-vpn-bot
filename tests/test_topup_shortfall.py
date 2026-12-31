# -*- coding: utf-8 -*-
"""Short wallet balance offers a one-tap top-up for the exact missing amount."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import storage
from zankode.utils import now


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


class ShortfallTopupTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        self.uid = 940
        storage.upsert_user(_User(self.uid))
        ts = now()
        with storage.db() as c:
            self.pid = int(c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("plan", 250000, "", 30, "inventory", "", 0, 1, ts, ts),
            ).lastrowid)
        storage.set_setting("auto_delivery", "0")

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def _press_walletpay(self):
        import asyncio

        from zankode.handlers import user as user_handlers

        oid = int(storage.create_order(self.uid, storage.get_plan(self.pid)))
        q = _Query(self.uid, f"u:walletpay:{oid}")
        context = SimpleNamespace(bot=AsyncMock(), application=SimpleNamespace(bot_data={}))
        edit_mock = AsyncMock()
        answer_mock = AsyncMock()
        with patch.object(user_handlers, "edit", edit_mock), \
             patch.object(user_handlers, "answer", answer_mock):
            asyncio.run(user_handlers.user_callback(q, context, f"u:walletpay:{oid}"))
        return edit_mock, answer_mock

    def _callbacks(self, edit_mock):
        kb = edit_mock.await_args.args[2]
        return [b.callback_data for row in kb.inline_keyboard for b in row]

    def test_shortfall_button_covers_the_missing_amount(self):
        storage.change_wallet(self.uid, 100_000, "admin_adjust", note="t")
        edit_mock, answer_mock = self._press_walletpay()
        callbacks = self._callbacks(edit_mock)
        # shortfall 150000, minimum top-up 50000 -> exactly 150000
        self.assertIn("u:wtopup:150000", callbacks)
        self.assertIn("کمبود", edit_mock.await_args.args[1])

    def test_amount_is_rounded_up_and_never_below_the_minimum(self):
        storage.set_setting("wallet_min_topup", "1000")
        storage.change_wallet(self.uid, 234_000, "admin_adjust", note="t")
        edit_mock, _ = self._press_walletpay()
        # shortfall 16000 -> rounded up to 20000
        self.assertIn("u:wtopup:20000", self._callbacks(edit_mock))

    def test_minimum_wins_when_the_shortfall_is_tiny(self):
        storage.set_setting("wallet_min_topup", "50000")
        storage.change_wallet(self.uid, 245_000, "admin_adjust", note="t")
        edit_mock, _ = self._press_walletpay()
        self.assertIn("u:wtopup:50000", self._callbacks(edit_mock))

    def test_enough_balance_does_not_show_a_topup_button(self):
        storage.change_wallet(self.uid, 250_000, "admin_adjust", note="t")
        edit_mock, _ = self._press_walletpay()
        for cb in self._callbacks(edit_mock):
            self.assertNotIn("u:wtopup:", cb or "")


if __name__ == "__main__":
    unittest.main()
