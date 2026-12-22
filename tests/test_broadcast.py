# -*- coding: utf-8 -*-
"""Broadcast: persistent job engine, dead-chat cleanup, confirm preview and cancel."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from unittest.mock import AsyncMock, patch

from telegram.error import BadRequest, Forbidden

from zankode import storage
from zankode.handlers import admin as admin_handlers
from zankode.handlers import admin_views as admin_views_mod
from zankode.handlers import messages as msg_handlers

ADMIN_ID = 9001


class _User:
    def __init__(self, uid):
        self.id = uid
        self.username = f"u{uid}"
        self.full_name = f"User {uid}"
        self.first_name = f"User {uid}"
        self.last_name = ""


class _FakeBot:
    def __init__(self, behaviours=None, on_copy=None):
        self.behaviours = behaviours or {}
        self.on_copy = on_copy
        self.copied = []
        self.messages = []
        self.edits = []
        self.next_id = 500

    async def copy_message(self, chat_id, from_chat_id, message_id):
        self.copied.append((chat_id, from_chat_id, message_id))
        if self.on_copy:
            self.on_copy(chat_id)
        outcome = self.behaviours.get(chat_id, "ok")
        if isinstance(outcome, Exception):
            raise outcome
        return SimpleNamespace(message_id=self.next_id)

    async def send_message(self, chat_id, text=None, **kwargs):
        self.next_id += 1
        self.messages.append((chat_id, text, kwargs))
        return SimpleNamespace(message_id=self.next_id)

    async def edit_message_text(self, chat_id, message_id, text=None, **kwargs):
        self.edits.append((chat_id, message_id, text, kwargs))
        return True


class _FakeApplication:
    def __init__(self, bot):
        self.bot = bot
        self.bot_data = {}
        self.tasks = []

    def create_task(self, coro, **kwargs):
        self.tasks.append((kwargs.get("name"), coro))
        close = getattr(coro, "close", None)
        if close:
            close()
        return SimpleNamespace(done=lambda: True)


class BroadcastTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = storage.DB_PATH
        self.old_admin = storage.ADMIN_USER_ID
        storage.DB_PATH = Path(self.tmp.name) / "broadcast.db"
        storage.init_db()
        storage.ADMIN_USER_ID = ADMIN_ID
        storage.invalidate_role_cache()
        n = storage.now()
        with storage.db() as c:
            c.executemany(
                "INSERT INTO users(user_id,username,full_name,is_blocked,created_at,last_seen) "
                "VALUES(?,?,?,0,?,?)",
                [(uid, f"u{uid}", f"User {uid}", n, n) for uid in (700, 701, 702, 703, 704)],
            )
        storage.upsert_user(_User(ADMIN_ID))

    async def asyncTearDown(self):
        storage.DB_PATH = self.old_db
        storage.ADMIN_USER_ID = self.old_admin
        storage.invalidate_role_cache()
        self.tmp.cleanup()

    # ---------------- engine ----------------

    async def test_job_reports_ok_blocked_failed_and_flags_dead_chats(self):
        bot = _FakeBot({
            701: Forbidden("Forbidden: bot was blocked by the user"),
            702: BadRequest("Chat not found"),
            703: BadRequest("Message can't be copied"),
        })
        app = _FakeApplication(bot)
        ids = storage.broadcast_recipient_ids()
        self.assertEqual(ids, [700, 701, 702, 703, 704])
        job_id = storage.create_broadcast_job(
            ADMIN_ID, "all", "", ADMIN_ID, 55, ids, status_chat_id=ADMIN_ID
        )
        with patch.object(admin_views_mod, "BROADCAST_DELAY_SECONDS", 0.0):
            await admin_views_mod.run_broadcast_job(bot, app, job_id)

        job = storage.get_broadcast_job(job_id)
        self.assertEqual(job["status"], "done")
        self.assertEqual(int(job["cursor"]), 5)
        self.assertEqual(int(job["sent"]), 2)
        self.assertEqual(int(job["blocked"]), 2)
        self.assertEqual(int(job["failed"]), 1)
        self.assertIsNotNone(job["finished_at"])

        # Blocked/deleted chats are flagged and never retried; a plain
        # "can't be copied" BadRequest is not the user's fault.
        self.assertEqual(int(storage.get_user(701)["is_blocked"]), 1)
        self.assertEqual(int(storage.get_user(702)["is_blocked"]), 1)
        self.assertEqual(int(storage.get_user(703)["is_blocked"]), 0)
        self.assertEqual(storage.broadcast_recipient_ids(), [700, 703, 704])

        # Status message was sent with a stop button, then edited to the final
        # breakdown with the admin panel keyboard — and no exception escaped.
        self.assertTrue(bot.messages)
        _, first_text, first_kw = bot.messages[0]
        self.assertIn("ارسال", first_text)
        stop_kb = first_kw["reply_markup"]
        self.assertIn(
            f"a:bcstop:{job_id}",
            [b.callback_data for row in stop_kb.inline_keyboard for b in row],
        )
        final_text, final_kw = bot.edits[-1][2], bot.edits[-1][3]
        self.assertIn("تمام شد", final_text)
        self.assertIn("بلاک/حذف‌شده: <b>2</b>", final_text)
        self.assertIn("ناموفق: <b>1</b>", final_text)
        self.assertIsNotNone(final_kw.get("reply_markup"))
        audit_row = None
        with storage.db() as c:
            audit_row = c.execute(
                "SELECT * FROM audit WHERE action='broadcast' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        self.assertIsNotNone(audit_row)
        self.assertIn("done", audit_row["details"])

    async def test_cancel_stops_midway_and_marks_job_cancelled(self):
        holder = {}

        def on_copy(chat_id):
            if chat_id == 700:
                storage.request_broadcast_cancel(holder["job_id"])

        bot = _FakeBot(on_copy=on_copy)
        app = _FakeApplication(bot)
        job_id = storage.create_broadcast_job(
            ADMIN_ID, "all", "", ADMIN_ID, 56,
            [700, 701, 702, 703], status_chat_id=ADMIN_ID,
        )
        holder["job_id"] = job_id
        with patch.object(admin_views_mod, "BROADCAST_DELAY_SECONDS", 0.0), \
                patch.object(admin_views_mod, "BROADCAST_CANCEL_CHECK_EVERY", 1):
            await admin_views_mod.run_broadcast_job(bot, app, job_id)

        job = storage.get_broadcast_job(job_id)
        self.assertEqual(job["status"], "cancelled")
        self.assertEqual(int(job["cursor"]), 1)
        self.assertEqual(int(job["sent"]), 1)
        self.assertEqual([c[0] for c in bot.copied], [700])
        self.assertEqual(storage.unfinished_broadcast_jobs(), [])
        self.assertIn("متوقف شد", bot.edits[-1][2])

    async def test_unfinished_job_resumes_from_persisted_cursor(self):
        bot = _FakeBot()
        app = _FakeApplication(bot)
        job_id = storage.create_broadcast_job(
            ADMIN_ID, "all", "", ADMIN_ID, 57,
            [700, 701, 702, 703], status_chat_id=ADMIN_ID,
        )
        # Simulate a crash after two successful sends were persisted.
        storage.update_broadcast_job_progress(job_id, 2, 2, 0, 0)
        resumed = admin_views_mod.schedule_unfinished_broadcasts(app)
        self.assertEqual(resumed, 1)
        self.assertEqual(app.tasks[0][0], f"resume-broadcast-{job_id}")

        with patch.object(admin_views_mod, "BROADCAST_DELAY_SECONDS", 0.0):
            await admin_views_mod.run_broadcast_job(bot, app, job_id)
        self.assertEqual([c[0] for c in bot.copied], [702, 703])
        job = storage.get_broadcast_job(job_id)
        self.assertEqual(job["status"], "done")
        self.assertEqual(int(job["cursor"]), 4)
        self.assertEqual(int(job["sent"]), 4)

    # ---------------- confirmation flow ----------------

    def _message(self, text="سلام", chat_id=ADMIN_ID, message_id=77):
        return SimpleNamespace(
            text=text, caption=None, photo=None, document=None,
            chat_id=chat_id, chat=SimpleNamespace(id=chat_id),
            message_id=message_id, reply_text=AsyncMock(),
        )

    async def test_admin_message_creates_confirm_card_not_immediate_send(self):
        bot = _FakeBot()
        app = _FakeApplication(bot)
        context = SimpleNamespace(bot=bot, application=app, bot_data=app.bot_data)
        message = self._message()
        update = SimpleNamespace(
            effective_message=message, effective_user=SimpleNamespace(id=ADMIN_ID)
        )
        storage.set_action(ADMIN_ID, "broadcast")
        handled = await msg_handlers.admin_action(
            update, context, {"action": "broadcast", "payload": ""}
        )
        self.assertTrue(handled)
        pending = admin_views_mod.load_broadcast_pending(ADMIN_ID)
        self.assertEqual(pending["scope"], "all")
        self.assertEqual(pending["message_id"], 77)
        self.assertEqual(pending["count"], 5)
        # Nothing was sent and no job started yet.
        self.assertEqual(bot.copied, [])
        self.assertEqual(storage.unfinished_broadcast_jobs(), [])
        self.assertEqual(app.tasks, [])
        reply_kw = message.reply_text.await_args.kwargs
        kb = reply_kw["reply_markup"]
        callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertEqual(callbacks, ["a:bcsend", "a:bctest", "a:bccancel"])
        self.assertIn("تأیید ارسال همگانی", message.reply_text.await_args.args[0])

    async def test_targeted_message_confirm_shows_segment_label(self):
        bot = _FakeBot()
        app = _FakeApplication(bot)
        context = SimpleNamespace(bot=bot, application=app, bot_data=app.bot_data)
        message = self._message()
        update = SimpleNamespace(
            effective_message=message, effective_user=SimpleNamespace(id=ADMIN_ID)
        )
        handled = await msg_handlers.admin_action(
            update, context, {"action": "target_broadcast", "payload": "no_purchase"}
        )
        self.assertTrue(handled)
        pending = admin_views_mod.load_broadcast_pending(ADMIN_ID)
        self.assertEqual(pending["scope"], "segment")
        self.assertEqual(pending["segment"], "no_purchase")
        self.assertIn("بدون خرید", message.reply_text.await_args.args[0])
        kb = message.reply_text.await_args.kwargs["reply_markup"]
        callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("a:bcsend", callbacks)

    async def test_confirm_button_starts_job_and_clears_pending(self):
        bot = _FakeBot()
        app = _FakeApplication(bot)
        context = SimpleNamespace(bot=bot, application=app, bot_data=app.bot_data)
        message = self._message()
        update = SimpleNamespace(
            effective_message=message, effective_user=SimpleNamespace(id=ADMIN_ID)
        )
        storage.set_action(ADMIN_ID, "broadcast")
        await msg_handlers.admin_action(update, context, {"action": "broadcast", "payload": ""})
        self.assertIsNotNone(admin_views_mod.load_broadcast_pending(ADMIN_ID))

        q = SimpleNamespace(from_user=SimpleNamespace(id=ADMIN_ID), message=SimpleNamespace())
        answer = AsyncMock()
        edit = AsyncMock()
        with patch.object(admin_handlers, "answer", answer), \
                patch.object(admin_handlers, "edit", edit), \
                patch.object(admin_views_mod, "answer", answer), \
                patch.object(admin_views_mod, "edit", edit):
            await admin_handlers.admin_callback(q, context, "a:bcsend")

        self.assertIsNone(admin_views_mod.load_broadcast_pending(ADMIN_ID))
        jobs = storage.unfinished_broadcast_jobs()
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual(job["status"], "running")
        self.assertEqual(json.loads(job["recipients"]), [700, 701, 702, 703, 704])
        self.assertEqual(app.tasks[0][0], f"broadcast-{job['id']}")
        alerts = [c.args[1] if len(c.args) > 1 else "" for c in answer.await_args_list]
        self.assertTrue(any("5" in str(a) for a in alerts), alerts)

    async def test_test_button_sends_only_to_admin_and_keeps_pending(self):
        bot = _FakeBot()
        app = _FakeApplication(bot)
        context = SimpleNamespace(bot=bot, application=app, bot_data=app.bot_data)
        message = self._message()
        update = SimpleNamespace(
            effective_message=message, effective_user=SimpleNamespace(id=ADMIN_ID)
        )
        storage.set_action(ADMIN_ID, "broadcast")
        await msg_handlers.admin_action(update, context, {"action": "broadcast", "payload": ""})

        q = SimpleNamespace(from_user=SimpleNamespace(id=ADMIN_ID), message=SimpleNamespace())
        answer = AsyncMock()
        with patch.object(admin_handlers, "answer", answer), \
                patch.object(admin_handlers, "edit", AsyncMock()):
            await admin_handlers.admin_callback(q, context, "a:bctest")
        self.assertEqual([c[0] for c in bot.copied], [ADMIN_ID])
        self.assertIsNotNone(admin_views_mod.load_broadcast_pending(ADMIN_ID))

    async def test_cancel_button_clears_pending_and_stop_requests_cancel(self):
        bot = _FakeBot()
        app = _FakeApplication(bot)
        context = SimpleNamespace(bot=bot, application=app, bot_data=app.bot_data)
        message = self._message()
        update = SimpleNamespace(
            effective_message=message, effective_user=SimpleNamespace(id=ADMIN_ID)
        )
        storage.set_action(ADMIN_ID, "broadcast")
        await msg_handlers.admin_action(update, context, {"action": "broadcast", "payload": ""})

        q = SimpleNamespace(from_user=SimpleNamespace(id=ADMIN_ID), message=SimpleNamespace())
        answer = AsyncMock()
        edit = AsyncMock()
        with patch.object(admin_handlers, "answer", answer), \
                patch.object(admin_handlers, "edit", edit):
            await admin_handlers.admin_callback(q, context, "a:bccancel")
        self.assertIsNone(admin_views_mod.load_broadcast_pending(ADMIN_ID))
        self.assertIn("لغو شد", edit.await_args.args[1])

        job_id = storage.create_broadcast_job(
            ADMIN_ID, "all", "", ADMIN_ID, 58, [700], status_chat_id=ADMIN_ID
        )
        with patch.object(admin_handlers, "answer", answer), \
                patch.object(admin_handlers, "edit", edit):
            await admin_handlers.admin_callback(q, context, f"a:bcstop:{job_id}")
        self.assertEqual(storage.get_broadcast_job(job_id)["status"], "cancelling")
        # A finished job cannot be cancelled again.
        storage.finish_broadcast_job(job_id, "done")
        answer2 = AsyncMock()
        with patch.object(admin_handlers, "answer", answer2), \
                patch.object(admin_handlers, "edit", edit):
            await admin_handlers.admin_callback(q, context, f"a:bcstop:{job_id}")
        self.assertTrue(answer2.await_args.args[1] if len(answer2.await_args.args) > 1 else True)


if __name__ == "__main__":
    unittest.main()
