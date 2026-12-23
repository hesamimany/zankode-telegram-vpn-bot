# -*- coding: utf-8 -*-
"""End-to-end wiring of the two payment paths through the real handlers.

The unit tests cover the card table and the crypto core separately; this one
drives the callbacks and the message handler the way Telegram does, because the
failure mode that matters here is a step that is enforced in one door and
forgotten in another (buy, gift, renew, order screen, receipt).
"""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import storage, ui
from zankode.handlers import messages as msg_handlers
from zankode.handlers import user as user_handlers
from zankode.payments import crypto as crypto_pay
from payments_core.chains.base import Transfer
from payments_core.invoices import get_invoice
from payments_core.ledger import apply_transfers
from zankode.utils import LRI, PDI

TEST_TRON_XPUB = (
    "xpub6D1AabNHCupeiLM65ZR9UStMhJ1vCpyV4XbZdyhMZBiJXALQtmn9p42VTQckoHVn8WNqS7dqn"
    "JokZHAHcHGoaQgmv8D45oNUKx6DZMNZBCd"
)
GOOD_CARD = "6037991155442233"
PAYER_CARD = "6104337812345674"


def _strip(value):
    return str(value).replace(LRI, "").replace(PDI, "")


class _User:
    def __init__(self, uid):
        self.id = uid
        self.username = f"u{uid}"
        self.full_name = f"User {uid}"
        self.first_name = f"User {uid}"
        self.last_name = ""


class _Query:
    def __init__(self, uid, data):
        self.from_user = _User(uid)
        self.data = data
        self.message = SimpleNamespace()


class _Message:
    def __init__(self, text=None, photo=None):
        self.text = text
        self.photo = photo
        self.replies = []

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)
        return SimpleNamespace(message_id=len(self.replies))


class _Update:
    def __init__(self, uid, text=None):
        self.effective_user = _User(uid)
        self.effective_message = _Message(text=text)
        self.effective_chat = SimpleNamespace(id=uid, type="private")


class PaymentFlowTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = storage.DB_PATH
        self.old_env = {k: os.environ.get(k) for k in (
            "PAYMENTS_DB_URL", "PAYMENTS_TRON_XPUB",
        )}
        storage.DB_PATH = Path(self.tmp.name) / "config_shop.db"
        storage.init_db()
        os.environ["PAYMENTS_DB_URL"] = f"sqlite:///{Path(self.tmp.name) / 'payments.db'}"
        os.environ["PAYMENTS_TRON_XPUB"] = TEST_TRON_XPUB
        crypto_pay.reset_state()

        self.uid = 900
        storage.upsert_user(_User(self.uid))
        stamp = storage.now()
        with storage.db() as c:
            self.pid = int(c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,stock_limit,is_active,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,0,1,?,?)",
                ("flow plan", 250_000, "", 30, "inventory", "", 0, 1, stamp, stamp),
            ).lastrowid)

        from zankode.payments import cards
        self.cards = cards
        cards.add_card(GOOD_CARD, "فروشگاه", bank="بانک ملی")

    async def asyncTearDown(self):
        crypto_pay.reset_state()
        storage.DB_PATH = self.old_db
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def _context(self):
        return SimpleNamespace(bot=AsyncMock(), application=SimpleNamespace(bot_data={}))

    async def _callback(self, data):
        q = _Query(self.uid, data)
        answer = AsyncMock()
        edit = AsyncMock()
        with patch.object(user_handlers, "answer", answer), \
                patch.object(user_handlers, "edit", edit), \
                patch.object(user_handlers, "time_ir_now",
                             AsyncMock(return_value=(storage.iran_now(), "test"))):
            await user_handlers.user_callback(q, self._context(), data)
        return answer, edit

    async def _send_text(self, text):
        update = _Update(self.uid, text=text)
        with patch.object(msg_handlers, "rate_limit", lambda *a, **k: False), \
                patch.object(msg_handlers, "access_ok", AsyncMock(return_value=True)):
            await msg_handlers.messages(update, self._context())
        return update.effective_message

    def _edited_text(self, edit):
        # edit(q, text, keyboard)
        return _strip(edit.await_args.args[1])

    # -- card-to-card ---------------------------------------------------

    async def test_purchase_asks_for_the_payer_card_before_the_invoice(self):
        answer, edit = await self._callback(f"u:buy:{self.pid}")

        text = self._edited_text(edit)
        self.assertIn("شماره کارتی که با آن پرداخت می‌کنید", text)
        self.assertNotIn("شماره کارت جهت واریز", text)

        oid = storage.user_orders(self.uid)[0]["id"]
        self.assertIsNone(storage.get_order(oid)["payer_card"])
        action = storage.get_action(self.uid)
        self.assertEqual(action["action"], "payer_card")
        self.assertEqual(action["payload"], str(oid))

    async def test_valid_payer_card_reveals_the_invoice_with_the_destination_card(self):
        await self._callback(f"u:buy:{self.pid}")
        oid = storage.user_orders(self.uid)[0]["id"]

        message = await self._send_text("۶۱۰۴ ۳۳۷۸ ۱۲۳۴ ۵۶۷۴")
        text = _strip(message.replies[-1])

        self.assertIn("شماره کارت جهت واریز", text)
        self.assertIn("6037 9911 5544 2233", text)
        self.assertIn("6104 33** **** 5674", text)
        self.assertIn("250,000", text)

        order = storage.get_order(oid)
        self.assertEqual(order["payer_card"], PAYER_CARD)
        self.assertEqual(order["payer_card_bank"], "بانک ملت")
        self.assertIsNone(storage.get_action(self.uid))

    async def test_bad_payer_card_keeps_the_flow_open_for_a_retry(self):
        await self._callback(f"u:buy:{self.pid}")
        oid = storage.user_orders(self.uid)[0]["id"]

        message = await self._send_text("1234")
        self.assertIn("۱۶ رقم", _strip(message.replies[-1]))
        self.assertEqual(storage.get_action(self.uid)["action"], "payer_card")
        self.assertIsNone(storage.get_order(oid)["payer_card"])

        message = await self._send_text(PAYER_CARD)
        self.assertIn("شماره کارت جهت واریز", _strip(message.replies[-1]))
        self.assertEqual(storage.get_order(oid)["payer_card"], PAYER_CARD)

    async def test_receipt_button_cannot_bypass_the_payer_card_step(self):
        await self._callback(f"u:buy:{self.pid}")
        oid = storage.user_orders(self.uid)[0]["id"]

        answer, edit = await self._callback(f"u:receipt:{oid}")

        self.assertIn("شماره کارتی که با آن پرداخت می‌کنید", self._edited_text(edit))
        self.assertEqual(storage.get_action(self.uid)["action"], "payer_card")

    async def test_order_screen_offers_continue_payment(self):
        await self._callback(f"u:buy:{self.pid}")
        oid = storage.user_orders(self.uid)[0]["id"]
        await self._send_text(PAYER_CARD)

        answer, edit = await self._callback(f"u:order:{oid}")
        _, _, keyboard = edit.await_args.args
        labels = [b.text for row in keyboard.inline_keyboard for b in row]
        self.assertTrue(any("ادامه پرداخت" in label for label in labels), labels)

    # -- wallet ------------------------------------------------------------

    async def test_payer_card_prompt_offers_wallet_payment(self):
        answer, edit = await self._callback(f"u:buy:{self.pid}")
        _, _, keyboard = edit.await_args.args
        labels = [b.text for row in keyboard.inline_keyboard for b in row]
        callbacks = [b.callback_data for row in keyboard.inline_keyboard for b in row]
        self.assertTrue(any("پرداخت از کیف پول" in label for label in labels), labels)
        oid = storage.user_orders(self.uid)[0]["id"]
        self.assertIn(f"u:walletpay:{oid}", callbacks)

    async def test_payment_page_always_shows_wallet_button_and_balance(self):
        await self._callback(f"u:buy:{self.pid}")
        oid = int(storage.user_orders(self.uid)[0]["id"])
        await self._send_text(PAYER_CARD)

        keyboard = ui.payment_kb(oid)
        labels = [b.text for row in keyboard.inline_keyboard for b in row]
        self.assertTrue(any("پرداخت از کیف پول" in label for label in labels), labels)
        self.assertIn("موجودی کیف پول", _strip(ui.payment_text(storage.get_order(oid))))

    async def test_wallet_payment_works_without_a_payer_card(self):
        await self._callback(f"u:buy:{self.pid}")
        oid = int(storage.user_orders(self.uid)[0]["id"])
        storage.change_wallet(self.uid, 250_000, "admin_adjust", note="test")

        answer, edit = await self._callback(f"u:walletpay:{oid}")

        order = storage.get_order(oid)
        self.assertEqual(order["status"], storage.APPROVED)
        self.assertEqual(storage.wallet_balance(self.uid), 0)
        self.assertIsNone(storage.get_action(self.uid))
        self.assertIn("پرداخت از کیف پول انجام شد", _strip(edit.await_args.args[1]))

    async def test_wallet_payment_with_short_balance_reports_the_shortfall(self):
        await self._callback(f"u:buy:{self.pid}")
        oid = int(storage.user_orders(self.uid)[0]["id"])
        storage.change_wallet(self.uid, 100_000, "admin_adjust", note="test")

        answer, edit = await self._callback(f"u:walletpay:{oid}")

        self.assertEqual(storage.get_order(oid)["status"], storage.AWAIT_RECEIPT)
        self.assertEqual(storage.wallet_balance(self.uid), 100_000)
        alert = " ".join(str(a) for a in answer.await_args.args if isinstance(a, str))
        self.assertIn("کمبود", alert)
        self.assertIn("کمبود", self._edited_text(edit))

    # -- crypto ---------------------------------------------------------

    async def _enable_crypto(self):
        storage.set_setting("crypto_enabled", "1")
        storage.set_setting("crypto_chains", "tron")
        storage.set_setting("crypto_usdt_toman", "100000")
        crypto_pay.reset_state()
        created, error = crypto_pay.seed_address_pool("tron", 5)
        self.assertEqual(error, "")
        self.assertGreater(created, 0)

    async def _order_with_payer_card(self):
        await self._callback(f"u:buy:{self.pid}")
        oid = int(storage.user_orders(self.uid)[0]["id"])
        await self._send_text(PAYER_CARD)
        return oid

    async def test_crypto_is_not_offered_until_it_is_enabled(self):
        await self._callback(f"u:buy:{self.pid}")
        oid = storage.user_orders(self.uid)[0]["id"]
        await self._send_text(PAYER_CARD)

        answer, edit = await self._callback(f"u:order:{oid}")
        _, _, keyboard = edit.await_args.args
        labels = [b.text for row in keyboard.inline_keyboard for b in row]
        self.assertFalse(any("ارز دیجیتال" in label for label in labels), labels)

    async def test_chain_selection_creates_a_bound_invoice(self):
        await self._enable_crypto()
        oid = await self._order_with_payer_card()

        answer, edit = await self._callback(f"u:paymethod:{oid}")
        self.assertIn("ارز دیجیتال", self._edited_text(edit))
        _, _, keyboard = edit.await_args.args
        labels = [b.text for row in keyboard.inline_keyboard for b in row]
        self.assertTrue(any("Tron" in label for label in labels), labels)

        answer, edit = await self._callback(f"u:cryptochain:{oid}:tron")
        text = self._edited_text(edit)
        order = storage.get_order(oid)
        self.assertEqual(order["payment_method"], "crypto")
        self.assertIn(order["crypto_address"], text)
        self.assertIn("2.5 USDT", text)
        self.assertIn("Tron", text)

    async def test_sending_a_receipt_switches_the_order_back_to_card(self):
        await self._enable_crypto()
        oid = await self._order_with_payer_card()
        await self._callback(f"u:cryptochain:{oid}:tron")
        self.assertEqual(storage.get_order(oid)["payment_method"], "crypto")

        answer, edit = await self._callback(f"u:receipt:{oid}")
        text = self._edited_text(edit)
        self.assertIn("شماره کارت جهت واریز", text)
        self.assertIn("6037 9911 5544 2233", text)

        order = storage.get_order(oid)
        self.assertEqual(order["payment_method"], "card")
        self.assertEqual(storage.get_action(self.uid)["action"], "receipt")

    async def test_check_payment_settles_a_confirmed_transfer(self):
        await self._enable_crypto()
        oid = await self._order_with_payer_card()
        await self._callback(f"u:cryptochain:{oid}:tron")
        order = storage.get_order(oid)

        settings = crypto_pay.build_settings()
        with crypto_pay._session_factory()() as session:
            invoice = get_invoice(session, order["crypto_invoice_id"])
            apply_transfers(session, settings, invoice, [Transfer(
                chain="tron", tx_id="tx-flow", log_index=0,
                from_address="TFrom0000000000000000000000000000",
                to_address=order["crypto_address"],
                amount_atoms=int(order["crypto_expected_atoms"]),
                block_number=500, block_hash="", confirmations=25,
            )])

        with patch.object(crypto_pay, "run_pass", lambda: {}):
            answer, edit = await self._callback(f"u:cryptocheck:{oid}")

        order = storage.get_order(oid)
        self.assertEqual(order["status"], storage.APPROVED)
        self.assertIn("تأیید شد", self._edited_text(edit))


if __name__ == "__main__":
    unittest.main()
