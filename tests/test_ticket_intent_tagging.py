# -*- coding: utf-8 -*-
"""Intent auto-tagging for new tickets (never overwrites an agent's tag)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from zankode import storage
from zankode.features import support_quality as sq
from zankode.features.ticket_store import create_ticket


class DetectionTests(unittest.TestCase):
    def test_payment_intent(self):
        self.assertEqual(sq.detect_intent_tag("فیش واریز کردم ولی سفارش تأیید نشد"),
                         sq.detect_intent_tag("فیش واریز کردم"))

    def test_payment_wins_when_it_has_more_hits(self):
        self.assertEqual(sq.detect_intent_tag("فیش واریز و پرداخت من"), "پرداخت")

    def test_connection_intent(self):
        self.assertEqual(sq.detect_intent_tag("سرویس من قطع شده و وصل نمیشود"), "اتصال")

    def test_order_intent(self):
        self.assertEqual(sq.detect_intent_tag("میخوام سفارشم رو تمدید کنم"), "سفارش")

    def test_technical_intent(self):
        self.assertEqual(sq.detect_intent_tag("برنامه روی گوشی نصب نمیشه"), "فنی")

    def test_greeting_has_no_tag(self):
        self.assertEqual(sq.detect_intent_tag("سلام وقت بخیر"), "")

    def test_empty_text_has_no_tag(self):
        self.assertEqual(sq.detect_intent_tag(""), "")


class AutoTagTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        self.uid = 990
        storage.upsert_user(SimpleNamespace(id=self.uid, username="tu", full_name="TU"))

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def test_new_ticket_gets_the_intent_tag(self):
        tid = create_ticket(self.uid, "billing")
        tag = sq.auto_tag_ticket(tid, "فیش واریز کردم اما اعمال نشد")
        self.assertEqual(tag, "پرداخت")
        row = storage.get_ticket(tid)
        self.assertEqual(sq.ticket_tags(row), ["پرداخت"])

    def test_agent_tag_is_never_overwritten(self):
        tid = create_ticket(self.uid, "other")
        sq.set_ticket_tags(tid, ["VIP"])
        tag = sq.auto_tag_ticket(tid, "فیش واریز کردم")
        self.assertEqual(tag, "")
        self.assertEqual(sq.ticket_tags(storage.get_ticket(tid)), ["VIP"])

    def test_message_without_intent_leaves_ticket_untagged(self):
        tid = create_ticket(self.uid, "other")
        self.assertEqual(sq.auto_tag_ticket(tid, "سلام"), "")
        self.assertEqual(sq.ticket_tags(storage.get_ticket(tid)), [])

    def test_missing_ticket_is_safe(self):
        self.assertEqual(sq.auto_tag_ticket(999999, "فیش واریز"), "")


if __name__ == "__main__":
    unittest.main()
