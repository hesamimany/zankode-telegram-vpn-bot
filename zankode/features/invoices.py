# -*- coding: utf-8 -*-
"""Per-user monthly invoice export (orders + wallet movements).

The order screen already shows a single-order invoice; this adds a CSV for one
Jalali month so a customer (or their accountant) can download a statement.
Rows are user-scoped only — no panel identifiers, no internal notes.

Month keys are ``<jalali-year>-<jalali-month>`` so the bot's Persian UI and the
file name agree; the query bounds are converted to the Gregorian range.
"""

from __future__ import annotations

import csv
import io
from typing import Any, Optional

from ..storage import COMPLETED, db
from ..utils import db_dt, gregorian_to_jalali, iran_now, jalali_to_gregorian

JALALI_MONTHS = (
    "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
    "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند",
)

STATUS_LABELS = {
    "await_receipt": "منتظر فیش",
    "await_admin": "در انتظار بررسی",
    "approved": "تأیید شده",
    "rejected": "رد شده",
    COMPLETED: "تکمیل شده",
    "cancelled": "لغو شده",
}

HEADER = ("نوع", "شناسه", "عنوان", "مبلغ (تومان)", "وضعیت", "تاریخ")


def _safe(value: Any) -> str:
    """CSV injection guard: a leading formula character gets a quote prefix."""
    text = str(value if value is not None else "")
    if text[:1] in ("=", "+", "-", "@"):
        return "'" + text
    return text


def month_key(now_dt=None) -> str:
    now = now_dt or iran_now()
    jy, jm, _ = gregorian_to_jalali(now.year, now.month, now.day)
    return f"{jy}-{jm:02d}"


def _shift_month(jy: int, jm: int, back: int) -> tuple[int, int]:
    total = jy * 12 + (jm - 1) - back
    return total // 12, total % 12 + 1


def month_options(count: int = 3, now_dt=None) -> list[tuple[str, str]]:
    """``[(key, label)]`` for the newest ``count`` Jalali months."""
    now = now_dt or iran_now()
    jy, jm, _ = gregorian_to_jalali(now.year, now.month, now.day)
    out: list[tuple[str, str]] = []
    for back in range(max(1, min(12, int(count)))):
        y, m = _shift_month(jy, jm, back)
        out.append((f"{y}-{m:02d}", f"{JALALI_MONTHS[m - 1]} {y}"))
    return out


def month_bounds(key: str) -> tuple[str, str]:
    """Gregorian text bounds ``[start, end)`` for a ``YYYY-MM`` Jalali key."""
    parts = str(key or "").split("-")
    if len(parts) != 2:
        raise ValueError("bad month key")
    jy, jm = int(parts[0]), int(parts[1])
    if not (1 <= jm <= 12):
        raise ValueError("bad month key")
    ny, nm = _shift_month(jy, jm, -1)
    gy, gm, gd = jalali_to_gregorian(jy, jm, 1)
    ey, em, ed = jalali_to_gregorian(ny, nm, 1)
    from datetime import datetime
    start = db_dt(datetime(gy, gm, gd, 0, 0, 0))
    end = db_dt(datetime(ey, em, ed, 0, 0, 0))
    return start, end


def _label_for_key(key: str) -> str:
    try:
        jy, jm = key.split("-")
        return f"{JALALI_MONTHS[int(jm) - 1]} {int(jy)}"
    except Exception:
        return str(key)


def build_invoice_csv(uid: int, key: str = "", now_dt=None) -> tuple[bytes, str]:
    """CSV bytes + suggested filename for one user's Jalali month."""
    month = str(key or "").strip() or month_key(now_dt)
    start, end = month_bounds(month)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(HEADER)
    with db() as c:
        orders = c.execute(
            "SELECT id,plan_title,final_amount,status,created_at FROM orders "
            "WHERE user_id=? AND created_at>=? AND created_at<? ORDER BY id",
            (int(uid), start, end),
        ).fetchall()
        wallet = c.execute(
            "SELECT id,amount,tx_type,note,created_at FROM wallet_transactions "
            "WHERE user_id=? AND created_at>=? AND created_at<? ORDER BY id",
            (int(uid), start, end),
        ).fetchall()
    for o in orders:
        writer.writerow([
            _safe("سفارش"),
            _safe(o["id"]),
            _safe(o["plan_title"]),
            _safe(int(o["final_amount"] or 0)),
            _safe(STATUS_LABELS.get(str(o["status"]), o["status"])),
            _safe(o["created_at"]),
        ])
    for w in wallet:
        writer.writerow([
            _safe("کیف پول"),
            _safe(w["id"]),
            _safe(w["note"] or w["tx_type"]),
            _safe(int(w["amount"] or 0)),
            _safe(w["tx_type"]),
            _safe(w["created_at"]),
        ])
    filename = f"zankode-invoice-{month}.csv"
    return buf.getvalue().encode("utf-8-sig"), filename


def invoice_caption(key: str, rows_hint: Optional[str] = None) -> str:
    label = _label_for_key(key)
    extra = f"\n{rows_hint}" if rows_hint else ""
    return f"🧾 <b>صورتحساب {label}</b>{extra}"
