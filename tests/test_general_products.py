# -*- coding: utf-8 -*-
"""General products: catalog hierarchy, manual file delivery, no-expiry, renew flag.

A product is what is sold (VPN, license, account, service...); each plan under a
product is a sellable variant with its own price, delivery mode, expiry policy
and renewal switch.
"""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import services, storage
from zankode.handlers import admin as admin_handlers
from zankode.handlers import admin_views as admin_views_mod
from zankode.handlers import messages as msg_handlers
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


class GeneralProductsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = storage.DB_PATH
        self.old_admin = storage.ADMIN_USER_ID
        storage.DB_PATH = Path(self.tmp.name) / "catalog.db"
        storage.init_db()
        storage.ADMIN_USER_ID = 9001
        storage.invalidate_role_cache()
        storage.upsert_user(_User(700))
        storage.upsert_user(_User(9001))

    async def asyncTearDown(self):
        storage.DB_PATH = self.old_db
        storage.ADMIN_USER_ID = self.old_admin
        storage.invalidate_role_cache()
        self.tmp.cleanup()

    # ---------------- helpers ----------------

    def _manual_plan(self, product_id, title="۱ ماهه", *, price=150000,
                     no_expiry=1, allow_renew=0):
        with storage.db() as c:
            n = storage.now()
            return int(c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "product_id,no_expiry,allow_renew,is_active,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,1,?,?)",
                (title, price, "", 30, "manual", int(product_id),
                 no_expiry, allow_renew, n, n),
            ).lastrowid)

    def _approved_order(self, uid, plan):
        oid = storage.create_order(uid, plan)
        storage.update_status(oid, storage.APPROVED, approved=True)
        return oid

    # ---------------- catalog ----------------

    def test_init_db_backfills_one_product_per_legacy_plan(self):
        plans = storage.all_plans()
        self.assertTrue(plans)
        for p in plans:
            self.assertIsNotNone(p["product_id"])
            self.assertEqual(p["display_title"], p["title"])
            self.assertEqual(storage.get_product(int(p["product_id"]))["title"], p["title"])
        # Running init_db again must not duplicate products.
        count_before = len(storage.list_products())
        storage.init_db()
        self.assertEqual(len(storage.list_products()), count_before)

    def test_catalog_groups_products_by_category_with_variants(self):
        cid = storage.create_plan_category("سرگرمی")
        pid = storage.create_product("Netflix", category_id=cid, kind="account", description="اشتراک")
        vid = self._manual_plan(pid, "۱ ماهه")
        self.assertEqual(storage.plan_display_title(storage.get_plan(vid)), "Netflix — ۱ ماهه")

        groups = storage.catalog_categories()
        found = [g for g in groups if g["id"] == cid]
        self.assertEqual(len(found), 1)
        self.assertEqual([p["title"] for p in found[0]["products"]], ["Netflix"])
        self.assertEqual([p["id"] for p in storage.plans_for_product(pid)], [vid])

        # Inactive category hides its products from the user catalog.
        storage.update_plan_category(cid, is_active=0)
        self.assertFalse([g for g in storage.catalog_categories() if g["id"] == cid])
        self.assertTrue([g for g in storage.catalog_categories() if g["id"] == 0])

        # Deleting a category detaches its products instead of deleting them.
        storage.delete_plan_category(cid)
        self.assertIsNone(storage.get_product(pid)["category_id"])
        self.assertIsNotNone(storage.get_plan(vid))

    def test_category_move_reorders_and_product_toggle_hides_from_shop(self):
        first = storage.create_plan_category("اول")
        second = storage.create_plan_category("دوم")
        self.assertTrue(storage.move_plan_category(second, -1))
        titles = [c["title"] for c in storage.list_plan_categories()]
        self.assertLess(titles.index("دوم"), titles.index("اول"))
        self.assertFalse(storage.move_plan_category(first, 1))

        pid = storage.create_product("Spotify", category_id=first, kind="service")
        vid = self._manual_plan(pid)
        self.assertIn(vid, [p["id"] for p in storage.active_plans()])
        storage.update_product(pid, is_active=0)
        self.assertNotIn(vid, [p["id"] for p in storage.active_plans()])
        self.assertTrue(storage.products_with_plans(active_only=True, category_id=first) == [])

    def test_order_snapshot_freezes_display_title_and_no_expiry(self):
        cid = storage.create_plan_category("دیجیتال")
        pid = storage.create_product("چشمه", category_id=cid, kind="license")
        vid = self._manual_plan(pid, "لایف‌تایم", no_expiry=1, allow_renew=0)
        order = storage.create_order(700, storage.get_plan(vid))
        o = storage.get_order(order)
        self.assertEqual(o["plan_title"], "چشمه — لایف‌تایم")
        self.assertTrue(storage.order_has_no_expiry(o))
        self.assertTrue(storage.order_is_manual(o))
        self.assertFalse(storage.order_allows_renew(o))

    # ---------------- manual delivery ----------------

    async def test_manual_plan_skips_stock_auto_delivery(self):
        pid = storage.create_product("لایسنس ابزار", kind="license")
        vid = self._manual_plan(pid)
        # Even if stock exists on the row, a manual plan must never consume it.
        storage.add_stock(vid, ["SHOULD-STAY-AVAILABLE"])
        oid = self._approved_order(700, storage.get_plan(vid))
        bot = AsyncMock()
        context = SimpleNamespace(bot=bot, application=SimpleNamespace(bot_data={}))
        with patch.object(services, "notify_admins", AsyncMock(return_value=1)) as notify:
            delivered = await services.fulfill_approved_order(context, oid)
        self.assertFalse(delivered)
        self.assertEqual(storage.stock_count(vid), 1)
        self.assertEqual(storage.get_order(oid)["status"], storage.APPROVED)
        notify.assert_awaited()
        self.assertEqual(notify.await_args.kwargs.get("kind"), "deliver")

    async def test_manual_delivery_sends_document_file_and_completes_without_expiry(self):
        pid = storage.create_product("اکانت ها", kind="account")
        vid = self._manual_plan(pid, "سالانه", no_expiry=1, allow_renew=0)
        oid = self._approved_order(700, storage.get_plan(vid))

        bot = AsyncMock()
        context = SimpleNamespace(bot=bot)
        message = SimpleNamespace(
            text="",
            caption="اطلاعات ورود داخل فایل است",
            photo=None,
            document=SimpleNamespace(file_id="DOC-FILE-1", file_name="account.pdf"),
            reply_text=AsyncMock(),
            caption_entities=None,
            entities=None,
        )
        update = SimpleNamespace(effective_message=message, effective_user=SimpleNamespace(id=9001))
        storage.set_action(9001, "deliver", str(oid))
        handled = await msg_handlers.admin_action(
            update, context, {"action": "deliver", "payload": str(oid)}
        )
        self.assertTrue(handled)
        bot.send_document.assert_awaited()
        args, kwargs = bot.send_document.call_args
        self.assertEqual(args[0], 700)
        self.assertEqual(args[1], "DOC-FILE-1")
        self.assertIn("protect_content", kwargs)

        order = storage.get_order(oid)
        self.assertEqual(order["status"], storage.COMPLETED)
        self.assertEqual(order["delivered_file_id"], "DOC-FILE-1")
        self.assertEqual(order["delivered_file_type"], "document")
        self.assertEqual(order["delivered_config"], "اطلاعات ورود داخل فایل است")
        self.assertIsNone(order["expires_at"], "no-expiry product must never set expires_at")

    def test_staged_payload_is_immutable_first_wins(self):
        pid = storage.create_product("پکیج", kind="other")
        vid = self._manual_plan(pid)
        oid = self._approved_order(700, storage.get_plan(vid))
        first = storage.stage_delivery_payload(oid, "CODE-1", "FILE-1", "photo")
        second = storage.stage_delivery_payload(oid, "CODE-2", "FILE-2", "document")
        self.assertEqual(first, second)
        self.assertEqual(second["text"], "CODE-1")
        self.assertEqual(second["file_id"], "FILE-1")
        self.assertEqual(second["file_type"], "photo")
        self.assertTrue(storage.finalize_service_delivery(oid, "CODE-1", owner_uid=700))
        self.assertEqual(storage.get_order(oid)["delivered_file_id"], "FILE-1")

    def test_no_expiry_activation_is_idempotent_and_expiry_is_none(self):
        pid = storage.create_product("لایسنس دائمی", kind="license")
        vid = self._manual_plan(pid, no_expiry=1)
        oid = self._approved_order(700, storage.get_plan(vid))
        activation, expiry = storage.prepare_service_activation(oid, owner_uid=700)
        self.assertIsNotNone(activation)
        self.assertIsNone(expiry)
        again = storage.prepare_service_activation(oid, owner_uid=700)
        self.assertEqual(again[0], activation)
        self.assertIsNone(again[1])
        self.assertIsNone(storage.get_order(oid)["expires_at"])

    # ---------------- user catalog ----------------

    async def _call_user(self, uid, data):
        q = _Query(uid, data)
        answer = AsyncMock()
        edit = AsyncMock()
        with patch.object(user_handlers, "answer", answer), \
                patch.object(user_handlers, "edit", edit):
            await user_handlers.user_callback(
                q,
                SimpleNamespace(bot=AsyncMock(), application=SimpleNamespace(bot_data={})),
                data,
            )
        return answer, edit

    async def test_user_catalog_flows_through_category_product_plan(self):
        cid = storage.create_plan_category("ابزار")
        pid = storage.create_product("لایسنس ابزار", category_id=cid, kind="license",
                                     description="لایسنس سالانه")
        vid = self._manual_plan(pid, "یک ساله", no_expiry=1, allow_renew=0)

        answer, edit = await self._call_user(700, "u:plans")
        kb = edit.await_args.args[2]
        callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn(f"u:cat:{cid}", callbacks)

        answer, edit = await self._call_user(700, f"u:cat:{cid}")
        text = edit.await_args.args[1]
        self.assertIn("ابزار", text)
        kb = edit.await_args.args[2]
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("لایسنس ابزار" in lbl for lbl in labels), labels)
        callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn(f"u:product:{pid}", callbacks)

        answer, edit = await self._call_user(700, f"u:product:{pid}")
        text = edit.await_args.args[1]
        self.assertIn("لایسنس سالانه", text)
        kb = edit.await_args.args[2]
        callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn(f"u:plan:{vid}", callbacks)

        answer, edit = await self._call_user(700, f"u:plan:{vid}")
        text = edit.await_args.args[1]
        self.assertIn("لایسنس ابزار — یک ساله", text)
        self.assertIn("بدون انقضا", text)
        self.assertIn("تحویل دستی", text)
        self.assertNotIn("حجم", text)
        self.assertNotIn("تعداد کاربر", text)
        self.assertIn("قابل تمدید نیست", text)

    async def test_no_expiry_plan_can_be_bought_and_never_expires(self):
        pid = storage.create_product("سرویس دائمی", kind="service")
        vid = self._manual_plan(pid, no_expiry=1, allow_renew=0)
        oid = storage.create_order(700, storage.get_plan(vid))
        self.assertTrue(storage.order_has_no_expiry(storage.get_order(oid)))
        self.assertFalse(storage.order_allows_renew(storage.get_order(oid)))

    # ---------------- admin screens ----------------

    async def _call_admin(self, data):
        q = SimpleNamespace(from_user=SimpleNamespace(id=9001), message=SimpleNamespace())
        answer = AsyncMock()
        edit = AsyncMock()
        with patch.object(admin_handlers, "answer", answer), \
                patch.object(admin_handlers, "edit", edit), \
                patch.object(admin_views_mod, "answer", answer), \
                patch.object(admin_views_mod, "edit", edit):
            await admin_handlers.admin_callback(
                q,
                SimpleNamespace(bot=AsyncMock(), application=SimpleNamespace(bot_data={})),
                data,
            )
        return answer, edit

    async def test_admin_product_category_and_plan_screens_render(self):
        cid = storage.create_plan_category("دسته ادمین")
        pid = storage.create_product("محصول ادمین", category_id=cid, kind="vpn")
        vid = self._manual_plan(pid, "نسخهٔ دستی")

        answer, edit = await self._call_admin("a:plans")
        kb = edit.await_args.args[2]
        callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn(f"a:product:{pid}", callbacks)
        self.assertIn("a:cats", callbacks)

        answer, edit = await self._call_admin("a:cats")
        kb = edit.await_args.args[2]
        self.assertIn(f"a:cat:{cid}", [b.callback_data for row in kb.inline_keyboard for b in row])

        answer, edit = await self._call_admin(f"a:product:{pid}")
        kb = edit.await_args.args[2]
        self.assertIn(f"a:plan:{vid}", [b.callback_data for row in kb.inline_keyboard for b in row])

        answer, edit = await self._call_admin(f"a:plan:{vid}")
        text = edit.await_args.args[1]
        self.assertIn("محصول ادمین — نسخهٔ دستی", text)
        self.assertIn("تحویل دستی", text)
        kb = edit.await_args.args[2]
        callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn(f"a:pflag:{vid}:no_expiry", callbacks)
        self.assertIn(f"a:pflag:{vid}:allow_renew", callbacks)
        self.assertNotIn(f"a:pedit:{vid}:xui_inbounds", callbacks)

        await self._call_admin(f"a:pflag:{vid}:no_expiry")
        self.assertFalse(storage.plan_has_no_expiry(storage.get_plan(vid)))
        await self._call_admin(f"a:pflag:{vid}:allow_renew")
        self.assertTrue(storage.plan_allows_renew(storage.get_plan(vid)))

        await self._call_admin(f"a:prodkindset:{pid}:license")
        self.assertEqual(storage.get_product(pid)["kind"], "license")
        await self._call_admin(f"a:prodcatset:{pid}:0")
        self.assertIsNone(storage.get_product(pid)["category_id"])
        await self._call_admin(f"a:prodtoggle:{pid}")
        self.assertEqual(int(storage.get_product(pid)["is_active"]), 0)

        await self._call_admin(f"a:pmode:{vid}")
        self.assertEqual(storage.get_plan(vid)["provision_mode"], "xui")


if __name__ == "__main__":
    unittest.main()
