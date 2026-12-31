# -*- coding: utf-8 -*-
"""Staged win-back messages for customers whose service ran out.

Off by default (``winback_enabled=0``) because it messages real users and hands
out discounts. Each stage (days after expiry, ``winback_stages`` default
``"3,10"``) fires at most once per customer, is skipped the moment they buy
something again, and carries a personal one-use percentage coupon.

Dedupe lives in the ``audit`` table (``action='winback'``, details
``uid=<id>;stage=<days>;...``): no new table for a marketing pass, and the admin
audit screen shows exactly who was nudged.
"""

from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any, Optional

from ..config import *  # noqa: F401,F403
from ..settings_schema import setting_csv_ints, setting_int
from ..storage import COMPLETED, audit, db, setting_on
from ..utils import db_dt, esc, iran_now, parse_db_dt

MAX_SENDS_PER_RUN = 50
MAX_ROWS = 500
ACTION = "winback"
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _stages() -> list[int]:
    return sorted({int(d) for d in setting_csv_ints("winback_stages", "3,10") if int(d) > 0})


def _coupon_days() -> int:
    return max(1, min(60, setting_int("winback_coupon_days", 7)))


def _coupon_percent() -> int:
    return max(1, min(90, setting_int("winback_coupon_percent", 10)))


def sent_stages(uid: int) -> set[int]:
    """Stages already delivered to this customer."""
    out: set[int] = set()
    try:
        with db() as c:
            rows = c.execute(
                "SELECT details FROM audit WHERE action=? AND details LIKE ?",
                (ACTION, f"uid={int(uid)};%"),
            ).fetchall()
    except Exception:
        return out
    for row in rows:
        text = str(row["details"] or "")
        for part in text.split(";"):
            if part.startswith("stage="):
                try:
                    out.add(int(part.split("=", 1)[1]))
                except ValueError:
                    pass
    return out


def _bought_since(uid: int, since_text: str, exclude_order_id: int = 0) -> bool:
    try:
        with db() as c:
            row = c.execute(
                "SELECT 1 FROM orders WHERE user_id=? AND status=? AND created_at>? "
                "AND id<>? LIMIT 1",
                (int(uid), COMPLETED, since_text, int(exclude_order_id or 0)),
            ).fetchone()
    except Exception:
        return False
    return row is not None


def _issue_coupon(uid: int, percent: int, days: int) -> str:
    from .coupon_store import KIND_PERCENT, create_coupon

    expires_at = db_dt(iran_now() + timedelta(days=days))
    for _ in range(3):
        code = "WB" + "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))
        ok, _reason = create_coupon(
            code, KIND_PERCENT, percent, 1,
            expires_at=expires_at, owner_user_id=int(uid),
        )
        if ok:
            return code
    return ""


def _target_uid(order: Any) -> int:
    if int(order["is_gift"] or 0):
        try:
            from ..storage import gift_for_order

            gift = gift_for_order(int(order["id"]))
            if gift and gift["status"] == "redeemed" and gift["recipient_user_id"]:
                return int(gift["recipient_user_id"])
        except Exception:
            return 0
        return 0
    return int(order["service_owner_user_id"] or order["user_id"] or 0)


def _candidates(now_text: str) -> list[Any]:
    with db() as c:
        return c.execute(
            "SELECT o.* FROM orders o JOIN users u ON u.user_id=o.user_id "
            "WHERE o.status=? AND o.id=COALESCE(o.service_root_order_id,o.id) "
            "AND o.expires_at IS NOT NULL AND o.expires_at < ? "
            "AND COALESCE(u.is_blocked,0)=0 "
            "ORDER BY o.expires_at DESC LIMIT ?",
            (COMPLETED, now_text, MAX_ROWS),
        ).fetchall()


async def process_winback(bot) -> int:
    """Send at most one win-back per eligible customer per run."""
    if not setting_on("winback_enabled"):
        return 0
    stages = _stages()
    if not stages:
        return 0
    from ..ui import is_admin, user_button

    n = iran_now()
    percent = _coupon_percent()
    coupon_days = _coupon_days()
    sent = 0
    seen: set[int] = set()
    for order in _candidates(db_dt(n)):
        if sent >= MAX_SENDS_PER_RUN:
            break
        exp = parse_db_dt(order["expires_at"])
        if exp is None:
            continue
        uid = _target_uid(order)
        if not uid or uid in seen:
            continue
        try:
            if is_admin(uid):
                continue
        except Exception:
            pass
        days = int((n - exp).total_seconds() // 86400)
        applicable = [s for s in stages if days >= s]
        if not applicable:
            continue
        stage = max(applicable)
        if stage in sent_stages(uid):
            continue
        if _bought_since(uid, str(order["expires_at"]), int(order["id"])):
            continue
        seen.add(uid)
        code = _issue_coupon(uid, percent, coupon_days)
        lines = [
            "💤 <b>سرویس‌ت مدتی است غیرفعال شده</b>",
            "",
            f"📦 {esc(order['plan_title'] or '')}",
            f"📅 پایان اعتبار: <b>{esc(str(order['expires_at'])[:10])}</b>",
            "",
        ]
        if code:
            lines.extend([
                f"🎟 کد تخفیف <b>{percent}٪</b> برای خرید بعدی: <code>{code}</code>",
                f"⏳ اعتبار کد: <b>{coupon_days}</b> روز • یک‌بار مصرف",
                "",
            ])
        lines.append("اگر می‌خواهی دوباره وصل شوی، از منوی خرید شروع کن.")
        try:
            await bot.send_message(
                uid,
                premium_html("\n".join(lines)),
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([
                    [user_button("🛍 خرید سرویس", callback_data="u:plans", style="success")],
                    [user_button("🏠 منوی اصلی", callback_data="u:home", style="danger")],
                ]),
            )
        except TelegramError:
            continue
        except Exception:
            continue
        audit(uid, ACTION, f"uid={uid};stage={stage};order={order['id']};code={code}")
        sent += 1
    return sent
