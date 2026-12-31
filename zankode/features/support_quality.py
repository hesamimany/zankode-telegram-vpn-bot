# -*- coding: utf-8 -*-
"""Support quality analytics, ticket tags and the canned-answer manager."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from ..config import *  # noqa: F401,F403
from ..settings_schema import SettingSpec
from ..storage import (
    db, now, setting, set_setting, ticket_quick_replies, ticket_stats,
)
from ..utils import parse_db_dt, gregorian_to_jalali

DEFAULT_TAGS = ("پرداخت", "اتصال", "سفارش", "فنی", "شکایت", "VIP", "پیگیری")


def ticket_tags(t) -> list[str]:
    try:
        raw = str(t["tags"] or "")
    except (KeyError, IndexError, TypeError):
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def set_ticket_tags(tid: int, tags: list[str]) -> str:
    clean: list[str] = []
    for tag in tags:
        t = str(tag or "").strip().replace(",", "")[:24]
        if t and t not in clean:
            clean.append(t)
    value = ",".join(clean[:8])
    with db() as c:
        c.execute(
            "UPDATE tickets SET tags=?,updated_at=? WHERE id=?",
            (value, now(), int(tid)),
        )
    return value


def toggle_ticket_tag(tid: int, tag: str, *, t=None) -> str:
    if t is None:
        with db() as c:
            t = c.execute("SELECT * FROM tickets WHERE id=?", (int(tid),)).fetchone()
    current = ticket_tags(t) if t is not None else []
    tag = str(tag or "").strip()[:24]
    if tag in current:
        current = [x for x in current if x != tag]
    elif tag:
        current.append(tag)
    return set_ticket_tags(tid, current)


def available_tags() -> list[str]:
    raw = setting("ticket_tags", "").strip()
    if raw:
        out = [x.strip() for x in raw.replace("|", ",").split(",") if x.strip()]
        if out:
            return out[:20]
    return list(DEFAULT_TAGS)


# Keyword → tag rules used to pre-tag a brand-new ticket from the customer's
# first message. Deliberately small and Persian-first: an agent can always add
# or remove a tag, and a wrong guess must not be sticky (auto_tag skips tickets
# that already carry a tag).
INTENT_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("پرداخت", ("فیش", "پرداخت", "واریز", "کارت", "کمبود", "کیف پول", "تخفیف")),
    ("اتصال", ("وصل", "قطع", "کانکت", "اتصال", "سرعت", "پینگ", "کار نمی", "کانفیگ")),
    ("سفارش", ("سفارش", "تمدید", "خرید", "پلن", "حجم", "نام سرویس")),
    ("فنی", ("خطا", "ارور", "error", "نصب", "برنامه", "اپ")),
)


def detect_intent_tag(text: str) -> str:
    """Best matching tag for a ticket message ("" when nothing matches)."""
    low = str(text or "").lower()
    if not low.strip():
        return ""
    best_tag, best_score = "", 0
    for tag, keywords in INTENT_RULES:
        score = sum(1 for word in keywords if word in low)
        if score > best_score:
            best_tag, best_score = tag, score
    return best_tag


def auto_tag_ticket(tid: int, text: str, *, t=None) -> str:
    """Tag a new ticket from its first message; never overwrites agent tags.

    Returns the tag that was applied, or "" when the ticket already had tags or
    no intent matched.
    """
    tag = detect_intent_tag(text)
    if not tag:
        return ""
    if t is None:
        with db() as c:
            t = c.execute("SELECT * FROM tickets WHERE id=?", (int(tid),)).fetchone()
    if t is None or ticket_tags(t):
        return ""
    set_ticket_tags(int(tid), [tag])
    return tag


def _month_key(raw: str) -> str:
    dt = parse_db_dt(raw)
    if not dt:
        return "—"
    jy, jm, _ = gregorian_to_jalali(dt.year, dt.month, dt.day)
    return f"{jy:04d}-{jm:02d}"


def support_quality_snapshot() -> dict[str, Any]:
    stats = ticket_stats()
    with db() as c:
        tickets = c.execute(
            "SELECT id,created_at,first_response_at,closed_at,closed_by,assigned_to,"
            "priority,rating,tags FROM tickets ORDER BY id DESC LIMIT 400"
        ).fetchall()
        msgs = c.execute(
            "SELECT ticket_id,sender_id,direction,created_at FROM ticket_messages "
            "WHERE direction IN ('in','out') ORDER BY id DESC LIMIT 3000"
        ).fetchall()
        open_by_priority_rows = c.execute(
            "SELECT priority,COUNT(*) n FROM tickets WHERE status='open' GROUP BY priority"
        ).fetchall()
        rating_rows = c.execute(
            "SELECT rating,COUNT(*) n FROM tickets WHERE rating IS NOT NULL GROUP BY rating"
        ).fetchall()

    # Per-agent: replies, assigned, closed, and average first-response time for
    # tickets whose first outbound message this agent authored.
    replies = Counter()
    first_out: dict[int, tuple[int, str]] = {}
    for m in msgs:
        sender = int(m["sender_id"] or 0)
        if not sender:
            continue
        replies[sender] += 1
        tid = int(m["ticket_id"])
        if tid not in first_out:
            first_out[tid] = (sender, str(m["created_at"] or ""))
    closed_by = Counter()
    assigned = Counter()
    for t in tickets:
        if int(t["closed_by"] or 0):
            closed_by[int(t["closed_by"])] += 1
        if int(t["assigned_to"] or 0):
            assigned[int(t["assigned_to"])] += 1

    frt_by_agent: dict[int, list[float]] = defaultdict(list)
    for t in tickets:
        tid = int(t["id"])
        if tid not in first_out:
            continue
        sender, _ = first_out[tid]
        opened = parse_db_dt(t["created_at"])
        answered = parse_db_dt(t["first_response_at"])
        if opened and answered:
            frt_by_agent[sender].append(
                max(0.0, (answered - opened).total_seconds()) / 60.0
            )

    # Ticket tags usage across all tickets (not only the recent window).
    with db() as c:
        all_tag_rows = c.execute(
            "SELECT tags FROM tickets WHERE tags IS NOT NULL AND tags<>''"
        ).fetchall()
    tag_counts: Counter = Counter()
    for row in all_tag_rows:
        for tag in ticket_tags(row):
            tag_counts[tag] += 1

    # CSAT trend per month (last 6 months with ratings).
    csat: dict[str, list[int]] = defaultdict(list)
    for row in _rating_rows():
        rating = int(row["rating"] or 0)
        if rating:
            csat[_month_key(str(row["created_at"] or ""))].append(rating)
    trend = [
        {"month": m, "count": len(v), "avg": round(sum(v) / len(v), 1)}
        for m, v in sorted(csat.items())[-6:]
    ]

    agents: dict[int, dict[str, Any]] = {}
    for uid in set(replies) | set(closed_by) | set(assigned) | set(frt_by_agent):
        frts = frt_by_agent.get(uid, [])
        agents[uid] = {
            "uid": uid,
            "replies": replies.get(uid, 0),
            "assigned": assigned.get(uid, 0),
            "closed": closed_by.get(uid, 0),
            "avg_first_minutes": round(sum(frts) / len(frts), 1) if frts else 0.0,
        }
    agent_rows = sorted(
        agents.values(), key=lambda a: (a["replies"] + a["closed"]), reverse=True
    )[:10]

    priority_counts = {str(r["priority"] or "normal"): int(r["n"] or 0)
                       for r in open_by_priority_rows}
    rating_dist = {int(r["rating"]): int(r["n"] or 0) for r in rating_rows}

    return {
        **stats,
        "agents": agent_rows,
        "csat_trend": trend,
        "rating_dist": rating_dist,
        "tag_counts": tag_counts.most_common(12),
        "priority_open": priority_counts,
    }


def _rating_rows():
    """Rated tickets with their createdAt (kept separate for portability)."""
    with db() as c:
        return c.execute(
            "SELECT rating,created_at FROM tickets WHERE rating IS NOT NULL "
            "ORDER BY id DESC LIMIT 300"
        ).fetchall()


def save_quick_replies(replies: list[tuple[str, str]]) -> None:
    clean: list[str] = []
    for label, body in replies:
        label = " ".join(str(label or "").split())[:24]
        body = " ".join(str(body or "").split())[:600]
        if label and body:
            clean.append(f"{label}::{body}")
    set_setting("ticket_quick_replies", "||".join(clean))


def add_quick_reply(label: str, body: str) -> tuple[bool, str]:
    label = " ".join(str(label or "").split())[:24]
    body = " ".join(str(body or "").split())[:600]
    if not label or not body:
        return False, "عنوان و متن پاسخ را کامل بفرست."
    current = list(ticket_quick_replies())
    current.append((label, body))
    if len(current) > 20:
        return False, "حداکثر ۲۰ پاسخ آماده مجاز است."
    save_quick_replies(current)
    return True, f"پاسخ آماده «{label}» اضافه شد."


def delete_quick_reply(index: int) -> tuple[bool, str]:
    current = list(ticket_quick_replies())
    if index < 0 or index >= len(current):
        return False, "پاسخ پیدا نشد."
    removed = current.pop(index)
    save_quick_replies(current)
    return True, f"پاسخ «{removed[0]}» حذف شد."
