import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from telegram import Bot
from telegram.error import TelegramError

from zankode import config as zconfig
from zankode import notify, services, storage


class AnswerFallbackTest(unittest.IsolatedAsyncioTestCase):
    """A warning must still be visible when the callback was already answered."""

    async def test_rejected_second_answer_falls_back_to_reply(self):
        from telegram.error import BadRequest

        replied = []

        class _Msg:
            async def reply_text(self, text, **kwargs):
                replied.append(text)

        class _Q:
            message = _Msg()

            async def answer(self, text="", show_alert=False):
                raise BadRequest("query is too old")

        await services.answer(_Q(), "کمبود ۵۰,۰۰۰ تومان", True)
        self.assertEqual(replied, ["کمبود ۵۰,۰۰۰ تومان"])

        # An empty ack (router) must not send a chat message on failure.
        await services.answer(_Q())
        self.assertEqual(replied, ["کمبود ۵۰,۰۰۰ تومان"])


class NotifyTargetTest(unittest.IsolatedAsyncioTestCase):
    """A background job only has the Bot, and PTB's ``Bot.bot`` is a User."""

    class _RecordingBot(Bot):
        def __init__(self):
            super().__init__("123456789:AAHfakefakefakefakefakefakefakefakefak")
            # PTB blocks instance attributes; bypass its __setattr__ guard.
            object.__setattr__(self, "sent", [])

        async def send_message(self, chat_id, text=None, **kwargs):
            self.sent.append((chat_id, text, kwargs))
            return object()

    def test_bot_of_returns_the_bot_itself(self):
        bot = self._RecordingBot()
        self.assertIs(notify.bot_of(bot), bot)
        self.assertIs(notify.bot_of(SimpleNamespace(bot=bot)), bot)

    async def test_notify_admins_accepts_a_bare_bot(self):
        bot = self._RecordingBot()
        with mock.patch.object(notify, "admin_ids_with", return_value=[900]):
            sent = await notify.notify_admins(bot, "tickets.reply", "hello")

        self.assertEqual(sent, 1)
        self.assertEqual(bot.sent[0][0], 900)
        self.assertEqual(bot.sent[0][2].get("parse_mode"), "HTML")

    async def test_notify_admins_still_accepts_a_context(self):
        bot = self._RecordingBot()
        with mock.patch.object(notify, "admin_ids_with", return_value=[900]):
            sent = await notify.notify_admins(SimpleNamespace(bot=bot), "tickets.reply", "hi")

        self.assertEqual(sent, 1)
        self.assertEqual(bot.sent[0][0], 900)


class _FakeBot:
    def __init__(self, fail_first=False):
        self.fail_first = fail_first
        self.calls = 0
        self.messages = []
        self.documents = []

    async def _maybe_fail(self):
        self.calls += 1
        if self.fail_first and self.calls == 1:
            raise TelegramError("simulated Telegram failure")

    async def send_message(self, *args, **kwargs):
        await self._maybe_fail()
        self.messages.append((args, kwargs))
        return object()

    async def send_document(self, *args, **kwargs):
        await self._maybe_fail()
        self.documents.append((args, kwargs))
        return object()


class ServiceReliabilityTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._old_db_path = storage.DB_PATH
        # Admin alerts are routed to the configured owner plus any granted role,
        # so a run without ADMIN_USER_ID has nobody to notify.
        self._old_admin_id = storage.ADMIN_USER_ID
        self._old_config_admin_id = zconfig.ADMIN_USER_ID
        storage.ADMIN_USER_ID = 900
        zconfig.ADMIN_USER_ID = 900
        storage.invalidate_role_cache()
        self._tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()

        class User:
            id = 501
            username = "buyer501"
            full_name = "Buyer 501"

        storage.upsert_user(User())
        with storage.db() as conn:
            self.plan = conn.execute("SELECT * FROM plans ORDER BY id LIMIT 1").fetchone()

    async def asyncTearDown(self):
        storage.DB_PATH = self._old_db_path
        storage.ADMIN_USER_ID = self._old_admin_id
        zconfig.ADMIN_USER_ID = self._old_config_admin_id
        storage.invalidate_role_cache()
        self._tmp.cleanup()

    async def test_low_stock_failure_is_retried_instead_of_suppressed(self):
        pid = int(self.plan["id"])
        with self.assertLogs("zankode-vpn", level="WARNING"):
            await services.check_low_stock(_FakeBot(fail_first=True), pid)
        with storage.db() as conn:
            alert = conn.execute(
                "SELECT * FROM stock_alerts WHERE plan_id=?", (pid,)
            ).fetchone()
        self.assertIsNone(alert)

        await services.check_low_stock(_FakeBot(), pid)
        with storage.db() as conn:
            alert = conn.execute(
                "SELECT * FROM stock_alerts WHERE plan_id=?", (pid,)
            ).fetchone()
        self.assertIsNotNone(alert)

    async def test_expiry_marker_is_written_only_after_successful_notification(self):
        oid = storage.create_order(501, self.plan, storage.iran_now(), "test")
        storage.update_status(oid, storage.COMPLETED, completed=True)
        with storage.db() as conn:
            conn.execute(
                "UPDATE orders SET expires_at=?,expired_notified_at=NULL,expiry_warned_at=NULL WHERE id=?",
                (storage.db_dt(storage.iran_now() - timedelta(days=1)), oid),
            )

        with self.assertLogs("zankode-vpn", level="WARNING"):
            await services.process_expiry_notifications(_FakeBot(fail_first=True))
        with storage.db() as conn:
            row = conn.execute(
                "SELECT expired_notified_at FROM orders WHERE id=?", (oid,)
            ).fetchone()
        self.assertIsNone(row["expired_notified_at"])

        await services.process_expiry_notifications(_FakeBot())
        with storage.db() as conn:
            row = conn.execute(
                "SELECT expired_notified_at FROM orders WHERE id=?", (oid,)
            ).fetchone()
        self.assertIsNotNone(row["expired_notified_at"])

    async def test_long_config_uses_single_document_delivery(self):
        oid = storage.create_order(501, self.plan, storage.iran_now(), "test")
        storage.update_status(oid, storage.APPROVED, approved=True)
        bot = _FakeBot()
        config = "x" * 5000
        ok = await services.send_config(
            SimpleNamespace(bot=bot), 501, oid, self.plan["title"], config
        )
        self.assertTrue(ok)
        self.assertEqual(len(bot.documents), 1)
        self.assertEqual(len(bot.messages), 1)  # final confirmation only
        with storage.db() as conn:
            row = conn.execute(
                "SELECT delivered_config FROM orders WHERE id=?", (oid,)
            ).fetchone()
        self.assertEqual(row["delivered_config"], config)

    async def test_failed_config_delivery_does_not_mark_order_delivered(self):
        oid = storage.create_order(501, self.plan, storage.iran_now(), "test")
        storage.update_status(oid, storage.APPROVED, approved=True)
        with self.assertLogs("zankode-vpn", level="ERROR"):
            ok = await services.send_config(
                SimpleNamespace(bot=_FakeBot(fail_first=True)),
                501,
                oid,
                self.plan["title"],
                "vless://example",
            )
        self.assertFalse(ok)
        with storage.db() as conn:
            row = conn.execute(
                "SELECT delivered_config FROM orders WHERE id=?", (oid,)
            ).fetchone()
        self.assertEqual(row["delivered_config"], "vless://example")
        self.assertEqual(storage.get_order(oid)["status"], storage.APPROVED)

    async def test_failed_inventory_delivery_keeps_same_credential_reserved_for_retry(self):
        pid = int(self.plan["id"])
        storage.add_stock(pid, ["vless://reserved-one"])
        oid = storage.create_order(501, self.plan)
        storage.update_status(oid, storage.APPROVED, approved=True)

        first = await services.fulfill_approved_order(
            SimpleNamespace(bot=_FakeBot(fail_first=True)), oid, actor="test"
        )
        self.assertFalse(first)
        order = storage.get_order(oid)
        self.assertEqual(order["status"], storage.APPROVED)
        self.assertEqual(order["delivered_config"], "vless://reserved-one")
        self.assertEqual(int(order["delivery_attempts"]), 1)
        with storage.db() as conn:
            inv = conn.execute("SELECT status,order_id FROM inventory WHERE plan_id=?", (pid,)).fetchone()
        self.assertEqual(inv["status"], "reserved")
        self.assertEqual(int(inv["order_id"]), oid)

        second_bot = _FakeBot()
        second = await services.fulfill_approved_order(
            SimpleNamespace(bot=second_bot), oid, actor="test"
        )
        self.assertTrue(second)
        self.assertEqual(storage.get_order(oid)["status"], storage.COMPLETED)
        self.assertEqual(storage.get_order(oid)["delivered_config"], "vless://reserved-one")
        self.assertEqual(int(storage.get_order(oid)["delivery_attempts"]), 0)
        with storage.db() as conn:
            inv = conn.execute("SELECT status FROM inventory WHERE plan_id=?", (pid,)).fetchone()
        self.assertEqual(inv["status"], "used")


if __name__ == "__main__":
    unittest.main()
