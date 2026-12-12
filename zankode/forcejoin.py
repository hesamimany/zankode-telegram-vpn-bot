# -*- coding: utf-8 -*-
"""Forced channel-join gate (multi-channel).

Users must be a member of **every** configured channel before using the shop.
Checks are cached briefly so that the per-message `access_ok()` gate does not
hit Telegram's rate limits.

Design notes:
- Admins always bypass the gate (see access_ok).
- The join prompt itself must be reachable *before* the gate, otherwise the
  user is trapped: they cannot press "I joined" because the callback is gated.
  `JOIN_CALLBACK` is therefore exempted in handlers/router.py.
- A private channel (numeric -100... id) requires the bot to be an
  administrator; a public @username works with a plain membership lookup.
- Membership lookups fail **open** (see is_member), but `validate_channels()`
  reports reachability and bot-admin status so the operator can fix problems
  instead of silently running with a gate that never blocks anyone.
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

# Separators accepted between channel entries in the setting.
_SEPARATORS = (",", ";", "\n")


def _split_entries(raw: str) -> list[str]:
    parts = [raw]
    for sep in _SEPARATORS:
        nxt: list[str] = []
        for p in parts:
            nxt.extend(p.split(sep))
        parts = nxt
    return [p.strip() for p in parts if p.strip()]


def force_join_channels() -> list[str]:
    """All configured channels, normalised, de-duplicated, order preserved."""
    raw = str(setting("force_join_channel", "") or "")
    out: list[str] = []
    for part in _split_entries(raw):
        norm = parse_channel(part)
        if norm and norm not in out:
            out.append(norm)
    return out[:10]


def force_join_enabled() -> bool:
    return bool(setting_on("force_join_enabled")) and bool(force_join_channels())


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


def join_url(channel: str = "") -> str:
    """Public join link. Empty for a private channel (no public link exists)."""
    ch = channel or (force_join_channels() or [""])[0]
    if not ch or ch.startswith("-"):
        return ""
    return "https://t.me/" + ch.lstrip("@")


def invalidate(uid: int | None = None) -> None:
    if uid is None:
        _member_cache.clear()
    else:
        _member_cache.pop(int(uid), None)


async def _status_of(bot, channel: str, uid: int) -> str | None:
    """Membership status string, or None when Telegram refused the lookup."""
    try:
        member = await bot.get_chat_member(chat_id=channel, user_id=int(uid))
        return str(getattr(member, "status", "") or "").lower()
    except TelegramError as exc:
        log.warning("force-join check failed for %s on %s: %s", uid, channel, exc)
        return None


async def is_member(bot, uid: int, *, use_cache: bool = True) -> bool:
    """True when `uid` is a member of **all** configured channels.

    Fails **open** per channel on a Telegram API error (bot not admin, channel
    deleted, network blip): locking every customer out because the bot lost
    channel admin rights is worse than briefly allowing access.
    """
    channels = force_join_channels()
    if not channels:
        return True

    now = time.monotonic()
    if use_cache:
        hit = _member_cache.get(int(uid))
        if hit and (now - hit[1]) < FORCE_JOIN_CACHE_SECONDS:
            return hit[0]

    ok = True
    for ch in channels:
        status = await _status_of(bot, ch, uid)
        if status is None:
            continue                      # fail open for this channel
        if status not in _MEMBER_STATES:
            ok = False
            break

    _member_cache[int(uid)] = (ok, now)
    return ok


async def missing_channels(bot, uid: int) -> list[str]:
    """Channels the user has not joined. Empty list means access is allowed."""
    missing: list[str] = []
    for ch in force_join_channels():
        status = await _status_of(bot, ch, uid)
        if status is None:
            continue
        if status not in _MEMBER_STATES:
            missing.append(ch)
    return missing


async def validate_channels(bot) -> list[dict]:
    """Operator check: per channel report reachability, bot membership and
    whether the bot is an administrator.

    `is_admin` is what makes membership lookups reliable for a private channel,
    and what allows the bot to read members at all. Returns a list of dicts:
    {channel, title, url, found, bot_status, is_admin, error}.
    """
    results: list[dict] = []
    me = None
    try:
        me = await bot.get_me()
    except TelegramError as exc:
        log.warning("validate_channels: get_me failed: %s", exc)

    for ch in force_join_channels():
        item = {
            "channel": ch,
            "title": "",
            "url": join_url(ch),
            "found": False,
            "bot_status": "",
            "is_admin": False,
            "error": "",
        }
        try:
            chat = await bot.get_chat(ch)
            item["found"] = True
            item["title"] = str(getattr(chat, "title", "") or "")
            username = getattr(chat, "username", None)
            if not item["url"] and username:
                item["url"] = "https://t.me/" + username
        except TelegramError as exc:
            item["error"] = str(exc)
            results.append(item)
            continue

        if me is not None:
            try:
                member = await bot.get_chat_member(ch, me.id)
                status = str(getattr(member, "status", "") or "").lower()
                item["bot_status"] = status
                item["is_admin"] = status in {"creator", "administrator"}
            except TelegramError as exc:
                item["error"] = str(exc)
        results.append(item)
    return results


def validate_report(rows: list[dict]) -> str:
    """Render validate_channels() output as an HTML admin report."""
    if not rows:
        return premium_html("📣 <b>بررسی کانال‌ها</b>\n\nهیچ کانالی تنظیم نشده است.")

    ok_all = True
    lines = ["📣 <b>بررسی کانال‌های عضویت اجباری</b>", ""]
    for r in rows:
        name = r["title"] or r["channel"]
        if not r["found"]:
            ok_all = False
            lines.append(f"❌ <b>{esc(name)}</b>\n   └ کانال پیدا نشد: {esc(r['error'])}")
            continue
        if r["is_admin"]:
            lines.append(f"✅ <b>{esc(name)}</b>\n   └ ربات ادمین است ({esc(r['bot_status'])})")
        else:
            ok_all = False
            status = r["bot_status"] or "عضو نیست"
            lines.append(
                f"⚠️ <b>{esc(name)}</b>\n"
                f"   └ ربات ادمین نیست (وضعیت: {esc(status)})\n"
                "   └ بررسی عضویت کاربران ممکن است کار نکند"
            )
        if r["error"]:
            lines.append(f"   └ خطا: {esc(r['error'])}")

    lines.append("")
    if ok_all:
        lines.append("✅ همه‌ی کانال‌ها آماده‌اند.")
    else:
        lines.append(
            "❗️ برای هر کانال، ربات را <b>ادمین</b> کنید تا بررسی عضویت کار کند."
        )
    return premium_html("\n".join(lines))


async def on_chat_member_update(update, context) -> None:
    """Real-time cache invalidation from Telegram `chat_member` updates.

    Without this, a user who leaves the channel keeps a cached "member" result
    until the TTL expires. The bot is an administrator in every gated channel,
    so Telegram delivers join/leave events and we can drop the entry at once.
    """
    cmu = getattr(update, "chat_member", None)
    if cmu is None:
        return
    # Telegram usernames are case-insensitive, and the stored setting keeps
    # whatever case the operator typed, so compare lowercased.
    channels = {c.lower() for c in force_join_channels()}
    chat = getattr(cmu, "chat", None)
    if channels and chat is not None:
        identifiers = set()
        username = getattr(chat, "username", None)
        if username:
            identifiers.add("@" + str(username).lower())
        if getattr(chat, "id", None) is not None:
            identifiers.add(str(chat.id))
        if not (identifiers & channels):
            return

    user = getattr(cmu, "new_chat_member", None)
    if user is None:
        user = getattr(cmu, "from_user", None)
    uid = getattr(getattr(user, "user", None), "id", None)
    if uid is None:
        uid = getattr(user, "id", None)
    if uid is not None:
        invalidate(int(uid))


def join_keyboard(channels: list[str] | None = None):
    channels = channels if channels is not None else force_join_channels()
    rows = []
    for ch in channels:
        url = join_url(ch)
        label = ch if ch.startswith("@") else "کانال اطلاع‌رسانی"
        if url:
            rows.append([InlineKeyboardButton(f"📣 عضویت در {label}", url=url)])
    rows.append([InlineKeyboardButton("✅ عضو شدم", callback_data=JOIN_CALLBACK)])
    return InlineKeyboardMarkup(rows)


def join_prompt_text(channels: list[str] | None = None) -> str:
    channels = channels if channels is not None else force_join_channels()
    if len(channels) == 1:
        ch = channels[0]
        shown = ch if ch.startswith("@") else "کانال اطلاع‌رسانی"
        body = f"برای استفاده از فروشگاه، ابتدا در کانال <b>{esc(shown)}</b> عضو شوید."
    else:
        lines = [f"• <b>{esc(c if c.startswith('@') else 'کانال اطلاع‌رسانی')}</b>" for c in channels]
        body = (
            "برای استفاده از فروشگاه، ابتدا در <b>همه‌ی</b> کانال‌های زیر عضو شوید:\n"
            + "\n".join(lines)
        )
    return premium_html(
        "🔐 <b>عضویت در کانال الزامی است</b>\n\n"
        f"{body}\n\n"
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
        missing = await missing_channels(bot, uid)
        try:
            await reply.reply_text(
                join_prompt_text(missing or None),
                parse_mode="HTML",
                reply_markup=join_keyboard(missing or None),
                disable_web_page_preview=True,
            )
        except TelegramError:
            pass
    return False
