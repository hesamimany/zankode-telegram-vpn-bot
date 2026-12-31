# -*- coding: utf-8 -*-
"""Loyalty points and cashback.

Completed orders earn points (``loyalty_points_per_1000`` per 1,000 Toman),
scaled by the customer's tier. Points are redeemable to the wallet once the
balance reaches ``loyalty_min_redeem``, at ``loyalty_point_toman`` per point.
The whole program is off by default (``loyalty_enabled=0``) because it pays
real wallet credit.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Optional

from ..config import *  # noqa: F401,F403
from ..settings_schema import setting_bool, setting_int
from ..storage import COMPLETED, audit, db, get_order, now, set_setting, setting
from ..utils import db_dt, iran_now, money

TIER_MULTIPLIER = {"bronze": 1.0, "silver": 1.25, "gold": 1.5}
TIER_LABELS = {"bronze": "🥉 برنزی", "silver": "🥈 نقره‌ای", "gold": "🥇 طلایی"}
TIER_ORDER = ("bronze", "silver", "gold")


def enabled() -> bool:
    return setting_bool("loyalty_enabled")


def tier_for(lifetime_points: int) -> str:
    points = int(lifetime_points or 0)
    silver = max(0, setting_int("loyalty_tier_silver", 500))
    gold = max(silver, setting_int("loyalty_tier_gold", 2000))
    if points >= gold:
        return "gold"
    if points >= silver:
        return "silver"
    return "bronze"


def _ensure_account(c, uid: int) -> None:
    c.execute(
        "INSERT INTO loyalty_accounts(user_id,points,lifetime_points,tier,updated_at) "
        "VALUES(?,0,0,'bronze',?) ON CONFLICT(user_id) DO NOTHING",
        (int(uid), now()),
    )


def loyalty_account(uid: int) -> dict[str, Any]:
    with db() as c:
        row = c.execute(
            "SELECT * FROM loyalty_accounts WHERE user_id=?", (int(uid),)
        ).fetchone()
    points = int(row["points"] or 0) if row else 0
    lifetime = int(row["lifetime_points"] or 0) if row else 0
    tier = tier_for(lifetime)
    silver = max(0, setting_int("loyalty_tier_silver", 500))
    gold = max(silver, setting_int("loyalty_tier_gold", 2000))
    if tier == "bronze":
        next_tier, needed = "نقره‌ای", max(0, silver - lifetime)
    elif tier == "silver":
        next_tier, needed = "طلایی", max(0, gold - lifetime)
    else:
        next_tier, needed = "", 0
    return {
        "points": points,
        "lifetime_points": lifetime,
        "tier": tier,
        "tier_label": TIER_LABELS.get(tier, tier),
        "multiplier": TIER_MULTIPLIER.get(tier, 1.0),
        "next_tier": next_tier,
        "needed": needed,
        "point_toman": setting_int("loyalty_point_toman", 100),
        "min_redeem": setting_int("loyalty_min_redeem", 100),
        "enabled": enabled(),
        "value_toman": points * setting_int("loyalty_point_toman", 100),
    }


def points_for_amount(uid: int, amount: int) -> int:
    rate = max(0, setting_int("loyalty_points_per_1000", 1))
    if rate <= 0 or int(amount or 0) <= 0:
        return 0
    base = int(amount) * rate // 1000
    if base <= 0:
        return 0
    mult = TIER_MULTIPLIER.get(tier_for(loyalty_account(uid)["lifetime_points"]), 1.0)
    return max(1, int(base * mult))


def award_order_points(order_id: int) -> int:
    """Award points once for a completed order; returns points added (0 if none)."""
    if not enabled():
        return 0
    o = get_order(int(order_id))
    if not o or str(o["status"]) != COMPLETED:
        return 0
    uid = int(o["user_id"])
    points = points_for_amount(uid, int(o["final_amount"] or 0))
    if points <= 0:
        return 0
    n = now()
    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")
        _ensure_account(c, uid)
        existing = c.execute(
            "SELECT 1 FROM loyalty_ledger WHERE reference_type='order' "
            "AND reference_id=? AND kind='earn'",
            (int(order_id),),
        ).fetchone()
        if existing:
            c.rollback()
            return 0
        c.execute(
            "INSERT INTO loyalty_ledger(user_id,points,kind,reference_type,reference_id,note,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (uid, points, "earn", "order", int(order_id),
             f"امتیاز خرید سفارش #{order_id}", n),
        )
        row = c.execute(
            "SELECT points,lifetime_points FROM loyalty_accounts WHERE user_id=?", (uid,)
        ).fetchone()
        new_points = int(row["points"] or 0) + points
        new_lifetime = int(row["lifetime_points"] or 0) + points
        c.execute(
            "UPDATE loyalty_accounts SET points=?,lifetime_points=?,tier=?,updated_at=? "
            "WHERE user_id=?",
            (new_points, new_lifetime, tier_for(new_lifetime), n, uid),
        )
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()
    audit(uid, "loyalty_earn", f"order={order_id};points={points}")
    return points


def award_points(
    uid: int,
    points: int,
    *,
    kind: str = "bonus",
    note: str = "",
    reference_type: str = "",
    reference_id: Optional[int] = None,
) -> int:
    """Add points outside an order (streak/reward); returns points added.

    Respects ``loyalty_enabled``; lifetime_points/tier move with the award so a
    streak cannot demote a tier. Idempotency is the caller's job (the streak
    pass records one ledger row per user per day).
    """
    if not enabled():
        return 0
    amount = int(points or 0)
    if amount <= 0:
        return 0
    n = now()
    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")
        _ensure_account(c, int(uid))
        c.execute(
            "INSERT INTO loyalty_ledger(user_id,points,kind,reference_type,reference_id,note,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (int(uid), amount, str(kind)[:40], str(reference_type or ""), reference_id, str(note or "")[:200], n),
        )
        row = c.execute(
            "SELECT points,lifetime_points FROM loyalty_accounts WHERE user_id=?", (int(uid),)
        ).fetchone()
        new_points = int(row["points"] or 0) + amount
        new_lifetime = int(row["lifetime_points"] or 0) + amount
        c.execute(
            "UPDATE loyalty_accounts SET points=?,lifetime_points=?,tier=?,updated_at=? "
            "WHERE user_id=?",
            (new_points, new_lifetime, tier_for(new_lifetime), n, int(uid)),
        )
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()
    return amount


def expire_points(now_dt=None) -> int:
    """Expire earned points older than ``loyalty_expire_days`` (0 = off).

    Each old earn row expires once: a negative ``kind='expire'`` ledger row
    keyed on ``reference_type='earn'``/``reference_id=<earn id>`` marks it, so
    the pass is idempotent and can run on every loop tick. Only points still on
    the account are removed (a customer who already redeemed keeps the value).
    Returns the number of customers touched.
    """
    days = max(0, setting_int("loyalty_expire_days", 0))
    if days <= 0 or not enabled():
        return 0
    cutoff = db_dt((now_dt or iran_now()) - timedelta(days=days))
    n = now()
    touched: set[int] = set()
    with db() as c:
        rows = c.execute(
            "SELECT id,user_id,points FROM loyalty_ledger "
            "WHERE kind='earn' AND points>0 AND created_at<? ORDER BY id",
            (cutoff,),
        ).fetchall()
        for row in rows:
            uid = int(row["user_id"])
            already = c.execute(
                "SELECT 1 FROM loyalty_ledger WHERE kind='expire' "
                "AND reference_type='earn' AND reference_id=? LIMIT 1",
                (int(row["id"]),),
            ).fetchone()
            if already:
                continue
            acct = c.execute(
                "SELECT points FROM loyalty_accounts WHERE user_id=?", (uid,)
            ).fetchone()
            balance = int(acct["points"] or 0) if acct else 0
            amount = min(int(row["points"]), balance)
            if amount <= 0:
                continue
            c.execute(
                "INSERT INTO loyalty_ledger(user_id,points,kind,reference_type,reference_id,note,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (uid, -amount, "expire", "earn", int(row["id"]),
                 f"انقضای امتیاز پس از {days} روز", n),
            )
            c.execute(
                "UPDATE loyalty_accounts SET points=?,updated_at=? WHERE user_id=?",
                (balance - amount, n, uid),
            )
            touched.add(uid)
    return len(touched)


def _streak_state(c, uid: int):
    return c.execute(
        "SELECT last_day,streak FROM loyalty_streaks WHERE user_id=?", (int(uid),)
    ).fetchone()


def process_loyalty_streak(now_dt=None) -> int:
    """Daily check-in streak: one reward per consecutive day the user showed up.

    Runs once per day (guarded by ``loyalty_streak_last_day``); reward points
    come from ``loyalty_streak_reward`` (0 = off). Activity is ``users.last_seen``
    today, so no per-interaction write is added to the hot path. Returns the
    number of rewards granted.
    """
    reward = max(0, setting_int("loyalty_streak_reward", 0))
    if reward <= 0 or not enabled():
        return 0

    n = now_dt or iran_now()
    today = n.strftime("%Y-%m-%d")
    if str(setting("loyalty_streak_last_day", "") or "") == today:
        return 0
    yesterday = (n - timedelta(days=1)).strftime("%Y-%m-%d")
    day_start = f"{today} 00:00:00"
    with db() as c:
        seen = c.execute(
            "SELECT user_id,last_seen FROM users WHERE COALESCE(is_blocked,0)=0 AND last_seen>=?",
            (day_start,),
        ).fetchall()
    granted = 0
    for row in seen:
        uid = int(row["user_id"])
        with db() as c:
            state = _streak_state(c, uid)
            last_day = str(state["last_day"] or "") if state else ""
            if last_day == today:
                continue
            streak = (int(state["streak"] or 0) + 1) if (state and last_day == yesterday) else 1
            if state:
                c.execute(
                    "UPDATE loyalty_streaks SET last_day=?,streak=? WHERE user_id=?",
                    (today, streak, uid),
                )
            else:
                c.execute(
                    "INSERT INTO loyalty_streaks(user_id,last_day,streak) VALUES(?,?,?)",
                    (uid, today, streak),
                )
        if award_points(uid, reward, kind="streak", note=f"streak day {today}") > 0:
            granted += 1
    set_setting("loyalty_streak_last_day", today)
    return granted


def process_loyalty_daily(now_dt=None) -> dict[str, int]:
    """One ops-loop entry point: expired points + daily streak rewards."""
    expired = expire_points(now_dt)
    streaks = process_loyalty_streak(now_dt)
    return {"expired_users": expired, "streak_rewards": streaks}


def redeem_points(uid: int, points: Optional[int] = None) -> tuple[bool, str, int]:
    """Convert points to wallet credit atomically. Returns (ok, msg, toman)."""
    if not enabled():
        return False, "برنامه امتیازدهی فعال نیست.", 0
    acct = loyalty_account(uid)
    available = acct["points"]
    min_redeem = acct["min_redeem"]
    amount_points = available if points is None else int(points)
    if amount_points <= 0 or amount_points > available:
        return False, "امتیاز کافی نداری.", 0
    if amount_points < min_redeem:
        return False, f"حداقل امتیاز برای تبدیل {min_redeem} است.", 0
    point_value = acct["point_toman"]
    toman = amount_points * point_value
    if toman <= 0:
        return False, "ارزش امتیاز تنظیم نشده است.", 0
    n = now()
    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute(
            "SELECT points FROM loyalty_accounts WHERE user_id=?", (uid,)
        ).fetchone()
        current = int(row["points"] or 0) if row else 0
        if current < amount_points:
            c.rollback()
            return False, "امتیاز کافی نداری.", 0
        c.execute(
            "UPDATE loyalty_accounts SET points=?,updated_at=? WHERE user_id=?",
            (current - amount_points, n, uid),
        )
        c.execute(
            "INSERT INTO loyalty_ledger(user_id,points,kind,reference_type,note,created_at) "
            "VALUES(?,?,'redeem','wallet',?,?)",
            (uid, -amount_points, f"تبدیل {amount_points} امتیاز به کیف پول", n),
        )
        user_row = c.execute(
            "SELECT wallet_balance FROM users WHERE user_id=?", (uid,)
        ).fetchone()
        if not user_row:
            c.rollback()
            return False, "حساب کاربری پیدا نشد.", 0
        new_bal = int(user_row["wallet_balance"] or 0) + toman
        c.execute("UPDATE users SET wallet_balance=? WHERE user_id=?", (new_bal, uid))
        c.execute(
            "INSERT INTO wallet_transactions(user_id,amount,tx_type,reference_type,note,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (uid, toman, "loyalty_redeem", "loyalty",
             f"تبدیل {amount_points} امتیاز باشگاه", n),
        )
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()
    audit(uid, "loyalty_redeem", f"points={amount_points};toman={toman}")
    return True, f"{amount_points} امتیاز به {money(toman)} کیف پول تبدیل شد.", toman


def loyalty_summary_text(uid: int) -> str:
    acct = loyalty_account(uid)
    lines = [
        "⭐ <b>باشگاه امتیازها</b>",
        "",
        f"🏅 سطح: <b>{acct['tier_label']}</b> • ضریب امتیاز: <b>×{acct['multiplier']}</b>",
        f"💰 امتیاز فعلی: <b>{acct['points']}</b> (ارزش: <b>{money(acct['value_toman'])}</b>)",
        f"📈 امتیاز کل عمر: <b>{acct['lifetime_points']}</b>",
    ]
    if acct["next_tier"]:
        lines.append(
            f"🎯 تا سطح {acct['next_tier']}: <b>{acct['needed']}</b> امتیاز دیگر"
        )
    else:
        lines.append("👑 به بالاترین سطح باشگاه رسیده‌ای.")
    lines += [
        "",
        f"💸 هر امتیاز = <b>{money(acct['point_toman'])}</b>",
        f"🔁 حداقل تبدیل: <b>{acct['min_redeem']}</b> امتیاز",
        "",
        "با هر خرید موفق به‌صورت خودکار امتیاز می‌گیری.",
    ]
    if not acct["enabled"]:
        lines.append("\n⚪ باشگاه امتیازها فعلاً غیرفعال است.")
    return "\n".join(lines)
