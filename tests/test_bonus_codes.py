# -*- coding: utf-8 -*-
"""Bonus (wallet) codes and the coupon limits added alongside them.

A bonus code is the only place in the bot where typing a string credits real
money, so every guard is pinned here: single use per user, capacity ceiling,
expiry, the no-infinite-cap rule at creation, and the strict split between
"code for an order" and "code for the wallet".
"""

import tempfile
import unittest
from pathlib import Path

from zankode import storage
from zankode.storage import (
    AWAIT_RECEIPT,
    apply_coupon,
    create_coupon,
    coupon_by_code,
    coupon_expiry_from_days,
    coupon_remaining,
    redeem_bonus_code,
)

UID = 777000111
OTHER_UID = 777000222


class _DbCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_path = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        self._add_user(UID)
        self._add_user(OTHER_UID)

    def tearDown(self):
        storage.DB_PATH = self._old_path
        self._tmp.cleanup()

    @staticmethod
    def _add_user(uid: int):
        now = storage.now()
        with storage.db() as c:
            c.execute(
                "INSERT INTO users(user_id,full_name,created_at,last_seen) VALUES(?,?,?,?)",
                (uid, f"user{uid}", now, now),
            )

    @staticmethod
    def _make_order(uid: int, base: int, plan_id: int = None) -> int:
        now = storage.now()
        with storage.db() as c:
            cur = c.execute(
                "INSERT INTO orders(user_id,plan_id,plan_title,base_amount,final_amount,status,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (uid, plan_id, "پلن تست", base, base, AWAIT_RECEIPT, now, now),
            )
            return int(cur.lastrowid)

    @staticmethod
    def _make_plan(product_id, title: str = "پلن") -> int:
        stamp = storage.now()
        with storage.db() as c:
            cur = c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,stock_limit,is_active,"
                "created_at,updated_at,product_id) VALUES(?,?,?,?,?,?,?,?,0,1,?,?,?)",
                (title, 100_000, "", 30, "inventory", "", 0, 1, stamp, stamp, product_id),
            )
            return int(cur.lastrowid)


class BonusCodeCreationTest(_DbCase):
    def test_wallet_code_requires_a_use_cap(self):
        ok, msg = create_coupon("NOLIMIT", "wallet", 50_000, 0)
        self.assertFalse(ok)
        self.assertIn("سقف", msg)
        self.assertIsNone(coupon_by_code("NOLIMIT"))

    def test_wallet_code_amount_is_bounded(self):
        self.assertFalse(create_coupon("TOOBIG", "wallet", 50_000_000, 10)[0])
        self.assertFalse(create_coupon("TOOSMALL", "wallet", 100, 10)[0])
        self.assertTrue(create_coupon("JUSTFIT", "wallet", 50_000, 10)[0])

    def test_percent_code_cannot_exceed_one_hundred(self):
        self.assertFalse(create_coupon("OVER", "percent", 150, 10)[0])
        self.assertTrue(create_coupon("FIFTY", "percent", 50, 10)[0])

    def test_duplicate_code_is_rejected_case_insensitively(self):
        self.assertTrue(create_coupon("dup", "wallet", 20_000, 5)[0])
        ok, msg = create_coupon("DUP", "wallet", 20_000, 5)
        self.assertFalse(ok)
        self.assertIn("قبلاً", msg)

    def test_code_case_is_preserved_for_mixed_input(self):
        ok, code = create_coupon(" offMiXed10 ", "percent", 10, 5)
        self.assertTrue(ok)
        self.assertEqual(code, "offMiXed10")
        self.assertEqual(coupon_by_code("offMiXed10")["code"], "offMiXed10")
        self.assertEqual(coupon_by_code("OFFMIXED10")["code"], "offMiXed10")


class BonusCodeRedemptionTest(_DbCase):
    def test_wallet_credit_is_exactly_once(self):
        create_coupon("GIFT50", "wallet", 50_000, 10)
        ok, msg = redeem_bonus_code(UID, "gift50")
        self.assertTrue(ok)
        self.assertIn("50,000", msg)
        self.assertEqual(storage.wallet_balance(UID), 50_000)

        cp = coupon_by_code("GIFT50")
        self.assertEqual(int(cp["used_count"]), 1)
        self.assertEqual(coupon_remaining(cp), 9)

        # The credit is a real ledger entry, not a bare balance update.
        with storage.db() as c:
            txs = c.execute(
                "SELECT * FROM wallet_transactions WHERE user_id=? AND tx_type='bonus_code'",
                (UID,),
            ).fetchall()
            uses = c.execute(
                "SELECT * FROM coupon_uses WHERE coupon_id=? AND user_id=?",
                (cp["id"], UID),
            ).fetchall()
        self.assertEqual(len(txs), 1)
        self.assertEqual(int(txs[0]["amount"]), 50_000)
        self.assertEqual(str(txs[0]["reference_type"]), "coupon")
        self.assertEqual(len(uses), 1)
        # 0 marks a redemption with no order behind it.
        self.assertEqual(int(uses[0]["order_id"]), 0)

        ok, msg = redeem_bonus_code(UID, "GIFT50")
        self.assertFalse(ok)
        self.assertIn("قبلاً", msg)
        self.assertEqual(storage.wallet_balance(UID), 50_000)

    def test_capacity_ceiling_stops_further_redemptions(self):
        create_coupon("ONEONLY", "wallet", 10_000, 1)
        self.assertTrue(redeem_bonus_code(UID, "ONEONLY")[0])
        ok, msg = redeem_bonus_code(OTHER_UID, "ONEONLY")
        self.assertFalse(ok)
        self.assertIn("ظرفیت", msg)
        self.assertEqual(storage.wallet_balance(OTHER_UID), 0)

    def test_expired_code_is_refused(self):
        past = storage.db_dt(storage.iran_now() - storage.timedelta(days=1))
        create_coupon("OLD", "wallet", 30_000, 10, expires_at=past)
        ok, msg = redeem_bonus_code(UID, "OLD")
        self.assertFalse(ok)
        self.assertIn("منقضی", msg)
        self.assertEqual(storage.wallet_balance(UID), 0)

    def test_disabled_code_is_refused(self):
        create_coupon("OFF", "wallet", 30_000, 10)
        with storage.db() as c:
            c.execute("UPDATE coupons SET is_active=0 WHERE code='OFF'")
        ok, msg = redeem_bonus_code(UID, "OFF")
        self.assertFalse(ok)
        self.assertIn("معتبر نیست", msg)

    def test_order_code_does_not_pay_the_wallet(self):
        create_coupon("OFF20", "percent", 20, 10)
        ok, msg = redeem_bonus_code(UID, "OFF20")
        self.assertFalse(ok)
        self.assertIn("سفارش", msg)
        self.assertEqual(storage.wallet_balance(UID), 0)

    def test_bonus_code_cannot_be_applied_to_an_order(self):
        order_id = self._make_order(UID, 100_000)
        create_coupon("GIFT50", "wallet", 50_000, 10)
        ok, msg = apply_coupon(UID, order_id, "GIFT50")
        self.assertFalse(ok)
        self.assertIn("کیف پول", msg)
        self.assertEqual(storage.get_order(order_id)["discount_amount"], 0)


class OrderCouponLimitTest(_DbCase):
    def test_max_discount_caps_a_percentage_code(self):
        order_id = self._make_order(UID, 1_000_000)
        create_coupon("HALF", "percent", 50, 10, max_discount=100_000)
        ok, _ = apply_coupon(UID, order_id, "HALF")
        self.assertTrue(ok)
        order = storage.get_order(order_id)
        self.assertEqual(int(order["discount_amount"]), 100_000)
        self.assertEqual(int(order["final_amount"]), 900_000)

    def test_min_amount_blocks_a_small_order(self):
        order_id = self._make_order(UID, 90_000)
        create_coupon("BIGONLY", "fixed", 20_000, 10, min_amount=500_000)
        ok, msg = apply_coupon(UID, order_id, "BIGONLY")
        self.assertFalse(ok)
        self.assertIn("بالای", msg)
        self.assertEqual(storage.get_order(order_id)["discount_amount"], 0)

    def test_expired_discount_code_is_refused(self):
        order_id = self._make_order(UID, 100_000)
        past = storage.db_dt(storage.iran_now() - storage.timedelta(days=1))
        create_coupon("GONE", "percent", 10, 10, expires_at=past)
        ok, msg = apply_coupon(UID, order_id, "GONE")
        self.assertFalse(ok)
        self.assertIn("منقضی", msg)

    def test_expiry_helper_round_trips(self):
        self.assertEqual(coupon_expiry_from_days(0), "")
        future = coupon_expiry_from_days(30)
        self.assertTrue(future)
        self.assertGreater(future, storage.now())


class CouponScopeTest(_DbCase):
    """Discount codes pinned to a category, a product, or one plan variant."""

    def setUp(self):
        super().setUp()
        self.cat_a = storage.create_plan_category("دسته A")
        self.cat_b = storage.create_plan_category("دسته B")
        self.prod_a = storage.create_product("محصول A", category_id=self.cat_a)
        self.prod_b = storage.create_product("محصول B", category_id=self.cat_b)
        self.plan_a1 = self._make_plan(self.prod_a, "پلن A1")
        self.plan_a2 = self._make_plan(self.prod_a, "پلن A2")
        self.plan_b1 = self._make_plan(self.prod_b, "پلن B1")

    def test_default_scope_is_general_and_works_on_any_plan(self):
        ok, _ = create_coupon("GEN", "percent", 10, 5)
        self.assertTrue(ok)
        cp = coupon_by_code("GEN")
        self.assertEqual(storage.coupon_scope(cp), ("all", 0))
        order = self._make_order(UID, 100_000, plan_id=self.plan_b1)
        self.assertTrue(apply_coupon(UID, order, "GEN")[0])

    def test_product_scope_accepts_its_product_and_refuses_others(self):
        ok, msg = create_coupon(
            "PRODA", "percent", 10, 5,
            scope_type="product", scope_id=self.prod_a,
        )
        self.assertTrue(ok, msg)
        wrong = self._make_order(UID, 100_000, plan_id=self.plan_b1)
        bad_ok, bad_msg = apply_coupon(UID, wrong, "PRODA")
        self.assertFalse(bad_ok)
        self.assertIn("محصول", bad_msg)
        self.assertIn("محصول A", bad_msg)
        self.assertEqual(int(storage.get_order(wrong)["discount_amount"]), 0)

        right = self._make_order(UID, 100_000, plan_id=self.plan_a2)
        self.assertTrue(apply_coupon(UID, right, "PRODA")[0])

    def test_category_scope_accepts_any_plan_in_its_category(self):
        ok, msg = create_coupon(
            "CATA", "fixed", 20_000, 5,
            scope_type="category", scope_id=self.cat_a,
        )
        self.assertTrue(ok, msg)
        wrong = self._make_order(UID, 100_000, plan_id=self.plan_b1)
        bad_ok, bad_msg = apply_coupon(UID, wrong, "CATA")
        self.assertFalse(bad_ok)
        self.assertIn("دسته‌بندی", bad_msg)

        right = self._make_order(UID, 100_000, plan_id=self.plan_a1)
        good_ok, _ = apply_coupon(UID, right, "CATA")
        self.assertTrue(good_ok)
        self.assertEqual(int(storage.get_order(right)["discount_amount"]), 20_000)

    def test_plan_scope_distinguishes_variants_of_the_same_product(self):
        ok, msg = create_coupon(
            "PLANA1", "percent", 15, 5,
            scope_type="plan", scope_id=self.plan_a1,
        )
        self.assertTrue(ok, msg)
        sibling = self._make_order(UID, 100_000, plan_id=self.plan_a2)
        bad_ok, bad_msg = apply_coupon(UID, sibling, "PLANA1")
        self.assertFalse(bad_ok)
        self.assertIn("پلن", bad_msg)

        exact = self._make_order(UID, 100_000, plan_id=self.plan_a1)
        self.assertTrue(apply_coupon(UID, exact, "PLANA1")[0])

    def test_wallet_code_cannot_be_scoped_to_a_product(self):
        ok, msg = create_coupon(
            "WGIFT", "wallet", 50_000, 5,
            scope_type="product", scope_id=self.prod_a,
        )
        self.assertFalse(ok)
        self.assertIn("محدوده", msg)
        self.assertIsNone(coupon_by_code("WGIFT"))

    def test_unknown_scope_target_is_refused(self):
        ok, msg = create_coupon(
            "GHOST", "percent", 10, 5,
            scope_type="product", scope_id=999_999,
        )
        self.assertFalse(ok)
        self.assertIn("پیدا نشد", msg)
        self.assertIsNone(coupon_by_code("GHOST"))

    def test_bulk_creation_keeps_the_scope_and_scope_label(self):
        ok, codes = storage.bulk_create_coupons(
            3, "percent", 10, 2, min_len=6, max_len=6, prefix="P",
            scope_type="product", scope_id=self.prod_a,
        )
        self.assertTrue(ok, codes)
        cp = coupon_by_code(codes[0])
        self.assertEqual(storage.coupon_scope(cp), ("product", self.prod_a))
        self.assertIn("محصول A", storage.coupon_scope_label(cp))

    def test_scope_token_parser(self):
        self.assertEqual(storage.parse_coupon_scope_token(""), ("all", 0))
        self.assertEqual(storage.parse_coupon_scope_token("all"), ("all", 0))
        self.assertEqual(storage.parse_coupon_scope_token("product:3"), ("product", 3))
        self.assertEqual(storage.parse_coupon_scope_token("cat:2"), ("category", 2))
        self.assertEqual(storage.parse_coupon_scope_token("plan:5"), ("plan", 5))
        self.assertIsNone(storage.parse_coupon_scope_token("bogus"))
        self.assertIsNone(storage.parse_coupon_scope_token("product:x"))


if __name__ == "__main__":
    unittest.main()