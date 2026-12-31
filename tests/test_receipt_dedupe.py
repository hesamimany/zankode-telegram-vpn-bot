# -*- coding: utf-8 -*-
"""A receipt photo may only ever back one payment — order or wallet top-up."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import storage
from zankode.handlers import messages as msg_handlers


class _User:
    def __init__(self, uid):
        self.id = uid
        self.username = f"u{uid}"
        self.full_name = f"User {uid}"


class _Message:
    def __init__(self, photo=None):
        self.text = None
        self.photo = photo
        self.replies = []

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)
        return SimpleNamespace(message_id=len(self.replies))


def _photo(file_unique_id, file_id="file-1"):
    return [SimpleNamespace(file_id=file_id, file_unique_id=file_unique_id)]


class ReceiptDedupeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = storage.DB_PATH
        storage.DB_PATH = Path(self.tmp.name) / "config_shop.db"
        storage.init_db()
        self.uid = 930
        storage.upsert_user(_User(self.uid))

    async def asyncTearDown(self):
        storage.DB_PATH = self.old_db
        self.tmp.cleanup()

    async def _upload(self, action_payload, file_unique_id, file_id="file-1"):
        storage.set_action(self.uid, "wallet_receipt", str(action_payload))
        update = SimpleNamespace(
            effective_user=_User(self.uid),
            effective_message=_Message(photo=_photo(file_unique_id, file_id)),
            effective_chat=SimpleNamespace(id=self.uid, type="private"),
        )
        context = SimpleNamespace(bot=AsyncMock(), application=SimpleNamespace(bot_data={}))
        with patch.object(msg_handlers, "access_ok", AsyncMock(return_value=True)), \
             patch.object(msg_handlers, "send_wallet_topup_admin", AsyncMock()):
            await msg_handlers.receipt_photo(update, context)
        return update.effective_message

    async def test_first_upload_is_accepted(self):
        tid = storage.create_wallet_topup(self.uid, 100000)
        msg = await self._upload(tid, "unique-1", "file-1")
        self.assertTrue(any("✅" in r for r in msg.replies), msg.replies)
        self.assertEqual(storage.get_wallet_topup(tid)["status"], "awaiting_admin")

    async def test_same_file_on_another_topup_is_blocked_and_audited(self):
        first = storage.create_wallet_topup(self.uid, 100000)
        await self._upload(first, "unique-1", "file-1")
        second = storage.create_wallet_topup(self.uid, 200000)
        msg = await self._upload(second, "unique-1", "file-1")
        self.assertTrue(any("قبلاً" in r for r in msg.replies), msg.replies)
        self.assertEqual(storage.get_wallet_topup(second)["status"], "awaiting_receipt")
        with storage.db() as c:
            row = c.execute(
                "SELECT details FROM audit WHERE action='duplicate_receipt_blocked' "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertIn(f"wallet={second}", row["details"])
        self.assertIn(f"wallet:{first}", row["details"])
        self.assertFalse(any("✅" in r for r in msg.replies), msg.replies)

    async def test_receipt_already_used_on_an_order_is_blocked(self):
        ts = storage.now()
        with storage.db() as c:
            pid = int(c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("p", 50000, "", 30, "inventory", "", 0, 1, ts, ts),
            ).lastrowid)
        oid = storage.create_order(self.uid, storage.get_plan(pid))
        with storage.db() as c:
            c.execute(
                "UPDATE orders SET receipt_unique_id=?, status=? WHERE id=?",
                ("unique-order", storage.AWAIT_ADMIN, oid),
            )
        tid = storage.create_wallet_topup(self.uid, 100000)
        msg = await self._upload(tid, "unique-order", "file-9")
        self.assertTrue(any("قبلاً" in r for r in msg.replies), msg.replies)
        self.assertEqual(storage.get_wallet_topup(tid)["status"], "awaiting_receipt")


if __name__ == "__main__":
    unittest.main()
