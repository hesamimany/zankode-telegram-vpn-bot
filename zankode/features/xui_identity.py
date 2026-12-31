# -*- coding: utf-8 -*-
"""Canonical 3X-UI client comment / identity helpers.

Extracted from :mod:`zankode.services`, which re-exports every name here so
``services.xui_client_comment(...)`` and the ``_xui_*`` helpers keep working.
"""

from __future__ import annotations

from typing import Optional

from ..config import *  # noqa: F401,F403
from ..utils import *  # noqa: F401,F403
from ..storage import get_order, get_user, service_root_id, xui_service_for_order
from ..xui import XUIClient

def _xui_expiry_ms(o) -> int:
    exp = parse_db_dt(o["expires_at"])
    if not exp:
        return 0
    return int(exp.timestamp() * 1000)


def _xui_client_email(o, owner_uid: Optional[int] = None) -> str:
    root_id = service_root_id(int(o["id"]))
    if int(o["is_gift"] or 0):
        return f"zk_gift_{root_id}"
    owner = int(owner_uid or o["service_owner_user_id"] or o["user_id"])
    return f"zk_{owner}_{root_id}"


XUI_COMMENT_MAX = 250


def _one_line(value) -> str:
    return " ".join(str(value or "").split())


def xui_identity_label(owner_uid: int) -> str:
    """`tg <id> @username <full name>` — the identity half of a panel comment."""
    uid = max(0, int(owner_uid or 0))
    parts = [f"tg {uid}"]
    user = get_user(uid) if uid else None
    if user is not None:
        uname = _one_line(user["username"]).lstrip("@")
        if uname:
            parts.append(f"@{uname}")
        name = _one_line(user["full_name"])
        if name and name != str(uid):
            parts.append(name)
    return " ".join(parts)


def compose_xui_comment(head: str, middle: str, identity: str, limit: int = XUI_COMMENT_MAX) -> str:
    """Assemble `head | middle | identity`, trimming the middle when the cap bites.

    The head (service key) and the Telegram identity are kept; only the
    middle (alias / plan title) shrinks, so a long name can never push the
    customer identity out of the panel comment.
    """
    text = " | ".join(p for p in (head, middle, identity) if p)
    if len(text) <= limit:
        return text
    room = limit - len(head) - len(identity) - 6  # two " | " separators
    if middle and room > 0:
        short = middle[:room].rstrip(" |")
        if short:
            return " | ".join(p for p in (head, short, identity) if p)
    if head and identity:
        keep = max(0, limit - len(head) - 3)
        return f"{head} | {identity[:keep]}"
    return text[:limit]


def xui_client_comment(root_id: int, owner_uid: int, *, alias: Optional[str] = None) -> str:
    """The one canonical 3X-UI panel comment for a service.

    Create, renew and alias re-stamp all call this with the ROOT order id, so
    the panel string is identical wherever it was stamped from and always
    carries: brand, service key, alias (or plan title), plan title, and the
    customer identity (tg id, @username, name).
    """
    root_id = int(root_id)
    order = get_order(root_id)
    plan_title = _one_line(order["plan_title"] if order else "")
    if alias is None:
        try:
            alias = order["service_alias"] if order else ""
        except (KeyError, IndexError):
            alias = ""
    alias = _one_line(alias)
    head = f"{_one_line(brand())} | svc #{root_id}"
    middle = " | ".join(p for p in (alias, plan_title) if p)
    return compose_xui_comment(head, middle, xui_identity_label(owner_uid))


def xui_test_client_comment(owner_uid: int) -> str:
    """Panel comment for the free ``test-<uid>`` client."""
    return compose_xui_comment(f"{_one_line(brand())} | test account", "", xui_identity_label(owner_uid))


def _xui_client():
    """Build an XUISettings client, honouring a ``services.XUIClient`` override.

    Tests (and any runtime override) swap the client class on the services
    module; resolving it there first keeps that hook working after this module
    moved out of services.py.
    """
    try:
        from .. import services as _services

        cls = getattr(_services, "XUIClient", None)
        if cls is not None:
            return cls()
    except Exception:
        pass
    return XUIClient()


async def restamp_xui_comment(order_id: int) -> bool:
    """Push the canonical comment (+ tgId) to 3X-UI after an alias change."""
    root_id = service_root_id(int(order_id))
    svc = xui_service_for_order(root_id)
    order = get_order(root_id)
    if not svc or not order:
        return False
    xui = _xui_client()
    if not xui.configured:
        return False
    owner_uid = int(order["service_owner_user_id"] or order["user_id"])
    try:
        await xui.update_client(
            str(svc["client_email"]),
            tgId=max(0, owner_uid),
            comment=xui_client_comment(root_id, owner_uid),
        )
    except Exception as exc:
        log.warning("could not restamp xui comment for #%s: %s", root_id, exc)
        return False
    return True
