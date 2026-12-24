# -*- coding: utf-8 -*-
"""Customer analytics: LTV, ARPU, funnel, cohorts, renewals and churn."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from ..config import *  # noqa: F401,F403
from ..settings_schema import setting_int
from ..storage import COMPLETED, db
from ..utils import db_dt, esc, gregorian_to_jalali, iran_now, money, parse_db_dt


def _month_key(dt) -> str:
    if not dt:
        return "—"
    jy, jm, _ = gregorian_to_jalali(dt.year, dt.month, dt.day)
    return f"{jy:04d}-{jm:02d}"


def analytics_snapshot(days: int = 30) -> dict[str, Any]:
    days = max(1, min(int(days or 30), 366))
    n = iran_now()
    start = n - timedelta(days=days)
    start_s = db_dt(start)
    churn_days = max(1, setting_int("lost_customer_days", 60))
    churn_cut = db_dt(n - timedelta(days=churn_days))

    with db() as c:
        total_users = int(c.execute("SELECT COUNT(*) FROM users").fetchone()[0] or 0)
        new_users = int(c.execute(
            "SELECT COUNT(*) FROM users WHERE created_at>=?", (start_s,)
        ).fetchone()[0] or 0)
        paid = c.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(final_amount),0) rev, "
            "COUNT(DISTINCT user_id) buyers FROM orders WHERE status=?",
            (COMPLETED,),
        ).fetchone()
        period = c.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(final_amount),0) rev, "
            "COUNT(DISTINCT user_id) buyers FROM orders WHERE status=? AND completed_at>=?",
            (COMPLETED, start_s),
        ).fetchone()
        all_orders = int(c.execute("SELECT COUNT(*) FROM orders").fetchone()[0] or 0)
        buyers_all = int(paid["buyers"] or 0)
        revenue_all = int(paid["rev"] or 0)
        orders_rows = c.execute(
            "SELECT user_id, final_amount, completed_at FROM orders "
            "WHERE status=? AND completed_at IS NOT NULL ORDER BY completed_at",
            (COMPLETED,),
        ).fetchall()
        # Funnel over users created in the period (or all users when window small).
        users_with_orders = int(c.execute(
            "SELECT COUNT(DISTINCT user_id) FROM orders WHERE status=? AND user_id IN "
            "(SELECT user_id FROM users WHERE created_at>=?)",
            (COMPLETED, start_s),
        ).fetchone()[0] or 0)
        cancelled = int(c.execute(
            "SELECT COUNT(*) FROM orders WHERE status=? AND updated_at>=?",
            (CANCELLED, start_s),
        ).fetchone()[0] or 0)
        rejected_reason_rows = c.execute(
            "SELECT rejection_reason, COUNT(*) n FROM orders "
            "WHERE status IN (?,?) AND updated_at>=? AND rejection_reason IS NOT NULL "
            "AND rejection_reason<>'' GROUP BY rejection_reason ORDER BY n DESC LIMIT 5",
            (REJECTED, CANCELLED, start_s),
        ).fetchall()
        roots = int(c.execute(
            "SELECT COUNT(*) FROM orders WHERE status=? AND renew_parent_order_id IS NULL "
            "AND id=COALESCE(service_root_order_id,id)",
            (COMPLETED,),
        ).fetchone()[0] or 0)
        renewed_roots = int(c.execute(
            "SELECT COUNT(DISTINCT COALESCE(service_root_order_id,id)) FROM orders "
            "WHERE status=? AND renew_parent_order_id IS NOT NULL",
            (COMPLETED,),
        ).fetchone()[0] or 0)
        active_subs = int(c.execute(
            "SELECT COUNT(*) FROM orders WHERE status=? AND id=COALESCE(service_root_order_id,id) "
            "AND expires_at IS NOT NULL AND expires_at>?",
            (COMPLETED, db_dt(n)),
        ).fetchone()[0] or 0)
        expired_not_renewed = int(c.execute(
            "SELECT COUNT(*) FROM orders WHERE status=? AND id=COALESCE(service_root_order_id,id) "
            "AND expires_at IS NOT NULL AND expires_at<=? AND COALESCE(auto_renew,0)=0",
            (COMPLETED, db_dt(n)),
        ).fetchone()[0] or 0)
        repeat_buyers = int(c.execute(
            "SELECT COUNT(*) FROM (SELECT user_id FROM orders WHERE status=? "
            "GROUP BY user_id HAVING COUNT(*)>=2) repeat_buyers", (COMPLETED,)
        ).fetchone()[0] or 0)
        churned = int(c.execute(
            "SELECT COUNT(*) FROM (SELECT user_id FROM orders WHERE status=? "
            "GROUP BY user_id HAVING MAX(completed_at)<?) churned",
            (COMPLETED, churn_cut),
        ).fetchone()[0] or 0)

    # Cohort retention: group buyers by first purchase month, then see if they
    # bought again in any later month (simple, portable, no window functions).
    first_month: dict[int, str] = {}
    months_by_user: dict[int, set[str]] = defaultdict(set)
    for row in orders_rows:
        uid = int(row["user_id"])
        mk = _month_key(parse_db_dt(row["completed_at"]))
        months_by_user[uid].add(mk)
        if uid not in first_month or mk < first_month[uid]:
            first_month[uid] = mk
    cohorts: dict[str, list[int]] = defaultdict(lambda: [0, 0])  # month -> [users, retained]
    for uid, first in first_month.items():
        cohorts[first][0] += 1
        if any(m > first for m in months_by_user[uid]):
            cohorts[first][1] += 1
    cohort_rows = [
        {"month": m, "users": v[0], "retained": v[1],
         "rate": round(v[1] / v[0] * 100, 1) if v[0] else 0.0}
        for m, v in sorted(cohorts.items())[-6:]
    ]

    completed_n = int(paid["n"] or 0)
    avg_order = int(revenue_all / completed_n) if completed_n else 0
    ltv = int(revenue_all / buyers_all) if buyers_all else 0
    period_rev = int(period["rev"] or 0)
    period_buyers = int(period["buyers"] or 0)
    arpu_period = int(period_rev / period_buyers) if period_buyers else 0
    funnel_viewed = total_users
    funnel_paid = buyers_all
    with db() as fc:
        funnel_ordered = int(fc.execute(
            "SELECT COUNT(DISTINCT user_id) FROM orders"
        ).fetchone()[0] or 0)
        funnel_completed = int(fc.execute(
            "SELECT COUNT(DISTINCT user_id) FROM orders WHERE status=?", (COMPLETED,)
        ).fetchone()[0] or 0)

    reason_rows = []
    for r in rejected_reason_rows:
        reason_rows.append({"reason": str(r["rejection_reason"])[:80], "count": int(r["n"] or 0)})

    return {
        "days": days,
        "users": total_users,
        "new_users": new_users,
        "orders": all_orders,
        "completed": completed_n,
        "period_orders": int(period["n"] or 0),
        "period_revenue": period_rev,
        "period_buyers": period_buyers,
        "revenue": revenue_all,
        "buyers": buyers_all,
        "avg_order": avg_order,
        "ltv": ltv,
        "arpu": arpu_period,
        "repeat_buyers": repeat_buyers,
        "funnel": {
            "users": funnel_viewed,
            "ordered": funnel_ordered,
            "paid": funnel_paid,
            "completed": funnel_completed,
        },
        "renewal_rate": round(renewed_roots / roots * 100, 1) if roots else 0.0,
        "renewed_roots": renewed_roots,
        "roots": roots,
        "active_services": active_subs,
        "expired_unrenewed": expired_not_renewed,
        "churned": churned,
        "churn_rate": round(churned / buyers_all * 100, 1) if buyers_all else 0.0,
        "churn_days": churn_days,
        "cohorts": cohort_rows,
        "rejected": cancelled,
        "reject_reasons": reason_rows,
        "funnel_period_users": users_with_orders,
    }


def analytics_text(days: int = 30) -> str:
    s = analytics_snapshot(days)
    def pct(part, whole):
        return f"{(part / whole * 100):.1f}%" if whole else "—"
    lines = [
        f"📊 <b>تحلیل مشتریان</b> • {s['days']} روز",
        "",
        "👥 <b>مشتری و درآمد</b>",
        f"• کاربران: <b>{s['users']}</b> (جدید: <b>{s['new_users']}</b>)",
        f"• خریداران یکتا: <b>{s['buyers']}</b> • خریداران دوره: <b>{s['period_buyers']}</b>",
        f"• درآمد کل: <b>{money(s['revenue'])}</b> • دوره: <b>{money(s['period_revenue'])}</b>",
        f"• میانگین سبد: <b>{money(s['avg_order'])}</b>",
        f"• ارزش عمر مشتری (LTV): <b>{money(s['ltv'])}</b>",
        f"• ARPU دوره: <b>{money(s['arpu'])}</b>",
        "",
        "🔻 <b>قیف تبدیل</b>",
        f"• کاربر → سفارش: {pct(s['funnel']['ordered'], s['funnel']['users'])}"
        f" ({s['funnel']['ordered']}/{s['funnel']['users']})",
        f"• سفارش → خرید موفق: {pct(s['funnel']['completed'], s['funnel']['ordered'])}"
        f" ({s['funnel']['completed']}/{s['funnel']['ordered']})",
        "",
        "🔄 <b>تمدید و نگهداشت</b>",
        f"• نرخ تمدید: <b>{s['renewal_rate']}%</b>"
        f" ({s['renewed_roots']}/{s['roots']} سرویس)",
        f"• سرویس‌های فعال: <b>{s['active_services']}</b>",
        f"• منقضی بدون تمدید خودکار: <b>{s['expired_unrenewed']}</b>",
        f"• ریزش ({s['churn_days']} روز): <b>{s['churn_rate']}%</b> ({s['churned']} نفر)",
    ]
    if s["cohorts"]:
        lines.append("")
        lines.append("🧩 <b>نگهداشت کوهورت</b> (خرید مجدد در ماه‌های بعد)")
        for c in s["cohorts"]:
            lines.append(
                f"• {c['month']}: <b>{c['rate']}%</b> ({c['retained']}/{c['users']})"
            )
    if s["reject_reasons"]:
        lines.append("")
        lines.append("❌ <b>دلایل رد/لغو دوره</b>")
        for r in s["reject_reasons"]:
            lines.append(f"• {esc(r['reason'])} — <b>{r['count']}</b>")
    return "\n".join(lines)
