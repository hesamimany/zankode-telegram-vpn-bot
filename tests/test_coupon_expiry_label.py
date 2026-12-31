# -*- coding: utf-8 -*-
"""Coupon expiry countdown labels in the admin list and detail screens."""

from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import storage
from zankode.features import coupon_store as cs
from zankode.utils import db_dt, iran_now


def _coupon(expires_at=""):
    return {"code": "X1", "kind": cs.KIND_PERCENT, "value": 10, "max_uses": 1,
            "used_count": 0, "is_active": 1, "expires_at": expires_at}


class LabelTests(unittest.TestCase):
    def test_no_expiry_has_no_label(self):
        self.assertEqual(cs.coupon_expiry_label(_coupon("")), "")

    def test_days_left(self):
        exp = db_dt(iran_now() + timedelta(days=3, hours=1))
        self.assertEqual(cs.coupon_expiry_label(_coupon(exp)), "3 روز مانده")

    def test_hours_left(self):
        exp = db_dt(iran_now() + timedelta(hours=5))
        self.assertEqual(cs.coupon_expiry_label(_coupon(exp)), "5 ساعت مانده")

    def test_expired(self):
        exp = db_dt(iran_now() - timedelta(hours=1))
        self.assertEqual(cs.coupon_expiry_label(_coupon(exp)), "منقضی")

    def test_garbage_timestamp_is_blank(self):
        self.assertEqual(cs.coupon_expiry_label(_coupon("not-a-date")), "")


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def test_coupon_list_button_shows_countdown(self):
        import asyncio

        from zankode.handlers import admin_views

        cs.create_coupon("LIVE10", cs.KIND_PERCENT, 10, 5,
                         expires_at=db_dt(iran_now() + timedelta(days=2)))
        edit_mock = AsyncMock()
        with patch.object(admin_views, "edit", edit_mock):
            asyncio.run(admin_views.render_coupons(SimpleNamespace()))
        kb = edit_mock.await_args.args[2]
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("روز مانده" in lbl for lbl in labels), labels)

    def test_expired_coupon_is_marked_dead(self):
        import asyncio

        from zankode.handlers import admin_views

        cs.create_coupon("DEAD10", cs.KIND_PERCENT, 10, 5,
                         expires_at=db_dt(iran_now() - timedelta(hours=2)))
        edit_mock = AsyncMock()
        with patch.object(admin_views, "edit", edit_mock):
            asyncio.run(admin_views.render_coupons(SimpleNamespace()))
        kb = edit_mock.await_args.args[2]
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("⛔" in lbl and "DEAD10" in lbl for lbl in labels), labels)


if __name__ == "__main__":
    unittest.main()
