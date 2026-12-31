# -*- coding: utf-8 -*-
"""Customer profile & settings screen: own data + simple options.

Everything a customer can see about themselves in one place (identity, wallet,
joined date, language, reminder switch) plus two actions: download their own
data as JSON and jump to the language picker. No panel identifiers or internal
ids leave through the export (see ADR 0003).
"""

from __future__ import annotations

import json
from typing import Any

from ..config import *  # noqa: F401,F403
from ..storage import (
    COMPLETED,
    db,
    get_user,
    user_language,
    user_wants_reminders,
    wallet_balance,
)
from ..utils import esc, money, now

MAX_EXPORT_ORDERS = 200


def profile_text(uid: int) -> str:
    """Localized profile body for one customer."""
    from ..i18n import language_for, t_user

    def lab(key: str, **kw) -> str:
        return t_user(uid, key, **kw)

    user = get_user(uid)
    with db() as c:
        counts = c.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN status=? THEN 1 ELSE 0 END) AS done FROM orders WHERE user_id=?",
            (COMPLETED, int(uid)),
        ).fetchone()
        services = 0
        try:
            row = c.execute(
                "SELECT COUNT(*) AS n FROM orders WHERE user_id=? AND status=? "
                "AND (expires_at IS NULL OR expires_at>=?)",
                (int(uid), COMPLETED, now()),
            ).fetchone()
            services = int(row["n"] or 0)
        except Exception:
            services = 0
    total_orders = int(counts["total"] or 0) if counts else 0
    lang = language_for(uid)
    reminders = user_wants_reminders(uid)
    joined = str(user["created_at"] if user else "—")[:10]
    username = str(user["username"] or "") if user else ""
    name = str(user["full_name"] or "") if user else ""
    lines = [
        lab("settings.title"),
        "",
        f"{lab('account.name')}: <b>{esc(name)}</b>",
        f"{lab('account.username')}: {esc('@' + username if username else '—')}",
        f"{lab('account.uid')}: <code>{int(uid)}</code>",
        f"{lab('account.joined')}: {esc(joined)}",
        f"{lab('account.wallet')}: <b>{money(wallet_balance(uid))}</b>",
        f"{lab('account.total_orders')}: <b>{total_orders}</b>",
        f"{lab('account.active_services')}: <b>{services}</b>",
        f"{lab('settings.language')}: <b>{esc(lang.upper())}</b>",
        f"{lab('settings.reminders')}: "
        f"<b>{lab('settings.state_on' if reminders else 'settings.state_off')}</b>",
    ]
    return "\n".join(lines)


def profile_kb(uid: int):
    """Keyboard for the profile/settings screen (localized)."""
    from ..i18n import t_user
    from ..ui import InlineKeyboardMarkup, user_button

    def lab(key: str) -> str:
        return t_user(uid, key)

    reminders_on = user_wants_reminders(uid)
    rows = [
        [
            user_button(lab("btn.language"), callback_data="u:lang", style="primary"),
            user_button(
                lab("btn.reminders_off" if reminders_on else "btn.reminders_on"),
                callback_data="u:settings:reminders",
                style="success" if reminders_on else "primary",
            ),
        ],
        [user_button(lab("btn.export_data"), callback_data="u:settings:export", style="success")],
        [
            user_button(lab("btn.invoice"), callback_data="u:invoice", style="primary"),
            user_button("📲 راهنمای اتصال", callback_data="u:install", style="primary"),
        ],
        [
            user_button(lab("btn.back_account"), callback_data="u:account", style="primary"),
            user_button(lab("btn.home"), callback_data="u:home", style="danger"),
        ],
    ]
    return InlineKeyboardMarkup(rows)


def export_user_data(uid: int) -> tuple[bytes, str]:
    """Personal data export for one customer (JSON, no panel identifiers)."""
    user = get_user(uid)
    with db() as c:
        orders = c.execute(
            "SELECT id, plan_title, final_amount, status, created_at, expires_at "
            "FROM orders WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (int(uid), MAX_EXPORT_ORDERS),
        ).fetchall()
        txs = c.execute(
            "SELECT amount, tx_type, note, created_at FROM wallet_transactions "
            "WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (int(uid), MAX_EXPORT_ORDERS),
        ).fetchall()
        claim = None
        try:
            claim = c.execute(
                "SELECT claimed_at, mode FROM test_claims WHERE user_id=?", (int(uid),)
            ).fetchone()
        except Exception:
            claim = None
    payload: dict[str, Any] = {
        "profile": {
            "user_id": int(uid),
            "name": str(user["full_name"] or "") if user else "",
            "username": str(user["username"] or "") if user else "",
            "joined_at": str(user["created_at"] or "") if user else "",
            "language": user_language(uid) or "default",
            "reminders": user_wants_reminders(uid),
        },
        "wallet": {
            "balance": wallet_balance(uid),
            "transactions": [
                {
                    "amount": int(t["amount"] or 0),
                    "type": str(t["tx_type"] or ""),
                    "note": str(t["note"] or ""),
                    "at": str(t["created_at"] or ""),
                }
                for t in txs
            ],
        },
        "orders": [
            {
                "id": int(o["id"]),
                "plan": str(o["plan_title"] or ""),
                "amount": int(o["final_amount"] or 0),
                "status": str(o["status"] or ""),
                "created_at": str(o["created_at"] or ""),
                "expires_at": str(o["expires_at"] or ""),
            }
            for o in orders
        ],
        "trial": (
            {"claimed_at": str(claim["claimed_at"] or ""), "mode": str(claim["mode"] or "")}
            if claim
            else None
        ),
    }
    blob = json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8")
    return blob, f"zankode-account-{int(uid)}.json"
