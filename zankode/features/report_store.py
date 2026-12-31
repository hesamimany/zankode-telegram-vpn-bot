# -*- coding: utf-8 -*-
"""Sales reports (today / rolling / Jalali month) extracted from storage.

Re-exported by :mod:`zankode.storage` so ``storage.today_report_text()`` keeps
working.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from ..config import *  # noqa: F401,F403
from ..utils import *  # noqa: F401,F403
from ..storage import COMPLETED, db

def sales_report(start_dt: datetime, end_dt: datetime, title: str) -> str:
    start_s, end_s = db_dt(start_dt), db_dt(end_dt)
    with db() as c:
        completed_n = c.execute(
            "SELECT COUNT(*) FROM orders WHERE status=? AND completed_at>=? AND completed_at<?",
            (COMPLETED, start_s, end_s)
        ).fetchone()[0]
        revenue = c.execute(
            "SELECT COALESCE(SUM(final_amount),0) FROM orders WHERE status=? AND completed_at>=? AND completed_at<?",
            (COMPLETED, start_s, end_s)
        ).fetchone()[0]
        buyers = c.execute(
            "SELECT COUNT(DISTINCT user_id) FROM orders WHERE status=? AND completed_at>=? AND completed_at<?",
            (COMPLETED, start_s, end_s)
        ).fetchone()[0]
        renewals = c.execute(
            "SELECT COUNT(*) FROM orders WHERE status=? AND renew_parent_order_id IS NOT NULL AND completed_at>=? AND completed_at<?",
            (COMPLETED, start_s, end_s)
        ).fetchone()[0]
        top = c.execute(
            "SELECT plan_title,COUNT(*) n FROM orders WHERE status=? AND completed_at>=? AND completed_at<? "
            "GROUP BY plan_title ORDER BY n DESC LIMIT 1",
            (COMPLETED, start_s, end_s)
        ).fetchone()
    top_text = f"{top['plan_title']} ({top['n']} فروش)" if top else "—"
    return (
        f"📈 <b>{esc(title)}</b>\n\n"
        f"🧾 سفارش تکمیل‌شده: <b>{completed_n}</b>\n"
        f"👥 خریدار یکتا: <b>{buyers}</b>\n"
        f"🔄 تمدید موفق: <b>{renewals}</b>\n"
        f"💰 فروش: <b>{money(revenue)}</b>\n"
        f"🏆 پرفروش‌ترین: <b>{esc(top_text)}</b>"
    )

def today_report_text() -> str:
    n = iran_now()
    start = n.replace(hour=0, minute=0, second=0, microsecond=0)
    return sales_report(start, start + timedelta(days=1), f"گزارش فروش امروز • {jalali_date(start)}")

def rolling_report_text(days: int) -> str:
    """Sales report over the trailing ``days`` days (incl. today)."""
    days = max(1, min(int(days or 7), 366))
    n = iran_now()
    end = n.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    start = end - timedelta(days=days)
    title = f"گزارش فروش {days} روز اخیر • {jalali_date(start)} تا {jalali_date(end - timedelta(days=1))}"
    return sales_report(start, end, title)

def month_report_text(current: bool = True) -> tuple[str, str]:
    n = iran_now()
    current_start, current_end, current_key = jalali_month_bounds(n)
    if current:
        return sales_report(
            current_start, current_end,
            f"گزارش ماه جاری • {jalali_date(current_start)} تا {jalali_date(current_end - timedelta(days=1))}"
        ), current_key
    previous_point = current_start - timedelta(days=1)
    prev_start, prev_end, prev_key = jalali_month_bounds(previous_point)
    return sales_report(
        prev_start, prev_end,
        f"گزارش ماه قبل • {jalali_date(prev_start)} تا {jalali_date(prev_end - timedelta(days=1))}"
    ), prev_key
