# -*- coding: utf-8 -*-
"""Admin 3x-ui management: browse clients and act on them.

Reads go through the panel's paged Clients API; actions reuse XUIClient's
existing methods so there is a single place that talks to the panel.

Everything here is admin-only and reached from the 3x-ui Center.
"""

from .config import *
from .utils import *
from .xui import XUIClient, XUIError, bytes_from_gb

PAGE_SIZE = 8


def _fmt_bytes(n) -> str:
    try:
        return human_bytes(int(n or 0))
    except Exception:
        return "0"


def _fmt_expiry(ms) -> str:
    """Panel stores expiry as epoch milliseconds; 0 means never."""
    ms = int(ms or 0)
    if ms <= 0:
        return "بدون انقضا"
    try:
        import datetime as _dt
        d = _dt.datetime.fromtimestamp(ms / 1000)
        return d.strftime("%Y-%m-%d")
    except Exception:
        return "—"


def client_row_summary(item: dict) -> dict:
    """Normalise a Clients API row into what the UI needs."""
    traffic = item.get("traffic") or {}
    used = int(item.get("usedTraffic") or traffic.get("up", 0) + traffic.get("down", 0) or 0)
    total = int(item.get("totalGB") or 0)
    return {
        "email": str(item.get("email") or ""),
        "sub_id": str(item.get("subId") or ""),
        "enable": bool(item.get("enable", True)),
        "used": used,
        "total": total,
        "remaining": max(0, total - used) if total > 0 else -1,
        "expiry_ms": int(item.get("expiryTime") or 0),
        "limit_ip": int(item.get("limitIp") or 0),
        "inbound_ids": list(item.get("inboundIds") or []),
        "comment": str(item.get("comment") or ""),
    }


async def fetch_clients(xui: XUIClient, page: int = 1) -> tuple[list[dict], bool]:
    """Return (rows, has_more) for one page of clients."""
    payload = await xui._modern_request(
        "GET", "panel/api/clients/list/paged",
        params={"page": max(1, int(page)), "pageSize": PAGE_SIZE},
    )
    obj = payload.get("obj") or {}
    items = obj.get("items") or obj.get("clients") or []
    rows = [client_row_summary(i) for i in items if isinstance(i, dict)]
    has_more = len(rows) == PAGE_SIZE
    return rows, has_more


def client_line(row: dict) -> str:
    dot = "🟢" if row["enable"] else "🔴"
    if row["total"] > 0:
        quota = ltr(f"{_fmt_bytes(row['used'])} / {_fmt_bytes(row['total'])}")
    else:
        quota = f"{ltr(_fmt_bytes(row['used']))} / نامحدود"
    return (
        f"{dot} <b>{esc(row['email'])}</b>\n"
        f"   └ {quota} • {_fmt_expiry(row['expiry_ms'])}"
    )


def client_detail_text(row: dict) -> str:
    state = "فعال ✅" if row["enable"] else "غیرفعال ⛔"
    if row["total"] > 0:
        remaining = _fmt_bytes(row["remaining"])
        quota = f"{ltr(_fmt_bytes(row['used']))} از {ltr(_fmt_bytes(row['total']))} (باقی: {ltr(remaining)})"
    else:
        quota = f"{ltr(_fmt_bytes(row['used']))} از نامحدود"
    ip = "بدون محدودیت" if row["limit_ip"] == 0 else ltr(row["limit_ip"])
    inb = ltr(", ".join(str(i) for i in row["inbound_ids"]) or "—")
    return premium_html(
        f"👤 <b>{esc(row['email'])}</b>\n\n"
        f"وضعیت: {state}\n"
        f"📊 مصرف: {quota}\n"
        f"📅 انقضا: {ltr(_fmt_expiry(row['expiry_ms']))}\n"
        f"📱 IP Limit: {ip}\n"
        f"🛰 Inbound: <code>{esc(inb)}</code>\n"
        f"🔑 SubId: <code>{esc(row['sub_id'] or '—')}</code>"
        + (f"\n📝 {esc(row['comment'])}" if row["comment"] else "")
    )


async def set_client_enabled(xui: XUIClient, email: str, enabled: bool) -> dict:
    """Enable/disable a client through the Clients API."""
    return await xui.update_client(email, enable=bool(enabled))


async def set_client_quota(xui: XUIClient, email: str, total_gb: int) -> dict:
    return await xui.update_client(email, totalGB=bytes_from_gb(total_gb))


async def set_client_expiry_days(xui: XUIClient, email: str, days: int) -> dict:
    import time
    ms = int((time.time() + max(1, days) * 86400) * 1000)
    return await xui.update_client(email, expiryTime=ms)


async def reset_client_traffic(xui: XUIClient, email: str) -> dict:
    return await xui.reset_traffic(email)
