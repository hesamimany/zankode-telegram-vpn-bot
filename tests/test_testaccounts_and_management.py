# -*- coding: utf-8 -*-
"""Tests for the configurable test account and 3x-ui client management."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from zankode import testaccounts as ta
from zankode import xuimanage as xm
from zankode import storage, ui
from zankode.handlers import admin as admin_handlers
from zankode.handlers import admin_views as admin_views_mod
from zankode.handlers import user as user_handlers


class TestModeTests(unittest.TestCase):
    def test_defaults_to_inventory(self):
        with patch.object(ta, "setting", return_value=""):
            self.assertEqual(ta.test_mode(), "inventory")
            self.assertFalse(ta.test_is_xui())

    def test_xui_mode(self):
        with patch.object(ta, "setting", side_effect=lambda k, d="": "xui" if k == "test_mode" else d):
            self.assertTrue(ta.test_is_xui())

    def test_unknown_mode_falls_back_to_inventory(self):
        with patch.object(ta, "setting", return_value="garbage"):
            self.assertEqual(ta.test_mode(), "inventory")


class TestSettingsParsingTests(unittest.TestCase):
    def _s(self, mapping):
        return lambda k, d="": mapping.get(k, d)

    def test_inbound_ids(self):
        with patch.object(ta, "setting", side_effect=self._s({"test_xui_inbound_ids": "2, 3;3"})):
            self.assertEqual(ta.test_inbound_ids(), [2, 3])

    def test_traffic_defaults_and_zero(self):
        with patch.object(ta, "setting", side_effect=self._s({"test_xui_traffic_gb": "0"})):
            self.assertEqual(ta.test_traffic_gb(), 0)
        with patch.object(ta, "setting", side_effect=self._s({})):
            self.assertEqual(ta.test_traffic_gb(), 1)

    def test_days_floor_is_one(self):
        with patch.object(ta, "setting", side_effect=self._s({"test_xui_days": "0"})):
            self.assertEqual(ta.test_days(), 1)

    def test_summary_text(self):
        with patch.object(ta, "setting", side_effect=self._s(
                {"test_mode": "xui", "test_xui_traffic_gb": "2", "test_xui_days": "3"})):
            self.assertIn("2 GB", ta.test_summary())
            self.assertIn("3", ta.test_summary())
        with patch.object(ta, "setting", side_effect=self._s({"test_mode": "inventory"})):
            self.assertIn("کانفیگ", ta.test_summary())


class TestReadinessTests(unittest.TestCase):
    def test_disabled_blocks(self):
        with patch.object(ta, "test_enabled", return_value=False):
            ok, reason = ta.test_ready()
            self.assertFalse(ok)
            self.assertIn("غیرفعال", reason)

    def test_xui_without_inbounds_blocks(self):
        with patch.object(ta, "test_enabled", return_value=True), \
             patch.object(ta, "test_is_xui", return_value=True), \
             patch.object(ta, "test_inbound_ids", return_value=[]):
            ok, reason = ta.test_ready()
            self.assertFalse(ok)
            self.assertIn("Inbound", reason)

    def test_inventory_without_stock_blocks(self):
        with patch.object(ta, "test_enabled", return_value=True), \
             patch.object(ta, "test_is_xui", return_value=False), \
             patch.object(ta, "test_stock_count", return_value=0):
            ok, _ = ta.test_ready()
            self.assertFalse(ok)

    def test_ready(self):
        with patch.object(ta, "test_enabled", return_value=True), \
             patch.object(ta, "test_is_xui", return_value=True), \
             patch.object(ta, "test_inbound_ids", return_value=[2]):
            ok, reason = ta.test_ready()
            self.assertTrue(ok)
            self.assertEqual(reason, "")


class IssueTestTests(unittest.TestCase):
    def test_already_claimed(self):
        import asyncio
        with patch.object(ta, "get_test_claim", return_value={"user_id": 1}):
            ok, payload = asyncio.run(ta.issue_test(MagicMock(), 1))
        self.assertFalse(ok)
        self.assertEqual(payload, "already_claimed")

    def test_inventory_path_pops_stock(self):
        import asyncio
        with patch.object(ta, "get_test_claim", return_value=None), \
             patch.object(ta, "test_ready", return_value=(True, "")), \
             patch.object(ta, "test_is_xui", return_value=False), \
             patch.object(ta, "pop_test_stock_for_user", return_value="cfg"):
            ok, payload = asyncio.run(ta.issue_test(MagicMock(), 5))
        self.assertTrue(ok)
        self.assertEqual(payload, "cfg")

    def test_xui_path_creates_client_with_quota(self):
        import asyncio
        xui = MagicMock()
        provisioned = MagicMock()
        provisioned.sub_id = "abc123"
        xui.create_client = AsyncMock(return_value=provisioned)
        xui.delivery_credential = AsyncMock(return_value="vless://x")
        s = lambda k, d="": {"test_mode": "xui", "test_xui_inbound_ids": "2,3",
                             "test_xui_traffic_gb": "1", "test_xui_days": "2",
                             "test_xui_ip_limit": "1"}.get(k, d)
        with patch.object(ta, "get_test_claim", return_value=None), \
             patch.object(ta, "test_ready", return_value=(True, "")), \
             patch.object(ta, "setting", side_effect=s), \
             patch.object(ta, "audit"), \
             patch.object(ta, "record_test_claim_xui") as rec:
            ok, payload = asyncio.run(ta.issue_test(xui, 7))
        self.assertTrue(ok)
        self.assertEqual(payload, "vless://x")
        call = xui.create_client.await_args
        self.assertIsNotNone(call)
        kwargs = call.kwargs
        self.assertEqual(kwargs["email"], "test-7")
        self.assertEqual(kwargs["inbound_ids"], [2, 3])
        self.assertEqual(kwargs["total_bytes"], 1024 ** 3)      # 1 GB, enforced
        rec.assert_called_once()

    def test_xui_failure_is_reported_not_raised(self):
        import asyncio
        xui = MagicMock()
        xui.create_client = AsyncMock(side_effect=RuntimeError("boom"))
        with patch.object(ta, "get_test_claim", return_value=None), \
             patch.object(ta, "test_ready", return_value=(True, "")), \
             patch.object(ta, "test_is_xui", return_value=True), \
             patch.object(ta, "test_inbound_ids", return_value=[2]), \
             patch.object(ta, "test_traffic_gb", return_value=1), \
             patch.object(ta, "test_days", return_value=1), \
             patch.object(ta, "test_ip_limit", return_value=1), \
             patch.object(ta, "audit"):
            ok, payload = asyncio.run(ta.issue_test(xui, 8))
        self.assertFalse(ok)
        self.assertTrue(str(payload).startswith("provision_failed"))


class ClientRowTests(unittest.TestCase):
    def test_summary_maps_fields(self):
        row = xm.client_row_summary({
            "email": "a@b", "subId": "s1", "enable": True, "totalGB": 100,
            "usedTraffic": 40, "expiryTime": 0, "limitIp": 2, "inboundIds": [2, 3],
            "comment": "x",
        })
        self.assertEqual(row["email"], "a@b")
        self.assertEqual(row["remaining"], 60)
        self.assertEqual(row["inbound_ids"], [2, 3])

    def test_unlimited_quota_reports_minus_one(self):
        row = xm.client_row_summary({"email": "a", "totalGB": 0, "usedTraffic": 5})
        self.assertEqual(row["remaining"], -1)

    def test_line_marks_disabled(self):
        row = xm.client_row_summary({"email": "a", "enable": False, "totalGB": 0})
        self.assertIn("🔴", xm.client_line(row))

    def test_detail_text_includes_subid(self):
        row = xm.client_row_summary({"email": "a", "subId": "XYZ", "totalGB": 10})
        self.assertIn("XYZ", xm.client_detail_text(row))


class FetchClientsTests(unittest.TestCase):
    def test_parses_paged_payload(self):
        import asyncio
        xui = MagicMock()
        xui._modern_request = AsyncMock(return_value={
            "obj": {"items": [{"email": "a"}, {"email": "b"}]}
        })
        rows, more = asyncio.run(xm.fetch_clients(xui, 1))
        self.assertEqual([r["email"] for r in rows], ["a", "b"])
        self.assertFalse(more)

    def test_has_more_when_page_is_full(self):
        import asyncio
        xui = MagicMock()
        xui._modern_request = AsyncMock(return_value={
            "obj": {"items": [{"email": f"u{i}"} for i in range(xm.PAGE_SIZE)]}
        })
        rows, more = asyncio.run(xm.fetch_clients(xui, 1))
        self.assertEqual(len(rows), xm.PAGE_SIZE)
        self.assertTrue(more)


class CallbackTokenTests(unittest.TestCase):
    def test_token_roundtrip_and_64byte_limit(self):
        from zankode.handlers import xuiactions as ua
        email = "very-long-client-email-address@example.com"
        tok = ua.token_for(email)
        self.assertEqual(ua.email_for(tok), email)
        cb = f"a:xuiv:{tok}"
        self.assertLessEqual(len(cb.encode()), 64, "callback_data must fit 64 bytes")


class CategoryBindingTests(unittest.IsolatedAsyncioTestCase):
    """The free test can be bound to a product category: menu label + landing page."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = storage.DB_PATH
        self.old_admin = storage.ADMIN_USER_ID
        storage.DB_PATH = Path(self.tmp.name) / "testcat.db"
        storage.init_db()
        storage.ADMIN_USER_ID = 9001
        storage.invalidate_role_cache()
        storage.upsert_user(SimpleNamespace(id=700, username="u700",
                                            full_name="User 700"))

    async def asyncTearDown(self):
        storage.DB_PATH = self.old_db
        storage.ADMIN_USER_ID = self.old_admin
        storage.invalidate_role_cache()
        self.tmp.cleanup()

    def _xui_plan(self, product_id, title="۱ ماهه", *, price=120000,
                  traffic_gb=1, days=30):
        with storage.db() as c:
            n = storage.now()
            return int(c.execute(
                "INSERT INTO plans(title,price,description,duration_days,xui_traffic_gb,"
                "provision_mode,product_id,is_active,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,1,?,?)",
                (title, price, "", days, traffic_gb, "xui", int(product_id), n, n),
            ).lastrowid)

    def _seed_bound_category(self):
        cid = storage.create_plan_category("سرور آلمان")
        pid = storage.create_product("VPN آلمان", category_id=cid, kind="vpn",
                                     description="سرور پرسرعت آلمان")
        self._xui_plan(pid, "یک ماهه", price=120000, traffic_gb=1, days=30)
        storage.set_setting("test_category_id", str(cid))
        storage.set_setting("test_mode", "xui")
        storage.set_setting("test_xui_traffic_gb", "%.10g" % ta.parse_size_gb("100M"))
        storage.set_setting("test_xui_days", "1")
        storage.set_setting("test_xui_inbound_ids", "2")
        return cid, pid

    def test_unbound_test_button_has_no_category_or_quota(self):
        self.assertEqual(ta.test_category_title(), "")
        self.assertEqual(ui._test_button_title(), "اکانت تست")
        self.assertNotIn("دسته", ta.test_landing_text())

    def test_bound_category_drives_button_and_landing_page(self):
        cid, pid = self._seed_bound_category()
        self.assertEqual(ta.test_category_title(), "سرور آلمان")
        label = ui._test_button_title()
        self.assertEqual(label, "اکانت تست — سرور آلمان")
        self.assertNotIn("MB", label)
        self.assertNotIn("روز", label)

        text = ta.test_landing_text()
        self.assertIn("سرور آلمان", text)
        self.assertIn("VPN آلمان", text)
        self.assertIn("سرور پرسرعت آلمان", text)
        self.assertIn("100 MB", text)
        self.assertIn("1 روز", text)

        kb = user_handlers._test_landing_kb()
        callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("u:testclaim", callbacks)
        self.assertIn(f"u:cat:{cid}", callbacks)

    async def _call_user(self, uid, data):
        q = SimpleNamespace(from_user=SimpleNamespace(id=uid),
                            message=SimpleNamespace(), data=data)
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

    async def test_u_test_opens_landing_and_u_testclaim_issues(self):
        cid, _ = self._seed_bound_category()

        _, edit = await self._call_user(700, "u:test")
        text = edit.await_args.args[1]
        kb = edit.await_args.args[2]
        self.assertIn("سرور آلمان", text)
        self.assertIn("100 MB", text)
        callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("u:testclaim", callbacks)
        self.assertIn(f"u:cat:{cid}", callbacks)

        with patch.object(user_handlers, "issue_test",
                          AsyncMock(return_value=(True, "vless://test"))):
            _, edit = await self._call_user(700, "u:testclaim")
        issued = edit.await_args.args[1]
        self.assertIn("vless://test", issued)

    async def test_admin_category_picker_sets_and_clears_binding(self):
        cid, _ = self._seed_bound_category()

        _, edit = await self._call_admin("a:set:testcat")
        kb = edit.await_args.args[2]
        callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn(f"a:set:testcat:{cid}", callbacks)
        self.assertIn("a:set:testcat:0", callbacks)

        _, edit = await self._call_admin("a:set:testcat:0")
        self.assertEqual(storage.setting("test_category_id", "0"), "0")

        await self._call_admin(f"a:set:testcat:{cid}")
        self.assertEqual(storage.setting("test_category_id", "0"), str(cid))

        answer, _ = await self._call_admin("a:set:testcat:99999")
        answer.assert_awaited()
        self.assertEqual(storage.setting("test_category_id", "0"), str(cid))

        _, edit = await self._call_admin("a:test")
        self.assertIn("سرور آلمان", edit.await_args.args[1])

    async def test_admin_reset_all_claims_clears_everything_after_confirmation(self):
        self._seed_bound_category()
        storage.record_test_claim_xui(700, email="test-700", sub_id="s1", config_text="cfg-old")
        storage.ensure_test_review(700, "suspicious")
        storage.set_test_review_required(700, True, "suspicious")
        self.assertEqual(storage.count_test_claims(), 1)

        _, edit = await self._call_admin("a:set:testreset")
        kb = edit.await_args.args[2]
        callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("a:set:testresetok", callbacks)
        # The confirm screen alone must not wipe anything.
        self.assertIsNotNone(storage.get_test_claim(700))

        _, edit = await self._call_admin("a:set:testresetok")
        self.assertIsNone(storage.get_test_claim(700))
        self.assertIsNone(storage.get_test_review(700))
        self.assertEqual(int(storage.get_user(700)["test_review_required"] or 0), 0)
        self.assertEqual(storage.count_test_claims(), 0)
        self.assertIn("تست‌گرفته‌ها", edit.await_args.args[1])

    async def test_reset_keeps_inventory_stock_untouched(self):
        storage.add_test_stock(["CONFIG-A", "CONFIG-B"])
        storage.set_setting("test_mode", "inventory")
        self.assertEqual(storage.pop_test_stock_for_user(700), "CONFIG-A")
        self.assertEqual(storage.test_stock_count(), 1)
        result = storage.reset_all_test_claims()
        self.assertEqual(result["claims"], 1)
        self.assertEqual(storage.test_stock_count(), 1)   # delivered config is not recycled

    def test_reclaim_after_reset_resets_reused_panel_client_traffic(self):
        import asyncio
        xui = MagicMock()
        xui.get_client_optional = AsyncMock(return_value={"client": {"email": "test-12"}})
        provisioned = MagicMock()
        provisioned.sub_id = "sub"
        xui.create_client = AsyncMock(return_value=provisioned)
        xui.delivery_credential = AsyncMock(return_value="vless://x")
        xui.reset_traffic = AsyncMock(return_value={"success": True})
        s = lambda k, d="": {"test_mode": "xui", "test_xui_inbound_ids": "2",
                             "test_xui_traffic_gb": "1", "test_xui_days": "1",
                             "test_xui_ip_limit": "1"}.get(k, d)
        with patch.object(ta, "get_test_claim", return_value=None), \
             patch.object(ta, "test_ready", return_value=(True, "")), \
             patch.object(ta, "setting", side_effect=s), \
             patch.object(ta, "audit"), \
             patch.object(ta, "record_test_claim_xui"):
            ok, _ = asyncio.run(ta.issue_test(xui, 12))
        self.assertTrue(ok)
        xui.reset_traffic.assert_awaited_once_with("test-12")


if __name__ == "__main__":
    unittest.main()
