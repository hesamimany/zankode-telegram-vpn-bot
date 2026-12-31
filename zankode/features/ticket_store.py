# -*- coding: utf-8 -*-
"""Ticket conversation persistence extracted from the storage monolith."""

from __future__ import annotations

from ..config import *
from ..utils import *
from ..storage import (
    db, now, setting, set_setting, to_int, _insert_returning_id,
)

# ======================== Support tickets ========================
# A ticket is a persisted two-way conversation, not one forwarded message:
# both sides read the same transcript back, unread counters drive the badges,
# and first_response_at/rating feed the operational stats.

def open_ticket_for_user(uid: int):
    """The user's current open ticket, if any."""
    with db() as c:
        return c.execute(
            "SELECT * FROM tickets WHERE user_id=? AND status='open' ORDER BY id DESC LIMIT 1",
            (uid,),
        ).fetchone()

def create_ticket(uid: int, category: str = "other", subject: str = "") -> int:
    """Open a ticket, or return the one this user already has open."""
    cat = category if category in TICKET_CATEGORIES else "other"
    with db() as c:
        r = c.execute(
            "SELECT id,category FROM tickets WHERE user_id=? AND status='open' ORDER BY id DESC LIMIT 1",
            (uid,),
        ).fetchone()
        if r:
            # A first-contact ticket has no category yet; adopt the one the user
            # just picked instead of silently keeping "other".
            if cat != "other" and str(r["category"] or "other") == "other":
                c.execute("UPDATE tickets SET category=? WHERE id=?", (cat, int(r["id"])))
            return int(r["id"])
        n = now()
        return _insert_returning_id(
            c,
            "INSERT INTO tickets(user_id,status,category,subject,priority,created_at,updated_at) "
            "VALUES(?,'open',?,?,'normal',?,?)",
            (uid, cat, str(subject or "")[:200], n, n),
        )

def get_ticket(tid: int):
    with db() as c:
        return c.execute("""
            SELECT t.*,u.full_name,u.username FROM tickets t
            JOIN users u ON u.user_id=t.user_id WHERE t.id=?
        """, (tid,)).fetchone()

def add_ticket_message(
    tid: int,
    *,
    sender_id: Optional[int],
    direction: str = "in",
    kind: str = "text",
    body: str = "",
    file_id: str = "",
    tg_message_id: int = 0,
) -> tuple[int, bool]:
    """Append one message and update the ticket's counters and priority.

    Returns ``(message_id, priority_raised)``; the flag lets the caller mark an
    escalation in the admin notification it is about to send.
    """
    direction = direction if direction in ("in", "out", "note") else "in"
    body = str(body or "")
    n = now()
    raised = False
    with db() as c:
        t = c.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
        if not t:
            return 0, False
        mid = _insert_returning_id(
            c,
            "INSERT INTO ticket_messages"
            "(ticket_id,sender_id,direction,kind,body,file_id,tg_message_id,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (tid, sender_id, direction, kind, body, file_id, int(tg_message_id or 0), n),
        )
        if direction == "in":
            text = body.lower()
            raised = (
                str(t["priority"] or "normal") != "high"
                and any(word in text for word in TICKET_HIGH_PRIORITY_WORDS)
            )
            if raised:
                c.execute(
                    "UPDATE tickets SET updated_at=?,priority='high',"
                    "unread_admin=COALESCE(unread_admin,0)+1 WHERE id=?",
                    (n, tid),
                )
            else:
                c.execute(
                    "UPDATE tickets SET updated_at=?,"
                    "unread_admin=COALESCE(unread_admin,0)+1 WHERE id=?",
                    (n, tid),
                )
        elif direction == "out":
            c.execute(
                "UPDATE tickets SET updated_at=?,unread_user=COALESCE(unread_user,0)+1,"
                "first_response_at=COALESCE(first_response_at,?) WHERE id=?",
                (n, n, tid),
            )
        else:                                  # internal note: team only
            c.execute("UPDATE tickets SET updated_at=? WHERE id=?", (n, tid))
    return mid, raised

def ticket_messages(tid: int, limit: int = 8, *, include_notes: bool = False) -> list:
    """Newest `limit` messages as an oldest-first transcript."""
    sql = "SELECT * FROM ticket_messages WHERE ticket_id=?"
    if not include_notes:
        sql += " AND direction<>'note'"
    sql += " ORDER BY id DESC LIMIT ?"
    with db() as c:
        rows = c.execute(sql, (tid, int(limit))).fetchall()
    return list(reversed(rows))

def ticket_last_inbound(tid: int):
    with db() as c:
        return c.execute(
            "SELECT * FROM ticket_messages WHERE ticket_id=? AND direction='in' "
            "ORDER BY id DESC LIMIT 1",
            (tid,),
        ).fetchone()

def mark_ticket_seen(tid: int, side: str = "admin") -> None:
    """Clear one side's unread counter and stamp what it covered."""
    column = "unread_admin" if side == "admin" else "unread_user"
    direction = "in" if side == "admin" else "out"
    n = now()
    with db() as c:
        c.execute(f"UPDATE tickets SET {column}=0 WHERE id=?", (tid,))
        c.execute(
            "UPDATE ticket_messages SET seen_at=COALESCE(seen_at,?) "
            "WHERE ticket_id=? AND direction=? AND seen_at IS NULL",
            (n, tid, direction),
        )

def mark_ticket_acknowledged(tid: int) -> None:
    with db() as c:
        c.execute("UPDATE tickets SET ack_at=? WHERE id=? AND ack_at IS NULL", (now(), tid))

def ticket_unread_for_user(uid: int) -> int:
    with db() as c:
        return int(c.execute(
            "SELECT COALESCE(SUM(unread_user),0) FROM tickets WHERE user_id=? AND status='open'",
            (uid,),
        ).fetchone()[0] or 0)

def ticket_unread_admin_total() -> int:
    with db() as c:
        return int(c.execute(
            "SELECT COALESCE(SUM(unread_admin),0) FROM tickets WHERE status='open'"
        ).fetchone()[0] or 0)

def list_tickets(page: int, status: str = "open", category: Optional[str] = None,
                 per_page: int = PAGE_SIZE) -> list:
    """One page of tickets, unread first, then most recently active."""
    status = status if status in ("open", "closed") else "open"
    where = ["t.status=?"]
    params: list[Any] = [status]
    if category and category in TICKET_CATEGORIES:
        where.append("t.category=?")
        params.append(category)
    params += [per_page + 1, max(0, int(page)) * per_page]
    sql = (
        "SELECT t.*,u.full_name,u.username,"
        "(SELECT m.body FROM ticket_messages m WHERE m.ticket_id=t.id AND m.direction<>'note' "
        " ORDER BY m.id DESC LIMIT 1) AS last_body,"
        "(SELECT m.direction FROM ticket_messages m WHERE m.ticket_id=t.id AND m.direction<>'note' "
        " ORDER BY m.id DESC LIMIT 1) AS last_direction "
        "FROM tickets t JOIN users u ON u.user_id=t.user_id "
        "WHERE " + " AND ".join(where) +
        " ORDER BY CASE WHEN t.unread_admin>0 THEN 0 ELSE 1 END, t.updated_at DESC "
        "LIMIT ? OFFSET ?"
    )
    with db() as c:
        return c.execute(sql, tuple(params)).fetchall()

def search_tickets(term: str, per_page: int = PAGE_SIZE) -> list:
    """Find tickets by number, user id, name or username."""
    raw = str(term or "").strip()
    if not raw:
        return []
    base = (
        "SELECT t.*,u.full_name,u.username,"
        "(SELECT m.body FROM ticket_messages m WHERE m.ticket_id=t.id AND m.direction<>'note' "
        " ORDER BY m.id DESC LIMIT 1) AS last_body,"
        "(SELECT m.direction FROM ticket_messages m WHERE m.ticket_id=t.id AND m.direction<>'note' "
        " ORDER BY m.id DESC LIMIT 1) AS last_direction "
        "FROM tickets t JOIN users u ON u.user_id=t.user_id WHERE "
    )
    number = to_int(raw.lstrip("#"))
    with db() as c:
        if number is not None:
            return c.execute(
                base + "(t.id=? OR t.user_id=?) ORDER BY t.updated_at DESC LIMIT ?",
                (number, number, per_page + 1),
            ).fetchall()
        like = f"%{raw}%"
        return c.execute(
            base + "(u.full_name LIKE ? OR u.username LIKE ?) ORDER BY t.updated_at DESC LIMIT ?",
            (like, like, per_page + 1),
        ).fetchall()

def assign_ticket(tid: int, admin_id: int) -> bool:
    with db() as c:
        cur = c.execute(
            "UPDATE tickets SET assigned_to=?,updated_at=? WHERE id=? AND status='open'",
            (int(admin_id), now(), tid),
        )
        return cur.rowcount == 1


def claim_ticket(tid: int, admin_id: int) -> tuple[str, Optional[object]]:
    """First-claim-wins assignment for a ticket.

    Returns ``(status, ticket_row)`` where status is:

    * ``"ok"``    — this admin just claimed it (row was unassigned);
    * ``"mine"``  — already theirs, nothing changed;
    * ``"taken"`` — another admin holds it; the row is returned so the caller can
      say who and when;
    * ``"closed"`` / ``"missing"`` — not claimable.
    """
    with db() as c:
        cur = c.execute(
            "UPDATE tickets SET assigned_to=?,updated_at=? "
            "WHERE id=? AND status='open' AND (assigned_to IS NULL OR assigned_to=0)",
            (int(admin_id), now(), int(tid)),
        )
        if cur.rowcount == 1:
            return "ok", None
        row = c.execute("SELECT * FROM tickets WHERE id=?", (int(tid),)).fetchone()
    if row is None:
        return "missing", None
    if str(row["status"]) != "open":
        return "closed", row
    if int(row["assigned_to"] or 0) == int(admin_id):
        return "mine", row
    return "taken", row

def close_ticket(tid: int, actor: Optional[int], reason: str = "") -> bool:
    n = now()
    with db() as c:
        cur = c.execute(
            "UPDATE tickets SET status='closed',closed_at=?,closed_by=?,updated_at=?,"
            "unread_admin=0,subject=COALESCE(NULLIF(?, ''), subject) "
            "WHERE id=? AND status='open'",
            (n, int(actor or 0), n, str(reason or "")[:200], tid),
        )
        return cur.rowcount == 1

def reopen_ticket(tid: int) -> bool:
    """Reopen a closed ticket so the same conversation continues."""
    n = now()
    with db() as c:
        cur = c.execute(
            "UPDATE tickets SET status='open',closed_at=NULL,closed_by=NULL,updated_at=?,"
            "escalated_at=NULL,nudged_at=NULL WHERE id=? AND status='closed'",
            (n, tid),
        )
        return cur.rowcount == 1

def rate_ticket(tid: int, stars: int, comment: Optional[str] = None) -> bool:
    try:
        value = max(1, min(5, int(stars)))
    except (TypeError, ValueError):
        return False
    with db() as c:
        cur = c.execute(
            "UPDATE tickets SET rating=?,rating_comment=COALESCE(?,rating_comment) WHERE id=?",
            (value, (str(comment)[:500] if comment is not None else None), tid),
        )
        return cur.rowcount == 1

def ticket_quick_replies() -> list[tuple[str, str]]:
    """Admin canned replies: the setting, else the built-in defaults."""
    raw = setting("ticket_quick_replies", "").strip()
    if raw:
        out: list[tuple[str, str]] = []
        for chunk in raw.split("||"):
            if "::" not in chunk:
                continue
            label, body = chunk.split("::", 1)
            label, body = label.strip(), body.strip()
            if label and body:
                out.append((label[:24], body[:600]))
        if out:
            return out
    return list(DEFAULT_TICKET_QUICK_REPLIES)

def ticket_stats() -> dict[str, Any]:
    with db() as c:
        open_count = int(c.execute(
            "SELECT COUNT(*) FROM tickets WHERE status='open'").fetchone()[0])
        unread = int(c.execute(
            "SELECT COALESCE(SUM(unread_admin),0) FROM tickets WHERE status='open'"
        ).fetchone()[0] or 0)
        unanswered = int(c.execute(
            "SELECT COUNT(*) FROM tickets WHERE status='open' AND first_response_at IS NULL"
        ).fetchone()[0])
        closed_total = int(c.execute(
            "SELECT COUNT(*) FROM tickets WHERE status='closed'").fetchone()[0])
        rated = c.execute(
            "SELECT COUNT(*),COALESCE(AVG(rating),0) FROM tickets WHERE rating IS NOT NULL"
        ).fetchone()
        rows = c.execute(
            "SELECT created_at,first_response_at,closed_at FROM tickets "
            "WHERE first_response_at IS NOT NULL ORDER BY id DESC LIMIT 200"
        ).fetchall()

    firsts: list[float] = []
    resolves: list[float] = []
    for row in rows:
        opened = parse_db_dt(row["created_at"])
        answered = parse_db_dt(row["first_response_at"])
        if opened and answered:
            firsts.append(max(0.0, (answered - opened).total_seconds()))
        if row["closed_at"] and opened:
            closed = parse_db_dt(row["closed_at"])
            if closed:
                resolves.append(max(0.0, (closed - opened).total_seconds()))
    return {
        "open": open_count,
        "unread": unread,
        "unanswered": unanswered,
        "closed": closed_total,
        "avg_first_minutes": round(sum(firsts) / len(firsts) / 60, 1) if firsts else 0.0,
        "avg_resolve_hours": round(sum(resolves) / len(resolves) / 3600, 1) if resolves else 0.0,
        "rated": int(rated[0] or 0),
        "avg_rating": round(float(rated[1] or 0), 1),
    }

def tickets_to_escalate(minutes: int) -> list:
    """Open tickets nobody answered within the SLA window."""
    cutoff = db_dt(iran_now() - timedelta(minutes=max(1, int(minutes))))
    with db() as c:
        return c.execute(
            "SELECT t.*,u.full_name FROM tickets t JOIN users u ON u.user_id=t.user_id "
            "WHERE t.status='open' AND t.first_response_at IS NULL AND t.escalated_at IS NULL "
            "AND t.created_at<=? ORDER BY t.created_at LIMIT 20",
            (cutoff,),
        ).fetchall()

def mark_ticket_escalated(tid: int) -> None:
    with db() as c:
        c.execute("UPDATE tickets SET escalated_at=? WHERE id=?", (now(), tid))

def tickets_to_nudge(days: int) -> list:
    """Open tickets where the ball is in the user's court and went quiet."""
    cutoff = db_dt(iran_now() - timedelta(days=max(1, int(days))))
    with db() as c:
        return c.execute(
            "SELECT t.*,u.full_name FROM tickets t JOIN users u ON u.user_id=t.user_id "
            "WHERE t.status='open' AND t.nudged_at IS NULL AND t.updated_at<=? "
            "AND (SELECT m.direction FROM ticket_messages m WHERE m.ticket_id=t.id "
            "     AND m.direction<>'note' ORDER BY m.id DESC LIMIT 1)='out' "
            "ORDER BY t.updated_at LIMIT 20",
            (cutoff,),
        ).fetchall()

def mark_ticket_nudged(tid: int) -> None:
    with db() as c:
        c.execute("UPDATE tickets SET nudged_at=? WHERE id=?", (now(), tid))

def tickets_to_autoclose(days: int) -> list:
    """Open tickets idle for `days`, regardless of whose turn it is."""
    cutoff = db_dt(iran_now() - timedelta(days=max(1, int(days))))
    with db() as c:
        return c.execute(
            "SELECT t.*,u.full_name FROM tickets t JOIN users u ON u.user_id=t.user_id "
            "WHERE t.status='open' AND t.updated_at<=? ORDER BY t.updated_at LIMIT 20",
            (cutoff,),
        ).fetchall()
