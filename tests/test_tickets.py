# -*- coding: utf-8 -*-
"""Support tickets as a persisted conversation.

The point of this suite is the promise the feature makes: both sides can read
the same thread back, the counters that drive the badges are the counters the
handlers write, and the SLA jobs touch each ticket once per state. A ticket that
forgets its own history is the failure this replaces.
"""

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import config as zconfig
from zankode import roles, services, storage, ui
from zankode.handlers import messages as msg_handlers
from zankode.handlers import user as user_handlers

OWNER_ID = 7001
SUPPORT_ID = 7002
USER_ID = 7100
OTHER_ID = 7101


class _User:
    def __init__(self, uid, name=None):
        self.id = uid
        self.username = f"u{uid}"
        self.full_name = name or f"User {uid}"
        self.first_name = name or f"User {uid}"
        self.last_name = ""


class _Message:
    def __init__(self, text=None, photo=None, caption=None):
        self.text = text
        self.photo = photo
        self.caption = caption
        self.message_id = 4321
        self.chat_id = 1
        self.replies = []

    async def reply_text(self, text, **kwargs):
        self.replies.append((text, kwargs.get("reply_markup")))
        return SimpleNamespace(message_id=len(self.replies))


class _Query:
    def __init__(self, uid, data):
        self.from_user = _User(uid)
        self.data = data
        self.message = SimpleNamespace(chat=SimpleNamespace(type="private"))


class _Update:
    def __init__(self, uid, text=None, photo=None, caption=None):
        self.effective_user = _User(uid)
        self.effective_message = _Message(text=text, photo=photo, caption=caption)
        self.effective_chat = SimpleNamespace(id=uid, type="private")

    def get_bot(self):
        return None


class _FakeBot:
    def __init__(self, fail: bool = False):
        self.sent = []
        self.copies = []
        self.reactions = []
        self.fail = fail

    async def send_message(self, chat_id, text, **kwargs):
        if self.fail:
            from telegram.error import TelegramError
            raise TelegramError("simulated")
        self.sent.append((chat_id, text, kwargs.get("reply_markup")))
        return SimpleNamespace(message_id=len(self.sent))

    async def copy_message(self, **kwargs):
        self.copies.append(kwargs)
        return SimpleNamespace(message_id=1)

    async def set_message_reaction(self, **kwargs):
        self.reactions.append(kwargs)
        return True


class _TicketTestBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = storage.DB_PATH
        self.old_storage_admin = storage.ADMIN_USER_ID
        self.old_config_admin = zconfig.ADMIN_USER_ID
        storage.DB_PATH = Path(self.tmp.name) / "config_shop.db"
        storage.ADMIN_USER_ID = OWNER_ID
        zconfig.ADMIN_USER_ID = OWNER_ID
        storage.init_db()
        storage.invalidate_role_cache()
        for uid, name in ((OWNER_ID, "Owner"), (SUPPORT_ID, "Support"),
                          (USER_ID, "Buyer"), (OTHER_ID, "Other")):
            storage.upsert_user(_User(uid, name))
        storage.grant_admin(SUPPORT_ID, storage.ROLE_SUPPORT, actor=OWNER_ID)

    def tearDown(self):
        storage.invalidate_role_cache()
        storage.DB_PATH = self.old_db
        storage.ADMIN_USER_ID = self.old_storage_admin
        zconfig.ADMIN_USER_ID = self.old_config_admin
        self.tmp.cleanup()

    def context(self, bot=None):
        return SimpleNamespace(bot=bot or _FakeBot(), application=SimpleNamespace(bot_data={}))

    def backdate(self, tid, *, created=None, updated=None):
        stamp_updates = {}
        if created is not None:
            stamp_updates["created_at"] = created
        if updated is not None:
            stamp_updates["updated_at"] = updated
        sets = ",".join(f"{k}=?" for k in stamp_updates)
        with storage.db() as c:
            c.execute(f"UPDATE tickets SET {sets} WHERE id=?", tuple(stamp_updates.values()) + (tid,))


class TicketStorageTests(_TicketTestBase):
    def test_open_ticket_is_reused_and_category_adopted(self):
        first = storage.create_ticket(USER_ID)
        again = storage.create_ticket(USER_ID, "billing")
        self.assertEqual(first, again)
        self.assertEqual(storage.get_ticket(first)["category"], "billing")

    def test_second_user_gets_its_own_ticket(self):
        a = storage.create_ticket(USER_ID, "order")
        b = storage.create_ticket(OTHER_ID, "order")
        self.assertNotEqual(a, b)

    def test_inbound_message_increments_admin_unread_only(self):
        tid = storage.create_ticket(USER_ID, "config")
        mid, raised = storage.add_ticket_message(
            tid, sender_id=USER_ID, direction="in", body="سلام", tg_message_id=55
        )
        self.assertTrue(mid)
        self.assertFalse(raised)
        t = storage.get_ticket(tid)
        self.assertEqual(int(t["unread_admin"]), 1)
        self.assertEqual(int(t["unread_user"]), 0)
        self.assertEqual(storage.ticket_unread_for_user(USER_ID), 0)

    def test_reply_sets_first_response_and_user_unread(self):
        tid = storage.create_ticket(USER_ID, "config")
        storage.add_ticket_message(tid, sender_id=USER_ID, direction="in", body="قطع شده")
        storage.add_ticket_message(tid, sender_id=SUPPORT_ID, direction="out", body="بررسی می‌کنم")
        t = storage.get_ticket(tid)
        self.assertTrue(t["first_response_at"])
        self.assertEqual(int(t["unread_user"]), 1)
        self.assertEqual(storage.ticket_unread_for_user(USER_ID), 1)

    def test_urgent_wording_raises_priority_once(self):
        tid = storage.create_ticket(USER_ID, "technical")
        _, raised = storage.add_ticket_message(
            tid, sender_id=USER_ID, direction="in", body="کانفیگم قطعی داره"
        )
        self.assertTrue(raised)
        _, raised_again = storage.add_ticket_message(
            tid, sender_id=USER_ID, direction="in", body="هنوز قطعی"
        )
        self.assertFalse(raised_again, "priority must only be raised once")
        self.assertEqual(storage.get_ticket(tid)["priority"], "high")

    def test_notes_are_stored_but_never_shown_to_the_user(self):
        tid = storage.create_ticket(USER_ID, "other")
        storage.add_ticket_message(tid, sender_id=SUPPORT_ID, direction="note", body="مشتری سابقه دارد")
        storage.add_ticket_message(tid, sender_id=USER_ID, direction="in", body="سوال")
        visible = storage.ticket_messages(tid, 10)
        self.assertEqual([m["direction"] for m in visible], ["in"])
        everything = storage.ticket_messages(tid, 10, include_notes=True)
        self.assertEqual(len(everything), 2)

    def test_seen_clears_the_counter_and_stamps_messages(self):
        tid = storage.create_ticket(USER_ID, "other")
        storage.add_ticket_message(tid, sender_id=USER_ID, direction="in", body="سلام")
        self.assertEqual(storage.ticket_unread_admin_total(), 1)
        storage.mark_ticket_seen(tid, "admin")
        self.assertEqual(storage.ticket_unread_admin_total(), 0)
        row = [m for m in storage.ticket_messages(tid, 5) if m["direction"] == "in"][0]
        self.assertTrue(row["seen_at"])

    def test_transcript_is_oldest_first(self):
        tid = storage.create_ticket(USER_ID, "other")
        for body in ("یک", "دو", "سه"):
            storage.add_ticket_message(tid, sender_id=USER_ID, direction="in", body=body)
        bodies = [m["body"] for m in storage.ticket_messages(tid, 2)]
        self.assertEqual(bodies, ["دو", "سه"])

    def test_close_and_reopen_keep_the_history(self):
        tid = storage.create_ticket(USER_ID, "other")
        storage.add_ticket_message(tid, sender_id=USER_ID, direction="in", body="سوال")
        self.assertTrue(storage.close_ticket(tid, SUPPORT_ID))
        self.assertFalse(storage.close_ticket(tid, SUPPORT_ID))
        closed = storage.get_ticket(tid)
        self.assertEqual(closed["status"], "closed")
        self.assertEqual(int(closed["closed_by"]), SUPPORT_ID)
        self.assertTrue(storage.reopen_ticket(tid))
        self.assertEqual(storage.get_ticket(tid)["status"], "open")
        self.assertEqual(len(storage.ticket_messages(tid, 10)), 1)

    def test_rating_is_clamped_and_counted(self):
        tid = storage.create_ticket(USER_ID, "other")
        storage.close_ticket(tid, SUPPORT_ID)
        self.assertTrue(storage.rate_ticket(tid, 9))
        self.assertEqual(int(storage.get_ticket(tid)["rating"]), 5)
        storage.rate_ticket(tid, 3, "خیلی طول کشید")
        t = storage.get_ticket(tid)
        self.assertEqual(int(t["rating"]), 3)
        self.assertEqual(t["rating_comment"], "خیلی طول کشید")
        stats = storage.ticket_stats()
        self.assertEqual(stats["rated"], 1)
        self.assertEqual(stats["avg_rating"], 3.0)

    def test_list_filters_by_status_and_category(self):
        a = storage.create_ticket(USER_ID, "billing")
        other = storage.create_ticket(OTHER_ID, "technical")
        storage.close_ticket(a, SUPPORT_ID)
        self.assertEqual([int(t["id"]) for t in storage.list_tickets(0)], [other])
        closed = storage.list_tickets(0, status="closed")
        self.assertEqual([int(t["id"]) for t in closed], [a])
        tech = storage.list_tickets(0, category="technical")
        self.assertEqual([int(t["id"]) for t in tech], [other])

    def test_unread_ticket_sorts_first(self):
        first = storage.create_ticket(USER_ID, "other")
        second = storage.create_ticket(OTHER_ID, "other")
        storage.add_ticket_message(first, sender_id=USER_ID, direction="in", body="قدیمی")
        # second is newer, but first has an unread inbound message
        rows = storage.list_tickets(0)
        self.assertEqual(int(rows[0]["id"]), first)
        self.assertNotEqual(int(rows[0]["id"]), second)

    def test_search_by_ticket_number_user_and_name(self):
        tid = storage.create_ticket(USER_ID, "other")
        storage.add_ticket_message(tid, sender_id=USER_ID, direction="in", body="سلام")
        self.assertEqual([int(t["id"]) for t in storage.search_tickets(str(tid))], [tid])
        self.assertEqual([int(t["id"]) for t in storage.search_tickets(str(USER_ID))], [tid])
        self.assertEqual([int(t["id"]) for t in storage.search_tickets("Buyer")], [tid])
        self.assertEqual(storage.search_tickets("هیچ‌کس"), [])

    def test_quick_replies_can_be_overridden(self):
        self.assertEqual(storage.ticket_quick_replies()[0][0], "در حال بررسی")
        storage.set_setting("ticket_quick_replies", "سلام::در خدمتم||پیگیری::بررسی می‌کنم")
        replies = storage.ticket_quick_replies()
        self.assertEqual([label for label, _ in replies], ["سلام", "پیگیری"])


class TicketRenderTests(_TicketTestBase):
    def test_transcript_shows_both_sides_and_escapes_user_text(self):
        tid = storage.create_ticket(USER_ID, "billing")
        storage.add_ticket_message(tid, sender_id=USER_ID, direction="in", body="<script>x</script>")
        storage.add_ticket_message(tid, sender_id=SUPPORT_ID, direction="out", body="در حال بررسی")
        text = ui.ticket_transcript_text(
            storage.get_ticket(tid), storage.ticket_messages(tid, 10)
        )
        self.assertIn("&lt;script&gt;", text)
        self.assertIn("شما", text)
        self.assertIn("پشتیبانی", text)
        self.assertIn("مالی و پرداخت", text)
        self.assertNotIn("<script>", text)

    def test_thread_keyboard_offers_close_while_open_and_reopen_when_closed(self):
        tid = storage.create_ticket(USER_ID, "other")
        callbacks = [
            b.callback_data
            for row in ui.ticket_thread_kb(storage.get_ticket(tid)).inline_keyboard
            for b in row
        ]
        self.assertIn(f"u:tclose:{tid}", callbacks)
        storage.close_ticket(tid, SUPPORT_ID)
        callbacks = [
            b.callback_data
            for row in ui.ticket_thread_kb(storage.get_ticket(tid)).inline_keyboard
            for b in row
        ]
        self.assertIn(f"u:treopen:{tid}", callbacks)
        self.assertNotIn(f"u:tclose:{tid}", callbacks)

    def test_main_menu_badges_unread_replies(self):
        tid = storage.create_ticket(USER_ID, "other")
        storage.add_ticket_message(tid, sender_id=SUPPORT_ID, direction="out", body="پاسخ")
        labels = [b.text for row in ui.main_kb(USER_ID).inline_keyboard for b in row]
        self.assertTrue(any("(1)" in label for label in labels), labels)

    def test_capability_map_covers_every_ticket_callback(self):
        for data in (
            "a:tickets:0", "a:tclosed:0", "a:tcat:open:billing:0", "a:ticket:5",
            "a:treply:5", "a:tq:5", "a:tq:5:1", "a:tassign:5", "a:tnote:5",
            "a:tclose:5", "a:treopen:5", "a:tsearch",
        ):
            self.assertTrue(roles.can(SUPPORT_ID, data), data)
        for action in ("ticket_reply", "ticket_note", "ticket_search"):
            self.assertTrue(roles.can_action(SUPPORT_ID, action), action)


class TicketFlowTests(_TicketTestBase):
    async def _user_callback(self, data, uid=USER_ID):
        q = _Query(uid, data)
        context = self.context()
        answer = AsyncMock()
        edit = AsyncMock()
        with patch.object(user_handlers, "answer", answer), \
                patch.object(user_handlers, "edit", edit):
            await user_handlers.user_callback(q, context, data)
        return edit

    async def test_support_without_ticket_offers_categories(self):
        edit = await self._user_callback("u:support")
        self.assertIsNone(storage.open_ticket_for_user(USER_ID))
        text, markup = edit.await_args.args[1], edit.await_args.args[2]
        callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
        self.assertIn("u:tnew:billing", callbacks)

    async def test_new_ticket_stages_a_conversation(self):
        await self._user_callback("u:tnew:technical")
        t = storage.open_ticket_for_user(USER_ID)
        self.assertIsNotNone(t)
        self.assertEqual(t["category"], "technical")
        action = storage.get_action(USER_ID)
        self.assertEqual(action["action"], "support")
        self.assertEqual(action["payload"], str(t["id"]))

    async def test_message_keeps_the_session_and_notifies_support(self):
        tid = storage.create_ticket(USER_ID, "config")
        storage.set_action(USER_ID, "support", str(tid))
        bot = _FakeBot()
        context = self.context(bot)
        update = _Update(USER_ID, text="کانفیگم وصل نمی‌شود")
        await msg_handlers.messages(update, context)

        messages = storage.ticket_messages(tid, 10)
        self.assertEqual([m["direction"] for m in messages], ["in"])
        self.assertEqual(messages[0]["tg_message_id"], 4321)
        # Multi-turn: the retry shows the action is still staged.
        self.assertEqual(storage.get_action(USER_ID)["action"], "support")
        self.assertEqual(int(storage.get_ticket(tid)["unread_admin"]), 1)
        recipients = {chat for chat, _text, _kb in bot.sent}
        self.assertIn(OWNER_ID, recipients)
        self.assertIn(SUPPORT_ID, recipients)
        self.assertTrue(bot.copies, "the raw message must be copied to support")

    async def test_photo_message_is_stored_with_its_file_id(self):
        tid = storage.create_ticket(USER_ID, "billing")
        storage.set_action(USER_ID, "support", str(tid))
        photo = [SimpleNamespace(file_id="FILE123")]
        await msg_handlers.messages(_Update(USER_ID, photo=photo), self.context())
        row = storage.ticket_messages(tid, 5)[0]
        self.assertEqual(row["kind"], "photo")
        self.assertEqual(row["file_id"], "FILE123")

    async def test_thread_view_clears_user_unread(self):
        tid = storage.create_ticket(USER_ID, "other")
        storage.add_ticket_message(tid, sender_id=SUPPORT_ID, direction="out", body="پاسخ")
        self.assertEqual(storage.ticket_unread_for_user(USER_ID), 1)
        edit = await self._user_callback(f"u:ticket:{tid}")
        self.assertEqual(storage.ticket_unread_for_user(USER_ID), 0)
        text = edit.await_args.args[1]
        self.assertIn("پاسخ", text)

    async def test_user_can_close_and_rate(self):
        tid = storage.create_ticket(USER_ID, "other")
        storage.add_ticket_message(tid, sender_id=USER_ID, direction="in", body="سوال")
        await self._user_callback(f"u:tclose:{tid}")
        self.assertEqual(storage.get_ticket(tid)["status"], "closed")
        await self._user_callback(f"u:trate:{tid}:4")
        self.assertEqual(int(storage.get_ticket(tid)["rating"]), 4)

    async def test_one_user_cannot_open_someone_elses_ticket(self):
        tid = storage.create_ticket(USER_ID, "other")
        edit = AsyncMock()
        q = _Query(OTHER_ID, f"u:ticket:{tid}")
        with patch.object(user_handlers, "answer", AsyncMock()) as answer, \
                patch.object(user_handlers, "edit", edit):
            await user_handlers.user_callback(q, self.context(), f"u:ticket:{tid}")
        answer.assert_awaited()
        edit.assert_not_awaited()

    async def test_admin_reply_persists_and_gives_the_user_a_way_back(self):
        tid = storage.create_ticket(USER_ID, "other")
        storage.add_ticket_message(tid, sender_id=USER_ID, direction="in", body="سوال")
        bot = _FakeBot()
        context = self.context(bot)
        update = _Update(SUPPORT_ID, text="پاسخ تیم")
        action = {"action": "ticket_reply", "payload": str(tid)}
        storage.set_action(SUPPORT_ID, "ticket_reply", str(tid))

        handled = await msg_handlers.admin_action(update, context, action)

        self.assertTrue(handled)
        directions = [m["direction"] for m in storage.ticket_messages(tid, 10)]
        self.assertEqual(directions, ["in", "out"])
        self.assertEqual(storage.get_action(SUPPORT_ID), None)
        t = storage.get_ticket(tid)
        self.assertTrue(t["first_response_at"])
        self.assertEqual(int(t["unread_user"]), 1)
        user_targets = [chat for chat, _text, _kb in bot.sent if chat == USER_ID]
        self.assertTrue(user_targets)
        callbacks = [
            b.callback_data
            for chat, _text, kb in bot.sent if chat == USER_ID and kb
            for row in kb.inline_keyboard for b in row
        ]
        self.assertIn(f"u:tsend:{tid}", callbacks)

    async def test_admin_note_is_not_delivered_to_the_user(self):
        tid = storage.create_ticket(USER_ID, "other")
        bot = _FakeBot()
        update = _Update(SUPPORT_ID, text="مشتری قبلاً هم شکایت کرده")
        action = {"action": "ticket_note", "payload": str(tid)}
        storage.set_action(SUPPORT_ID, "ticket_note", str(tid))
        handled = await msg_handlers.admin_action(update, self.context(bot), action)
        self.assertTrue(handled)
        rows = storage.ticket_messages(tid, 5, include_notes=True)
        self.assertEqual([r["direction"] for r in rows], ["note"])
        self.assertEqual([chat for chat, _t, _k in bot.sent if chat == USER_ID], [])

    async def test_admin_reply_to_a_closed_ticket_is_refused(self):
        tid = storage.create_ticket(USER_ID, "other")
        storage.close_ticket(tid, SUPPORT_ID)
        bot = _FakeBot()
        update = _Update(SUPPORT_ID, text="دیر شد")
        action = {"action": "ticket_reply", "payload": str(tid)}
        storage.set_action(SUPPORT_ID, "ticket_reply", str(tid))
        handled = await msg_handlers.admin_action(update, self.context(bot), action)
        self.assertTrue(handled)
        self.assertEqual(storage.ticket_messages(tid, 5, include_notes=True), [])
        self.assertIn("بسته", update.effective_message.replies[-1][0])


class TicketSlaTests(_TicketTestBase):
    async def test_unanswered_ticket_escalates_once(self):
        tid = storage.create_ticket(USER_ID, "technical")
        storage.add_ticket_message(tid, sender_id=USER_ID, direction="in", body="کمک")
        past = storage.db_dt(storage.iran_now() - timedelta(hours=3))
        self.backdate(tid, created=past, updated=past)
        bot = _FakeBot()

        await services.process_ticket_sla(bot)

        self.assertTrue(storage.get_ticket(tid)["escalated_at"])
        alerted = [chat for chat, text, _kb in bot.sent if "بدون پاسخ" in text]
        self.assertIn(OWNER_ID, alerted)
        # Second pass must stay quiet.
        bot.sent.clear()
        await services.process_ticket_sla(bot)
        self.assertEqual(bot.sent, [])

    async def test_quiet_ticket_nudges_the_user(self):
        tid = storage.create_ticket(USER_ID, "other")
        storage.add_ticket_message(tid, sender_id=USER_ID, direction="in", body="سوال")
        storage.add_ticket_message(tid, sender_id=SUPPORT_ID, direction="out", body="جواب")
        past = storage.db_dt(storage.iran_now() - timedelta(days=4))
        self.backdate(tid, updated=past)
        storage.set_setting("ticket_autoclose_days", "0")
        bot = _FakeBot()

        await services.process_ticket_sla(bot)

        nudged = [text for chat, text, _kb in bot.sent if chat == USER_ID]
        self.assertTrue(nudged and "هنوز باز است" in nudged[0])
        self.assertTrue(storage.get_ticket(tid)["nudged_at"])

    async def test_idle_ticket_is_auto_closed_with_a_rating_prompt(self):
        tid = storage.create_ticket(USER_ID, "other")
        storage.add_ticket_message(tid, sender_id=USER_ID, direction="in", body="سوال")
        past = storage.db_dt(storage.iran_now() - timedelta(days=9))
        self.backdate(tid, created=past, updated=past)
        storage.set_setting("ticket_nudge_days", "0")
        storage.set_setting("ticket_autoclose_days", "7")
        bot = _FakeBot()

        await services.process_ticket_sla(bot)

        self.assertEqual(storage.get_ticket(tid)["status"], "closed")
        callbacks = [
            b.callback_data
            for chat, _text, kb in bot.sent if chat == USER_ID and kb
            for row in kb.inline_keyboard for b in row
        ]
        self.assertIn(f"u:trate:{tid}:5", callbacks)


if __name__ == "__main__":
    unittest.main()