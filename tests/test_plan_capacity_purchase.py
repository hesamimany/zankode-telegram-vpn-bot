# -*- coding: utf-8 -*-
"""Purchase flow must respect the per-plan sales cap."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import storage
from zankode.handlers import user as user_handlers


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


class PlanCapacityPurchaseTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = storage.DB_PATH
        storage.DB_PATH = Path(self.tmp.name) / "buy.db"
        storage.init_db()
        with storage.db() as c:
            c.execute("DELETE FROM plans")
            n = storage.now()
            c.executemany(
                "INSERT INTO users(user_id,username,full_name,is_blocked,created_at,last_seen) "
                "VALUES(?,?,?,?,?,?)",
                [(400, "a", "A", 0, n, n), (401, "b", "B", 0, n, n)],
            )
            self.pid = c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,stock_limit,is_active,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                ("Capped", 100000, "", 30, "xui", "1", 50, 2, 1, 1, n, n),
            ).lastrowid
        storage.upsert_user(_User(400))
        storage.upsert_user(_User(401))

    async def asyncTearDown(self):
        storage.DB_PATH = self.old_db
        self.tmp.cleanup()

    async def _call(self, uid, data):
        q = _Query(uid, data)
        answer = AsyncMock()
        edit = AsyncMock()
        with patch.object(user_handlers, "answer", answer), \
                patch.object(user_handlers, "edit", edit), \
                patch.object(user_handlers, "time_ir_now", AsyncMock(return_value=(storage.iran_now(), "test"))):
            await user_handlers.user_callback(
                q,
                SimpleNamespace(bot=AsyncMock(), application=SimpleNamespace(bot_data={})),
                data,
            )
        return answer, edit

    async def test_purchase_blocked_once_capacity_is_full(self):
        plan = storage.get_plan(self.pid)
        storage.create_order(400, plan)

        answer, edit = await self._call(401, f"u:buy:{self.pid}")

        alerts = [c.args[1] if len(c.args) > 1 else "" for c in answer.await_args_list]
        self.assertTrue(any("ظرفیت" in str(a) for a in alerts), alerts)
        edit.assert_not_awaited()
        self.assertEqual(storage.plan_sold_count(self.pid), 1)

    async def test_purchase_allowed_while_capacity_remains(self):
        answer, edit = await self._call(401, f"u:buy:{self.pid}")

        edit.assert_awaited()
        self.assertEqual(storage.plan_sold_count(self.pid), 1)

    async def test_plan_screen_hides_buy_buttons_when_full(self):
        storage.create_order(400, storage.get_plan(self.pid))

        answer, edit = await self._call(401, f"u:plan:{self.pid}")

        edit.assert_awaited()
        _, text, keyboard = edit.await_args.args
        self.assertIn("تکمیل شد", text)
        callbacks = [b.callback_data for row in keyboard.inline_keyboard for b in row]
        self.assertNotIn(f"u:buy:{self.pid}", callbacks)
        self.assertNotIn(f"u:giftbuy:{self.pid}", callbacks)


if __name__ == "__main__":
    unittest.main()
