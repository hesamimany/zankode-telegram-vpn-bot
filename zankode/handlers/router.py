# -*- coding: utf-8 -*-
"""Callback-query router that delegates user and admin namespaces."""

from ..config import *
from ..utils import is_admin
from ..roles import can, capability_for
from ..storage import audit, blocked, clear_action, setting_on, upsert_user
from ..ui import rate_limit
from ..services import answer
from ..forcejoin import JOIN_CALLBACK, force_join_enabled, is_member, require_join
from .user import user_callback
from .admin import admin_callback

async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    CORRELATION_ID.set(f"cb{getattr(update, 'update_id', '-')}")
    q = update.callback_query
    if not q:
        return
    if q.message and q.message.chat.type != "private":
        await answer(q, "🔒 این دکمه فقط در چت خصوصی ربات کار می‌کند.", True)
        return
    upsert_user(q.from_user)
    if rate_limit(context, q.from_user.id, "cb", CB_COOLDOWN):
        await answer(q, "کمی آهسته‌تر 🙂")
        return
    data = q.data or ""

    # The block check covers both namespaces: an admin who was revoked and
    # blocked must not keep panel access through the `a:` branch below.
    if blocked(q.from_user.id):
        await answer(q, "⛔ دسترسی شما مسدود شده.", True)
        return

    if data.startswith("a:"):
        if not is_admin(q.from_user.id):
            await answer(q, "⛔ دسترسی ندارید.", True)
            return
        # One capability gate for the whole admin namespace. An unmapped prefix
        # is denied rather than allowed, so a new branch cannot leak access.
        if not can(q.from_user.id, data):
            audit(
                q.from_user.id,
                "admin_deny",
                f"{capability_for(data) or 'unmapped'}:{data[:60]}",
            )
            await answer(q, "⛔ برای این بخش دسترسی ندارید.", True)
            return
        await answer(q)
        # A new admin button press abandons any unfinished text prompt (price
        # edit, add product, stock add…). Without this, pressing a back button
        # leaves the old prompt armed and the next message triggers it.
        clear_action(q.from_user.id)
        await admin_callback(q, context, data)
        return

    # The forced-join prompt must stay reachable before the join gate itself,
    # otherwise a non-member can never press "I joined".
    if data == JOIN_CALLBACK:
        await answer(q)
        await user_callback(q, context, data)
        return
    if setting_on("maintenance") and not is_admin(q.from_user.id):
        await answer(q, "🛠 حالت تعمیرات فعاله.", True)
        return
    if (
        force_join_enabled()
        and not is_admin(q.from_user.id)
        and not await is_member(context.bot, q.from_user.id)
    ):
        await require_join(context.bot, q.from_user.id, reply=q.message)
        return

    await answer(q)
    await user_callback(q, context, data)

