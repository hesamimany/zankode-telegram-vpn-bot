# -*- coding: utf-8 -*-
"""Per-user staged actions, admin undo stack and batch selection.

Extracted from :mod:`zankode.storage`, which re-exports every name here
(``UNDO_TTL_SECONDS`` lives in this module).
"""

from __future__ import annotations

from typing import Optional

from ..config import *  # noqa: F401,F403
from ..utils import *  # noqa: F401,F403
from ..storage import db, ts

def set_action(uid: int, action: str, payload: str = ""):
    with db() as c:
        c.execute("""
            INSERT INTO actions(user_id,action,payload,created_ts) VALUES(?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET
                action=excluded.action,payload=excluded.payload,created_ts=excluded.created_ts
        """, (uid, action, payload, ts()))

def clear_action(uid: int):
    with db() as c:
        c.execute("DELETE FROM actions WHERE user_id=?", (uid,))

def get_action(uid: int):
    with db() as c:
        r = c.execute("SELECT * FROM actions WHERE user_id=?", (uid,)).fetchone()
    if r and ts() - int(r["created_ts"]) > ACTION_TTL:
        clear_action(uid)
        return None
    return r


# ======================== Admin undo ========================

UNDO_TTL_SECONDS = 300


def admin_undo_push(admin_id: int, kind: str, entity: int, payload: str = ""):
    """Remember one reversible admin action for a short window."""
    with db() as c:
        c.execute(
            "INSERT INTO admin_undo(admin_id,kind,entity,payload,created_ts) VALUES(?,?,?,?,?)",
            (int(admin_id), str(kind), int(entity), str(payload or ""), ts()),
        )


def admin_undo_recent(admin_id: int, max_age_seconds: int = UNDO_TTL_SECONDS):
    cutoff = ts() - max_age_seconds
    with db() as c:
        return c.execute(
            "SELECT * FROM admin_undo WHERE admin_id=? AND created_ts>=? "
            "ORDER BY id DESC LIMIT 10",
            (int(admin_id), cutoff),
        ).fetchall()


def admin_undo_pop(entry_id: int, admin_id: int):
    """Claim one undo row for this admin, or None when it is not theirs."""
    with db() as c:
        r = c.execute(
            "SELECT * FROM admin_undo WHERE id=? AND admin_id=?",
            (int(entry_id), int(admin_id)),
        ).fetchone()
        if not r:
            return None
        c.execute("DELETE FROM admin_undo WHERE id=?", (int(entry_id),))
        return r


# ======================== Admin batch ========================


def batch_selection(admin_id: int) -> list[int]:
    with db() as c:
        r = c.execute(
            "SELECT order_ids FROM admin_batch WHERE admin_id=?", (int(admin_id),)
        ).fetchone()
    if not r:
        return []
    out: list[int] = []
    for part in str(r["order_ids"] or "").split(","):
        try:
            out.append(int(part))
        except ValueError:
            continue
    return out


def batch_toggle(admin_id: int, oid: int) -> bool:
    """Toggle one order in this admin's batch selection. Returns selected state."""
    sel = batch_selection(admin_id)
    if oid in sel:
        sel.remove(oid)
        selected = False
    else:
        sel.append(oid)
        selected = True
    with db() as c:
        c.execute(
            "INSERT INTO admin_batch(admin_id,order_ids,updated_ts) VALUES(?,?,?) "
            "ON CONFLICT(admin_id) DO UPDATE SET order_ids=excluded.order_ids,updated_ts=excluded.updated_ts",
            (int(admin_id), ",".join(str(x) for x in sel), ts()),
        )
    return selected


def batch_clear(admin_id: int):
    with db() as c:
        c.execute("DELETE FROM admin_batch WHERE admin_id=?", (int(admin_id),))


def batch_count(admin_id: int) -> int:
    return len(batch_selection(admin_id))
