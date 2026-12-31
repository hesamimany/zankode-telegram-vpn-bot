# -*- coding: utf-8 -*-
"""Where an order's subscription link comes from.

``orders.delivered_config`` already holds what the customer received: a
subscription URL when the panel template was configured, otherwise the raw
panel links. The dedicated link screen resolves the URL in this order:

1. ``delivered_config`` when it is a plain http(s) URL;
2. the 3X-UI subscription template applied to the stored ``sub_id``;
3. otherwise nothing — the caller keeps showing the config instead of a broken
   "open link" button.
"""

from __future__ import annotations

from typing import Any

from ..storage import xui_service_for_order


def is_http_url(value: Any) -> bool:
    text = str(value or "").strip().lower()
    return text.startswith("http://") or text.startswith("https://")


def subscription_url_for_order(order: Any) -> str:
    """Best available subscription URL for one order row ("" when none)."""
    if not order:
        return ""
    delivered = str(order["delivered_config"] or "").strip()
    if is_http_url(delivered):
        return delivered
    try:
        svc = xui_service_for_order(int(order["id"]))
    except Exception:
        svc = None
    if not svc:
        return ""
    sub_id = str(svc["sub_id"] or "").strip()
    if not sub_id:
        return ""
    email = str(svc["client_email"] or "").strip()
    try:
        from ..xui import XUIClient

        return str(XUIClient().subscription_url(sub_id, email) or "").strip()
    except Exception:
        return ""


def has_subscription(order: Any) -> bool:
    return bool(subscription_url_for_order(order))
