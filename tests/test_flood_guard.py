# -*- coding: utf-8 -*-
"""Global new-user flood allowance per minute."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from zankode import storage
from zankode.features import flood_guard


class FloodGuardTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        flood_guard.reset()

    def tearDown(self):
        flood_guard.reset()
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def test_off_by_default_allows_everything(self):
        for i in range(50):
            allowed, _ = flood_guard.note_new_user(now_ts=1000.0 + i * 0.1)
            self.assertTrue(allowed)

    def test_limit_blocks_after_allowance(self):
        storage.set_setting("flood_new_user_per_min", "2")
        self.assertTrue(flood_guard.note_new_user(now_ts=1000.0)[0])
        self.assertTrue(flood_guard.note_new_user(now_ts=1000.5)[0])
        allowed, count = flood_guard.note_new_user(now_ts=1001.0)
        self.assertFalse(allowed)
        self.assertEqual(count, 3)

    def test_window_rolls_over(self):
        storage.set_setting("flood_new_user_per_min", "1")
        self.assertTrue(flood_guard.note_new_user(now_ts=1000.0)[0])
        self.assertFalse(flood_guard.note_new_user(now_ts=1030.0)[0])
        # once a full minute passes from the latest attempt, the window empties
        self.assertTrue(flood_guard.note_new_user(now_ts=1100.0)[0])

    def test_alert_is_rate_limited(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        storage.set_setting("flood_new_user_per_min", "1")
        storage.set_setting("flood_alerted_at", "0")
        bot = SimpleNamespace(send_message=AsyncMock())
        # ADMIN_USER_ID is 0 in tests -> nothing sent, no crash
        self.assertFalse(asyncio.run(flood_guard.alert_owner_once(bot, 5)))
        self.assertEqual(bot.send_message.await_count, 0)


if __name__ == "__main__":
    unittest.main()
