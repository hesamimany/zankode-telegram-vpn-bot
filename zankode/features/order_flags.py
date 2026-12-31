# -*- coding: utf-8 -*-
"""Order flag/rule helpers (provision mode, inbound ids, traffic, expiry).

Extracted from :mod:`zankode.storage`, which re-exports every name here.
"""

from __future__ import annotations

from ..config import *  # noqa: F401,F403
from ..utils import *  # noqa: F401,F403
from ..storage import (
    _row_get,
    db,
    get_plan,
    parse_inbound_ids,
    plan_allows_renew,
    plan_has_no_expiry,
)

def order_provision_mode(o) -> str:
    if not o:
        return "inventory"
    try:
        value = o["provision_mode_snapshot"]
    except (KeyError, IndexError):
        value = None
    if value:
        return str(value).strip().lower()
    if o["plan_id"]:
        plan = get_plan(int(o["plan_id"]))
        if plan:
            return str(plan["provision_mode"] or "inventory").strip().lower()
    return "inventory"


def order_is_xui(o) -> bool:
    return order_provision_mode(o) == "xui"


def order_is_manual(o) -> bool:
    return order_provision_mode(o) == "manual"


def order_allows_renew(o) -> bool:
    """Whether the order's plan (or snapshot) permits renewal."""
    if not o:
        return False
    pid = _row_get(o, "plan_id", None)
    plan = get_plan(int(pid)) if pid else None
    if plan:
        return plan_allows_renew(plan)
    # Plan deleted: prefer the snapshotted behavior (manual products are usually
    # one-off; keep renewal allowed only for legacy plans with no snapshot).
    return True


def order_xui_inbound_ids(o) -> list[int]:
    if not o:
        return []
    try:
        value = o["xui_inbound_ids_snapshot"]
    except (KeyError, IndexError):
        value = ""
    return parse_inbound_ids(str(value or ""))


def order_xui_traffic_gb(o) -> float:
    try:
        return max(0.0, float(o["xui_traffic_gb_snapshot"] or 0))
    except (TypeError, ValueError, KeyError, IndexError):
        return 0


def order_xui_ip_limit(o) -> int:
    try:
        return max(0, int(o["xui_ip_limit_snapshot"] or 0))
    except (TypeError, ValueError, KeyError, IndexError):
        return 0


def mark_order_paid(oid: int, *, approved_at: Optional[datetime] = None, source: str = "server-tehran") -> bool:
    """Persist the successful payment timestamp without starting service validity."""
    dt = approved_at or iran_now()
    n = db_dt(dt)
    with db() as c:
        cur = c.execute(
            "UPDATE orders SET purchased_at=COALESCE(purchased_at,?),time_source=COALESCE(time_source,?),updated_at=? WHERE id=?",
            (n, source, now(), int(oid)),
        )
        return cur.rowcount == 1


def order_has_no_expiry(o) -> bool:
    """Order-level no-expiry snapshot; falls back to the plan for legacy rows."""
    if not o:
        return False
    snap = _row_get(o, "no_expiry_snapshot", None)
    if snap is not None:
        return bool(int(snap or 0))
    pid = _row_get(o, "plan_id", None)
    plan = get_plan(int(pid)) if pid else None
    return plan_has_no_expiry(plan)
