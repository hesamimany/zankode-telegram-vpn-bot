# -*- coding: utf-8 -*-
"""Tests for the configurable test account and 3x-ui client management."""

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from zankode import testaccounts as ta
from zankode import xuimanage as xm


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


if __name__ == "__main__":
    unittest.main()
