# -*- coding: utf-8 -*-
"""Wheel-of-fortune persistence extracted from the storage monolith."""

from __future__ import annotations

from ..config import *
from ..utils import *
from .. import wheel as wheelmod
from ..storage import db, now, setting, setting_on, set_setting, to_int, change_wallet
from .coupon_store import *

# ============================ Wheel of fortune ============================
# Every spin is one transaction: entry fee out of the wallet, draw, prize in,
# and a wheel_spins row so the result can be audited like any other payout.

def wheel_settings() -> dict[str, Any]:
    """Current wheel configuration, with prizes already validated."""
    return {
        "enabled": setting_on("wheel_enabled"),
        "cost": max(0, to_int(setting("wheel_cost", "0")) or 0),
        "cooldown_hours": max(0, to_int(setting("wheel_cooldown_hours", "24")) or 0),
        "prizes": wheelmod.normalize_prizes(setting("wheel_prizes", "")),
    }


def wheel_set_prizes(prizes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Persist a validated prize table; returns what was actually stored."""
    clean = wheelmod.normalize_prizes(prizes)
    set_setting("wheel_prizes", wheelmod.dump_prizes(clean))
    return clean


def wheel_last_spin(uid: int):
    with db() as c:
        return c.execute(
            "SELECT * FROM wheel_spins WHERE user_id=? ORDER BY id DESC LIMIT 1",
            (uid,),
        ).fetchone()


def _wait_label(seconds: int) -> str:
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes = rest // 60
    if hours:
        return f"{hours} ساعت و {minutes} دقیقه"
    if minutes:
        return f"{minutes} دقیقه"
    return "کمتر از یک دقیقه"


def human_wait(seconds: int) -> str:
    """Short Persian label for a remaining wait, used in user-facing text."""
    return _wait_label(seconds)


def wheel_cooldown_remaining(uid: int, cooldown_hours: Optional[int] = None) -> int:
    """Seconds until this user may spin again (0 when ready)."""
    hours = wheel_settings()["cooldown_hours"] if cooldown_hours is None else int(cooldown_hours)
    if hours <= 0:
        return 0
    last = wheel_last_spin(uid)
    if not last:
        return 0
    last_dt = parse_db_dt(str(last["created_at"]))
    if not last_dt:
        return 0
    delta = (last_dt + timedelta(hours=hours) - iran_now()).total_seconds()
    return max(0, int(delta))


def spin_wheel(uid: int) -> tuple[bool, str, dict[str, Any]]:
    """Run one spin. Returns (ok, error_message, result_payload)."""
    cfg = wheel_settings()
    if not cfg["enabled"]:
        return False, "گردونه شانس فعلاً غیرفعال است.", {}

    prizes = cfg["prizes"]
    cost = int(cfg["cost"])
    wait = wheel_cooldown_remaining(uid, cfg["cooldown_hours"])
    if wait > 0:
        return False, f"تا چرخش بعدی {_wait_label(wait)} مانده.", {"wait": wait}

    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute(
            "SELECT wallet_balance FROM users WHERE user_id=?", (uid,)
        ).fetchone()
        if not row:
            c.rollback()
            return False, "حساب کاربری پیدا نشد.", {}

        balance = int(row["wallet_balance"] or 0)
        if cost > balance:
            c.rollback()
            return False, f"برای چرخش {money(cost)} موجودی کیف پول لازم است.", {}

        stamp = now()
        if cost:
            balance -= cost
            c.execute("UPDATE users SET wallet_balance=? WHERE user_id=?", (balance, uid))
            c.execute(
                "INSERT INTO wallet_transactions(user_id,amount,tx_type,reference_type,"
                "reference_id,note,created_at) VALUES(?,?,?,?,?,?,?)",
                (uid, -cost, "wheel_cost", "wheel", None, "هزینه چرخش گردونه", stamp),
            )

        sector = wheelmod.pick_prize(prizes)
        prize = prizes[sector]
        coupon_code = ""
        if prize["kind"] == wheelmod.PRIZE_KIND_WALLET:
            balance += int(prize["value"])
            c.execute("UPDATE users SET wallet_balance=? WHERE user_id=?", (balance, uid))
            c.execute(
                "INSERT INTO wallet_transactions(user_id,amount,tx_type,reference_type,"
                "reference_id,note,created_at) VALUES(?,?,?,?,?,?,?)",
                (uid, int(prize["value"]), "wheel_prize", "wheel", None,
                 f"جایزه گردونه: {prize['label']}", stamp),
            )
        elif prize["kind"] == wheelmod.PRIZE_KIND_COUPON:
            # A personal code: owner-bound, one use, seven days to spend.
            coupon_code = f"WHEEL-{secrets.token_hex(3).upper()}"
            c.execute(
                "INSERT INTO coupons(code,kind,value,max_uses,used_count,is_active,"
                "created_at,expires_at,min_amount,max_discount,owner_user_id) "
                "VALUES(?,?,?,?,0,1,?,?,0,0,?)",
                (coupon_code, KIND_PERCENT, int(prize["value"]), 1, stamp,
                 coupon_expiry_from_days(7), int(uid)),
            )

        c.execute(
            "INSERT INTO wheel_spins(user_id,sector,prize_label,prize_kind,prize_value,"
            "cost,created_at) VALUES(?,?,?,?,?,?,?)",
            (uid, sector, str(prize["label"])[:40], str(prize["kind"]),
             int(prize["value"]), cost, stamp),
        )
        c.commit()
        return True, "", {
            "prize": prize,
            "sector": sector,
            "prizes": prizes,
            "coupon_code": coupon_code,
            "balance": balance,
            "cost": cost,
        }

    except INTEGRITY_ERRORS:
        c.rollback()
        return False, "چرخش ثبت نشد؛ دوباره تلاش کن.", {}
    except Exception:
        c.rollback()
        log.exception("wheel spin failed uid=%s", uid)
        return False, "خطای موقت در چرخش گردونه؛ دوباره تلاش کن.", {}
    finally:
        c.close()


def wheel_stats() -> dict[str, Any]:
    """Owner-facing numbers: how many spins, and what they have paid out."""
    with db() as c:
        row = c.execute(
            "SELECT COUNT(*) AS spins, "
            "COALESCE(SUM(CASE WHEN prize_kind='wallet' THEN prize_value ELSE 0 END),0) AS paid, "
            "COALESCE(SUM(cost),0) AS charged, "
            "COUNT(DISTINCT user_id) AS players "
            "FROM wheel_spins"
        ).fetchone()
    return {
        "spins": int(row["spins"] or 0),
        "paid": int(row["paid"] or 0),
        "charged": int(row["charged"] or 0),
        "players": int(row["players"] or 0),
    }
