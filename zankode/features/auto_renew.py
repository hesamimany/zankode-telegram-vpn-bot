# -*- coding: utf-8 -*-
"""Opt-in auto-renew: extend a service from the wallet before it expires.

The user turns it on per service (`orders.auto_renew`). The operations loop
looks for services expiring within `auto_renew_hours`; when the wallet covers
the plan price it creates a renewal transaction, pays it atomically and runs
the normal fulfilment path. Otherwise the user is warned once (with a wallet
button) and the attempt is retried a few hours later, so a top-up still saves
the service before expiry.
"""

from __future__ import annotations

from types import SimpleNamespace

from ..config import *  # noqa: F401,F403
from ..settings_schema import setting_bool, setting_int
from ..storage import (
    COMPLETED, audit, db, get_order, get_plan, order_allows_renew,
    pending_renewal, service_root_id, wallet_balance,
)
from ..utils import db_dt, esc, iran_now, money, now, parse_db_dt
from .wallet_ops import create_wallet_paid_renewal

RETRY_HOURS = 6
LOW_BALANCE_NOTIFY_HOURS = 12


def auto_renew_enabled(oid: int) -> bool:
    o = get_order(int(oid))
    return bool(o and int(o["auto_renew"] or 0))


def toggle_auto_renew(oid: int, uid: int):
    """Flip auto-renew for one owned root service.

    Returns the new state (True/False), or None when the service cannot use
    auto-renew (not owned, gift, closed or renewal disabled).
    """
    o = get_order(int(oid))
    if not o:
        return None
    root = service_root_id(int(o["id"]))
    root_row = get_order(root) or o
    owner = int(root_row["service_owner_user_id"] or root_row["user_id"])
    if int(owner) != int(uid) or int(root_row["is_gift"] or 0):
        return None
    if str(root_row["status"]) != COMPLETED or not order_allows_renew(root_row):
        return None
    new_value = 0 if int(root_row["auto_renew"] or 0) else 1
    with db() as c:
        c.execute(
            "UPDATE orders SET auto_renew=?,updated_at=? WHERE id=?",
            (new_value, now(), root),
        )
    audit(uid, "autorenew_toggle", f"root={root};on={new_value}")
    return bool(new_value)


def due_auto_renewals(hours: int) -> list:
    now_dt = iran_now()
    cutoff = now_dt + timedelta(hours=max(1, int(hours)))
    # Do not resurrect a service that expired long ago: auto-renew is for the
    # window before expiry (and a short grace after), not for historical rows.
    floor = now_dt - timedelta(days=7)
    with db() as c:
        return c.execute(
            "SELECT * FROM orders WHERE status=? AND COALESCE(auto_renew,0)=1 "
            "AND id=COALESCE(service_root_order_id,id) AND COALESCE(is_gift,0)=0 "
            "AND expires_at IS NOT NULL AND expires_at<=? AND expires_at>=? "
            "AND COALESCE(no_expiry_snapshot,0)=0",
            (COMPLETED, db_dt(cutoff), db_dt(floor)),
        ).fetchall()


async def process_auto_renewals(bot_or_context) -> int:
    """Renew due services from the wallet. Returns the number renewed."""
    if not setting_bool("auto_renew_enabled"):
        return 0
    from ..services import fulfill_approved_order
    bot = bot_or_context if hasattr(bot_or_context, "send_message") else bot_or_context.bot
    context = SimpleNamespace(bot=bot)
    hours = setting_int("auto_renew_hours", 24)
    renewed = 0
    for o in due_auto_renewals(hours):
        root_id = int(o["id"])
        owner_uid = int(o["service_owner_user_id"] or o["user_id"])
        if pending_renewal(owner_uid, root_id):
            continue
        attempt = parse_db_dt(o["auto_renew_attempt_at"])
        elapsed = (iran_now() - attempt).total_seconds() if attempt else None
        if elapsed is not None and elapsed < RETRY_HOURS * 3600:
            continue
        plan = get_plan(int(o["plan_id"])) if o["plan_id"] else None
        if not plan or not int(plan["is_active"] or 0) or not order_allows_renew(o):
            continue
        price = int(plan["price"])
        balance = wallet_balance(owner_uid)
        stamp = now()
        with db() as c:
            c.execute(
                "UPDATE orders SET auto_renew_attempt_at=?,updated_at=? WHERE id=?",
                (stamp, stamp, root_id),
            )
        if balance < price:
            # Warn once per notification window; retries still happen every
            # RETRY_HOURS so a top-up before expiry can still save the service.
            if elapsed is None or elapsed >= LOW_BALANCE_NOTIFY_HOURS * 3600:
                try:
                    await bot.send_message(
                        owner_uid,
                        premium_html(
                            f"🔁 <b>تمدید خودکار سرویس #{root_id}</b>\n\n"
                            f"💎 {esc(o['plan_title'])}\n"
                            f"💰 مبلغ تمدید: <b>{money(price)}</b>\n"
                            f"💳 موجودی کیف پول: <b>{money(balance)}</b>\n"
                            f"⚠️ کمبود: <b>{money(price - balance)}</b>\n\n"
                            "برای تمدید خودکار، کیف پولت را شارژ کن."
                        ),
                        parse_mode="HTML",
                        reply_markup=InlineKeyboardMarkup([
                            [InlineKeyboardButton("➕ شارژ کیف پول", callback_data="u:wtopupmenu", style="primary")],
                            [InlineKeyboardButton("⚙️ غیرفعال‌کردن تمدید خودکار", callback_data=f"u:autorenew:{root_id}")],
                        ]),
                    )
                except TelegramError:
                    pass
            continue
        oid, paid, new_balance = create_wallet_paid_renewal(
            owner_uid, plan, root_id,
            tx_type="auto_renew", note=f"تمدید خودکار سرویس #{root_id}",
        )
        if not paid or oid is None:
            continue
        oid = int(oid)
        renewed += 1
        # Inventory/manual renewals deliver a new credential as a new root;
        # move the auto-renew flag to it so the old root is not renewed twice.
        if str(o["provision_mode_snapshot"] or "") != "xui":
            with db() as c:
                c.execute("UPDATE orders SET auto_renew=0 WHERE id=?", (root_id,))
                c.execute("UPDATE orders SET auto_renew=1 WHERE id=?", (int(oid),))
        audit(None, "auto_renew", f"root={root_id};order={oid};amount={price}")
        delivered = False
        try:
            delivered = await fulfill_approved_order(context, oid, actor="auto_renew")
        except Exception:
            log.exception("auto-renew delivery failed root=%s order=%s", root_id, oid)
        try:
            await bot.send_message(
                owner_uid,
                premium_html(
                    f"🔁 <b>تمدید خودکار انجام شد</b>\n\n"
                    f"💎 {esc(o['plan_title'])}\n"
                    f"🧾 سفارش جدید: <code>#{oid}</code>\n"
                    f"💳 موجودی جدید: <b>{money(wallet_balance(owner_uid))}</b>\n"
                    + ("⚡ سرویس تحویل شد." if delivered else "📦 سفارش برای تحویل ثبت شد.")
                ),
                parse_mode="HTML",
            )
        except TelegramError:
            pass
    return renewed
