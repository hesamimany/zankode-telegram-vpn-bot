# -*- coding: utf-8 -*-
"""Global new-user flood guard for ``/start``.

A raid (thousands of fresh accounts in a minute) costs database writes,
Telegram calls and admin attention. ``flood_new_user_per_min`` is a process-wide
allowance of *first-contact* starts per minute (0 = off, the default): once the
window is full, unknown users are asked to retry instead of being created, while
admins and existing users are untouched. The owner gets one alert per spike.
"""

from __future__ import annotations

import time
from collections import deque
from typing import Deque, Optional

ATTEMPTS: Deque[float] = deque()
WINDOW_SECONDS = 60.0
ALERT_COOLDOWN_SECONDS = 600.0


def _threshold() -> int:
    try:
        from ..settings_schema import setting_int

        return max(0, setting_int("flood_new_user_per_min", 0))
    except Exception:
        return 0


def _prune(now_ts: float) -> None:
    while ATTEMPTS and now_ts - ATTEMPTS[0] > WINDOW_SECONDS:
        ATTEMPTS.popleft()


def note_new_user(now_ts: Optional[float] = None) -> tuple[bool, int]:
    """Record one first-contact attempt; returns ``(allowed, attempts_last_minute)``."""
    limit = _threshold()
    ts = time.time() if now_ts is None else float(now_ts)
    _prune(ts)
    ATTEMPTS.append(ts)
    count = len(ATTEMPTS)
    if limit <= 0 or count <= limit:
        return True, count
    return False, count


def reset() -> None:
    """Test hook: forget the current window."""
    ATTEMPTS.clear()


async def alert_owner_once(bot, count: int) -> bool:
    """Tell the owner about the spike at most once per cooldown."""
    try:
        from ..config import ADMIN_USER_ID, InlineKeyboardMarkup, InlineKeyboardButton, premium_html
        from ..storage import set_setting, setting
        from ..utils import now

        if not ADMIN_USER_ID:
            return False
        last = float(str(setting("flood_alerted_at", "") or 0) or 0)
        current = time.time()
        if last and current - last < ALERT_COOLDOWN_SECONDS:
            return False
        await bot.send_message(
            ADMIN_USER_ID,
            premium_html(
                "🚨 <b>ترافیک ورودی مشکوک</b>\n\n"
                f"👥 تلاش ثبت‌نام در یک دقیقه: <b>{int(count)}</b>\n"
                f"🛡 سقف مجاز: <b>{_threshold()}</b> در دقیقه\n\n"
                "کاربران جدید موقتاً با پیام «چند لحظه بعد تلاش کن» متوقف شده‌اند.\n"
                "اگر این ترافیک واقعی است، سقف را در تنظیمات بالا ببر."
            ),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🧪 تعمیرات", callback_data="a:set:maint")],
            ]),
        )
        set_setting("flood_alerted_at", str(int(current)))
        return True
    except Exception:
        return False
