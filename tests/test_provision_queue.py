# -*- coding: utf-8 -*-
"""Provisioning outbox: paid orders whose panel call failed are retried."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import services, storage
from zankode.features import provision_queue as pq
from zankode.utils import db_dt, iran_now, now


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
        self.uid = 999
        storage.upsert_user(SimpleNamespace(id=self.uid, username="pq", full_name="PQ"))
        ts = now()
        with storage.db() as c:
            self.pid = int(c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("plan-pq", 100000, "", 30, "xui", "1", 0, 1, ts, ts),
            ).lastrowid)
        self.oid = int(storage.create_order(self.uid, storage.get_plan(self.pid)))
        storage.update_status(self.oid, storage.APPROVED, approved=True)

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def _make_due(self, oid=None):
        with storage.db() as c:
            c.execute(
                "UPDATE provision_queue SET next_attempt_at=? WHERE order_id=?",
                (db_dt(iran_now() - timedelta(minutes=1)), int(oid or self.oid)),
            )

    def _row(self, oid=None):
        with storage.db() as c:
            return c.execute(
                "SELECT * FROM provision_queue WHERE order_id=?", (int(oid or self.oid),)
            ).fetchone()


class QueueTests(_Base):
    def test_enqueue_sets_backoff(self):
        pq.enqueue(self.oid, "panel down")
        row = self._row()
        self.assertEqual(int(row["attempts"]), 1)
        self.assertIn("panel down", row["last_error"])
        self.assertGreater(str(row["next_attempt_at"]), db_dt(iran_now()))

    def test_second_enqueue_advances_attempts_and_backoff(self):
        pq.enqueue(self.oid, "x")
        pq.enqueue(self.oid, "y")
        row = self._row()
        self.assertEqual(int(row["attempts"]), 2)

    def test_pending_only_returns_due_rows(self):
        pq.enqueue(self.oid, "x")
        self.assertEqual(pq.pending(), [])
        self._make_due()
        self.assertEqual([int(r["order_id"]) for r in pq.pending()], [self.oid])


class ProcessTests(_Base):
    def _context(self):
        return SimpleNamespace(bot=_Bot())

    def test_successful_retry_clears_the_row(self):
        pq.enqueue(self.oid, "panel down")
        self._make_due()
        with patch.object(services, "fulfill_approved_order", AsyncMock(return_value=True)):
            delivered = asyncio.run(pq.process_provision_queue(self._context()))
        self.assertEqual(delivered, 1)
        self.assertIsNone(self._row())

    def test_failed_retry_bumps_the_backoff(self):
        pq.enqueue(self.oid, "panel down")
        self._make_due()
        with patch.object(services, "fulfill_approved_order", AsyncMock(return_value=False)):
            delivered = asyncio.run(pq.process_provision_queue(self._context()))
        self.assertEqual(delivered, 0)
        row = self._row()
        self.assertEqual(int(row["attempts"]), 2)
        self.assertGreater(str(row["next_attempt_at"]), db_dt(iran_now()))

    def test_exhausted_attempts_alert_the_owner_and_drop_the_row(self):
        pq.enqueue(self.oid, "panel down")
        with storage.db() as c:
            c.execute(
                "UPDATE provision_queue SET attempts=?, next_attempt_at=? WHERE order_id=?",
                (pq.MAX_ATTEMPTS, db_dt(iran_now() - timedelta(minutes=1)), self.oid),
            )
        context = self._context()
        with patch.object(services, "fulfill_approved_order", AsyncMock(return_value=False)), \
             patch("zankode.config.ADMIN_USER_ID", 900):
            asyncio.run(pq.process_provision_queue(context))
        self.assertIsNone(self._row())
        self.assertEqual(len(context.bot.sent), 1)
        self.assertEqual(context.bot.sent[0][0], 900)

    def test_order_no_longer_approved_is_dropped_silently(self):
        pq.enqueue(self.oid, "panel down")
        self._make_due()
        storage.update_status(self.oid, storage.COMPLETED, completed=True)
        with patch.object(services, "fulfill_approved_order", AsyncMock(return_value=True)) as mocked:
            asyncio.run(pq.process_provision_queue(self._context()))
        self.assertFalse(mocked.await_count)
        self.assertIsNone(self._row())


class EnqueueHookTests(_Base):
    def test_failed_xui_delivery_enqueues_the_order(self):
        context = SimpleNamespace(bot=_Bot())
        with patch.object(services, "provision_xui_order", AsyncMock(return_value=False)):
            delivered = asyncio.run(
                services.fulfill_approved_order(context, self.oid, actor="admin")
            )
        self.assertFalse(delivered)
        row = self._row()
        self.assertIsNotNone(row)
        self.assertEqual(int(row["attempts"]), 1)

    def test_outbox_actor_does_not_re_enqueue_itself(self):
        context = SimpleNamespace(bot=_Bot())
        with patch.object(services, "provision_xui_order", AsyncMock(return_value=False)):
            asyncio.run(services.fulfill_approved_order(context, self.oid, actor="outbox"))
        self.assertIsNone(self._row())


if __name__ == "__main__":
    unittest.main()
