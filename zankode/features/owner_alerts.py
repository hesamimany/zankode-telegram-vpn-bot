# -*- coding: utf-8 -*-
"""Owner alerts for unhealthy conditions (one message per condition per day).

The bot is healthy when nothing happens, which is exactly when a silent failure
is hardest to notice: a dead operations loop, a spike of handled errors, a failed
scheduled backup. This pass turns those into Telegram messages to the owner,
deduplicated per day so a persistent problem does not turn into spam.
"""

from __future__ import annotations

from typing import Any

from ..config import *  # noqa: F401,F403
from ..settings_schema import setting_int
from ..storage import set_setting, setting
from ..utils import iran_now

ALERT_KINDS = ("heartbeat", "errors", "backup")
DEFAULT_ERROR_SPIKE = 10


def _day_key(kind: str) -> str:
    return f"owner_alert_{kind}_day"


def already_alerted(kind: str, today: str) -> bool:
    return str(setting(_day_key(kind), "") or "") == today


def _mark_alerted(kind: str, today: str) -> None:
    set_setting(_day_key(kind), today)


def check_heartbeat(now_dt=None) -> str:
    """Alert text when the operations loop heartbeat is stale, else ""."""
    from .observability import heartbeat_age_seconds

    age = heartbeat_age_seconds()
    if age is None:
        return ""
    limit = 2 * OPERATIONS_CHECK_SECONDS + 600
    if age <= limit:
        return ""
    return (
        "💔 <b>ضربان ربات قدیمی است</b>\n\n"
        f"🕘 آخرین ضربان: <b>{int(age)}</b> ثانیه پیش (سقف {int(limit)})\n"
        "حلقه‌ی عملیات/تمدید/گزارش‌ها ممکن است متوقف شده باشد؛ لاگ‌ها را ببین."
    )


def check_error_spike() -> str:
    """Alert text when handled errors grew past the threshold since last pass."""
    from .observability import error_counts

    total = int(error_counts().get("total", 0))
    try:
        baseline = int(str(setting("owner_alert_error_baseline", "0") or 0) or 0)
    except ValueError:
        baseline = 0
    delta = total - baseline
    threshold = max(1, setting_int("owner_alert_error_spike", DEFAULT_ERROR_SPIKE))
    if delta < threshold:
        return ""
    return (
        "🚨 <b>افزایش خطاهای مدیریت‌شده</b>\n\n"
        f"📈 در این بازه: <b>{delta}</b> خطا (سقف {threshold})\n"
        f"🧮 مجموع از زمان اجرا: <b>{total}</b>\n"
        "برای بررسی، لاگ‌ها یا صفحه‌ی وضعیت سیستم را ببین."
    )


def check_backup_failure() -> str:
    """Alert text when the last scheduled backup run failed."""
    try:
        from .backup import latest_backup_run

        row = latest_backup_run()
    except Exception:
        return ""
    if not row:
        return ""
    if str(row["status"] or "").lower() in {"ok", "success"}:
        return ""
    return (
        "💾 <b>آخرین بکاپ ناموفق بود</b>\n\n"
        f"🧾 فایل: <b>{str(row['filename'] or '—')[:60]}</b>\n"
        f"🧩 وضعیت: <b>{str(row['status'] or '')}</b> • {str(row['detail'] or '—')[:120]}\n"
        "فضای دیسک و متغیرهای پشتیبان‌گیری را بررسی کن."
    )


async def process_owner_alerts(bot, now_dt=None) -> int:
    """Run every check; send at most one message per kind per day."""
    sent = 0
    today = (now_dt or iran_now()).strftime("%Y-%m-%d")
    try:
        from ..config import ADMIN_USER_ID, premium_html
        from .observability import error_counts
    except Exception:
        return 0
    if not ADMIN_USER_ID:
        return 0
    checks: list[tuple[str, Any]] = [
        ("heartbeat", check_heartbeat),
        ("errors", check_error_spike),
        ("backup", check_backup_failure),
    ]
    for kind, fn in checks:
        try:
            text = fn()
        except Exception:
            text = ""
        if not text or already_alerted(kind, today):
            continue
        try:
            await bot.send_message(ADMIN_USER_ID, premium_html(text), parse_mode="HTML")
        except Exception:
            continue
        _mark_alerted(kind, today)
        sent += 1
    # The error baseline advances every pass so the next delta measures a window.
    try:
        set_setting("owner_alert_error_baseline", str(int(error_counts().get("total", 0))))
    except Exception:
        pass
    return sent
