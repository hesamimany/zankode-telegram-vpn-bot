# -*- coding: utf-8 -*-
"""Wallet balance, ledger and top-up persistence.

Extracted from :mod:`zankode.storage`, which re-exports every name here so
``storage.change_wallet(...)`` and friends keep working unchanged.
"""

from __future__ import annotations

import sqlite3
from typing import Optional

from ..config import *  # noqa: F401,F403
from ..utils import *  # noqa: F401,F403
from ..storage import _insert_returning_id, db, now

def wallet_balance(uid: int) -> int:
    with db() as c:
        row = c.execute("SELECT wallet_balance FROM users WHERE user_id=?", (uid,)).fetchone()
    return int(row["wallet_balance"] or 0) if row else 0

def wallet_transactions(uid: int, limit: int = 12):
    with db() as c:
        return c.execute(
            "SELECT * FROM wallet_transactions WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (uid, max(1, min(limit, 50)))
        ).fetchall()

def change_wallet(
    uid: int,
    amount: int,
    tx_type: str,
    *,
    reference_type: str = "",
    reference_id: Optional[int] = None,
    note: str = "",
    allow_negative: bool = False,
) -> tuple[bool, int]:
    amount = int(amount)
    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT wallet_balance FROM users WHERE user_id=?", (uid,)).fetchone()
        if not row:
            c.rollback()
            return False, 0
        old = int(row["wallet_balance"] or 0)
        new = old + amount
        if new < 0 and not allow_negative:
            c.rollback()
            return False, old
        c.execute("UPDATE users SET wallet_balance=? WHERE user_id=?", (new, uid))
        c.execute(
            "INSERT INTO wallet_transactions(user_id,amount,tx_type,reference_type,reference_id,note,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (uid, amount, tx_type[:50], reference_type[:50], reference_id, note[:500], now())
        )
        c.commit()
        return True, new
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()

def create_wallet_topup(uid: int, amount: int) -> int:
    n = now()
    with db() as c:
        return _insert_returning_id(
            c,
            "INSERT INTO wallet_topups(user_id,amount,status,created_at,updated_at) VALUES(?,?, 'awaiting_receipt', ?, ?)",
            (uid, int(amount), n, n)
        )

def open_wallet_topup(uid: int):
    with db() as c:
        return c.execute(
            "SELECT * FROM wallet_topups WHERE user_id=? AND status IN ('awaiting_receipt','awaiting_admin') ORDER BY id DESC LIMIT 1",
            (uid,)
        ).fetchone()

def wallet_topup_open_count(uid: int) -> int:
    with db() as c:
        return int(c.execute(
            "SELECT COUNT(*) FROM wallet_topups WHERE user_id=? AND status IN ('awaiting_receipt','awaiting_admin')",
            (uid,)
        ).fetchone()[0])

def get_wallet_topup(tid: int):
    with db() as c:
        return c.execute(
            "SELECT wt.*,u.full_name,u.username FROM wallet_topups wt "
            "JOIN users u ON u.user_id=wt.user_id WHERE wt.id=?", (tid,)
        ).fetchone()

def pending_wallet_topups(page: int = 0, per_page: int = 10):
    off = max(0, page) * per_page
    with db() as c:
        return c.execute(
            "SELECT wt.*,u.full_name,u.username FROM wallet_topups wt "
            "JOIN users u ON u.user_id=wt.user_id WHERE wt.status='awaiting_admin' "
            "ORDER BY wt.id LIMIT ? OFFSET ?", (per_page + 1, off)
        ).fetchall()

def approve_wallet_topup(tid: int, actor: int) -> tuple[bool, Optional[sqlite3.Row], int]:
    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")
        top = c.execute("SELECT * FROM wallet_topups WHERE id=?", (tid,)).fetchone()
        if not top or top["status"] != "awaiting_admin" or not top["receipt_file_id"]:
            c.rollback()
            return False, top, 0
        uid, amount = int(top["user_id"]), int(top["amount"])
        row = c.execute("SELECT wallet_balance FROM users WHERE user_id=?", (uid,)).fetchone()
        if not row:
            c.rollback()
            return False, top, 0
        new = int(row["wallet_balance"] or 0) + amount
        c.execute("UPDATE users SET wallet_balance=? WHERE user_id=?", (new, uid))
        c.execute(
            "INSERT INTO wallet_transactions(user_id,amount,tx_type,reference_type,reference_id,note,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (uid, amount, "topup", "wallet_topup", tid, f"تأیید شارژ توسط ادمین {actor}", now())
        )
        c.execute(
            "UPDATE wallet_topups SET status='approved',approved_at=?,updated_at=? WHERE id=? AND status='awaiting_admin'",
            (now(), now(), tid)
        )
        c.commit()
        return True, top, new
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()

def reject_wallet_topup(tid: int, reason: str) -> bool:
    with db() as c:
        cur = c.execute(
            "UPDATE wallet_topups SET status='rejected',rejection_reason=?,updated_at=? "
            "WHERE id=? AND status='awaiting_admin'",
            (reason[:500], now(), tid)
        )
        return cur.rowcount == 1
