# -*- coding: utf-8 -*-
"""Fan-out of admin notifications to every role that can act on them.

The bot used to send every admin message to ``ADMIN_USER_ID``. That works for a
single admin and dead-ends for everyone else: a granted support user presses
"ثبت یادداشت", the prompt is delivered to the owner's chat, and the staged
action times out. Route by capability instead — the same map that gates the
panel decides who receives the work item.
"""

from __future__ import annotations

import logging
from typing import Optional

from telegram import Bot
from telegram.error import TelegramError

from .config import premium_html
from .roles import admin_ids_with
from .storage import (
    admin_alert_resolution, get_user, mark_admin_alerts_resolved,
    record_admin_alert, unresolved_admin_alerts,
)
from .utils import now

log = logging.getLogger("zankode-vpn")

def bot_of(context_or_bot):
    """Accept a PTB context or a bare Bot; background jobs only have the Bot.

    ``getattr(x, "bot", x)`` is not enough: PTB 22 exposes ``Bot.bot`` as the
    bot's own ``User``, so a bare Bot came back as a User and every
    ``send_message`` raised "got multiple values for argument 'parse_mode'".
    """
    if isinstance(context_or_bot, Bot):
        return context_or_bot
    return getattr(context_or_bot, "bot", context_or_bot)

_bot_of = bot_of        # kept for the existing private call sites

def _remember_alert(kind: str, entity_id: Optional[int], uid: int, message) -> None:
    """Store where one admin's copy of a work card landed."""
    if not kind or entity_id is None or message is None:
        return
    message_id = getattr(message, "message_id", None)
    if not message_id:
        return
    chat = getattr(message, "chat", None)
    try:
        record_admin_alert(
            kind, int(entity_id), int(uid),
            int(getattr(chat, "id", uid) or uid), int(message_id),
            1 if getattr(message, "photo", None) else 0,
        )
    except Exception:                 # never let bookkeeping break an alert
        log.warning("could not record admin alert %s#%s", kind, entity_id, exc_info=True)

def admin_actor_label(uid: Optional[int]) -> str:
    """Who did it, and when — for the resolution line and stale-button answers."""
    if not uid:
        return f"سیستم • {now()[11:16]}"
    try:
        user = get_user(int(uid))
    except Exception:
        user = None
    name = (user["full_name"] if user else "") or f"#{uid}"
    return f"{esc_label(name)} • {now()[11:16]}"

def esc_label(value: str) -> str:
    return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

def resolution_detail(
    *,
    user: Optional[str] = None,
    user_id: Optional[int] = None,
    category: str = "",
    priority: str = "",
    amount: Optional[int] = None,
    reason: str = "",
    excerpt: str = "",
    media: str = "",
) -> str:
    """One shared format for the detail lines under a resolution notice.

    Every work item (receipt, top-up, ticket) adds context below the actor
    line. Formatting it here keeps the same fields in the same order and — the
    bug this replaces — makes it impossible to pass the actor line twice.
    """
    lines: list[str] = []
    if user is not None or user_id is not None:
        who = esc_label(user or "—")
        if user_id is not None:
            who += f" • 🆔 <code>{int(user_id)}</code>"
        lines.append(f"🧑 کاربر: {who}")
    if category or priority:
        parts = [p for p in (category, priority) if p]
        lines.append("🏷 " + " • ".join(esc_label(p) for p in parts))
    if amount is not None:
        lines.append(f"💰 مبلغ: {int(amount):,} تومان")
    if reason:
        lines.append(f"📝 {esc_label(str(reason)[:120])}")
    text = " ".join(str(excerpt or "").split())
    if text:
        lines.append(f"💬 «{esc_label(text[:80])}»")
    elif media == "photo":
        lines.append("💬 پاسخ: 📷 عکس")
    elif media == "file":
        lines.append("💬 پاسخ: 📎 فایل")
    return "\n".join(lines)


async def resolve_admin_alerts(
    context_or_bot,
    kind: str,
    entity_id: int,
    *,
    actor: Optional[int] = None,
    verdict: str = "",
    extra: str = "",
    reply_markup=None,
) -> int:
    """Retire every admin copy of one work item and tell the others who acted.

    Telegram does not hand back an edited message's old text, so the card keeps
    its body: its inline keyboard is removed (a stale ✅ can no longer be
    pressed) and one short line says what happened and by whom. The pressing
    admin is skipped — they already know. ``reply_markup`` lets the notice carry
    a deep link back to the handled item (e.g. the ticket).
    """
    rows = unresolved_admin_alerts(kind, entity_id)
    if not rows:
        return 0
    bot = bot_of(context_or_bot)
    retired = []
    for row in rows:
        try:
            await bot.edit_message_reply_markup(
                chat_id=int(row["chat_id"]), message_id=int(row["message_id"]),
                reply_markup=None,
            )
        except TelegramError:
            pass                     # deleted message / too old: the row still retires
        retired.append(int(row["id"]))
    mark_admin_alerts_resolved(retired, actor)

    line = (
        "🔔 <b>رسیدگی شد</b>"
        if not verdict else
        f"🔔 <b>{verdict}</b>"
    )
    body = f"{line}\n👤 {admin_actor_label(actor)}"
    if extra:
        body += f"\n{extra}"
    for row in rows:
        if actor and int(row["admin_id"]) == int(actor):
            continue
        try:
            await bot.send_message(
                int(row["admin_id"]), premium_html(body), parse_mode="HTML",
                reply_markup=reply_markup,
            )
        except TelegramError:
            continue
    return len(rows)

def stale_alert_text(kind: str, entity_id: int) -> str:
    """Answer for a press on a card somebody else already resolved."""
    row = admin_alert_resolution(kind, entity_id)
    if not row:
        return ""
    who = admin_actor_label(row["resolved_by"])
    return f"این مورد قبلاً بررسی شده است.\n👤 {who}"

async def notify_admins(
    context,
    capability: str,
    text: str,
    reply_markup=None,
    parse_mode: str = "HTML",
    kind: str = "",
    entity_id: Optional[int] = None,
) -> int:
    """Send a text notification to every admin whose role grants `capability`.

    Returns the number of chats the message reached. A failing chat never stops
    the loop — one blocked admin must not swallow the alert for the others.

    Pass `kind` + `entity_id` for a card somebody has to act on (receipt, ticket,
    top-up…): the delivered message ids are stored so `resolve_admin_alerts()`
    can retire the copies in every other admin's chat.
    """
    body = premium_html(text) if parse_mode == "HTML" else text
    sent = 0
    for uid in admin_ids_with(capability):
        try:
            message = await _bot_of(context).send_message(
                uid, body, parse_mode=parse_mode, reply_markup=reply_markup
            )
            _remember_alert(kind, entity_id, uid, message)
            sent += 1
        except TelegramError:
            continue
    return sent

async def notify_admins_copy(
    context,
    capability: str,
    from_chat_id: int,
    message_id: int,
    text: str = "",
    reply_markup=None,
    kind: str = "",
    entity_id: Optional[int] = None,
) -> int:
    """Forward a user's message to every holder of `capability`.

    Used for support tickets: the media must reach whoever can reply, not only
    the configured owner.
    """
    body = premium_html(text) if text else ""
    sent = 0
    for uid in admin_ids_with(capability):
        try:
            if body:
                note = await _bot_of(context).send_message(
                    uid, body, parse_mode="HTML", reply_markup=reply_markup
                )
                _remember_alert(kind, entity_id, uid, note)
            copied = await _bot_of(context).copy_message(
                chat_id=uid, from_chat_id=from_chat_id, message_id=message_id
            )
            _remember_alert(kind, entity_id, uid, copied)
            sent += 1
        except TelegramError:
            continue
    return sent

async def notify_admins_photo(
    context,
    capability: str,
    file_id: str,
    caption: str = "",
    reply_markup=None,
    parse_mode: str = "HTML",
    kind: str = "",
    entity_id: Optional[int] = None,
) -> int:
    """Photo variant of :func:`notify_admins` for receipt review screens."""
    body = premium_html(caption) if parse_mode == "HTML" else caption
    sent = 0
    for uid in admin_ids_with(capability):
        try:
            message = await _bot_of(context).send_photo(
                uid,
                file_id,
                caption=body or None,
                parse_mode=parse_mode,
                reply_markup=reply_markup,
            )
            _remember_alert(kind, entity_id, uid, message)
            sent += 1
        except TelegramError:
            continue
    return sent
