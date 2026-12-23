# -*- coding: utf-8 -*-
"""Admin workflow safety: confirm dialogs for block/role-revoke, undo, batch."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import notify, storage
from zankode.handlers import admin as admin_handlers

OWNER_ID = 9001
ADMIN_ID = 9002


class _FakeQuery:
    def __init__(self, uid, data):
        self.data = data
        self.from_user = SimpleNamespace(id=uid)
        self.message = SimpleNamespace(chat=SimpleNamespace(id=uid), message_id=100)
        self.answers = []
        self.edited = []

    async def answer(self, text="", show_alert=False):
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text="", **kwargs):
        self.edited.append((text, kwargs))

    async def edit_message_reply_markup(self, reply_markup=None):
        return None


class WorkflowSafetyTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old_db = storage.DB_PATH
        self._old_admin = storage.ADMIN_USER_ID
        storage.DB_PATH = Path(self.tmp.name) / "d.db"
        storage.ADMIN_USER_ID = OWNER_ID
        storage.init_db()
        storage.invalidate_role_cache()
        for uid in (OWNER_ID, ADMIN_ID, 777):
            storage.upsert_user(SimpleNamespace(
                id=uid, username=f"u{uid}", full_name=f"U{uid}", last_name=""
            ))
        storage.grant_admin(ADMIN_ID, storage.ROLE_ADMIN, actor=OWNER_ID)
        with storage.db() as c:
            self.plan = c.execute("SELECT * FROM plans ORDER BY price LIMIT 1").fetchone()

    async def asyncTearDown(self):
        storage.DB_PATH = self._old_db
        storage.ADMIN_USER_ID = self._old_admin
        storage.invalidate_role_cache()
        self.tmp.cleanup()

    def _awaiting_order(self, uid=777):
        oid = storage.create_order(uid, self.plan)
        storage.update_status(oid, storage.AWAIT_RECEIPT)
        with storage.db() as c:
            c.execute(
                "UPDATE orders SET status=?,receipt_file_id=? WHERE id=?",
                (storage.AWAIT_ADMIN, "receipt-file", oid),
            )
        return oid

    def _ctx(self):
        return SimpleNamespace(bot=SimpleNamespace(
            send_message=AsyncMock(), edit_message_reply_markup=AsyncMock()
        ))

    # ---------- confirm dialogs ----------

    async def test_block_now_asks_for_confirmation_first(self):
        q = _FakeQuery(OWNER_ID, "a:ublock:777")
        await admin_handlers.admin_callback(q, self._ctx(), q.data)
        # Not blocked yet — step 1 only.
        self.assertFalse(bool(storage.get_user(777)["is_blocked"]))
        kb = q.edited[0][1].get("reply_markup")
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertTrue(any(str(cb).startswith("a:ublockok:777") for cb in cbs), cbs)

    async def test_block_confirm_commits_and_records_undo(self):
        q = _FakeQuery(OWNER_ID, "a:ublockok:777")
        with patch.object(admin_handlers, "render_user", AsyncMock()):
            await admin_handlers.admin_callback(q, self._ctx(), q.data)
        self.assertTrue(bool(storage.get_user(777)["is_blocked"]))
        self.assertIn("block", [r["kind"] for r in storage.admin_undo_recent(OWNER_ID)])

    async def test_role_revoke_asks_for_confirmation_first(self):
        q = _FakeQuery(OWNER_ID, f"a:arevoke:{ADMIN_ID}")
        await admin_handlers.admin_callback(q, self._ctx(), q.data)
        self.assertEqual(storage.role_of(ADMIN_ID), storage.ROLE_ADMIN)  # unchanged
        kb = q.edited[0][1].get("reply_markup")
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn(f"a:arevokeok:{ADMIN_ID}", cbs)

    async def test_role_revoke_confirm_commits_and_records_undo(self):
        q = _FakeQuery(OWNER_ID, f"a:arevokeok:{ADMIN_ID}")
        with patch.object(admin_handlers, "render_role_picker", AsyncMock()):
            await admin_handlers.admin_callback(q, self._ctx(), q.data)
        self.assertIsNone(storage.role_of(ADMIN_ID))
        self.assertIn("role", [r["kind"] for r in storage.admin_undo_recent(OWNER_ID)])

    # ---------- undo ----------

    async def test_undo_block_restores_previous_state(self):
        storage.set_block(777, True)
        storage.admin_undo_push(OWNER_ID, "block", 777, "0")
        entry = storage.admin_undo_recent(OWNER_ID)[0]
        q = _FakeQuery(OWNER_ID, f"a:undook:{entry['id']}")
        with patch.object(admin_handlers, "render_undo", AsyncMock()):
            await admin_handlers.admin_callback(q, self._ctx(), q.data)
        self.assertFalse(bool(storage.get_user(777)["is_blocked"]))

    async def test_undo_reject_puts_order_back_in_queue(self):
        oid = self._awaiting_order()
        storage.update_status(oid, storage.REJECTED, reason="bad")
        storage.admin_undo_push(OWNER_ID, "reject", oid, "bad")
        entry = storage.admin_undo_recent(OWNER_ID)[0]
        q = _FakeQuery(OWNER_ID, f"a:undook:{entry['id']}")
        with patch.object(admin_handlers, "render_undo", AsyncMock()):
            await admin_handlers.admin_callback(q, self._ctx(), q.data)
        o = storage.get_order(oid)
        self.assertEqual(o["status"], storage.AWAIT_ADMIN)
        self.assertIsNone(o["rejection_reason"])

    async def test_undo_role_restores_granted_role(self):
        storage.revoke_admin(ADMIN_ID, actor=OWNER_ID)
        storage.admin_undo_push(OWNER_ID, "role", ADMIN_ID, storage.ROLE_ADMIN)
        entry = storage.admin_undo_recent(OWNER_ID)[0]
        q = _FakeQuery(OWNER_ID, f"a:undook:{entry['id']}")
        with patch.object(admin_handlers, "render_undo", AsyncMock()):
            await admin_handlers.admin_callback(q, self._ctx(), q.data)
        self.assertEqual(storage.role_of(ADMIN_ID), storage.ROLE_ADMIN)

    async def test_undo_entry_is_only_for_its_owner(self):
        storage.admin_undo_push(OWNER_ID, "block", 777, "0")
        entry = storage.admin_undo_recent(OWNER_ID)[0]
        q = _FakeQuery(ADMIN_ID, f"a:undook:{entry['id']}")
        with patch.object(admin_handlers, "render_undo", AsyncMock()):
            await admin_handlers.admin_callback(q, self._ctx(), q.data)
        # A different admin cannot consume it.
        self.assertTrue(q.answers and q.answers[-1][1], q.answers)

    # ---------- batch ----------

    async def test_batch_toggle_and_approve_all_selected(self):
        o1 = self._awaiting_order()
        o2 = self._awaiting_order()
        self.assertTrue(storage.batch_toggle(OWNER_ID, o1))
        self.assertTrue(storage.batch_toggle(OWNER_ID, o2))
        self.assertEqual(set(storage.batch_selection(OWNER_ID)), {o1, o2})

        q = _FakeQuery(OWNER_ID, "a:batchdo:approve")
        with patch.object(admin_handlers, "fulfill_approved_order", AsyncMock(return_value=False)), \
             patch.object(admin_handlers, "render_inbox", AsyncMock()):
            await admin_handlers.admin_callback(q, self._ctx(), q.data)

        self.assertEqual(storage.get_order(o1)["status"], storage.APPROVED)
        self.assertEqual(storage.get_order(o2)["status"], storage.APPROVED)
        self.assertEqual(storage.batch_selection(OWNER_ID), [])

    async def test_batch_approve_skips_already_resolved_orders(self):
        o1 = self._awaiting_order()
        o2 = self._awaiting_order()
        storage.batch_toggle(OWNER_ID, o1)
        storage.batch_toggle(OWNER_ID, o2)
        storage.update_status(o2, storage.REJECTED, reason="already")
        q = _FakeQuery(OWNER_ID, "a:batchdo:approve")
        with patch.object(admin_handlers, "fulfill_approved_order", AsyncMock(return_value=False)), \
             patch.object(admin_handlers, "render_inbox", AsyncMock()):
            await admin_handlers.admin_callback(q, self._ctx(), q.data)
        self.assertEqual(storage.get_order(o1)["status"], storage.APPROVED)
        self.assertEqual(storage.get_order(o2)["status"], storage.REJECTED)

    async def test_batch_reject_requires_a_reason_picker_then_rejects(self):
        oid = self._awaiting_order()
        storage.batch_toggle(OWNER_ID, oid)
        q = _FakeQuery(OWNER_ID, "a:batchdo:reject")
        await admin_handlers.admin_callback(q, self._ctx(), q.data)
        kb = q.edited[0][1].get("reply_markup")
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("a:batchrej:amount", cbs)

        q2 = _FakeQuery(OWNER_ID, "a:batchrej:amount")
        with patch.object(admin_handlers, "render_inbox", AsyncMock()), \
             patch.object(admin_handlers, "reject", AsyncMock()) as reject_mock:
            await admin_handlers.admin_callback(q2, self._ctx(), q2.data)
        reject_mock.assert_awaited_once()
        self.assertEqual(storage.batch_selection(OWNER_ID), [])


if __name__ == "__main__":
    unittest.main()
