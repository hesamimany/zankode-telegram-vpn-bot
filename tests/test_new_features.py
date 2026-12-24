# -*- coding: utf-8 -*-
"""Coverage for the reliability upgrades and the new feature set."""

from __future__ import annotations

import csv
import importlib.util
import logging
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from zankode import config, i18n, migrations, services, storage
from zankode.features import analytics, auto_renew, backup, campaigns, loyalty
from zankode.features import observability, portal, support_quality, usage
from zankode.features import wallet_ops
from zankode.utils import db_dt, iran_now, now


class _User:
    def __init__(self, uid, name=None):
        self.id = uid
        self.username = f"u{uid}"
        self.full_name = name or f"User {uid}"
        self.first_name = name or f"User {uid}"
        self.last_name = ""


class _FakeBot:
    def __init__(self, fail_after: int = -1):
        self.sent = []
        self.documents = []
        self.edits = []
        self.actions = []
        self.fail_after = fail_after
        self._count = 0
        self.next_id = 1000

    def _msg(self, chat_id):
        self.next_id += 1
        return SimpleNamespace(message_id=self.next_id, chat=SimpleNamespace(id=chat_id))

    async def send_message(self, chat_id=None, text=None, **kwargs):
        if chat_id is None:
            chat_id = kwargs.get("chat_id")
        self._count += 1
        if self.fail_after >= 0 and self._count > self.fail_after:
            from telegram.error import TelegramError
            raise TelegramError("simulated")
        self.sent.append((chat_id, text, kwargs))
        return self._msg(chat_id)

    async def send_document(self, chat_id=None, document=None, **kwargs):
        if chat_id is None:
            chat_id = kwargs.get("chat_id")
        self.documents.append((chat_id, document, kwargs))
        return self._msg(chat_id)

    async def copy_message(self, chat_id=None, from_chat_id=None, message_id=None, **kwargs):
        self.sent.append((chat_id, kwargs.get("caption", ""), kwargs))
        return self._msg(chat_id)

    async def edit_message_reply_markup(self, chat_id=None, message_id=None, reply_markup=None, **kwargs):
        self.edits.append((chat_id, message_id, reply_markup))
        return True

    async def edit_message_text(self, chat_id=None, message_id=None, text=None, **kwargs):
        self.edits.append((chat_id, message_id, text))
        return True

    async def set_message_reaction(self, **kwargs):
        self.actions.append(kwargs)
        return True


def _make_plan(title="Plan", price=100000, *, mode="inventory", **kw):
    ts = now()
    with storage.db() as c:
        cur = c.execute(
            "INSERT INTO plans(title,price,description,duration_days,created_at,updated_at,"
            "provision_mode,xui_inbound_ids,xui_traffic_gb,xui_ip_limit) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (title, int(price), "", kw.get("duration_days", 30), ts, ts,
             mode, kw.get("xui_inbound_ids", "1"), kw.get("xui_traffic_gb", 0),
             kw.get("xui_ip_limit", 1)),
        )
        return int(cur.lastrowid)


def _complete_order(oid, *, expires_in_hours: float = 24 * 30, config_text=""):
    storage.update_status(oid, storage.COMPLETED, completed=True, approved=True)
    exp = db_dt(iran_now() + timedelta(hours=expires_in_hours))
    with storage.db() as c:
        c.execute(
            "UPDATE orders SET expires_at=?,service_activated_at=?,purchased_at=?,"
            "delivered_config=CASE WHEN ?<>'' THEN ? ELSE delivered_config END WHERE id=?",
            (exp, now(), now(), config_text, config_text, int(oid)),
        )
    return oid


class _DBBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_path = storage.DB_PATH
        self.old_admin = storage.ADMIN_USER_ID
        self.old_cfg_admin = config.ADMIN_USER_ID
        storage.DB_PATH = Path(self.tmp.name) / "config_shop.db"
        storage.ADMIN_USER_ID = 900
        config.ADMIN_USER_ID = 900
        storage.invalidate_role_cache()
        storage.init_db()
        for uid in (501, 502, 901, 902):
            storage.upsert_user(_User(uid))

    def tearDown(self):
        storage.DB_PATH = self.old_path
        storage.ADMIN_USER_ID = self.old_admin
        config.ADMIN_USER_ID = self.old_cfg_admin
        storage.invalidate_role_cache()
        self.tmp.cleanup()


class _AsyncDBBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_path = storage.DB_PATH
        self.old_admin = storage.ADMIN_USER_ID
        self.old_cfg_admin = config.ADMIN_USER_ID
        storage.DB_PATH = Path(self.tmp.name) / "config_shop.db"
        storage.ADMIN_USER_ID = 900
        config.ADMIN_USER_ID = 900
        storage.invalidate_role_cache()
        storage.init_db()
        for uid in (501, 502, 701, 702, 901, 902):
            storage.upsert_user(_User(uid))

    async def asyncTearDown(self):
        storage.DB_PATH = self.old_path
        storage.ADMIN_USER_ID = self.old_admin
        config.ADMIN_USER_ID = self.old_cfg_admin
        storage.invalidate_role_cache()
        self.tmp.cleanup()


class MigrationAndSettingsTests(_DBBase):
    def test_migrations_are_recorded_and_idempotent(self):
        with storage.db() as c:
            applied = migrations.applied_versions(c)
            tables = {
                r["name"] for r in c.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
        self.assertEqual(applied, set(range(1, migrations.LATEST_VERSION + 1)))
        self.assertIn("schema_migrations", tables)
        for table in ("loyalty_accounts", "loyalty_ledger", "campaigns",
                      "campaign_visits", "campaign_attributions", "quota_addons",
                      "usage_alerts", "portal_tokens", "backup_runs"):
            self.assertIn(table, tables, table)
        with storage.db() as c:
            cols = c.table_columns("orders")
            tcols = c.table_columns("tickets")
        for col in ("auto_renew", "auto_renew_attempt_at", "expiry_remind_stage",
                    "campaign_id", "campaign_code"):
            self.assertIn(col, cols, col)
        self.assertIn("tags", tcols)

        storage.init_db()              # second boot must not duplicate or fail
        with storage.db() as c:
            n = int(c.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0])
        self.assertEqual(n, migrations.LATEST_VERSION)

    def test_settings_schema_validates_and_storage_clamps(self):
        from zankode import settings_schema as ss
        with self.assertRaises(ValueError):
            ss.validate_setting("referral_commission_percent", "250")
        self.assertEqual(
            ss.validate_setting("referral_commission_percent", "250", strict=False), "100"
        )
        self.assertEqual(ss.validate_setting("auto_delivery", "off"), "0")
        self.assertEqual(ss.validate_setting("expiry_reminder_days", "7, 3, 1"), "7,3,1")
        with self.assertRaises(ValueError):
            ss.validate_setting("test_mode", "bogus")
        storage.set_setting("referral_commission_percent", "250")
        self.assertEqual(storage.setting("referral_commission_percent"), "100")
        storage.set_setting("wheel_enabled", "true")
        self.assertEqual(storage.setting("wheel_enabled"), "1")

    def test_i18n_catalog_and_formatting(self):
        self.assertEqual(i18n.t("loyalty.title", lang="en"), "Loyalty club")
        self.assertEqual(i18n.t("loyalty.title", lang="fa"), "باشگاه امتیازها")
        self.assertEqual(i18n.t("missing.key", lang="en"), "missing.key")
        self.assertIn("1,000", i18n.money(1000))
        self.assertEqual(i18n.number(12345), "12,345")
        self.assertEqual(i18n.percent(1, 4), "25.0%")
        self.assertTrue(i18n.date("2026-01-01 10:00:00"))
        self.assertEqual(i18n.t("quota.added", lang="en", gb=2), "2 GB added to your service.")
        storage.set_setting("ui_language", "en")
        self.assertEqual(i18n.current_language(), "en")
        self.assertEqual(i18n.t("autorenew.title"), "Auto-renew")
        storage.set_setting("ui_language", "fa")


class TicketReplyDeliveryTests(_AsyncDBBase):
    async def test_reply_is_single_message_and_footer_failure_is_tolerated(self):
        tid = storage.create_ticket(501, category="technical", subject="s")
        bot = _FakeBot(fail_after=1)          # first send succeeds, footer fails
        ok = await services.send_ticket_reply(
            SimpleNamespace(bot=bot), tid, actor=901, text="<hello> & welcome"
        )
        self.assertTrue(ok)
        self.assertEqual(len(bot.sent), 1)
        body = bot.sent[0][1]
        self.assertIn("پاسخ پشتیبانی", body)
        self.assertIn("&lt;hello&gt; &amp; welcome", body)
        msgs = storage.ticket_messages(tid, 5, include_notes=True)
        self.assertEqual(msgs[-1]["body"], "<hello> & welcome")
        t = storage.get_ticket(tid)
        self.assertEqual(int(t["assigned_to"]), 901)


class ExpiryAndAutoRenewTests(_AsyncDBBase):
    async def test_expiry_reminders_fire_once_per_threshold(self):
        plan = _make_plan(price=100000)
        oid = storage.create_order(501, storage.get_plan(plan))
        _complete_order(oid, expires_in_hours=6 * 24)
        bot = _FakeBot()

        await services.process_expiry_notifications(bot)
        self.assertEqual(len(bot.sent), 1)
        self.assertIn("6 روز", bot.sent[0][1])
        stage1 = storage.get_order(oid)["expiry_remind_stage"]
        self.assertIn("7", stage1)

        await services.process_expiry_notifications(bot)
        self.assertEqual(len(bot.sent), 1)          # no repeat at same stage

        with storage.db() as c:
            c.execute("UPDATE orders SET expires_at=? WHERE id=?",
                      (db_dt(iran_now() + timedelta(days=2)), oid))
        await services.process_expiry_notifications(bot)
        self.assertEqual(len(bot.sent), 2)
        self.assertIn("2 روز", bot.sent[-1][1])
        self.assertIn("3", storage.get_order(oid)["expiry_remind_stage"])

        with storage.db() as c:
            c.execute("UPDATE orders SET expires_at=? WHERE id=?",
                      (db_dt(iran_now() + timedelta(hours=10)), oid))
        await services.process_expiry_notifications(bot)
        self.assertEqual(len(bot.sent), 3)
        self.assertIn("1 روز", bot.sent[-1][1])

        with storage.db() as c:
            c.execute("UPDATE orders SET expires_at=? WHERE id=?",
                      (db_dt(iran_now() - timedelta(hours=1)), oid))
        await services.process_expiry_notifications(bot)
        self.assertEqual(len(bot.sent), 4)
        self.assertIn("به پایان رسید", bot.sent[-1][1])
        self.assertEqual(storage.get_order(oid)["expiry_remind_stage"], "expired")

    async def test_auto_renew_charges_wallet_and_delivers_new_service(self):
        storage.set_setting("auto_renew_enabled", "1")
        storage.set_setting("auto_renew_hours", "24")
        plan = _make_plan(price=100000, mode="inventory", duration_days=30)
        root = storage.create_order(501, storage.get_plan(plan))
        _complete_order(root, expires_in_hours=5, config_text="old-config")
        with storage.db() as c:
            c.execute("UPDATE orders SET auto_renew=1 WHERE id=?", (root,))
            c.execute(
                "INSERT INTO inventory(plan_id,config_text,status,created_at) VALUES(?,?, 'available',?)",
                (plan, "fresh-config", now()),
            )
        ok, _ = storage.change_wallet(501, 200000, "test_topup")
        self.assertTrue(ok)

        bot = _FakeBot()
        renewed = await auto_renew.process_auto_renewals(bot)
        self.assertEqual(renewed, 1)
        self.assertEqual(storage.wallet_balance(501), 100000)
        with storage.db() as c:
            orders = c.execute(
                "SELECT * FROM orders WHERE user_id=501 AND renew_parent_order_id=?", (root,)
            ).fetchall()
        self.assertEqual(len(orders), 1)
        new_order = orders[0]
        self.assertEqual(new_order["status"], storage.COMPLETED)
        self.assertIn("fresh-config", str(new_order["delivered_config"]))
        self.assertEqual(int(storage.get_order(root)["auto_renew"]), 0)
        self.assertEqual(int(storage.get_order(new_order["id"])["auto_renew"]), 1)
        self.assertTrue(any("تمدید خودکار" in (m[1] or "") for m in bot.sent))

        # A second pass must not double-charge while the new service is active.
        self.assertEqual(await auto_renew.process_auto_renewals(bot), 0)

    async def test_auto_renew_warns_once_when_wallet_is_short(self):
        storage.set_setting("auto_renew_enabled", "1")
        plan = _make_plan(price=100000, mode="inventory")
        root = storage.create_order(501, storage.get_plan(plan))
        _complete_order(root, expires_in_hours=5)
        with storage.db() as c:
            c.execute("UPDATE orders SET auto_renew=1 WHERE id=?", (root,))
        bot = _FakeBot()
        self.assertEqual(await auto_renew.process_auto_renewals(bot), 0)
        self.assertEqual(len(bot.sent), 1)
        self.assertIn("کمبود", bot.sent[0][1])
        self.assertIsNotNone(storage.get_order(root)["auto_renew_attempt_at"])
        # retry window suppresses an immediate second warning
        self.assertEqual(await auto_renew.process_auto_renewals(bot), 0)
        self.assertEqual(len(bot.sent), 1)

    def test_toggle_auto_renew_requires_owner_and_renewable(self):
        plan = _make_plan(price=1000, mode="inventory")
        oid = storage.create_order(501, storage.get_plan(plan))
        _complete_order(oid)
        self.assertIsNone(auto_renew.toggle_auto_renew(oid, 502))
        self.assertTrue(auto_renew.toggle_auto_renew(oid, 501))
        self.assertEqual(int(storage.get_order(oid)["auto_renew"]), 1)
        self.assertFalse(auto_renew.toggle_auto_renew(oid, 501))


class UsageAndQuotaTests(_AsyncDBBase):
    async def test_usage_alert_fires_at_threshold_and_100_percent(self):
        plan = _make_plan(price=1000, mode="xui")
        oid = storage.create_order(501, storage.get_plan(plan))
        _complete_order(oid)
        storage.upsert_xui_service(
            oid, 501, plan, "zk_501_1", "uuid", "sub", [1],
            1000, 0, 1, used_bytes=850,
        )
        bot = _FakeBot()
        sent = await usage.process_usage_alerts(bot)
        self.assertEqual(sent, 1)
        self.assertIn("80٪", bot.sent[0][1])
        self.assertEqual(await usage.process_usage_alerts(bot), 0)
        storage.upsert_xui_service(
            oid, 501, plan, "zk_501_1", "uuid", "sub", [1],
            1000, 0, 1, used_bytes=1000,
        )
        self.assertEqual(await usage.process_usage_alerts(bot), 1)
        self.assertIn("تمام شد", bot.sent[-1][1])

    async def test_quota_addon_debits_wallet_and_extends_client(self):
        storage.set_setting("quota_addon_price_per_gb", "20000")
        storage.set_setting("quota_addon_options", "1,2")
        plan = _make_plan(price=1000, mode="xui")
        oid = storage.create_order(501, storage.get_plan(plan))
        _complete_order(oid)
        storage.upsert_xui_service(
            oid, 501, plan, "zk_501_1", "uuid", "sub", [1],
            1000, 0, 1, used_bytes=900,
        )
        db_one_gb = 1024 ** 3
        storage.change_wallet(501, 50000, "test_topup")

        class _FakeXUI:
            configured = True
            calls = []

            async def update_client(self, email, **changes):
                self.calls.append((email, changes))
                return {}

        fake = _FakeXUI()
        with mock.patch.object(usage, "XUIClient", return_value=fake):
            ok, msg, new_total = await usage.purchase_quota_addon(501, oid, 2)
        self.assertTrue(ok, msg)
        self.assertEqual(storage.wallet_balance(501), 10000)
        self.assertEqual(new_total, 1000 + 2 * db_one_gb)
        self.assertEqual(fake.calls[0][1]["totalGB"], new_total)
        with storage.db() as c:
            svc = c.execute("SELECT * FROM xui_services WHERE order_id=?", (oid,)).fetchone()
            addon = c.execute("SELECT * FROM quota_addons WHERE order_id=?", (oid,)).fetchone()
        self.assertEqual(int(svc["total_bytes"]), new_total)
        self.assertEqual(int(addon["gb"]), 2)
        self.assertEqual(int(addon["amount"]), 40000)

    async def test_quota_addon_refunds_on_panel_failure(self):
        storage.set_setting("quota_addon_price_per_gb", "10000")
        plan = _make_plan(price=1000, mode="xui")
        oid = storage.create_order(501, storage.get_plan(plan))
        _complete_order(oid)
        storage.upsert_xui_service(oid, 501, plan, "zk_501_1", "u", "s", [1], 1000, 0, 1)
        storage.change_wallet(501, 30000, "test_topup")

        class _FailXUI:
            configured = True

            async def update_client(self, *a, **kw):
                raise RuntimeError("panel down")

        with mock.patch.object(usage, "XUIClient", return_value=_FailXUI()):
            ok, msg, _ = await usage.purchase_quota_addon(501, oid, 1)
        self.assertFalse(ok)
        self.assertEqual(storage.wallet_balance(501), 30000)
        self.assertIn("برگشت", msg)


class CampaignTests(_DBBase):
    def test_campaign_issues_personal_coupon_and_attributes_order(self):
        ok, _ = campaigns.create_campaign("summer", "فروش تابستان", 15, 0)
        self.assertTrue(ok)
        visit = campaigns.visit_campaign(501, "summer")
        self.assertIsNotNone(visit)
        code = visit["coupon_code"]
        self.assertTrue(code.startswith("CMP"))
        cp = storage.coupon_by_code(code)
        self.assertEqual(int(cp["owner_user_id"]), 501)
        self.assertEqual(int(cp["value"]), 15)
        # Second visit reuses the same coupon and visit count stays 1.
        visit2 = campaigns.visit_campaign(501, "summer")
        self.assertEqual(visit2["coupon_code"], code)
        storage.change_wallet(501, 100000, "test")
        plan = _make_plan(price=10000)
        oid = storage.create_order(501, storage.get_plan(plan))
        self.assertEqual(storage.get_order(oid)["campaign_code"], "summer")
        _complete_order(oid)
        stats = campaigns.campaign_stats()[0]
        self.assertEqual(stats["visits"], 1)
        self.assertEqual(stats["orders"], 1)
        self.assertEqual(stats["revenue"], 10000)
        self.assertEqual(stats["conversion"], 100.0)

    def test_campaign_cap_and_invalid_code(self):
        ok, _ = campaigns.create_campaign("cap1", "cap", 10, 1)
        self.assertTrue(ok)
        campaigns.visit_campaign(501, "cap1")
        plan = _make_plan(price=5000)
        oid = storage.create_order(501, storage.get_plan(plan))
        _complete_order(oid)
        self.assertIsNone(campaigns.visit_campaign(502, "cap1"))
        ok2, msg = campaigns.create_campaign("cap1", "dup", 10, 0)
        self.assertFalse(ok2)
        self.assertIn("قبلاً", msg)


class AnalyticsTests(_DBBase):
    def test_snapshot_computes_ltv_arpu_funnel_and_cohorts(self):
        plan = _make_plan(price=50000)
        storage.change_wallet(501, 500000, "test")
        o1 = storage.create_order(501, storage.get_plan(plan))
        _complete_order(o1)
        o2 = storage.create_order(501, storage.get_plan(plan))
        _complete_order(o2)
        o3 = storage.create_order(502, storage.get_plan(plan))
        _complete_order(o3)
        snap = analytics.analytics_snapshot(30)
        self.assertEqual(snap["buyers"], 2)
        self.assertEqual(snap["revenue"], 150000)
        self.assertEqual(snap["avg_order"], 50000)
        self.assertEqual(snap["ltv"], 75000)
        self.assertEqual(snap["renewal_rate"], 0.0)
        self.assertTrue(snap["cohorts"])
        text = analytics.analytics_text(30)
        self.assertIn("LTV", text)
        self.assertIn("نرخ تمدید", text)


class SupportQualityTests(_DBBase):
    def test_quality_snapshot_tags_and_canned_manager(self):
        tid = storage.create_ticket(501, "technical", "مشکل اتصال")
        storage.add_ticket_message(tid, sender_id=501, direction="in", body="قطعی دارم")
        storage.add_ticket_message(tid, sender_id=902, direction="out", body="در حال بررسی")
        storage.rate_ticket(tid, 4, "خوب")
        storage.close_ticket(tid, 902)
        saved = support_quality.toggle_ticket_tag(tid, "اتصال")
        self.assertEqual(saved, "اتصال")
        tags = support_quality.ticket_tags(storage.get_ticket(tid))
        self.assertEqual(tags, ["اتصال"])

        ok, _ = support_quality.add_quick_reply("تست", "متن آماده")
        self.assertTrue(ok)
        replies = storage.ticket_quick_replies()
        idx = next(i for i, (label, _b) in enumerate(replies) if label == "تست")
        ok, _ = support_quality.delete_quick_reply(idx)
        self.assertTrue(ok)

        snap = support_quality.support_quality_snapshot()
        self.assertEqual(snap["rated"], 1)
        self.assertEqual(snap["avg_rating"], 4.0)
        self.assertTrue(any(a["uid"] == 902 and a["replies"] >= 1 for a in snap["agents"]))
        self.assertTrue(any(t == "اتصال" for t, _n in snap["tag_counts"]))
        self.assertTrue(snap["csat_trend"])

    def test_storage_reexports_split_ticket_module(self):
        tid = storage.create_ticket(501, "other", "s")
        self.assertIsNotNone(storage.get_ticket(tid))
        self.assertIsNotNone(storage.ticket_stats())


class LoyaltyTests(_DBBase):
    def test_award_is_idempotent_and_redemption_credits_wallet(self):
        storage.set_setting("loyalty_enabled", "1")
        storage.set_setting("loyalty_points_per_1000", "2")
        storage.set_setting("loyalty_point_toman", "100")
        storage.set_setting("loyalty_min_redeem", "100")
        storage.set_setting("loyalty_tier_silver", "100")
        storage.set_setting("loyalty_tier_gold", "10000")
        plan = _make_plan(price=100000)
        oid = storage.create_order(501, storage.get_plan(plan))
        _complete_order(oid)

        self.assertEqual(loyalty.award_order_points(oid), 200)
        self.assertEqual(loyalty.award_order_points(oid), 0)
        acct = loyalty.loyalty_account(501)
        self.assertEqual(acct["points"], 200)
        self.assertEqual(acct["tier"], "silver")

        ok, msg, toman = loyalty.redeem_points(501)
        self.assertTrue(ok, msg)
        self.assertEqual(toman, 20000)
        self.assertEqual(storage.wallet_balance(501), 20000)
        self.assertEqual(loyalty.loyalty_account(501)["points"], 0)
        self.assertIn("باشگاه امتیازها", loyalty.loyalty_summary_text(501))

    def test_redeem_below_minimum_is_refused(self):
        storage.set_setting("loyalty_enabled", "1")
        storage.set_setting("loyalty_min_redeem", "100")
        storage.set_setting("loyalty_points_per_1000", "1")
        plan = _make_plan(price=10000)
        oid = storage.create_order(501, storage.get_plan(plan))
        _complete_order(oid)
        loyalty.award_order_points(oid)
        ok, msg, _ = loyalty.redeem_points(501)
        self.assertFalse(ok)
        self.assertIn("حداقل", msg)


class PortalTests(_DBBase):
    def test_token_signature_expiry_and_page(self):
        plan = _make_plan(price=1000)
        oid = storage.create_order(501, storage.get_plan(plan))
        _complete_order(oid, config_text="vless://secret-config")
        storage.set_setting("portal_base_url", "https://cfg.example.com")
        info = portal.create_portal_token(501, oid)
        self.assertIsNotNone(info)
        self.assertTrue(info["url"].startswith("https://cfg.example.com/p/"))
        from urllib.parse import parse_qs, urlparse
        parsed = urlparse(info["url"])
        token = parsed.path[3:]
        sig = parse_qs(parsed.query)["s"][0]
        row = portal.verify_portal_token(token, sig)
        self.assertIsNotNone(row)
        self.assertIsNone(portal.verify_portal_token(token, "bad"))
        page = portal.portal_page_html(row, storage.get_order(oid))
        self.assertIn("vless://secret-config", page)

        with storage.db() as c:
            c.execute("UPDATE portal_tokens SET expires_at=? WHERE token=?",
                      (db_dt(iran_now() - timedelta(hours=1)), token))
        self.assertIsNone(portal.verify_portal_token(token, sig))

    def test_other_user_cannot_mint_token(self):
        plan = _make_plan(price=1000)
        oid = storage.create_order(501, storage.get_plan(plan))
        _complete_order(oid, config_text="cfg")
        self.assertIsNone(portal.create_portal_token(502, oid))

    def test_http_server_serves_page(self):
        import urllib.request
        from zankode.utils import run_in_thread
        plan = _make_plan(price=1000)
        oid = storage.create_order(501, storage.get_plan(plan))
        _complete_order(oid, config_text="vless://portal-config")
        base = portal.start_portal_server("127.0.0.1", 0)
        self.assertIsNotNone(base)
        port = portal._SERVER.server_address[1]
        storage.set_setting("portal_base_url", f"http://127.0.0.1:{port}")
        info = portal.create_portal_token(501, oid)

        # fetch synchronously (server runs in its own thread)
        try:
            with urllib.request.urlopen(info["url"], timeout=5) as resp:
                body = resp.read().decode("utf-8")
            self.assertEqual(resp.status, 200)
            self.assertIn("vless://portal-config", body)
            bad = info["url"].replace("?s=", "?s=bad")
            with self.assertRaises(Exception):
                urllib.request.urlopen(bad, timeout=5)
        finally:
            portal.stop_portal_server()


class BackupAndObservabilityTests(_DBBase):
    def test_backup_checksum_record_restore_and_verification(self):
        backup.create_backup()
        runs = None
        with storage.db() as c:
            runs = c.execute("SELECT * FROM backup_runs ORDER BY id DESC LIMIT 1").fetchone()
        self.assertIsNotNone(runs)
        path = backup.backup_dir() / runs["filename"]
        self.assertTrue(path.exists())
        self.assertEqual(backup.sha256_file(path), runs["sha256"])
        self.assertTrue(backup.verify_file(path, runs["sha256"]))
        self.assertFalse(backup.verify_file(path, "deadbeef"))

        dst = Path(self.tmp.name) / "restored.db"
        backup.restore_backup_file(path, dst, expected_sha=runs["sha256"])
        self.assertTrue(dst.exists())
        with storage.db() as oldc:
            pass
        restored_size = dst.stat().st_size
        self.assertGreater(restored_size, 0)

        # checksum mismatch is refused before touching the destination
        with self.assertRaises(backup.BackupError):
            backup.restore_backup_file(path, Path(self.tmp.name) / "nope.db",
                                       expected_sha="bad")

    def test_backup_encryption_roundtrip_when_available(self):
        if importlib.util.find_spec("cryptography") is None:
            self.skipTest("cryptography not installed in this environment")
        src = Path(self.tmp.name) / "plain.bin"
        src.write_bytes(b"secret database bytes")
        enc = backup.encrypt_file(src, "passphrase")
        self.assertTrue(Path(enc).read_bytes().startswith(backup.ENC_MAGIC))
        out = Path(self.tmp.name) / "out.bin"
        backup.decrypt_file(enc, "passphrase", out)
        self.assertEqual(out.read_bytes(), b"secret database bytes")
        with self.assertRaises(Exception):
            backup.decrypt_file(enc, "wrong", out)

    def test_retention_prunes_oldest_files(self):
        directory = backup.backup_dir()
        for i in range(4):
            p = directory / f"shop_backup_2026010{i}_000000.sqlite3"
            p.write_bytes(b"x")
            import os
            os.utime(p, (1000 + i, 1000 + i))
        removed = backup._prune_old(2)
        self.assertEqual(len(removed), 2)
        remaining = sorted(p.name for p in directory.glob("shop_backup_*"))
        self.assertEqual(len(remaining), 2)
        self.assertIn("shop_backup_20260103_000000.sqlite3", remaining)

    def test_schedule_due_logic_and_heartbeat_status(self):
        storage.set_setting("backup_schedule_hours", "24")
        storage.set_setting("backup_last_run", "")
        self.assertTrue(backup.scheduled_backup_due())
        storage.set_setting("backup_last_run", now())
        self.assertFalse(backup.scheduled_backup_due())
        storage.set_setting("backup_schedule_hours", "0")
        self.assertFalse(backup.scheduled_backup_due())

        observability.record_heartbeat({"task": "test"})
        self.assertIsNotNone(observability.heartbeat_age_seconds())
        snap = observability.health_snapshot()
        self.assertTrue(snap["db_ok"])
        self.assertIn("schema_migrations", snap["migrations"] and ["schema_migrations"])
        text = observability.system_status_text(xui_ok=True, xui_detail="ok")
        self.assertIn("وضعیت سیستم", text)
        self.assertIn("ضربان", text)

    def test_correlation_log_filter(self):
        token = config.CORRELATION_ID.set("cb42")
        try:
            rec = logging.LogRecord("x", logging.INFO, __file__, 1, "hello", (), None)
            self.assertTrue(config._CorrelationFilter().filter(rec))
            self.assertEqual(rec.corr, "cb42")
        finally:
            config.CORRELATION_ID.reset(token)


class OffloadTests(_AsyncDBBase):
    async def test_run_in_thread_and_export_csv_use_thread_offload(self):
        from zankode.handlers import admin_views
        from zankode.utils import run_in_thread
        self.assertEqual(await run_in_thread(lambda: 42), 42)

        calls = []

        async def fake_offload(fn, *a, **kw):
            calls.append(fn.__name__)
            return fn(*a, **kw)

        bot = _FakeBot()
        with mock.patch.object(admin_views, "run_in_thread", fake_offload):
            await admin_views.export_csv(SimpleNamespace(bot=bot), "users", actor=901)
        self.assertEqual(calls, ["_write_csv_file"])
        self.assertTrue(bot.documents)
        self.assertIn("users", bot.documents[0][2].get("filename", ""))

    async def test_manual_backup_offloads_file_build(self):
        from zankode.features import backup_service
        calls = []

        async def fake_offload(fn, *a, **kw):
            calls.append(fn.__name__)
            return fn(*a, **kw)

        bot = _FakeBot()
        with mock.patch.object(backup_service, "run_in_thread", fake_offload):
            await backup_service.backup_db(SimpleNamespace(bot=bot), actor=901)
        self.assertEqual(calls, ["_build_backup_file"])
        self.assertTrue(bot.documents or bot.sent)


class SplitModuleTests(_DBBase):
    def test_split_modules_re_export_public_surface(self):
        self.assertTrue(callable(services.send_ticket_reply))
        self.assertTrue(callable(services.backup_db))
        self.assertTrue(callable(storage.create_ticket))
        self.assertTrue(callable(storage.create_coupon))
        self.assertTrue(callable(storage.wheel_settings))
        from zankode.handlers import admin_extras, admin_panels  # noqa: F401


class _PanelQuery:
    def __init__(self, uid, data=""):
        self.from_user = SimpleNamespace(id=uid)
        self.data = data
        self.message = SimpleNamespace(chat=SimpleNamespace(type="private", id=uid))
        self.edited = []
        self.answered = []

    async def edit_message_text(self, text, **kwargs):
        self.edited.append((text, kwargs))

    async def answer(self, text="", show_alert=False):
        self.answered.append(text)


class AdminPanelRenderTests(_AsyncDBBase):
    async def test_every_new_admin_screen_renders(self):
        from zankode.handlers import admin
        storage.set_setting("portal_base_url", "")
        context = SimpleNamespace(
            bot=_FakeBot(), application=SimpleNamespace(bot_data={})
        )
        tid = storage.create_ticket(501, "technical", "s")
        callbacks = [
            "a:analytics", "a:analytics:7", "a:supportq", "a:tquick",
            "a:tquickadd", "a:loyalty", "a:lifeset", "a:backupset",
            "a:portalset", "a:campaigns", "a:campadd", "a:sysstatus",
            f"a:ttag:{tid}", "a:ttagadd:" + str(tid),
        ]
        for data in callbacks:
            context.bot.sent.clear()
            q = _PanelQuery(900, data)
            await admin.admin_callback(q, context, data)
            self.assertTrue(q.edited or q.answered or context.bot.sent, data)
        # toggle + tag set routes return to their screen
        for data in ("a:loytoggle", "a:lifetoggle:auto_renew_enabled",
                     f"a:ttagset:{tid}:0"):
            context.bot.sent.clear()
            q = _PanelQuery(900, data)
            await admin.admin_callback(q, context, data)
            self.assertTrue(q.edited or q.answered or context.bot.sent, data)


class UserFeatureCallbackTests(_AsyncDBBase):
    async def test_new_user_callbacks_render(self):
        from zankode.handlers import user as user_handlers
        storage.set_setting("quota_addon_price_per_gb", "20000")
        storage.set_setting("portal_base_url", "https://cfg.example.com")
        storage.set_setting("loyalty_enabled", "1")
        plan = _make_plan(price=100000, mode="xui")
        oid = storage.create_order(501, storage.get_plan(plan))
        _complete_order(oid, config_text="vless://user-config")
        storage.upsert_xui_service(oid, 501, plan, "zk_501_1", "u", "s", [1], 1000, 0, 1)
        context = SimpleNamespace(
            bot=_FakeBot(), application=SimpleNamespace(bot_data={})
        )
        for data in (
            "u:loyalty", f"u:quotaadd:{oid}", f"u:portal:{oid}",
            f"u:order:{oid}", f"u:autorenew:{oid}", "u:services",
        ):
            q = _PanelQuery(501, data)
            await user_handlers.user_callback(q, context, data)
            self.assertTrue(q.edited or q.answered, data)


if __name__ == "__main__":
    unittest.main()


class LegacyDatabaseUpgradeTests(_DBBase):
    def test_init_db_upgrades_old_database_with_completed_orders(self):
        """Regression: legacy backfills must run after new columns are added."""
        plan = _make_plan(price=1000)
        oid = storage.create_order(501, storage.get_plan(plan))
        _complete_order(oid)
        # Simulate a database created before this release: drop a column added
        # by migration v2 and forget that v2..v8 ran.
        with storage.db() as c:
            cols = c.table_columns("orders")
            self.assertIn("expiry_remind_stage", cols)
            c.execute("ALTER TABLE orders DROP COLUMN expiry_remind_stage")
            c.execute("DELETE FROM schema_migrations WHERE version>=2")
        storage.init_db()                       # would previously crash
        with storage.db() as c:
            cols = c.table_columns("orders")
            applied = migrations.applied_versions(c)
        self.assertIn("expiry_remind_stage", cols)
        self.assertEqual(applied, set(range(1, migrations.LATEST_VERSION + 1)))
