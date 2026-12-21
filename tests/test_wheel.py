# -*- coding: utf-8 -*-
"""Wheel of fortune: prize table, the spin transaction, and cooldown.

The wheel pays wallet money, so the tests pin the money side: the entry fee is
charged only with a usable balance, the prize is credited exactly once, every
spin leaves an auditable row, and a disabled wheel never pays anything.
"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zankode import storage, wheel as wheelmod
from zankode.storage import (
    spin_wheel,
    wheel_cooldown_remaining,
    wheel_last_spin,
    wheel_set_prizes,
    wheel_settings,
    wheel_stats,
)

UID = 999000111


def _single_prize(label="۵ هزار تومان", kind="wallet", value=5_000):
    """A wheel where every spin lands on the same sector (deterministic)."""
    return [
        {"label": label, "kind": kind, "value": value, "weight": 100},
        {"label": "پوچ", "kind": "none", "value": 0, "weight": 1},
    ]


class _WheelCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_path = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        now = storage.now()
        with storage.db() as c:
            c.execute(
                "INSERT INTO users(user_id,full_name,created_at,last_seen,wallet_balance) "
                "VALUES(?,?,?,?,?)",
                (UID, "spinner", now, now, 0),
            )
        storage.set_setting("wheel_enabled", "1")
        storage.set_setting("wheel_cost", "0")
        storage.set_setting("wheel_cooldown_hours", "0")
        wheel_set_prizes(_single_prize())

        # Land every spin on sector 0 so a test asserts the prize maths, not luck.
        picker = mock.patch("zankode.wheel.pick_prize", return_value=0)
        picker.start()
        self.addCleanup(picker.stop)

    def tearDown(self):
        storage.DB_PATH = self._old_path
        self._tmp.cleanup()

    def _fund(self, amount: int):
        storage.change_wallet(UID, amount, "test_topup")


class PrizeTableTest(_WheelCase):
    def test_invalid_entries_are_dropped(self):
        clean = wheelmod.normalize_prizes([
            {"label": "خوب", "kind": "wallet", "value": 10_000, "weight": 10},
            {"label": "بد", "kind": "wallet", "value": -5, "weight": 10},
            {"label": "درصد بد", "kind": "coupon", "value": 500, "weight": 10},
            {"label": "وزن صفر", "kind": "none", "value": 0, "weight": 0},
            {"label": "دومی", "kind": "coupon", "value": 20, "weight": 5},
        ])
        labels = [p["label"] for p in clean]
        self.assertEqual(labels, ["خوب", "دومی"])

    def test_empty_table_falls_back_to_defaults(self):
        self.assertEqual(len(wheelmod.normalize_prizes("")), len(wheelmod.DEFAULT_PRIZES))
        self.assertEqual(len(wheelmod.normalize_prizes("not json")), len(wheelmod.DEFAULT_PRIZES))
        self.assertEqual(len(wheelmod.normalize_prizes([{"kind": "wallet"}])),
                         len(wheelmod.DEFAULT_PRIZES))

    def test_sector_cap_is_enforced(self):
        many = [
            {"label": f"p{i}", "kind": "wallet", "value": 1_000, "weight": 1}
            for i in range(wheelmod.MAX_SECTORS + 3)
        ]
        self.assertEqual(len(wheelmod.normalize_prizes(many)), wheelmod.MAX_SECTORS)

    def test_chance_labels_are_readable(self):
        table = wheelmod.sector_table(wheelmod.DEFAULT_PRIZES)
        self.assertIn("٪", table)


class SpinTest(_WheelCase):
    def test_disabled_wheel_never_pays(self):
        storage.set_setting("wheel_enabled", "0")
        ok, msg, result = spin_wheel(UID)
        self.assertFalse(ok)
        self.assertIn("غیرفعال", msg)
        self.assertEqual(result, {})
        self.assertEqual(storage.wallet_balance(UID), 0)
        self.assertIsNone(wheel_last_spin(UID))

    def test_wallet_prize_is_credited_and_recorded(self):
        ok, msg, result = spin_wheel(UID)
        self.assertTrue(ok, msg)
        self.assertEqual(result["prize"]["kind"], "wallet")
        self.assertEqual(storage.wallet_balance(UID), 5_000)
        self.assertIsNotNone(wheel_last_spin(UID))
        self.assertEqual(wheel_stats()["paid"], 5_000)

        with storage.db() as c:
            txs = c.execute(
                "SELECT * FROM wallet_transactions WHERE user_id=? AND tx_type='wheel_prize'",
                (UID,),
            ).fetchall()
        self.assertEqual(len(txs), 1)
        self.assertEqual(int(txs[0]["amount"]), 5_000)

    def test_entry_fee_is_charged_from_the_wallet(self):
        storage.set_setting("wheel_cost", "3000")
        ok, msg, _ = spin_wheel(UID)
        self.assertFalse(ok)
        self.assertIn("موجودی", msg)

        self._fund(10_000)
        ok, msg, result = spin_wheel(UID)
        self.assertTrue(ok, msg)
        self.assertEqual(result["cost"], 3_000)
        # 10,000 - 3,000 fee + 5,000 prize
        self.assertEqual(storage.wallet_balance(UID), 12_000)
        self.assertEqual(wheel_stats()["charged"], 3_000)

    def test_cooldown_blocks_a_second_spin(self):
        storage.set_setting("wheel_cooldown_hours", "24")
        ok, msg, _ = spin_wheel(UID)
        self.assertTrue(ok, msg)

        self.assertGreater(wheel_cooldown_remaining(UID), 0)
        ok, msg, _ = spin_wheel(UID)
        self.assertFalse(ok)
        self.assertIn("مانده", msg)
        self.assertEqual(storage.wallet_balance(UID), 5_000)

    def test_coupon_prize_issues_a_personal_code(self):
        wheel_set_prizes(_single_prize("تخفیف ۲۰٪", "coupon", 20))
        ok, msg, result = spin_wheel(UID)
        self.assertTrue(ok, msg)
        code = result["coupon_code"]
        self.assertTrue(code.startswith("WHEEL-"))

        cp = storage.coupon_by_code(code)
        self.assertIsNotNone(cp)
        self.assertEqual(int(cp["owner_user_id"]), UID)
        self.assertEqual(int(cp["max_uses"]), 1)
        self.assertEqual(str(cp["kind"]), "percent")
        self.assertTrue(str(cp["expires_at"]))

        # Personal: nobody else can spend it, the owner can.
        other = UID + 1
        now = storage.now()
        with storage.db() as c:
            c.execute(
                "INSERT INTO users(user_id,full_name,created_at,last_seen) VALUES(?,?,?,?)",
                (other, "other", now, now),
            )
            cur = c.execute(
                "INSERT INTO orders(user_id,plan_title,base_amount,final_amount,status,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                (other, "پلن تست", 100_000, 100_000, storage.AWAIT_RECEIPT, now, now),
            )
            other_order = int(cur.lastrowid)

        ok, msg = storage.apply_coupon(other, other_order, code)
        self.assertFalse(ok)
        self.assertIn("حساب شما", msg)
        self.assertEqual(storage.get_order(other_order)["discount_amount"], 0)

    def test_empty_prize_is_recorded_without_payment(self):
        wheel_set_prizes(_single_prize("پوچ", "none", 0))
        ok, msg, result = spin_wheel(UID)
        self.assertTrue(ok, msg)
        self.assertEqual(result["prize"]["kind"], "none")
        self.assertEqual(storage.wallet_balance(UID), 0)
        self.assertEqual(wheel_stats()["spins"], 1)


class WheelImageTest(_WheelCase):
    def test_png_and_gif_render_when_pillow_is_available(self):
        if not wheelmod.is_available():
            self.skipTest("Pillow not installed")

        png = wheelmod.wheel_image(wheelmod.DEFAULT_PRIZES, 2)
        self.assertIsNotNone(png)
        self.assertGreater(len(png.getvalue()), 1000)

        gif = wheelmod.wheel_animation(wheelmod.DEFAULT_PRIZES, 2, frames=4)
        self.assertIsNotNone(gif)
        self.assertGreater(len(gif.getvalue()), 1000)
        self.assertTrue(gif.getvalue().startswith(b"GIF"))

    def test_winner_lands_under_the_pointer(self):
        count = len(wheelmod.DEFAULT_PRIZES)
        for winner in range(count):
            rotation = wheelmod.final_rotation(winner, count, turns=0)
            step = 360 / count
            parked = (-90 + rotation + (winner + 0.5) * step) % 360
            self.assertAlmostEqual(parked, 270, places=4)  # 270° == top


if __name__ == "__main__":
    unittest.main()

class DrawOddsTest(unittest.TestCase):
    """The draw itself, without touching the database."""

    def test_pick_always_returns_a_real_sector(self):
        prizes = wheelmod.DEFAULT_PRIZES
        for _ in range(50):
            self.assertIn(wheelmod.pick_prize(prizes), range(len(prizes)))

    def test_heavier_sector_wins_more_often(self):
        prizes = [
            {"label": "light", "kind": "none", "value": 0, "weight": 1},
            {"label": "heavy", "kind": "none", "value": 0, "weight": 999},
        ]
        picks = [wheelmod.pick_prize(prizes) for _ in range(300)]
        self.assertGreater(picks.count(1), picks.count(0))
