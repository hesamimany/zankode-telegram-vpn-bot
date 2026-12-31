# -*- coding: utf-8 -*-
"""Subscription link + QR screens on the customer side."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import storage
from zankode.features import service_link
from zankode.utils import now

SUB_URL = "https://sub.example.com/sub/abc123"


class _FakeBot:
    def __init__(self):
        self.photos = []
        self.messages = []

    async def send_photo(self, *args, **kwargs):
        self.photos.append((args, kwargs))

    async def send_message(self, *args, **kwargs):
        self.messages.append((args, kwargs))


class _FakeQuery:
    def __init__(self, uid, data):
        self.from_user = SimpleNamespace(id=uid, first_name="X", username="x")
        self.data = data
        self.message = SimpleNamespace(chat=SimpleNamespace(id=uid))
        self.answers = []

    async def edit_message_text(self, text, **kwargs):
        return None

    async def answer(self, text="", alert=False):
        self.answers.append((text, alert))


def _make_plan(mode="xui"):
    ts = now()
    with storage.db() as c:
        cur = c.execute(
            "INSERT INTO plans(title,price,description,duration_days,created_at,updated_at,"
            "provision_mode,xui_inbound_ids,xui_traffic_gb,xui_ip_limit) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("Plan", 100000, "", 30, ts, ts, mode, "1", 0, 1),
        )
        return int(cur.lastrowid)


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        storage.upsert_user(SimpleNamespace(id=501, username="u", full_name="U"))
        self.pid = _make_plan()

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def _completed_order(self, config_text=SUB_URL, uid=501):
        oid = storage.create_order(uid, storage.get_plan(self.pid))
        storage.update_status(oid, storage.COMPLETED, completed=True, approved=True)
        with storage.db() as c:
            c.execute(
                "UPDATE orders SET delivered_config=? WHERE id=?", (config_text, int(oid))
            )
        return int(oid)

    def _press(self, data, uid=501, bot=None):
        import asyncio

        from zankode.handlers import user as user_handlers

        bot = bot or _FakeBot()
        q = _FakeQuery(uid, data)
        context = SimpleNamespace(bot=bot, application=SimpleNamespace(bot_data={}))
        edit_mock = AsyncMock()
        answer_mock = AsyncMock()
        with patch.object(user_handlers, "edit", edit_mock), \
             patch.object(user_handlers, "answer", answer_mock):
            asyncio.run(user_handlers.user_callback(q, context, data))
        return edit_mock, answer_mock, bot


class SubscriptionUrlTests(_Base):
    def test_delivered_subscription_url_is_used(self):
        oid = self._completed_order(SUB_URL)
        order = storage.get_order(oid)
        self.assertEqual(service_link.subscription_url_for_order(order), SUB_URL)
        self.assertTrue(service_link.has_subscription(order))

    def test_plain_config_is_not_a_subscription_url(self):
        oid = self._completed_order("vless://uuid@host:443#x")
        order = storage.get_order(oid)
        self.assertEqual(service_link.subscription_url_for_order(order), "")

    def test_panel_template_fills_in_when_config_is_raw(self):
        oid = self._completed_order("vless://uuid@host:443#x")
        storage.upsert_xui_service(oid, 501, self.pid, "zk_501_1", "uuid-1", "abc123", [1], 0, 0, 1)
        order = storage.get_order(oid)
        with patch.dict("os.environ", {"XUI_SUB_BASE_URL": "https://sub.example.com"}):
            url = service_link.subscription_url_for_order(order)
        self.assertEqual(url, "https://sub.example.com/sub/abc123")

    def test_no_sub_id_means_no_link(self):
        oid = self._completed_order("vless://uuid@host:443#x")
        order = storage.get_order(oid)
        self.assertEqual(service_link.subscription_url_for_order(order), "")


class SubscriptionScreenTests(_Base):
    def test_order_screen_shows_link_buttons(self):
        oid = self._completed_order(SUB_URL)
        edit_mock, _, _ = self._press(f"u:order:{oid}")
        kb = edit_mock.await_args.args[2]
        callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn(f"u:sublink:{oid}", callbacks)
        self.assertIn(f"u:subqr:{oid}", callbacks)

    def test_link_screen_renders_the_url(self):
        oid = self._completed_order(SUB_URL)
        edit_mock, _, _ = self._press(f"u:sublink:{oid}")
        text = edit_mock.await_args.args[1]
        self.assertIn(SUB_URL, text)
        kb = edit_mock.await_args.args[2]
        callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn(f"u:subqr:{oid}", callbacks)

    def test_gift_order_cannot_open_the_link(self):
        oid = self._completed_order(SUB_URL)
        with storage.db() as c:
            c.execute("UPDATE orders SET is_gift=1 WHERE id=?", (oid,))
        edit_mock, answer_mock, _ = self._press(f"u:sublink:{oid}")
        self.assertFalse(edit_mock.await_args)
        self.assertTrue(answer_mock.await_args)
        self.assertTrue(answer_mock.await_args.args[2])

    def test_other_users_order_is_refused(self):
        storage.upsert_user(SimpleNamespace(id=777, username="other", full_name="O"))
        oid = self._completed_order(SUB_URL, uid=777)
        edit_mock, answer_mock, _ = self._press(f"u:sublink:{oid}", uid=501)
        self.assertFalse(edit_mock.await_args)
        self.assertTrue(answer_mock.await_args)

    def test_missing_url_explains_instead_of_breaking(self):
        oid = self._completed_order("vless://uuid@host:443#x")
        edit_mock, _, _ = self._press(f"u:sublink:{oid}")
        text = edit_mock.await_args.args[1]
        self.assertIn("لینک اشتراک ثبت نشده", text)

    def test_qr_screen_sends_a_photo(self):
        oid = self._completed_order(SUB_URL)
        bot = _FakeBot()
        with patch("zankode.features.qr.qr_bytes_or_none", return_value=b"\x89PNGfake"):
            _, _, _ = self._press(f"u:subqr:{oid}", bot=bot)
        self.assertEqual(len(bot.photos), 1)
        self.assertEqual(bot.photos[0][1]["chat_id"], 501)
        self.assertEqual(bot.photos[0][1]["photo"], b"\x89PNGfake")

    def test_qr_without_renderer_falls_back_to_text(self):
        oid = self._completed_order(SUB_URL)
        bot = _FakeBot()
        with patch("zankode.features.qr.qr_bytes_or_none", return_value=None):
            edit_mock, _, _ = self._press(f"u:subqr:{oid}", bot=bot)
        self.assertEqual(bot.photos, [])
        text = edit_mock.await_args.args[1]
        self.assertIn(SUB_URL, text)


class UsageBarTests(unittest.TestCase):
    def test_layout_for_typical_percentages(self):
        from zankode.ui import usage_bar

        self.assertEqual(usage_bar(0, 1000, width=10).count("▓"), 0)
        self.assertIn("0٪", usage_bar(0, 1000, width=10))
        bar = usage_bar(550, 1000, width=10)
        self.assertEqual(bar.count("▓"), 6)
        self.assertEqual(bar.count("░"), 4)
        self.assertIn("55٪", bar)

    def test_full_and_over_quota_clamp(self):
        from zankode.ui import usage_bar

        self.assertEqual(usage_bar(1000, 1000, width=10), "▓" * 10 + " 100٪")
        self.assertIn("100٪", usage_bar(2000, 1000, width=10))

    def test_unlimited_or_bad_values_return_empty(self):
        from zankode.ui import usage_bar

        self.assertEqual(usage_bar(500, 0), "")
        self.assertEqual(usage_bar("x", 100), "")
        self.assertEqual(usage_bar(None, None), "")


if __name__ == "__main__":
    unittest.main()
