# -*- coding: utf-8 -*-
"""Daily panel ↔ database reconciliation report.

A paid service exists in two places: the order/service row here and the client
on 3X-UI. When they drift (panel restored from an old backup, a client removed
by hand, a provisioning call that silently failed), the customer keeps paying
for something that does not connect. This pass compares the two once a day and
sends the owner one summary naming the affected orders — it never deletes or
re-provisions anything on its own.
"""

from __future__ import annotations

from typing import Any, Optional

from ..config import *  # noqa: F401,F403
from ..storage import COMPLETED, db, setting, set_setting
from ..utils import esc, iran_now, parse_db_dt

MAX_CHECKED = 200
MAX_LISTED = 15
SETTING_LAST_DAY = "reconcile_last_day"


def _candidate_services() -> list[Any]:
    with db() as c:
        return c.execute(
            "SELECT xs.order_id, xs.user_id, xs.client_email, xs.expiry_ms, "
            "       o.plan_title, o.expires_at, o.status "
            "FROM xui_services xs JOIN orders o ON o.id = xs.order_id "
            "WHERE o.status=? AND COALESCE(xs.remote_status,'active') <> 'deleted' "
            "ORDER BY xs.order_id DESC LIMIT ?",
            (COMPLETED, MAX_CHECKED),
        ).fetchall()


def _is_live(row, now_dt) -> bool:
    """Skip services the panel is expected to have expired already."""
    expiry_ms = int(row["expiry_ms"] or 0)
    if expiry_ms > 0:
        from datetime import datetime, timezone

        if datetime.fromtimestamp(expiry_ms / 1000, tz=timezone.utc) <= now_dt:
            return False
    return True


async def reconcile_once(xui=None) -> dict[str, Any]:
    """Compare DB services against the panel; returns a report dict.

    ``{"checked": n, "missing": [(order_id, email, plan_title)], "ok": bool}``.
    A panel error aborts the pass (``ok=False``) instead of reporting every
    client as missing.
    """
    if xui is None:
        from ..xui import XUIClient

        xui = XUIClient()
    if not getattr(xui, "configured", False):
        return {"ok": False, "error": "xui-not-configured", "checked": 0, "missing": []}
    now_dt = iran_now()
    rows = [r for r in _candidate_services() if _is_live(r, now_dt)]
    missing = []
    for row in rows:
        email = str(row["client_email"] or "").strip()
        if not email:
            continue
        try:
            client = await xui.get_client_optional(email)
        except Exception as exc:
            return {"ok": False, "error": str(exc), "checked": len(missing), "missing": missing}
        if client is None:
            missing.append((int(row["order_id"]), email, str(row["plan_title"] or "")))
    return {"ok": True, "checked": len(rows), "missing": missing}


def report_text(report: dict[str, Any]) -> str:
    """Persian owner summary for one reconcile pass."""
    if not report.get("ok"):
        return ""
    missing = report.get("missing") or []
    lines = [
        "🧭 <b>گزارش تطبیق پنل با دیتابیس</b>",
        "",
        f"🔍 بررسی‌شده: <b>{int(report.get('checked') or 0)}</b> سرویس فعال",
    ]
    if not missing:
        lines.append("✅ همه‌ی سرویس‌ها روی پنل موجودند.")
        return "\n".join(lines)
    lines.append(f"⛔ روی پنل پیدا نشد: <b>{len(missing)}</b> سرویس")
    lines.append("")
    for order_id, _email, title in missing[:MAX_LISTED]:
        lines.append(f"• سفارش #{order_id} • {esc(title)}")
    if len(missing) > MAX_LISTED:
        lines.append(f"• … و {len(missing) - MAX_LISTED} مورد دیگر")
    lines.append("")
    lines.append("این سرویس‌ها پول گرفته‌اند اما روی پنل نیستند؛ از پنل بررسی و در صورت نیاز بازسازی کن.")
    return "\n".join(lines)


async def process_reconcile(bot, *, xui=None, now_dt=None) -> int:
    """Once-a-day reconcile pass; returns the number of missing services.

    Runs nothing when the panel is not configured or the day is already done
    (``reconcile_last_day``). Silent when everything matches, one summary to
    the owner otherwise. Never raises into the ops loop.
    """
    try:
        from ..config import ADMIN_USER_ID, premium_html

        n = now_dt or iran_now()
        today = n.strftime("%Y-%m-%d")
        if str(setting(SETTING_LAST_DAY, "") or "") == today:
            return 0
        report = await reconcile_once(xui)
        if not report.get("ok"):
            return 0
        set_setting(SETTING_LAST_DAY, today)
        missing = report.get("missing") or []
        if missing and ADMIN_USER_ID:
            try:
                await bot.send_message(
                    ADMIN_USER_ID, premium_html(report_text(report)), parse_mode="HTML"
                )
            except Exception:
                pass
        return len(missing)
    except Exception:
        return 0
