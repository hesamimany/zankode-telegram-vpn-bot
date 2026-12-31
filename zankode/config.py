# -*- coding: utf-8 -*-
"""Application configuration, Telegram UI primitives, and logging setup."""


from __future__ import annotations

import asyncio
import csv
import html
import contextvars
import json
import logging
import os
import re
import secrets
import sqlite3
import tempfile
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from urllib.parse import quote
from typing import Any, Optional

from telegram import (
    BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, ReactionTypeEmoji, Update,
)
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TelegramError
from telegram.ext import (
    Application, CallbackQueryHandler, ChatMemberHandler, CommandHandler,
    ContextTypes, MessageHandler, filters
)

# ======================== Core configuration ========================

PROJECT_ROOT = Path(__file__).resolve().parent.parent

try:
    from dotenv import load_dotenv
    load_dotenv(PROJECT_ROOT / ".env")
except ImportError:
    # Environment variables still work even when python-dotenv is unavailable.
    pass

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
try:
    ADMIN_USER_ID = int(os.getenv("ADMIN_USER_ID", "0") or 0)
except ValueError:
    ADMIN_USER_ID = 0

DEFAULTS = {
    "shop_name": "Zankode VPN",
    "card_number": "6037-XXXX-XXXX-XXXX",
    "card_holder": "نام صاحب کارت",
    "support_username": "@YourSupport",
    "welcome_text": "لطفاً سرویس مدنظرتون رو انتخاب کنید، پس از پرداخت و ارسال فیش، سفارش شما سریعاً بررسی و تحویل داده میشه 🚀",
    "auto_delivery": "1",
    "maintenance": "0",
    "premium_emoji_pool": "",
    "low_stock_threshold": "3",
    # Wheel of fortune (see zankode/wheel.py). Disabled by default: crediting a
    # wallet at random must be switched on deliberately by the owner.
    "wheel_enabled": "0",
    "wheel_cost": "0",
    "wheel_cooldown_hours": "24",
    "wheel_prizes": "",
    "last_daily_report": "",
    "last_monthly_report": "",
    "last_notified_version": "",
    "unpaid_order_expiry_hours": "24",
    # Hours an expired service stays connected before the expiry notice (0 = off).
    "expiry_grace_hours": "0",
    "test_low_stock_threshold": "3",
    "test_low_stock_alerted": "0",
    "lost_customer_days": "60",
    "vip_min_purchases": "8",
    "special_min_purchases": "4",
    "wallet_min_topup": "50000",
    # Referral program. `referral_commission_percent` is the rate frozen onto
    # every new referral; raising or lowering it only affects people who join
    # afterwards. The buyer's own bonus is capped by `referral_buyer_bonus` and
    # scales with `referral_buyer_bonus_percent` (100 = always pay the cap, i.e.
    # the flat bonus this bot shipped with).
    "referral_enabled": "1",
    "referral_commission_percent": "10",
    "referral_buyer_bonus": "10000",
    "referral_buyer_bonus_percent": "100",
    # How many invited friends one referrer is paid for; 0 = unlimited.
    "referral_max_invites": "0",
    # Milestone rewards: every `referral_milestone_invites` invites OR every
    # `referral_milestone_buys` paying invitees unlocks one coupon at
    # `referral_milestone_percent`. 0 disables that track.
    "referral_milestone_enabled": "1",
    "referral_milestone_invites": "10",
    "referral_milestone_buys": "3",
    "referral_milestone_percent": "10",
    "test_enabled": "1",
    "test_mode": "inventory",
    "test_xui_inbound_ids": "",
    "test_xui_traffic_gb": "1",
    "test_xui_days": "1",
    "test_xui_ip_limit": "1",
    "test_category_id": "0",
    "crypto_enabled": "0",
    "crypto_chains": "tron",
    "crypto_usdt_toman": "0",
    "crypto_invoice_ttl_minutes": "30",
    "crypto_rate_updated_at": "",
    # Hours before a priced Toman rate counts as stale (0 disables the guard).
    "crypto_rate_max_age_hours": "24",
    "crypto_rate_alerted": "",
    # Win-back messages (features/winback.py). Off by default: it messages users.
    "winback_enabled": "0",
    "winback_stages": "3,10",
    "winback_coupon_percent": "10",
    "winback_coupon_days": "7",
    # Trial follow-up (features/trial_followup.py). percent 0 = off.
    "trial_followup_days": "2",
    "trial_followup_percent": "10",
    "trial_followup_coupon_days": "7",
    # New-account flood allowance per minute (0 = off) + last owner alert time.
    "flood_new_user_per_min": "0",
    "flood_alerted_at": "",
    # Daily panel/DB reconcile marker (features/reconcile.py).
    "reconcile_last_day": "",
    # Owner alerting (features/owner_alerts.py): error-spike threshold + baselines.
    "owner_alert_error_spike": "10",
    "owner_alert_error_baseline": "0",
    # Monthly restore drill marker (features/restore_drill.py).
    "restore_drill_last_month": "",
    "force_join_enabled": "0",
    "force_join_channel": "",
    # Optional admin overrides for the install guide screen (empty = built-in).
    "install_guide_android": "",
    "install_guide_ios": "",
    "install_guide_windows": "",
    "user_icon_shop": "",
    "user_icon_account": "",
    "user_icon_services": "",
    "user_icon_wallet": "",
    "user_icon_gift": "",
    "user_icon_orders": "",
    "user_icon_support": "",
    "user_icon_referral": "",
    "user_icon_test": "",
    "user_icon_home": "",
    # Support tickets. SLA escalation, idle nudges and auto-close are driven by
    # these; 0 disables each of them. ``ticket_quick_replies`` overrides the
    # built-in canned replies with "label::body||label::body".
    "ticket_sla_minutes": "30",
    "ticket_nudge_days": "3",
    "ticket_autoclose_days": "7",
    "ticket_quick_replies": "",
    # Service lifecycle: expiry reminder thresholds (days before expiry),
    # auto-renew window and traffic alerts/quota add-ons.
    "expiry_reminder_days": "7,3,1",
    "auto_renew_enabled": "1",
    "auto_renew_hours": "24",
    "usage_alert_percent": "80",
    "quota_addon_price_per_gb": "20000",
    "quota_addon_options": "1,2,5",
    # Loyalty/cashback: points per 1,000 Toman of a completed order, point
    # value when redeeming to wallet, and the tier thresholds.
    "loyalty_enabled": "0",
    "loyalty_points_per_1000": "1",
    "loyalty_point_toman": "100",
    "loyalty_min_redeem": "100",
    # Points expiry after N days (0 = never) and daily streak reward points (0 = off).
    "loyalty_expire_days": "0",
    "loyalty_streak_reward": "0",
    "loyalty_streak_last_day": "",
    "loyalty_tier_silver": "500",
    "loyalty_tier_gold": "2000",
    # Campaign promo deep links (auto coupon codes).
    "campaign_enabled": "1",
    # Scheduled encrypted backups.
    "backup_schedule_hours": "24",
    "backup_retention": "7",
    "backup_encrypt": "0",
    "backup_last_run": "",
    # Portable config portal (signed, expiring links).
    "portal_base_url": "",
    "portal_token_ttl_hours": "24",
    "system_status_heartbeat": "",
    # UI language catalog (see zankode/i18n.py). Additional locales can be
    # added without touching handlers.
    "ui_language": "fa",
}

# ======================== User-facing Premium UI ========================
# Optional: configure real Telegram Premium Custom Emoji IDs.
# If IDs are unavailable, the bot safely falls back to Unicode emoji.
# Example format: "5368324170671202286" (use your own valid ID).
CUSTOM_EMOJI_SHOP_ID = "5312016608254762256"

# How long a channel-membership result is trusted before re-checking Telegram.
FORCE_JOIN_CACHE_SECONDS = 60
CUSTOM_EMOJI_ACCOUNT_ID = "5312486108309757006"
CUSTOM_EMOJI_SERVICE_ID = "5309958691854754293"
CUSTOM_EMOJI_ORDERS_ID = "5373251851074415873"
CUSTOM_EMOJI_SUPPORT_ID = "5377316857231450742"
CUSTOM_EMOJI_RECEIPT_ID = "5309929258443874898"
CUSTOM_EMOJI_COUPON_ID = "5310228579009699834"

USER_MENU_ICON_SLOTS = {
    "shop": ("خرید سرویس", "🛍️", CUSTOM_EMOJI_SHOP_ID),
    "account": ("حساب من", "👤", CUSTOM_EMOJI_ACCOUNT_ID),
    "services": ("سرویس‌های من", "💎", CUSTOM_EMOJI_SERVICE_ID),
    "wallet": ("کیف پول / شارژ حساب", "💳", CUSTOM_EMOJI_RECEIPT_ID),
    "gift": ("دریافت هدیه", "🎁", CUSTOM_EMOJI_COUPON_ID),
    "orders": ("سفارش‌ها", "🧾", CUSTOM_EMOJI_ORDERS_ID),
    "support": ("پشتیبانی", "🆘", CUSTOM_EMOJI_SUPPORT_ID),
    "referral": ("دعوت دوستان", "🎁", CUSTOM_EMOJI_COUPON_ID),
    "test": ("اکانت تست", "🧪", CUSTOM_EMOJI_SERVICE_ID),
    "wheel": ("گردونه شانس", "🎡", CUSTOM_EMOJI_COUPON_ID),
    "home": ("منوی اصلی", "🏠", CUSTOM_EMOJI_ACCOUNT_ID),
}

# IDs are validated against the Telegram Bot API during startup.
# Invalid IDs fall back to another validated Premium Emoji.

# ======================== PREMIUM EVERYTHING MODE ========================
# True enables Premium Custom Emoji for buttons and HTML messages when possible.
# Telegram's "protected content" disables copy and forward on a message.
# Off by default: a buyer has to copy their own config to use it, and the gift
# flow asks them to forward a code to the recipient. Set PROTECT_CONTENT=1 to
# re-enable it for deployments that prefer blocking forwarding over usability.
PROTECT_CONTENT = os.getenv("PROTECT_CONTENT", "0").strip().lower() in {
    "1", "true", "yes", "on",
}

USE_CUSTOM_EMOJI = True

# Valid animated/video Custom Emoji IDs are preferred.
VALID_CUSTOM_EMOJI_IDS: set[str] = set()
ANIMATED_CUSTOM_EMOJI_IDS: set[str] = set()
PREMIUM_EMOJI_POOL: list[str] = []

# Helper aliases reuse the configured core icon set.
CUSTOM_EMOJI_HOME_ID = CUSTOM_EMOJI_ACCOUNT_ID
CUSTOM_EMOJI_BACK_ID = CUSTOM_EMOJI_ORDERS_ID
CUSTOM_EMOJI_CONFIRM_ID = CUSTOM_EMOJI_RECEIPT_ID
CUSTOM_EMOJI_ADMIN_ID = CUSTOM_EMOJI_SUPPORT_ID
BASE_DIR = PROJECT_ROOT
DB_PATH = PROJECT_ROOT / os.getenv("DB_FILE", "config_shop.db")

PAGE_SIZE = 8
ACTION_TTL = 1800
CB_COOLDOWN = 0.30
MSG_COOLDOWN = 0.65

# ======================== Support tickets ========================
# One open ticket per user, with the whole conversation persisted in
# ticket_messages so both sides can read it back (see zankode/storage.py).
TICKET_CATEGORIES = {
    "order": "سفارش و خرید",
    "billing": "مالی و پرداخت",
    "config": "کانفیگ و اتصال",
    "technical": "مشکل فنی",
    "other": "سایر موارد",
}

TICKET_PRIORITY_LABELS = {
    "low": "پایین",
    "normal": "عادی",
    "high": "فوری",
}

# General catalog: a product has a kind (what is being sold) while each plan
# under it has a provision mode (how the order is fulfilled). Kind is a label;
# only provision_mode drives behavior.
PLAN_KINDS = {
    "vpn": "سرویس VPN / کانفیگ",
    "license": "لایسنس",
    "account": "اکانت",
    "service": "سرویس",
    "other": "سایر",
}

PROVISION_MODE_LABELS = {
    "xui": "3X-UI خودکار",
    "inventory": "انبار کانفیگ",
    "manual": "تحویل دستی",
}

TICKET_PRIORITY_ICONS = {"low": "🟢", "normal": "🟡", "high": "🔴"}

TICKET_STATUS_LABELS = {"open": "باز", "closed": "بسته"}

# A ticket that mentions any of these is raised to "high" on arrival, so an
# outage does not sit in the same queue as a question about pricing.
TICKET_HIGH_PRIORITY_WORDS = (
    "قطعی", "قطع شد", "قطع شده", "وصل نمی", "کانکت نمی", "کار نمی", "خراب",
    "پول کم", "کم شد", "شارژ نشد", "دزد", "هک", "مسدود", "بلاک", "خطا",
    "ارور", "error", "down", "پرداخت نشد", "عودت",
)

# Canned replies shown to admins as one-tap buttons. Overridable at runtime
# through the ``ticket_quick_replies`` setting.
DEFAULT_TICKET_QUICK_REPLIES = (
    ("در حال بررسی", "سلام 🌹 پیام شما دریافت شد؛ در حال بررسی هستم و نتیجه را همین‌جا اعلام می‌کنم."),
    ("درخواست کانفیگ", "لطفاً کانفیگ یا لینک سرویس خود را همین‌جا ارسال کنید تا دقیق بررسی کنم."),
    ("درخواست اطلاعات", "برای پیگیری سریع‌تر، شناسه سفارش یا آیدی عددی خود را ارسال کنید."),
    ("راه‌حل داده شد", "مشکل بررسی شد ✅ اگر دوباره تکرار شد همین تیکت را ادامه دهید."),
    ("بستن تیکت", "با اجازه شما این تیکت را می‌بندم؛ اگر موضوعی ماند همین‌جا بنویسید تا دوباره باز شود."),
)

# Security / abuse controls
ORDER_CREATE_COOLDOWN = 4.0
MAX_OPEN_ORDERS_PER_USER = 3
TEST_REFERRAL_MATURITY_HOURS = 1
RESERVATION_STALE_MINUTES = 20

# ======================== Referral configuration ========================
# Runtime values live in the settings table (see `DEFAULTS` above); these are
# the defaults used when a key was never written. Existing legacy reward
# coupons issued before the wallet migration remain valid.
REFERRAL_JOIN_TARGET = 10
REFERRAL_BUY_TARGET = 3
REFERRAL_REWARD_PERCENT = 10
REFERRAL_MATURITY_HOURS = 24
TEST_REFERRAL_TARGET = 2
# Runtime defaults for keys an operator never wrote (see `DEFAULTS` above).
REFERRAL_COMMISSION_PERCENT = 10
REFERRAL_BUYER_BONUS = 10000
# How long a claimed milestone coupon stays usable.
REFERRAL_REWARD_VALID_DAYS = 30
# Paid invites per referrer; 0 = unlimited.
REFERRAL_MAX_INVITES = 0

IRAN_TZ = ZoneInfo("Asia/Tehran")
EXPIRY_WARNING_DAYS = 3
OPERATIONS_CHECK_SECONDS = 15 * 60
# Auto-refresh cadence for admins who opt into the live dashboard.
DASHBOARD_REFRESH_SECONDS = 20
# bot_data key for the per-app live-dashboard registry (admin_id -> chat/message).
LIVE_DASHBOARDS_KEY = "live_dashboards"
# Crypto watcher cadence. A payment is credited only after the chain's own
# confirmation window, so polling faster than the block time buys nothing.
CRYPTO_WATCH_SECONDS = 20

# Preserve PTB's original class before wrapping it with the UI factory.
_TelegramInlineKeyboardButton = InlineKeyboardButton

def _first_premium_id() -> str:
    if PREMIUM_EMOJI_POOL:
        return PREMIUM_EMOJI_POOL[0]
    pool = ANIMATED_CUSTOM_EMOJI_IDS or VALID_CUSTOM_EMOJI_IDS
    return next(iter(pool), "")

def _valid_premium_id(preferred: str) -> str:
    pool = ANIMATED_CUSTOM_EMOJI_IDS or VALID_CUSTOM_EMOJI_IDS
    if preferred and preferred in pool:
        return preferred
    if PREMIUM_EMOJI_POOL:
        return PREMIUM_EMOJI_POOL[0]
    return next(iter(pool), "")

def _premium_pool_pick(slot: int) -> str:
    if PREMIUM_EMOJI_POOL:
        return PREMIUM_EMOJI_POOL[slot % len(PREMIUM_EMOJI_POOL)]
    return _first_premium_id()

def _premium_icon_for_text(text_value: str) -> str:
    """Pick a Premium Custom Emoji that matches the button semantics."""
    t = str(text_value or "").lower()

    groups = [
        (0, ("خرید", "فروش", "قیمت", "جدید", "افزودن", "🛒", "🛍", "⚡", "💰")),
        (1, ("حساب", "کاربر", "عضو", "خانه", "منوی اصلی", "منوی کاربر", "👤", "👥", "🏠", "🆔")),
        (2, ("سرویس", "کانفیگ", "موجودی", "انبار", "پلن", "💎", "📦")),
        (3, ("سفارش", "داشبورد", "آمار", "جزئیات", "بازگشت", "تاریخچه", "🧾", "📊", "🔎", "↩")),
        (4, ("پشتیبانی", "تیکت", "رد", "حذف", "مسدود", "بلاک", "خطا", "❌", "🆘", "⛔", "🗑", "⚠")),
        (5, ("فیش", "واریز", "پرداخت", "تأیید", "ثبت", "ذخیره", "ارسال", "✅", "💸", "💳", "📸")),
        (6, ("تخفیف", "جایزه", "دعوت", "باشگاه", "کوپن", "coupon", "🎁", "🎟", "🏆", "🎉")),
    ]

    for slot, words in groups:
        if any(w.lower() in t for w in words):
            chosen = _premium_pool_pick(slot)
            if chosen:
                return chosen

    return _first_premium_id()

# ---------------------------------------------------------------------------
# Button colour = the consequence of pressing the button, not how important
# the button looks. Telegram only has three styles, so the whole product uses
# exactly three meanings:
#   primary → navigation and browsing (any destination, back, home)
#   success → money in, or a positive confirmation
#   danger  → irreversible: cancel, reject, delete, block, close
# The resolver below is the single source of truth: the factory always applies
# its verdict, so an explicit ``style=`` at a call site can never drift from
# the pattern again.
_NAV_CALLBACKS = {"u:home", "a:panel"}
_NAV_WORDS = ("منوی اصلی", "منوی کاربر", "بازگشت", "خانه", "↩", "🏠")
_DESTRUCTIVE_CALLBACKS = ("cancel", "reject", "delete", "block")
_DESTRUCTIVE_WORDS = (
    "انصراف", "لغو", "رد ", "رد:", "حذف", "مسدود", "بلاک", "پاک",
    "بستن", "❌", "🗑", "⛔",
)
_POSITIVE_WORDS = (
    "شارژ", "تأیید", "تایید", "فعال", "دریافت", "هدیه", "واریز",
    "کپی", "ذخیره", "✅", "🎁", "💸",
)

def _premium_style_for_button(text_value: str, callback_data: str = "") -> str:
    """Return the pattern colour for a button: primary, success or danger."""
    text = str(text_value or "")
    cb = str(callback_data or "")

    # Navigation wins: going home or back is never an irreversible action,
    # even when the button is dressed up as one.
    if cb in _NAV_CALLBACKS or any(w in text for w in _NAV_WORDS):
        return "primary"
    if any(w in cb for w in _DESTRUCTIVE_CALLBACKS):
        return "danger"
    if any(w in text for w in _DESTRUCTIVE_WORDS):
        return "danger"
    if any(w in text for w in _POSITIVE_WORDS):
        return "success"
    return "primary"

_LEADING_EMOJI_RE = re.compile(
    r"^\s*(?:"
    r"[\U0001F1E6-\U0001F1FF]"
    r"|[\U0001F300-\U0001FAFF]"
    r"|[\u2600-\u27BF]"
    r"|[\u2190-\u21FF]"
    r"|[\u2300-\u23FF]"
    r"|[\u2B00-\u2BFF]"
    r"|[\uFE0F\u200D]"
    r"|[0-9#*]\uFE0F?\u20E3"
    r")+\s*"
)

def _strip_leading_unicode_emoji(value: str) -> str:
    clean = _LEADING_EMOJI_RE.sub("", str(value or ""), count=1).strip()
    return clean or str(value or "").strip()

def InlineKeyboardButton(text: str, *args, **kwargs):
    """
    Factory سراسری همه دکمه‌ها:
    Premium Custom Emoji + رنگ خودکار + حذف Emoji معمولی ابتدای متن.
    """
    original_text = str(text or "")

    if USE_CUSTOM_EMOJI:
        current_icon = str(kwargs.get("icon_custom_emoji_id") or "")
        valid_pool = ANIMATED_CUSTOM_EMOJI_IDS or VALID_CUSTOM_EMOJI_IDS
        if current_icon and current_icon in valid_pool:
            resolved_icon = current_icon
        else:
            resolved_icon = _premium_icon_for_text(original_text)

        if resolved_icon:
            kwargs["icon_custom_emoji_id"] = resolved_icon
            text = _strip_leading_unicode_emoji(original_text)

    # The pattern wins over any explicit style so the whole product keeps one
    # colour language; ``style=`` at call sites is advisory only.
    kwargs["style"] = _premium_style_for_button(
        original_text,
        str(kwargs.get("callback_data") or "")
    )

    if not kwargs.get("icon_custom_emoji_id"):
        kwargs.pop("icon_custom_emoji_id", None)

    return _TelegramInlineKeyboardButton(text, *args, **kwargs)

_PREMIUM_TEXT_EMOJIS = {
    "🛍️": CUSTOM_EMOJI_SHOP_ID,
    "🛍": CUSTOM_EMOJI_SHOP_ID,
    "🛒": CUSTOM_EMOJI_SHOP_ID,
    "⚡": CUSTOM_EMOJI_SHOP_ID,
    "🚀": CUSTOM_EMOJI_SHOP_ID,
    "💰": CUSTOM_EMOJI_SHOP_ID,
    "💵": CUSTOM_EMOJI_SHOP_ID,

    "👤": CUSTOM_EMOJI_ACCOUNT_ID,
    "👥": CUSTOM_EMOJI_ACCOUNT_ID,
    "🆔": CUSTOM_EMOJI_ACCOUNT_ID,
    "👋": CUSTOM_EMOJI_ACCOUNT_ID,
    "🏅": CUSTOM_EMOJI_ACCOUNT_ID,
    "📅": CUSTOM_EMOJI_ACCOUNT_ID,
    "🔗": CUSTOM_EMOJI_ACCOUNT_ID,

    "💎": CUSTOM_EMOJI_SERVICE_ID,
    "📦": CUSTOM_EMOJI_SERVICE_ID,
    "✨": CUSTOM_EMOJI_SERVICE_ID,
    "🌐": CUSTOM_EMOJI_SERVICE_ID,

    "🧾": CUSTOM_EMOJI_ORDERS_ID,
    "📝": CUSTOM_EMOJI_ORDERS_ID,
    "📊": CUSTOM_EMOJI_ORDERS_ID,
    "⏳": CUSTOM_EMOJI_ORDERS_ID,
    "🕘": CUSTOM_EMOJI_ORDERS_ID,
    "📌": CUSTOM_EMOJI_ORDERS_ID,
    "🔎": CUSTOM_EMOJI_ORDERS_ID,
    "↩️": CUSTOM_EMOJI_ORDERS_ID,
    "↩": CUSTOM_EMOJI_ORDERS_ID,

    "🆘": CUSTOM_EMOJI_SUPPORT_ID,
    "🎫": CUSTOM_EMOJI_SUPPORT_ID,
    "❗": CUSTOM_EMOJI_SUPPORT_ID,
    "❌": CUSTOM_EMOJI_SUPPORT_ID,
    "⛔": CUSTOM_EMOJI_SUPPORT_ID,
    "⚠️": CUSTOM_EMOJI_SUPPORT_ID,
    "⚠": CUSTOM_EMOJI_SUPPORT_ID,
    "🛡️": CUSTOM_EMOJI_SUPPORT_ID,
    "🛡": CUSTOM_EMOJI_SUPPORT_ID,

    "💸": CUSTOM_EMOJI_RECEIPT_ID,
    "💳": CUSTOM_EMOJI_RECEIPT_ID,
    "📸": CUSTOM_EMOJI_RECEIPT_ID,
    "✅": CUSTOM_EMOJI_RECEIPT_ID,

    "🎁": CUSTOM_EMOJI_COUPON_ID,
    "🎟️": CUSTOM_EMOJI_COUPON_ID,
    "🎟": CUSTOM_EMOJI_COUPON_ID,
    "🏆": CUSTOM_EMOJI_COUPON_ID,
    "🎉": CUSTOM_EMOJI_COUPON_ID,
    "💚": CUSTOM_EMOJI_COUPON_ID,
    "📭": CUSTOM_EMOJI_SERVICE_ID,
    "📨": CUSTOM_EMOJI_ORDERS_ID,
    "📤": CUSTOM_EMOJI_RECEIPT_ID,
    "✍️": CUSTOM_EMOJI_SUPPORT_ID,
    "✍": CUSTOM_EMOJI_SUPPORT_ID,
    "⚙️": CUSTOM_EMOJI_ACCOUNT_ID,
    "⚙": CUSTOM_EMOJI_ACCOUNT_ID,
    "💾": CUSTOM_EMOJI_SERVICE_ID,
    "📢": CUSTOM_EMOJI_ORDERS_ID,
    "➕": CUSTOM_EMOJI_SHOP_ID,
    "🔴": CUSTOM_EMOJI_SUPPORT_ID,
    "🟢": CUSTOM_EMOJI_RECEIPT_ID,
    "🔵": CUSTOM_EMOJI_ORDERS_ID,
    "🙏": CUSTOM_EMOJI_ACCOUNT_ID,
    "🔥": CUSTOM_EMOJI_SHOP_ID,
    "⭐": CUSTOM_EMOJI_COUPON_ID,
    "❤️": CUSTOM_EMOJI_COUPON_ID,
    "❤": CUSTOM_EMOJI_COUPON_ID,
}

def premium_html(value: Any) -> str:
    """
    ایموجی‌های معمولی متن HTML را به Telegram Premium Custom Emoji تبدیل می‌کند.
    اگر ID موردنظر معتبر نبود، از یک Custom Emoji متحرک معتبر دیگر استفاده می‌شود.
    """
    s = str(value if value is not None else "")
    if not USE_CUSTOM_EMOJI:
        return s

    # Before post_init validates IDs, keep the original Unicode text.
    if not (ANIMATED_CUSTOM_EMOJI_IDS or VALID_CUSTOM_EMOJI_IDS):
        return s

    # Avoid wrapping text that has already been converted.
    if "<tg-emoji " in s:
        return s

    # Process longer graphemes first so variation selectors remain intact.
    for symbol in sorted(_PREMIUM_TEXT_EMOJIS, key=len, reverse=True):
        preferred = _PREMIUM_TEXT_EMOJIS[symbol]
        eid = _valid_premium_id(preferred)
        if eid and symbol in s:
            s = s.replace(
                symbol,
                f'<tg-emoji emoji-id="{eid}">{symbol}</tg-emoji>'
            )
    return s

AWAIT_RECEIPT = "awaiting_receipt"
AWAIT_ADMIN = "awaiting_admin"
APPROVED = "approved"
REJECTED = "rejected"
COMPLETED = "completed"
CANCELLED = "cancelled"

STATUS = {
    AWAIT_RECEIPT: "🧾 منتظر فیش",
    AWAIT_ADMIN: "⏳ در انتظار بررسی",
    APPROVED: "✅ تأیید شده",
    REJECTED: "❌ رد شده",
    COMPLETED: "🎉 تکمیل شده",
    CANCELLED: "🚫 لغو شده",
}

# Correlation id for logs: each handled update sets it, so every line emitted
# while processing that callback/message can be grepped together.
CORRELATION_ID: contextvars.ContextVar[str] = contextvars.ContextVar(
    "zk_correlation_id", default="-"
)


class _CorrelationFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.corr = CORRELATION_ID.get()
        except Exception:
            record.corr = "-"
        return True


TEXT_LOG_FORMAT = "%(asctime)s | %(levelname)s | [%(corr)s] | %(name)s | %(message)s"


class _JsonLogFormatter(logging.Formatter):
    """One JSON object per line (``LOG_FORMAT=json``) for log shippers."""

    def format(self, record: logging.LogRecord) -> str:
        try:
            payload: dict[str, Any] = {
                "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
                "level": record.levelname,
                "logger": record.name,
                "cid": str(getattr(record, "corr", "-")),
                "msg": record.getMessage(),
            }
            if record.exc_info:
                payload["exc"] = self.formatException(record.exc_info)
            if record.stack_info:
                payload["stack"] = self.formatStack(record.stack_info)
            return json.dumps(payload, ensure_ascii=False)
        except Exception:
            return json.dumps(
                {"level": record.levelname, "msg": str(record.msg)}, ensure_ascii=False
            )


def setup_logging(fmt: Optional[str] = None) -> str:
    """(Re)configure the root logger; returns the format actually applied.

    ``fmt`` defaults to the ``LOG_FORMAT`` env var: ``json`` emits one JSON
    object per line (``ts``, ``level``, ``logger``, ``cid``, ``msg``, optional
    ``exc``), anything else keeps the plain line ``docker logs`` already uses.
    Secret redaction and the correlation id filter stay attached either way.
    """
    chosen = str(fmt if fmt is not None else os.getenv("LOG_FORMAT", "text")).strip().lower()
    if chosen not in {"text", "json"}:
        chosen = "text"
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
    handler = logging.StreamHandler()
    handler.setFormatter(_JsonLogFormatter() if chosen == "json" else logging.Formatter(TEXT_LOG_FORMAT))
    handler.addFilter(_SecretRedactionFilter())
    handler.addFilter(_CorrelationFilter())
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    return chosen

# Avoid logging Telegram HTTP request URLs at INFO level.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("telegram.request").setLevel(logging.WARNING)

class _SecretRedactionFilter(logging.Filter):
    _BOT_URL_RE = re.compile(r"(https://api\.telegram\.org/bot)[^/\s]+", re.I)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            secrets_to_redact = {
                "BOT_TOKEN": str(BOT_TOKEN or "").strip(),
                "XUI_API_TOKEN": os.getenv("XUI_API_TOKEN", "").strip(),
                "XUI_PASSWORD": os.getenv("XUI_PASSWORD", "").strip(),
            }
            for label, secret in secrets_to_redact.items():
                if secret:
                    msg = msg.replace(secret, f"<{label}_REDACTED>")
            msg = self._BOT_URL_RE.sub(r"\1<BOT_TOKEN_REDACTED>", msg)
            record.msg = msg
            record.args = ()
        except Exception:
            pass
        return True

# Install the console handler (LOG_FORMAT=json switches the formatter) once the
# redaction and correlation filters exist.
setup_logging()

log = logging.getLogger("zankode-vpn")


