# -*- coding: utf-8 -*-
"""Customer-initiated credential reset (new UUID for one service).

"Why is my config not working / I gave it to a friend / I changed phone" is a
support ticket the customer can answer alone: mint a new UUID for the same
3X-UI client, keep quota and expiry, re-stamp the canonical comment, and audit
the change. The subscription URL (built from ``sub_id``) stays the same, so the
customer's app updates itself; raw panel links in ``delivered_config`` become
stale and the screen says so.

Limits: one reset per service per 24 h, an in-session cooldown on the button,
and no reset while the customer has an open ticket (the agent may be testing
the old credential).
"""

from __future__ import annotations

import logging
import secrets
import uuid
from datetime import timedelta
from typing import Optional

from ..storage import (
    COMPLETED,
    audit,
    db,
    get_order,
    service_root_id,
    xui_service_for_order,
)
from ..utils import iran_now, now, parse_db_dt

log = logging.getLogger("zankode-vpn")

RESET_WINDOW_HOURS = 24
RESET_ACTION = "svc_reset"


def last_reset_at(root_id: int):
    """Datetime of the last reset for this service root, or ``None``."""
    try:
        with db() as c:
            row = c.execute(
                "SELECT created_at FROM audit WHERE action=? AND details LIKE ? "
                "ORDER BY id DESC LIMIT 1",
                (RESET_ACTION, f"root={int(root_id)};%"),
            ).fetchone()
    except Exception:
        return None
    return parse_db_dt(str(row["created_at"])) if row else None


def can_reset(root_id: int, *, now_dt=None) -> tuple[bool, str]:
    """Whether the 24 h window allows another reset, with the refusal reason."""
    current = now_dt or iran_now()
    last = last_reset_at(root_id)
    if last is not None:
        elapsed = current - last
        if elapsed < timedelta(hours=RESET_WINDOW_HOURS):
            left = timedelta(hours=RESET_WINDOW_HOURS) - elapsed
            hours = max(1, int(left.total_seconds() // 3600) + (1 if left.seconds else 0))
            return False, f"هر سرویس تا ۲۴ ساعت یک‌بار قابل بازنشانی است؛ {hours} ساعت دیگر تلاش کن."
    return True, ""


def has_open_ticket(uid: int) -> bool:
    try:
        from .ticket_store import open_ticket_for_user

        return bool(open_ticket_for_user(int(uid)))
    except Exception:
        return False


def _ensure_xui_service(root_id: int):
    svc = xui_service_for_order(int(root_id))
    if not svc or not str(svc["client_email"] or "").strip():
        return None
    return svc


async def reset_service_link(order_id: int, actor_uid: int) -> tuple[bool, str]:
    """Mint a new UUID for the order's panel client. Returns ``(ok, message)``."""
    root_id = service_root_id(int(order_id))
    order = get_order(root_id)
    if not order or str(order["status"]) != COMPLETED or int(order["is_gift"] or 0):
        return False, "این سرویس قابل بازنشانی نیست."
    svc = _ensure_xui_service(root_id)
    if not svc:
        return False, "این سرویس روی پنل ثبت نشده است؛ از پشتیبانی کمک بگیر."
    if has_open_ticket(actor_uid):
        return False, "تا وقتی تیکت باز داری امکان بازنشانی نیست؛ در همان تیکت پیام بده."
    ok, reason = can_reset(root_id)
    if not ok:
        return False, reason

    email = str(svc["client_email"] or "").strip()
    old_sub_id = str(svc["sub_id"] or "").strip()
    new_uuid = str(uuid.uuid4())
    # Rotate the subscription id as well: the URL is /sub/<sub_id>, so leaving
    # it in place would keep a leaked link alive (it would simply serve the new
    # UUID). A new sub_id makes the old URL dead immediately.
    new_sub_id = secrets.token_urlsafe(12).replace("-", "").replace("_", "")[:20]
    try:
        from ..xui import XUIClient

        xui = XUIClient()
        if not xui.configured:
            return False, "ارتباط با پنل تنظیم نشده است؛ لینک قبلی تغییر نکرد."
        await xui.update_client(email, uuid=new_uuid, subId=new_sub_id)
    except Exception:
        log.warning("service reset failed order=%s", root_id, exc_info=True)
        return False, "ارتباط با پنل برقرار نشد؛ لینک قبلی دست‌نخورده است. کمی بعد دوباره تلاش کن."

    old_sub_url = ""
    new_sub_url = ""
    try:
        old_sub_url = str(xui.subscription_url(old_sub_id, email) or "").strip()
        new_sub_url = str(xui.subscription_url(new_sub_id, email) or "").strip()
    except Exception:
        pass

    try:
        with db() as c:
            c.execute(
                "UPDATE xui_services SET client_uuid=?, sub_id=?, updated_at=? WHERE order_id=?",
                (new_uuid, new_sub_id, now(), root_id),
            )
            # The delivered text is the customer's subscription URL: keep it in
            # step so 📡 لینک اشتراک / QR show the new link, not the dead one.
            if old_sub_url and new_sub_url and old_sub_url != new_sub_url:
                c.execute(
                    "UPDATE orders SET delivered_config=?, updated_at=? "
                    "WHERE delivered_config=? AND (id=? OR service_root_order_id=?)",
                    (new_sub_url, now(), old_sub_url, root_id, root_id),
                )
    except Exception:
        pass
    try:
        from ..services import restamp_xui_comment

        await restamp_xui_comment(root_id)
    except Exception:
        pass
    audit(
        actor_uid,
        RESET_ACTION,
        f"root={root_id};uuid={new_uuid[:8]};sub={new_sub_id[:6]}",
    )
    return (
        True,
        "لینک سرویس بازنشانی شد؛ کانفیگ و لینک اشتراک قبلی از کار افتادند. "
        "از «📡 لینک اشتراک» لینک جدید را بردار.",
    )
