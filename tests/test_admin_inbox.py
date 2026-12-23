# -*- coding: utf-8 -*-
"""Admin work inbox: live menu badges + pending-receipt inline approve."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import notify, roles, storage, ui
from zankode.handlers import admin as admin_handlers
from zankode.handlers import admin_views

OWNER_ID = 9001
ADMIN_ID = 9002
SUPPORT_ID = 9003


class _FakeQuery:
    def __init__(self, uid, data):
        self.data = data
        self.from_user = SimpleNamespace(id=uid)
        self.message = SimpleNamespace()
        self.answers = []
        self.edited = []

    async def answer(self, text="", show_alert=False):
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text="", **kwargs):
        self.edited.append((text, kwargs))
        return None

    async def edit_message_reply_markup(self, reply_markup=None):
        return None


class AdminInboxTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old_db = storage.DB_PATH
        self._old_admin = storage.ADMIN_USER_ID
        storage.DB_PATH = Path(self.tmp.name) / "inbox.db"
        storage.ADMIN_USER_ID = OWNER_ID
        storage.init_db()
        storage.invalidate_role_cache()
        for uid in (OWNER_ID, ADMIN_ID, SUPPORT_ID, 777):
            storage.upsert_user(SimpleNamespace(
                id=uid, username=f"u{uid}", full_name=f"U{uid}", last_name=""
            ))
        storage.grant_admin(ADMIN_ID, storage.ROLE_ADMIN, actor=OWNER_ID)
        storage.grant_admin(SUPPORT_ID, storage.ROLE_SUPPORT, actor=OWNER_ID)

    async def asyncTearDown(self):
        storage.DB_PATH = self._old_db
        storage.ADMIN_USER_ID = self._old_admin
        storage.invalidate_role_cache()
        self.tmp.cleanup()

    def _awaiting_order(self, uid=777) -> int:
        with storage.db() as c:
            plan = c.execute("SELECT * FROM plans ORDER BY price LIMIT 1").fetchone()
        oid = storage.create_order(uid, plan)
        storage.update_status(oid, storage.AWAIT_RECEIPT)
        with storage.db() as c:
            c.execute(
                "UPDATE orders SET status=?,receipt_file_id=? WHERE id=?",
                (storage.AWAIT_ADMIN, "receipt-file", oid),
            )
        return oid

    # ---------- badges on the admin menu ----------

    def test_admin_menu_shows_pending_receipt_count_badge(self):
        self._awaiting_order()
        n = storage.notification_counts()
        self.assertGreaterEqual(n["pending_receipts"], 1)

        kb = ui.admin_kb(OWNER_ID)
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("فیش" in l and "(" in l for l in labels), labels)

    def test_admin_menu_has_todays_work_inbox_button(self):
        kb = ui.admin_kb(OWNER_ID)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("a:inbox", cbs)
        # Inbox is panel-gated: available to every admin role.
        self.assertTrue(roles.can(SUPPORT_ID, "a:inbox"))
        self.assertTrue(roles.can(ADMIN_ID, "a:inbox"))

    def test_no_badge_shown_when_nothing_pending(self):
        kb = ui.admin_kb(OWNER_ID)
        labels = [b.text for row in kb.inline_keyboard for b in row]
        # With no pending work, no button carries a "(N)" suffix.
        self.assertFalse(any("(" in l and ")" in l for l in labels), labels)

    # ---------- inbox rendering ----------

    def test_inbox_lists_pending_receipts_with_inline_approve(self):
        oid = self._awaiting_order()
        edit_mock = AsyncMock()
        with patch.object(admin_views, "edit", edit_mock):
            asyncio.run(admin_views.render_inbox(object(), 0))

        text, kb = edit_mock.await_args.args[1], edit_mock.await_args.args[2]
        self.assertIn("کارهای امروز", text)
        self.assertIn(str(oid), text)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        # Approve goes through the inbox variant with page embedded.
        self.assertTrue(any(f"a:inboxappr:{oid}:0" == cb for cb in cbs), cbs)
        # Reject routes to the existing single-item reject flow.
        self.assertTrue(any(f"a:reject:{oid}" == cb for cb in cbs), cbs)

    def test_inbox_empty_state(self):
        edit_mock = AsyncMock()
        with patch.object(admin_views, "edit", edit_mock):
            asyncio.run(admin_views.render_inbox(object(), 0))
        text, _ = edit_mock.await_args.args[1], edit_mock.await_args.args[2]
        self.assertIn("موردی در انتظار نیست", text)

    # ---------- inline approve from inbox ----------

    async def test_inbox_approve_approves_and_retires_admin_cards(self):
        oid = self._awaiting_order()
        with storage.db() as c:
            c.execute(
                "INSERT INTO admin_alerts(kind,entity_id,admin_id,chat_id,message_id,created_at) "
                "VALUES('receipt',?,?,?,?,?)",
                (oid, ADMIN_ID, ADMIN_ID, 999, "2026-01-01 00:00:00"),
            )

        q = _FakeQuery(ADMIN_ID, f"a:inboxappr:{oid}:0")
        bot = SimpleNamespace(
            send_message=AsyncMock(),
            edit_message_reply_markup=AsyncMock(),
        )
        context = SimpleNamespace(bot=bot)

        with patch.object(admin_handlers, "fulfill_approved_order", AsyncMock(return_value=False)), \
             patch.object(admin_handlers, "render_inbox", AsyncMock()) as render_inbox:
            # dispatch like the router would
            await admin_handlers.admin_callback(q, context, q.data)

        with storage.db() as c:
            st = c.execute("SELECT status FROM orders WHERE id=?", (oid,)).fetchone()
        self.assertEqual(st["status"], storage.APPROVED)
        render_inbox.assert_awaited_once()

    async def test_inbox_approve_stale_receipt_is_refused(self):
        oid = self._awaiting_order()
        with storage.db() as c:
            c.execute("UPDATE orders SET status=? WHERE id=?", (storage.COMPLETED, oid))

        q = _FakeQuery(ADMIN_ID, f"a:inboxappr:{oid}:0")
        context = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock()))
        with patch.object(admin_handlers, "render_inbox", AsyncMock()) as render_inbox:
            await admin_handlers.admin_callback(q, context, q.data)

        self.assertTrue(q.answers and q.answers[-1][1], q.answers)  # show_alert True
        with storage.db() as c:
            st = c.execute("SELECT status FROM orders WHERE id=?", (oid,)).fetchone()
        self.assertEqual(st["status"], storage.COMPLETED)


if __name__ == "__main__":
    unittest.main()
