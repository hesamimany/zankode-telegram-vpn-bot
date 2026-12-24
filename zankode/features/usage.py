# -*- coding: utf-8 -*-
"""Traffic usage alerts (80% / 100%) and purchasable extra quota add-ons."""

from __future__ import annotations

from typing import Optional

from ..config import *  # noqa: F401,F403
from ..settings_schema import setting_csv_ints, setting_int
from ..storage import (
    COMPLETED, audit, change_wallet, db, get_order, service_root_id,
    upsert_xui_service, xui_service_for_order,
)
from ..utils import esc, human_bytes, iran_now, money, now
from ..xui import XUIClient, XUIError, bytes_from_gb
from .wallet_ops import debit_wallet


def quota_addon_options() -> list[int]:
    return [int(x) for x in setting_csv_ints("quota_addon_options", "1,2,5") if int(x) > 0]


def quota_price_per_gb() -> int:
    return max(0, setting_int("quota_addon_price_per_gb", 20000))


def quota_cost(gb: int | float) -> int:
    return max(0, int(round(float(gb) * quota_price_per_gb())))


def _owner_uid_for(order_row) -> int:
    return int(order_row["service_owner_user_id"] or order_row["user_id"])


def _alerted_stages(order_id: int) -> set[str]:
    with db() as c:
        rows = c.execute(
            "SELECT stage FROM usage_alerts WHERE order_id=?", (int(order_id),)
        ).fetchall()
    return {str(r["stage"]) for r in rows}


def _mark_alert(order_id: int, stage: str) -> None:
    try:
        with db() as c:
            c.execute(
                "INSERT INTO usage_alerts(order_id,stage,created_at) VALUES(?,?,?) "
                "ON CONFLICT(order_id,stage) DO NOTHING",
                (int(order_id), str(stage), now()),
            )
    except Exception:
        log.warning("could not record usage alert %s/%s", order_id, stage, exc_info=True)


def reset_usage_alerts(order_id: int) -> None:
    with db() as c:
        c.execute("DELETE FROM usage_alerts WHERE order_id=?", (int(order_id),))


async def process_usage_alerts(bot) -> int:
    """Notify owners once at the configured threshold and once at 100%."""
    threshold = max(1, min(99, setting_int("usage_alert_percent", 80)))
    stages = [str(threshold), "100"]
    with db() as c:
        rows = c.execute(
            "SELECT xs.*,o.plan_title,o.service_owner_user_id,o.user_id AS order_user_id "
            "FROM xui_services xs JOIN orders o ON o.id=xs.order_id "
            "WHERE o.status=? AND COALESCE(xs.remote_status,'active')<>'deleted' "
            "AND xs.total_bytes>0",
            (COMPLETED,),
        ).fetchall()
    sent = 0
    for svc in rows:
        oid = int(svc["order_id"])
        used = int(svc["last_used_bytes"] or 0)
        total = int(svc["total_bytes"] or 0)
        if total <= 0:
            continue
        pct = min(100, int((used * 100) // total))
        done = _alerted_stages(oid)
        stage = None
        if pct >= 100 and "100" not in done:
            stage = "100"
        elif pct >= threshold and str(threshold) not in done:
            stage = str(threshold)
        if not stage:
            continue
        owner = int(svc["user_id"] or svc["service_owner_user_id"] or svc["order_user_id"])
        remaining = max(0, total - used)
        icon = "⛔" if stage == "100" else "⚠️"
        title = "حجم سرویس تمام شد" if stage == "100" else f"حجم سرویس به {threshold}٪ رسید"
        kb_rows = [[InlineKeyboardButton("💎 وضعیت سرویس", callback_data=f"u:xui:{oid}")]]
        if quota_price_per_gb() > 0 and quota_addon_options():
            kb_rows.insert(0, [InlineKeyboardButton("➕ خرید حجم اضافه", callback_data=f"u:quotaadd:{oid}", style="success")])
        try:
            await bot.send_message(
                owner,
                premium_html(
                    f"{icon} <b>{title}</b>\n\n"
                    f"📦 {esc(svc['plan_title'] or '')}\n"
                    f"📊 مصرف: <b>{human_bytes(used)}</b> از <b>{human_bytes(total)}</b>"
                    f" ({pct}٪)\n"
                    f"📥 باقی‌مانده: <b>{human_bytes(remaining)}</b>\n\n"
                    "اگر نیاز به حجم بیشتر داری می‌تونی از کیف پول حجم اضافه بخری."
                ),
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(kb_rows),
            )
        except TelegramError:
            log.warning("usage alert failed order=%s user=%s", oid, owner)
            continue
        _mark_alert(oid, stage)
        sent += 1
    return sent


def quota_addon_quote(uid: int, oid: int, gb: int) -> tuple[bool, str, int]:
    """Validate a quota add-on request; returns (ok, reason, price)."""
    oid = service_root_id(int(oid))
    o = get_order(oid)
    if not o or str(o["status"]) != COMPLETED:
        return False, "این سرویس فعال نیست.", 0
    if _owner_uid_for(o) != int(uid):
        return False, "این سرویس متعلق به شما نیست.", 0
    if int(o["is_gift"] or 0):
        return False, "برای سرویس هدیه امکان خرید حجم نیست.", 0
    svc = xui_service_for_order(oid)
    if not svc or str(svc["remote_status"] or "active") == "deleted":
        return False, "این سرویس 3X-UI قابل افزایش حجم نیست.", 0
    price_per = quota_price_per_gb()
    if price_per <= 0:
        return False, "خرید حجم اضافه فعلاً فعال نیست.", 0
    try:
        gb_val = int(gb)
    except (TypeError, ValueError):
        return False, "حجم معتبر نیست.", 0
    if gb_val <= 0 or gb_val > 10000:
        return False, "حجم معتبر نیست.", 0
    if gb_val not in quota_addon_options():
        return False, "این گزینه حجمی در دسترس نیست.", 0
    return True, "", quota_cost(gb_val)


async def purchase_quota_addon(uid: int, oid: int, gb: int) -> tuple[bool, str, int]:
    """Debit wallet, extend the 3X-UI client and reset usage alerts.

    Returns ``(ok, message, new_total_gb_or_0)``. A failed panel call refunds
    the wallet atomically, so the buyer never pays for an unapplied quota.
    """
    oid = service_root_id(int(oid))
    ok, reason, price = quota_addon_quote(uid, oid, gb)
    if not ok:
        return False, reason, 0
    gb = int(gb)
    paid, balance = debit_wallet(
        uid, price, "quota_addon",
        reference_type="order", reference_id=oid,
        note=f"خرید {gb} گیگ حجم اضافه برای سرویس #{oid}",
    )
    if not paid:
        return False, f"موجودی کیف پول کافی نیست؛ کمبود: {money(price - balance)}", 0
    svc = xui_service_for_order(oid)
    add_bytes = bytes_from_gb(gb)
    old_total = int(svc["total_bytes"] or 0)
    new_total = old_total + add_bytes
    xui = XUIClient()
    try:
        if not xui.configured:
            raise XUIError("تنظیمات 3X-UI کامل نیست")
        await xui.update_client(str(svc["client_email"]), totalGB=new_total)
    except Exception as exc:
        change_wallet(
            uid, price, "quota_addon_refund",
            reference_type="order", reference_id=oid,
            note=f"بازگشت وجه حجم اضافه سرویس #{oid}",
        )
        log.warning("quota addon failed order=%s: %s", oid, exc)
        return False, "افزایش حجم روی سرور انجام نشد؛ مبلغ به کیف پول برگشت.", 0
    try:
        with db() as c:
            c.execute(
                "UPDATE xui_services SET total_bytes=?,updated_at=? WHERE order_id=?",
                (new_total, now(), oid),
            )
            c.execute(
                "INSERT INTO quota_addons(order_id,user_id,gb,amount,created_at) VALUES(?,?,?,?,?)",
                (oid, int(uid), gb, price, now()),
            )
        reset_usage_alerts(oid)
        audit(uid, "quota_addon", f"order={oid};gb={gb};amount={price}")
    except Exception:
        log.exception("quota addon local update failed order=%s", oid)
    return True, f"{gb} گیگ به حجم سرویس اضافه شد.", new_total
