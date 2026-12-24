# -*- coding: utf-8 -*-
"""Atomic wallet-funded order payment shared by auto-renew and add-on purchases."""

from __future__ import annotations

from typing import Optional

from ..config import *  # noqa: F401,F403
from ..storage import (
    APPROVED, AWAIT_RECEIPT, db, get_order, get_plan, now,
)


def pay_order_from_wallet(
    uid: int, oid: int, amount: int, *,
    tx_type: str = "wallet_pay", note: str = "",
) -> tuple[bool, int]:
    """Debit ``amount`` and move one open order to APPROVED atomically.

    Returns ``(paid, balance)``. The balance is re-read after a failure so the
    caller can report the exact shortfall.
    """
    amount = int(amount)
    if amount < 0:
        return False, 0
    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute(
            "SELECT wallet_balance FROM users WHERE user_id=?", (uid,)
        ).fetchone()
        balance = int(row["wallet_balance"] or 0) if row else 0
        if balance < amount:
            c.rollback()
            return False, balance
        new_bal = balance - amount
        paid_at = now()
        cur = c.execute(
            "UPDATE orders SET status=?,approved_at=?,purchased_at=COALESCE(purchased_at,?),"
            "time_source=COALESCE(time_source,'server-tehran'),updated_at=? "
            "WHERE id=? AND user_id=? AND status IN (?,?)",
            (APPROVED, paid_at, paid_at, paid_at, int(oid), int(uid),
             AWAIT_RECEIPT, REJECTED),
        )
        if cur.rowcount != 1:
            c.rollback()
            return False, balance
        c.execute("UPDATE users SET wallet_balance=? WHERE user_id=?", (new_bal, uid))
        c.execute(
            "INSERT INTO wallet_transactions"
            "(user_id,amount,tx_type,reference_type,reference_id,note,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (uid, -amount, tx_type[:50], "order", int(oid), note[:500], now()),
        )
        c.commit()
        return True, new_bal
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def create_wallet_paid_renewal(
    uid: int, plan, parent_oid: int, *,
    tx_type: str = "auto_renew", note: str = "",
) -> tuple[Optional[int], bool, int]:
    """Create a renewal order and pay it from the wallet.

    Returns ``(order_id, paid, balance)``; ``order_id`` is always set when an
    order row was created (it is cancelled on a failed payment).
    """
    from ..storage import create_order
    oid = create_order(
        uid, plan, renew_parent_order_id=int(parent_oid), time_source="server-tehran"
    )
    amount = int(plan["price"])
    ok, balance = pay_order_from_wallet(
        uid, oid, amount, tx_type=tx_type,
        note=note or f"تمدید خودکار سفارش #{parent_oid}",
    )
    if not ok:
        try:
            with db() as c:
                c.execute(
                    "UPDATE orders SET status=?,rejection_reason=?,updated_at=? "
                    "WHERE id=? AND status=?",
                    (CANCELLED, "موجودی کیف پول کافی نبود.", now(), oid, AWAIT_RECEIPT),
                )
        except Exception:
            log.warning("could not cancel unpaid renewal order %s", oid, exc_info=True)
    return oid, ok, balance


def debit_wallet(
    uid: int, amount: int, tx_type: str,
    *, reference_type: str = "", reference_id: Optional[int] = None,
    note: str = "",
) -> tuple[bool, int]:
    """Atomically debit a wallet amount, recording a transaction."""
    amount = int(amount)
    if amount <= 0:
        return False, 0
    from ..storage import change_wallet
    return change_wallet(
        int(uid), -amount, tx_type,
        reference_type=reference_type, reference_id=reference_id, note=note,
    )
