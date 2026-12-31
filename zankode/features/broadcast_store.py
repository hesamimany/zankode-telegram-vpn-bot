# -*- coding: utf-8 -*-
"""Broadcast job queue and recipient persistence.

Extracted from :mod:`zankode.storage`, which re-exports every name here.
"""

from __future__ import annotations

import json

from ..config import *  # noqa: F401,F403
from ..utils import *  # noqa: F401,F403
from ..db import DATABASE_ERRORS
from ..storage import _insert_returning_id, db, now

def broadcast_recipient_ids() -> list[int]:
    """Every active (not flagged blocked) chat that can receive a broadcast.

    Admin accounts (owner + granted roles) are left out so a shop-wide blast
    never pings the operators themselves.
    """
    admin_ids: set[int] = set()
    try:
        # Read through storage so tests patching storage.ADMIN_USER_ID keep working
        # (this module holds its own copy of the config constant otherwise).
        from .. import storage as _storage

        admin_id = int(getattr(_storage, "ADMIN_USER_ID", 0) or 0)
        if admin_id:
            admin_ids.add(admin_id)
    except (TypeError, ValueError):
        pass
    with db() as c:
        try:
            for r in c.execute(
                "SELECT user_id FROM admins WHERE is_active=1"
            ).fetchall():
                admin_ids.add(int(r["user_id"]))
        except DATABASE_ERRORS:
            pass
        rows = c.execute(
            "SELECT user_id FROM users WHERE is_blocked=0 ORDER BY user_id"
        ).fetchall()
    return [
        int(r["user_id"]) for r in rows
        if int(r["user_id"]) not in admin_ids
    ]

def flag_users_blocked(uids) -> int:
    """Mark chats Telegram reports as blocked/deleted so future sends skip them."""
    clean = [int(u) for u in uids if u]
    if not clean:
        return 0
    total = 0
    with db() as c:
        for i in range(0, len(clean), 100):
            chunk = clean[i:i + 100]
            ph = ",".join("?" for _ in chunk)
            cur = c.execute(
                f"UPDATE users SET is_blocked=1 WHERE user_id IN ({ph}) AND is_blocked=0",
                chunk,
            )
            total += int(cur.rowcount or 0)
    return total

def create_broadcast_job(actor_id: int, kind: str, label: str, from_chat_id: int,
                         message_id: int, recipients: list[int], *,
                         status_chat_id: Optional[int] = None) -> int:
    n = now()
    payload = json.dumps([int(x) for x in recipients])
    with db() as c:
        return _insert_returning_id(
            c,
            "INSERT INTO broadcast_jobs(actor_id,kind,label,from_chat_id,message_id,recipients,"
            "cursor,sent,blocked,failed,status,status_chat_id,status_message_id,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,0,0,0,0,'running',?,NULL,?,?)",
            (int(actor_id), str(kind)[:40], str(label or "")[:120], int(from_chat_id),
             int(message_id), payload,
             int(status_chat_id) if status_chat_id else None, n, n),
        )

def get_broadcast_job(jid: int):
    with db() as c:
        return c.execute("SELECT * FROM broadcast_jobs WHERE id=?", (int(jid),)).fetchone()

def set_broadcast_job_status_message(jid: int, message_id: int):
    with db() as c:
        c.execute(
            "UPDATE broadcast_jobs SET status_message_id=?,updated_at=? WHERE id=?",
            (int(message_id), now(), int(jid)),
        )

def update_broadcast_job_progress(jid: int, cursor: int, sent: int, blocked: int, failed: int):
    with db() as c:
        c.execute(
            "UPDATE broadcast_jobs SET cursor=?,sent=?,blocked=?,failed=?,updated_at=? WHERE id=?",
            (int(cursor), int(sent), int(blocked), int(failed), now(), int(jid)),
        )

def finish_broadcast_job(jid: int, status: str, last_error: str = ""):
    with db() as c:
        c.execute(
            "UPDATE broadcast_jobs SET status=?,last_error=?,finished_at=?,updated_at=? WHERE id=?",
            (str(status)[:40], str(last_error or "")[:500], now(), now(), int(jid)),
        )

def request_broadcast_cancel(jid: int) -> bool:
    """Flag a running job for cancellation; the engine stops at the next check."""
    with db() as c:
        cur = c.execute(
            "UPDATE broadcast_jobs SET status='cancelling',updated_at=? "
            "WHERE id=? AND status='running'",
            (now(), int(jid)),
        )
        return cur.rowcount == 1

def unfinished_broadcast_jobs():
    with db() as c:
        return c.execute(
            "SELECT * FROM broadcast_jobs WHERE status IN ('running','cancelling') "
            "ORDER BY id LIMIT 5"
        ).fetchall()

def broadcast_job_status(jid: int) -> str:
    with db() as c:
        r = c.execute("SELECT status FROM broadcast_jobs WHERE id=?", (int(jid),)).fetchone()
        return str(r["status"] or "") if r else ""
