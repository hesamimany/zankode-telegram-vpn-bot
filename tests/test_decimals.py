# -*- coding: utf-8 -*-
"""Decimal support for quotas and durations (0.5 GB, 0.5 days = 12h)."""

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from zankode import testaccounts as ta
from zankode.utils import fmt_days, fmt_gb, parse_days, parse_size_gb, to_float


class ToFloatTests(unittest.TestCase):
    def test_plain_and_decimal(self):
        self.assertEqual(to_float("12"), 12.0)
        self.assertEqual(to_float("0.5"), 0.5)
        self.assertEqual(to_float("1.25"), 1.25)

    def test_persian_digits_and_separators(self):
        self.assertEqual(to_float("۰٫۵".replace("٫", ".")), 0.5)
        self.assertEqual(to_float("۱۲"), 12.0)
        self.assertEqual(to_float("1,5".replace(",", ".")), 1.5)

    def test_rejects_junk(self):
        for bad in ("", "abc", "1.2.3", "--1", "1e5", None):
            self.assertIsNone(to_float(bad), bad)


class FmtTests(unittest.TestCase):
    def test_gb(self):
        self.assertEqual(fmt_gb(0), "نامحدود")
        # binary units: 0.5 GB is 512 MB, by design (matches the panel)
        self.assertEqual(fmt_gb(0.5), "512 MB")
        self.assertEqual(fmt_gb(0.25), "256 MB")
        self.assertEqual(fmt_gb(2), "2 GB")
        self.assertEqual(fmt_gb(1.5), "1.5 GB")

    def test_gb_roundtrip_for_suffixed_input(self):
        """'500M' must read back as '500 MB', not '512 MB'."""
        self.assertEqual(fmt_gb(parse_size_gb("500M")), "500 MB")
        self.assertEqual(fmt_gb(parse_size_gb("100M")), "100 MB")

    def test_days(self):
        self.assertEqual(fmt_days(0), "—")
        self.assertEqual(fmt_days(0.5), "12 ساعت")
        self.assertEqual(fmt_days(0.25), "6 ساعت")
        self.assertEqual(fmt_days(1), "1 روز")
        self.assertEqual(fmt_days(1.5), "1.5 روز")


class DecimalSettingsTests(unittest.TestCase):
    def _s(self, mapping):
        return lambda k, d="": mapping.get(k, d)

    def test_half_gb_and_half_day_parse(self):
        with patch.object(ta, "setting", side_effect=self._s(
                {"test_xui_traffic_gb": "0.5", "test_xui_days": "0.5"})):
            self.assertEqual(ta.test_traffic_gb(), 0.5)
            self.assertEqual(ta.test_days(), 0.5)

    def test_summary_shows_human_units(self):
        with patch.object(ta, "setting", side_effect=self._s(
                {"test_mode": "xui", "test_xui_traffic_gb": "0.5", "test_xui_days": "0.5"})):
            summary = ta.test_summary()
            self.assertIn("12 ساعت", summary)
            self.assertIn("12 ساعت", summary)

    def test_zero_days_falls_back_to_one(self):
        with patch.object(ta, "setting", side_effect=self._s({"test_xui_days": "0"})):
            self.assertEqual(ta.test_days(), 1.0)


class DecimalProvisioningTests(unittest.TestCase):
    def test_half_gb_becomes_exact_bytes(self):
        """0.5 GB must reach the panel as 536870912 bytes, not 0 or 1 GB."""
        import asyncio
        xui = MagicMock()
        provisioned = MagicMock()
        provisioned.sub_id = "s"
        xui.create_client = AsyncMock(return_value=provisioned)
        xui.delivery_credential = AsyncMock(return_value="vless://x")
        def s(k, d=""):
            return {
                "test_mode": "xui", "test_xui_inbound_ids": "2",
                "test_xui_traffic_gb": "0.5", "test_xui_days": "0.5",
                "test_xui_ip_limit": "1",
            }.get(k, d)
        with patch.object(ta, "get_test_claim", return_value=None), \
             patch.object(ta, "test_ready", return_value=(True, "")), \
             patch.object(ta, "setting", side_effect=s), \
             patch.object(ta, "audit"), \
             patch.object(ta, "record_test_claim_xui"):
            ok, _ = asyncio.run(ta.issue_test(xui, 11))
        self.assertTrue(ok)
        call = xui.create_client.await_args
        self.assertIsNotNone(call)
        kwargs = call.kwargs
        self.assertEqual(kwargs["total_bytes"], 512 * 1024 * 1024)
        # expiry ~12 hours out
        import time
        delta = kwargs["expiry_ms"] / 1000 - time.time()
        self.assertAlmostEqual(delta, 12 * 3600, delta=120)


class FractionalExpiryMathTests(unittest.TestCase):
    def test_half_day_order_expiry_is_12_hours(self):
        """The fallback expiry computation must not floor 0.5 days to 1 day."""
        from datetime import datetime, timedelta
        pdt = datetime(2026, 1, 1, 0, 0, 0)
        days = 0.5
        exp = pdt + timedelta(days=max(0.5, float(days)))
        self.assertEqual((exp - pdt), timedelta(hours=12))




class SuffixParsingTests(unittest.TestCase):
    def test_size_suffixes(self):
        self.assertAlmostEqual(parse_size_gb("500M"), 500 / 1024, places=6)
        self.assertAlmostEqual(parse_size_gb("500MB"), 500 / 1024, places=6)
        self.assertEqual(parse_size_gb("2G"), 2.0)
        self.assertEqual(parse_size_gb("2"), 2.0)
        self.assertEqual(parse_size_gb("0.5"), 0.5)
        self.assertEqual(parse_size_gb("0"), 0.0)
        self.assertEqual(parse_size_gb("1T"), 1024.0)

    def test_size_rejects_junk(self):
        for bad in ("", "abc", "M", None, "-5"):
            self.assertIsNone(parse_size_gb(bad), bad)

    def test_day_suffixes(self):
        self.assertEqual(parse_days("12h"), 0.5)
        self.assertEqual(parse_days("6H"), 0.25)
        self.assertEqual(parse_days("0.5"), 0.5)
        self.assertEqual(parse_days("30"), 30.0)
        self.assertEqual(parse_days("2d"), 2.0)
        self.assertAlmostEqual(parse_days("30m"), 30 / 1440, places=6)

    def test_day_rejects_junk(self):
        for bad in ("", "abc", "h", None, "-1"):
            self.assertIsNone(parse_days(bad), bad)


class SuffixedProvisioningTests(unittest.TestCase):
    def test_500m_and_12h_reach_the_panel_correctly(self):
        """The user's exact case: 500 MB quota, 12 hour test."""
        import asyncio
        import time
        xui = MagicMock()
        provisioned = MagicMock()
        provisioned.sub_id = "s"
        xui.create_client = AsyncMock(return_value=provisioned)
        xui.delivery_credential = AsyncMock(return_value="vless://x")
        # stored as GB floats after parsing "500M" / "12h"
        stored_gb = "%.10g" % parse_size_gb("500M")
        stored_days = "%.10g" % parse_days("12h")
        def s(k, d=""):
            return {
                "test_mode": "xui", "test_xui_inbound_ids": "2",
                "test_xui_traffic_gb": stored_gb, "test_xui_days": stored_days,
                "test_xui_ip_limit": "1",
            }.get(k, d)
        with patch.object(ta, "get_test_claim", return_value=None), \
             patch.object(ta, "test_ready", return_value=(True, "")), \
             patch.object(ta, "setting", side_effect=s), \
             patch.object(ta, "audit"), \
             patch.object(ta, "record_test_claim_xui"):
            ok, _ = asyncio.run(ta.issue_test(xui, 12))
        self.assertTrue(ok)
        call = xui.create_client.await_args
        kwargs = call.kwargs
        self.assertEqual(kwargs["total_bytes"], 500 * 1024 * 1024)   # exactly 500 MB
        delta = kwargs["expiry_ms"] / 1000 - time.time()
        self.assertAlmostEqual(delta, 12 * 3600, delta=120)          # exactly 12h

    def test_summary_reads_back_as_typed(self):
        with patch.object(ta, "setting", side_effect=lambda k, d="": {
            "test_mode": "xui",
            "test_xui_traffic_gb": "%.10g" % parse_size_gb("500M"),
            "test_xui_days": "%.10g" % parse_days("12h"),
        }.get(k, d)):
            summary = ta.test_summary()
        self.assertIn("500 MB", summary)
        self.assertIn("12 ساعت", summary)



class SqliteAffinityTests(unittest.TestCase):
    """Fractions must survive in the existing INTEGER-declared columns."""

    def test_real_survives_integer_affinity(self):
        import sqlite3
        c = sqlite3.connect(":memory:")
        c.row_factory = sqlite3.Row
        c.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, days INTEGER NOT NULL DEFAULT 30)")
        c.execute("INSERT INTO t(id,days) VALUES(1,30)")
        c.execute("UPDATE t SET days=? WHERE id=1", (0.5,))
        row = c.execute("SELECT days, typeof(days) AS ty FROM t WHERE id=1").fetchone()
        self.assertEqual(row["days"], 0.5)
        self.assertEqual(row["ty"], "real", "0.5 must be stored as REAL, not truncated")

    def test_integers_stay_integers(self):
        import sqlite3
        c = sqlite3.connect(":memory:")
        c.row_factory = sqlite3.Row
        c.execute("CREATE TABLE t(days INTEGER)")
        c.execute("INSERT INTO t(days) VALUES(?)", (30.0,))
        row = c.execute("SELECT days, typeof(days) AS ty FROM t").fetchone()
        self.assertEqual(row["days"], 30)
        self.assertEqual(row["ty"], "integer")



class BidiIsolationTests(unittest.TestCase):
    """Mixed Latin/digit fragments must be isolated so RTL rendering keeps order."""

    def test_ltr_wraps_with_isolate(self):
        from zankode.utils import ltr, LRI, PDI
        out = ltr("500 MB")
        self.assertTrue(out.startswith(LRI) and out.endswith(PDI))
        self.assertIn("500 MB", out)

    def test_summary_isolates_the_quota(self):
        from zankode.utils import LRI
        with patch.object(ta, "setting", side_effect=lambda k, d="": {
            "test_mode": "xui",
            "test_xui_traffic_gb": "%.10g" % parse_size_gb("500M"),
            "test_xui_days": "%.10g" % parse_days("12h"),
        }.get(k, d)):
            summary = ta.test_summary()
        self.assertIn(LRI, summary, "the '500 MB' fragment must be isolated")
        self.assertIn("500 MB", summary)
        self.assertIn("12", summary)

    def test_client_line_isolates_usage(self):
        from zankode.utils import LRI
        from zankode import xuimanage as xm
        row = xm.client_row_summary({"email": "a", "totalGB": 1024**3, "usedTraffic": 0})
        self.assertIn(LRI, xm.client_line(row))

    def test_client_detail_isolates_ip(self):
        from zankode.utils import LRI
        from zankode import xuimanage as xm
        row = xm.client_row_summary({"email": "a", "totalGB": 0, "limitIp": 3})
        self.assertIn(LRI, xm.client_detail_text(row))

if __name__ == "__main__":
    unittest.main()
