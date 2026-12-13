# -*- coding: utf-8 -*-
"""The purchase flow must state the traffic quota before the user pays.

Users were reaching the payment step without seeing how much traffic the plan
includes, so a plan with 500 MB and one with 100 GB looked identical.
"""
import unittest

from zankode import storage, ui
from zankode.utils import LRI, PDI, now


def _strip(s):
    return str(s).replace(LRI, "").replace(PDI, "")


class _User:
    """Minimal telegram.User stand-in for storage.upsert_user()."""

    def __init__(self, uid):
        self.id = uid
        self.username = f"u{uid}"
        self.full_name = f"User {uid}"
        self.first_name = f"User {uid}"
        self.last_name = ""


def make_user(uid):
    storage.upsert_user(_User(uid))


def make_plan(**kw):
    """Insert a plan the way the admin flow does (there is no create_plan())."""
    fields = {
        "title": "plan", "price": 1000, "description": "",
        "duration_days": 30, "provision_mode": "xui",
        "xui_inbound_ids": "1", "xui_traffic_gb": 0, "xui_ip_limit": 1,
    }
    fields.update(kw)
    ts = now()
    with storage.db() as c:
        cur = c.execute(
            "INSERT INTO plans(title,price,description,duration_days,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?)",
            (fields["title"], fields["price"], fields["description"],
             fields["duration_days"], ts, ts),
        )
        pid = int(cur.lastrowid)
        c.execute(
            "UPDATE plans SET provision_mode=?, xui_inbound_ids=?, xui_traffic_gb=?, "
            "xui_ip_limit=? WHERE id=?",
            (fields["provision_mode"], fields["xui_inbound_ids"],
             fields["xui_traffic_gb"], fields["xui_ip_limit"], pid),
        )
    return pid


class PlanQuotaTests(unittest.TestCase):
    def setUp(self):
        storage.init_db()
        make_user(9001)
        make_user(9002)
        self.pid = make_plan(
            title="تست حجم",
            price=100000,
            description="پلن آزمایشی",
            xui_traffic_gb=0.48828125,   # 500 MB
            xui_ip_limit=2,
        )
        self.oid = storage.create_order(uid=9001, plan=storage.get_plan(self.pid))

    def test_payment_page_shows_quota(self):
        o = storage.get_order(self.oid)
        text = _strip(ui.payment_text(o))
        self.assertIn("500 MB", text)
        self.assertIn("حجم سرویس", text)

    def test_order_page_shows_quota(self):
        o = storage.get_order(self.oid)
        text = _strip(ui.user_order_text(o))
        self.assertIn("500 MB", text)

    def test_payment_page_shows_duration(self):
        o = storage.get_order(self.oid)
        self.assertIn("30", _strip(ui.payment_text(o)))

    def test_unlimited_plan_reads_as_unlimited(self):
        pid = make_plan(title="نامحدود", price=1, xui_traffic_gb=0)
        oid = storage.create_order(uid=9002, plan=storage.get_plan(pid))
        text = _strip(ui.payment_text(storage.get_order(oid)))
        self.assertIn("نامحدود", text)

    def test_fractional_quota_is_not_truncated(self):
        """0.48828125 GB must read 500 MB, not 0 or 488 MB."""
        o = storage.get_order(self.oid)
        text = _strip(ui.payment_text(o))
        self.assertNotIn("0 B", text)
        self.assertIn("500 MB", text)

    def tearDown(self):
        with storage.db() as c:
            c.execute("DELETE FROM orders WHERE id=?", (self.oid,))
            c.execute("DELETE FROM plans WHERE id=?", (self.pid,))


if __name__ == "__main__":
    unittest.main()
