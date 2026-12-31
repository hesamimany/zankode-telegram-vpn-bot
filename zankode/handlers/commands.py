# -*- coding: utf-8 -*-
"""Telegram command handlers."""

from ..config import *
from ..utils import *
from ..storage import *
from ..ui import *
from ..services import *

async def send_language_picker(message, u, *, was_known: bool = False) -> None:
    """Ask the language explicitly (default is the shop language, fa)."""
    lines = [
        "🌐 <b>زبان خود را انتخاب کن</b>",
        "Choose your language",
    ]
    if not was_known:
        welcome = str(setting("welcome_text") or "").strip()
        if welcome:
            lines.append("")
            lines.append(esc(welcome))
    kb = InlineKeyboardMarkup([[
        user_button("🇮🇷 فارسی", callback_data="u:setlang:fa", style="success"),
        user_button("🇬🇧 English", callback_data="u:setlang:en", style="primary"),
    ]])
    await message.reply_text(premium_html("\n".join(lines)), parse_mode="HTML", reply_markup=kb)


async def cmd_lang(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """``/lang`` — reshow the language picker."""
    u = update.effective_user
    upsert_user(u)
    if not await access_ok(update):
        return
    await send_language_picker(update.effective_message, u, was_known=True)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    was_known = get_user(u.id) is not None
    if not was_known:
        # Raid guard: unknown accounts over the per-minute allowance are asked
        # to retry instead of being created; existing users and admins are not
        # counted. Off by default (flood_new_user_per_min=0).
        try:
            from ..features import flood_guard

            allowed, count = flood_guard.note_new_user()
            if not allowed:
                await flood_guard.alert_owner_once(context.bot, count)
                await update.effective_message.reply_text(
                    "⏳ ترافیک ورودی زیاد است؛ چند لحظه بعد دوباره /start را بزن."
                )
                return
        except Exception:
            log.warning("flood guard failed", exc_info=True)
    upsert_user(u)

    if update.effective_chat and update.effective_chat.type != "private":
        await access_ok(update)
        return

    # A referral counts only at join time: whoever's link a new user first opened
    # the bot with. A later click by someone who already joined is ignored, so a
    # user always has exactly one referrer.
    invited_by = False
    referrer_id: Optional[int] = None
    promo = None
    if not was_known and context.args:
        arg = context.args[0].strip()
        if arg.startswith("ref_"):
            referrer_id = to_int(arg[4:])
            if referrer_id is not None:
                invited_by = register_referral(u.id, referrer_id)
    if context.args and setting_on("campaign_enabled"):
        arg0 = context.args[0].strip()
        if arg0.startswith("camp_") or arg0.startswith("promo_"):
            code = arg0.split("_", 1)[1]
            try:
                from ..features.campaigns import visit_campaign
                promo = visit_campaign(u.id, code)
            except Exception:
                log.warning("campaign visit failed code=%s", code, exc_info=True)

    if not await access_ok(update):
        return

    # Language onboarding: the default is the shop language (fa). A customer who
    # has never chosen one is asked explicitly instead of guessing from the
    # Telegram client locale; u:setlang:<code> stores the answer and turns this
    # same message into the home screen. The picker REPLACES the home screen
    # (sending both made /start look like a flicker), while the promo and
    # referral confirmations below still run.
    needs_language = False
    if not user_language(u.id):
        if was_known:
            # Already-started account that never picked a language (all rows
            # created before the picker shipped): default silently to the shop
            # language instead of interrupting /start every time.
            set_user_language(u.id, str(setting("ui_language") or "fa"))
        else:
            needs_language = True
    if needs_language:
        try:
            await send_language_picker(update.effective_message, u, was_known=was_known)
        except Exception:
            log.warning("language picker failed", exc_info=True)

    # One header for the whole home screen (see ui.home_text): status first,
    # chrome never. The admin welcome paragraph is a first-visit-only intro.
    intro = ""
    if not was_known:
        intro = (
            f"👋 {esc(u.first_name)} عزیز، خوش آمدی.\n\n"
            f"{esc(setting('welcome_text'))}"
        )
    if not needs_language:
        msg = home_text(u.id, intro=intro)
        await update.effective_message.reply_text(
            premium_html(msg),
            parse_mode="HTML",
            reply_markup=main_kb(u.id),
        )

    if promo:
        extra = ""
        if promo.get("coupon_code"):
            extra = (
                f"\n\n🎟 کد تخفیف اختصاصی شما: <code>{esc(promo['coupon_code'])}</code>"
                "\nیک‌بار مصرف • تا ۷ روز"
            )
        try:
            await update.effective_message.reply_text(
                premium_html(
                    "🎯 <b>کمپین فروشگاه</b>\n\n"
                    + (f"{esc(promo['title'])}\n" if promo.get("title") else "")
                    + "کمپین روی حساب شما ثبت شد." + extra
                ),
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🛍 خرید سرویس", callback_data="u:plans", style="primary")
                ]]),
            )
        except TelegramError:
            pass

    if invited_by:
        cfg = referral_settings()
        note = (
            "🎁 <b>دعوت ثبت شد</b>\n\n"
            "با لینک یکی از دوستانت وارد شدی."
            + (
                f"\nروی اولین خرید موفق تا <b>{money(cfg['buyer_bonus_cap'])}</b> "
                "هدیه کیف پول می‌گیری."
                if cfg["enabled"] else ""
            )
        )
        try:
            await update.effective_message.reply_text(
                premium_html(note), parse_mode="HTML"
            )
        except TelegramError:
            pass
        # Close the loop for the inviter: this click is their progress signal.
        if referrer_id is not None:
            await notify_referrer_progress(context, int(referrer_id), joined_now=True)

async def cmd_ref(update: Update, context: ContextTypes.DEFAULT_TYPE):
    upsert_user(update.effective_user)
    if not await access_ok(update):
        return

    uid = update.effective_user.id
    bot_username = context.bot.username
    if not bot_username:
        me = await context.bot.get_me()
        bot_username = me.username

    stats = referral_stats(uid)
    await update.effective_message.reply_text(
        premium_html(referral_text(uid, bot_username)),
        parse_mode="HTML",
        reply_markup=referral_kb(uid, bot_username, claimable=stats["claimable"]),
    )

async def cmd_emoji(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if update.effective_chat and update.effective_chat.type != "private":
        return

    clear_action(update.effective_user.id)
    set_action(update.effective_user.id, "emoji_setup")
    await update.effective_message.reply_text(
        "✨ <b>تنظیم Premium Emoji</b>\n\n"
        "یک پیام برای ربات بفرست که داخلش چند Custom Emoji پریمیوم متحرک باشد.\n"
        "بهتره ۷ تا یا بیشتر بفرستی تا برای بخش‌های مختلف تنوع داشته باشیم.\n\n"
        "فقط Custom Emoji واقعی تلگرام را بفرست؛ ایموجی معمولی قبول نمی‌شود.\n"
        "برای انصراف: /cancel",
        parse_mode="HTML",
    )

async def cmd_account(update: Update, context: ContextTypes.DEFAULT_TYPE):
    upsert_user(update.effective_user)
    if not await access_ok(update):
        return
    await update.effective_message.reply_text(
        premium_html(account_text(update.effective_user)),
        parse_mode="HTML",
        reply_markup=account_kb(int(update.effective_user.id)),
    )

async def cmd_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    upsert_user(update.effective_user)
    await update.effective_message.reply_text(
        premium_html(
            f"🆔 آیدی عددی شما:\n<code>{update.effective_user.id}</code>"
        ),
        parse_mode="HTML"
    )

async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    upsert_user(update.effective_user)
    if not is_admin(update.effective_user.id):
        return
    if update.effective_chat and update.effective_chat.type != "private":
        return
    clear_action(update.effective_user.id)
    await update.effective_message.reply_text(
        premium_html(
            "🛡️ <b>مرکز مدیریت فروشگاه</b>\n\nهمه‌چیز از اینجا قابل کنترله 👇"
        ),
        parse_mode="HTML",
        reply_markup=admin_kb(update.effective_user.id)
    )

async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    upsert_user(update.effective_user)
    clear_action(update.effective_user.id)
    await update.effective_message.reply_text(
        premium_html("✅ عملیات لغو شد."),
        parse_mode="HTML",
        reply_markup=main_kb(update.effective_user.id)
    )

async def cmd_backup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if (
        is_admin(update.effective_user.id)
        and update.effective_chat
        and update.effective_chat.type == "private"
    ):
        await backup_db(context, actor=update.effective_user.id)

