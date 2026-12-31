# -*- coding: utf-8 -*-
"""User callback-query flows."""

from ..config import *
from ..utils import *
from ..storage import *
from ..roles import CAP_PANEL, CAP_TICKETS, is_admin_action
from ..notify import notify_admins
from ..ui import *
from ..services import *
from ..forcejoin import (
    JOIN_CALLBACK, invalidate, is_member, join_keyboard, join_prompt_text,
    missing_channels,
)
from ..testaccounts import (
    issue_test, test_category, test_is_xui, test_landing_text,
    test_result_text, test_summary,
)
from ..xui import XUIClient
from .. import wheel as wheelmod
from ..payments import crypto as crypto_pay
import asyncio

PAYER_CARD_PROMPT = (
    "💳 <b>یک قدم تا فاکتور</b>\n\n"
    "برای تطبیق واریزی، شماره کارتی که با آن پرداخت می‌کنید را ارسال کنید.\n"
    "مبلغ باید از همین کارت واریز شود تا سفارش سریع‌تر تأیید شود.\n"
    "اگر می‌خواهید از کیف پول پرداخت کنید، دکمه «پرداخت از کیف پول» را بزنید.\n\n"
    f"مثال: {card_code('6037991122334455')}"
)


def payer_card_kb(oid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [user_button(
            "⚡ پرداخت از کیف پول",
            callback_data=f"u:walletpay:{oid}",
            style="success",
            icon_custom_emoji_id=CUSTOM_EMOJI_RECEIPT_ID,
        )],
        [user_button("❌ انصراف", callback_data="u:cancel", style="danger")],
        [user_button("↩️ بازگشت به سفارش", callback_data=f"u:order:{oid}", style="danger")],
    ])


async def show_payment_step(q, uid: int, oid: int, *, prefix: str = "") -> None:
    """Show the invoice — but only once the payer's own card is on file.

    That card is what lets an admin match an incoming transfer to this order
    instead of guessing between two receipts of the same amount, so it is
    collected *before* the invoice, not as an afterthought.
    """
    o = get_order(oid)
    if not o or int(o["user_id"]) != int(uid):
        await answer(q, "سفارش معتبر نیست.", True)
        return
    lead = f"{prefix}\n\n" if prefix else ""
    if o["status"] not in (AWAIT_RECEIPT, REJECTED):
        await edit(q, lead + user_order_text(o), InlineKeyboardMarkup([
            [user_button("↩️ سفارش‌های من", callback_data="u:orders", style="danger")]
        ]))
        return
    if not str(o["payer_card"] or ""):
        set_action(uid, "payer_card", str(oid))
        await edit(q, lead + PAYER_CARD_PROMPT, payer_card_kb(oid))
        return
    clear_action(uid)
    await edit(q, lead + payment_text(o), payment_kb(oid))

async def render_wheel(q, uid: int) -> None:
    """The wheel screen: prize table, price, and a spin button honouring cooldown."""
    cfg = wheel_settings()
    if not cfg["enabled"]:
        await edit(q, "🎡 گردونه شانس فعلاً غیرفعال است.", main_kb(uid))
        return

    wait = wheel_cooldown_remaining(uid, cfg["cooldown_hours"])
    cost_text = "رایگان" if not cfg["cost"] else money(cfg["cost"])
    lines = [
        "🎡 <b>گردونه شانس</b>",
        "",
        wheelmod.sector_table(cfg["prizes"]),
        "",
        f"💵 هر چرخش: <b>{cost_text}</b>",
    ]
    if cfg["cooldown_hours"]:
        lines.append(f"⏱ هر {cfg['cooldown_hours']} ساعت یک بار")
    if wait:
        lines.append(f"⏳ چرخش بعدی: <b>{human_wait(wait)}</b> دیگر")

    rows = []
    if not wait:
        rows.append([user_button("🎡 بچرخان", callback_data="u:wspin", style="success")])
    rows.append([user_menu_button("home", "منوی اصلی", callback_data="u:home", style="primary")])
    await edit(q, "\n".join(lines), InlineKeyboardMarkup(rows))


def _test_landing_kb() -> InlineKeyboardMarkup:
    """Buttons for the pre-claim free-test page."""
    rows = [[user_button("🎁 دریافت اکانت تست", callback_data="u:testclaim", style="success")]]
    cat = test_category()
    if cat:
        rows.append([user_button(
            "🛍️ پلن‌های این دسته",
            callback_data=f"u:cat:{int(cat['id'])}",
            style="primary",
        )])
    rows.append([user_button("🏠 منوی اصلی", callback_data="u:home", style="danger")])
    return InlineKeyboardMarkup(rows)


async def _render_test_claim(q, old_claim) -> None:
    await edit(
        q,
        f"🧪 <b>اکانت تست شما ({ltr(test_summary())})</b>\n\n"
        "تست قبلاً برای این حساب صادر شده است:\n\n"
        f"<code>{esc(old_claim['config_text'])}</code>\n\n"
        "🔒 هر حساب تلگرام فقط یک بار تست دریافت می‌کند.",
        InlineKeyboardMarkup([
            [user_button("🛍️ خرید سرویس", callback_data="u:plans", style="success")],
            [user_button("🏠 منوی اصلی", callback_data="u:home", style="danger")],
        ]),
    )


def _is_invoice_month(value) -> bool:
    """``YYYY-MM`` Jalali month key (distinct from the numeric order id)."""
    text = str(value or "")
    return len(text) == 7 and text[4] == "-" and text[:4].isdigit() and text[5:].isdigit()


def _order_subscription_url(order):
    """Subscription URL for a completed order, or "" when there is none."""
    try:
        from ..features.service_link import subscription_url_for_order

        return subscription_url_for_order(order)
    except Exception:
        return ""


def _subscription_screen_kb(oid: int, has_qr: bool):
    rows = []
    if has_qr:
        rows.append([user_button("🔳 QR اشتراک", callback_data=f"u:subqr:{oid}", style="success")])
    rows.append([user_button("📲 راه‌نمای اتصال", callback_data="u:install", style="primary")])
    rows.append([user_button("↩️ سفارش", callback_data=f"u:order:{oid}", style="danger")])
    rows.append([user_button("🏠 منوی اصلی", callback_data="u:home", style="danger")])
    return InlineKeyboardMarkup(rows)


async def user_callback(q, context, data: str):
    uid = q.from_user.id

    # An admin who dropped an admin text prompt (price edit, add product…)
    # and came back to the shop must not have their next message hijacked by
    # that stale admin action.
    if data != JOIN_CALLBACK:
        _stale = get_action(uid)
        if _stale and is_admin_action(_stale["action"]):
            clear_action(uid)
        elif (
            _stale
            and _stale["action"] == "service_alias"
            and not data.startswith("u:svcname")
        ):
            # Leaving the rename prompt by pressing any other button disarms it,
            # so a later message can never rename the service by accident.
            clear_action(uid)

    if data == JOIN_CALLBACK:
        # Re-check with a fresh API call, then either let them in or repeat the prompt.
        invalidate(uid)
        if await is_member(context.bot, uid, use_cache=False):
            await edit(
                q,
                f"✅ عضویت تأیید شد.\n\n{home_text(uid)}",
                main_kb(uid),
            )
        else:
            missing = await missing_channels(context.bot, uid)
            await edit(q, join_prompt_text(missing or None), join_keyboard(missing or None))
        return

    if data == "u:home":
        clear_action(uid)
        await edit(q, home_text(uid), main_kb(uid))
        return

    if data == "u:cancel":
        clear_action(uid)
        await edit(q, "✅ عملیات لغو شد.\n\nاز منوی اصلی ادامه بده:", main_kb(uid))
        return

    if data == "u:wallet":
        from ..i18n import t_user

        bal = wallet_balance(uid)
        txs = wallet_transactions(uid, 8)
        lines = [
            t_user(uid, "wallet.title", brand=esc(brand())),
            "\n" + t_user(uid, "wallet.balance", amount=money(bal)),
        ]
        if txs:
            lines.append("\n" + t_user(uid, "wallet.last_tx"))
            for tx in txs:
                sign = "+" if int(tx["amount"]) >= 0 else ""
                lines.append(
                    f"{sign}{money(tx['amount'])} • {esc(tx_label(tx['tx_type'], int(uid)))}"
                    f" • {esc(jalali_date(tx['created_at']))}"
                )

        await edit(
            q,
            "\n".join(lines),
            InlineKeyboardMarkup([
                [user_button(t_user(uid, "btn.topup"), callback_data="u:wtopupmenu", style="success")],
                [user_button(t_user(uid, "btn.bonus_code"), callback_data="u:bonus", style="success")],
                [user_button(t_user(uid, "btn.loyalty"), callback_data="u:loyalty", style="primary")],
                [user_menu_button("home", t_user(uid, "btn.home"), callback_data="u:home", style="danger")],
            ])
        )
        return

    if data == "u:wheel":
        await render_wheel(q, uid)
        return

    if data == "u:wspin":
        await answer(q)
        ok, msg, result = spin_wheel(uid)
        if not ok:
            await answer(q, msg, True)
            await render_wheel(q, uid)
            return

        prize = result["prize"]
        caption = (
            "🎡 <b>گردونه چرخید!</b>\n\n"
            f"🎯 {esc(wheelmod.prize_description(prize))}"
        )
        if result.get("coupon_code"):
            caption += (
                f"\n\n🎟 کد اختصاصی شما: <code>{esc(result['coupon_code'])}</code>"
                "\nیک‌بار مصرف • تا ۷ روز"
            )
        caption += f"\n\n💰 موجودی: <b>{money(result['balance'])}</b>"
        caption = premium_html(caption)
        kb = InlineKeyboardMarkup([
            [user_button("🛍️ خرید سرویس", callback_data="u:plans", style="primary")],
            [user_menu_button("home", "منوی اصلی", callback_data="u:home", style="primary")],
        ])

        chat_id = getattr(getattr(q, "message", None), "chat_id", None)
        delivered = False
        if chat_id is not None:
            animation = wheelmod.wheel_animation(result["prizes"], result["sector"])
            image = None if animation is not None else wheelmod.wheel_image(
                result["prizes"], result["sector"]
            )
            try:
                if animation is not None:
                    await context.bot.send_animation(
                        chat_id=chat_id, animation=animation,
                        caption=caption, parse_mode="HTML", reply_markup=kb,
                    )
                    delivered = True
                elif image is not None:
                    await context.bot.send_photo(
                        chat_id=chat_id, photo=image,
                        caption=caption, parse_mode="HTML", reply_markup=kb,
                    )
                    delivered = True
            except TelegramError:
                # Media is decoration; the prize must never be lost to it.
                delivered = False
        if not delivered:
            await q.message.reply_text(caption, parse_mode="HTML", reply_markup=kb)

        await render_wheel(q, uid)
        return

    if data == "u:bonus":
        set_action(uid, "bonus_code")
        await edit(
            q,
            "🎁 <b>ثبت کد هدیه</b>\n\n"
            "کد هدیه را در یک پیام بفرست تا مبلغش مستقیم به کیف پول اضافه شود.",
            InlineKeyboardMarkup([
                [user_button("↩️ بازگشت به کیف پول", callback_data="u:wallet", style="primary")],
            ]),
        )
        return

    if data == "u:wtopupmenu":
        minimum = max(1000, to_int(setting("wallet_min_topup", "50000")) or 50000)
        await edit(
            q,
            "➕ <b>شارژ حساب</b>\n\n"
            f"حداقل مبلغ شارژ: <b>{money(minimum)}</b>\n"
            "یک مبلغ آماده انتخاب کن یا مبلغ دلخواهت رو وارد کن:",
            InlineKeyboardMarkup([
                [
                    user_button("50 هزار", callback_data="u:wtopup:50000", style="success"),
                    user_button("100 هزار", callback_data="u:wtopup:100000", style="success"),
                ],
                [
                    user_button("200 هزار", callback_data="u:wtopup:200000", style="success"),
                    user_button("500 هزار", callback_data="u:wtopup:500000", style="success"),
                ],
                [user_button("✍️ مبلغ دلخواه", callback_data="u:wtopupcustom", style="primary")],
                [user_menu_button("wallet", "بازگشت به کیف پول", callback_data="u:wallet", style="danger")],
            ])
        )
        return

    if data == "u:wtopupcustom":
        set_action(uid, "wallet_topup_amount")
        minimum = max(1000, to_int(setting("wallet_min_topup", "50000")) or 50000)
        await edit(
            q,
            "✍️ <b>مبلغ دلخواه شارژ</b>\n\n"
            f"مبلغ را فقط به تومان بفرست.\nحداقل: <b>{money(minimum)}</b>\n\n"
            "مثال: <code>350000</code>",
            InlineKeyboardMarkup([
                [user_button("❌ انصراف", callback_data="u:cancel", style="danger")]
            ])
        )
        return

    if data.startswith("u:wtopup:"):
        amount = to_int(data.rsplit(":", 1)[1])
        minimum = max(1000, to_int(setting("wallet_min_topup", "50000")) or 50000)
        if amount is None or amount < minimum or amount > 100_000_000:
            await answer(q, "مبلغ شارژ معتبر نیست.", True)
            return
        existing_topup = open_wallet_topup(uid)
        if existing_topup:
            if existing_topup["status"] == "awaiting_receipt":
                set_action(uid, "wallet_receipt", str(existing_topup["id"]))
                await edit(
                    q,
                    f"💳 <b>درخواست شارژ باز #{existing_topup['id']}</b>\n\n"
                    f"💰 مبلغ: <b>{money(existing_topup['amount'])}</b>\n"
                    f"{active_card_block()}\n\n"
                    "عکس فیش را همین‌جا ارسال کن.",
                    InlineKeyboardMarkup([[user_button("❌ انصراف", callback_data="u:cancel", style="danger")]])
                )
            else:
                await answer(q, f"درخواست شارژ #{existing_topup['id']} در انتظار تأیید ادمین است.", True)
            return
        if wallet_topup_open_count(uid) >= 2:
            await answer(q, "درخواست شارژ باز زیادی داری.", True)
            return
        tid = create_wallet_topup(uid, amount)
        set_action(uid, "wallet_receipt", str(tid))
        await edit(
            q,
            f"💳 <b>شارژ کیف پول #{tid}</b>\n\n"
            f"💰 مبلغ: <b>{money(amount)}</b>\n"
            f"{active_card_block()}\n\n"
            "بعد از واریز، عکس فیش را همین‌جا بفرست.",
            InlineKeyboardMarkup([[user_button("❌ انصراف", callback_data="u:cancel", style="danger")]])
        )
        return

    if data == "u:vip":
        await edit(
            q,
            f"👑 <b>باشگاه مشتریان {esc(brand())}</b>\n\n" + vip_progress_text(uid) +
            "\n\nسطح‌بندی بر اساس خریدهای موفق شماست. ادمین می‌تواند برای VIPها پیام‌ها، کمپین‌ها و مزایای اختصاصی اجرا کند.",
            InlineKeyboardMarkup([
                [user_button("🛒 خرید سرویس", callback_data="u:plans", style="success")],
                [user_button("🏠 منوی اصلی", callback_data="u:home", style="danger")],
            ])
        )
        return

    if data == "u:gift":
        set_action(uid, "gift_redeem")
        await edit(
            q,
            f"🎁 <b>دریافت هدیه</b>\n\nکد هدیه {esc(brand())} را ارسال کن.",
            InlineKeyboardMarkup([[user_button("❌ انصراف", callback_data="u:cancel", style="danger")]])
        )
        return

    if data == "u:invoice":
        from ..features import invoices as inv

        rows = [
            [user_button(label, callback_data=f"u:invoice:{key}", style="primary")]
            for key, label in inv.month_options(3)
        ]
        rows.append([user_button("↩️ حساب من", callback_data="u:account", style="danger")])
        await edit(
            q,
            "🧾 <b>صورتحساب ماهانه</b>\n\n"
            "ماه موردنظر را انتخاب کن تا فایل CSV سفارش‌ها و تراکنش‌های کیف پول ارسال شود.",
            InlineKeyboardMarkup(rows),
        )
        return

    if data.startswith("u:invoice:") and _is_invoice_month(data.rsplit(":", 1)[1]):
        from ..features import invoices as inv

        key = data.rsplit(":", 1)[1]
        try:
            blob, filename = inv.build_invoice_csv(int(uid), key)
        except Exception:
            await answer(q, "ساخت صورتحساب ناموفق بود؛ دوباره تلاش کن.", True)
            return
        try:
            await context.bot.send_document(
                chat_id=int(uid),
                document=blob,
                filename=filename,
                caption=inv.invoice_caption(key),
                parse_mode="HTML",
            )
        except Exception:
            await edit(
                q,
                "🧾 <b>صورتحساب ماهانه</b>\n\n"
                "ارسال فایل در این لحظه ممکن نشد؛ کمی بعد دوباره تلاش کن.",
                InlineKeyboardMarkup([[user_button("🔄 تلاش دوباره", callback_data=f"u:invoice:{key}", style="primary")]]),
            )
            return
        await answer(q, "صورتحساب ارسال شد.", False)
        return

    if data.startswith("u:invoice:"):
        oid = to_int(data.rsplit(":", 1)[1])
        o = get_order(oid) if oid is not None else None
        if not o or int(o["user_id"]) != uid or o["status"] != COMPLETED:
            await answer(q, "فاکتور قابل نمایش نیست.", True)
            return
        await edit(q, invoice_text(o), InlineKeyboardMarkup([
            [user_button("↩️ سفارش", callback_data=f"u:order:{oid}", style="danger")]
        ]))
        return

    if data == "u:test":
        old_claim = get_test_claim(uid)
        if old_claim:
            await _render_test_claim(q, old_claim)
            return
        await edit(q, test_landing_text(), _test_landing_kb())
        return

    if data == "u:testclaim":
        old_claim = get_test_claim(uid)
        if old_claim:
            await _render_test_claim(q, old_claim)
            return

        review = get_test_review(uid)
        if review and review["status"] == "pending":
            await edit(
                q,
                "🛡️ <b>درخواست تست شما در حال بررسی است</b>\n\n"
                "برای جلوگیری از دریافت چندباره تست با چند حساب، "
                "این درخواست نیاز به تأیید دستی ادمین دارد.\n"
                "بعد از تأیید، اکانت تست برای شما ارسال می‌شود.",
                home_kb()
            )
            return

        if review and review["status"] == "rejected":
            await edit(
                q,
                "⛔ <b>درخواست اکانت تست تأیید نشد.</b>\n\n"
                "این محدودیت فقط مربوط به تست رایگان است و روی خرید سرویس اثری ندارد.",
                InlineKeyboardMarkup([
                    [user_button("🆘 پشتیبانی", callback_data="u:support", style="danger")],
                    [user_button("🏠 منوی اصلی", callback_data="u:home", style="danger")],
                ])
            )
            return

        risk_reason = automatic_test_risk_reason(uid)
        if risk_reason:
            created = ensure_test_review(uid, risk_reason)
            urow = get_user(uid)

            if created:
                try:
                    await notify_admins(
                        context, CAP_PANEL,
                        (
                            "🚨 <b>درخواست تست نیازمند تأیید</b>\n\n"
                            f"👤 کاربر: <b>{esc(urow['full_name'] if urow else uid)}</b>\n"
                            f"🆔 <code>{uid}</code>\n"
                            f"🔗 {esc(username_text(urow['username'] if urow else ''))}\n\n"
                            f"⚠️ دلیل بررسی: {esc(risk_reason)}\n\n"
                            "هیچ کانفیگ تستی هنوز مصرف نشده است."
                        ),
                        reply_markup=InlineKeyboardMarkup([
                            [
                                InlineKeyboardButton("✅ تأیید تست", callback_data=f"a:testapprove:{uid}", style="success"),
                                InlineKeyboardButton("❌ رد تست", callback_data=f"a:testreject:{uid}", style="danger"),
                            ],
                            [InlineKeyboardButton("👤 پروفایل کاربر", callback_data=f"a:user:{uid}")],
                        ])
                    )
                except TelegramError:
                    pass

            await edit(
                q,
                "🛡️ <b>اکانت تست شما نیاز به تأیید ادمین دارد</b>\n\n"
                "برای جلوگیری از سوءاستفاده و دریافت تست با چند حساب، "
                "این درخواست برای بررسی دستی ارسال شد.\n"
                "در صورت تأیید، تست برای شما ارسال می‌شود.",
                home_kb()
            )
            return

        ok, payload = await issue_test(XUIClient(), uid, context.bot)
        if not ok:
            if payload == "out_of_stock":
                await edit(
                    q,
                    "🧪 <b>اکانت تست</b>\n\nفعلاً اکانت تست نداریم.",
                    InlineKeyboardMarkup([
                        [user_button("🔄 بررسی موجودی", callback_data="u:test", style="primary")],
                        [user_button("🏠 منوی اصلی", callback_data="u:home", style="danger")],
                    ])
                )
            elif payload == "already_claimed":
                await edit(q, "🧪 <b>اکانت تست</b>\n\nاین حساب قبلاً تست گرفته است.", home_kb())
            elif str(payload).startswith("provision_failed"):
                await edit(
                    q,
                    "⚠️ <b>صدور تست انجام نشد</b>\n\n"
                    "مشکلی در ساخت اکانت پیش آمد؛ لطفاً به پشتیبانی اطلاع بده.",
                    home_kb(),
                )
            else:
                await edit(q, f"🧪 <b>اکانت تست</b>\n\n{esc(payload)}", home_kb())
            return

        if not test_is_xui():
            await check_test_low_stock(context.bot)

        await edit(
            q,
            test_result_text(payload),
            InlineKeyboardMarkup([
                [user_button("🛍️ خرید سرویس", callback_data="u:plans", style="success")],
                [user_button("🏠 منوی اصلی", callback_data="u:home", style="danger")],
            ])
        )
        return

    if data == "u:account":
        await edit(
            q,
            account_text(q.from_user),
            account_kb(int(uid)),
        )
        return

    if data.startswith("u:setlang:"):
        from ..i18n import CATALOG, t_user

        code = data.rsplit(":", 1)[1].strip().lower()
        if code not in CATALOG:
            await answer(q, "زبان پشتیبانی نمی‌شود.", True)
            return
        set_user_language(uid, code)
        audit(uid, "user_language", code)
        await answer(
            q, t_user(uid, "lang.saved", name=t_user(uid, f"lang.{code}")), False
        )
        await edit(q, home_text(int(uid)), main_kb(int(uid)))
        return

    if data == "u:settings":
        from ..features import profile as profile_mod

        await edit(q, profile_mod.profile_text(int(uid)), profile_mod.profile_kb(int(uid)))
        return

    if data == "u:settings:reminders":
        from ..features import profile as profile_mod
        from ..i18n import t_user

        new_state = not user_wants_reminders(uid)
        set_user_reminders(uid, new_state)
        audit(uid, "user_reminders", "on" if new_state else "off")
        await answer(
            q,
            t_user(uid, "settings.reminders_saved_on" if new_state else "settings.reminders_saved_off"),
            False,
        )
        await edit(q, profile_mod.profile_text(int(uid)), profile_mod.profile_kb(int(uid)))
        return

    if data == "u:settings:export":
        from ..features import profile as profile_mod
        from ..i18n import t_user

        try:
            blob, filename = profile_mod.export_user_data(int(uid))
        except Exception:
            await answer(q, t_user(uid, "settings.export_failed"), True)
            return
        try:
            await context.bot.send_document(
                chat_id=int(uid),
                document=blob,
                filename=filename,
                caption=t_user(uid, "settings.export_caption"),
            )
        except Exception:
            await answer(q, t_user(uid, "settings.export_failed"), True)
            return
        await answer(q, t_user(uid, "settings.export_caption"), False)
        return

    if data == "u:lang":
        from ..i18n import CATALOG, language_for, t
        current = language_for(uid)
        names = {"fa": t("lang.fa", lang=current), "en": t("lang.en", lang=current)}
        rows = []
        for code in CATALOG:
            label = names.get(code, code)
            if code == current:
                label = f"✅ {label}"
            rows.append([user_button(label, callback_data=f"u:lang:{code}", style="primary")])
        rows.append([user_button(t("common.back", lang=current), callback_data="u:account", style="danger")])
        await edit(
            q,
            f"🌐 <b>{esc(t('lang.title', lang=current))}</b>\n\n"
            f"{esc(t('lang.current', lang=current, name=names.get(current, current)))}\n"
            f"{esc(t('lang.choose', lang=current))}",
            InlineKeyboardMarkup(rows),
        )
        return

    if data.startswith("u:lang:"):
        from ..i18n import CATALOG, t
        code = data.rsplit(":", 1)[1].strip().lower()
        if code not in CATALOG:
            await answer(q, "زبان پشتیبانی نمی‌شود.", True)
            return
        set_user_language(uid, code)
        name = t(f"lang.{code}", lang=code)
        await edit(
            q,
            f"🌐 <b>{esc(t('lang.title', lang=code))}</b>\n\n"
            f"{esc(t('lang.saved', lang=code, name=name))}",
            InlineKeyboardMarkup([
                [user_button(t("common.back", lang=code), callback_data="u:account", style="primary")],
                [user_button(t("common.main_menu", lang=code), callback_data="u:home", style="danger")],
            ]),
        )
        return

    if data == "u:services":
        from ..i18n import t_user

        services = delivered_services(uid)
        gifts = received_gifts(uid)
        if not services and not gifts:
            await edit(
                q,
                f"{t_user(uid, 'services.title_empty')}\n\n"
                f"{t_user(uid, 'services.empty')}",
                InlineKeyboardMarkup([
                    [user_button(f"🛒 {t_user(uid, 'btn.shop')}", callback_data="u:plans", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_SHOP_ID)],
                    [user_button(t_user(uid, "btn.home"), callback_data="u:home", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_HOME_ID)],
                ])
            )
            return
        rows = []
        active_n = 0
        for o in services:
            exp = parse_db_dt(o["expires_at"])
            active = bool(exp and exp > iran_now() and service_state(o) == "فعال ✅")
            active_n += int(active)
            tail = t_user(uid, "services.until", date=jalali_date(exp)) if exp else t_user(uid, "services.delivered")
            if int(o["auto_renew"] or 0):
                tail += " • 🔁"
            rows.append([
                user_button(
                    (
                        f"💎 {o['service_alias']} • {tail}"
                        if str(o["service_alias"] or "").strip()
                        else f"💎 #{o['id']} • {o['plan_title']} • {tail}"
                    ),
                    callback_data=f"u:order:{o['id']}",
                    style="success" if active else "danger",
                    icon_custom_emoji_id=CUSTOM_EMOJI_SERVICE_ID,
                )
            ])
        for g in gifts:
            exp = parse_db_dt(g["expires_at"])
            remote_ok = str(g["xui_remote_status"] or "active") == "active"
            active = bool(exp and exp > iran_now() and remote_ok)
            active_n += int(active)
            tail = t_user(uid, "services.until", date=jalali_date(exp)) if exp else t_user(uid, "services.gift")
            rows.append([
                user_button(
                    t_user(uid, "services.gift_item", plan=g['plan_title'], tail=tail),
                    callback_data=f"u:giftservice:{g['id']}",
                    style="success" if active else "danger",
                    icon_custom_emoji_id=CUSTOM_EMOJI_COUPON_ID,
                )
            ])
        rows.append([user_button(t_user(uid, "btn.home"), callback_data="u:home", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_HOME_ID)])
        await edit(
            q,
            f"{t_user(uid, 'services.title')}\n\n"
            + t_user(uid, "services.summary", active=active_n, own=len(services), gifts=len(gifts)) + "\n"
            + t_user(uid, "services.pick"),
            InlineKeyboardMarkup(rows)
        )
        return

    if data.startswith("u:giftservice:"):
        gid = to_int(data.rsplit(":", 1)[1])
        g = received_gift(gid, uid) if gid is not None else None
        if not g:
            await answer(q, "هدیه پیدا نشد.", True)
            return
        gift_rows = []
        if xui_service_for_order(int(g["order_id"])):
            gift_rows.append([user_button("🔄 وضعیت لحظه‌ای سرویس", callback_data=f"u:xui:{g['order_id']}", style="primary")])
        gift_rows += [
            [user_button("🛒 خرید سرویس", callback_data="u:plans", style="success")],
            [user_button("↩️ سرویس‌های من", callback_data="u:services", style="danger")],
        ]
        gift_kb = InlineKeyboardMarkup(gift_rows)
        gift_config = str(g["delivered_config"] or "")
        if len(gift_config) > 1800:
            try:
                await send_protected_credential(
                    context.bot,
                    uid,
                    "🎁 <b>سرویس هدیه دریافتی</b>\n"
                    f"📦 {esc(g['plan_title'])}\n"
                    f"📅 پایان اعتبار: <b>{jalali_date(g['expires_at'])}</b>",
                    gift_config,
                    f"zankode_gift_{g['id']}.txt",
                    reply_markup=gift_kb,
                )
            except TelegramError:
                await answer(q, "ارسال کانفیگ ناموفق بود؛ دوباره تلاش کن.", True)
            return
        await edit(
            q,
            "🎁 <b>سرویس هدیه دریافتی</b>\n\n"
            f"📦 {esc(g['plan_title'])}\n"
            f"📅 پایان اعتبار: <b>{jalali_date(g['expires_at'])}</b>\n\n"
            "🔐 کانفیگ:\n"
            f"<code>{esc(gift_config)}</code>",
            gift_kb,
        )
        return

    if data == "u:referral":
        bot_username = context.bot.username
        if not bot_username:
            me = await context.bot.get_me()
            bot_username = me.username

        stats = referral_stats(uid)
        await edit(
            q,
            referral_text(uid, bot_username),
            referral_kb(uid, bot_username, claimable=stats["claimable"]),
        )
        return

    if data == "u:refclaim":
        ok, result = claim_referral_reward(uid)
        milestone = referral_stats(uid)
        bot_username = context.bot.username or ""
        if not ok:
            await answer(q, result, True)
            await edit(
                q,
                referral_text(uid, bot_username),
                referral_kb(uid, bot_username, claimable=milestone["claimable"]),
            )
            return
        await answer(q, "🎉 جایزه مرحله صادر شد.")
        await edit(
            q,
            "🎁 <b>جایزه مرحله‌ای صادر شد</b>\n\n"
            f"🎟 کد تخفیف اختصاصی شما:\n<code>{esc(result)}</code>\n\n"
            f"💯 درصد تخفیف: <b>{milestone['reward_percent']}٪</b>\n"
            f"⏳ اعتبار: <b>{REFERRAL_REWARD_VALID_DAYS} روز</b>\n"
            "این کد فقط برای حساب شما کار می‌کند و یک‌بار مصرف است.\n\n"
            + referral_milestone_hint(milestone),
            InlineKeyboardMarkup([
                [user_button("🎁 دعوت دوستان", callback_data="u:referral", style="success")],
                [user_button("🛒 خرید سرویس", callback_data="u:plans", style="primary")],
                [user_button("🏠 منوی اصلی", callback_data="u:home", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_HOME_ID)],
            ]),
        )
        return

    if data == "u:refrewards":
        rewards = referral_reward_rows(uid)
        stats = referral_stats(uid)
        if not rewards:
            await edit(
                q,
                "🏆 <b>جایزه‌های من</b>\n\nهنوز جایزه مرحله‌ای نگرفته‌ای.\n"
                + referral_milestone_hint(stats),
                InlineKeyboardMarkup([
                    [user_button("🎁 دعوت دوستان", callback_data="u:referral", style="success")],
                    [user_button("🏠 منوی اصلی", callback_data="u:home", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_HOME_ID)],
                ])
            )
            return

        lines = ["🏆 <b>جایزه‌های من</b>\n"]
        for r in rewards[:10]:
            state = "✅ استفاده‌شده" if r["used_at"] else "🎟 آماده استفاده"
            lines.append(
                f"\nمرحله {r['milestone']} • {state}\n"
                f"<code>{esc(r['coupon_code'])}</code> • {esc(jalali_date(r['created_at']))}"
            )
        lines.append("\n" + referral_milestone_hint(stats))

        await edit(
            q,
            "\n".join(lines),
            InlineKeyboardMarkup([
                [user_button("🎁 دعوت دوستان", callback_data="u:referral", style="success")],
                [user_button("🛒 خرید سرویس", callback_data="u:plans", style="primary")],
                [user_button("🏠 منوی اصلی", callback_data="u:home", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_HOME_ID)],
            ])
        )
        return

    if data == "u:plans":
        if not active_plans():
            await edit(q, "📭 فعلاً پلن فعالی نداریم.", home_kb())
            return
        await edit(q, "🛒 <b>انتخاب سرویس</b>\n\nدسته‌بندی موردنظرت رو انتخاب کن:", catalog_root_kb())
        return

    if data.startswith("u:cat:"):
        cid = to_int(data.rsplit(":", 1)[1])
        if cid is None:
            await answer(q, "دسته معتبر نیست.", True)
            return
        if cid == 0:
            products = products_with_plans(active_only=True, category_id=0)
            title = "سایر"
        else:
            cat = get_plan_category(int(cid))
            products = (
                products_with_plans(active_only=True, category_id=int(cid))
                if cat and int(cat["is_active"] or 0) else []
            )
            title = str(cat["title"]) if cat else ""
        if not products:
            await answer(q, "محصولی در این دسته نیست.", True)
            return
        await edit(q, f"🗂 <b>{esc(title)}</b>\n\nمحصول موردنظرت رو انتخاب کن:", category_products_kb(int(cid)))
        return

    if data.startswith("u:product:"):
        pid = to_int(data.rsplit(":", 1)[1])
        pr = get_product(int(pid)) if pid is not None else None
        if not pr or not int(pr["is_active"] or 0):
            await answer(q, "محصول معتبر نیست.", True)
            return
        if not plans_for_product(int(pid), active_only=True):
            await answer(q, "این محصول فعلاً پلن فعالی ندارد.", True)
            return
        kind = str(pr["kind"] or "vpn")
        desc = str(pr["description"] or "").strip()
        body = (
            f"🧩 <b>{esc(pr['title'])}</b>\n\n"
            f"🏷 نوع: <b>{PLAN_KINDS.get(kind, kind)}</b>\n"
            + (f"📝 {esc(desc)}\n" if desc else "")
            + "\nتنوع/پلن موردنظرت رو انتخاب کن:"
        )
        await edit(q, body, product_plans_kb(int(pid)))
        return

    if data.startswith("u:plan:"):
        pid = to_int(data.rsplit(":", 1)[1])
        p = get_plan(int(pid)) if pid is not None else None
        if not p or not p["is_active"]:
            await answer(q, "پلن معتبر نیست.", True)
            return
        is_manual = plan_is_manual(p)
        is_xui = plan_is_xui(p)
        kind = str(p["product_kind"] or "vpn")
        show_vpn_specs = is_xui or kind == "vpn"
        instant = (not is_manual) and stock_count(int(pid)) > 0 and setting_on("auto_delivery")
        cap = plan_capacity_state(p)
        cap_line = ""
        if cap["limit"] > 0:
            cap_line = (
                f"\n📦 ظرفیت: <b>{cap['sold']}</b> از <b>{cap['limit']}</b>"
                + ("" if not cap["sold_out"] else " • تکمیل شد ⛔")
            )
        plan_name = str(p["display_title"] or p["title"] or "")
        description = str(p["product_description"] or p["description"] or "").strip()
        expiry_label = "♾ بدون انقضا" if plan_has_no_expiry(p) else fmt_days(p["duration_days"] or 30)
        if is_manual:
            delivery_text = "تحویل دستی توسط ادمین بعد از تأیید"
        elif instant:
            delivery_text = "فوری بعد از تأیید"
        else:
            delivery_text = "پس از تأیید ادمین"
        spec_lines = ""
        if show_vpn_specs:
            spec_lines = (
                f"📊 حجم: <b>{fmt_gb(p['xui_traffic_gb'])}</b>\n"
                f"📱 تعداد کاربر همزمان: <b>{int(p['xui_ip_limit'] or 1)}</b>\n"
            )
        renew_line = "" if plan_allows_renew(p) else "\n🔄 این پلن قابل تمدید نیست."
        buy_rows = []
        if cap["sold_out"]:
            buy_rows.append([
                user_button("⛔ ظرفیت این پلن تکمیل شده", callback_data="u:plans", style="danger")
            ])
        else:
            buy_rows.append([
                user_button("✅ ثبت سفارش", callback_data=f"u:buy:{pid}", style="success", icon_custom_emoji_id=CUSTOM_EMOJI_SHOP_ID)
            ])
            buy_rows.append([
                user_button("🎁 خرید این سرویس برای هدیه", callback_data=f"u:giftbuy:{pid}", style="primary")
            ])
        back_cb = f"u:product:{p['product_id']}" if p["product_id"] else "u:plans"
        back_label = "↩️ بازگشت به محصول" if p["product_id"] else "↩️ بازگشت به پلن‌ها"
        buy_rows.append([
            user_button(back_label, callback_data=back_cb, style="danger")
        ])
        await edit(
            q,
            f"💎 <b>{esc(plan_name)}</b>\n\n"
            f"💰 قیمت: <b>{money(p['price'])}</b>\n"
            f"📅 اعتبار: <b>{expiry_label}</b>\n"
            + spec_lines
            + (f"📝 {esc(description)}\n" if description else "")
            + f"⚡ تحویل: {delivery_text}"
            + cap_line + renew_line,
            InlineKeyboardMarkup(buy_rows)
        )
        return

    if data.startswith("u:giftbuy:"):
        if rate_limit(context, uid, "order_create", ORDER_CREATE_COOLDOWN):
            await answer(q, "چند ثانیه صبر کن.", True)
            return
        pid = to_int(data.rsplit(":", 1)[1])
        p = get_plan(pid) if pid is not None else None
        if not p or not p["is_active"]:
            await answer(q, "پلن معتبر نیست.", True)
            return
        if plan_capacity_state(p)["sold_out"]:
            await answer(q, "ظرفیت این پلن تکمیل شده است.", True)
            return
        if count_open_orders(uid) >= MAX_OPEN_ORDERS_PER_USER:
            await answer(q, f"حداکثر {MAX_OPEN_ORDERS_PER_USER} سفارش باز مجاز است.", True)
            return
        purchase_dt, time_source = await time_ir_now()
        oid = create_order(uid, p, purchase_dt, time_source, is_gift=True)
        audit(uid, "gift_order_create", f"order={oid}")
        await show_payment_step(
            q, uid, oid,
            prefix=(
                "🎁 <b>سفارش هدیه ثبت شد</b>\n"
                "بعد از پرداخت، کانفیگ برای خودت نمایش داده نمی‌شود؛ یک کد هدیه دریافت می‌کنی "
                "که به شخص موردنظر می‌فرستی."
            ),
        )
        return

    if data.startswith("u:buy:"):
        if rate_limit(context, uid, "order_create", ORDER_CREATE_COOLDOWN):
            await answer(q, "چند ثانیه صبر کن و دوباره تلاش کن.", True)
            return

        pid = to_int(data.rsplit(":", 1)[1])
        p = get_plan(pid) if pid is not None else None
        if not p or not p["is_active"]:
            await answer(q, "پلن معتبر نیست.", True)
            return

        existing = reusable_open_order(uid, int(pid))
        if existing:
            await show_payment_step(
                q, uid, int(existing["id"]),
                prefix="🧾 <b>برای همین پلن یک سفارش باز داری.</b>",
            )
            return

        if plan_capacity_state(p)["sold_out"]:
            await answer(q, "ظرفیت این پلن تکمیل شده است.", True)
            return

        if count_open_orders(uid) >= MAX_OPEN_ORDERS_PER_USER:
            await answer(
                q,
                f"حداکثر {MAX_OPEN_ORDERS_PER_USER} سفارش باز می‌تونی داشته باشی. "
                "اول سفارش‌های قبلی رو تکمیل کن.",
                True
            )
            return

        purchase_dt, time_source = await time_ir_now()
        oid = create_order(uid, p, purchase_dt, time_source)
        audit(uid, "order_create", f"order={oid},source={time_source}")
        await show_payment_step(q, uid, oid)
        return

    if data.startswith("u:renewfast:"):
        parent_oid = to_int(data.rsplit(":", 1)[1])
        parent = get_order(parent_oid) if parent_oid is not None else None
        if not parent or int(parent["user_id"]) != uid or parent["status"] != COMPLETED or int(parent["is_gift"] or 0):
            await answer(q, "این سرویس قابل تمدید فوری نیست.", True)
            return
        if not order_allows_renew(parent):
            await answer(q, "این سرویس قابل تمدید نیست.", True)
            return
        p_now = get_plan(parent["plan_id"]) if parent["plan_id"] else None
        if not p_now or not p_now["is_active"]:
            await answer(q, "پلن فعلاً فعال نیست.", True)
            return
        if pending_renewal(uid, int(parent["id"])):
            await answer(q, "برای این سرویس تمدید در جریان داری.", True)
            return
        if wallet_balance(uid) < int(p_now["price"]):
            await answer(q, "موجودی کیف پول کافی نیست.", True)
            return
        await edit(
            q,
            f"⚡ <b>تأیید تمدید فوری</b>\n\n"
            f"📦 {esc(p_now['title'])}\n"
            f"💰 مبلغ: <b>{money(p_now['price'])}</b>\n"
            f"💳 موجودی کیف پول: <b>{money(wallet_balance(uid))}</b>\n\n"
            "در صورت تأیید، مبلغ فوراً از کیف پول کم می‌شود.",
            InlineKeyboardMarkup([
                [user_button("✅ تأیید و پرداخت", callback_data=f"u:renewfastok:{parent_oid}", style="success")],
                [user_button("❌ انصراف", callback_data=f"u:order:{parent_oid}", style="danger")],
            ])
        )
        return

    if data.startswith("u:renewfastok:"):
        if rate_limit(context, uid, "fast_renew", 3.0):
            await answer(q, "چند ثانیه صبر کن.", True)
            return
        parent_oid = to_int(data.rsplit(":", 1)[1])
        parent = get_order(parent_oid) if parent_oid is not None else None
        if not parent or int(parent["user_id"]) != uid or parent["status"] != COMPLETED or int(parent["is_gift"] or 0):
            await answer(q, "تمدید معتبر نیست.", True)
            return
        if not order_allows_renew(parent):
            await answer(q, "این سرویس قابل تمدید نیست.", True)
            return
        if pending_renewal(uid, int(parent["id"])):
            await answer(q, "تمدید دیگری در جریان است.", True)
            return
        p_now = get_plan(parent["plan_id"]) if parent["plan_id"] else None
        if not p_now or not p_now["is_active"]:
            await answer(q, "پلن غیرفعال است.", True)
            return
        purchase_dt, time_source = await time_ir_now()
        oid = create_order(uid, p_now, purchase_dt, time_source, renew_parent_order_id=int(parent["id"]))
        amount = int(p_now["price"])
        c = db()
        paid = False
        try:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT wallet_balance FROM users WHERE user_id=?", (uid,)).fetchone()
            if row and int(row["wallet_balance"] or 0) >= amount:
                new_bal = int(row["wallet_balance"] or 0) - amount
                paid_at = now()
                cur = c.execute(
                    "UPDATE orders SET status=?,approved_at=?,purchased_at=COALESCE(purchased_at,?),"
                    "time_source=COALESCE(time_source,'server-tehran'),updated_at=? "
                    "WHERE id=? AND user_id=? AND status=?",
                    (APPROVED, paid_at, paid_at, paid_at, oid, uid, AWAIT_RECEIPT)
                )
                if cur.rowcount == 1:
                    c.execute("UPDATE users SET wallet_balance=? WHERE user_id=?", (new_bal, uid))
                    c.execute(
                        "INSERT INTO wallet_transactions(user_id,amount,tx_type,reference_type,reference_id,note,created_at) VALUES(?,?,?,?,?,?,?)",
                        (uid, -amount, "fast_renew", "order", oid, f"تمدید فوری سفارش #{parent_oid}", now())
                    )
                    paid = True
            if paid:
                c.commit()
            else:
                c.rollback()
        finally:
            c.close()
        if not paid:
            with db() as c:
                c.execute("UPDATE orders SET status=?,updated_at=?,rejection_reason=? WHERE id=? AND status=?", (CANCELLED, now(), "موجودی کیف پول برای تمدید فوری کافی نبود.", oid, AWAIT_RECEIPT))
            await answer(q, "موجودی کیف پول کافی نیست.", True)
            return
        audit(uid, "fast_wallet_renew", f"parent={parent_oid};order={oid};amount={amount}")
        delivered = await fulfill_approved_order(context, oid, actor="fast_renew")
        await edit(
            q,
            f"✅ <b>تمدید فوری انجام شد</b>\n\n"
            f"🧾 سفارش جدید: <code>#{oid}</code>\n"
            f"💳 موجودی جدید: <b>{money(wallet_balance(uid))}</b>\n"
            + ("⚡ سرویس تحویل شد." if delivered else "📦 سفارش برای تحویل ثبت شد."),
            main_kb(uid)
        )
        return

    if data.startswith("u:renew:"):
        parent_oid = to_int(data.rsplit(":", 1)[1])
        parent = get_order(parent_oid) if parent_oid is not None else None
        if not parent or parent["user_id"] != uid or parent["status"] != COMPLETED:
            await answer(q, "این سرویس قابل تمدید نیست.", True)
            return
        if not order_allows_renew(parent):
            await answer(q, "این سرویس قابل تمدید نیست.", True)
            return
        existing = pending_renewal(uid, int(parent["id"]))
        if existing:
            await show_payment_step(
                q, uid, int(existing["id"]),
                prefix="🔄 <b>برای این سرویس یک تمدید در جریان داری.</b>",
            )
            return

        if rate_limit(context, uid, "order_create", ORDER_CREATE_COOLDOWN):
            await answer(q, "چند ثانیه صبر کن و دوباره تلاش کن.", True)
            return

        if count_open_orders(uid) >= MAX_OPEN_ORDERS_PER_USER:
            await answer(q, f"حداکثر {MAX_OPEN_ORDERS_PER_USER} سفارش باز می‌تونی داشته باشی.", True)
            return

        p = get_plan(parent["plan_id"]) if parent["plan_id"] else None
        if not p or not p["is_active"]:
            await answer(q, "پلن این سرویس فعلاً برای تمدید فعال نیست.", True)
            return
        purchase_dt, time_source = await time_ir_now()
        oid = create_order(uid, p, purchase_dt, time_source, renew_parent_order_id=int(parent["id"]))
        audit(uid, "renew_order_create", f"parent={parent['id']},order={oid},source={time_source}")
        await show_payment_step(q, uid, oid, prefix=f"🔄 <b>تمدید سرویس #{parent['id']}</b>")
        return

    if data.startswith("u:walletpay:"):
        oid = to_int(data.rsplit(":", 1)[1])
        o = get_order(oid) if oid is not None else None
        if not o or int(o["user_id"]) != uid or o["status"] not in (AWAIT_RECEIPT, REJECTED):
            await answer(q, "این سفارش قابل پرداخت از کیف پول نیست.", True)
            return
        amount = int(o["final_amount"])
        c = db()
        try:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT wallet_balance FROM users WHERE user_id=?", (uid,)).fetchone()
            balance = int(row["wallet_balance"] or 0) if row else 0
            if balance < amount:
                c.rollback()
                shortfall_amt = amount - balance
                shortfall = (
                    f"⚠️ موجودی کیف پول کافی نیست؛ کمبود: {money(shortfall_amt)}"
                )
                await answer(q, shortfall, True)
                # The router already answered this callback, so Telegram drops
                # the alert above; re-render the screen with the warning so the
                # press always produces visible feedback.
                minimum = max(1000, to_int(setting("wallet_min_topup", "50000")) or 50000)
                # Round the missing amount up to the nearest 5,000 Toman (and at
                # least the configured minimum) so one tap covers the shortfall.
                topup_amount = min(
                    100_000_000, max(minimum, ((shortfall_amt + 4999) // 5000) * 5000)
                )
                base = payer_card_kb(oid) if not str(o["payer_card"] or "") else payment_kb(oid)
                kb = InlineKeyboardMarkup(
                    [[user_button(
                        f"➕ شارژ {money(topup_amount)}",
                        callback_data=f"u:wtopup:{topup_amount}",
                        style="success",
                    )]] + [list(row) for row in base.inline_keyboard]
                )
                if not str(o["payer_card"] or ""):
                    await edit(q, PAYER_CARD_PROMPT + f"\n\n{shortfall}", kb)
                else:
                    await edit(q, payment_text(o) + f"\n\n{shortfall}", kb)
                return
            paid_at = now()
            cur = c.execute(
                "UPDATE orders SET status=?,approved_at=?,purchased_at=COALESCE(purchased_at,?),"
                "time_source=COALESCE(time_source,'server-tehran'),updated_at=? "
                "WHERE id=? AND user_id=? AND status IN (?,?)",
                (APPROVED, paid_at, paid_at, paid_at, oid, uid, AWAIT_RECEIPT, REJECTED)
            )
            if cur.rowcount != 1:
                c.rollback(); await answer(q, "وضعیت سفارش تغییر کرده.", True); return
            new_bal = int(row["wallet_balance"] or 0) - amount
            c.execute("UPDATE users SET wallet_balance=? WHERE user_id=?", (new_bal, uid))
            c.execute(
                "INSERT INTO wallet_transactions(user_id,amount,tx_type,reference_type,reference_id,note,created_at) VALUES(?,?,?,?,?,?,?)",
                (uid, -amount, "purchase", "order", oid, "پرداخت سفارش از کیف پول", now())
            )
            c.commit()
        except Exception:
            c.rollback(); raise
        finally:
            c.close()
        audit(uid, "wallet_order_payment", f"order={oid};amount={amount}")
        clear_action(uid)
        delivered = await fulfill_approved_order(context, oid, actor="wallet")
        o = get_order(oid)
        msg = "✅ پرداخت از کیف پول انجام شد."
        if delivered:
            msg += "\n⚡ سرویس هم تحویل شد."
        else:
            msg += "\n📦 سفارش برای تحویل ثبت شد."
        await edit(q, msg + f"\n💳 موجودی جدید: <b>{money(wallet_balance(uid))}</b>", main_kb(uid))
        return

    if data.startswith("u:coupon:"):
        oid = to_int(data.rsplit(":", 1)[1])
        o = get_order(oid) if oid is not None else None
        if not o or o["user_id"] != uid or o["status"] != AWAIT_RECEIPT:
            await answer(q, "این سفارش قابل تخفیف نیست.", True)
            return
        if o["coupon_code"]:
            await answer(q, "قبلاً تخفیف اعمال شده.", True)
            return
        set_action(uid, "coupon", str(oid))
        await edit(
            q,
            f"🎟 <b>کد تخفیف سفارش #{oid}</b>\n\nکد را در یک پیام ارسال کنید.",
            InlineKeyboardMarkup([
                [user_button("❌ انصراف", callback_data="u:cancel", style="danger")],
                [user_button("↩️ بازگشت به سفارش", callback_data=f"u:order:{oid}", style="danger")],
            ])
        )
        return

    if data.startswith("u:pay:"):
        oid = to_int(data.rsplit(":", 1)[1])
        if oid is None:
            return
        await show_payment_step(q, uid, oid)
        return

    if data.startswith("u:paymethod:"):
        oid = to_int(data.rsplit(":", 1)[1])
        o = get_order(oid) if oid is not None else None
        if not o or int(o["user_id"]) != uid or o["status"] not in (AWAIT_RECEIPT, REJECTED):
            await answer(q, "این سفارش قابل پرداخت نیست.", True)
            return
        chains = crypto_pay.enabled_chains()
        if not crypto_pay.enabled_flag() or not chains:
            await answer(q, "پرداخت با ارز دیجیتال در حال حاضر فعال نیست.", True)
            return
        rate = crypto_pay.rate_toman()
        if rate <= 0:
            await answer(q, "نرخ تبدیل تتر تنظیم نشده؛ فعلاً کارت‌به‌کارت استفاده کنید.", True)
            return
        try:
            amount = crypto_pay.amount_for_order(int(o["final_amount"]))
        except crypto_pay.CryptoError as exc:
            await answer(q, str(exc), True)
            return
        rows = [
            [user_button(
                f"🌐 {crypto_pay.chain_label(key)}",
                callback_data=f"u:cryptochain:{oid}:{key}",
                style="success",
            )]
            for key in chains
        ]
        rows.append([user_button("↩️ بازگشت به سفارش", callback_data=f"u:pay:{oid}", style="danger")])
        await edit(
            q,
            f"💠 <b>پرداخت با ارز دیجیتال — سفارش #{oid}</b>\n\n"
            f"💰 مبلغ سفارش: <b>{money(o['final_amount'])}</b>\n"
            f"💱 نرخ تبدیل: هر تتر <b>{money(rate)}</b>\n"
            f"💵 معادل: <b>{esc(amount)} USDT</b>\n\n"
            "شبکه‌ای که می‌خواهید از آن پرداخت کنید را انتخاب کنید:",
            InlineKeyboardMarkup(rows),
        )
        return

    if data.startswith("u:cryptochain:"):
        parts = data.split(":")
        oid = to_int(parts[2]) if len(parts) > 2 else None
        chain = parts[3] if len(parts) > 3 else ""
        o = get_order(oid) if oid is not None else None
        if not o or int(o["user_id"]) != uid or o["status"] not in (AWAIT_RECEIPT, REJECTED):
            await answer(q, "این سفارش قابل پرداخت نیست.", True)
            return
        if rate_limit(context, uid, "crypto_invoice", 4.0):
            await answer(q, "چند ثانیه صبر کن و دوباره تلاش کن.", True)
            return
        try:
            info = crypto_pay.create_invoice_for_order(o, chain)
        except crypto_pay.CryptoError as exc:
            await answer(q, str(exc), True)
            return
        audit(uid, "crypto_invoice_create", f"order={oid};chain={chain};amount={info['amount']}")
        o = get_order(oid)
        await edit(q, payment_text(o), payment_kb(oid))
        return

    if data.startswith("u:cryptocheck:"):
        oid = to_int(data.rsplit(":", 1)[1])
        o = get_order(oid) if oid is not None else None
        if not o or int(o["user_id"]) != uid:
            await answer(q, "سفارش معتبر نیست.", True)
            return
        if not str(o["crypto_invoice_id"] or ""):
            await answer(q, "برای این سفارش فاکتور کریپتویی ثبت نشده است.", True)
            return
        if rate_limit(context, uid, "crypto_check", 3.0):
            await answer(q, "چند ثانیه صبر کن؛ وضعیت به‌زودی به‌روز می‌شود.", True)
            return
        # One on-demand chain read, then the normal settlement pass. Blocking
        # HTTP work runs off the event loop.
        try:
            await asyncio.to_thread(crypto_pay.run_pass)
        except Exception:
            log.exception("on-demand crypto pass failed for order %s", oid)
        try:
            await crypto_pay.settle_pending_orders(context)
        except Exception:
            log.exception("crypto settlement failed for order %s", oid)
        o = get_order(oid)
        if o["status"] != AWAIT_RECEIPT:
            await edit(
                q,
                "✅ <b>پرداخت شما تأیید شد.</b>\n\n" + user_order_text(o),
                InlineKeyboardMarkup([
                    [user_button("📦 سفارش‌های من", callback_data="u:orders", style="primary")],
                    [user_button("🏠 منوی اصلی", callback_data="u:home", style="danger")],
                ]),
            )
            return
        await edit(q, payment_text(o), payment_kb(oid))
        return

    if data.startswith("u:receipt:"):
        oid = to_int(data.rsplit(":", 1)[1])
        o = get_order(oid) if oid is not None else None
        if not o or o["user_id"] != uid:
            await answer(q, "سفارش معتبر نیست.", True)
            return
        if o["status"] not in (AWAIT_RECEIPT, REJECTED):
            await answer(q, "فیش جدید قابل ارسال نیست.", True)
            return
        if not str(o["payer_card"] or ""):
            # Same door, same rule: the payer's card is what makes the receipt
            # matchable, so it is collected before the receipt is accepted.
            await show_payment_step(q, uid, int(oid))
            return
        if str(o["payment_method"] or "") == "crypto":
            # Sending a receipt means paying by card. Flip the order's display
            # back so the screen and the receipt agree; an already-open crypto
            # invoice stays valid and would still settle if it gets paid.
            set_payment_method(int(oid), "card")
            o = get_order(int(oid))
        set_action(uid, "receipt", str(oid))
        await edit(
            q,
            f"📸 <b>ارسال فیش واریزی برای سفارش #{oid}</b>\n\n"
            f"💰 مبلغ قابل پرداخت: <b>{money(o['final_amount'])}</b>\n"
            f"{order_card_block(o)}\n\n"
            "لطفاً تصویر واضح فیش واریزی خود را ارسال کنید.",
            InlineKeyboardMarkup([
                [user_button("❌ انصراف", callback_data="u:cancel", style="danger")],
                [user_button("↩️ بازگشت به سفارش", callback_data=f"u:order:{oid}", style="danger")],
            ])
        )
        return

    if data == "u:orders":
        from ..i18n import t_user

        os_ = user_orders(uid)
        if not os_:
            await edit(q, t_user(uid, "orders.empty"), home_kb())
            return
        rows = [[user_button(
            t_user(
                uid,
                "orders.item",
                id=o['id'],
                plan=o['plan_title'],
                status=status_label(o['status'], int(uid)),
            ),
            callback_data=f"u:order:{o['id']}",
            style="primary",
            icon_custom_emoji_id=CUSTOM_EMOJI_ORDERS_ID,
        )] for o in os_]
        rows.append([user_button(t_user(uid, "btn.home"), callback_data="u:home", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_HOME_ID)])
        await edit(q, t_user(uid, "orders.title"), InlineKeyboardMarkup(rows))
        return

    if data.startswith("u:xui:"):
        oid = to_int(data.rsplit(":", 1)[1])
        o = get_order(oid) if oid is not None else None
        svc = xui_service_for_order(oid) if oid is not None else None
        owner_uid = int(o["service_owner_user_id"] or o["user_id"]) if o else 0
        if not o or owner_uid != uid or not svc:
            await answer(q, "سرویس پیدا نشد.", True)
            return
        try:
            st = await sync_xui_order_status(int(oid))
        except Exception:
            await edit(
                q,
                "🔌 <b>وضعیت لحظه‌ای سرویس</b>\n\n"
                "فعلاً ارتباط با سرور برقرار نشد؛ لینک سرویس و اطلاعات ثبت‌شده شما تغییری نکرده است.",
                InlineKeyboardMarkup([
                    [user_button("🔄 تلاش دوباره", callback_data=f"u:xui:{oid}", style="primary")],
                    [user_button("↩️ سفارش", callback_data=f"u:order:{oid}", style="danger")],
                ])
            )
            return
        if not st:
            await answer(q, "وضعیت قابل دریافت نیست.", True)
            return
        expiry = "نامحدود"
        if st.expiry_ms > 0:
            expiry_dt = datetime.fromtimestamp(st.expiry_ms / 1000, tz=timezone.utc).astimezone(IRAN_TZ)
            expiry = jalali_date(expiry_dt)
        total = human_bytes(st.total_bytes) if st.total_bytes > 0 else "نامحدود"
        remaining = human_bytes(st.remaining_bytes) if st.remaining_bytes >= 0 else "نامحدود"
        online = "آنلاین 🟢" if st.online is True else ("آفلاین ⚪" if st.online is False else "نامشخص")
        bar = usage_bar(st.used_bytes, st.total_bytes)
        bar_line = f"<code>{bar}</code>\n" if bar else ""
        live_rows = [[user_button("🔄 بروزرسانی", callback_data=f"u:xui:{oid}", style="primary")]]
        if not int(o["is_gift"] or 0) and _order_subscription_url(o):
            live_rows.append([
                user_button("📡 لینک اشتراک", callback_data=f"u:sublink:{oid}", style="success"),
                user_button("🔳 QR اشتراک", callback_data=f"u:subqr:{oid}", style="primary"),
            ])
        if not int(o["is_gift"] or 0) and xui_service_for_order(int(o["id"])):
            live_rows.append([user_button("♻️ بازنشانی لینک", callback_data=f"u:svcreset:{oid}", style="danger")])
        try:
            from ..features.usage import quota_addon_options, quota_price_per_gb
            if quota_price_per_gb() > 0 and quota_addon_options() and not int(o["is_gift"] or 0):
                live_rows.append([user_button(
                    "➕ خرید حجم اضافه", callback_data=f"u:quotaadd:{service_root_id(int(oid))}",
                    style="success",
                )])
        except Exception:
            pass
        if int(o["is_gift"] or 0):
            gift = gift_for_order(int(o["id"]))
            back_cb = f"u:giftservice:{gift['id']}" if gift else "u:services"
            live_rows.append([user_button("↩️ سرویس هدیه", callback_data=back_cb, style="danger")])
        else:
            if order_allows_renew(o):
                live_rows.append([user_button("🔄 تمدید سرویس", callback_data=f"u:renew:{oid}", style="success")])
            live_rows.append([user_button("↩️ سفارش", callback_data=f"u:order:{oid}", style="danger")])
        await edit(
            q,
            "🔌 <b>وضعیت لحظه‌ای سرویس</b>\n\n"
            f"📦 {esc(o['plan_title'])}\n"
            f"📌 {'فعال ✅' if st.enabled else 'غیرفعال ⛔'} • {online}\n"
            f"📊 مصرف: <b>{human_bytes(st.used_bytes)}</b> از <b>{total}</b>\n"
            f"{bar_line}"
            f"📥 باقی‌مانده: <b>{remaining}</b>\n"
            f"📱 IP Limit: <b>{st.limit_ip}</b>\n"
            f"📅 انقضا: <b>{expiry}</b>",
            InlineKeyboardMarkup(live_rows)
        )
        return

    if data == "u:install" or data.startswith("u:install:"):
        from ..features import install_guide as ig

        platform = ig.normalize_platform(data.rsplit(":", 1)[1]) if data.startswith("u:install:") else ""
        if not platform:
            rows = [[user_button(ig.PLATFORM_LABELS[code], callback_data=f"u:install:{code}", style="primary")]
                    for code in ig.PLATFORMS]
            rows.append([user_button("🏠 منوی اصلی", callback_data="u:home", style="danger")])
            await edit(q, ig.hub_text(), InlineKeyboardMarkup(rows))
            return
        text = ig.guide_text(platform)
        rows = [
            [user_button("📡 لینک اشتراک", callback_data="u:services", style="success"),
             user_button("📲 سیستم‌عامل دیگر", callback_data="u:install", style="primary")],
            [user_button("🏠 منوی اصلی", callback_data="u:home", style="danger")],
        ]
        await edit(q, text, InlineKeyboardMarkup(rows))
        return

    if data.startswith("u:svcreset:"):
        oid = to_int(data.rsplit(":", 1)[1])
        o = get_order(oid) if oid is not None else None
        if (
            not o
            or int(o["user_id"]) != int(uid)
            or o["status"] != COMPLETED
            or int(o["is_gift"] or 0)
            or not xui_service_for_order(int(o["id"]))
        ):
            await answer(q, "این سرویس قابل بازنشانی نیست.", True)
            return
        root_oid = service_root_id(int(o["id"]))
        await edit(
            q,
            "♻️ <b>بازنشانی لینک سرویس</b>\n\n"
            "با این کار یک شناسه جدید برای سرویس ساخته می‌شود:\n"
            "• کانفیگ/لینک قبلی <b>از کار می‌افتد</b> و باید دوباره لینک را در برنامه اضافه کنی.\n"
            "• حجم و زمان باقی‌مانده <b>تغییر نمی‌کند</b>.\n"
            "• هر سرویس تا ۲۴ ساعت یک‌بار بازنشانی می‌شود.\n\n"
            "مطمئنی؟",
            InlineKeyboardMarkup([
                [user_button("✅ تأیید و بازنشانی", callback_data=f"u:svcresetok:{root_oid}", style="danger")],
                [user_button("↩️ سفارش", callback_data=f"u:order:{root_oid}", style="primary")],
            ]),
        )
        return

    if data.startswith("u:svcresetok:"):
        if rate_limit(context, uid, "svcreset", 10.0):
            await answer(q, "کمی صبر کن و دوباره تلاش کن.", True)
            return
        oid = to_int(data.rsplit(":", 1)[1])
        o = get_order(oid) if oid is not None else None
        if not o or int(o["user_id"]) != int(uid):
            await answer(q, "این سرویس قابل بازنشانی نیست.", True)
            return
        from ..features.service_reset import reset_service_link

        ok, message = await reset_service_link(int(oid), int(uid))
        if not ok:
            await edit(
                q,
                f"♻️ <b>بازنشانی لینک سرویس</b>\n\n{esc(message)}",
                InlineKeyboardMarkup([
                    [user_button("↩️ سرویس", callback_data=f"u:xui:{oid}", style="primary")],
                    [user_button("🎫 پشتیبانی", callback_data="u:support", style="danger")],
                ]),
            )
            return
        await edit(
            q,
            f"♻️ <b>بازنشانی لینک سرویس</b>\n\n{esc(message)}\n\n"
            "از بخش «📡 لینک اشتراک» لینک تازه را بردار و در برنامه اضافه کن.",
            InlineKeyboardMarkup([
                [user_button("📡 لینک اشتراک", callback_data=f"u:sublink:{oid}", style="success")],
                [user_button("↩️ سرویس", callback_data=f"u:xui:{oid}", style="primary")],
            ]),
        )
        return

    if data.startswith("u:sublink:") or data.startswith("u:subqr:"):
        is_qr = data.startswith("u:subqr:")
        oid = to_int(data.rsplit(":", 1)[1])
        o = get_order(oid) if oid is not None else None
        if (
            not o
            or int(o["user_id"]) != int(uid)
            or o["status"] != COMPLETED
            or int(o["is_gift"] or 0)
        ):
            await answer(q, "لینک اشتراک برای این سفارش در دسترس نیست.", True)
            return
        url = _order_subscription_url(o)
        if not url:
            await edit(
                q,
                "📡 <b>لینک اشتراک</b>\n\n"
                "برای این سفارش لینک اشتراک ثبت نشده است؛ همان کانفیگ تحویل‌شده را استفاده کن.",
                InlineKeyboardMarkup([
                    [user_button("🔐 دریافت کانفیگ", callback_data=f"u:config:{oid}", style="primary")],
                    [user_button("↩️ سفارش", callback_data=f"u:order:{oid}", style="danger")],
                ]),
            )
            return
        if not is_qr:
            await edit(
                q,
                "📡 <b>لینک اشتراک</b>\n\n"
                f"<code>{esc(url)}</code>\n\n"
                "این لینک را در برنامه‌ای مثل v2rayNG، Hiddify یا Streisand اضافه کن.\n"
                "با تمدید یا تغییر حجم، همین لینک به‌روز می‌شود و نیازی به تنظیم دوباره نیست.",
                _subscription_screen_kb(int(oid), has_qr=True),
            )
            return
        from ..features import qr as qr_mod

        blob = qr_mod.qr_bytes_or_none(url)
        if not blob:
            await edit(
                q,
                "📡 <b>لینک اشتراک</b>\n\n"
                f"<code>{esc(url)}</code>\n\n"
                "نمایش تصویر QR در این نسخه فعال نیست؛ لینک بالا را کپی کن.",
                _subscription_screen_kb(int(oid), has_qr=False),
            )
            return
        try:
            await context.bot.send_photo(
                chat_id=int(uid),
                photo=blob,
                caption=(
                    "🔳 <b>QR لینک اشتراک</b>\n\n"
                    f"📦 {esc(o['plan_title'] or '')}\n"
                    "این تصویر را با دوربین برنامه اسکن کن."
                ),
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([
                    [user_button("↩️ سفارش", callback_data=f"u:order:{oid}", style="danger")],
                ]),
            )
        except Exception:
            await answer(q, "ارسال تصویر QR ناموفق بود؛ لینک را از صفحه‌ی لینک اشتراک کپی کن.", True)
            return
        await answer(q, "QR ارسال شد.", False)
        return

    if data.startswith("u:config:"):
        oid = to_int(data.rsplit(":", 1)[1])
        o = get_order(oid) if oid is not None else None
        if (
            not o
            or int(o["user_id"]) != int(uid)
            or (not o["delivered_config"] and not o["delivered_file_id"])
            or int(o["is_gift"] or 0)
        ):
            await answer(q, "کانفیگ قابل دریافت نیست.", True)
            return
        try:
            await send_delivery_payload(
                context.bot,
                uid,
                f"🔐 <b>سفارش #{o['id']}</b>\n📦 {esc(o['plan_title'])}",
                str(o["delivered_config"] or ""),
                file_id=str(o["delivered_file_id"] or ""),
                file_type=str(o["delivered_file_type"] or ""),
                filename=f"zankode_order_{o['id']}.txt",
                reply_markup=InlineKeyboardMarkup([
                    [user_button("↩️ سفارش‌های من", callback_data="u:orders", style="danger")]
                ]),
            )
        except TelegramError:
            await answer(q, "ارسال کانفیگ ناموفق بود؛ دوباره تلاش کن.", True)
        return

    if data.startswith("u:autorenew:"):
        oid = to_int(data.rsplit(":", 1)[1])
        o = get_order(oid) if oid is not None else None
        if not o or int(o["service_owner_user_id"] or o["user_id"]) != uid:
            await answer(q, "سرویس پیدا نشد.", True)
            return
        from ..features.auto_renew import toggle_auto_renew
        on = toggle_auto_renew(int(oid), uid)
        if on is None:
            await answer(q, "تمدید خودکار برای این سرویس فعال نیست.", True)
            return
        await answer(q, "✅ تمدید خودکار روشن شد." if on else "⛔ تمدید خودکار خاموش شد.")
        await user_callback(q, context, f"u:order:{int(o['id'])}")
        return

    if data.startswith("u:portal:"):
        oid = to_int(data.rsplit(":", 1)[1])
        o = get_order(oid) if oid is not None else None
        if not o or int(o["user_id"]) != uid or str(o["status"]) != COMPLETED:
            await answer(q, "لینک مرورگر برای این سفارش در دسترس نیست.", True)
            return
        if not str(o["delivered_config"] or ""):
            await answer(q, "این سفارش فایل یا کانفیگ متنی برای پورتال ندارد.", True)
            return
        from ..features.portal import create_portal_token
        info = create_portal_token(uid, int(o["id"]))
        if not info:
            await answer(q, "ساخت لینک ناموفق بود.", True)
            return
        audit(uid, "portal_link_create", f"order={o['id']};hours={info['hours']}")
        await edit(
            q,
            f"🌐 <b>لینک مرورگر کانفیگ</b>\n\n"
            f"📦 سفارش #{o['id']} • {esc(o['plan_title'])}\n"
            f"⏳ این لینک تا <b>{jalali_date(info['expires_at'])}</b> معتبر است.\n\n"
            "لینک را در مرورگر باز کن یا دکمه زیر را بزن:",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("🌐 باز کردن صفحه کانفیگ", url=info["url"])],
                [user_button("↩️ بازگشت به سفارش", callback_data=f"u:order:{o['id']}", style="danger")],
            ]),
        )
        return

    if data == "u:loyalty":
        from ..features.loyalty import loyalty_summary_text, loyalty_account
        acct = loyalty_account(uid)
        rows = []
        if acct["enabled"] and acct["points"] >= acct["min_redeem"]:
            rows.append([user_button(
                f"💸 تبدیل {acct['points']} امتیاز به کیف پول",
                callback_data="u:loyaltyredeem",
                style="success",
            )])
        rows.append([user_menu_button("wallet", "بازگشت به کیف پول", callback_data="u:wallet", style="danger")])
        await edit(q, loyalty_summary_text(uid), InlineKeyboardMarkup(rows))
        return

    if data == "u:loyaltyredeem":
        if rate_limit(context, uid, "loyalty_redeem", 3.0):
            await answer(q, "چند ثانیه صبر کن.", True)
            return
        from ..features.loyalty import redeem_points
        ok, msg, _toman = redeem_points(uid)
        await answer(q, ("✅ " if ok else "❌ ") + msg, not ok)
        await user_callback(q, context, "u:loyalty")
        return

    if data.startswith("u:quotaaddok:"):
        parts = data.split(":")
        oid = to_int(parts[2]) if len(parts) > 2 else None
        gb = to_int(parts[3]) if len(parts) > 3 else None
        if oid is None or gb is None:
            await answer(q, "درخواست معتبر نیست.", True)
            return
        if rate_limit(context, uid, "quota_addon", 3.0):
            await answer(q, "چند ثانیه صبر کن.", True)
            return
        from ..features.usage import purchase_quota_addon
        ok, msg, _total = await purchase_quota_addon(uid, oid, gb)
        if not ok:
            await answer(q, msg, True)
            # Re-render the order screen so a shortfall is visible.
            o = get_order(int(oid))
            if o:
                await user_callback(q, context, f"u:order:{int(o['id'])}")
            return
        await answer(q, "✅ " + msg)
        audit(uid, "quota_addon_buy", f"order={oid};gb={gb}")
        await user_callback(q, context, f"u:xui:{int(oid)}")
        return

    if data.startswith("u:quotaadd:"):
        oid = to_int(data.rsplit(":", 1)[1])
        root = service_root_id(int(oid)) if oid is not None else None
        o = get_order(root) if root is not None else None
        if not o or int(o["service_owner_user_id"] or o["user_id"]) != uid:
            await answer(q, "سرویس پیدا نشد.", True)
            return
        from ..features.usage import (
            quota_addon_options, quota_cost, quota_price_per_gb,
        )
        from ..ui import service_usage_block
        per = quota_price_per_gb()
        if per <= 0 or not quota_addon_options():
            await answer(q, "خرید حجم اضافه فعلاً فعال نیست.", True)
            return
        svc = xui_service_for_order(int(root))
        rows = []
        for gb in quota_addon_options():
            rows.append([user_button(
                f"➕ {gb} گیگ • {money(quota_cost(gb))}",
                callback_data=f"u:quotaaddok:{root}:{gb}",
                style="success",
            )])
        rows.append([user_button("↩️ بازگشت به سرویس", callback_data=f"u:xui:{root}", style="danger")])
        usage_line = ""
        if svc:
            usage_line = (
                f"\n📊 مصرف: <b>{human_bytes(int(svc['last_used_bytes'] or 0))}</b>"
                f" از <b>{human_bytes(int(svc['total_bytes'] or 0))}</b>\n"
            )
        await edit(
            q,
            f"➕ <b>خرید حجم اضافه</b>\n\n"
            f"📦 {esc(o['plan_title'])} #{root}\n"
            f"💵 هر گیگ: <b>{money(per)}</b>\n"
            f"💳 موجودی کیف پول: <b>{money(wallet_balance(uid))}</b>{usage_line}\n"
            "حجم انتخابی به‌صورت آنی به سرویس اضافه می‌شود:",
            InlineKeyboardMarkup(rows),
        )
        return

    if data.startswith("u:svcname:"):
        root_oid = to_int(data.rsplit(":", 1)[1])
        o = get_order(root_oid) if root_oid is not None else None
        if (
            not o
            or int(o["user_id"]) != uid
            or o["status"] != COMPLETED
            or int(o["is_gift"] or 0)
        ):
            await answer(q, "این سرویس قابل نام‌گذاری نیست.", True)
            return
        root_oid = service_root_id(int(o["id"]))
        set_action(uid, "service_alias", str(root_oid))
        await edit(
            q,
            "✏️ <b>نام سرویس</b>\n\n"
            "یک نام کوتاه (حداکثر ۳۲ کاراکتر) برای این سرویس بفرست؛ همین نام در فهرست سرویس‌هایت نمایش داده می‌شود.\n"
            "برای لغو، دکمه بازگشت را بزن.",
            InlineKeyboardMarkup([
                [user_button("❌ انصراف", callback_data=f"u:order:{root_oid}", style="danger")],
            ]),
        )
        return

    if data.startswith("u:svcnameclr:"):
        root_oid = to_int(data.rsplit(":", 1)[1])
        o = get_order(root_oid) if root_oid is not None else None
        if (
            not o
            or int(o["user_id"]) != uid
            or o["status"] != COMPLETED
            or int(o["is_gift"] or 0)
        ):
            await answer(q, "این سرویس قابل نام‌گذاری نیست.", True)
            return
        clear_action(uid)
        root_id, _ = set_service_alias(int(o["id"]), "")
        audit(uid, "service_alias_clear", str(root_id))
        await restamp_xui_comment(root_id)
        await user_callback(q, context, f"u:order:{root_id}")
        return

    if data.startswith("u:order:"):
        oid = to_int(data.rsplit(":", 1)[1])
        o = get_order(oid) if oid is not None else None
        if not o or o["user_id"] != uid:
            return
        rows = []
        if o["status"] == AWAIT_RECEIPT:
            rows.append([user_button(
                "💳 ادامه پرداخت", callback_data=f"u:pay:{oid}", style="success",
                icon_custom_emoji_id=CUSTOM_EMOJI_RECEIPT_ID
            )])
        if o["status"] in (AWAIT_RECEIPT, REJECTED):
            rows.append([user_button("⚡ پرداخت از کیف پول", callback_data=f"u:walletpay:{oid}", style="success")])
            rows.append([user_button("💸 ارسال فیش", callback_data=f"u:receipt:{oid}", style="success", icon_custom_emoji_id=CUSTOM_EMOJI_RECEIPT_ID)])
            if not o["coupon_code"] and o["status"] == AWAIT_RECEIPT:
                rows.append([user_button("🎟️ کد تخفیف", callback_data=f"u:coupon:{oid}", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_COUPON_ID)])
        if o["status"] == COMPLETED:
            if not int(o["is_gift"] or 0):
                if xui_service_for_order(int(o["id"])):
                    rows.append([user_button("🔌 وضعیت لحظه‌ای سرویس", callback_data=f"u:xui:{oid}", style="primary")])
                if _order_subscription_url(o):
                    rows.append([
                        user_button("📡 لینک اشتراک", callback_data=f"u:sublink:{oid}", style="success"),
                        user_button("🔳 QR اشتراک", callback_data=f"u:subqr:{oid}", style="primary"),
                    ])
                if xui_service_for_order(int(o["id"])):
                    rows.append([user_button("♻️ بازنشانی لینک", callback_data=f"u:svcreset:{oid}", style="danger")])
                if o["delivered_file_id"] or (o["delivered_config"] and len(str(o["delivered_config"])) > 1800):
                    rows.append([user_button("🔐 دریافت دوباره کانفیگ", callback_data=f"u:config:{oid}", style="primary")])
                if o["delivered_config"]:
                    rows.append([user_button(
                        "🌐 لینک مرورگر کانفیگ", callback_data=f"u:portal:{oid}",
                        style="primary",
                    )])
                rows.append([user_button("📲 راه‌نمای اتصال", callback_data="u:install", style="primary")])
                root_oid = service_root_id(int(o["id"]))
                if service_alias(root_oid):
                    rows.append([user_button("✏️ تغییر نام سرویس", callback_data=f"u:svcname:{root_oid}", style="primary")])
                    rows.append([user_button("🗑 حذف نام سرویس", callback_data=f"u:svcnameclr:{root_oid}", style="primary")])
                else:
                    rows.append([user_button("✏️ نام سرویس", callback_data=f"u:svcname:{root_oid}", style="primary")])
                if order_allows_renew(o):
                    rows.append([user_button("🔄 تمدید سریع سرویس", callback_data=f"u:renew:{oid}", style="success", icon_custom_emoji_id=CUSTOM_EMOJI_SERVICE_ID)])
                    p_now = get_plan(o["plan_id"]) if o["plan_id"] else None
                    if p_now and p_now["is_active"] and wallet_balance(uid) >= int(p_now["price"]):
                        rows.append([user_button("⚡ تمدید فوری با کیف پول", callback_data=f"u:renewfast:{oid}", style="success")])
                    if int(o["id"]) == service_root_id(int(o["id"])):
                        auto_on = bool(int(o["auto_renew"] or 0))
                        rows.append([user_button(
                            "🔁 تمدید خودکار: روشن ✅" if auto_on else "🔁 تمدید خودکار: خاموش",
                            callback_data=f"u:autorenew:{oid}",
                            style="success" if auto_on else "primary",
                        )])
            rows.append([user_button("🧾 فاکتور دیجیتال", callback_data=f"u:invoice:{oid}", style="primary")])
        rows.append([user_button("↩️ بازگشت به سفارش‌ها", callback_data="u:orders", style="danger")])
        await edit(q, user_order_text(o), InlineKeyboardMarkup(rows))
        return

    if data == "u:support":
        from ..i18n import t_user

        clear_action(uid)
        t = open_ticket_for_user(uid)
        if t:
            tid = int(t["id"])
            unread = ticket_unread_for_user(uid)
            head = (
                t_user(uid, "support.title", brand=esc(brand())) + "\n\n"
                + t_user(
                    uid, "support.open_ticket", id=tid,
                    category=ticket_category_text(t, int(uid)),
                ) + "\n"
                + t_user(uid, "support.status", status=ticket_status_text(t, int(uid)))
            )
            if unread:
                head += "\n" + t_user(uid, "support.unread", count=unread)
            await edit(
                q,
                head + "\n\n" + t_user(uid, "support.hub_prompt"),
                support_hub_kb(t, unread, int(uid)),
            )
        else:
            await edit(
                q,
                t_user(uid, "support.heading") + "\n\n" + t_user(uid, "support.choose_category"),
                ticket_category_kb(int(uid)),
            )
        return

    if data.startswith("u:tnew:"):
        cat = data.rsplit(":", 1)[1]
        tid = create_ticket(uid, cat)
        set_action(uid, "support", str(tid))
        t = get_ticket(tid)
        await edit(
            q,
            f"🎫 <b>تیکت #{tid}</b> • {ticket_category_text(t)}\n\n"
            "پیام، سوال یا درخواستت را همین‌جا بفرست؛ متن و عکس پذیرفته می‌شود.\n"
            "هر پیام بعدی هم به همین گفتگو اضافه می‌شود.",
            InlineKeyboardMarkup([
                [user_button("❌ انصراف", callback_data="u:cancel", style="danger")],
                [user_button("🏠 منوی اصلی", callback_data="u:home", style="danger",
                             icon_custom_emoji_id=CUSTOM_EMOJI_HOME_ID)],
            ]),
        )
        return

    if data.startswith("u:ticket:"):
        tid = to_int(data.rsplit(":", 1)[1])
        t = get_ticket(tid) if tid is not None else None
        if not t or int(t["user_id"]) != uid:
            await answer(q, "تیکت پیدا نشد.", True)
            return
        tid = int(t["id"])
        mark_ticket_seen(tid, "user")
        t = get_ticket(tid)
        await edit(
            q,
            ticket_transcript_text(t, ticket_messages(tid, 8), uid=int(uid)),
            ticket_thread_kb(t, int(uid)),
        )
        return

    if data.startswith("u:tsend:"):
        tid = to_int(data.rsplit(":", 1)[1])
        t = get_ticket(tid) if tid is not None else None
        if not t or int(t["user_id"]) != uid or str(t["status"]) != "open":
            await answer(q, "این تیکت باز نیست.", True)
            return
        tid = int(t["id"])
        set_action(uid, "support", str(tid))
        await edit(
            q,
            f"✍️ <b>تیکت #{tid}</b> — پیامت را بنویس\n\n"
            "متن یا عکس بفرست؛ پیام به همین گفتگو اضافه می‌شود.",
            InlineKeyboardMarkup([
                [user_button("📄 دیدن گفتگو", callback_data=f"u:ticket:{tid}", style="primary")],
                [user_button("❌ خروج از حالت گفتگو", callback_data="u:support", style="danger")],
            ]),
        )
        return

    if data.startswith("u:tclose:"):
        tid = to_int(data.rsplit(":", 1)[1])
        t = get_ticket(tid) if tid is not None else None
        if not t or int(t["user_id"]) != uid:
            await answer(q, "تیکت پیدا نشد.", True)
            return
        if str(t["status"]) != "open":
            await answer(q, "این تیکت از قبل بسته شده.", True)
            return
        tid = int(t["id"])
        clear_action(uid)
        if not close_ticket(tid, uid):
            await answer(q, "وضعیت تیکت تغییر کرده؛ دوباره بازش کن.", True)
            return
        with db() as c:
            c.execute(
                "INSERT INTO ticket_messages(ticket_id,sender_id,direction,kind,body,created_at) "
                "VALUES(?,?,'note','text',?,?)",
                (tid, uid, "کاربر تیکت را بست.", now()),
            )
        await notify_admins(
            context, CAP_TICKETS,
            f"✅ <b>کاربر تیکت #{tid} را بست</b>\n👤 {esc(t['full_name'])}",
        )
        await edit(
            q,
            f"✅ <b>تیکت #{tid} بسته شد.</b>\n\n"
            "اگر تجربه‌ات را ثبت کنی به بهتر شدن پشتیبانی کمک می‌کنی:",
            ticket_csat_kb(tid),
        )
        return

    if data.startswith("u:treopen:"):
        tid = to_int(data.rsplit(":", 1)[1])
        t = get_ticket(tid) if tid is not None else None
        if not t or int(t["user_id"]) != uid:
            await answer(q, "تیکت پیدا نشد.", True)
            return
        if not reopen_ticket(tid):
            await answer(q, "این تیکت باز است.", True)
            return
        tid = int(t["id"])
        set_action(uid, "support", str(tid))
        t = get_ticket(tid)
        await edit(
            q,
            f"🔄 <b>تیکت #{tid} دوباره باز شد.</b>\n\n"
            "پیام بعدی‌ات به همین گفتگو اضافه می‌شود.",
            InlineKeyboardMarkup([
                [user_button("📄 دیدن گفتگو", callback_data=f"u:ticket:{tid}", style="primary")],
                [user_button("✅ بستن تیکت", callback_data=f"u:tclose:{tid}", style="danger")],
            ]),
        )
        return

    if data.startswith("u:trate:"):
        parts = data.split(":")
        tid = to_int(parts[2]) if len(parts) > 2 else None
        stars = to_int(parts[3]) if len(parts) > 3 else None
        t = get_ticket(tid) if tid is not None else None
        if not t or int(t["user_id"]) != uid or stars is None:
            await answer(q, "تیکت پیدا نشد.", True)
            return
        tid = int(t["id"])
        if stars == 0:
            await answer(q, "")
            await edit(
                q,
                f"⭐ <b>امتیاز تیکت #{tid}</b>\n\nتجربه‌ات از این پشتیبانی چند ستاره است؟",
                ticket_csat_kb(tid),
            )
            return
        if not rate_ticket(tid, stars):
            await answer(q, "ثبت امتیاز ناموفق بود.", True)
            return
        await answer(q, f"امتیاز {stars}/5 ثبت شد. ممنون 🙏")
        await edit(
            q,
            f"⭐ <b>ممنون از بازخوردت</b>\n\n"
            f"امتیاز تیکت #{tid}: <b>{stars}/5</b>\n"
            "اگر توضیح بیشتری داری، دکمه «نوشتن نظر» را بزن.",
            InlineKeyboardMarkup([
                [user_button("✍️ نوشتن نظر", callback_data=f"u:tcomment:{tid}", style="primary")],
                [user_button("🔙 پشتیبانی", callback_data="u:support", style="danger")],
            ]),
        )
        return

    if data.startswith("u:tcomment:"):
        tid = to_int(data.rsplit(":", 1)[1])
        t = get_ticket(tid) if tid is not None else None
        if not t or int(t["user_id"]) != uid:
            await answer(q, "تیکت پیدا نشد.", True)
            return
        tid = int(t["id"])
        set_action(uid, "ticket_comment", str(tid))
        await edit(
            q,
            f"✍️ <b>نظر شما درباره تیکت #{tid}</b>\n\n"
            "توضیحت را بنویس؛ فقط برای مدیران دیده می‌شود.",
            InlineKeyboardMarkup([
                [user_button("❌ انصراف", callback_data="u:cancel", style="danger")],
            ]),
        )
        return

