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
    "2.2.4": [
        "سفارش‌های پرداخت‌شده‌ای که پنل هنگام تحویل خطا داده بود، حالا خودکار با فاصله‌ی زمانی دوباره تلاش می‌شوند.",
        "گزارش روزانه‌ی تطبیق پنل با دیتابیس: سرویس‌هایی که روی پنل نیستند به مالک گزارش می‌شود.",
        "هشدار مالک برای ضربان قدیمی، جهش خطاها و بکاپ ناموفق اضافه شد.",
        "تمرین ماهانه‌ی بازیابی بکاپ انجام می‌شود و نتیجه‌اش برای مالک ارسال می‌شود.",
        "محافظ ترافیک ورودی برای ثبت‌نام‌های ناگهانی اضافه شد (پیش‌فرض خاموش).",
        "صفحه‌ی /metrics روی سرور پورتال برای مانیتورینگ اضافه شد.",
        "پیام بازگشت مشتری و پیگیری بعد از اکانت تست با کد تخفیف اختصاصی اضافه شد.",
        "انقضای امتیاز و امتیاز حضور روزانه در باشگاه امتیاز اضافه شد (پیش‌فرض خاموش).",
        "نرخ تتر قدیمی دیگر به کاربر نشان داده نمی‌شود و به مالک هشدار داده می‌شود.",
        "دکمه‌ی شارژ یک‌ضربه‌ای برای کمبود موجودی کیف پول، صورتحساب ماهانه و برچسب اعتبار کد تخفیف اضافه شد.",
    ],
    "2.2.3": [
        "پیام «تغییرات نسخه» برای هر مدیر به زبان خودش ارسال می‌شود (فارسی یا انگلیسی).",
        "دکمه‌ی «لینک اشتراک» و «QR اشتراک» به صفحه‌ی سفارش و وضعیت سرویس اضافه شد.",
        "بازنشانی لینک سرویس توسط خود کاربر (هر ۲۴ ساعت یک‌بار) اضافه شد.",
        "نوار مصرف حجم در صفحه‌ی وضعیت سرویس اضافه شد.",
        "مهلت بعد از انقضا قابل تنظیم شد (پیش‌فرض خاموش).",
        "راه‌نمای اتصال برای اندروید، iOS و ویندوز اضافه شد.",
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
