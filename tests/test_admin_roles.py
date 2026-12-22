# -*- coding: utf-8 -*-
"""Tests for the three-tier admin role model.

Covers the capability map, the gate, role storage, keyboard filtering and the
notification fan-out. The coverage test is the safety net for the whole design:
a callback branch added to ``handlers/admin.py`` without a capability entry is
denied at runtime, and this test fails first so nobody ships that.
"""

import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from zankode import config as zconfig
from zankode import notify, roles, storage, ui


OWNER_ID = 9001
ADMIN_ID = 9002
SUPPORT_ID = 9003
PLAIN_ID = 9004


class _RoleTestBase(unittest.TestCase):
    def setUp(self):
        self._old_db_path = storage.DB_PATH
        self._old_storage_admin = storage.ADMIN_USER_ID
        self._old_config_admin = zconfig.ADMIN_USER_ID
        self._tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.ADMIN_USER_ID = OWNER_ID
        zconfig.ADMIN_USER_ID = OWNER_ID
        storage.init_db()
        storage.invalidate_role_cache()

        for uid, name in (
            (OWNER_ID, "Owner"),
            (ADMIN_ID, "Admin"),
            (SUPPORT_ID, "Support"),
            (PLAIN_ID, "Plain"),
        ):
            storage.upsert_user(SimpleNamespace(id=uid, username=f"u{uid}", full_name=name))

        storage.grant_admin(ADMIN_ID, storage.ROLE_ADMIN, actor=OWNER_ID)
        storage.grant_admin(SUPPORT_ID, storage.ROLE_SUPPORT, actor=OWNER_ID)

    def tearDown(self):
        storage.invalidate_role_cache()
        storage.DB_PATH = self._old_db_path
        storage.ADMIN_USER_ID = self._old_storage_admin
        zconfig.ADMIN_USER_ID = self._old_config_admin
        self._tmp.cleanup()


class CapabilityMapTests(unittest.TestCase):
    """The map must cover every branch the dispatcher can receive."""

    def _callback_literals(self):
        base = Path(roles.__file__).with_name("handlers")
        files = [
            base / "admin.py", base / "admin_views.py", base / "messages.py",
            base.parent / "ui.py",
        ]
        found = set()
        for src in files:
            text = src.read_text(encoding="utf-8")
            found.update(re.findall(r'data == "(a:[^"]*)"', text))
            found.update(re.findall(r'data\.startswith\("(a:[^"]*)"\)', text))
            for lit in re.findall(r'callback_data\s*=\s*f?"(a:[^"]*)"', text):
                found.add(re.sub(r"\{[^}]+\}", "1", lit))
        return found

    def test_every_admin_callback_has_a_capability(self):
        unmapped = sorted(
            lit for lit in self._callback_literals()
            if lit != "a:" and roles.capability_for(lit) is None
        )
        self.assertEqual(unmapped, [], f"unmapped admin callbacks: {unmapped}")

    def test_no_visible_button_is_hidden_behind_the_settings_test_prefix(self):
        """A callback that starts with `a:test` must not silently fall into CAP_SETTINGS."""
        accidental = []
        for lit in sorted(self._callback_literals()):
            if not lit.startswith("a:test") or lit == "a:test":
                continue
            if roles.capability_for(lit) == roles.CAP_SETTINGS:
                accidental.append(lit)
        self.assertEqual(accidental, [], f"accidental CAP_SETTINGS mapping: {accidental}")

    def test_test_delivery_history_is_panel_capability(self):
        for lit in ("a:testdeliveries:0", "a:testdeliveryitem:5:0"):
            self.assertEqual(roles.capability_for(lit), roles.CAP_PANEL, lit)

    def test_every_capability_is_reachable_from_some_role(self):
        covered = set()
        for caps in roles.ROLE_CAPABILITIES.values():
            covered |= caps
        self.assertEqual(covered, roles.ALL_CAPABILITIES)

    def test_longest_prefix_wins(self):
        # "a:test" belongs to settings, "a:testreviews:" to the panel.
        self.assertEqual(roles.capability_for("a:test"), roles.CAP_SETTINGS)
        self.assertEqual(roles.capability_for("a:testreviews:0"), roles.CAP_PANEL)
        self.assertEqual(roles.capability_for("a:teststock"), roles.CAP_STOCK)
        self.assertEqual(roles.capability_for("a:usericons"), roles.CAP_SETTINGS)
        self.assertEqual(roles.capability_for("a:users"), roles.CAP_PANEL)
        self.assertEqual(roles.capability_for("a:user:5"), roles.CAP_PANEL)

    def test_unmapped_callback_is_denied_not_allowed(self):
        self.assertIsNone(roles.capability_for("a:does-not-exist"))
        self.assertFalse(roles.can(ADMIN_ID, "a:does-not-exist"))
        self.assertFalse(roles.can(OWNER_ID, "a:does-not-exist"))


class RoleStorageTests(_RoleTestBase):
    def test_owner_comes_from_config(self):
        self.assertEqual(storage.role_of(OWNER_ID), storage.ROLE_OWNER)
        self.assertEqual(storage.role_of(ADMIN_ID), storage.ROLE_ADMIN)
        self.assertEqual(storage.role_of(SUPPORT_ID), storage.ROLE_SUPPORT)
        self.assertIsNone(storage.role_of(PLAIN_ID))
        self.assertIsNone(storage.role_of(0))
        self.assertIsNone(storage.role_of(None))

    def test_grant_revoke_takes_effect_immediately(self):
        self.assertIsNone(storage.role_of(PLAIN_ID))
        storage.grant_admin(PLAIN_ID, storage.ROLE_SUPPORT, actor=OWNER_ID)
        self.assertEqual(storage.role_of(PLAIN_ID), storage.ROLE_SUPPORT)
        self.assertTrue(storage.revoke_admin(PLAIN_ID, actor=OWNER_ID))
        self.assertIsNone(storage.role_of(PLAIN_ID))

    def test_owner_cannot_be_granted_or_revoked(self):
        self.assertFalse(storage.grant_admin(OWNER_ID, storage.ROLE_ADMIN, actor=OWNER_ID))
        self.assertFalse(storage.revoke_admin(OWNER_ID, actor=OWNER_ID))
        self.assertEqual(storage.role_of(OWNER_ID), storage.ROLE_OWNER)

    def test_invalid_role_is_refused(self):
        self.assertFalse(storage.grant_admin(PLAIN_ID, "superuser", actor=OWNER_ID))
        self.assertIsNone(storage.role_of(PLAIN_ID))

    def test_grant_is_idempotent_and_can_change_role(self):
        storage.grant_admin(ADMIN_ID, storage.ROLE_ADMIN, actor=OWNER_ID)
        storage.grant_admin(ADMIN_ID, storage.ROLE_SUPPORT, actor=OWNER_ID)
        self.assertEqual(storage.role_of(ADMIN_ID), storage.ROLE_SUPPORT)
        self.assertEqual(len(storage.list_admins()), 2)

    def test_is_admin_accepts_every_role(self):
        from zankode.utils import is_admin
        self.assertTrue(is_admin(OWNER_ID))
        self.assertTrue(is_admin(ADMIN_ID))
        self.assertTrue(is_admin(SUPPORT_ID))
        self.assertFalse(is_admin(PLAIN_ID))


class GateTests(_RoleTestBase):
    def test_test_delivery_history_is_visible_and_pressable_for_panel_roles(self):
        for lit in ("a:testdeliveries:0", "a:testdeliveryitem:5:0", "a:deliverylog"):
            self.assertEqual(roles.capability_for(lit), roles.CAP_PANEL, lit)
            self.assertTrue(roles.can(ADMIN_ID, lit), lit)
            self.assertTrue(roles.can(SUPPORT_ID, lit), lit)

    def test_keyboard_filter_drops_unpressable_admin_buttons(self):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup
        from zankode import services

        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("پنل", callback_data="a:panel"),
            InlineKeyboardButton("XUI", callback_data="a:xui"),
            InlineKeyboardButton("تنظیمات", callback_data="a:settings"),
            InlineKeyboardButton("خانه", callback_data="u:home"),
        ]])
        admin_kb = services.filter_admin_keyboard(ADMIN_ID, kb)
        admin_cb = [b.callback_data for row in admin_kb.inline_keyboard for b in row]
        self.assertIn("a:panel", admin_cb)
        self.assertIn("u:home", admin_cb)
        self.assertNotIn("a:xui", admin_cb)
        self.assertNotIn("a:settings", admin_cb)

        owner_kb = services.filter_admin_keyboard(OWNER_ID, kb)
        owner_cb = [b.callback_data for row in owner_kb.inline_keyboard for b in row]
        self.assertEqual(set(owner_cb), {"a:panel", "a:xui", "a:settings", "u:home"})

    def test_support_gets_customer_ops_only(self):
        for data in (
            "a:panel", "a:pending:0", "a:order:3", "a:approve:3",
            "a:tickets:0", "a:ticket:1", "a:wallets", "a:wapprove:2",
            "a:users", "a:user:5",
        ):
            self.assertTrue(roles.can(SUPPORT_ID, data), data)
        for data in (
            "a:broadcast", "a:target", "a:exports", "a:export:users",
            "a:plans", "a:padd", "a:stock", "a:coupons", "a:reports",
            "a:walletadj:5", "a:ublock:5",
            "a:settings", "a:xui", "a:backup", "a:admins",
            # Where money lands is an operations decision, not a support one.
            "a:pay", "a:cards", "a:crypto", "a:cryptorate", "a:cardact:1",
        ):
            self.assertFalse(roles.can(SUPPORT_ID, data), data)

    def test_admin_gets_operations_but_not_owner_tools(self):
        for data in (
            "a:plans", "a:padd", "a:stock", "a:coupons", "a:broadcast",
            "a:exports", "a:walletadj:5", "a:ublock:5", "a:targetseg:vip",
            "a:reports", "a:report:today",
            # Payment configuration belongs to the operational role.
            "a:pay", "a:cards", "a:cardsadd", "a:card:1", "a:cardact:1",
            "a:carddel:1", "a:carddelok:1", "a:cardedit:1:holder",
            "a:crypto", "a:cryptochain:tron", "a:cryptorate",
            "a:cryptottl", "a:cryptoseed:tron", "a:cryptorefresh",
            "a:paywithdraw", "a:paywithdrawset:tron", "a:payaddrs:tron",
            "a:payaddrs:tron:bal",
        ):
            self.assertTrue(roles.can(ADMIN_ID, data), data)
        for data in ("a:settings", "a:fj", "a:set:auto", "a:xui", "a:backup", "a:admins"):
            self.assertFalse(roles.can(ADMIN_ID, data), data)

    def test_owner_gets_everything_mapped(self):
        for cap, prefixes in roles.CAPABILITY_PREFIXES.items():
            for prefix in prefixes:
                self.assertTrue(roles.can(OWNER_ID, prefix), f"{cap}:{prefix}")

    def test_plain_user_is_denied(self):
        self.assertFalse(roles.can(PLAIN_ID, "a:panel"))

    def test_staged_actions_are_gated_by_capability(self):
        self.assertTrue(roles.can_action(SUPPORT_ID, "user_note"))
        self.assertTrue(roles.can_action(SUPPORT_ID, "ticket_reply"))
        self.assertFalse(roles.can_action(SUPPORT_ID, "broadcast"))
        self.assertFalse(roles.can_action(SUPPORT_ID, "wallet_adjust"))
        self.assertFalse(roles.can_action(SUPPORT_ID, "setting"))
        self.assertFalse(roles.can_action(SUPPORT_ID, "xui_new_client"))
        self.assertTrue(roles.can_action(ADMIN_ID, "broadcast"))
        self.assertTrue(roles.can_action(ADMIN_ID, "card_add"))
        self.assertTrue(roles.can_action(ADMIN_ID, "crypto_rate"))
        self.assertTrue(roles.can_action(ADMIN_ID, "crypto_withdraw"))
        self.assertFalse(roles.can_action(SUPPORT_ID, "card_add"))
        self.assertFalse(roles.can_action(SUPPORT_ID, "crypto_seedpool"))
        self.assertFalse(roles.can_action(SUPPORT_ID, "crypto_withdraw"))
        self.assertFalse(roles.can_action(ADMIN_ID, "setting"))
        self.assertTrue(roles.can_action(OWNER_ID, "setting"))
        self.assertFalse(roles.can_action(OWNER_ID, "unknown_action"))


class KeyboardFilterTests(_RoleTestBase):
    def _callbacks(self, markup):
        out = []
        for row in markup.inline_keyboard:
            for button in row:
                if getattr(button, "callback_data", None):
                    out.append(button.callback_data)
        return out

    def test_support_menu_hides_privileged_buttons(self):
        seen = self._callbacks(ui.admin_kb(SUPPORT_ID))
        self.assertIn("a:pending:0", seen)
        self.assertIn("a:tickets:0", seen)
        self.assertNotIn("a:stock", seen)
        self.assertNotIn("a:plans", seen)
        self.assertNotIn("a:settings", seen)
        self.assertNotIn("a:usericons", seen)
        self.assertNotIn("a:pay", seen)
        # The user-namespace exit button must survive filtering.
        self.assertIn("u:home", seen)
        # Everything admin-side still visible must actually be allowed.
        for data in seen:
            if data.startswith("a:"):
                self.assertTrue(roles.can(SUPPORT_ID, data), data)

    def test_admin_menu_hides_owner_only_buttons(self):
        seen = self._callbacks(ui.admin_kb(ADMIN_ID))
        self.assertIn("a:plans", seen)
        self.assertIn("a:pay", seen)
        self.assertNotIn("a:settings", seen)
        more = self._callbacks(ui.admin_more_kb(ADMIN_ID))
        self.assertIn("a:broadcast", more)
        self.assertNotIn("a:xui", more)
        self.assertNotIn("a:backup", more)
        self.assertNotIn("a:admins", more)
        for data in seen + more:
            if data.startswith("a:"):
                self.assertTrue(roles.can(ADMIN_ID, data), data)

    def test_owner_menu_is_complete(self):
        seen = self._callbacks(ui.admin_kb(OWNER_ID))
        more = self._callbacks(ui.admin_more_kb(OWNER_ID))
        self.assertIn("a:settings", seen)
        for data in ("a:xui", "a:backup", "a:admins"):
            self.assertIn(data, more)

    def test_menu_and_gate_agree_for_every_role(self):
        for uid in (OWNER_ID, ADMIN_ID, SUPPORT_ID):
            for markup in (ui.admin_kb(uid), ui.admin_more_kb(uid)):
                for data in self._callbacks(markup):
                    if data.startswith("a:"):
                        self.assertTrue(roles.can(uid, data), f"{uid}:{data}")


class _FakeBot:
    def __init__(self):
        self.messages = []
        self.photos = []

    async def send_message(self, chat_id, text, **kwargs):
        self.messages.append((chat_id, text))
        return object()

    async def send_photo(self, chat_id, file_id, **kwargs):
        self.photos.append((chat_id, file_id))
        return object()


class NotificationFanOutTests(_RoleTestBase):
    def test_capability_targets_owner_plus_holders(self):
        receipts = roles.admin_ids_with(roles.CAP_RECEIPTS)
        self.assertEqual(receipts[0], OWNER_ID)
        self.assertIn(ADMIN_ID, receipts)
        self.assertIn(SUPPORT_ID, receipts)

        settings = roles.admin_ids_with(roles.CAP_SETTINGS)
        self.assertEqual(settings, [OWNER_ID])

        xui = roles.admin_ids_with(roles.CAP_XUI)
        self.assertEqual(xui, [OWNER_ID])

    def test_revoked_admin_stops_receiving_work(self):
        storage.revoke_admin(ADMIN_ID, actor=OWNER_ID)
        self.assertNotIn(ADMIN_ID, roles.admin_ids_with(roles.CAP_RECEIPTS))

    def test_notify_admins_reaches_every_holder(self):
        bot = _FakeBot()
        context = SimpleNamespace(bot=bot)
        import asyncio
        sent = asyncio.run(
            notify.notify_admins(context, roles.CAP_RECEIPTS, "🧾 فیش جدید")
        )
        self.assertEqual(sent, 3)
        self.assertEqual({cid for cid, _ in bot.messages}, {OWNER_ID, ADMIN_ID, SUPPORT_ID})

    def test_notify_admins_accepts_a_bare_bot(self):
        bot = _FakeBot()
        import asyncio
        sent = asyncio.run(notify.notify_admins(bot, roles.CAP_SETTINGS, "تنظیمات"))
        self.assertEqual(sent, 1)
        self.assertEqual(bot.messages[0][0], OWNER_ID)


class _FakeQuery:
    def __init__(self, uid, data):
        self.data = data
        self.from_user = SimpleNamespace(id=uid, username=f"u{uid}", full_name=f"U{uid}")
        self.message = SimpleNamespace(chat=SimpleNamespace(type="private"), reply_text=_async_none)
        self.answers = []

    async def answer(self, text="", show_alert=False):
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text="", **kwargs):
        self.edited = (text, kwargs.get("reply_markup"))
        return None


async def _async_none(*args, **kwargs):
    return None


def _router_context():
    return SimpleNamespace(
        bot=SimpleNamespace(send_message=_async_none),
        application=SimpleNamespace(bot_data={}),
    )


class RouterGateTests(_RoleTestBase):
    """The real dispatcher gate, not just the predicate."""

    def _run(self, uid, data):
        import asyncio
        from unittest.mock import AsyncMock, patch as mock_patch
        from zankode.handlers import router

        q = _FakeQuery(uid, data)
        update = SimpleNamespace(callback_query=q)
        context = _router_context()
        with mock_patch.object(router, "admin_callback", new=AsyncMock()) as dispatched:
            asyncio.run(router.callbacks(update, context))
        return q, dispatched

    def test_support_is_blocked_from_broadcast(self):
        q, dispatched = self._run(SUPPORT_ID, "a:broadcast")
        dispatched.assert_not_awaited()
        self.assertTrue(q.answers and q.answers[-1][1], q.answers)

    def test_support_reaches_receipts(self):
        q, dispatched = self._run(SUPPORT_ID, "a:pending:0")
        dispatched.assert_awaited_once()

    def test_admin_is_blocked_from_settings(self):
        q, dispatched = self._run(ADMIN_ID, "a:settings")
        dispatched.assert_not_awaited()

    def test_owner_reaches_settings(self):
        q, dispatched = self._run(OWNER_ID, "a:settings")
        dispatched.assert_awaited_once()

    def test_plain_user_is_blocked_entirely(self):
        q, dispatched = self._run(PLAIN_ID, "a:panel")
        dispatched.assert_not_awaited()

    def test_denied_callback_is_audited(self):
        self._run(SUPPORT_ID, "a:broadcast")
        with storage.db() as conn:
            row = conn.execute(
                "SELECT * FROM audit WHERE action='admin_deny' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(int(row["actor_id"]), SUPPORT_ID)
        self.assertIn("broadcast.send", row["details"])

    def test_blocked_admin_loses_panel_access(self):
        storage.set_block(SUPPORT_ID, True)
        q, dispatched = self._run(SUPPORT_ID, "a:pending:0")
        dispatched.assert_not_awaited()
        self.assertTrue(q.answers and q.answers[-1][1], q.answers)

    def test_owner_can_promote_through_the_real_dispatcher(self):
        import asyncio
        from zankode.handlers import router

        q = _FakeQuery(OWNER_ID, f"a:agrant:{PLAIN_ID}:{storage.ROLE_SUPPORT}")
        update = SimpleNamespace(callback_query=q)
        asyncio.run(router.callbacks(update, _router_context()))
        self.assertEqual(storage.role_of(PLAIN_ID), storage.ROLE_SUPPORT)
        with storage.db() as conn:
            row = conn.execute(
                "SELECT * FROM audit WHERE action='admin_grant' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(int(row["actor_id"]), OWNER_ID)
        self.assertIn(f"{PLAIN_ID}:{storage.ROLE_SUPPORT}", row["details"])

    def test_owner_cannot_promote_themselves(self):
        import asyncio
        from zankode.handlers import router

        q = _FakeQuery(OWNER_ID, f"a:agrant:{OWNER_ID}:{storage.ROLE_ADMIN}")
        update = SimpleNamespace(callback_query=q)
        asyncio.run(router.callbacks(update, _router_context()))
        self.assertEqual(storage.role_of(OWNER_ID), storage.ROLE_OWNER)
        self.assertTrue(q.answers and q.answers[-1][1], q.answers)

    def test_support_cannot_reach_role_management(self):
        q, dispatched = self._run(SUPPORT_ID, f"a:agrant:{PLAIN_ID}:{storage.ROLE_ADMIN}")
        dispatched.assert_not_awaited()
        self.assertIsNone(storage.role_of(PLAIN_ID))

    def test_revoked_role_loses_access_on_next_callback(self):
        self._run(SUPPORT_ID, "a:pending:0")
        storage.revoke_admin(SUPPORT_ID, actor=OWNER_ID)
        q, dispatched = self._run(SUPPORT_ID, "a:pending:0")
        dispatched.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
