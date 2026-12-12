# -*- coding: utf-8 -*-
"""Forced channel-join gate.

Users must be a member of the configured channel before using the shop. The
check is a single `getChatMember` call per user, cached briefly so that the
per-message `access_ok()` gate does not hit Telegram's rate limits.

Design notes:
- Admins always bypass the gate (see access_ok).
- The join prompt itself must be reachable *before* the gate, otherwise the
  user is trapped: they cannot press "I joined" because the callback is gated.
  `JOIN_CALLBACK` is therefore exempted in handlers/router.py.
- A private channel (numeric -100... id) requires the bot to be an
  administrator; a public @username works with a plain membership lookup.
"""

import time

from telegram.error import TelegramError

from .config import *
from .utils import *
from .storage import setting, setting_on
from .ui import premium_html

JOIN_CALLBACK = "u:joincheck"

# uid -> (is_member: bool, checked_at: float)
_member_cache: dict[int, tuple[bool, float]] = {}

_MEMBER_STATES = {"creator", "administrator", "member"}


def force_join_channel() -> str:
    """Normalised channel reference, or '' when force-join is not configured."""
    return str(setting("force_join_channel", "") or "").strip()


def force_join_enabled() -> bool:
    return bool(setting_on("force_join_enabled")) and bool(force_join_channel())


def parse_channel(value: str) -> str:
    """Accept @name, name, t.me/name, https://t.me/name or a numeric -100... id."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    if raw.startswith("-") and raw[1:].isdigit():
        return raw
    for prefix in ("https://", "http://"):
        if raw.lower().startswith(prefix):
            raw = raw[len(prefix):]
    for prefix in ("t.me/", "telegram.me/", "www.t.me/"):
        if raw.lower().startswith(prefix):
            raw = raw[len(prefix):]
    raw = raw.split("?", 1)[0].split("/", 1)[0].strip()
    if not raw:
        return ""
    return raw if raw.startswith("@") else "@" + raw


def join_url() -> str:
    """Public join link. Empty for a private channel (no public link exists)."""
    ch = force_join_channel()
    if not ch or ch.startswith("-"):
        return ""
    return "https://t.me/" + ch.lstrip("@")


def invalidate(uid: int | None = None) -> None:
    if uid is None:
        _member_cache.clear()
    else:
        _member_cache.pop(int(uid), None)


async def is_member(bot, uid: int, *, use_cache: bool = True) -> bool:
    """True when `uid` is a member of the configured channel.

    Fails **open** on a Telegram API error (bot not admin, channel deleted,
    network blip): locking every customer out because the bot lost channel
    admin rights is worse than briefly allowing access.
    """
    ch = force_join_channel()
    if not ch:
        return True

    now = time.monotonic()
    if use_cache:
        hit = _member_cache.get(int(uid))
        if hit and (now - hit[1]) < FORCE_JOIN_CACHE_SECONDS:
            return hit[0]

    try:
        member = await bot.get_chat_member(chat_id=ch, user_id=int(uid))
        status = str(getattr(member, "status", "") or "").lower()
        ok = status in _MEMBER_STATES
    except TelegramError as exc:
        log.warning("force-join check failed for %s: %s", uid, exc)
        ok = True

    _member_cache[int(uid)] = (ok, now)
    return ok


def join_keyboard():
    rows = []
    url = join_url()
    if url:
        rows.append([InlineKeyboardButton("📣 عضویت در کانال", url=url)])
    rows.append([InlineKeyboardButton("✅ عضو شدم", callback_data=JOIN_CALLBACK)])
    return InlineKeyboardMarkup(rows)


def join_prompt_text() -> str:
    ch = force_join_channel()
    shown = ch if ch.startswith("@") else "کانال اطلاع‌رسانی"
    return premium_html(
        "🔐 <b>عضویت در کانال الزامی است</b>\n\n"
        f"برای استفاده از فروشگاه، ابتدا در کانال <b>{esc(shown)}</b> عضو شوید.\n\n"
        "پس از عضویت، دکمه‌ی «✅ عضو شدم» را بزنید."
    )


async def require_join(bot, uid: int, *, reply=None) -> bool:
    """Return True when access may proceed; otherwise send the join prompt."""
    if not force_join_enabled():
        return True
    if is_admin(uid):
        return True
    if await is_member(bot, uid):
        return True
    if reply is not None:
        try:
            await reply.reply_text(
                join_prompt_text(),
                parse_mode="HTML",
                reply_markup=join_keyboard(),
                disable_web_page_preview=True,
            )
        except TelegramError:
            pass
    return False
