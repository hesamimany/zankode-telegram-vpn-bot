# -*- coding: utf-8 -*-
"""Persian digest bullets, keyed by version.

``CHANGELOG.md`` stays English (it is the single source of truth for released
changes), but the owner and most admins read Persian. When the recipient's
language is ``fa`` the notifier shows these lines instead of the parsed
English bullets. Add an entry here with every release that should read well in
Persian; a version without an entry simply falls back to the changelog bullets
so a release is never blocked on translation.
"""

from __future__ import annotations

PERSIAN_NOTES: dict[str, list[str]] = {
    "2.2.3": [
        "پیام «تغییرات نسخه» برای هر مدیر به زبان خودش ارسال می‌شود (فارسی یا انگلیسی).",
        "متن فارسی تغییرات هم اضافه شد تا خلاصه‌ی نسخه‌ها برای مدیران فارسی‌زبان خوانا باشد.",
        "لینک اشتراک و QR برای هر سرویس در صفحه‌ی سفارش اضافه شد.",
        "بازنشانی لینک سرویس توسط خود کاربر (هر ۲۴ ساعت یک‌بار) اضافه شد.",
        "نوار مصرف حجم در صفحه‌ی وضعیت سرویس اضافه شد.",
        "مهلت بعد از انقضا (expiry_grace_hours) قابل تنظیم شد.",
    ],
    "2.2.2": [
        "پیام «تغییرات نسخه» بعد از هر آپدیت برای مالک و مدیران ارسال می‌شود.",
        "لاگ‌های JSON و شمارنده‌ی خطاهای مدیریت‌شده اضافه شد.",
        "انتخاب زبان برای هر کاربر و اتصال سیستم ترجمه اضافه شد.",
        "جستجو در تنظیمات و خروجی/ورود JSON تنظیمات اضافه شد.",
        "گیت تایپ (pyright)، dependabot و قواعد سخت‌گیرانه‌تر ruff در CI اضافه شد.",
    ],
}


def persian_notes_for(version: str) -> list[str]:
    """Persian bullets for ``version`` (empty list when none were written)."""
    return list(PERSIAN_NOTES.get(str(version or "").strip(), []))
