# -*- coding: utf-8 -*-
"""Ticket SLA age badge and first-claim-wins assignment."""

from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

from zankode import storage, ui
from zankode.features.ticket_store import claim_ticket, close_ticket, create_ticket
from zankode.utils import db_dt, iran_now


class BadgeTests(unittest.TestCase):
    def _ticket(self, **kw):
        base = {"status": "open", "assigned_to": None, "created_at": db_dt(iran_now())}
        base.update(kw)
        return base

    def test_fresh_unassigned_ticket_has_no_badge(self):
        self.assertEqual(ui.ticket_age_badge(self._ticket()), "")

    def test_unassigned_hours_old(self):
        t = self._ticket(created_at=db_dt(iran_now() - timedelta(hours=2, minutes=10)))
        self.assertEqual(ui.ticket_age_badge(t), "⏳ 2h")

    def test_unassigned_days_old(self):
        t = self._ticket(created_at=db_dt(iran_now() - timedelta(days=2, hours=1)))
        self.assertEqual(ui.ticket_age_badge(t), "⏳ 2d")

    def test_assigned_ticket_has_no_badge(self):
        t = self._ticket(
            assigned_to=901,
            created_at=db_dt(iran_now() - timedelta(hours=5)),
        )
        self.assertEqual(ui.ticket_age_badge(t), "")

    def test_closed_ticket_has_no_badge(self):
        t = self._ticket(
            status="closed",
            created_at=db_dt(iran_now() - timedelta(hours=5)),
        )
        self.assertEqual(ui.ticket_age_badge(t), "")

    def test_list_label_carries_the_badge(self):
        t = {"id": 5, "unread_admin": 0, "priority": "normal", "full_name": "علی",
             "category": "other", "status": "open", "assigned_to": None,
             "created_at": db_dt(iran_now() - timedelta(hours=3))}
        self.assertIn("⏳ 3h", ui.ticket_list_label(t))


class ClaimTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        self.uid = 995
        storage.upsert_user(SimpleNamespace(id=self.uid, username="tu", full_name="TU"))
        self.tid = create_ticket(self.uid, "billing")

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def test_first_claim_wins_and_second_is_refused(self):
        status, _ = claim_ticket(self.tid, 901)
        self.assertEqual(status, "ok")
        self.assertEqual(int(storage.get_ticket(self.tid)["assigned_to"]), 901)
        status2, row = claim_ticket(self.tid, 902)
        self.assertEqual(status2, "taken")
        self.assertEqual(int(row["assigned_to"]), 901)

    def test_claiming_your_own_ticket_is_idempotent(self):
        claim_ticket(self.tid, 901)
        status, _ = claim_ticket(self.tid, 901)
        self.assertEqual(status, "mine")

    def test_closed_ticket_cannot_be_claimed(self):
        close_ticket(self.tid, 901, "done")
        status, _ = claim_ticket(self.tid, 902)
        self.assertEqual(status, "closed")

    def test_missing_ticket(self):
        status, _ = claim_ticket(999999, 901)
        self.assertEqual(status, "missing")


if __name__ == "__main__":
    unittest.main()
