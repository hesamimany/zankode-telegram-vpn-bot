# -*- coding: utf-8 -*-
"""Receipt, generic message, admin text/media actions, and broadcast handlers."""

from ..config import *
from .. import config as cfg
from ..utils import *
from types import SimpleNamespace
from ..storage import *
from ..roles import CAP_TICKETS, can_action
from ..notify import notify_admins_copy, resolve_admin_alerts
from ..ui import *
from ..ui import _user_icon_setting_key
from .. import wheel as wheelmod
from ..payments import crypto as crypto_pay
from ..payments.cards import (
    add_card, bank_for, get_card, parse_card_input, update_card,
)
from ..services import *
from ..forcejoin import invalidate, parse_channel
from .xuiactions import email_for
from ..xuimanage import set_client_expiry_days, set_client_quota
from ..xui import XUIClient, bytes_from_gb
from .admin_views import *
from .admin_views import _config_preview
from .admin import reject

def _ticket_payload(m) -> tuple[str, str, str]:
    """(kind, body, file_id) for a message that belongs to a ticket."""
    if getattr(m, "photo", None):
        return "photo", (m.caption or "").strip(), m.photo[-1].file_id
    return "text", (m.text or "").strip(), ""

def _ticket_media(m) -> bool:
    return bool(
        getattr(m, "photo", None) or getattr(m, "document", None)
        or getattr(m, "video", None) or getattr(m, "audio", None)
        or getattr(m, "voice", None) or getattr(m, "animation", None)
    )

async def receipt_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    CORRELATION_ID.set(f"pho{getattr(update, 'update_id', '-')}")
    u = update.effective_user
    upsert_user(u)
    if not await access_ok(update):
        return
    a = get_action(u.id)

    if a and (
        a["action"] == "support"
        or (is_admin(u.id) and a["action"] in {"broadcast", "ticket_reply", "target_broadcast"})
    ):
        await messages(update, context)
        return

    if a and a["action"] == "wallet_receipt":
        tid = to_int(a["payload"] or "")
        top = get_wallet_topup(tid) if tid is not None else None
        if not top or int(top["user_id"]) != u.id or top["status"] not in {"awaiting_receipt", "rejected"}:
            clear_action(u.id)
            return
        photo = update.effective_message.photo[-1]
        fid, funiq = photo.file_id, photo.file_unique_id
        with db() as c:
            dup_order = c.execute("SELECT id FROM orders WHERE receipt_unique_id=? LIMIT 1", (funiq,)).fetchone()
            dup_top = c.execute("SELECT id FROM wallet_topups WHERE receipt_unique_id=? AND id<>? LIMIT 1", (funiq, tid)).fetchone()
        if dup_order or dup_top:
            prev = f"order:{dup_order['id']}" if dup_order else f"wallet:{dup_top['id']}"
            audit(u.id, "duplicate_receipt_blocked", f"wallet={tid};previous={prev}")
            await update.effective_message.reply_text(
                "🚫 <b>این فیش قبلاً برای یک پرداخت دیگر ارسال شده است.</b>\n\n"
                "برای امنیت سیستم، یک فیش تکراری روی چند پرداخت پذیرفته نمی‌شود.",
                parse_mode="HTML",
                reply_markup=main_kb(u.id),
            )
            return
        try:
            with db() as c:
                cur = c.execute(
                    "UPDATE wallet_topups SET receipt_file_id=?,receipt_unique_id=?,status='awaiting_admin',updated_at=?,rejection_reason=NULL "
                    "WHERE id=? AND user_id=? AND status IN ('awaiting_receipt','rejected')",
                    (fid, funiq, now(), tid, u.id)
                )
                if cur.rowcount != 1:
                    return
        except sqlite3.IntegrityError:
            audit(u.id, "duplicate_receipt_race_blocked", f"wallet={tid}")
            await update.effective_message.reply_text(
                "🚫 این فیش قبلاً ثبت شده است.", reply_markup=main_kb(u.id)
            )
            return
        clear_action(u.id)
        audit(u.id, "wallet_receipt", str(tid))
        await update.effective_message.reply_text("✅ فیش شارژ کیف پول دریافت شد و برای ادمین رفت.", reply_markup=main_kb(u.id))
        await send_wallet_topup_admin(context, tid)
        return

    if rate_limit(context, u.id, "msg", MSG_COOLDOWN):
        return
    if not a or a["action"] != "receipt":
        await update.effective_message.reply_text(
            "📸 اول از داخل سفارش روی «ارسال فیش» بزن.", reply_markup=main_kb(u.id)
        )
        return

    oid = to_int(a["payload"] or "")
    o = get_order(oid) if oid is not None else None
    if not o or o["user_id"] != u.id:
        clear_action(u.id)
        return
    if o["status"] not in (AWAIT_RECEIPT, REJECTED):
        clear_action(u.id)
        return

    photo = update.effective_message.photo[-1]
    fid = photo.file_id
    funiq = photo.file_unique_id
    # Exact Telegram-file duplicate detection. A re-screenshot/crop can get a new unique ID,
    # therefore the admin must still verify bank-payment details manually.
    with db() as c:
        duplicate = c.execute(
            "SELECT id,user_id FROM orders WHERE receipt_unique_id=? AND id<>? LIMIT 1",
            (funiq, oid)
        ).fetchone()
        duplicate_wallet = c.execute(
            "SELECT id,user_id FROM wallet_topups WHERE receipt_unique_id=? LIMIT 1",
            (funiq,)
        ).fetchone()
    if duplicate or duplicate_wallet:
        prev = duplicate["id"] if duplicate else f"wallet:{duplicate_wallet['id']}"
        audit(u.id, "duplicate_receipt_blocked", f"order={oid},previous={prev}")
        await update.effective_message.reply_text(
            "🚫 <b>این فیش قبلاً برای یک سفارش دیگر ارسال شده است.</b>\n\n"
            "برای امنیت سیستم، یک فیش تکراری روی چند سفارش پذیرفته نمی‌شود.",
            parse_mode="HTML", reply_markup=main_kb(u.id)
        )
        return

    try:
        with db() as c:
            cur = c.execute(
                "UPDATE orders SET receipt_file_id=?,receipt_unique_id=?,status=?,"
                "rejection_reason=NULL,updated_at=? "
                "WHERE id=? AND user_id=? AND status IN (?,?)",
                (fid, funiq, AWAIT_ADMIN, now(), oid, u.id, AWAIT_RECEIPT, REJECTED)
            )
            if cur.rowcount != 1:
                clear_action(u.id)
                await update.effective_message.reply_text(
                    "⚠️ وضعیت سفارش تغییر کرده؛ دوباره سفارش را باز کن.",
                    reply_markup=main_kb(u.id)
                )
                return
    except sqlite3.IntegrityError:
        audit(u.id, "duplicate_receipt_race_blocked", f"order={oid}")
        await update.effective_message.reply_text(
            "🚫 این فیش قبلاً برای سفارش دیگری ثبت شده است.",
            reply_markup=main_kb(u.id)
        )
        return

    clear_action(u.id)
    audit(u.id, "receipt", str(oid))
    await update.effective_message.reply_text(
        f"✅ فیش سفارش #{oid} دریافت شد و برای ادمین رفت.",
        reply_markup=main_kb(u.id)
    )
    await send_receipt_admin(context, oid)

async def messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    CORRELATION_ID.set(f"msg{getattr(update, 'update_id', '-')}")
    u = update.effective_user
    m = update.effective_message
    if not u or not m: return
    upsert_user(u)
    if not await access_ok(update): return
    if rate_limit(context, u.id, "msg", MSG_COOLDOWN): return

    a = get_action(u.id)

    # Regular users may only send text or photos.
    if not is_admin(u.id) and not (m.text or m.photo):
        await m.reply_text(
            "🚫 <b>این نوع فایل قابل ارسال نیست.</b>\n\n"
            "برای جلوگیری از مصرف بی‌مورد منابع، فقط <b>متن</b> و <b>عکس</b> پذیرفته می‌شود.",
            parse_mode="HTML",
            reply_markup=main_kb(u.id),
        )
        return

    if is_admin(u.id) and a:
        if await admin_action(update, context, a):
            return

    if a and a["action"] == "service_alias":
        root_oid = to_int(a["payload"] or "")
        o = get_order(root_oid) if root_oid is not None else None
        if (
            not o
            or int(o["user_id"]) != u.id
            or o["status"] != COMPLETED
            or int(o["is_gift"] or 0)
        ):
            clear_action(u.id)
            await m.reply_text("این سرویس قابل نام‌گذاری نیست.", reply_markup=main_kb(u.id))
            return
        if not m.text:
            await m.reply_text("نام سرویس را به صورت متن بفرست.")
            return
        value = clean_service_alias(m.text)
        if not value:
            await m.reply_text("❌ نام معتبر نیست؛ یک متن کوتاه بفرست.")
            return
        if len(value) > ALIAS_MAX_LEN:
            await m.reply_text(f"❌ نام سرویس حداکثر {ALIAS_MAX_LEN} کاراکتر است؛ کوتاه‌تر بفرست.")
            return
        root_id, saved = set_service_alias(root_oid, value)
        clear_action(u.id)
        audit(u.id, "service_alias", f"{root_id};{saved}")
        await restamp_xui_comment(root_id)
        await m.reply_text(
            f"✅ نام سرویس «{esc(saved)}» ذخیره شد.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [user_button("↩️ سرویس من", callback_data=f"u:order:{root_id}", style="primary")],
                [user_button("💎 سرویس‌های من", callback_data="u:services", style="success")],
            ]),
        )
        return

    if a and a["action"] == "wallet_topup_amount":
        if not m.text:
            await m.reply_text("مبلغ شارژ را فقط به صورت عددی بفرست.")
            return

        amount = to_int(m.text.strip())
        minimum = max(1000, to_int(setting("wallet_min_topup", "50000")) or 50000)
        if amount is None or amount < minimum or amount > 100_000_000:
            await m.reply_text(
                f"❌ مبلغ معتبر نیست. مبلغی بین {money(minimum)} تا {money(100_000_000)} بفرست."
            )
            return

        existing_topup = open_wallet_topup(u.id)
        if existing_topup:
            clear_action(u.id)
            if existing_topup["status"] == "awaiting_receipt":
                set_action(u.id, "wallet_receipt", str(existing_topup["id"]))
                await m.reply_text(
                    f"💳 یک درخواست شارژ باز داری: <b>#{existing_topup['id']}</b>\n"
                    f"مبلغ: <b>{money(existing_topup['amount'])}</b>\n\n"
                    "عکس فیش همان درخواست را ارسال کن.",
                    parse_mode="HTML",
                    reply_markup=InlineKeyboardMarkup([
                        [user_button("❌ انصراف", callback_data="u:cancel", style="danger")]
                    ])
                )
            else:
                await m.reply_text(
                    f"⏳ درخواست شارژ #{existing_topup['id']} در انتظار تأیید ادمین است.",
                    reply_markup=main_kb(u.id)
                )
            return

        tid = create_wallet_topup(u.id, amount)
        clear_action(u.id)
        set_action(u.id, "wallet_receipt", str(tid))
        await m.reply_text(
            f"💳 <b>شارژ حساب #{tid}</b>\n\n"
            f"💰 مبلغ: <b>{money(amount)}</b>\n"
            f"{active_card_block()}\n\n"
            "بعد از واریز، عکس فیش را همین‌جا ارسال کن.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [user_button("❌ انصراف", callback_data="u:cancel", style="danger")]
            ])
        )
        return

    if a and a["action"] == "gift_redeem":
        if not m.text:
            await m.reply_text("کد هدیه را به صورت متن بفرست.")
            return
        code = m.text.strip().upper()
        g = reserve_gift_redeem(u.id, code)
        if not g:
            await m.reply_text("❌ کد هدیه معتبر نیست، قبلاً استفاده شده یا برای کاربر دیگری در حال فعال‌سازی است.")
            return
        ok = await redeem_gift_service(context, g, u.id)
        if ok:
            clear_action(u.id)
            await m.reply_text("✅ هدیه فعال شد و داخل «سرویس‌های من» قابل مشاهده است.", reply_markup=main_kb(u.id))
        else:
            await m.reply_text("❌ فعال‌سازی هدیه کامل نشد. همان کد را دوباره ارسال کن؛ مالکیت رزرو برای خودت حفظ شده است.")
        return

    if a and a["action"] == "coupon":
        if not m.text:
            await m.reply_text("🎟 کد رو به صورت متن بفرست."); return
        oid = to_int(a["payload"] or "")
        if oid is None: clear_action(u.id); return
        ok, msg = apply_coupon(u.id, oid, m.text.strip())
        if ok:
            clear_action(u.id)
            o = get_order(oid)
            await m.reply_text(
                f"✅ {esc(msg)}\n\n{payment_text(o)}",
                parse_mode="HTML", reply_markup=payment_kb(oid)
            )
            audit(u.id, "coupon_use", str(oid))
        else:
            await m.reply_text(f"❌ {msg}\nکد دیگری بفرست یا از دکمه انصراف استفاده کن.")
        return

    if a and a["action"] == "bonus_code":
        if not m.text:
            await m.reply_text("🎁 کد هدیه را به صورت متن بفرست.")
            return
        ok, msg = redeem_bonus_code(u.id, m.text)
        if ok:
            clear_action(u.id)
            audit(u.id, "bonus_code", m.text.strip()[:30])
            await m.reply_text(
                f"✅ {esc(msg)}\n\n💰 موجودی جدید: <b>{money(wallet_balance(u.id))}</b>",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([
                    [user_button("🛍️ خرید سرویس", callback_data="u:plans", style="primary")],
                    [user_menu_button("wallet", "کیف پول", callback_data="u:wallet", style="primary")],
                ]),
            )
        else:
            await m.reply_text(
                f"❌ {esc(msg)}\nکد دیگری بفرست یا از دکمه بازگشت استفاده کن.",
                parse_mode="HTML",
            )
        return

    if a and a["action"] == "payer_card":
        # Step zero of a card-to-card payment: the payer's own card, so an admin
        # can match the incoming transfer to this order.
        oid = to_int(a["payload"] or "")
        o = get_order(oid) if oid is not None else None
        if not o or int(o["user_id"]) != u.id:
            clear_action(u.id)
            await m.reply_text("سفارش معتبر نیست.", reply_markup=main_kb(u.id))
            return
        if o["status"] not in (AWAIT_RECEIPT, REJECTED):
            clear_action(u.id)
            await m.reply_text("این سفارش دیگر نیاز به پرداخت ندارد.", reply_markup=main_kb(u.id))
            return
        if not m.text:
            await m.reply_text("شماره کارت را به صورت متن بفرست (۱۶ رقم).")
            return
        number, error = parse_card_input(m.text)
        if number is None:
            # Keep the staged action so a typo is one retry, not a restart.
            await m.reply_text(
                f"❌ {error}\nشماره کارت را دوباره بفرست یا /cancel را بزن."
            )
            return
        bank = bank_for(number)
        if not set_payer_card(int(o["id"]), number, bank):
            # Already captured (double message) or the order moved on.
            current = get_order(int(o["id"]))
            if not current or not str(current["payer_card"] or ""):
                clear_action(u.id)
                await m.reply_text(
                    "⚠️ وضعیت سفارش تغییر کرده؛ دوباره از سفارش‌ها بازش کن.",
                    reply_markup=main_kb(u.id),
                )
                return
        clear_action(u.id)
        audit(u.id, "payer_card_set", f"order={o['id']};{number[-4:]}")
        order = get_order(int(o["id"]))
        await m.reply_text(
            premium_html(payment_text(order)),
            parse_mode="HTML",
            reply_markup=payment_kb(int(o["id"])),
        )
        return

    if a and a["action"] == "support":
        tid = to_int(a["payload"] or "")
        t = get_ticket(tid) if tid is not None else None
        if not t or t["status"] != "open" or int(t["user_id"]) != u.id:
            clear_action(u.id)
            await m.reply_text(
                "این تیکت باز نیست؛ از «پشتیبانی» دوباره شروع کن.",
                reply_markup=main_kb(u.id),
            )
            return
        kind, body, file_id = _ticket_payload(m)
        if not body and not file_id:
            await m.reply_text("فقط متن یا عکس قابل ارسال است.")
            return
        ticket_id = int(t["id"])
        _, raised = add_ticket_message(
            ticket_id, sender_id=u.id, direction="in", kind=kind,
            body=body, file_id=file_id, tg_message_id=m.message_id,
        )
        intent_tag = ""
        try:
            from ..features.support_quality import auto_tag_ticket

            intent_tag = auto_tag_ticket(ticket_id, body)
        except Exception:
            log.warning("ticket auto-tag failed ticket=%s", ticket_id, exc_info=True)
        flag = "⚡ <b>فوری</b> • " if raised else ""
        tag_note = f"🧩 {esc(intent_tag)} • " if intent_tag else ""
        sent = await notify_admins_copy(
            context, CAP_TICKETS,
            m.chat_id, m.message_id,
            f"🎫 <b>پیام تیکت #{ticket_id}</b>\n"
            f"{flag}🏷 {ticket_category_text(t)} • {tag_note}⚡ {ticket_priority_text(t)}\n"
            f"👤 {esc(u.full_name)}\n🆔 <code>{u.id}</code>\n"
            f"🔗 {esc(username_text(u.username))}\n\nمدیریت:",
            reply_markup=ticket_admin_notify_kb(ticket_id),
            kind="ticket", entity_id=ticket_id,
        )
        # The action stays staged on purpose: the next message belongs to the
        # same conversation, which is what makes this a thread and not a
        # one-shot forward the user has to re-enter the menu tree for.
        await m.reply_text(
            f"✅ پیام تیکت #{ticket_id} ثبت شد."
            if sent
            else "⚠️ پیام ثبت شد اما به پشتیبان نرسید؛ دوباره بفرست.",
            reply_markup=ticket_ack_kb(ticket_id),
        )
        return

    if a and a["action"] == "ticket_comment":
        tid = to_int(a["payload"] or "")
        t = get_ticket(tid) if tid is not None else None
        if not t or int(t["user_id"]) != u.id:
            clear_action(u.id)
            return
        if not m.text:
            await m.reply_text("نظرت را به صورت متن بنویس.")
            return
        rate_ticket(int(t["id"]), int(t["rating"] or 5), m.text.strip()[:500])
        clear_action(u.id)
        audit(u.id, "ticket_comment", str(t["id"]))
        await m.reply_text("✅ نظر شما ثبت شد. ممنون 🙏", reply_markup=main_kb(u.id))
        return

    if a and a["action"] in {"receipt", "wallet_receipt"}:
        await m.reply_text("📸 عکس فیش رو ارسال کن.")
        return

    await m.reply_text("از دکمه‌های منو استفاده کن 👇", reply_markup=main_kb(u.id))

USER_ACTION_NAMES = frozenset({
    "receipt", "wallet_receipt", "wallet_topup_amount", "gift_redeem",
    "coupon", "bonus_code", "payer_card", "support", "ticket_comment",
    "service_alias",
})


class _ScreenTarget:
    """Callback-query-like target so a screen can be re-rendered after a text input.

    After the admin types a value into a prompt, replying with the page the
    button came from (plan, product, stock, ticket, settings…) keeps navigation
    in place instead of dropping the admin back to the main panel.
    """

    def __init__(self, context, aid: int, message):
        self._context = context
        self.from_user = SimpleNamespace(id=aid)
        self.message = message

    async def edit_message_text(self, text, **kwargs):
        return await self._context.bot.send_message(self.from_user.id, text, **kwargs)

    async def answer(self, *args, **kwargs):
        return None


async def return_to_screen(context, aid: int, message, callback_data: str) -> None:
    from .admin import admin_callback
    target = _ScreenTarget(context, aid, message)
    try:
        await admin_callback(target, context, callback_data)
    except Exception:
        log.exception("return_to_screen failed for %s", callback_data)
        try:
            await message.reply_text("✅ ذخیره شد.", reply_markup=admin_kb(aid))
        except TelegramError:
            pass


async def admin_action(update, context, a) -> bool:
    m = update.effective_message
    aid = update.effective_user.id
    name = a["action"]
    payload = a["payload"] or ""

    # These actions belong to the user flow. An admin can use the shop like a
    # customer too, so the admin gate must let them fall through instead of
    # answering "no access" (or hijacking the text).
    if name in USER_ACTION_NAMES:
        return False

    # The callback that staged this action already passed the capability gate,
    # but a role revoked mid-flow must not finish a privileged write.
    if not can_action(aid, name):
        clear_action(aid)
        audit(aid, "admin_deny", f"action:{name}")
        await m.reply_text(
            "⛔ برای این عملیات دسترسی ندارید.",
            reply_markup=main_kb(aid),
        )
        return True

    if name == "user_icon_set":
        slot = payload.strip()
        if slot not in USER_MENU_ICON_SLOTS:
            clear_action(aid)
            await m.reply_text("❌ بخش ایموجی معتبر نیست.")
            return True

        entities = list(m.entities or []) + list(m.caption_entities or [])
        custom_ids = []
        for ent in entities:
            eid = getattr(ent, "custom_emoji_id", None)
            if eid and str(eid) not in custom_ids:
                custom_ids.append(str(eid))

        if custom_ids:
            eid = custom_ids[0]
            try:
                stickers = await context.bot.get_custom_emoji_stickers([eid])
            except TelegramError:
                await m.reply_text("❌ بررسی Custom Emoji ناموفق بود؛ دوباره بفرست.")
                return True
            if not stickers:
                await m.reply_text("❌ این Custom Emoji معتبر نیست.")
                return True
            set_setting(_user_icon_setting_key(slot), f"custom:{eid}")
        else:
            if not m.text:
                await m.reply_text("فقط یک ایموجی معمولی یا Premium Custom Emoji بفرست.")
                return True
            raw = m.text.strip()
            if not raw or len(raw) > 16 or any(ch.isalnum() for ch in raw):
                await m.reply_text("❌ فقط خود ایموجی را بفرست؛ متن یا عدد نفرست.")
                return True
            set_setting(_user_icon_setting_key(slot), f"unicode:{raw}")

        clear_action(aid)
        audit(aid, "user_icon_set", slot)
        await m.reply_text(
            f"✅ ایموجی «{USER_MENU_ICON_SLOTS[slot][0]}» تغییر کرد.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🎨 ادامه تنظیم ایموجی‌ها", callback_data="a:usericons")],
                [InlineKeyboardButton("🛡 پنل", callback_data="a:panel")],
            ])
        )
        return True

    if name == "emoji_setup":
        entities = list(m.entities or []) + list(m.caption_entities or [])
        ids = []
        for ent in entities:
            eid = getattr(ent, "custom_emoji_id", None)
            if eid and str(eid) not in ids:
                ids.append(str(eid))

        if not ids:
            await m.reply_text(
                "❌ Custom Emoji پیدا نکردم.\n"
                "از پنل ایموجی تلگرام یک Custom Emoji پریمیوم واقعی بفرست."
            )
            return True

        try:
            stickers = await context.bot.get_custom_emoji_stickers(ids)
        except TelegramError:
            await m.reply_text("❌ بررسی ایموجی‌ها از تلگرام ناموفق بود؛ دوباره امتحان کن.")
            return True

        valid = []
        animated = []
        for st in stickers:
            eid = str(getattr(st, "custom_emoji_id", "") or "")
            if not eid:
                continue
            if eid not in valid:
                valid.append(eid)
            if (
                bool(getattr(st, "is_animated", False))
                or bool(getattr(st, "is_video", False))
            ) and eid not in animated:
                animated.append(eid)

        selected = animated or valid
        if not selected:
            await m.reply_text("❌ هیچ Custom Emoji معتبر و قابل استفاده‌ای پیدا نشد.")
            return True

        set_setting("premium_emoji_pool", ",".join(selected))

        # config.py owns the live Premium Emoji state used by UI validation.
        # Mutate that module explicitly; rebinding wildcard-imported names here would
        # leave config.py unchanged until the next restart.
        cfg.VALID_CUSTOM_EMOJI_IDS.clear()
        cfg.VALID_CUSTOM_EMOJI_IDS.update(valid)
        cfg.ANIMATED_CUSTOM_EMOJI_IDS.clear()
        cfg.ANIMATED_CUSTOM_EMOJI_IDS.update(animated)
        cfg.PREMIUM_EMOJI_POOL[:] = selected

        clear_action(aid)
        audit(aid, "premium_emoji_setup", f"{len(selected)} emojis")

        if animated:
            msg = (
                f"✅ {len(selected)} Custom Emoji متحرک/ویدیویی ذخیره شد.\n"
                "از همین الان کل دکمه‌های ربات از این مجموعه استفاده می‌کنند."
            )
        else:
            msg = (
                f"✅ {len(selected)} Custom Emoji معتبر ذخیره شد.\n"
                "این مجموعه متحرک تشخیص داده نشد، ولی Premium است."
            )

        await m.reply_text(msg, reply_markup=admin_kb(aid))
        return True

    if name == "deliver":
        text = (m.text or m.caption or "").strip()
        file_id, file_type = "", ""
        if getattr(m, "photo", None):
            file_id, file_type = m.photo[-1].file_id, "photo"
        elif getattr(m, "document", None):
            file_id, file_type = m.document.file_id, "document"
        if not text and not file_id:
            await m.reply_text("متن، کانفیگ، کد یا فایل (عکس/سند) رو بفرست."); return True
        oid = to_int(payload)
        o = get_order(oid) if oid is not None else None
        if not o or oid is None or o["status"] != APPROVED:
            clear_action(aid); await m.reply_text("سفارش قابل تحویل نیست."); return True
        oid = int(oid)
        if int(o["is_gift"] or 0):
            ok = await complete_gift_with_config(
                context, oid, text or None,
                file_id=file_id or None, file_type=file_type or None,
            )
        else:
            ok = await send_config(
                context, o["user_id"], oid, o["plan_title"], text,
                file_id=file_id, file_type=file_type,
            )
        if ok:
            await resolve_admin_alerts(
                context, "deliver", int(oid),
                actor=aid,
                verdict=f"سفارش #{oid} تحویل شد",
            )
            await notify_referral_qualified(context, int(o["user_id"]), oid)
            if o["plan_id"]:
                await check_low_stock(context.bot, int(o["plan_id"]))
            clear_action(aid); audit(aid, "manual_deliver", f"{oid}:expires={o['expires_at']}")
            await return_to_screen(context, aid, m, f"a:order:{oid}")
        else:
            await m.reply_text("❌ ارسال نشد؛ شاید کاربر ربات رو بلاک کرده.")
        return True

    if name == "reject_custom":
        if not m.text: await m.reply_text("دلیل رو به صورت متن بفرست."); return True
        oid = to_int(payload)
        if oid is not None:
            await reject(context, oid, m.text.strip()[:500], actor=aid)
        clear_action(aid)
        if oid is not None:
            await return_to_screen(context, aid, m, f"a:order:{oid}")
        else:
            await m.reply_text("❌ سفارش رد شد.", reply_markup=admin_kb(aid))
        return True

    if name == "plan_add":
        if not m.text:
            return True
        product_id = to_int(payload)
        if product_id is None or not get_product(product_id):
            clear_action(aid)
            await m.reply_text("محصول پیدا نشد؛ از «محصولات» دوباره شروع کن.")
            return True
        parts = [x.strip() for x in m.text.split("|")]
        desc = ""
        if len(parts) == 2:
            title, price_s = parts
            duration_s = "30"
        elif len(parts) == 3:
            if to_int(parts[2]) is not None:
                title, price_s, duration_s = parts
            else:
                title, price_s, desc = parts
                duration_s = "30"
        elif len(parts) == 4:
            title, price_s, duration_s, desc = parts
        else:
            await m.reply_text("فرمت: عنوان تنوع | قیمت | مدت(روز) | توضیحات")
            return True
        price = to_int(price_s)
        duration = to_int(duration_s)
        if price is None or price < 0 or duration is None or not (1 <= duration <= 3650):
            await m.reply_text("اطلاعات معتبر نیست؛ قیمت باید عدد و مدت اعتبار بین ۱ تا ۳۶۵۰ روز باشد.")
            return True
        n = now()
        with db() as c:
            c.execute(
                "INSERT INTO plans(title,price,description,duration_days,product_id,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (title[:100], price, desc[:1000], duration, int(product_id), n, n)
            )
        clear_action(aid)
        audit(aid, "plan_add", f"product={product_id}:{title}:{duration}d")
        await return_to_screen(context, aid, m, f"a:product:{int(product_id)}")
        return True

    if name == "product_add":
        if not m.text:
            return True
        parts = [x.strip() for x in m.text.split("|")]
        title = parts[0] if parts else ""
        desc = parts[1] if len(parts) > 1 else ""
        if not title:
            await m.reply_text("فرمت: عنوان محصول | توضیحات (توضیحات اختیاری)")
            return True
        category_id = to_int(payload) or None
        pid = create_product(title, category_id=category_id, kind="vpn", description=desc)
        clear_action(aid)
        audit(aid, "product_add", f"{pid}:{title}")
        await return_to_screen(context, aid, m, f"a:product:{pid}")
        return True

    if name in ("product_edit_title", "product_edit_desc"):
        if not m.text:
            return True
        pid = to_int(payload)
        if pid is None or not get_product(pid):
            clear_action(aid)
            await m.reply_text("محصول پیدا نشد.")
            return True
        value = m.text.strip()
        if name == "product_edit_title":
            update_product(pid, title=value[:200])
        else:
            update_product(pid, description=value[:2000])
        clear_action(aid)
        audit(aid, "product_edit", f"{pid}:{name}")
        await return_to_screen(context, aid, m, f"a:product:{pid}")
        return True

    if name == "cat_add":
        if not m.text:
            return True
        title = m.text.strip()
        if not title:
            return True
        cid = create_plan_category(title)
        clear_action(aid)
        audit(aid, "category_add", f"{cid}:{title[:80]}")
        await return_to_screen(context, aid, m, "a:cats")
        return True

    if name == "cat_edit":
        if not m.text:
            return True
        cid = to_int(payload)
        if cid is None or not get_plan_category(cid):
            clear_action(aid)
            await m.reply_text("دسته‌بندی پیدا نشد.")
            return True
        update_plan_category(cid, title=m.text.strip()[:100])
        clear_action(aid)
        audit(aid, "category_edit", f"{cid}")
        await return_to_screen(context, aid, m, f"a:cat:{int(cid)}")
        return True

    if name == "plan_bulk_inbounds":
        pid = to_int(payload)
        if pid is None or not m.text:
            return True
        ids = parse_inbound_ids(m.text)
        if not ids:
            await m.reply_text("حداقل یک Inbound ID معتبر بفرست؛ مثال: 1,2,5")
            return True
        p = get_plan(pid)
        if not p:
            clear_action(aid)
            await m.reply_text("پلن پیدا نشد.")
            return True
        count = len(xui_services_for_plan(pid))
        set_setting(f"plan_bulk_pending_{aid}", ",".join(str(x) for x in ids))
        clear_action(aid)
        await m.reply_text(
            "🛰 <b>تأیید اعمال گروهی Inbound</b>\n\n"
            f"📦 {esc(p['display_title'] or p['title'])}\n"
            f"🛰 Inbound جدید: <code>{esc(','.join(str(x) for x in ids))}</code>\n"
            f"👥 سرویس‌های متأثر: <b>{count}</b>\n\n"
            "اینباندهای قبلی از این کلاینت‌ها جدا می‌شوند و اینباند جدید اضافه می‌شود. "
            "لینک ساب، حجم و انقضای کاربران دست نمی‌خورد.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ اعمال کن", callback_data=f"a:pbinbok:{pid}")],
                [InlineKeyboardButton("🔙 انصراف", callback_data=f"a:plan:{pid}")],
            ]),
        )
        return True

    if name.startswith("plan_edit_"):
        pid = to_int(payload)
        if pid is None or not m.text: return True
        field = name.replace("plan_edit_","")
        if field == "price":
            v = to_int(m.text)
            if v is None or v < 0:
                await m.reply_text("قیمت فقط عدد مثبت."); return True
            col, val = "price", v
        elif field == "title":
            col, val = "title", m.text.strip()[:100]
        elif field == "desc":
            col, val = "description", m.text.strip()[:1000]
        elif field == "duration":
            v = parse_days(m.text)
            if v is None or not (0 < v <= 3650):
                await m.reply_text(
                    "مدت اعتبار باید بین ۰ و ۳۶۵۰ روز باشد.\n"
                    "اعشار و واحد ساعت مجاز است: <code>0.5</code> یا <code>12h</code>",
                    parse_mode="HTML",
                )
                return True
            col, val = "duration_days", v
        elif field == "xui_inbounds":
            ids = parse_inbound_ids(m.text)
            if not ids:
                await m.reply_text("حداقل یک Inbound ID معتبر بفرست؛ مثال: 1,2,5")
                return True
            col, val = "xui_inbound_ids", ",".join(str(x) for x in ids)
        elif field == "xui_traffic":
            v = parse_size_gb(m.text)
            if v is None or not (0 <= v <= 1000000):
                await m.reply_text(
                    "حجم باید بین ۰ تا ۱,۰۰۰,۰۰۰ GB باشد؛ صفر یعنی نامحدود.\n"
                    "واحد مجاز است: <code>500M</code> یا <code>0.5</code> یا <code>2</code>",
                    parse_mode="HTML",
                )
                return True
            col, val = "xui_traffic_gb", v
        elif field == "xui_ip":
            v = to_int(m.text)
            if v is None or not (0 <= v <= 1000):
                await m.reply_text("IP Limit باید بین ۰ تا ۱۰۰۰ باشد؛ صفر یعنی بدون محدودیت.")
                return True
            col, val = "xui_ip_limit", v
        elif field == "stock_limit":
            v = to_int(m.text)
            if v is None or not (0 <= v <= 1_000_000):
                await m.reply_text(
                    "ظرفیت فروش باید بین ۰ تا ۱,۰۰۰,۰۰۰ باشد؛ صفر یعنی بدون سقف."
                )
                return True
            col, val = "stock_limit", v
        else:
            clear_action(aid); return True
        with db() as c:
            c.execute(f"UPDATE plans SET {col}=?,updated_at=? WHERE id=?", (val, now(), pid))
        clear_action(aid); audit(aid, "plan_edit", f"{pid}:{field}")
        await return_to_screen(context, aid, m, f"a:plan:{int(pid)}"); return True

    if name == "test_stock_add":
        if not m.text:
            await m.reply_text("کانفیگ‌ها را به صورت متن بفرست؛ هر خط یک کانفیگ.")
            return True

        configs = [x.strip() for x in m.text.splitlines() if x.strip()]
        n = add_test_stock(configs)
        set_setting("test_low_stock_alerted", "0")
        await check_test_low_stock(context.bot)
        clear_action(aid)
        audit(aid, "test_stock_add", str(n))
        await return_to_screen(context, aid, m, "a:teststock")
        return True

    if name == "stock_add":
        pid = to_int(payload)
        if pid is None or not m.text: return True
        configs = [x.strip() for x in m.text.splitlines() if x.strip()]
        n = add_stock(pid, configs)
        await check_low_stock(context.bot, pid)
        clear_action(aid); audit(aid, "stock_add", f"{pid}:{n}")
        await return_to_screen(context, aid, m, f"a:stockp:{int(pid)}")
        return True

    if name == "coupon_bulk":
        if not m.text:
            return True
        parts = [x.strip() for x in m.text.split("|")]
        if len(parts) < 5 or len(parts) > 8:
            await m.reply_text(
                "فرمت: <code>تعداد | طول | نوع | مقدار | سقف | روز | پیشوند | محدوده</code>",
                parse_mode="HTML",
            )
            return True
        parts += [""] * (8 - len(parts))
        count_s, len_s, kind_s, val_s, max_s, days_s, prefix, scope_tok = parts[:8]
        count = to_int(count_s)
        len_match = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+)\s*)?", len_s or "")
        if not len_match:
            await m.reply_text("طول را مثل <code>8</code> یا <code>8-12</code> بفرست.", parse_mode="HTML")
            return True
        min_len = int(len_match.group(1))
        max_len = int(len_match.group(2) or len_match.group(1))
        kind_map = {
            "percent": KIND_PERCENT, "درصدی": KIND_PERCENT, "درصد": KIND_PERCENT, "%": KIND_PERCENT,
            "fixed": KIND_FIXED, "مبلغ ثابت": KIND_FIXED, "ثابت": KIND_FIXED,
            "wallet": KIND_WALLET, "هدیه نقدی": KIND_WALLET, "کیف پول": KIND_WALLET,
        }
        kind = kind_map.get((kind_s or "").strip().lower())
        value = to_int(val_s)
        max_uses = to_int(max_s)
        days = to_int(days_s) if days_s else 0
        if (
            count is None or value is None or max_uses is None or days is None
            or days < 0 or kind is None
        ):
            await m.reply_text(
                "تعداد/نوع/مقدار/سقف/روز معتبر نیست.\n"
                "مثال: <code>20 | 8-12 | percent | 15 | 10 | 7 | ZK</code>",
                parse_mode="HTML",
            )
            return True
        scope_parsed = parse_coupon_scope_token(scope_tok)
        if scope_parsed is None:
            await m.reply_text(
                "محدوده معتبر نیست؛ خالی بگذار یا مثل <code>product:3</code> / <code>category:2</code> / <code>plan:5</code> بفرست."
            )
            return True
        scope_type, scope_id = scope_parsed
        ok, result = bulk_create_coupons(
            count, kind, value, max_uses,
            min_len=min_len, max_len=max_len, prefix=prefix,
            expires_at=coupon_expiry_from_days(days),
            scope_type=scope_type, scope_id=scope_id,
        )
        if not ok:
            await m.reply_text(f"❌ {result}")
            return True
        clear_action(aid)
        audit(aid, "coupon_bulk", f"{kind}:{len(result)}:{prefix}:{scope_type}")
        value_label = f"{value}%" if kind == KIND_PERCENT else money(value)
        header = (
            f"✅ <b>{len(result)} کد ساخته شد</b>\n"
            f"نوع: {COUPON_KIND_LABELS.get(kind, kind)} • مقدار: {value_label}\n"
            f"سقف هر کد: {'نامحدود' if max_uses <= 0 else max_uses}"
            f" • اعتبار: {'بدون انقضا' if days <= 0 else f'{days} روز'}\n"
            f"محدوده: {esc(coupon_scope_title(scope_type, scope_id))}\n\n"
        )
        chunks = []
        cur = header
        for code in result:
            line = f"<code>{esc(code)}</code>\n"
            if len(cur) + len(line) > 3500:
                chunks.append(cur)
                cur = ""
            cur += line
        chunks.append(cur)
        for idx, chunk in enumerate(chunks):
            kb = (
                InlineKeyboardMarkup([[InlineKeyboardButton("🎟 کدها", callback_data="a:coupons")]])
                if idx == len(chunks) - 1 else None
            )
            await m.reply_text(chunk, parse_mode="HTML", reply_markup=kb)
        return True

    if name == "coupon_add":
        if not m.text: return True
        p = [x.strip() for x in m.text.split("|")]
        if len(p) < 4 or len(p) > 8:
            await m.reply_text(
                "فرمت: <code>CODE | percent/fixed/wallet | value | max_uses</code>\n"
                "اختیاری: <code>| days | min_amount | max_discount | scope</code>",
                parse_mode="HTML",
            )
            return True
        p += [""] * (8 - len(p))
        code, kind, val_s, max_s, days_s, min_s, cap_s, scope_tok = p[:8]
        kind = kind.lower()
        val, maxu = to_int(val_s), to_int(max_s)
        days = to_int(days_s) if days_s else 0
        min_amount = to_int(min_s) if min_s else 0
        max_discount = to_int(cap_s) if cap_s else 0
        if val is None or maxu is None or days is None or min_amount is None or max_discount is None:
            await m.reply_text("مقادیر نامعتبر."); return True
        scope_parsed = parse_coupon_scope_token(scope_tok)
        if scope_parsed is None:
            await m.reply_text("محدوده معتبر نیست؛ خالی بگذار یا مثل <code>product:3</code> بفرست.")
            return True
        scope_type, scope_id = scope_parsed
        ok, result = create_coupon(
            code, kind, val, maxu,
            expires_at=coupon_expiry_from_days(days),
            min_amount=min_amount,
            max_discount=max_discount,
            scope_type=scope_type,
            scope_id=scope_id,
        )
        if not ok:
            await m.reply_text(f"❌ {result}"); return True
        clear_action(aid); audit(aid, "coupon_add", result)
        await return_to_screen(context, aid, m, "a:coupons")
        return True

    if name == "coupon_step":
        if not m.text:
            return True
        parts = (payload or "").split("|")
        parts += [""] * (8 - len(parts))
        kind, field, code, val_s, max_s, days_s, scope_type, scope_sid = parts[:8]
        scope_type = scope_type or COUPON_SCOPE_ALL
        scope_id = to_int(scope_sid) or 0

        if field == "code":
            new_code = m.text.strip().replace(" ", "")
            if not re.fullmatch(r"[A-Za-z0-9_-]{2,30}", new_code):
                await m.reply_text("کد باید ۲ تا ۳۰ کاراکتر انگلیسی/عدد باشد؛ دوباره بفرست:")
                return True
            set_action(
                aid, "coupon_step",
                "|".join([kind, "value", new_code, "", "", "", scope_type, str(scope_id)]),
            )
            if kind == "wallet":
                prompt = (
                    f"💰 مبلغ شارژ کیف پول را به تومان بفرست.\n"
                    f"بازه مجاز: <b>{money(WALLET_CODE_MIN)}</b> تا <b>{money(WALLET_CODE_MAX)}</b>"
                )
            elif kind == "percent":
                prompt = "📉 درصد تخفیف را بفرست (۱ تا ۱۰۰)."
            else:
                prompt = "💵 مبلغ ثابت تخفیف را به تومان بفرست."
            await m.reply_text(prompt, parse_mode="HTML")
            return True

        if field == "value":
            value = to_int(m.text)
            if value is None or value <= 0:
                await m.reply_text("فقط عدد مثبت بفرست:")
                return True
            set_action(
                aid, "coupon_step",
                "|".join([kind, "max", code, str(value), "", "", scope_type, str(scope_id)]),
            )
            extra = (
                "برای کد هدیه نقدی اجباری است (حداقل ۱)."
                if kind == "wallet" else "۰ یعنی نامحدود."
            )
            await m.reply_text(f"👥 سقف استفاده را بفرست؛ {extra}")
            return True

        if field == "max":
            max_uses = to_int(m.text)
            if max_uses is None or max_uses < 0:
                await m.reply_text("عدد صفر یا مثبت بفرست:")
                return True
            if kind == "wallet" and max_uses <= 0:
                await m.reply_text("کد هدیه نقدی نمی‌تواند نامحدود باشد؛ حداقل ۱ بفرست.")
                return True
            set_action(
                aid, "coupon_step",
                "|".join([kind, "days", code, val_s, str(max_uses), "", scope_type, str(scope_id)]),
            )
            await m.reply_text("🗓 مدت اعتبار به روز را بفرست؛ ۰ یعنی بدون انقضا.")
            return True

        if field == "days":
            days = to_int(m.text)
            if days is None or days < 0 or days > 3650:
                await m.reply_text("عدد بین ۰ تا ۳۶۵۰ بفرست:")
                return True
            value = to_int(val_s) or 0
            max_uses = to_int(max_s) or 0
            ok, result = create_coupon(
                code, kind, value, max_uses,
                expires_at=coupon_expiry_from_days(days),
                scope_type=scope_type,
                scope_id=scope_id,
            )
            if not ok:
                await m.reply_text(f"❌ {result}\nدوباره از «➕ ساخت کد» شروع کن.")
                clear_action(aid)
                return True
            clear_action(aid)
            audit(aid, "coupon_add", f"{kind}:{result}")
            await return_to_screen(context, aid, m, "a:coupons")
            return True
        clear_action(aid)
        return True

    # ---------------------------- Wheel of fortune ----------------------------
    if name == "wheel_cost":
        if not m.text: return True
        value = to_int(m.text)
        if value is None or value < 0 or value > 1_000_000:
            await m.reply_text("عدد بین ۰ تا ۱,۰۰۰,۰۰۰ بفرست.")
            return True
        set_setting("wheel_cost", str(value))
        clear_action(aid); audit(aid, "wheel_cost", str(value))
        await return_to_screen(context, aid, m, "a:wheel")
        return True

    if name == "wheel_cooldown":
        if not m.text: return True
        value = to_int(m.text)
        if value is None or value < 0 or value > 720:
            await m.reply_text("عدد بین ۰ تا ۷۲۰ ساعت بفرست.")
            return True
        set_setting("wheel_cooldown_hours", str(value))
        clear_action(aid); audit(aid, "wheel_cooldown", str(value))
        await return_to_screen(context, aid, m, "a:wheel")
        return True

    # ---------------------------- Referral program ----------------------------
    if name in ("ref_percent", "ref_bonus", "ref_bonus_percent", "ref_max_invites",
                "ref_milestone_percent", "ref_invites", "ref_buys"):
        if not m.text:
            return True
        value = to_int(m.text)
        limits = {
            "ref_percent": (0, 100, "درصد بین ۰ تا ۱۰۰ بفرست."),
            "ref_bonus": (0, 100_000_000, "مبلغ بین ۰ تا ۱۰۰,۰۰۰,۰۰۰ تومان بفرست."),
            "ref_bonus_percent": (0, 100, "درصد بین ۰ تا ۱۰۰ بفرست."),
            "ref_max_invites": (0, 1_000_000, "عدد بین ۰ تا ۱,۰۰۰,۰۰۰ بفرست."),
            "ref_milestone_percent": (0, 100, "درصد بین ۰ تا ۱۰۰ بفرست."),
            "ref_invites": (0, 10_000, "عدد بین ۰ تا ۱۰,۰۰۰ بفرست."),
            "ref_buys": (0, 10_000, "عدد بین ۰ تا ۱۰,۰۰۰ بفرست."),
        }
        low, high, error = limits[name]
        if value is None or value < low or value > high:
            await m.reply_text(error)
            return True
        keys = {
            "ref_percent": "referral_commission_percent",
            "ref_bonus": "referral_buyer_bonus",
            "ref_bonus_percent": "referral_buyer_bonus_percent",
            "ref_max_invites": "referral_max_invites",
            "ref_milestone_percent": "referral_milestone_percent",
            "ref_invites": "referral_milestone_invites",
            "ref_buys": "referral_milestone_buys",
        }
        set_setting(keys[name], str(value))
        clear_action(aid)
        audit(aid, name, str(value))
        await return_to_screen(context, aid, m, "a:referral")
        return True

    if name == "wheel_prize_add":
        if not m.text: return True
        parts = [x.strip() for x in m.text.split("|")]
        if len(parts) != 4:
            await m.reply_text(
                "فرمت: <code>برچسب | wallet/coupon/none | مقدار | وزن</code>",
                parse_mode="HTML",
            )
            return True
        label, kind, value_s, weight_s = parts
        kind = kind.lower()
        value, weight = to_int(value_s), to_int(weight_s)
        if value is None or weight is None or kind not in wheelmod.PRIZE_KINDS:
            await m.reply_text("نوع، مقدار یا وزن نامعتبر است.")
            return True

        current = wheel_settings()["prizes"]
        if len(current) >= wheelmod.MAX_SECTORS:
            await m.reply_text(
                f"حداکثر {wheelmod.MAX_SECTORS} سکتور مجاز است؛ اول یکی را حذف کن."
            )
            return True

        candidate = current + [{
            "label": label, "kind": kind, "value": value, "weight": weight,
        }]
        stored = wheel_set_prizes(candidate)
        if len(stored) != len(candidate):
            await m.reply_text(
                "❌ این سکتور پذیرفته نشد.\n"
                "«wallet» مقدار مثبت تا ۵٬۰۰۰٬۰۰۰ • «coupon» درصد ۱ تا ۱۰۰ • وزن باید مثبت باشد."
            )
            return True

        clear_action(aid); audit(aid, "wheel_prize_add", label[:40])
        await return_to_screen(context, aid, m, "a:wprizes")
        return True

    if name == "target_broadcast":
        segment = payload
        ids = segment_user_ids(segment)
        clear_action(aid)
        if not ids:
            await m.reply_text("این سگمنت دیگر کاربری ندارد.", reply_markup=admin_kb(aid))
            return True
        create_broadcast_pending(
            aid, scope="segment", segment=segment,
            from_chat_id=m.chat_id, message_id=m.message_id, count=len(ids),
        )
        await m.reply_text(
            "🎯 <b>تأیید ارسال هدفمند</b>\n\n"
            f"📌 سگمنت: <b>{esc(segment_display_label(segment))}</b>\n"
            f"👥 گیرندگان: <b>{len(ids)}</b> کاربر\n\n"
            "اگر پیام درست است تأیید کن تا شروع شود؛ می‌توانی اول به خودت تست بفرستی.",
            parse_mode="HTML",
            reply_markup=broadcast_confirm_kb(),
        )
        return True

    if name == "wallet_adjust":
        uid = to_int(payload)
        if uid is None or not get_user(uid) or not m.text:
            return True
        parts = [x.strip() for x in m.text.split("|", 1)]
        amount = to_int(parts[0])
        note = parts[1] if len(parts)>1 else "تغییر دستی ادمین"
        if amount is None or amount == 0 or abs(amount)>100_000_000:
            await m.reply_text("مبلغ معتبر نیست.")
            return True
        ok,new=change_wallet(uid,amount,"admin_adjust",reference_type="admin",reference_id=aid,note=note,allow_negative=False)
        if not ok:
            await m.reply_text("موجودی برای این کاهش کافی نیست یا کاربر پیدا نشد.")
            return True
        clear_action(aid); audit(aid,"wallet_adjust",f"user={uid};amount={amount}")
        await m.reply_text(f"✅ کیف پول تغییر کرد. موجودی جدید: {money(new)}", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("👤 پروفایل",callback_data=f"a:user:{uid}")]]))
        try: await context.bot.send_message(uid,f"💳 موجودی کیف پول شما تغییر کرد.\nموجودی جدید: <b>{money(new)}</b>",parse_mode="HTML")
        except TelegramError: pass
        return True

    if name == "global_search":
        if not m.text:
            await m.reply_text("عبارت جستجو را بفرست.")
            return True
        term=m.text.strip()
        result=global_search(term)
        clear_action(aid)
        lines=[f"🔍 <b>جستجوی سراسری:</b> <code>{esc(term[:100])}</code>\n"]
        buttons=[]
        for urow in result["users"][:5]:
            lines.append(f"\n👤 {esc(urow['full_name'])} • <code>{urow['user_id']}</code> • {esc(username_text(urow['username']))}")
            buttons.append([InlineKeyboardButton(f"👤 {urow['full_name']}",callback_data=f"a:user:{urow['user_id']}")])
        for o in result["orders"][:5]:
            lines.append(f"\n🧾 سفارش #{o['id']} • کاربر <code>{o['user_id']}</code> • {esc(o['plan_title'])} • {STATUS.get(o['status'],o['status'])}")
            buttons.append([InlineKeyboardButton(f"🧾 سفارش #{o['id']}",callback_data=f"a:order:{o['id']}")])
        for cp in result["coupons"][:5]:
            lines.append(f"\n🎟 کد: <code>{esc(cp['code'])}</code> • استفاده {cp['used_count']}/{cp['max_uses'] or '∞'}")
            buttons.append([InlineKeyboardButton(f"🎟 {cp['code']}",callback_data=f"a:coupon:{cp['id']}")])
        for item in result["configs"][:5]:
            lines.append(f"\n🔐 {esc(item['plan_title'] or 'کانفیگ')} • {esc(item['status'])} • <code>{esc(_config_preview(item['config'],70))}</code>")
        if len(lines)==1: lines.append("\nنتیجه‌ای پیدا نشد.")
        buttons.append([InlineKeyboardButton("🛡 پنل",callback_data="a:panel")])
        await m.reply_text(premium_html("\n".join(lines)),parse_mode="HTML",reply_markup=InlineKeyboardMarkup(buttons[:16]))
        return True

    if name == "config_search":
        if not m.text:
            await m.reply_text("حداقل ۴ کاراکتر از کانفیگ را بفرست.")
            return True

        term = m.text.strip()
        if len(term) < 4:
            await m.reply_text("عبارت جستجو باید حداقل ۴ کاراکتر باشد.")
            return True

        results = search_config_records(term)
        clear_action(aid)

        if not results:
            await m.reply_text("🔎 نتیجه‌ای پیدا نشد.", reply_markup=admin_kb(aid))
            return True

        lines = [f"🔎 <b>نتیجه جستجو:</b> <code>{esc(term[:80])}</code>\n"]
        buttons = []

        for idx, r in enumerate(results[:15], 1):
            status_map = {
                "available": "🟢 آزاد",
                "reserved": "🟡 رزرو",
                "used": "🔐 مصرف‌شده",
            }
            status = status_map.get(str(r["status"]), esc(r["status"]))
            lines.append(
                f"\n<b>{idx}.</b> {status} • {esc(r['plan_title'] or '—')}\n"
                f"👤 {esc(r['full_name'] or '—')}"
                + (f" • <code>{r['user_id']}</code>" if r["user_id"] else "")
                + f"\n<code>{esc(_config_preview(r['config'], 90))}</code>"
            )

            if r["kind"] == "normal" and r["status"] == "available":
                buttons.append([InlineKeyboardButton(
                    f"🔐 نتیجه {idx}",
                    callback_data=f"a:stockitem:{r['plan_id']}:{r['inventory_id']}:0"
                )])
            elif r["kind"] in {"normal", "manual"} and r["order_id"]:
                buttons.append([InlineKeyboardButton(
                    f"🧾 نتیجه {idx} • سفارش #{r['order_id']}",
                    callback_data=f"a:deliveryitem:{r['order_id']}:0"
                )])
            elif r["kind"] == "test" and r["status"] == "available":
                buttons.append([InlineKeyboardButton(
                    f"🧪 نتیجه {idx}",
                    callback_data=f"a:testitem:{r['inventory_id']}:0"
                )])
            elif r["kind"] == "test" and r["user_id"]:
                buttons.append([InlineKeyboardButton(
                    f"🧪 نتیجه {idx} • تحویل تست",
                    callback_data=f"a:testdeliveryitem:{r['user_id']}:0"
                )])

        buttons.append([InlineKeyboardButton("🛡 پنل مدیریت", callback_data="a:panel")])
        await m.reply_text(
            premium_html("\n".join(lines)),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(buttons[:16])
        )
        return True

    if name == "user_note":
        uid = to_int(payload)
        if uid is None or not get_user(uid):
            clear_action(aid)
            await m.reply_text("کاربر پیدا نشد.")
            return True

        if not m.text:
            await m.reply_text("یادداشت را به صورت متن بفرست.")
            return True

        value = m.text.strip()
        if value == "-":
            value = ""

        set_user_note(uid, value)
        clear_action(aid)
        audit(aid, "user_note_set", f"{uid}:{'saved' if value else 'deleted'}")
        await return_to_screen(context, aid, m, f"a:user:{int(uid)}")
        return True

    if name == "user_search":
        if not m.text: return True
        u = find_user(m.text)
        if not u:
            await m.reply_text("❌ کاربر پیدا نشد. دوباره بفرست یا /cancel."); return True
        clear_action(aid)
        await m.reply_text(
            "✅ پیدا شد:",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton(f"👤 {u['full_name']} • {u['user_id']}", callback_data=f"a:user:{u['user_id']}")
            ]])
        ); return True

    if name == "card_add":
        if not m.text or not m.text.strip():
            return True
        parts = [p.strip() for p in re.split(r"[|\n,]", m.text) if p.strip()]
        number, error = parse_card_input(parts[0] if parts else "")
        if number is None:
            await m.reply_text(f"❌ {error}\nدوباره بفرست یا /cancel را بزن.")
            return True
        holder = parts[1] if len(parts) > 1 else ""
        if not holder:
            await m.reply_text(
                "نام صاحب کارت را هم بفرست.\nقالب: <code>شماره کارت | نام صاحب کارت | بانک</code>",
                parse_mode="HTML",
            )
            return True
        bank = parts[2] if len(parts) > 2 else bank_for(number)
        card_id, error = add_card(number, holder, bank=bank, actor=aid)
        if card_id is None:
            await m.reply_text(f"❌ {error}")
            return True
        clear_action(aid)
        audit(aid, "card_add", f"card={card_id}")
        await return_to_screen(context, aid, m, "a:cards")
        return True

    if name == "card_edit":
        cid_raw, _, field = payload.partition(":")
        card = get_card(to_int(cid_raw) if cid_raw else None)
        if not card or field not in {"holder", "bank", "note"}:
            clear_action(aid)
            return True
        if not m.text or not m.text.strip():
            return True
        ok, error = update_card(card["id"], **{field: m.text.strip()}, actor=aid)
        if not ok:
            await m.reply_text(f"❌ {error}")
            return True
        clear_action(aid)
        await return_to_screen(context, aid, m, f"a:card:{int(card['id'])}")
        return True

    if name == "crypto_rate":
        value = to_int(m.text or "")
        if value is None or not (1_000 <= value <= 100_000_000):
            await m.reply_text("یک عدد معتبر بفرست: قیمت هر تتر به تومان (بین ۱٫۰۰۰ تا ۱۰۰٫۰۰۰٫۰۰۰).")
            return True
        set_setting("crypto_usdt_toman", str(value))
        set_setting("crypto_rate_updated_at", now())
        clear_action(aid)
        audit(aid, "crypto_rate", str(value))
        await return_to_screen(context, aid, m, "a:crypto")
        return True

    if name == "crypto_ttl":
        value = to_int(m.text or "")
        if value is None or not (crypto_pay.MIN_TTL_MINUTES <= value <= crypto_pay.MAX_TTL_MINUTES):
            await m.reply_text(
                f"عددی بین {crypto_pay.MIN_TTL_MINUTES} تا {crypto_pay.MAX_TTL_MINUTES} دقیقه بفرست."
            )
            return True
        set_setting("crypto_invoice_ttl_minutes", str(value))
        clear_action(aid)
        audit(aid, "crypto_ttl", str(value))
        await return_to_screen(context, aid, m, "a:crypto")
        return True

    if name == "crypto_withdraw":
        chain_key = (payload or "").strip().lower()
        if not m.text or not m.text.strip():
            return True
        ok, error = crypto_pay.set_withdraw_address(chain_key, m.text.strip(), actor=aid)
        if not ok:
            # Keep the staged action: a mistyped address is one retry, not a restart.
            await m.reply_text(
                f"❌ {error}\nآدرس را دوباره بفرست یا /cancel را بزن.",
                parse_mode="HTML",
            )
            return True
        clear_action(aid)
        await return_to_screen(context, aid, m, "a:paywithdraw")
        return True

    if name == "crypto_seedpool":
        chain_key = (payload or "").strip().lower()
        count = to_int(m.text or "")
        if count is None or not (1 <= count <= 100):
            await m.reply_text("تعدادی بین ۱ تا ۱۰۰ بفرست.")
            return True
        created, error = crypto_pay.seed_address_pool(chain_key, count)
        clear_action(aid)
        if error:
            await m.reply_text(f"❌ {error}")
            return True
        audit(aid, "crypto_seed_pool", f"{chain_key};{created}")
        await return_to_screen(context, aid, m, "a:crypto")
        return True

    if name == "settings_search":
        if not m.text or not m.text.strip():
            await m.reply_text("عبارت جستجو را بفرست.")
            return True
        from ..features import settings_admin as sa
        term = m.text.strip()
        hits = sa.search(term)
        clear_action(aid)
        if not hits:
            await m.reply_text(
                f"🔍 نتیجه‌ای برای «{esc(term[:60])}» پیدا نشد.",
                reply_markup=admin_kb(aid),
            )
            return True
        lines = [f"🔍 <b>نتیجه جستجوی تنظیمات:</b> <code>{esc(term[:60])}</code>", ""]
        for key, value in hits:
            shown = value if len(value) <= 120 else value[:120] + "…"
            lines.append(f"• <code>{esc(key)}</code> = {esc(shown) or '—'}")
        lines.append("")
        lines.append("برای تغییر، از صفحه‌ی همان بخش استفاده کن.")
        await m.reply_text(
            premium_html("\n".join(lines)),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⚙️ تنظیمات", callback_data="a:settings")],
                [InlineKeyboardButton("🔙 پنل", callback_data="a:panel")],
            ]),
        )
        return True

    if name == "settings_import":
        if not m.text or not m.text.strip():
            await m.reply_text("JSON تنظیمات را بفرست.")
            return True
        from ..features import settings_admin as sa
        applied, errors = sa.import_json(m.text)
        clear_action(aid)
        lines = ["📥 <b>ورود تنظیمات</b>", ""]
        lines.append(f"✅ اعمال‌شده: <b>{len(applied)}</b>")
        if applied:
            lines.append("• " + ", ".join(f"<code>{esc(k)}</code>" for k in applied[:12]))
        if errors:
            lines.append("")
            lines.append(f"⛔ رد‌شده: <b>{len(errors)}</b>")
            lines.extend(f"• {esc(e)}" for e in errors[:8])
        if applied:
            try:
                audit(aid, "settings_import", f"applied={len(applied)};errors={len(errors)}")
            except Exception:
                pass
        await m.reply_text(
            premium_html("\n".join(lines)),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⚙️ تنظیمات", callback_data="a:settings")],
            ]),
        )
        return True

    if name == "setting":
        if not m.text or not m.text.strip():
            return True

        allowed = {
            "shop_name", "support_username", "welcome_text",
            "unpaid_order_expiry_hours", "test_low_stock_threshold",
            "lost_customer_days", "vip_min_purchases",
            "force_join_channel",
            "test_xui_inbound_ids", "test_xui_traffic_gb", "test_xui_days",
            "test_xui_ip_limit", "test_stock_input",
        }
        if payload not in allowed:
            clear_action(aid)
            return True

        raw = m.text.strip()

        if payload == "unpaid_order_expiry_hours":
            value = to_int(raw)
            if value is None or not (0 <= value <= 8760):
                await m.reply_text("عدد بین ۰ تا ۸۷۶۰ بفرست. ۰ یعنی خاموش.")
                return True
            raw = str(value)

        if payload in {"lost_customer_days", "vip_min_purchases"}:
            value = to_int(raw)
            if value is None or not (1 <= value <= 3650):
                await m.reply_text("یک عدد معتبر بین ۱ تا ۳۶۵۰ بفرست.")
                return True
            raw = str(value)

        if payload in {"test_xui_inbound_ids"}:
            ids = []
            for part in raw.replace(";", ",").split(","):
                n = to_int(part.strip())
                if n and n > 0 and n not in ids:
                    ids.append(n)
            if not ids:
                await m.reply_text("❌ حداقل یک Inbound ID معتبر بفرست (مثل <code>2,3</code>).", parse_mode="HTML")
                return True
            set_setting("test_xui_inbound_ids", ",".join(str(i) for i in ids))
            clear_action(aid)
            audit(aid, "setting", "test_xui_inbound_ids")
            await m.reply_text(
                "✅ Inbound IDها ذخیره شد.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🧪 صفحه‌ی اکانت تست", callback_data="a:test")],
                ]),
            )
            return True

        if payload in {"test_xui_traffic_gb", "test_xui_days", "test_xui_ip_limit"}:
            if payload == "test_xui_ip_limit":
                value = to_int(raw)
                if value is None or value < 0:
                    await m.reply_text("❌ یک عدد صحیح معتبر بفرست (۰ = بدون محدودیت).")
                    return True
                stored = str(value)
            else:
                if payload == "test_xui_traffic_gb":
                    value = parse_size_gb(raw)
                    hint = "مثال: <code>500M</code> یا <code>0.5</code> یا <code>2</code>"
                else:
                    value = parse_days(raw)
                    hint = "مثال: <code>12h</code> یا <code>0.5</code> یا <code>30</code>"
                if value is None or value < 0:
                    await m.reply_text(f"❌ مقدار معتبر نیست.\n{hint}", parse_mode="HTML")
                    return True
                if payload == "test_xui_days" and value <= 0:
                    await m.reply_text("❌ مدت باید بزرگ‌تر از صفر باشد (مثلاً <code>12h</code>).", parse_mode="HTML")
                    return True
                stored = ("%.10g" % value)   # keep exact fractions (500M -> 0.48828125 GB)
            set_setting(payload, stored)
            clear_action(aid)
            audit(aid, "setting", payload)
            await m.reply_text(
                "✅ ذخیره شد.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🧪 صفحه‌ی اکانت تست", callback_data="a:test")],
                ]),
            )
            return True

        if payload == "test_stock_input":
            lines = [l.strip() for l in m.text.splitlines() if l.strip()]
            if not lines:
                await m.reply_text("❌ هیچ کانفیگی پیدا نشد. هر خط یک کانفیگ بفرست.")
                return True
            added = add_test_stock(lines)
            clear_action(aid)
            audit(aid, "test_stock_add", f"count={added}")
            await m.reply_text(
                f"✅ {added} کانفیگ تست اضافه شد.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🧪 صفحه‌ی اکانت تست", callback_data="a:test")],
                ]),
            )
            return True

        if payload == "force_join_channel":
            # Accepts several entries separated by comma, semicolon or newline.
            # Each may be @name, name, t.me/name, a link, or a numeric -100... id.
            entries = []
            for part in raw.replace(";", ",").replace("\n", ",").split(","):
                norm = parse_channel(part)
                if norm and norm not in entries:
                    entries.append(norm)
            if not entries:
                await m.reply_text(
                    "❌ هیچ کانال معتبری پیدا نشد.\n"
                    "مثال: <code>@chan1, @chan2</code>",
                    parse_mode="HTML",
                )
                return True

            bad = []
            for ch in entries:
                try:
                    await context.bot.get_chat(ch)
                except TelegramError as exc:
                    log.warning("force-join channel probe failed for %r: %s", ch, exc)
                    bad.append(ch)
            if bad:
                await m.reply_text(
                    "❌ این کانال‌ها پیدا نشدند یا ربات به آن‌ها دسترسی ندارد:\n"
                    + "\n".join(f"• <code>{esc(c)}</code>" for c in bad)
                    + "\n\nربات باید <b>ادمین کانال</b> باشد.",
                    parse_mode="HTML",
                )
                return True

            set_setting("force_join_channel", ", ".join(entries))
            invalidate()
            clear_action(aid)
            audit(aid, "setting", f"force_join_channel:{len(entries)}")
            await m.reply_text(
                f"✅ {len(entries)} کانال ذخیره شد.\n\n"
                + "\n".join(f"• <code>{esc(c)}</code>" for c in entries)
                + "\n\nبرای اطمینان، «🩺 بررسی کانال‌ها» را بزن.",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("📣 صفحه‌ی عضویت اجباری", callback_data="a:fj")],
                    [InlineKeyboardButton("🩺 بررسی کانال‌ها", callback_data="a:set:joincheck")],
                ]),
            )
            return True

        if payload == "test_low_stock_threshold":
            value = to_int(raw)
            if value is None or not (0 <= value <= 10000):
                await m.reply_text("حد هشدار باید عددی بین ۰ تا ۱۰۰۰۰ باشد.")
                return True
            raw = str(value)
            set_setting("test_low_stock_alerted", "0")

        set_setting(payload, raw[:1500])
        clear_action(aid)
        audit(aid, "setting", payload)
        await return_to_screen(context, aid, m, "a:settings")
        return True

    if name in {"loyalty_set", "lifecycle_set"}:
        if not m.text or not m.text.strip():
            return True
        from ..settings_schema import validate_setting
        try:
            value = validate_setting(payload, m.text.strip())
        except ValueError as exc:
            await m.reply_text(f"❌ {exc}")
            return True
        set_setting(payload, value)
        clear_action(aid)
        audit(aid, payload, value)
        target = "a:loyalty" if name == "loyalty_set" else (
            "a:backupset" if payload.startswith("backup_") else (
                "a:portalset" if payload.startswith("portal_") else "a:lifeset"
            )
        )
        await return_to_screen(context, aid, m, target)
        return True

    if name == "campaign_add":
        if not m.text:
            return True
        parts = [p.strip() for p in m.text.replace("،", "|").split("|")]
        if len(parts) < 3:
            await m.reply_text(
                "❌ فرمت درست نیست.\n<code>code | عنوان | درصد تخفیف | سقف</code>\n"
                "مثال: <code>summer | فروش تابستان | 15 | 50</code>",
                parse_mode="HTML",
            )
            return True
        code = parts[0]
        title = parts[1]
        pct = to_int(parts[2])
        cap = to_int(parts[3]) if len(parts) > 3 and parts[3] else 0
        from ..features.campaigns import create_campaign
        ok, msg = create_campaign(code, title, pct if pct is not None else -1, cap or 0)
        if not ok:
            await m.reply_text("❌ " + msg)
            return True
        clear_action(aid)
        audit(aid, "campaign_add", f"{code};{pct};{cap}")
        await return_to_screen(context, aid, m, "a:campaigns")
        return True

    if name == "xui_new_client":
        if not m.text:
            return True
        parts = [p.strip() for p in m.text.replace("،", ",").split(",")]
        if len(parts) < 3:
            await m.reply_text(
                "❌ فرمت درست نیست.\n<code>email, حجم‌GB, روز, IP, inboundIDs</code>\n"
                "مثال: <code>ali-01, 30, 30, 2, 2,3</code>",
                parse_mode="HTML",
            )
            return True
        email = parts[0][:128]
        gb = to_int(parts[1]) if len(parts) > 1 else 0
        days = to_int(parts[2]) if len(parts) > 2 else 30
        ip = to_int(parts[3]) if len(parts) > 3 and parts[3] else 1
        inb_raw = parts[4] if len(parts) > 4 else ""
        if not email or gb is None or gb < 0 or not days or days < 1:
            await m.reply_text("❌ email/حجم/روز معتبر نیست.")
            return True
        inbound_ids = []
        for chunk in inb_raw.replace(";", ",").split(","):
            n = to_int(chunk.strip())
            if n and n > 0 and n not in inbound_ids:
                inbound_ids.append(n)
        if not inbound_ids:
            await m.reply_text("❌ حداقل یک Inbound ID لازم است.")
            return True
        clear_action(aid)
        xui = XUIClient()
        try:
            import time as _t
            await xui.create_client(
                email=email,
                inbound_ids=inbound_ids,
                total_bytes=bytes_from_gb(gb),
                expiry_ms=int((_t.time() + days * 86400) * 1000),
                limit_ip=ip or 0,
                tg_id=0,
                comment="created from bot",
            )
            audit(aid, "xui_client_create", f"{email};inb={inbound_ids};gb={gb}")
            await return_to_screen(context, aid, m, "a:xuic:1")
        except Exception as exc:
            await m.reply_text(f"⛔ ساخت ناموفق:\n<code>{esc(str(exc)[:200])}</code>", parse_mode="HTML")
        return True

    if name in {"xui_set_quota", "xui_set_days"}:
        if not m.text:
            return True
        tok = payload
        email = email_for(tok)
        if not email:
            clear_action(aid)
            await m.reply_text("⌛️ منقضی شده؛ لیست را دوباره باز کن.")
            return True
        value = to_int(m.text)
        if value is None or value < 0 or (name == "xui_set_days" and value < 1):
            await m.reply_text("❌ عدد معتبر بفرست.")
            return True
        clear_action(aid)
        xui = XUIClient()
        try:
            if name == "xui_set_quota":
                await set_client_quota(xui, email, value)
            else:
                await set_client_expiry_days(xui, email, value)
            audit(aid, name, f"{email};value={value}")
            await return_to_screen(context, aid, m, f"a:xuiv:{tok}")
        except Exception as exc:
            await m.reply_text(f"⛔ خطا:\n<code>{esc(str(exc)[:200])}</code>", parse_mode="HTML")
        return True

    if name == "ticket_reply":
        tid = to_int(payload)
        t = get_ticket(tid) if tid is not None else None
        if not t or t["status"] != "open":
            clear_action(aid); await m.reply_text("تیکت بسته است."); return True
        kind, body, file_id = _ticket_payload(m)
        media = _ticket_media(m)
        if not body and not media:
            await m.reply_text("متن یا فایل پاسخ را بفرست.")
            return True
        ok = await send_ticket_reply(
            context, int(t["id"]), actor=aid,
            text=body if not media else (m.caption or ""),
            kind="photo" if getattr(m, "photo", None) else ("file" if media else "text"),
            file_id=file_id,
            copy_from=(m.chat_id, m.message_id) if media else None,
        )
        if not ok:
            await m.reply_text("❌ ارسال پاسخ ناموفق بود؛ دوباره تلاش کن.")
            return True
        clear_action(aid); audit(aid, "ticket_reply", str(t["id"]))
        await return_to_screen(context, aid, m, f"a:ticket:{int(t['id'])}")
        return True

    if name == "ticket_quick_add":
        if not m.text or "::" not in m.text:
            await m.reply_text("❌ فرمت درست نیست: <code>عنوان::متن پاسخ</code>", parse_mode="HTML")
            return True
        label, body = m.text.split("::", 1)
        from ..features.support_quality import add_quick_reply
        ok, msg = add_quick_reply(label, body)
        if not ok:
            await m.reply_text("❌ " + msg)
            return True
        clear_action(aid)
        audit(aid, "ticket_quick_add", label.strip()[:24])
        await return_to_screen(context, aid, m, "a:tquick")
        return True

    if name == "ticket_tag_add":
        tid = to_int(payload)
        raw = (m.text or "").strip().replace(",", "")
        if tid is None or not raw:
            clear_action(aid)
            await m.reply_text("برچسب معتبر نیست.")
            return True
        from ..features.support_quality import toggle_ticket_tag
        t = get_ticket(tid)
        if not t:
            clear_action(aid)
            await m.reply_text("تیکت پیدا نشد.")
            return True
        toggle_ticket_tag(tid, raw[:24], t=t)
        clear_action(aid)
        audit(aid, "ticket_tag", f"{tid}:{raw[:24]}")
        await return_to_screen(context, aid, m, f"a:ttag:{tid}")
        return True

    if name == "ticket_note":
        tid = to_int(payload)
        t = get_ticket(tid) if tid is not None else None
        if not t:
            clear_action(aid); await m.reply_text("تیکت پیدا نشد."); return True
        body = (m.text or m.caption or "").strip()
        if not body:
            await m.reply_text("یادداشت را به صورت متن بنویس.")
            return True
        add_ticket_message(
            int(t["id"]), sender_id=aid, direction="note", kind="text",
            body=body[:800], tg_message_id=m.message_id,
        )
        clear_action(aid); audit(aid, "ticket_note", str(t["id"]))
        await return_to_screen(context, aid, m, f"a:ticket:{int(t['id'])}")
        return True

    if name == "ticket_search":
        term = (m.text or "").strip()
        clear_action(aid)
        if not term:
            await m.reply_text("عبارت جستجو خالی بود.", reply_markup=admin_kb(aid))
            return True
        rows = search_tickets(term)
        if not rows:
            await m.reply_text(
                f"🔍 تیکتی برای «{esc(term)}» پیدا نشد.",
                parse_mode="HTML", reply_markup=admin_kb(aid),
            )
            return True
        kb_rows = [
            [InlineKeyboardButton(ticket_list_label(r), callback_data=f"a:ticket:{r['id']}")]
            for r in rows[:PAGE_SIZE]
        ]
        kb_rows.append([InlineKeyboardButton("🎫 همه تیکت‌ها", callback_data="a:tickets:0")])
        await m.reply_text(
            f"🔍 <b>نتیجه جستجوی تیکت</b>\n«{esc(term)}» • {len(rows[:PAGE_SIZE])} مورد",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(kb_rows),
        )
        return True

    if name == "broadcast":
        ids = broadcast_recipient_ids()
        clear_action(aid)
        if not ids:
            await m.reply_text("📭 کاربر فعالی برای ارسال وجود ندارد.", reply_markup=admin_kb(aid))
            return True
        create_broadcast_pending(
            aid, scope="all", segment="",
            from_chat_id=m.chat_id, message_id=m.message_id, count=len(ids),
        )
        await m.reply_text(
            "📢 <b>تأیید ارسال همگانی</b>\n\n"
            f"👥 گیرندگان: <b>{len(ids)}</b> کاربر (بلاک‌شده‌ها کنار گذاشته شده‌اند)\n\n"
            "تا تأیید نکنی هیچ‌چیز ارسال نمی‌شود؛ می‌توانی اول به خودت تست بفرستی.",
            parse_mode="HTML",
            reply_markup=broadcast_confirm_kb(),
        )
        return True

    return False
