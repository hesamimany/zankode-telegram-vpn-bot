# -*- coding: utf-8 -*-
"""Ticket reply delivery and SLA jobs, extracted from the services monolith."""

from __future__ import annotations

import asyncio

from ..config import *  # noqa: F401,F403
from ..utils import *  # noqa: F401,F403
from ..storage import *  # noqa: F401,F403
from ..ui import *  # noqa: F401,F403
from ..notify import (
    bot_of, notify_admins, resolution_detail, resolve_admin_alerts,
)
from ..roles import CAP_TICKETS

async def send_ticket_reply(
    context,
    tid: int,
    *,
    actor: Optional[int] = None,
    text: str = "",
    kind: str = "text",
    file_id: str = "",
    copy_from: Optional[tuple[int, int]] = None,
) -> bool:
    """Deliver one support answer and persist it on the ticket.

    The message is sent before it is stored: a ticket must never claim an answer
    the user did not receive. Media answers are copied, so an admin replying
    with a screenshot does not have to upload it a second time.
    """
    t = get_ticket(tid)
    if not t or str(t["status"]) != "open":
        return False
    if not copy_from and not str(text or "").strip():
        return False
    bot = bot_of(context)
    uid = int(t["user_id"])
    header = f"💬 <b>پاسخ پشتیبانی • تیکت #{tid}</b>"
    body_text = str(text or "").strip()
    try:
        if copy_from:
            # Media answer: header + caption travel with the copied media in a
            # single Telegram message, so a failed caption cannot leave an
            # orphan "پاسخ پشتیبانی" header behind.
            caption = header
            if body_text:
                caption += "\n" + esc(body_text[:900])
            await bot.copy_message(
                chat_id=uid, from_chat_id=copy_from[0], message_id=copy_from[1],
                caption=caption, parse_mode="HTML",
            )
        else:
            # Single HTML message: admin text is escaped so "<" or "&" cannot
            # break the message, and there is no half-delivered state.
            await bot.send_message(
                uid, premium_html(f"{header}\n\n{esc(body_text)}"), parse_mode="HTML"
            )
    except TelegramError:
        return False
    # The follow-up keyboard is best-effort: the answer itself was delivered,
    # so failing to attach the buttons must not make the admin send it twice.
    try:
        await bot.send_message(
            uid, "برای ادامه گفتگو یکی از گزینه‌های زیر 👇", reply_markup=ticket_reply_kb(tid)
        )
    except TelegramError:
        log.warning("ticket reply footer failed ticket=%s user=%s", tid, uid)
    add_ticket_message(
        tid, sender_id=actor, direction="out", kind=kind, body=text, file_id=file_id
    )
    mark_ticket_seen(tid, "admin")
    # Whoever answers takes the ticket: the header then names one owner instead
    # of everyone assuming somebody else is on it.
    if actor and not int(t["assigned_to"] or 0):
        assign_ticket(tid, int(actor))
    # resolve_admin_alerts already prints the actor line; extra carries the
    # details the other admins need (user, category/priority, reply excerpt).
    extra = resolution_detail(
        user=str(t["full_name"] or "—"),
        user_id=int(t["user_id"]),
        category=ticket_category_text(t),
        priority=ticket_priority_text(t),
        excerpt=body_text,
        media=kind if not body_text else "",
    )
    await resolve_admin_alerts(
        context, "ticket", tid,
        actor=actor,
        verdict=f"تیکت #{tid} پاسخ داده شد",
        extra=extra,
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("🎫 مشاهده تیکت", callback_data=f"a:ticket:{tid}")
        ]]),
    )
    return True


async def process_ticket_sla(bot) -> None:
    """Escalate unanswered tickets, nudge quiet ones and close abandoned ones.

    Called from the operations loop. Each ticket is touched once per state so a
    backlog produces one alert per ticket, not one every loop.
    """
    try:
        sla = to_int(setting("ticket_sla_minutes", "30"))
        if sla and sla > 0:
            for t in tickets_to_escalate(sla):
                tid = int(t["id"])
                await notify_admins(
                    bot,
                    CAP_TICKETS,
                    f"⏰ <b>تیکت بدون پاسخ #{tid}</b>\n"
                    f"👤 {esc(t['full_name'])}\n"
                    f"🏷 {ticket_category_text(t)} • ⚡ {ticket_priority_text(t)}\n"
                    f"🕒 ثبت: {esc(t['created_at'])}\n\n"
                    f"بیش از {sla} دقیقه بدون پاسخ مانده است.",
                    reply_markup=ticket_admin_notify_kb(tid),
                )
                mark_ticket_escalated(tid)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("ticket SLA escalation failed")

    try:
        days = to_int(setting("ticket_nudge_days", "3"))
        if days and days > 0:
            for t in tickets_to_nudge(days):
                tid = int(t["id"])
                try:
                    await bot.send_message(
                        int(t["user_id"]),
                        premium_html(
                            f"👋 <b>تیکت #{tid} هنوز باز است</b>\n\n"
                            "اگر مشکل باقی مانده پیام بدهید تا ادامه بدهیم؛ "
                            "اگر حل شده، تیکت را ببندید."
                        ),
                        parse_mode="HTML",
                        reply_markup=InlineKeyboardMarkup([[
                            InlineKeyboardButton("✍️ ادامه گفتگو", callback_data=f"u:tsend:{tid}"),
                            InlineKeyboardButton("✅ بستن", callback_data=f"u:tclose:{tid}"),
                        ]]),
                    )
                except TelegramError:
                    pass
                mark_ticket_nudged(tid)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("ticket idle nudge failed")

    try:
        days = to_int(setting("ticket_autoclose_days", "7"))
        if days and days > 0:
            for t in tickets_to_autoclose(days):
                tid = int(t["id"])
                if not close_ticket(tid, 0, reason=f"بسته‌شده خودکار پس از {days} روز"):
                    continue
                try:
                    await bot.send_message(
                        int(t["user_id"]),
                        premium_html(
                            f"⌛️ <b>تیکت #{tid} بسته شد</b>\n\n"
                            f"پس از {days} روز فعالیتی ثبت نشد. اگر موضوعی باقی مانده "
                            "می‌توانید بازش کنید یا امتیازتان را ثبت کنید."
                        ),
                        parse_mode="HTML",
                        reply_markup=ticket_csat_kb(tid),
                    )
                except TelegramError:
                    pass
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("ticket auto-close failed")
