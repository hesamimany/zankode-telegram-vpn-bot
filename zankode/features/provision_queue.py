# -*- coding: utf-8 -*-
"""Provisioning outbox: retry paid 3X-UI orders when the panel was down.

A payment can be approved while 3X-UI is unreachable. The order then sits in
``approved`` with no credential — paid, undelivered, and previously with no
automatic retry. This outbox records such failures, retries with exponential
backoff from the operations loop, and alerts the owner when it gives up after a
few attempts (a human still has the "retry" button on the order screen).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from ..config import *  # noqa: F401,F403
from ..storage import APPROVED, audit, db, get_order, now
from ..utils import db_dt, iran_now

MAX_ATTEMPTS = 6
MAX_PER_PASS = 5
BACKOFF_MINUTES = (2, 5, 15, 60, 240, 720)
ACTION = "provision_queue"


def _backoff_minutes(attempt: int) -> int:
    idx = max(0, min(len(BACKOFF_MINUTES) - 1, int(attempt) - 1))
    return BACKOFF_MINUTES[idx]


def enqueue(order_id: int, error: str = "") -> None:
    """Record (or advance) one failed provisioning attempt for an order."""
    oid = int(order_id)
    n = now()
    with db() as c:
        row = c.execute(
            "SELECT attempts FROM provision_queue WHERE order_id=?", (oid,)
        ).fetchone()
        attempts = (int(row["attempts"] or 0) if row else 0) + 1
        next_at = db_dt(iran_now() + timedelta(minutes=_backoff_minutes(attempts)))
        if row:
            c.execute(
                "UPDATE provision_queue SET attempts=?, next_attempt_at=?, last_error=?, updated_at=? "
                "WHERE order_id=?",
                (attempts, next_at, str(error or "")[:300], n, oid),
            )
        else:
            c.execute(
                "INSERT INTO provision_queue(order_id,attempts,next_attempt_at,last_error,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?)",
                (oid, attempts, next_at, str(error or "")[:300], n, n),
            )


def pending(now_dt=None) -> list[Any]:
    """Queue rows whose backoff has elapsed, oldest due first."""
    stamp = db_dt(now_dt or iran_now())
    with db() as c:
        return c.execute(
            "SELECT * FROM provision_queue WHERE next_attempt_at<=? "
            "ORDER BY next_attempt_at, order_id LIMIT ?",
            (stamp, MAX_PER_PASS),
        ).fetchall()


def drop(order_id: int) -> None:
    with db() as c:
        c.execute("DELETE FROM provision_queue WHERE order_id=?", (int(order_id),))


async def process_provision_queue(context) -> int:
    """Retry due orders; returns the number delivered this pass.

    ``context`` is a PTB Application/Bot wrapper accepted by
    ``fulfill_approved_order``. Success clears the row, another failure bumps the
    backoff, and the last attempt alerts the owner and drops the row (the order
    stays approved so an admin can still deliver it by hand).
    """
    from ..services import fulfill_approved_order
    from ..config import ADMIN_USER_ID, InlineKeyboardButton, InlineKeyboardMarkup, premium_html

    delivered_count = 0
    for row in pending():
        oid = int(row["order_id"])
        order = get_order(oid)
        if not order or str(order["status"]) != APPROVED:
            drop(oid)
            continue
        attempts = int(row["attempts"] or 0)
        ok = False
        try:
            ok = bool(await fulfill_approved_order(context, oid, actor="outbox"))
        except Exception as exc:
            log.warning("provision retry failed order=%s: %s", oid, exc)
        if ok:
            drop(oid)
            audit(None, "provision_retry_ok", f"order={oid};attempts={attempts}")
            delivered_count += 1
            continue
        if attempts >= MAX_ATTEMPTS:
            drop(oid)
            audit(None, "provision_gave_up", f"order={oid};attempts={attempts}")
            if ADMIN_USER_ID:
                try:
                    bot = getattr(context, "bot", context)
                    await bot.send_message(
                        ADMIN_USER_ID,
                        premium_html(
                            "⛔ <b>تحویل خودکار سفارش ناموفق ماند</b>\n\n"
                            f"🧾 سفارش #{oid} پس از <b>{attempts}</b> تلاش تحویل نشد.\n"
                            "سفارش پرداخت‌شده است؛ از صفحه‌ی سفارش دستی تحویل بده یا مشکل پنل را حل کن."
                        ),
                        parse_mode="HTML",
                        reply_markup=InlineKeyboardMarkup([
                            [InlineKeyboardButton("🧾 سفارش", callback_data=f"a:order:{oid}")],
                            [InlineKeyboardButton("🔐 تحویل دستی", callback_data=f"a:deliver:{oid}")],
                        ]),
                    )
                except Exception:
                    pass
            continue
        enqueue(oid, "retry_failed")
    return delivered_count
