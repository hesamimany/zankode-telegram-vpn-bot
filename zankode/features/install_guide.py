# -*- coding: utf-8 -*-
"""Per-platform connection guide ("what app do I install?").

Text-only on purpose: the guides have to stay editable from the admin panel and
fit inside one Telegram message. Each platform has a built-in Persian default
and an optional override stored in ``install_guide_<platform>``, so an operator
can rewrite the steps without a release.
"""

from __future__ import annotations

from typing import Optional

PLATFORMS: tuple[str, ...] = ("android", "ios", "windows")

PLATFORM_LABELS: dict[str, str] = {
    "android": "🤖 اندروید",
    "ios": "🍎 iOS",
    "windows": "🪟 ویندوز",
}

DEFAULT_GUIDES: dict[str, str] = {
    "android": (
        "🤖 <b>راه‌نمای اندروید</b>\n\n"
        "۱. برنامه <b>v2rayNG</b> یا <b>Hiddify</b> را از پلی‌استور یا گیت‌هاب رسمی نصب کن.\n"
        "۲. از صفحه‌ی سفارش، «📡 لینک اشتراک» را کپی کن.\n"
        "۳. در برنامه گزینه‌ی ➕ (Add) → «Import config from clipboard» یا «Add profile from link» را بزن.\n"
        "۴. پروفایل را انتخاب کن و کلید اتصال را روشن کن.\n\n"
        "اگر لینک را داری، می‌توانی «🔳 QR اشتراک» را هم از داخل برنامه اسکن کنی."
    ),
    "ios": (
        "🍎 <b>راه‌نمای iOS</b>\n\n"
        "۱. برنامه <b>Streisand</b> یا <b>V2Box</b> را از App Store نصب کن.\n"
        "۲. از صفحه‌ی سفارش، «📡 لینک اشتراک» را کپی کن.\n"
        "۳. در برنامه: ➕ → «Add from clipboard».\n"
        "۴. پروفایل ساخته‌شده را انتخاب و اتصال را روشن کن.\n\n"
        "برای اسکن QR، از دوربین گوشی استفاده کن."
    ),
    "windows": (
        "🪟 <b>راه‌نمای ویندوز</b>\n\n"
        "۱. برنامه <b>v2rayN</b> را از گیت‌هاب رسمی دانلود و اجرا کن.\n"
        "۲. از صفحه‌ی سفارش، «📡 لینک اشتراک» را کپی کن.\n"
        "۳. در v2rayN: «Servers» → «Import subscription from clipboard».\n"
        "۴. سرور را انتخاب کن و «Set as active server» → اتصال را روشن کن.\n\n"
        "اگر ویندوزت ARM است، نسخه‌ی ARM را دانلود کن."
    ),
}


def normalize_platform(value: Optional[str]) -> str:
    code = str(value or "").strip().lower()
    return code if code in PLATFORMS else ""


def guide_text(platform: str) -> str:
    """Guide body for one platform, override first, built-in default second."""
    code = normalize_platform(platform)
    if not code:
        return ""
    try:
        from ..storage import setting

        override = str(setting(f"install_guide_{code}", "") or "").strip()
    except Exception:
        override = ""
    return override or DEFAULT_GUIDES[code]


def hub_text() -> str:
    return (
        "📲 <b>راه‌نمای اتصال</b>\n\n"
        "سیستم‌عامل گوشی یا کامپیوترت را انتخاب کن تا مراحل نصب و افزودن سرویس را ببینی.\n"
        "اگر لینک اشتراک را نگه داشته‌ای، بعد از انتخاب برنامه فقط کافی است آن را Import کنی."
    )
