# -*- coding: utf-8 -*-
"""Owner alerts: heartbeat, error spike, backup failure, one per day each."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from zankode import storage
from zankode.features import observability, owner_alerts as oa
from zankode.utils import now


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text))


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        observability.reset_error_counts()

    def tearDown(self):
        observability.reset_error_counts()
        storage.DB_PATH = self._old
        self._tmp.cleanup()


class CheckTests(_Base):
    def test_heartbeat_stale(self):
        with patch("zankode.features.observability.heartbeat_age_seconds", return_value=99999):
            text = oa.check_heartbeat()
        self.assertIn("ضربان", text)

    def test_heartbeat_fresh(self):
        with patch("zankode.features.observability.heartbeat_age_seconds", return_value=5):
            self.assertEqual(oa.check_heartbeat(), "")

    def test_error_spike_below_threshold(self):
        storage.set_setting("owner_alert_error_spike", "10")
        observability.record_error(RuntimeError("x"), where="unhandled")
        self.assertEqual(oa.check_error_spike(), "")

    def test_error_spike_above_threshold(self):
        storage.set_setting("owner_alert_error_spike", "3")
        for _ in range(4):
            observability.record_error(RuntimeError("x"), where="unhandled")
        text = oa.check_error_spike()
        self.assertIn("خطا", text)

    def test_backup_failure_detected(self):
        with storage.db() as c:
            c.execute(
                "INSERT INTO backup_runs(filename,sha256,size,encrypted,status,detail,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                ("", "", 0, 0, "failed", "disk full", now()),
            )
        self.assertIn("بکاپ", oa.check_backup_failure())

    def test_backup_ok_is_silent(self):
        with storage.db() as c:
            c.execute(
                "INSERT INTO backup_runs(filename,sha256,size,encrypted,status,detail,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                ("b.zip", "abc", 10, 0, "ok", "", now()),
            )
        self.assertEqual(oa.check_backup_failure(), "")


class ProcessTests(_Base):
    def test_one_message_per_kind_per_day(self):
        storage.set_setting("owner_alert_error_spike", "2")
        bot = _Bot()
        with patch("zankode.config.ADMIN_USER_ID", 900), \
             patch("zankode.features.observability.heartbeat_age_seconds", return_value=5):
            for _ in range(3):
                observability.record_error(RuntimeError("x"), where="unhandled")
            first = asyncio.run(oa.process_owner_alerts(bot))
            self.assertEqual(first, 1)
            self.assertEqual(len(bot.sent), 1)
            self.assertEqual(bot.sent[0][0], 900)
            # second pass on the same day: nothing new
            second = asyncio.run(oa.process_owner_alerts(bot))
            self.assertEqual(second, 0)
            self.assertEqual(len(bot.sent), 1)

    def test_baseline_advances_so_spike_needs_new_errors(self):
        storage.set_setting("owner_alert_error_spike", "2")
        bot = _Bot()
        with patch("zankode.config.ADMIN_USER_ID", 900), \
             patch("zankode.features.observability.heartbeat_age_seconds", return_value=5):
            for _ in range(3):
                observability.record_error(RuntimeError("x"), where="unhandled")
            asyncio.run(oa.process_owner_alerts(bot))
        self.assertEqual(int(storage.setting("owner_alert_error_baseline", "0")), 3)
        self.assertIn("2026", storage.setting("owner_alert_errors_day", ""))


if __name__ == "__main__":
    unittest.main()
