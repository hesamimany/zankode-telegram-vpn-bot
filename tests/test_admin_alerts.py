# -*- coding: utf-8 -*-
"""Admin work cards: every copy is retired, and stale presses say who acted.

A receipt/top-up/ticket card is fanned out as one message per admin. Before this
existed, resolving one action only edited the presser's own copy: the other
admins kept a live ✅ button and their press answered with a bare
"قبلاً بررسی شده".
"""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from zankode import notify, services, storage
from zankode.handlers import admin as admin_handlers


class _RecorderBot:
    """Fake bot that keeps the messages it would have sent."""

    def __init__(self):
        self.sent = []          # (chat_id, text, kwargs)
        self.photos = []        # (chat_id, file_id, kwargs)
        self.copies = []        # (chat_id, from_chat_id, message_id)
        self.edits = []         # (chat_id, message_id, reply_markup)
        self.next_id = 500

    def _message(self, chat_id, photo=False):
        self.next_id += 1
        return SimpleNamespace(
            message_id=self.next_id,
            chat=SimpleNamespace(id=chat_id),
            photo=[object()] if photo else None,
        )

    async def send_message(self, chat_id, text=None, **kwargs):
        self.sent.append((chat_id, text, kwargs))
        return self._message(chat_id)

    async def send_photo(self, chat_id, file_id, **kwargs):
        self.photos.append((chat_id, file_id, kwargs))
        return self._message(chat_id, photo=True)

    async def copy_message(self, chat_id, from_chat_id, message_id):
        self.copies.append((chat_id, from_chat_id, message_id))
        return self._message(chat_id, photo=True)

    async def edit_message_reply_markup(self, chat_id, message_id, reply_markup):
        self.edits.append((chat_id, message_id, reply_markup))
        return True


class AdminAlertTest(unittest.IsolatedAsyncioTestCase):
    ADMINS = (901, 902)

    async def asyncSetUp(self):
        self._old_db_path = storage.DB_PATH
        self._old_admin_id = storage.ADMIN_USER_ID
        storage.ADMIN_USER_ID = self.ADMINS[0]
        storage.invalidate_role_cache()
        self._tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        for uid in self.ADMINS:
            storage.upsert_user(SimpleNamespace(
                id=uid, username=f"a{uid}", full_name=f"Admin {uid}", first_name="A"
            ))
        storage.upsert_user(SimpleNamespace(
            id=501, username="buyer", full_name="Buyer", first_name="B"
        ))
        self.bot = _RecorderBot()

    async def asyncTearDown(self):
        storage.DB_PATH = self._old_db_path
        storage.ADMIN_USER_ID = self._old_admin_id
        storage.invalidate_role_cache()
        self._tmp.cleanup()

    # -- fan-out bookkeeping ---------------------------------------------
    async def test_a_card_is_recorded_per_admin(self):
        with mock.patch.object(notify, "admin_ids_with", return_value=list(self.ADMINS)):
            sent = await notify.notify_admins_photo(
                self.bot, "receipts.review", "file-1", "caption",
                kind="receipt", entity_id=42,
            )

        self.assertEqual(sent, 2)
        rows = storage.unresolved_admin_alerts("receipt", 42)
        self.assertEqual([int(r["admin_id"]) for r in rows], list(self.ADMINS))
        self.assertEqual([int(r["message_id"]) for r in rows],
                         [mid for mid in (501, 502)])

    async def test_a_plain_alert_records_nothing(self):
        with mock.patch.object(notify, "admin_ids_with", return_value=list(self.ADMINS)):
            await notify.notify_admins(self.bot, "stock.low", "low stock")

        self.assertEqual(storage.unresolved_admin_alerts("receipt", 42), [])

    # -- resolution -------------------------------------------------------
    async def _seed_card(self, kind="receipt", entity_id=42):
        with mock.patch.object(notify, "admin_ids_with", return_value=list(self.ADMINS)):
            await notify.notify_admins_photo(
                self.bot, "receipts.review", "file-1", "caption",
                kind=kind, entity_id=entity_id,
            )
        rows = storage.unresolved_admin_alerts(kind, entity_id)
        self.assertEqual(len(rows), 2)
        return rows

    async def test_resolution_retires_every_copy_and_tells_the_others(self):
        rows = await self._seed_card()

        resolved = await notify.resolve_admin_alerts(
            self.bot, "receipt", 42, actor=self.ADMINS[0],
            verdict="سفارش #42 تأیید شد",
        )

        self.assertEqual(resolved, 2)
        self.assertEqual(storage.unresolved_admin_alerts("receipt", 42), [])
        # every copy lost its keyboard
        self.assertEqual(len(self.bot.edits), 2)
        self.assertTrue(all(edit[2] is None for edit in self.bot.edits))
        # only the other admin was notified
        notified = [chat for chat, _, _ in self.bot.sent if chat in self.ADMINS]
        self.assertEqual(notified, [self.ADMINS[1]])
        self.assertIn("تأیید شد", self.bot.sent[0][1])
        self.assertIn("Admin 901", self.bot.sent[0][1])

    async def test_resolution_is_idempotent(self):
        await self._seed_card()
        await notify.resolve_admin_alerts(self.bot, "receipt", 42, actor=self.ADMINS[0])
        before = len(self.bot.sent)

        again = await notify.resolve_admin_alerts(
            self.bot, "receipt", 42, actor=self.ADMINS[1]
        )
        self.assertEqual(again, 0)
        self.assertEqual(len(self.bot.sent), before)

    async def test_stale_press_answers_with_who_and_when(self):
        self.assertEqual(notify.stale_alert_text("receipt", 42), "")
        await self._seed_card()
        await notify.resolve_admin_alerts(
            self.bot, "receipt", 42, actor=self.ADMINS[0], verdict="تأیید شد"
        )

        text = notify.stale_alert_text("receipt", 42)
        self.assertIn("قبلاً بررسی شده", text)
        self.assertIn("Admin 901", text)

    # -- receipt approval, end to end -------------------------------------
    def _awaiting_order(self) -> int:
        with storage.db() as c:
            plan = c.execute("SELECT * FROM plans ORDER BY price LIMIT 1").fetchone()
        oid = storage.create_order(501, plan)
        storage.update_status(oid, storage.AWAIT_RECEIPT)
        with storage.db() as c:
            c.execute(
                "UPDATE orders SET status=?,receipt_file_id=? WHERE id=?",
                (storage.AWAIT_ADMIN, "receipt-file", oid),
            )
        return oid

    async def test_second_admin_gets_the_true_reason(self):
        oid = self._awaiting_order()
        await self._seed_card("receipt", oid)

        q = SimpleNamespace(
            from_user=SimpleNamespace(id=self.ADMINS[0]),
            message=SimpleNamespace(),
            edit_message_reply_markup=mock.AsyncMock(),
        )
        answers = []

        async def fake_answer(query, text="", alert=False):
            answers.append((text, alert))

        with mock.patch.object(admin_handlers, "answer", fake_answer), \
             mock.patch.object(admin_handlers, "fulfill_approved_order",
                               mock.AsyncMock(return_value=False)), \
             mock.patch.object(admin_handlers, "notify_referral_qualified",
                               mock.AsyncMock()), \
             mock.patch.object(notify, "admin_ids_with", return_value=list(self.ADMINS)):
            await admin_handlers.approve(q, SimpleNamespace(bot=self.bot), oid)
            second = SimpleNamespace(
                from_user=SimpleNamespace(id=self.ADMINS[1]),
                message=SimpleNamespace(),
                edit_message_reply_markup=mock.AsyncMock(),
            )
            await admin_handlers.approve(second, SimpleNamespace(bot=self.bot), oid)

        self.assertEqual(storage.unresolved_admin_alerts("receipt", oid), [])
        stale = answers[-1][0]
        self.assertIn("قبلاً بررسی شده", stale)
        self.assertIn("Admin 901", stale)

    # -- tickets ----------------------------------------------------------
    async def test_first_answer_takes_the_ticket_and_retires_the_card(self):
        storage.upsert_user(SimpleNamespace(
            id=901, username="a901", full_name="Admin 901", first_name="A"
        ))
        tid = storage.create_ticket(501, category="other", subject="help")
        await self._seed_card("ticket", tid)

        ok = await services.send_ticket_reply(
            SimpleNamespace(bot=self.bot), tid, actor=901, text="answer"
        )

        self.assertTrue(ok)
        ticket = storage.get_ticket(tid)
        self.assertEqual(int(ticket["assigned_to"]), 901)
        self.assertEqual(storage.unresolved_admin_alerts("ticket", tid), [])
        edits = [e for e in self.bot.edits]
        self.assertTrue(edits)
        # The other admin's resolution note names the actor once, plus enough
        # context to know which ticket was answered and what it said.
        notes = [text for chat, text, _ in self.bot.sent if chat == 902]
        self.assertEqual(len(notes), 1)
        note = notes[0]
        self.assertEqual(note.count("👤"), 1, note)
        self.assertIn("Admin 901", note)
        self.assertIn("Buyer", note)
        self.assertIn("501", note)
        self.assertIn("answer", note)
        self.assertNotIn("👤 Admin 901 • \n", note)


if __name__ == "__main__":
    unittest.main()