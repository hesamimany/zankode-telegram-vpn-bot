# -*- coding: utf-8 -*-
"""Owner/admin fixes: dynamic action gate, admin user-panel fallthrough, force-join bypass."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import roles, storage
from zankode.handlers import messages as msg_handlers
from zankode.handlers import router as router_mod
from zankode.handlers import user as user_handlers

OWNER_ID = 9001
ADMIN_ID = 9002
SUPPORT_ID = 9003


class _FakeQuery:
    def __init__(self, uid, data):
        self.data = data
        self.from_user = SimpleNamespace(
            id=uid, username=f"u{uid}", full_name=f"U{uid}", first_name=f"U{uid}", last_name=""
        )
        self.message = SimpleNamespace(chat=SimpleNamespace(type="private"))
        self.answers = []

    async def answer(self, text="", show_alert=False):
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text="", **kwargs):
        return None


async def _noop(*args, **kwargs):
    return None


class OwnerAdminPanelTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = storage.DB_PATH
        self.old_admin = storage.ADMIN_USER_ID
        storage.DB_PATH = Path(self.tmp.name) / "owner.db"
        storage.init_db()
        storage.ADMIN_USER_ID = OWNER_ID
        storage.invalidate_role_cache()
        for uid in (OWNER_ID, ADMIN_ID, SUPPORT_ID, 700):
            storage.upsert_user(SimpleNamespace(
                id=uid, username=f"u{uid}", full_name=f"U{uid}"
            ))
        storage.grant_admin(ADMIN_ID, storage.ROLE_ADMIN, actor=OWNER_ID)
        storage.grant_admin(SUPPORT_ID, storage.ROLE_SUPPORT, actor=OWNER_ID)

    async def asyncTearDown(self):
        storage.DB_PATH = self.old_db
        storage.ADMIN_USER_ID = self.old_admin
        storage.invalidate_role_cache()
        self.tmp.cleanup()

    # ---------------- dynamic plan_edit gate ----------------

    def test_plan_edit_actions_are_gated_as_plan_capability(self):
        self.assertTrue(roles.can_action(OWNER_ID, "plan_edit_stock_limit"))
        self.assertTrue(roles.can_action(OWNER_ID, "plan_edit_title"))
        self.assertTrue(roles.can_action(ADMIN_ID, "plan_edit_price"))
        self.assertTrue(roles.can_action(ADMIN_ID, "product_edit_desc"))
        self.assertFalse(roles.can_action(SUPPORT_ID, "plan_edit_price"))
        self.assertFalse(roles.can_action(OWNER_ID, "unknown_action"))
        self.assertTrue(roles.is_admin_action("plan_edit_stock_limit"))
        self.assertTrue(roles.is_admin_action("product_edit_title"))
        self.assertFalse(roles.is_admin_action("gift_redeem"))

    async def test_owner_plan_edit_message_updates_the_plan(self):
        plan = storage.active_plans()[0]
        pid = int(plan["id"])
        storage.set_action(OWNER_ID, "plan_edit_price", str(pid))
        message = SimpleNamespace(text="123456", reply_text=AsyncMock())
        update = SimpleNamespace(effective_message=message, effective_user=SimpleNamespace(id=OWNER_ID))
        handled = await msg_handlers.admin_action(
            update, SimpleNamespace(bot=AsyncMock()),
            {"action": "plan_edit_price", "payload": str(pid)},
        )
        self.assertTrue(handled)
        self.assertEqual(int(storage.get_plan(pid)["price"]), 123456)
        self.assertIsNone(storage.get_action(OWNER_ID))

    # ---------------- user-panel actions as admin ----------------

    async def test_admin_action_falls_through_user_panel_actions(self):
        for name in ("coupon", "gift_redeem", "receipt", "bonus_code",
                     "payer_card", "wallet_topup_amount", "wallet_receipt",
                     "support", "ticket_comment"):
            storage.set_action(OWNER_ID, name, "1")
            message = SimpleNamespace(text="X", reply_text=AsyncMock())
            update = SimpleNamespace(
                effective_message=message, effective_user=SimpleNamespace(id=OWNER_ID)
            )
            handled = await msg_handlers.admin_action(
                update, SimpleNamespace(bot=AsyncMock()),
                {"action": name, "payload": "1"},
            )
            self.assertFalse(handled, name)
            message.reply_text.assert_not_awaited()
            self.assertIsNotNone(storage.get_action(OWNER_ID), name)

    async def test_router_force_join_never_blocks_admins_but_blocks_plain_users(self):
        context = SimpleNamespace(
            bot=SimpleNamespace(send_message=_noop),
            application=SimpleNamespace(bot_data={}),
        )
        with patch.object(router_mod, "force_join_enabled", lambda: True), \
                patch.object(router_mod, "is_member", AsyncMock(return_value=False)), \
                patch.object(router_mod, "require_join", AsyncMock()) as require_join, \
                patch.object(router_mod, "user_callback", AsyncMock()) as user_cb:
            owner_q = _FakeQuery(OWNER_ID, "u:plans")
            await router_mod.callbacks(
                SimpleNamespace(callback_query=owner_q), context
            )
            user_cb.assert_awaited()
            require_join.assert_not_awaited()

            user_cb.reset_mock()
            plain_q = _FakeQuery(700, "u:plans")
            await router_mod.callbacks(
                SimpleNamespace(callback_query=plain_q), context
            )
            user_cb.assert_not_awaited()
            require_join.assert_awaited()

    async def test_navigation_clears_stale_admin_text_action(self):
        context = SimpleNamespace(
            bot=SimpleNamespace(send_message=_noop),
            application=SimpleNamespace(bot_data={}),
        )
        storage.set_action(OWNER_ID, "plan_edit_price", "5")
        q = _FakeQuery(OWNER_ID, "a:plan:5")
        with patch.object(router_mod, "admin_callback", AsyncMock()) as admin_cb:
            await router_mod.callbacks(SimpleNamespace(callback_query=q), context)
        admin_cb.assert_awaited()
        self.assertIsNone(storage.get_action(OWNER_ID))

        # Same when the admin steps back into the user panel.
        storage.set_action(OWNER_ID, "product_add", "")
        q2 = _FakeQuery(OWNER_ID, "u:plans")
        with patch.object(user_handlers, "edit", AsyncMock()), \
                patch.object(user_handlers, "answer", AsyncMock()):
            await user_handlers.user_callback(
                q2,
                SimpleNamespace(bot=AsyncMock(), application=SimpleNamespace(bot_data={})),
                "u:plans",
            )
        self.assertIsNone(storage.get_action(OWNER_ID))

    async def test_plan_edit_denial_is_audited_only_for_real_unauthorized_roles(self):
        plan = storage.active_plans()[0]
        pid = int(plan["id"])
        storage.set_action(SUPPORT_ID, "plan_edit_price", str(pid))
        message = SimpleNamespace(text="99999", reply_text=AsyncMock())
        update = SimpleNamespace(effective_message=message, effective_user=SimpleNamespace(id=SUPPORT_ID))
        handled = await msg_handlers.admin_action(
            update, SimpleNamespace(bot=AsyncMock()),
            {"action": "plan_edit_price", "payload": str(pid)},
        )
        self.assertTrue(handled)
        self.assertEqual(int(storage.get_plan(pid)["price"]), int(plan["price"]))
        message.reply_text.assert_awaited()


if __name__ == "__main__":
    unittest.main()
