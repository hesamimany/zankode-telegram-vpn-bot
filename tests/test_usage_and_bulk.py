# -*- coding: utf-8 -*-
"""Remaining quota/time on admin views + bulk random coupon creation."""

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import storage, ui
from zankode.handlers import admin_views as admin_views_mod
from zankode.handlers import messages as msg_handlers

OWNER_ID = 9001


class _User:
    def __init__(self, uid):
        self.id = uid
        self.username = f"u{uid}"
        self.full_name = f"User {uid}"
        self.first_name = f"User {uid}"
        self.last_name = ""


class UsageAndBulkCouponTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = storage.DB_PATH
        self.old_admin = storage.ADMIN_USER_ID
        storage.DB_PATH = Path(self.tmp.name) / "usage.db"
        storage.init_db()
        storage.ADMIN_USER_ID = OWNER_ID
        storage.invalidate_role_cache()
        storage.upsert_user(_User(700))
        storage.upsert_user(_User(OWNER_ID))

    async def asyncTearDown(self):
        storage.DB_PATH = self.old_db
        storage.ADMIN_USER_ID = self.old_admin
        storage.invalidate_role_cache()
        self.tmp.cleanup()

    def _xui_plan(self):
        cat = storage.create_plan_category("VPN")
        product = storage.create_product("سرویس ۳۰ گیگ", category_id=cat, kind="vpn")
        n = storage.now()
        with storage.db() as c:
            return int(c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,product_id,is_active,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,1,?,?)",
                ("۱ ماهه", 100000, "", 30, "xui", "1", 30, 2, product, n, n),
            ).lastrowid)

    # ---------------- quota / time ----------------

    def _completed_xui_service(self, total_gb=30, used_gb=12, days_left=12):
        plan = storage.get_plan(self._xui_plan())
        oid = storage.create_order(700, plan)
        storage.update_status(oid, storage.COMPLETED, completed=True)
        total_bytes = int(total_gb * 1024 ** 3)
        used_bytes = int(used_gb * 1024 ** 3)
        expiry_ms = int((storage.iran_now() + timedelta(days=days_left)).timestamp() * 1000)
        storage.upsert_xui_service(
            oid, 700, int(plan["id"]), f"zk_700_{oid}", "uuid", "sub",
            [1], total_bytes, expiry_ms, 2, used_bytes=used_bytes,
        )
        storage.finalize_service_delivery(oid, "vless://example", owner_uid=700)
        return oid

    def test_admin_order_text_shows_remaining_quota_and_time(self):
        oid = self._completed_xui_service(total_gb=30, used_gb=12, days_left=12)
        order = storage.get_order(oid)
        text = ui.admin_order_text(order)
        self.assertIn("باقی‌مانده حجم", text)
        self.assertIn("18.00 GB", text)
        self.assertIn("باقی‌مانده:", text)
        self.assertIn("روز", text)
        self.assertNotIn("منقضی شده", text)

    async def test_admin_user_profile_shows_purchased_remaining_quota_and_time(self):
        oid = self._completed_xui_service(total_gb=30, used_gb=12, days_left=12)
        edit_mock = AsyncMock()
        with patch.object(admin_views_mod, "edit", edit_mock):
            await admin_views_mod.render_user(
                SimpleNamespace(from_user=SimpleNamespace(id=OWNER_ID)), 700
            )
        text = edit_mock.await_args.args[1]
        self.assertIn("سرویس‌های خریداری‌شده", text)
        self.assertIn(f"#{oid}", text)
        self.assertIn("18.00 GB از 30.00 GB مانده", text)
        self.assertIn("روز", text)

    def test_expired_service_reports_expired(self):
        oid = self._completed_xui_service(days_left=-1)
        past = storage.db_dt(storage.iran_now() - timedelta(days=1))
        with storage.db() as c:
            c.execute("UPDATE orders SET expires_at=? WHERE id=?", (past, oid))
        text = ui.admin_order_text(storage.get_order(oid))
        self.assertIn("منقضی شده", text)

    # ---------------- bulk coupons ----------------

    def test_bulk_create_coupons_random_lengths_and_prefix(self):
        ok, codes = storage.bulk_create_coupons(
            25, "percent", 15, 3, min_len=6, max_len=10, prefix="ZK",
            expires_at=storage.coupon_expiry_from_days(7),
        )
        self.assertTrue(ok, codes)
        self.assertEqual(len(codes), 25)
        self.assertEqual(len(set(codes)), 25)
        for code in codes:
            self.assertTrue(code.startswith("ZK"))
            self.assertGreaterEqual(len(code), 8)
            self.assertLessEqual(len(code), 12)
        with storage.db() as c:
            rows = c.execute(
                "SELECT * FROM coupons WHERE code IN (" + ",".join("?" for _ in codes) + ")",
                codes,
            ).fetchall()
        self.assertEqual(len(rows), 25)
        self.assertTrue(all(r["kind"] == "percent" and int(r["value"]) == 15 for r in rows))
        self.assertTrue(all(int(r["max_uses"]) == 3 for r in rows))
        self.assertTrue(all(r["expires_at"] for r in rows))

    def test_bulk_create_validates_rules(self):
        ok, err = storage.bulk_create_coupons(5, "wallet", 50000, 0, min_len=8, max_len=8)
        self.assertFalse(ok)
        ok, err = storage.bulk_create_coupons(0, "fixed", 1000, 1)
        self.assertFalse(ok)
        ok, err = storage.bulk_create_coupons(5, "fixed", 1000, 1, prefix="BAD PREFIX!")
        self.assertFalse(ok)
        ok, err = storage.bulk_create_coupons(5, "fixed", 1000, 1, min_len=1, max_len=3)
        self.assertFalse(ok)
        ok, err = storage.bulk_create_coupons(5, "percent", 101, 1)
        self.assertFalse(ok)

    async def test_coupon_bulk_action_creates_codes_and_replies(self):
        storage.set_action(OWNER_ID, "coupon_bulk")
        message = SimpleNamespace(
            text="5 | 6-8 | percent | 10 | 2 | 7 | OFF",
            reply_text=AsyncMock(), chat_id=OWNER_ID, message_id=1,
        )
        update = SimpleNamespace(
            effective_message=message, effective_user=SimpleNamespace(id=OWNER_ID)
        )
        handled = await msg_handlers.admin_action(
            update, SimpleNamespace(bot=AsyncMock()),
            {"action": "coupon_bulk", "payload": ""},
        )
        self.assertTrue(handled)
        self.assertIsNone(storage.get_action(OWNER_ID))
        self.assertTrue(message.reply_text.await_count >= 1)
        sent = message.reply_text.await_args.args[0]
        self.assertIn("5 کد ساخته شد", sent)
        self.assertIn("OFF", sent)
        with storage.db() as c:
            n = int(c.execute("SELECT COUNT(*) FROM coupons WHERE code LIKE 'OFF%'").fetchone()[0])
        self.assertEqual(n, 5)

    async def test_coupons_list_shows_bulk_button(self):
        edit_mock = AsyncMock()
        with patch.object(admin_views_mod, "edit", edit_mock):
            await admin_views_mod.render_coupons(
                SimpleNamespace(from_user=SimpleNamespace(id=OWNER_ID))
            )
        kb = edit_mock.await_args.args[2]
        callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("a:cbadd", callbacks)

    async def test_coupon_add_text_form_accepts_scope_token(self):
        product = storage.create_product("محصول خاص", kind="license")
        storage.set_action(OWNER_ID, "coupon_add")
        message = SimpleNamespace(
            text=f"SCOPEQ | percent | 10 | 5 | 7 | 0 | 0 | product:{product}",
            reply_text=AsyncMock(), chat_id=OWNER_ID, message_id=1,
        )
        update = SimpleNamespace(
            effective_message=message, effective_user=SimpleNamespace(id=OWNER_ID)
        )
        handled = await msg_handlers.admin_action(
            update, SimpleNamespace(bot=AsyncMock()),
            {"action": "coupon_add", "payload": ""},
        )
        self.assertTrue(handled)
        cp = storage.coupon_by_code("SCOPEQ")
        self.assertIsNotNone(cp)
        self.assertEqual(storage.coupon_scope(cp), ("product", product))

    async def test_coupon_step_flow_keeps_scope_through_all_prompts(self):
        product = storage.create_product("محصول مرحله‌ای", kind="license")
        storage.set_action(
            OWNER_ID, "coupon_step",
            "|".join(["percent", "code", "", "", "", "", "product", str(product)]),
        )

        async def send(text):
            message = SimpleNamespace(
                text=text, reply_text=AsyncMock(), chat_id=OWNER_ID, message_id=1,
            )
            update = SimpleNamespace(
                effective_message=message, effective_user=SimpleNamespace(id=OWNER_ID)
            )
            with patch.object(storage, "ADMIN_USER_ID", OWNER_ID):
                await msg_handlers.admin_action(
                    update, SimpleNamespace(bot=AsyncMock()),
                    {"action": "coupon_step", "payload": storage.get_action(OWNER_ID)["payload"]},
                )

        await send("STEPQ")
        await send("10")
        await send("5")
        await send("0")
        cp = storage.coupon_by_code("STEPQ")
        self.assertIsNotNone(cp)
        self.assertEqual(storage.coupon_scope(cp), ("product", product))


if __name__ == "__main__":
    unittest.main()
