# -*- coding: utf-8 -*-
"""Fan-out of admin notifications to every role that can act on them.

The bot used to send every admin message to ``ADMIN_USER_ID``. That works for a
single admin and dead-ends for everyone else: a granted support user presses
"ثبت یادداشت", the prompt is delivered to the owner's chat, and the staged
action times out. Route by capability instead — the same map that gates the
panel decides who receives the work item.
"""

from __future__ import annotations

from typing import Optional

from telegram import Bot
from telegram.error import TelegramError

from .config import premium_html
from .roles import admin_ids_with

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

async def notify_admins(
    context,
    capability: str,
    text: str,
    reply_markup=None,
    parse_mode: str = "HTML",
) -> int:
    """Send a text notification to every admin whose role grants `capability`.

    Returns the number of chats the message reached. A failing chat never stops
    the loop — one blocked admin must not swallow the alert for the others.
    """
    body = premium_html(text) if parse_mode == "HTML" else text
    sent = 0
    for uid in admin_ids_with(capability):
        try:
            await _bot_of(context).send_message(
                uid, body, parse_mode=parse_mode, reply_markup=reply_markup
            )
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
                await _bot_of(context).send_message(
                    uid, body, parse_mode="HTML", reply_markup=reply_markup
                )
            await _bot_of(context).copy_message(
                chat_id=uid, from_chat_id=from_chat_id, message_id=message_id
            )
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
) -> int:
    """Photo variant of :func:`notify_admins` for receipt review screens."""
    body = premium_html(caption) if parse_mode == "HTML" else caption
    sent = 0
    for uid in admin_ids_with(capability):
        try:
            await _bot_of(context).send_photo(
                uid,
                file_id,
                caption=body or None,
                parse_mode=parse_mode,
                reply_markup=reply_markup,
            )
            sent += 1
        except TelegramError:
            continue
    return sent
