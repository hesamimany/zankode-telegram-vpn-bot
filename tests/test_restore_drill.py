# -*- coding: utf-8 -*-
"""Monthly restore drill: newest archive restores, counts are reported."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from zankode import storage
from zankode.features import backup, restore_drill as rd


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text))


class RestoreDrillTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        storage.upsert_user(SimpleNamespace(id=701, username="du", full_name="DU"))

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def test_successful_drill_reports_counts(self):
        backup.create_backup()
        report = rd.drill_once()
        self.assertTrue(report["ok"], report.get("reason"))
        self.assertGreaterEqual(report["restored"]["users"], 1)
        self.assertGreaterEqual(report["live"]["users"], 1)
        self.assertIn("موفق", rd.drill_text(report))

    def test_corrupted_archive_fails_the_drill(self):
        bad = Path(self._tmp.name) / "backups" / "broken.sqlite3"
        bad.parent.mkdir(parents=True, exist_ok=True)
        bad.write_bytes(b"not a sqlite file at all")
        report = rd.drill_once(bad)
        self.assertFalse(report["ok"])
        self.assertIn("restore-failed", report["reason"])

    def test_scratch_file_is_cleaned_up(self):
        backup.create_backup()
        rd.drill_once()
        leftovers = list((Path(self._tmp.name) / "backups").glob(".restore_drill_tmp*"))
        self.assertEqual(leftovers, [])

    def test_monthly_pass_sends_one_message(self):
        backup.create_backup()
        bot = _Bot()
        with patch("zankode.config.ADMIN_USER_ID", 900):
            first = asyncio.run(rd.process_restore_drill(bot))
            second = asyncio.run(rd.process_restore_drill(bot))
        self.assertTrue(first["ok"])
        self.assertEqual(second["reason"], "already-done")
        self.assertEqual(len(bot.sent), 1)
        self.assertEqual(bot.sent[0][0], 900)


if __name__ == "__main__":
    unittest.main()
