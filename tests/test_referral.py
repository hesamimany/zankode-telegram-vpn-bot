# -*- coding: utf-8 -*-
"""Referral program: per-join frozen rate, invite ceiling, buyer bonus, milestones.

The money paths here (frozen rate, invite ceiling, one-time bonus, milestone
coupon) are why this file exists: a wrong rate silently pays the wrong amount to
the wrong person.
"""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from zankode import config as zconfig
from zankode import storage
from zankode.handlers import admin as admin_handlers
from zankode.handlers import admin_views, commands
from zankode.handlers import messages as message_handlers
from zankode.handlers import user as user_handlers


class _FakeBot:
    def __init__(self):
        self.username = "zankodebot"
        self.messages = []

    async def send_message(self, *args, **kwargs):
        self.messages.append((args, kwargs))
        return object()

    async def get_me(self):
        return SimpleNamespace(username=self.username)


class _FakeMessage:
    def __init__(self, text=None):
        self.text = text
        self.texts = []
        self.kwargs = []

    async def reply_text(self, text, **kwargs):
        self.texts.append(text)
        self.kwargs.append(kwargs)
        return object()


class _FakeChat:
    type = "private"


def _user(uid: int, name: str, username: str | None = None):
    return SimpleNamespace(
        id=uid, username=username, full_name=name, first_name=name
    )


class ReferralPayoutTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._old_db_path = storage.DB_PATH
        self._tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        with storage.db() as c:
            self.plan = c.execute(
                "SELECT * FROM plans ORDER BY price LIMIT 1"
            ).fetchone()
        self.price = int(self.plan["price"])
        for uid, name in ((101, "Ali"), (202, "Sara"), (303, "Reza"), (404, "Nima")):
            storage.upsert_user(_user(uid, name))

    async def asyncTearDown(self):
        storage.DB_PATH = self._old_db_path
        self._tmp.cleanup()

    def _complete_order(self, uid: int) -> int:
        oid = storage.create_order(uid, self.plan)
        storage.update_status(oid, storage.COMPLETED, completed=True)
        return oid

    # -- registration -----------------------------------------------------
    def test_registration_rules(self):
        self.assertFalse(storage.register_referral(101, 101))          # self
        self.assertFalse(storage.register_referral(202, 999_999))      # unknown
        with storage.db() as c:
            c.execute("UPDATE users SET is_blocked=1 WHERE user_id=303")
        self.assertFalse(storage.register_referral(202, 303))          # blocked
        self.assertTrue(storage.register_referral(202, 101))
        self.assertFalse(storage.register_referral(202, 101))          # same pair again

    def test_a_joined_user_keeps_their_first_referrer(self):
        self.assertTrue(storage.register_referral(202, 101))
        self.assertFalse(storage.register_referral(202, 303))
        with storage.db() as c:
            row = c.execute(
                "SELECT referrer_user_id FROM referrals WHERE referred_user_id=202"
            ).fetchone()
        self.assertEqual(int(row["referrer_user_id"]), 101)

    # -- frozen rate ------------------------------------------------------
    def test_rate_is_frozen_at_join_time(self):
        storage.set_setting("referral_commission_percent", "5")
        storage.register_referral(202, 101)
        storage.set_setting("referral_commission_percent", "10")

        reward = storage.apply_referral_wallet_rewards(self._complete_order(202))
        self.assertEqual(reward["rate"], 5)
        self.assertEqual(reward["commission"], self.price * 5 // 100)
        self.assertEqual(storage.wallet_balance(101), self.price * 5 // 100)

    def test_lowering_the_rate_leaves_earlier_referrals_alone(self):
        storage.register_referral(202, 101)          # frozen at the default 10%
        storage.set_setting("referral_commission_percent", "2")
        storage.register_referral(303, 101)          # this one freezes 2%

        first = storage.apply_referral_wallet_rewards(self._complete_order(202))
        second = storage.apply_referral_wallet_rewards(self._complete_order(303))
        self.assertEqual(first["rate"], 10)
        self.assertEqual(second["rate"], 2)
        self.assertEqual(
            storage.wallet_balance(101),
            self.price * 10 // 100 + self.price * 2 // 100,
        )

    def test_legacy_referral_without_a_stored_rate_uses_the_live_setting(self):
        storage.register_referral(202, 101)
        with storage.db() as c:
            c.execute("UPDATE referrals SET rate_percent=NULL WHERE referred_user_id=202")
        storage.set_setting("referral_commission_percent", "20")
        reward = storage.apply_referral_wallet_rewards(self._complete_order(202))
        self.assertEqual(reward["rate"], 20)

    def test_locked_rates_are_listed_per_referrer(self):
        storage.register_referral(202, 101)
        storage.set_setting("referral_commission_percent", "4")
        storage.register_referral(303, 101)
        self.assertEqual(
            storage.referral_locked_rates(101),
            [{"rate": 4, "count": 1}, {"rate": 10, "count": 1}],
        )

    # -- invite ceiling ---------------------------------------------------
    def test_invite_ceiling_stops_paying_after_the_first_n_invites(self):
        storage.set_setting("referral_max_invites", "1")
        storage.register_referral(202, 101)          # invite 1 — earns
        storage.register_referral(303, 101)          # invite 2 — over the ceiling

        first = storage.apply_referral_wallet_rewards(self._complete_order(202))
        second = storage.apply_referral_wallet_rewards(self._complete_order(303))

        self.assertEqual(first["commission"], self.price * 10 // 100)
        self.assertEqual(first["capped"], "")
        self.assertEqual(second["commission"], 0)
        self.assertEqual(second["capped"], "invite_cap")
        self.assertEqual(storage.wallet_balance(101), self.price * 10 // 100)
        # The over-ceiling buyer keeps their own first-purchase bonus.
        self.assertEqual(second["buyer_bonus"], 10_000)

    def test_zero_ceiling_pays_every_invite(self):
        storage.set_setting("referral_max_invites", "0")
        for uid in (202, 303, 404):
            storage.register_referral(uid, 101)
            storage.apply_referral_wallet_rewards(self._complete_order(uid))
        self.assertEqual(
            storage.wallet_balance(101), 3 * (self.price * 10 // 100)
        )

    def test_wallet_stats_report_the_ceiling(self):
        storage.set_setting("referral_max_invites", "2")
        for uid in (202, 303, 404):
            storage.register_referral(uid, 101)
        stats = storage.referral_wallet_stats(101)
        self.assertEqual(stats["invited"], 3)
        self.assertEqual(stats["max_invites"], 2)
        self.assertEqual(stats["earning"], 2)

    # -- order payouts ----------------------------------------------------
    def test_single_referral_pays_commission_plus_buyer_bonus(self):
        storage.register_referral(202, 101)
        reward = storage.apply_referral_wallet_rewards(self._complete_order(202))

        commission = self.price * 10 // 100
        self.assertEqual(reward["commission"], commission)
        self.assertEqual(reward["rate"], 10)
        self.assertEqual(reward["buyer_bonus"], 10_000)
        self.assertEqual(storage.wallet_balance(101), commission)
        self.assertEqual(storage.wallet_balance(202), 10_000)
        ledger = [tx["tx_type"] for tx in storage.wallet_transactions(101)]
        self.assertIn("referral_commission", ledger)

    def test_payout_is_idempotent_per_order(self):
        storage.register_referral(202, 101)
        oid = self._complete_order(202)

        first = storage.apply_referral_wallet_rewards(oid)
        second = storage.apply_referral_wallet_rewards(oid)
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual(storage.wallet_balance(101), first["commission"])
        self.assertEqual(storage.wallet_balance(202), 10_000)

    def test_nobody_pays_when_there_is_no_referrer(self):
        oid = self._complete_order(202)
        self.assertIsNone(storage.apply_referral_wallet_rewards(oid))
        self.assertEqual(storage.wallet_balance(202), 0)

    def test_pending_order_never_pays(self):
        storage.register_referral(202, 101)
        oid = storage.create_order(202, self.plan)
        self.assertIsNone(storage.apply_referral_wallet_rewards(oid))
        self.assertEqual(storage.wallet_balance(101), 0)

    def test_blocked_referrer_earns_nothing_but_the_buyer_keeps_the_bonus(self):
        storage.register_referral(202, 101)
        with storage.db() as c:
            c.execute("UPDATE users SET is_blocked=1 WHERE user_id=101")
        reward = storage.apply_referral_wallet_rewards(self._complete_order(202))
        self.assertEqual(reward["commission"], 0)
        self.assertEqual(reward["capped"], "blocked")
        self.assertEqual(storage.wallet_balance(101), 0)
        self.assertEqual(reward["buyer_bonus"], 10_000)

    def test_buyer_bonus_only_lands_once(self):
        storage.register_referral(202, 101)
        first = storage.apply_referral_wallet_rewards(self._complete_order(202))
        second = storage.apply_referral_wallet_rewards(self._complete_order(202))
        self.assertEqual(first["buyer_bonus"], 10_000)
        self.assertEqual(second["buyer_bonus"], 0)
        self.assertEqual(storage.wallet_balance(202), 10_000)

    def test_bonus_scales_with_the_purchase_and_the_cap(self):
        storage.set_setting("referral_buyer_bonus_percent", "10")
        storage.set_setting("referral_buyer_bonus", "5000")
        storage.register_referral(202, 101)
        reward = storage.apply_referral_wallet_rewards(self._complete_order(202))
        self.assertEqual(reward["buyer_bonus"], min(5000, self.price * 10 // 100))

    def test_disabled_program_pays_nothing(self):
        storage.set_setting("referral_enabled", "0")
        storage.register_referral(202, 101)
        oid = self._complete_order(202)
        self.assertIsNone(storage.apply_referral_wallet_rewards(oid))
        self.assertEqual(storage.wallet_balance(101), 0)
        self.assertEqual(storage.wallet_balance(202), 0)

    def test_wallet_stats_exclude_blocked_invitees(self):
        storage.register_referral(202, 101)
        storage.register_referral(303, 101)
        storage.apply_referral_wallet_rewards(self._complete_order(202))
        with storage.db() as c:
            c.execute("UPDATE users SET is_blocked=1 WHERE user_id=303")
        stats = storage.referral_wallet_stats(101)
        self.assertEqual(stats["invited"], 1)
        self.assertEqual(stats["buyers"], 1)
        self.assertEqual(stats["orders"], 1)
        self.assertEqual(stats["earned"], self.price * 10 // 100)


class ReferralMilestoneTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._old_db_path = storage.DB_PATH
        self._tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        with storage.db() as c:
            self.plan = c.execute(
                "SELECT * FROM plans ORDER BY price LIMIT 1"
            ).fetchone()
        for uid, name in ((101, "Ali"), (202, "Sara"), (303, "Reza"), (404, "Nima")):
            storage.upsert_user(_user(uid, name))
        storage.set_setting("referral_milestone_invites", "2")
        storage.set_setting("referral_milestone_buys", "1")

    async def asyncTearDown(self):
        storage.DB_PATH = self._old_db_path
        self._tmp.cleanup()

    def _paid_purchase(self, uid: int) -> None:
        oid = storage.create_order(uid, self.plan)
        storage.update_status(oid, storage.COMPLETED, completed=True)
        storage.apply_referral_wallet_rewards(oid)

    def test_invite_track_unlocks_a_milestone(self):
        storage.register_referral(202, 101)
        self.assertFalse(storage.referral_stats(101)["claimable"])
        storage.register_referral(303, 101)

        stats = storage.referral_stats(101)
        self.assertTrue(stats["claimable"])
        self.assertTrue(stats["invite_hit"])
        self.assertFalse(stats["buy_hit"])

    def test_purchase_track_unlocks_a_milestone(self):
        storage.register_referral(202, 101)
        self._paid_purchase(202)
        stats = storage.referral_stats(101)
        self.assertTrue(stats["claimable"])
        self.assertTrue(stats["buy_hit"])
        self.assertFalse(stats["invite_hit"])

    def test_zero_target_disables_that_track(self):
        storage.set_setting("referral_milestone_invites", "0")
        storage.register_referral(202, 101)
        stats = storage.referral_stats(101)
        self.assertEqual(stats["join_goal"], 0)
        self.assertFalse(stats["claimable"])

    def test_claim_issues_an_owner_bound_single_use_coupon(self):
        storage.register_referral(202, 101)
        storage.register_referral(303, 101)

        ok, code = storage.claim_referral_reward(101)
        self.assertTrue(ok, code)
        self.assertTrue(code.startswith("REF101"))

        with storage.db() as c:
            coupon = c.execute(
                "SELECT * FROM coupons WHERE code=? COLLATE NOCASE", (code,)
            ).fetchone()
        self.assertEqual(coupon["kind"], "percent")
        self.assertEqual(int(coupon["value"]), 10)
        self.assertEqual(int(coupon["owner_user_id"]), 101)
        self.assertEqual(int(coupon["max_uses"]), 1)
        self.assertTrue(coupon["expires_at"])

        rows = storage.referral_reward_rows(101)
        self.assertEqual(len(rows), 1)
        self.assertEqual(int(rows[0]["milestone"]), 1)

    def test_a_milestone_cannot_be_claimed_twice(self):
        storage.register_referral(202, 101)
        storage.register_referral(303, 101)
        ok, _ = storage.claim_referral_reward(101)
        self.assertTrue(ok)

        again, message = storage.claim_referral_reward(101)
        self.assertFalse(again)
        self.assertIn("آماده نیست", message)
        self.assertEqual(len(storage.referral_reward_rows(101)), 1)

    def test_claim_without_progress_is_refused(self):
        ok, message = storage.claim_referral_reward(101)
        self.assertFalse(ok)
        self.assertTrue(message)
        self.assertEqual(storage.referral_reward_rows(101), [])

    def test_milestones_are_cumulative(self):
        for uid in (202, 303, 404):
            storage.register_referral(uid, 101)
        ok, _ = storage.claim_referral_reward(101)
        self.assertTrue(ok)

        # Milestone 2 needs four invites with a target of two.
        stats = storage.referral_stats(101)
        self.assertEqual(stats["next_milestone"], 2)
        self.assertEqual(stats["join_goal"], 4)
        self.assertFalse(stats["claimable"])

    def test_disabled_milestones_never_unlock(self):
        storage.set_setting("referral_milestone_enabled", "0")
        storage.register_referral(202, 101)
        storage.register_referral(303, 101)
        stats = storage.referral_stats(101)
        self.assertFalse(stats["claimable"])
        ok, _ = storage.claim_referral_reward(101)
        self.assertFalse(ok)


class ReferralHandlerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._old_db_path = storage.DB_PATH
        self._tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        for uid, name in ((101, "Ali"), (202, "Sara"), (303, "Reza")):
            storage.upsert_user(_user(uid, name))
        self.bot = _FakeBot()

    async def asyncTearDown(self):
        storage.DB_PATH = self._old_db_path
        self._tmp.cleanup()

    def _update(self, uid: int, name: str = "New"):
        message = _FakeMessage()
        update = SimpleNamespace(
            effective_user=_user(uid, name),
            effective_chat=_FakeChat(),
            effective_message=message,
        )
        return update, message

    async def _start(self, uid: int, args, name: str = "New"):
        update, message = self._update(uid, name)
        context = SimpleNamespace(args=list(args), bot=self.bot)
        await commands.start(update, context)
        return message

    async def test_deep_link_registers_a_new_user_and_freezes_the_rate(self):
        message = await self._start(404, ["ref_101"], "Nima")

        with storage.db() as c:
            row = c.execute(
                "SELECT referrer_user_id,rate_percent FROM referrals "
                "WHERE referred_user_id=404"
            ).fetchone()
        self.assertEqual(int(row["referrer_user_id"]), 101)
        self.assertEqual(int(row["rate_percent"]), 10)
        self.assertTrue(any("دعوت ثبت شد" in t for t in message.texts))

    async def test_a_later_click_by_a_joined_user_is_ignored(self):
        await self._start(404, ["ref_101"], "Nima")
        await self._start(404, ["ref_303"], "Nima")
        with storage.db() as c:
            rows = c.execute(
                "SELECT referrer_user_id FROM referrals WHERE referred_user_id=404"
            ).fetchall()
        self.assertEqual([int(r[0]) for r in rows], [101])

    async def test_referrer_is_notified_that_a_friend_joined(self):
        await self._start(404, ["ref_101"], "Nima")
        self.assertTrue(
            any(args[0] == 101 for args, _ in self.bot.messages),
            self.bot.messages,
        )

    async def test_referral_screen_renders_link_rate_and_ceiling(self):
        storage.set_setting("referral_max_invites", "5")
        storage.register_referral(202, 101)
        update, message = self._update(101, "Ali")
        await commands.cmd_ref(update, SimpleNamespace(args=[], bot=self.bot))

        text = message.texts[-1]
        self.assertIn("?start=ref_101", text)
        self.assertIn("دعوت‌شده‌ها", text)
        self.assertIn("قفل می‌شود", text)                 # frozen-rate note
        self.assertIn("🔒", text)                         # locked rate line
        self.assertIn("از <b>5</b> دعوت", text)           # invite ceiling progress
        self.assertIsNotNone(message.kwargs[-1]["reply_markup"])

    async def test_claim_button_issues_the_code(self):
        storage.set_setting("referral_milestone_invites", "1")
        storage.register_referral(202, 101)

        rendered = {}

        async def fake_edit(q, text, kb=None):
            rendered["text"] = text
            rendered["kb"] = kb

        async def fake_answer(*args, **kwargs):
            rendered["answer"] = args[0] if args else ""

        with mock.patch.object(user_handlers, "edit", fake_edit), \
             mock.patch.object(user_handlers, "answer", fake_answer):
            await user_handlers.user_callback(
                SimpleNamespace(
                    data="u:refclaim",
                    from_user=_user(101, "Ali"),
                    message=_FakeMessage(),
                    answer=fake_answer,
                    edit_message_text=fake_edit,
                ),
                SimpleNamespace(bot=self.bot, user_data={}),
                "u:refclaim",
            )

        self.assertIn("REF101", rendered["text"])
        self.assertEqual(len(storage.referral_reward_rows(101)), 1)

    async def test_wallet_screen_shows_persian_labels_and_jalali_dates(self):
        storage.register_referral(202, 101)
        with storage.db() as c:
            plan = c.execute("SELECT * FROM plans ORDER BY price LIMIT 1").fetchone()
        oid = storage.create_order(202, plan)
        storage.update_status(oid, storage.COMPLETED, completed=True)
        storage.apply_referral_wallet_rewards(oid)

        rendered = {}

        async def fake_edit(q, text, kb=None):
            rendered["text"] = text

        async def fake_answer(*args, **kwargs):
            pass

        with mock.patch.object(user_handlers, "edit", fake_edit), \
             mock.patch.object(user_handlers, "answer", fake_answer):
            await user_handlers.user_callback(
                SimpleNamespace(
                    data="u:wallet",
                    from_user=_user(101, "Ali"),
                    message=_FakeMessage(),
                    answer=fake_answer,
                    edit_message_text=fake_edit,
                ),
                SimpleNamespace(bot=self.bot, user_data={}),
                "u:wallet",
            )

        self.assertIn("کمیسیون دعوت", rendered["text"])
        self.assertNotIn("referral_commission", rendered["text"])
        self.assertNotIn("-", rendered["text"].split("•")[-1].strip())


class ReferralAdminTest(unittest.TestCase):
    def setUp(self):
        self._old_db_path = storage.DB_PATH
        self._tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        for uid, name in ((101, "Ali"), (202, "Sara"), (303, "Reza")):
            storage.upsert_user(_user(uid, name))
        with storage.db() as c:
            self.plan = c.execute("SELECT * FROM plans ORDER BY price LIMIT 1").fetchone()

    def tearDown(self):
        storage.DB_PATH = self._old_db_path
        self._tmp.cleanup()

    def test_summary_reports_totals_rates_and_top_referrers(self):
        storage.register_referral(202, 101)
        oid = storage.create_order(202, self.plan)
        storage.update_status(oid, storage.COMPLETED, completed=True)
        storage.apply_referral_wallet_rewards(oid)

        summary = storage.referral_admin_summary()
        self.assertEqual(summary["referrers"], 1)
        self.assertEqual(summary["invited"], 1)
        self.assertEqual(summary["orders"], 1)
        self.assertEqual(summary["paid"], int(self.plan["price"]) * 10 // 100)
        self.assertEqual(summary["bonuses"], 10_000)
        self.assertEqual(summary["rates"], [{"rate": 10, "count": 1}])
        self.assertEqual(summary["top"][0]["uid"], 101)

    def test_settings_are_admin_editable_and_clamped(self):
        storage.set_setting("referral_commission_percent", "250")
        storage.set_setting("referral_buyer_bonus_percent", "-5")
        cfg = storage.referral_settings()
        self.assertEqual(cfg["percent"], 100)
        self.assertEqual(cfg["buyer_bonus_percent"], 0)
        self.assertEqual(cfg["milestone_invites"], 10)
        self.assertEqual(cfg["max_invites"], 0)

    def test_existing_referrals_get_a_rate_when_the_column_is_added(self):
        storage.register_referral(202, 101)
        with storage.db() as c:
            c.execute("UPDATE referrals SET rate_percent=NULL")
        storage.set_setting("referral_commission_percent", "7")

        storage.init_db()                        # adds/backfills the column

        with storage.db() as c:
            row = c.execute(
                "SELECT rate_percent FROM referrals WHERE referred_user_id=202"
            ).fetchone()
        self.assertEqual(int(row["rate_percent"]), 7)


class ReferralAdminUiTest(unittest.IsolatedAsyncioTestCase):
    ADMIN_ID = 900

    async def asyncSetUp(self):
        self._old_db_path = storage.DB_PATH
        self._old_admin_id = storage.ADMIN_USER_ID
        self._old_config_admin_id = zconfig.ADMIN_USER_ID
        storage.ADMIN_USER_ID = self.ADMIN_ID
        zconfig.ADMIN_USER_ID = self.ADMIN_ID
        storage.invalidate_role_cache()
        self._tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        for uid, name in ((101, "Ali"), (202, "Sara")):
            storage.upsert_user(_user(uid, name))
        with storage.db() as c:
            plan = c.execute("SELECT * FROM plans ORDER BY price LIMIT 1").fetchone()
        storage.register_referral(202, 101)
        oid = storage.create_order(202, plan)
        storage.update_status(oid, storage.COMPLETED, completed=True)
        storage.apply_referral_wallet_rewards(oid)
        self.bot = _FakeBot()

    async def asyncTearDown(self):
        storage.DB_PATH = self._old_db_path
        storage.ADMIN_USER_ID = self._old_admin_id
        zconfig.ADMIN_USER_ID = self._old_config_admin_id
        storage.invalidate_role_cache()
        self._tmp.cleanup()

    async def test_admin_screen_shows_totals_settings_and_rates(self):
        rendered = {}

        async def fake_edit(q, text, kb=None):
            rendered["text"] = text
            rendered["kb"] = kb

        with mock.patch.object(admin_views, "edit", fake_edit):
            await admin_views.render_referral_admin(SimpleNamespace())

        self.assertIn("برنامه دعوت", rendered["text"])
        self.assertIn("مجموع کمیسیون", rendered["text"])
        self.assertIn("ورودی‌های جدید", rendered["text"])
        self.assertIn("درصدهای قفل‌شده", rendered["text"])
        callbacks = [
            b.callback_data for row in rendered["kb"].inline_keyboard for b in row
        ]
        self.assertIn("a:refset:percent", callbacks)
        self.assertIn("a:refset:maxinvites", callbacks)
        self.assertIn("a:reftoggle", callbacks)

    async def test_admin_callback_opens_the_invite_ceiling_prompt(self):
        rendered = {}

        async def fake_edit(q, text, kb=None):
            rendered["text"] = text

        async def fake_answer(*args, **kwargs):
            pass

        q = SimpleNamespace(from_user=_user(self.ADMIN_ID, "Owner"), message=_FakeMessage())
        with mock.patch.object(admin_handlers, "edit", fake_edit), \
             mock.patch.object(admin_handlers, "answer", fake_answer):
            await admin_handlers.admin_callback(
                q, SimpleNamespace(bot=self.bot), "a:refset:maxinvites"
            )

        self.assertEqual(storage.get_action(self.ADMIN_ID)["action"], "ref_max_invites")
        self.assertIn("دعوت", rendered["text"])

    async def test_typed_ceiling_is_saved_and_the_action_cleared(self):
        storage.set_action(self.ADMIN_ID, "ref_max_invites")
        message = _FakeMessage("50")
        update = SimpleNamespace(
            effective_user=_user(self.ADMIN_ID, "Owner"),
            effective_chat=_FakeChat(),
            effective_message=message,
            get_bot=lambda: self.bot,
        )
        context = SimpleNamespace(
            bot=self.bot, user_data={}, application=SimpleNamespace(bot_data={})
        )

        await message_handlers.messages(update, context)

        self.assertEqual(storage.setting("referral_max_invites"), "50")
        self.assertEqual(storage.referral_settings()["max_invites"], 50)
        self.assertIsNone(storage.get_action(self.ADMIN_ID))

    async def test_out_of_range_input_is_refused(self):
        storage.set_action(self.ADMIN_ID, "ref_percent")
        message = _FakeMessage("۵۰۰")
        update = SimpleNamespace(
            effective_user=_user(self.ADMIN_ID, "Owner"),
            effective_chat=_FakeChat(),
            effective_message=message,
            get_bot=lambda: self.bot,
        )

        await message_handlers.messages(
            update,
            SimpleNamespace(bot=self.bot, user_data={},
                            application=SimpleNamespace(bot_data={})),
        )

        self.assertEqual(storage.setting("referral_commission_percent", "10"), "10")
        self.assertEqual(storage.get_action(self.ADMIN_ID)["action"], "ref_percent")


if __name__ == "__main__":
    unittest.main()