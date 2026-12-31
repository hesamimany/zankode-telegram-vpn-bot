# -*- coding: utf-8 -*-
"""Small localization and formatting layer.

User-facing strings are mostly Persian inline in the handlers. This module
centralizes the parts that new code (and future migrations) should use:

* ``t(key, **kwargs)`` looks a key up in the active language catalog
  (``ui_language`` setting, default ``fa``) and falls back to ``fa`` then the
  key itself;
* formatting helpers (``money``, ``number``, ``date``, ``datetime``, ``percent``,
  ``relative_minutes``) keep number/date presentation in one place so a locale
  switch or a formatting fix is a single edit.

The catalog grows incrementally: a key that is not translated yet renders in
the source language instead of breaking the screen.
"""

from __future__ import annotations

from typing import Any, Optional

from .config import *  # noqa: F401,F403
from .utils import (
    esc, gregorian_to_jalali, iran_now, jalali_date, money as _money,
    parse_db_dt,
)

CATALOG: dict[str, dict[str, str]] = {
    "fa": {
        "common.back": "بازگشت",
        "common.main_menu": "منوی اصلی",
        "common.yes": "بله",
        "common.no": "خیر",
        "common.save": "ذخیره",
        "loyalty.title": "باشگاه امتیازها",
        "loyalty.points": "امتیاز فعلی",
        "loyalty.tier": "سطح",
        "loyalty.redeem": "تبدیل به کیف پول",
        "loyalty.disabled": "باشگاه امتیازها فعلاً غیرفعال است.",
        "quota.title": "خرید حجم اضافه",
        "quota.per_gb": "هر گیگ",
        "quota.added": "{gb} گیگ به حجم سرویس اضافه شد.",
        "usage.alert": "حجم سرویس به {percent}٪ رسید",
        "usage.full": "حجم سرویس تمام شد",
        "autorenew.title": "تمدید خودکار",
        "autorenew.on": "تمدید خودکار روشن شد.",
        "autorenew.off": "تمدید خودکار خاموش شد.",
        "campaign.title": "کمپین فروشگاه",
        "portal.title": "لینک مرورگر کانفیگ",
        "portal.expires": "این لینک تا {date} معتبر است.",
        "analytics.title": "تحلیل مشتریان",
        "support.title": "کیفیت پشتیبانی",
        "lang.title": "زبان / Language",
        "lang.current": "زبان فعلی: {name}",
        "lang.choose": "زبان موردنظرت را انتخاب کن:",
        "lang.saved": "زبان به {name} تغییر کرد.",
        "lang.fa": "فارسی",
        "lang.en": "English",
        # account screen + shared menu buttons (Task 7.8 conversion)
        "home.balance": "💰 موجودی: <b>{amount}</b>",
        "home.active_stats": "💎 سرویس فعال: <b>{active}</b> · ⏳ در انتظار: <b>{pending}</b>",
        "home.open_tickets": "🎫 تیکت باز: <b>{count}</b>",
        "btn.shop": "خرید سرویس",
        "btn.account": "حساب من",
        "btn.gift": "دریافت هدیه",
        "btn.orders": "سفارش‌ها",
        "btn.support_count": "پشتیبانی ({count})",
        "btn.test": "اکانت تست",
        "btn.test_with": "اکانت تست — {label}",
        "ticket.header": "🎫 <b>تیکت #{id}</b> • {status}",
        "ticket.meta": "🏷 موضوع: <b>{cat}</b> • ⚡ اولویت: <b>{prio}</b>",
        "ticket.rating_line": "⭐ امتیاز کاربر: <b>{n}/5</b>",
        "ticket.empty": "<i>هنوز پیامی ثبت نشده است.</i>",
        "ticket.closed_hint": "✅ این تیکت بسته شده است؛ اگر موضوع ادامه دارد می‌توانید بازش کنید.",
        "ticket.open_hint": "✍️ پیام بعدی را همین‌جا بفرستید؛ گفتگو ادامه پیدا می‌کند.",
        "ticket.who_you": "👤 <b>شما</b>",
        "ticket.who_support": "🎧 <b>پشتیبانی</b>",
        "ticket.photo": "🖼 <i>عکس</i>",
        "ticket.attachment": "📎 <i>پیوست</i>",
        "ticket_prio.low": "پایین",
        "ticket_prio.normal": "عادی",
        "ticket_prio.high": "فوری",
        "btn.write_msg": "✍️ نوشتن پیام",
        "btn.close_ticket": "✅ بستن تیکت",
        "btn.reopen_ticket": "🔄 بازگشایی تیکت",
        "btn.rate_ticket": "⭐ ثبت امتیاز",
        "btn.back_support": "🔙 بازگشت به پشتیبانی",
        "support.title": "🎫 <b>پشتیبانی {brand}</b>",
        "support.heading": "🎫 <b>پشتیبانی</b>",
        "support.open_ticket": "تیکت باز شما: <b>#{id}</b> • {category}",
        "support.status": "📌 وضعیت: {status}",
        "support.unread": "📨 {count} پاسخ خوانده‌نشده دارید.",
        "support.hub_prompt": "گفتگو را ببینید یا ادامه دهید:",
        "support.choose_category": "موضوع تیکت را انتخاب کن تا سریع‌تر به تیم مربوط برسد:",
        "btn.new_ticket": "🎫 ثبت تیکت جدید",
        "btn.continue_chat": "💬 ادامه گفتگو",
        "btn.view_chat": "📄 مشاهده گفتگو",
        "btn.view_chat_count": "📄 مشاهده گفتگو ({count})",
        "ticket_cat.order": "سفارش و خرید",
        "ticket_cat.billing": "مالی و پرداخت",
        "ticket_cat.config": "کانفیگ و اتصال",
        "ticket_cat.technical": "مشکل فنی",
        "ticket_cat.other": "سایر موارد",
        "ticket_status.open": "باز",
        "ticket_status.closed": "بسته",
        "orders.title": "📦 <b>سفارش‌های من</b>",
        "orders.empty": "📦 هنوز سفارشی نداری.",
        "orders.item": "🧾 #{id} • {plan} • {status}",
        "status.await_receipt": "🧾 منتظر فیش",
        "status.await_admin": "⏳ در انتظار بررسی",
        "status.approved": "✅ تأیید شده",
        "status.rejected": "❌ رد شده",
        "status.completed": "🎉 تکمیل شده",
        "status.cancelled": "🚫 لغو شده",
        "services.title": "💎 <b>سرویس‌های شما</b>",
        "services.title_empty": "💎 <b>سرویس‌های فعال شما</b>",
        "services.empty": "در حال حاضر هیچ سرویس تحویل‌شده‌ای در حساب شما ثبت نشده است.",
        "services.summary": "🟢 فعال: <b>{active}</b> • خریدهای خودت: <b>{own}</b> • هدیه دریافتی: <b>{gifts}</b>",
        "services.pick": "برای مشاهده جزئیات، سرویس را انتخاب کنید:",
        "services.until": "تا {date}",
        "services.delivered": "تحویل‌شده",
        "services.gift": "هدیه",
        "services.gift_item": "🎁 هدیه • {plan} • {tail}",
        "wallet.title": "💳 <b>حساب {brand}</b>",
        "wallet.balance": "💰 موجودی فعلی: <b>{amount}</b>",
        "wallet.last_tx": "🕘 <b>آخرین تراکنش‌ها:</b>",
        "btn.topup": "➕ شارژ حساب",
        "btn.bonus_code": "🎁 ثبت کد هدیه",
        "btn.loyalty": "⭐ باشگاه امتیازها",
        "tx.topup": "شارژ کیف پول",
        "tx.purchase": "خرید سرویس",
        "tx.fast_renew": "تمدید فوری",
        "tx.admin_adjust": "تنظیم توسط پشتیبانی",
        "tx.wheel_cost": "هزینه گردونه",
        "tx.wheel_prize": "جایزه گردونه",
        "tx.referral_commission": "کمیسیون دعوت",
        "tx.referral_welcome_bonus": "هدیه اولین خرید",
        "tx.bonus_code": "کد هدیه",
        "btn.settings": "⚙️ پروفایل و تنظیمات",
        "btn.reminders_on": "🔔 یادآوری‌ها: روشن",
        "btn.reminders_off": "🔕 یادآوری‌ها: خاموش",
        "btn.export_data": "📦 دریافت اطلاعات حساب (JSON)",
        "btn.back_account": "↩️ حساب من",
        "settings.title": "⚙️ <b>پروفایل و تنظیمات</b>",
        "settings.language": "🌐 زبان",
        "settings.reminders": "🔔 یادآوری‌ها (انقضا، بازگشت، تست)",
        "settings.state_on": "روشن ✅",
        "settings.state_off": "خاموش ⛔",
        "settings.reminders_saved_on": "یادآوری‌ها روشن شد.",
        "settings.reminders_saved_off": "یادآوری‌ها خاموش شد؛ دیگر پیام یادآوری و تبلیغاتی نمی‌گیری.",
        "settings.export_caption": "📦 فایل اطلاعات حساب شما",
        "settings.export_failed": "ساخت فایل اطلاعات ناموفق بود؛ دوباره تلاش کن.",
        "btn.wheel": "گردونه شانس",
        "account.title": "👤 <b>حساب کاربری شما</b>",
        "account.name": "👤 نام",
        "account.username": "🔗 شناسه کاربری",
        "account.uid": "🆔 آیدی عددی",
        "account.tier": "🏅 سطح حساب شما",
        "account.wallet": "💳 موجودی کیف پول",
        "account.joined": "📅 تاریخ همراهی",
        "account.total_orders": "🛒 کل سفارش‌ها",
        "account.successful": "✅ خریدهای موفق",
        "account.active_services": "💎 سرویس‌های فعال",
        "account.pending": "⏳ در حال بررسی",
        "account.spent": "💰 مجموع خریدهای شما",
        "account.invited": "🎁 دوستان دعوت‌شده",
        "account.invite_income": "💰 درآمد دعوت",
        "account.last_order": "🕘 <b>آخرین سفارش شما:</b>",
        "account.no_order": "هنوز سفارشی ثبت نکرده‌اید.",
        "account.count": "{n} عدد",
        "account.people": "{n} نفر",
        "btn.shop_new": "خرید جدید",
        "btn.services": "سرویس‌های من",
        "btn.orders_history": "تاریخچه سفارش‌ها",
        "btn.language": "🌐 زبان / Language",
        "btn.invoice": "🧾 صورتحساب ماهانه",
        "btn.vip_club": "👑 باشگاه VIP",
        "btn.wallet": "شارژ حساب / کیف پول",
        "btn.referral": "دعوت دوستان",
        "btn.support": "پشتیبانی",
        "btn.home": "منوی اصلی",
        "release.heading": "🚀 <b>نسخه جدید نصب شد: {version}</b>",
        "release.empty": "فهرست تغییرات برای این نسخه در دسترس نیست.",
        "release.more": "… و {count} مورد دیگر",
    },
    "en": {
        "common.back": "Back",
        "common.main_menu": "Main menu",
        "common.yes": "Yes",
        "common.no": "No",
        "common.save": "Save",
        "loyalty.title": "Loyalty club",
        "loyalty.points": "Current points",
        "loyalty.tier": "Tier",
        "loyalty.redeem": "Redeem to wallet",
        "loyalty.disabled": "The loyalty club is currently disabled.",
        "quota.title": "Buy extra quota",
        "quota.per_gb": "Per GB",
        "quota.added": "{gb} GB added to your service.",
        "usage.alert": "Service traffic reached {percent}%",
        "usage.full": "Service traffic is exhausted",
        "autorenew.title": "Auto-renew",
        "autorenew.on": "Auto-renew enabled.",
        "autorenew.off": "Auto-renew disabled.",
        "campaign.title": "Store campaign",
        "portal.title": "Config browser link",
        "portal.expires": "This link is valid until {date}.",
        "analytics.title": "Customer analytics",
        "support.title": "Support quality",
        "lang.title": "Language / زبان",
        "lang.current": "Current language: {name}",
        "lang.choose": "Pick the language you want:",
        "lang.saved": "Language switched to {name}.",
        "lang.fa": "فارسی",
        "lang.en": "English",
        "home.balance": "💰 Balance: <b>{amount}</b>",
        "home.active_stats": "💎 Active services: <b>{active}</b> · ⏳ Pending: <b>{pending}</b>",
        "home.open_tickets": "🎫 Open tickets: <b>{count}</b>",
        "btn.shop": "Buy a plan",
        "btn.account": "My account",
        "btn.gift": "Redeem gift",
        "btn.orders": "Orders",
        "btn.support_count": "Support ({count})",
        "btn.test": "Free test",
        "btn.test_with": "Free test — {label}",
        "ticket.header": "🎫 <b>Ticket #{id}</b> • {status}",
        "ticket.meta": "🏷 Topic: <b>{cat}</b> • ⚡ Priority: <b>{prio}</b>",
        "ticket.rating_line": "⭐ Customer rating: <b>{n}/5</b>",
        "ticket.empty": "<i>No messages yet.</i>",
        "ticket.closed_hint": "✅ This ticket is closed; reopen it if the issue continues.",
        "ticket.open_hint": "✍️ Send your next message right here to continue the conversation.",
        "ticket.who_you": "👤 <b>You</b>",
        "ticket.who_support": "🎧 <b>Support</b>",
        "ticket.photo": "🖼 <i>Photo</i>",
        "ticket.attachment": "📎 <i>Attachment</i>",
        "ticket_prio.low": "Low",
        "ticket_prio.normal": "Normal",
        "ticket_prio.high": "Urgent",
        "btn.write_msg": "✍️ Write a message",
        "btn.close_ticket": "✅ Close ticket",
        "btn.reopen_ticket": "🔄 Reopen ticket",
        "btn.rate_ticket": "⭐ Rate support",
        "btn.back_support": "🔙 Back to support",
        "support.title": "🎫 <b>{brand} support</b>",
        "support.heading": "🎫 <b>Support</b>",
        "support.open_ticket": "Your open ticket: <b>#{id}</b> • {category}",
        "support.status": "📌 Status: {status}",
        "support.unread": "📨 You have {count} unread replies.",
        "support.hub_prompt": "View or continue the conversation:",
        "support.choose_category": "Pick a topic so it reaches the right team faster:",
        "btn.new_ticket": "🎫 New ticket",
        "btn.continue_chat": "💬 Continue chat",
        "btn.view_chat": "📄 View chat",
        "btn.view_chat_count": "📄 View chat ({count})",
        "ticket_cat.order": "Orders & purchases",
        "ticket_cat.billing": "Billing & payments",
        "ticket_cat.config": "Config & connection",
        "ticket_cat.technical": "Technical issue",
        "ticket_cat.other": "Other",
        "ticket_status.open": "open",
        "ticket_status.closed": "closed",
        "orders.title": "📦 <b>My orders</b>",
        "orders.empty": "📦 You have no orders yet.",
        "orders.item": "🧾 #{id} • {plan} • {status}",
        "status.await_receipt": "🧾 Awaiting receipt",
        "status.await_admin": "⏳ Under review",
        "status.approved": "✅ Approved",
        "status.rejected": "❌ Rejected",
        "status.completed": "🎉 Completed",
        "status.cancelled": "🚫 Cancelled",
        "services.title": "💎 <b>Your services</b>",
        "services.title_empty": "💎 <b>Your active services</b>",
        "services.empty": "You have no delivered services in your account yet.",
        "services.summary": "🟢 Active: <b>{active}</b> • Your purchases: <b>{own}</b> • Gifts received: <b>{gifts}</b>",
        "services.pick": "Pick a service to see details:",
        "services.until": "until {date}",
        "services.delivered": "delivered",
        "services.gift": "gift",
        "services.gift_item": "🎁 Gift • {plan} • {tail}",
        "wallet.title": "💳 <b>{brand} wallet</b>",
        "wallet.balance": "💰 Current balance: <b>{amount}</b>",
        "wallet.last_tx": "🕘 <b>Recent transactions:</b>",
        "btn.topup": "➕ Top up",
        "btn.bonus_code": "🎁 Redeem gift code",
        "btn.loyalty": "⭐ Loyalty club",
        "tx.topup": "Wallet top-up",
        "tx.purchase": "Plan purchase",
        "tx.fast_renew": "Fast renewal",
        "tx.admin_adjust": "Adjusted by support",
        "tx.wheel_cost": "Wheel spin",
        "tx.wheel_prize": "Wheel prize",
        "tx.referral_commission": "Referral commission",
        "tx.referral_welcome_bonus": "First-purchase gift",
        "tx.bonus_code": "Gift code",
        "btn.settings": "⚙️ Profile & settings",
        "btn.reminders_on": "🔔 Reminders: on",
        "btn.reminders_off": "🔕 Reminders: off",
        "btn.export_data": "📦 Download my data (JSON)",
        "btn.back_account": "↩️ My account",
        "settings.title": "⚙️ <b>Profile & settings</b>",
        "settings.language": "🌐 Language",
        "settings.reminders": "🔔 Reminders (expiry, win-back, trial)",
        "settings.state_on": "on ✅",
        "settings.state_off": "off ⛔",
        "settings.reminders_saved_on": "Reminders turned on.",
        "settings.reminders_saved_off": "Reminders turned off; you will no longer get reminder or promo messages.",
        "settings.export_caption": "📦 Your account data file",
        "settings.export_failed": "Could not build your data file; please try again.",
        "btn.wheel": "Lucky wheel",
        "account.title": "👤 <b>Your account</b>",
        "account.name": "👤 Name",
        "account.username": "🔗 Username",
        "account.uid": "🆔 Numeric id",
        "account.tier": "🏅 Account tier",
        "account.wallet": "💳 Wallet balance",
        "account.joined": "📅 Joined",
        "account.total_orders": "🛒 Total orders",
        "account.successful": "✅ Successful purchases",
        "account.active_services": "💎 Active services",
        "account.pending": "⏳ Under review",
        "account.spent": "💰 Total spent",
        "account.invited": "🎁 Friends invited",
        "account.invite_income": "💰 Referral income",
        "account.last_order": "🕘 <b>Your last order:</b>",
        "account.no_order": "You have not placed an order yet.",
        "account.count": "{n}",
        "account.people": "{n}",
        "btn.shop_new": "New purchase",
        "btn.services": "My services",
        "btn.orders_history": "Order history",
        "btn.language": "🌐 Language / زبان",
        "btn.invoice": "🧾 Monthly invoice",
        "btn.vip_club": "👑 VIP club",
        "btn.wallet": "Top up / wallet",
        "btn.referral": "Invite friends",
        "btn.support": "Support",
        "btn.home": "Main menu",
        "release.heading": "🚀 <b>New version installed: {version}</b>",
        "release.empty": "No changelog entry is available for this version.",
        "release.more": "… and {count} more",
    },
}


def current_language() -> str:
    try:
        from .settings_schema import validate_setting
        from .storage import setting
        raw = setting("ui_language", "fa")
        lang = validate_setting("ui_language", raw or "fa")
    except Exception:
        lang = "fa"
    return lang if lang in CATALOG else "fa"


def t(key: str, *, lang: Optional[str] = None, **kwargs: Any) -> str:
    """Translate ``key`` in the active language; ``kwargs`` format the text."""
    code = lang if lang in CATALOG else current_language()
    template = (
        CATALOG.get(code, {}).get(key)
        or CATALOG.get("fa", {}).get(key)
        or key
    )
    try:
        return template.format(**kwargs) if kwargs else template
    except (KeyError, IndexError, ValueError):
        return template


def detect_language(language_code: Any) -> str:
    """Map a Telegram ``language_code`` ("en-US", "fa") onto a catalog code.

    Returns ``""`` when the client asks for a language we have no catalog for,
    so the caller can keep the shop default instead of forcing English.
    """
    raw = str(language_code or "").strip().lower()
    base = raw.replace("_", "-").split("-")[0]
    return base if base in CATALOG else ""


def language_for(uid: Optional[int]) -> str:
    """The user's own language, else the shop-wide ``ui_language`` setting."""
    try:
        from .storage import user_language as _stored
        stored = str(_stored(int(uid)) or "").strip().lower() if uid else ""
    except Exception:
        stored = ""
    if stored in CATALOG:
        return stored
    return current_language()


def t_user(uid: Optional[int], key: str, **kwargs: Any) -> str:
    """``t()`` for one user: their own choice first, then the shop default."""
    return t(key, lang=language_for(uid), **kwargs)


# ---- formatting helpers ---------------------------------------------------

def money(value: int) -> str:
    return _money(int(value or 0))


def number(value: Any) -> str:
    try:
        return f"{int(value or 0):,}"
    except (TypeError, ValueError):
        return str(value or "")


def date(value) -> str:
    """Jalali date for a datetime/DB string; em dash for empty values."""
    return jalali_date(value)


def datetime_text(value) -> str:
    dt = value if hasattr(value, "strftime") else parse_db_dt(value)
    if not dt:
        return "—"
    return f"{jalali_date(dt)} {dt.strftime('%H:%M')}"


def percent(part: Any, whole: Any, digits: int = 1) -> str:
    try:
        p, w = float(part), float(whole)
    except (TypeError, ValueError):
        return "—"
    if w == 0:
        return "—"
    return f"{(p / w * 100):.{digits}f}%"


def relative_minutes(seconds: Any) -> str:
    try:
        mins = float(seconds) / 60.0
    except (TypeError, ValueError):
        return "—"
    if mins < 1:
        return "کمتر از ۱ دقیقه"
    if mins < 60:
        return f"{int(round(mins))} دقیقه"
    hours = mins / 60.0
    if hours < 24:
        return f"{hours:.1f} ساعت"
    return f"{hours / 24:.1f} روز"
