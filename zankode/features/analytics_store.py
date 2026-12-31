# -*- coding: utf-8 -*-
"""Admin analytics queries: segments, counters, fraud candidates, revenue.

Extracted from :mod:`zankode.storage`, which re-exports every name here.
"""

from __future__ import annotations

from datetime import timedelta

from ..config import *  # noqa: F401,F403
from ..utils import *  # noqa: F401,F403
from ..storage import COMPLETED, db, now, setting, to_int, wallet_balance

def segment_user_ids(segment: str) -> list[int]:
    lost_days = max(1, to_int(setting("lost_customer_days", "60")) or 60)
    cutoff_lost = db_dt(iran_now() - timedelta(days=lost_days))
    soon = db_dt(iran_now() + timedelta(days=3))
    n = now()
    with db() as c:
        if segment == "all":
            rows = c.execute("SELECT user_id FROM users WHERE is_blocked=0").fetchall()
        elif segment == "buyers":
            rows = c.execute(
                "SELECT DISTINCT u.user_id FROM users u JOIN orders o ON o.user_id=u.user_id "
                "WHERE u.is_blocked=0 AND o.status=?", (COMPLETED,)
            ).fetchall()
        elif segment == "no_purchase":
            rows = c.execute(
                "SELECT u.user_id FROM users u WHERE u.is_blocked=0 AND NOT EXISTS("
                "SELECT 1 FROM orders o WHERE o.user_id=u.user_id AND o.status=?)", (COMPLETED,)
            ).fetchall()
        elif segment == "active":
            rows = c.execute(
                "SELECT DISTINCT u.user_id FROM users u JOIN orders o ON COALESCE(o.service_owner_user_id,o.user_id)=u.user_id "
                "WHERE u.is_blocked=0 AND o.status=? AND o.id=COALESCE(o.service_root_order_id,o.id) AND o.expires_at>?", (COMPLETED, n)
            ).fetchall()
        elif segment == "expiring3":
            rows = c.execute(
                "SELECT DISTINCT u.user_id FROM users u JOIN orders o ON COALESCE(o.service_owner_user_id,o.user_id)=u.user_id "
                "WHERE u.is_blocked=0 AND o.status=? AND o.id=COALESCE(o.service_root_order_id,o.id) "
                "AND o.expires_at>? AND o.expires_at<=?",
                (COMPLETED, n, soon)
            ).fetchall()
        elif segment == "vip":
            vip_min = max(1, to_int(setting("vip_min_purchases", "8")) or 8)
            rows = c.execute(
                "SELECT u.user_id FROM users u JOIN orders o ON o.user_id=u.user_id "
                "WHERE u.is_blocked=0 AND o.status=? GROUP BY u.user_id HAVING COUNT(o.id)>=?",
                (COMPLETED, vip_min)
            ).fetchall()
        elif segment == "loyal":
            rows = c.execute(
                "SELECT u.user_id FROM users u JOIN orders o ON o.user_id=u.user_id "
                "WHERE u.is_blocked=0 AND o.status=? GROUP BY u.user_id HAVING COUNT(o.id)>=3",
                (COMPLETED,)
            ).fetchall()
        elif segment == "lost":
            rows = c.execute(
                "SELECT u.user_id FROM users u JOIN orders o ON o.user_id=u.user_id "
                "WHERE u.is_blocked=0 AND o.status=? GROUP BY u.user_id HAVING MAX(o.completed_at)<=?",
                (COMPLETED, cutoff_lost)
            ).fetchall()
        elif segment == "suspicious":
            rows = c.execute(
                "SELECT user_id FROM users WHERE is_blocked=0 AND test_review_required=1"
            ).fetchall()
        elif segment.startswith("plan_"):
            pid = to_int(segment[5:])
            rows = c.execute(
                "SELECT DISTINCT u.user_id FROM users u JOIN orders o ON o.user_id=u.user_id "
                "WHERE u.is_blocked=0 AND o.status=? AND o.plan_id=?", (COMPLETED, pid)
            ).fetchall() if pid else []
        else:
            rows = []
    return [int(r["user_id"]) for r in rows]

def segment_rows(kind: str, page: int, per_page: int = 10):
    ids = segment_user_ids(kind)
    start = max(0, page) * per_page
    chosen = ids[start:start + per_page + 1]
    if not chosen:
        return []
    placeholders = ",".join("?" for _ in chosen)
    with db() as c:
        rows = c.execute(
            f"SELECT user_id,full_name,username FROM users WHERE user_id IN ({placeholders})",
            chosen
        ).fetchall()
    order = {uid: i for i, uid in enumerate(chosen)}
    return sorted(rows, key=lambda r: order.get(int(r["user_id"]), 99999))

def notification_counts() -> dict[str, int]:
    soon = db_dt(iran_now() + timedelta(days=3))
    n = now()
    threshold_raw = to_int(setting("low_stock_threshold", "3"))
    threshold = max(0, threshold_raw if threshold_raw is not None else 3)
    with db() as c:
        return {
            "pending_receipts": int(c.execute("SELECT COUNT(*) FROM orders WHERE status=?", (AWAIT_ADMIN,)).fetchone()[0]),
            "wallet_topups": int(c.execute("SELECT COUNT(*) FROM wallet_topups WHERE status='awaiting_admin'").fetchone()[0]),
            "test_reviews": int(c.execute("SELECT COUNT(*) FROM test_reviews WHERE status='pending'").fetchone()[0]),
            "tickets": int(c.execute("SELECT COUNT(*) FROM tickets WHERE status='open'").fetchone()[0]),
            "flagged": int(c.execute("SELECT COUNT(*) FROM users WHERE test_review_required=1").fetchone()[0]),
            "expiring": int(c.execute(
                "SELECT COUNT(*) FROM orders WHERE status=? AND id=COALESCE(service_root_order_id,id) "
                "AND expires_at>? AND expires_at<=?", (COMPLETED, n, soon)
            ).fetchone()[0]),
            "low_plans": int(c.execute(
                "SELECT COUNT(*) FROM plans p WHERE p.is_active=1 "
                "AND COALESCE(p.provision_mode,'inventory')='inventory' "
                "AND (p.product_id IS NULL OR COALESCE((SELECT pr.is_active FROM products pr WHERE pr.id=p.product_id),1)=1) "
                "AND (SELECT COUNT(*) FROM inventory i WHERE i.plan_id=p.id AND i.status='available')<=?",
                (threshold,)
            ).fetchone()[0]),
            "test_stock": int(c.execute("SELECT COUNT(*) FROM test_inventory WHERE status='available'").fetchone()[0]),
        }

def fraud_candidates(page: int, per_page: int = 10):
    off = max(0, page) * per_page
    cutoff = db_dt(iran_now() - timedelta(days=7))
    with db() as c:
        return c.execute(
            "SELECT u.user_id,u.full_name,u.username,u.test_review_required,"
            "(SELECT COUNT(*) FROM orders o WHERE o.user_id=u.user_id AND o.status=? AND o.updated_at>=?) cancelled7,"
            "(SELECT COUNT(*) FROM referrals r WHERE r.referrer_user_id=u.user_id) refs,"
            "EXISTS(SELECT 1 FROM test_reviews tr WHERE tr.user_id=u.user_id AND tr.status='pending') pending_test "
            "FROM users u WHERE u.test_review_required=1 "
            "OR EXISTS(SELECT 1 FROM test_reviews tr WHERE tr.user_id=u.user_id AND tr.status='pending') "
            "OR (SELECT COUNT(*) FROM orders o WHERE o.user_id=u.user_id AND o.status=? AND o.updated_at>=?)>=3 "
            "OR (SELECT COUNT(*) FROM referrals r WHERE r.referrer_user_id=u.user_id)>=15 "
            "ORDER BY pending_test DESC,u.test_review_required DESC,cancelled7 DESC,refs DESC "
            "LIMIT ? OFFSET ?",
            (CANCELLED, cutoff, CANCELLED, cutoff, per_page + 1, off)
        ).fetchall()

def dashboard_metrics() -> dict[str, Any]:
    n = iran_now()
    d7 = db_dt(n - timedelta(days=7))
    d30 = db_dt(n - timedelta(days=30))
    now_s = db_dt(n)
    with db() as c:
        users = int(c.execute("SELECT COUNT(*) FROM users").fetchone()[0])
        orders = int(c.execute("SELECT COUNT(*) FROM orders").fetchone()[0])
        completed = int(c.execute("SELECT COUNT(*) FROM orders WHERE status=?", (COMPLETED,)).fetchone()[0])
        revenue = int(c.execute("SELECT COALESCE(SUM(final_amount),0) FROM orders WHERE status=?", (COMPLETED,)).fetchone()[0])
        rev7 = int(c.execute("SELECT COALESCE(SUM(final_amount),0) FROM orders WHERE status=? AND completed_at>=?", (COMPLETED, d7)).fetchone()[0])
        rev30 = int(c.execute("SELECT COALESCE(SUM(final_amount),0) FROM orders WHERE status=? AND completed_at>=?", (COMPLETED, d30)).fetchone()[0])
        repeat = int(c.execute(
            "SELECT COUNT(*) FROM (SELECT user_id FROM orders WHERE status=? GROUP BY user_id HAVING COUNT(*)>=2) repeat_buyers", (COMPLETED,)
        ).fetchone()[0])
        buyers = int(c.execute("SELECT COUNT(DISTINCT user_id) FROM orders WHERE status=?", (COMPLETED,)).fetchone()[0])
        active = int(c.execute(
            "SELECT COUNT(*) FROM orders WHERE status=? AND id=COALESCE(service_root_order_id,id) AND expires_at>?",
            (COMPLETED, now_s),
        ).fetchone()[0])
        renewals = int(c.execute("SELECT COUNT(*) FROM orders WHERE status=? AND renew_parent_order_id IS NOT NULL", (COMPLETED,)).fetchone()[0])
        wallet_total = int(c.execute("SELECT COALESCE(SUM(wallet_balance),0) FROM users").fetchone()[0])
        top = c.execute(
            "SELECT plan_title,COUNT(*) n FROM orders WHERE status=? GROUP BY plan_title ORDER BY n DESC LIMIT 1", (COMPLETED,)
        ).fetchone()
    conversion = (completed / orders * 100.0) if orders else 0.0
    return {
        "users": users, "orders": orders, "completed": completed, "revenue": revenue,
        "rev7": rev7, "rev30": rev30, "repeat": repeat, "buyers": buyers,
        "active": active, "renewals": renewals, "wallet_total": wallet_total,
        "conversion": conversion, "top": f"{top['plan_title']} ({top['n']})" if top else "—",
    }

def daily_revenue(days: int = 30) -> list[int]:
    """Revenue per day for the trailing ``days`` days (oldest -> newest).

    A missing day is 0, so the sparkline keeps a steady x-axis instead of
    collapsing quiet days.
    """
    days = max(1, min(int(days or 30), 366))
    n = iran_now()
    start = n.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    start_s = db_dt(start)
    buckets = {}
    with db() as c:
        for row in c.execute(
            "SELECT substr(completed_at,1,10) d, COALESCE(SUM(final_amount),0) s "
            "FROM orders WHERE status=? AND completed_at>=? GROUP BY d",
            (COMPLETED, start_s),
        ):
            buckets[str(row["d"])] = int(row["s"] or 0)
    out = []
    for i in range(days):
        key = (start + timedelta(days=i)).strftime("%Y-%m-%d")
        out.append(buckets.get(key, 0))
    return out
