# -*- coding: utf-8 -*-
"""Stale crypto rate guard: invoice refusal + one owner alert per day."""

from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from zankode import services, storage
from zankode.payments import crypto as crypto_pay
from zankode.utils import db_dt, iran_now


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def _rate(self, *, toman="100000", hours_old=None):
        storage.set_setting("crypto_usdt_toman", str(toman))
        if hours_old is None:
            storage.set_setting("crypto_rate_updated_at", "")
        else:
            storage.set_setting(
                "crypto_rate_updated_at", db_dt(iran_now() - timedelta(hours=hours_old))
            )


class StaleDetectionTests(_Base):
    def test_fresh_rate_is_not_stale(self):
        self._rate(toman="100000", hours_old=1)
        self.assertFalse(crypto_pay.rate_is_stale())

    def test_old_rate_is_stale(self):
        self._rate(toman="100000", hours_old=30)
        self.assertTrue(crypto_pay.rate_is_stale())

    def test_unknown_age_is_not_treated_as_stale(self):
        self._rate(toman="100000", hours_old=None)
        self.assertFalse(crypto_pay.rate_is_stale())

    def test_unpriced_rate_is_not_stale(self):
        self._rate(toman="0", hours_old=100)
        self.assertFalse(crypto_pay.rate_is_stale())

    def test_window_zero_disables_the_guard(self):
        storage.set_setting("crypto_rate_max_age_hours", "0")
        self._rate(toman="100000", hours_old=1000)
        self.assertFalse(crypto_pay.rate_is_stale())

    def test_age_is_reported(self):
        self._rate(toman="100000", hours_old=5)
        age = crypto_pay.rate_age_hours()
        self.assertIsNotNone(age)
        self.assertAlmostEqual(age, 5, delta=0.2)


class InvoiceRefusalTests(_Base):
    def test_amount_for_order_refuses_a_stale_rate(self):
        self._rate(toman="100000", hours_old=48)
        with self.assertRaises(crypto_pay.CryptoError) as ctx:
            crypto_pay.amount_for_order(250000)
        self.assertIn("قدیمی", str(ctx.exception))

    def test_amount_for_order_works_with_a_fresh_rate(self):
        self._rate(toman="100000", hours_old=1)
        self.assertEqual(crypto_pay.amount_for_order(250000), "2.50")


class OwnerAlertTests(_Base):
    def _app(self):
        bot = SimpleNamespace(send_message=AsyncMock())
        return SimpleNamespace(bot=bot)

    def test_alert_is_sent_once_per_day(self):
        import asyncio

        self._rate(toman="100000", hours_old=30)
        app = self._app()
        asyncio.run(services._alert_stale_crypto_rate(app))
        asyncio.run(services._alert_stale_crypto_rate(app))
        self.assertEqual(app.bot.send_message.await_count, 1)
        body = app.bot.send_message.await_args.args[1]
        self.assertIn("قدیمی", body)

    def test_no_alert_for_fresh_rate(self):
        import asyncio

        self._rate(toman="100000", hours_old=1)
        app = self._app()
        asyncio.run(services._alert_stale_crypto_rate(app))
        self.assertEqual(app.bot.send_message.await_count, 0)

    def test_send_failure_is_swallowed(self):
        import asyncio

        self._rate(toman="100000", hours_old=30)
        app = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError("down"))))
        asyncio.run(services._alert_stale_crypto_rate(app))
        self.assertEqual(storage.setting("crypto_rate_alerted", ""), "")


if __name__ == "__main__":
    unittest.main()
