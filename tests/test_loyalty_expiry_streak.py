# -*- coding: utf-8 -*-
"""Optional loyalty features: points expiry and the daily check-in streak."""

from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

from zankode import storage
from zankode.features import loyalty
from zankode.utils import db_dt, iran_now, now


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        storage.set_setting("loyalty_enabled", "1")
        self.uid = 980
        storage.upsert_user(SimpleNamespace(id=self.uid, username="lu", full_name="LU"))

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def _earn(self, points=50, days_old=0):
        with storage.db() as c:
            c.execute(
                "INSERT INTO loyalty_accounts(user_id,points,lifetime_points,tier,updated_at) "
                "VALUES(?,0,0,'bronze',?) ON CONFLICT(user_id) DO NOTHING",
                (self.uid, now()),
            )
            cur = c.execute(
                "INSERT INTO loyalty_ledger(user_id,points,kind,reference_type,reference_id,note,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (self.uid, points, "earn", "order", 999,
                 "test earn", db_dt(iran_now() - timedelta(days=days_old))),
            )
            earn_id = int(cur.lastrowid)
            c.execute(
                "UPDATE loyalty_accounts SET points=points+?, lifetime_points=lifetime_points+? "
                "WHERE user_id=?",
                (points, points, self.uid),
            )
        return earn_id

    def _points(self):
        return loyalty.loyalty_account(self.uid)["points"]


class ExpiryTests(_Base):
    def test_expiry_is_off_by_default(self):
        self._earn(50, days_old=400)
        self.assertEqual(loyalty.expire_points(), 0)
        self.assertEqual(self._points(), 50)

    def test_old_points_expire_once(self):
        storage.set_setting("loyalty_expire_days", "30")
        self._earn(50, days_old=40)
        self.assertEqual(loyalty.expire_points(), 1)
        self.assertEqual(self._points(), 0)
        # idempotent: a second pass finds the expire marker and does nothing
        self.assertEqual(loyalty.expire_points(), 0)
        with storage.db() as c:
            rows = c.execute(
                "SELECT points FROM loyalty_ledger WHERE kind='expire' AND user_id=?",
                (self.uid,),
            ).fetchall()
        self.assertEqual([int(r["points"]) for r in rows], [-50])

    def test_fresh_points_are_kept(self):
        storage.set_setting("loyalty_expire_days", "30")
        self._earn(50, days_old=5)
        self.assertEqual(loyalty.expire_points(), 0)
        self.assertEqual(self._points(), 50)

    def test_only_the_remaining_balance_is_removed(self):
        storage.set_setting("loyalty_expire_days", "30")
        self._earn(50, days_old=40)
        with storage.db() as c:
            c.execute("UPDATE loyalty_accounts SET points=20 WHERE user_id=?", (self.uid,))
        self.assertEqual(loyalty.expire_points(), 1)
        self.assertEqual(self._points(), 0)


class StreakTests(_Base):
    def _seen_today(self, day_dt):
        with storage.db() as c:
            c.execute(
                "UPDATE users SET last_seen=? WHERE user_id=?",
                (db_dt(day_dt), self.uid),
            )

    def test_streak_is_off_by_default(self):
        self._seen_today(iran_now())
        self.assertEqual(loyalty.process_loyalty_streak(), 0)
        self.assertEqual(self._points(), 0)

    def test_daily_streak_awards_once_per_day(self):
        storage.set_setting("loyalty_streak_reward", "5")
        day1 = iran_now()
        self._seen_today(day1)
        self.assertEqual(loyalty.process_loyalty_streak(day1), 1)
        self.assertEqual(self._points(), 5)
        # same day again -> guarded, no double award
        self.assertEqual(loyalty.process_loyalty_streak(day1), 0)
        self.assertEqual(self._points(), 5)

    def test_consecutive_day_extends_the_streak(self):
        storage.set_setting("loyalty_streak_reward", "5")
        day1 = iran_now()
        self._seen_today(day1)
        loyalty.process_loyalty_streak(day1)
        day2 = day1 + timedelta(days=1)
        self._seen_today(day2)
        self.assertEqual(loyalty.process_loyalty_streak(day2), 1)
        with storage.db() as c:
            row = c.execute(
                "SELECT streak FROM loyalty_streaks WHERE user_id=?", (self.uid,)
            ).fetchone()
        self.assertEqual(int(row["streak"]), 2)
        self.assertEqual(self._points(), 10)

    def test_gap_resets_the_streak(self):
        storage.set_setting("loyalty_streak_reward", "5")
        day1 = iran_now()
        self._seen_today(day1)
        loyalty.process_loyalty_streak(day1)
        day3 = day1 + timedelta(days=3)
        self._seen_today(day3)
        loyalty.process_loyalty_streak(day3)
        with storage.db() as c:
            row = c.execute(
                "SELECT streak FROM loyalty_streaks WHERE user_id=?", (self.uid,)
            ).fetchone()
        self.assertEqual(int(row["streak"]), 1)

    def test_blocked_user_is_not_rewarded(self):
        storage.set_setting("loyalty_streak_reward", "5")
        day1 = iran_now()
        self._seen_today(day1)
        with storage.db() as c:
            c.execute("UPDATE users SET is_blocked=1 WHERE user_id=?", (self.uid,))
        self.assertEqual(loyalty.process_loyalty_streak(day1), 0)


class DailyEntryPointTests(_Base):
    def test_daily_pass_reports_both_counts(self):
        storage.set_setting("loyalty_expire_days", "30")
        storage.set_setting("loyalty_streak_reward", "5")
        self._earn(50, days_old=40)
        day = iran_now()
        with storage.db() as c:
            c.execute("UPDATE users SET last_seen=? WHERE user_id=?", (db_dt(day), self.uid))
        result = loyalty.process_loyalty_daily(day)
        self.assertEqual(result["expired_users"], 1)
        self.assertEqual(result["streak_rewards"], 1)


if __name__ == "__main__":
    unittest.main()
