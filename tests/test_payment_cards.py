# -*- coding: utf-8 -*-
"""Card-to-card payment cards: validation, CRUD, the single active card, and
the payer-card step that now precedes the invoice.

The invariants worth holding onto:

* exactly one active card, enforced by a partial unique index;
* an order freezes the card it showed, so editing the card list cannot redirect
  a payment someone already made;
* the payer's own card is captured once, before the invoice, and never silently
  overwritten.
"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from zankode import storage, ui
from zankode.payments import cards
from zankode.utils import LRI, PDI, now, rtl_safe

GOOD_CARD = "6037991155442233"       # بانک ملی, valid Luhn
GOOD_CARD_2 = "6104337812345674"     # بانک ملت


def _strip(value):
    return str(value).replace(LRI, "").replace(PDI, "")


class _User:
    def __init__(self, uid):
        self.id = uid
        self.username = f"u{uid}"
        self.full_name = f"User {uid}"
        self.first_name = f"User {uid}"
        self.last_name = ""


class _CardTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()

    def tearDown(self):
        storage.DB_PATH = self._old_db
        self._tmp.cleanup()

    def make_user(self, uid):
        storage.upsert_user(_User(uid))

    def make_plan(self, **kw):
        fields = {
            "title": "plan", "price": 250_000, "description": "",
            "duration_days": 30, "provision_mode": "inventory",
            "xui_inbound_ids": "", "xui_traffic_gb": 0, "xui_ip_limit": 1,
        }
        fields.update(kw)
        stamp = now()
        with storage.db() as c:
            cur = c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,stock_limit,is_active,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,0,1,?,?)",
                (fields["title"], fields["price"], fields["description"],
                 fields["duration_days"], fields["provision_mode"],
                 fields["xui_inbound_ids"], fields["xui_traffic_gb"],
                 fields["xui_ip_limit"], stamp, stamp),
            )
            plan_id = int(cur.lastrowid)
        return storage.get_plan(plan_id)


class CardValidationTest(_CardTestBase):
    def test_persian_digits_and_separators_are_normalised(self):
        self.assertEqual(cards.normalize_card_number("۶۰۳۷ ۹۹۱۱ ۵۵۴۴ ۲۲۳۳"), GOOD_CARD)
        self.assertEqual(cards.normalize_card_number("6037-9911-5544-2233"), GOOD_CARD)
        self.assertEqual(cards.normalize_card_number("6037 9911 5544 2233"), GOOD_CARD)

    def test_wrong_length_and_bad_checksum_are_rejected_with_a_reason(self):
        number, error = cards.parse_card_input("6037")
        self.assertIsNone(number)
        self.assertIn("۱۶ رقم", error)

        # Same BIN, last digit changed: passes length, fails Luhn.
        number, error = cards.parse_card_input("6037991155442234")
        self.assertIsNone(number)
        self.assertIn("معتبر نیست", error)

    def test_bank_is_resolved_from_the_bin_and_unknown_bins_still_pass(self):
        self.assertEqual(cards.bank_for(GOOD_CARD), "بانک ملی ایران")
        self.assertEqual(cards.bank_for(GOOD_CARD_2), "بانک ملت")
        self.assertEqual(cards.bank_for("9999990000000000"), "")

    def test_masked_display_hides_the_middle_digits(self):
        self.assertEqual(cards.format_card(GOOD_CARD), "6037 9911 5544 2233")
        self.assertEqual(cards.format_card(GOOD_CARD, masked=True), "6037 99** **** 2233")


class CardCrudTest(_CardTestBase):
    def test_first_card_becomes_active_and_mirrors_the_legacy_settings(self):
        card_id, error = cards.add_card(GOOD_CARD, "علی رضایی")
        self.assertEqual(error, "")
        active = cards.active_card()
        self.assertEqual(active["id"], card_id)
        self.assertEqual(storage.setting("card_number"), "6037 9911 5544 2233")
        self.assertEqual(storage.setting("card_holder"), "علی رضایی")

    def test_adding_the_same_number_twice_is_refused(self):
        cards.add_card(GOOD_CARD, "علی")
        card_id, error = cards.add_card(GOOD_CARD, "علی")
        self.assertIsNone(card_id)
        self.assertIn("قبلاً ثبت شده", error)

    def test_only_one_card_is_active_after_switching(self):
        first, _ = cards.add_card(GOOD_CARD, "اول")
        second, _ = cards.add_card(GOOD_CARD_2, "دوم")
        self.assertTrue(cards.activate_card(second))

        with storage.db() as c:
            actives = c.execute(
                "SELECT COUNT(*) FROM payment_cards WHERE is_active=1"
            ).fetchone()[0]
        self.assertEqual(actives, 1)
        self.assertEqual(cards.active_card()["id"], second)
        self.assertEqual(storage.setting("card_holder"), "دوم")
        # The first card is still listed, just not active.
        self.assertEqual([c["id"] for c in cards.list_cards()], [second, first])

    def test_deleting_the_active_card_promotes_the_oldest_remaining(self):
        first, _ = cards.add_card(GOOD_CARD, "اول")
        second, _ = cards.add_card(GOOD_CARD_2, "دوم")
        cards.activate_card(second)
        self.assertTrue(cards.delete_card(second))
        self.assertEqual(cards.active_card()["id"], first)

    def test_deleting_the_last_card_clears_the_legacy_settings(self):
        card_id, _ = cards.add_card(GOOD_CARD, "تنها")
        cards.delete_card(card_id)
        self.assertIsNone(cards.active_card())
        self.assertEqual(storage.setting("card_number"), "")

    def test_holder_and_bank_are_editable_but_the_number_is_not(self):
        card_id, _ = cards.add_card(GOOD_CARD, "علی")
        ok, error = cards.update_card(card_id, holder="محمد", bank="بانک ملی")
        self.assertTrue(ok, error)
        card = cards.get_card(card_id)
        self.assertEqual(card["holder"], "محمد")
        self.assertEqual(card["card_number"], GOOD_CARD)
        self.assertEqual(storage.setting("card_holder"), "محمد")

    def test_empty_holder_is_refused(self):
        card_id, _ = cards.add_card(GOOD_CARD, "علی")
        ok, error = cards.update_card(card_id, holder="   ")
        self.assertFalse(ok)
        self.assertIn("خالی", error)

    def test_legacy_single_card_setting_is_imported_once(self):
        storage.set_setting("card_number", "6037 9911 5544 2233")
        storage.set_setting("card_holder", "کارت قبلی")
        self.assertIsNotNone(cards.ensure_legacy_card())
        self.assertEqual(cards.active_card()["card_number"], GOOD_CARD)
        # Second call is a no-op, not a duplicate row.
        self.assertIsNone(cards.ensure_legacy_card())
        self.assertEqual(cards.count_cards(), 1)


class OrderCardSnapshotTest(_CardTestBase):
    def test_order_freezes_the_card_it_showed(self):
        first, _ = cards.add_card(GOOD_CARD, "کارت اول")
        plan = self.make_plan()
        self.make_user(501)
        oid = storage.create_order(501, plan, storage.iran_now(), "test")

        order = storage.get_order(oid)
        self.assertEqual(order["card_id"], first)
        self.assertEqual(order["card_number_snapshot"], GOOD_CARD)
        self.assertEqual(order["card_holder_snapshot"], "کارت اول")

        # Switch the active card; the open order must keep the old one.
        second, _ = cards.add_card(GOOD_CARD_2, "کارت دوم")
        cards.activate_card(second)
        order = storage.get_order(oid)
        self.assertEqual(order["card_number_snapshot"], GOOD_CARD)
        self.assertEqual(order["card_id"], first)

        text = _strip(ui.payment_text(order))
        self.assertIn("6037 9911 5544 2233", text)
        self.assertNotIn("6104 3378 1234 5674", text)

    def test_payer_card_is_captured_once_and_rendered_masked(self):
        cards.add_card(GOOD_CARD, "کارت مقصد")
        plan = self.make_plan()
        self.make_user(502)
        oid = storage.create_order(502, plan, storage.iran_now(), "test")

        self.assertTrue(storage.set_payer_card(oid, GOOD_CARD_2, "بانک ملت"))
        # A second message must not overwrite the card the buyer committed to.
        self.assertFalse(storage.set_payer_card(oid, GOOD_CARD, "بانک ملی"))

        order = storage.get_order(oid)
        self.assertEqual(order["payer_card"], GOOD_CARD_2)
        self.assertEqual(order["payer_card_bank"], "بانک ملت")

        text = _strip(ui.payment_text(order))
        self.assertIn("6104 33** **** 5674", text)
        self.assertIn("کارت پرداخت‌کننده", text)
        self.assertNotIn("6104 3378 1234 5674", text)

    def test_payer_card_is_refused_on_a_closed_order(self):
        plan = self.make_plan()
        self.make_user(503)
        oid = storage.create_order(503, plan, storage.iran_now(), "test")
        storage.update_status(oid, storage.CANCELLED)
        self.assertFalse(storage.set_payer_card(oid, GOOD_CARD_2))


class CardShuffleTest(_CardTestBase):
    def test_pool_defaults_to_active_card_and_uses_random_member_when_set(self):
        first, _ = cards.add_card(GOOD_CARD, "اول")
        second, _ = cards.add_card(GOOD_CARD_2, "دوم")

        self.assertEqual(cards.shuffle_cards(), [])
        self.assertEqual(cards.destination_card_for_order()["id"], first)

        self.assertTrue(cards.set_shuffle(second, True))
        self.assertEqual([c["id"] for c in cards.shuffle_cards()], [second])
        self.assertEqual(cards.destination_card_for_order()["id"], second)

        self.assertTrue(cards.set_shuffle(second, False))
        self.assertEqual(cards.destination_card_for_order()["id"], first)

    def test_unknown_card_cannot_join_the_pool(self):
        self.assertFalse(cards.set_shuffle(9999, True))

    def test_order_freezes_the_random_pick_and_ignores_non_pool_cards(self):
        first, _ = cards.add_card(GOOD_CARD, "اول")
        second, _ = cards.add_card(GOOD_CARD_2, "دوم")
        cards.set_shuffle(second, True)
        plan = self.make_plan()
        self.make_user(504)

        seen_pools = []

        def pick(pool):
            seen_pools.append([c["id"] for c in pool])
            return pool[-1]

        with patch.object(cards.random, "choice", side_effect=pick):
            oid = storage.create_order(504, plan, storage.iran_now(), "test")

        self.assertEqual(seen_pools, [[second]])
        order = storage.get_order(oid)
        self.assertEqual(order["card_id"], second)
        self.assertEqual(order["card_number_snapshot"], GOOD_CARD_2)
        text = _strip(ui.payment_text(order))
        self.assertIn("6104 3378 1234 5674", text)
        self.assertNotIn("6037 9911 5544 2233", text)


class CardNumberDisplayTest(_CardTestBase):
    def test_card_code_isolate_sits_outside_the_copyable_entity(self):
        cards.add_card(GOOD_CARD, "کارت مقصد")
        plan = self.make_plan()
        self.make_user(505)
        oid = storage.create_order(505, plan, storage.iran_now(), "test")

        text = ui.payment_text(storage.get_order(oid))
        expected = f"{LRI}<code>6037 9911 5544 2233</code>{PDI}"
        self.assertIn(expected, text)

        # The outgoing RTL pass must keep the isolate, and the code body itself
        # must stay free of invisible characters so tapping copies clean digits.
        sent = rtl_safe(text)
        self.assertIn(expected, sent)
        inner = sent.split("<code>", 1)[1].split("</code>", 1)[0]
        self.assertEqual(inner, "6037 9911 5544 2233")
        self.assertNotIn(LRI, inner)
        self.assertNotIn(PDI, inner)


class CardBackendPortabilityTest(unittest.TestCase):
    """The card store must work on SQLite and Postgres alike.

    SQLite has ``cursor.lastrowid``; Postgres does not. Reading it directly works
    locally and crashes only in production — and in the legacy-card import the
    insert runs from ``main()``, so a deploy crash-looped instead of starting.
    Inserts go through ``storage._insert_returning_id``.
    """

    def test_card_insert_does_not_read_lastrowid(self):
        source = (Path(__file__).resolve().parent.parent
                  / "zankode" / "payments" / "cards.py").read_text(encoding="utf-8")
        offending = [
            line.strip() for line in source.splitlines()
            if ".lastrowid" in line and not line.lstrip().startswith("#")
        ]
        self.assertEqual(
            offending, [],
            "cards.py must insert via storage._insert_returning_id, not .lastrowid",
        )


if __name__ == "__main__":
    unittest.main()
