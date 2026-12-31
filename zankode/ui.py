# -*- coding: utf-8 -*-
"""User/admin keyboards and text rendering helpers."""

from .config import *
from .config import _TelegramInlineKeyboardButton, _premium_icon_for_text, _valid_premium_id
from .config import _premium_style_for_button
from .utils import *
from .storage import *
from .roles import can_see
from .payments import crypto as crypto_pay
from .payments.cards import active_card, format_card, get_card

def _visible_rows(uid: Optional[int], rows) -> list:
    """Drop buttons the caller's role cannot use; ``uid=None`` keeps everything.

    Same predicate as the callback gate, so the menu and the gate cannot disagree.
    """
    if uid is None:
        return rows
    out = []
    for row in rows:
        kept = []
        for b in row:
            data = getattr(b, "callback_data", "") or ""
            # Only admin callbacks are gated; user-namespace buttons always stay.
            if data.startswith("a:") and not can_see(uid, data):
                continue
            kept.append(b)
        if kept:
            out.append(kept)
    return out

def _user_icon_setting_key(slot: str) -> str:
    return f"user_icon_{slot}"

def _user_icon_value(slot: str) -> str:
    return setting(_user_icon_setting_key(slot), "").strip()

def _user_icon_preview(slot: str) -> str:
    raw = _user_icon_value(slot)
    if raw.startswith("custom:"):
        return "Premium ✨"
    if raw.startswith("unicode:"):
        return raw.split(":", 1)[1] or "—"
    fallback = USER_MENU_ICON_SLOTS.get(slot)
    return fallback[1] if fallback else "—"

def user_menu_button(
    slot: str,
    title: str,
    *,
    callback_data: str,
    style: Optional[str] = None,
) -> _TelegramInlineKeyboardButton:
    """
    Only user-side navigation buttons use this.
    Admin buttons remain untouched.
    Supports either a normal Unicode emoji or one exact Premium Custom Emoji per slot.
    ``style`` is kept for call-site readability but the colour pattern decides:
    this factory bypasses the global wrapper, so it applies the same resolver.
    """
    meta = USER_MENU_ICON_SLOTS.get(slot)
    fallback_unicode = meta[1] if meta else ""
    fallback_custom = meta[2] if meta else ""

    raw = _user_icon_value(slot)
    custom_id = ""
    prefix = ""

    if raw.startswith("custom:"):
        custom_id = raw.split(":", 1)[1].strip()
    elif raw.startswith("unicode:"):
        prefix = raw.split(":", 1)[1].strip()
    else:
        if USE_CUSTOM_EMOJI:
            custom_id = _valid_premium_id(fallback_custom)
        if not custom_id:
            prefix = fallback_unicode

    kwargs: dict[str, Any] = {
        "callback_data": callback_data,
        "style": _premium_style_for_button(title, callback_data),
    }

    display = title
    if custom_id:
        kwargs["icon_custom_emoji_id"] = custom_id
    elif prefix:
        display = f"{prefix} {title}"

    # Direct PTB button: bypasses global auto-icon assignment intentionally.
    return _TelegramInlineKeyboardButton(display, **kwargs)

def user_button(
    text: str,
    *,
    callback_data: str,
    style: Optional[str] = None,
    icon_custom_emoji_id: str = "",
) -> InlineKeyboardButton:
    """Create a user-facing button with Premium icon and style support."""
    kwargs: dict[str, Any] = {
        "callback_data": callback_data,
    }
    if style:
        kwargs["style"] = style

    if USE_CUSTOM_EMOJI:
        resolved = _valid_premium_id(icon_custom_emoji_id) or _premium_icon_for_text(text)
        if resolved:
            kwargs["icon_custom_emoji_id"] = resolved

    return InlineKeyboardButton(text, **kwargs)

def _test_label() -> str:
    """Category name the free test is bound to (empty when unset)."""
    try:
        from .testaccounts import test_category_title
        return test_category_title()
    except Exception:
        return ""


def _test_button_title(uid: int = 0) -> str:
    """Main-menu label: category only — quota/time live on the test page."""
    from .i18n import t_user

    label = _test_label()
    return t_user(uid, "btn.test_with", label=label) if label else t_user(uid, "btn.test")


def home_text(uid: int, *, intro: str = "") -> str:
    """The single home header: ``/start`` and the home button both render this.

    Status first, chrome never — no ASCII frame, no greeting sentence, no
    instruction line. ``intro`` carries the admin welcome text and is only
    passed for a user who has never seen the bot before.
    """
    from .i18n import t_user

    stats = account_stats(uid) if uid else {"delivered": 0, "pending": 0}
    balance = wallet_balance(uid) if uid else 0
    unread = ticket_unread_for_user(uid) if uid else 0

    lines = [
        f"🛍️ <b>{esc(brand())}</b>",
        divider(),
        t_user(uid, "home.balance", amount=money(balance)),
        t_user(uid, "home.active_stats", active=stats["delivered"], pending=stats["pending"]),
    ]
    if unread:
        lines.append(t_user(uid, "home.open_tickets", count=unread))

    text = "\n".join(lines)
    if intro:
        text = f"{text}\n\n{intro}"
    return text


def main_kb(uid: int) -> InlineKeyboardMarkup:
    from .i18n import t_user

    def lab(key: str, **kw) -> str:
        return t_user(uid, key, **kw)

    unread = ticket_unread_for_user(uid) if uid else 0
    support_title = lab("btn.support_count", count=unread) if unread else lab("btn.support")
    rows = [
        [user_menu_button("shop", lab("btn.shop"), callback_data="u:plans", style="primary")],
        [
            user_menu_button("account", lab("btn.account"), callback_data="u:account", style="success"),
            user_menu_button("services", lab("btn.services"), callback_data="u:services", style="success"),
        ],
        [
            user_menu_button("wallet", lab("btn.wallet"), callback_data="u:wallet", style="success"),
            user_menu_button("gift", lab("btn.gift"), callback_data="u:gift", style="primary"),
        ],
        [
            user_menu_button("orders", lab("btn.orders"), callback_data="u:orders", style="primary"),
            user_menu_button("support", support_title, callback_data="u:support", style="danger"),
        ],
        [user_menu_button("referral", lab("btn.referral"), callback_data="u:referral", style="success")],
        [user_menu_button("test", _test_button_title(uid), callback_data="u:test", style="primary")],
        [user_button(lab("btn.settings"), callback_data="u:settings", style="primary")],
    ]

    # Only offered when the owner has switched the wheel on; a disabled feature
    # must not sit in the menu as a dead button.
    if setting_on("wheel_enabled"):
        rows.insert(
            5,
            [user_menu_button("wheel", lab("btn.wheel"), callback_data="u:wheel", style="primary")],
        )

    # Admin panel remains visually/structurally unchanged.
    if is_admin(uid):
        rows.append([
            InlineKeyboardButton(
                "🛡️ پنل مدیریت",
                callback_data="a:panel",
                style="primary",
            )
        ])

    return InlineKeyboardMarkup(rows)

def home_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        user_menu_button("home", "منوی اصلی", callback_data="u:home", style="danger")
    ]])

def account_kb(uid: int = 0) -> InlineKeyboardMarkup:
    """Account screen keyboard, labelled in the customer's own language."""
    from .i18n import t_user

    def label(key: str) -> str:
        return t_user(uid, key)

    return InlineKeyboardMarkup([
        [user_menu_button("shop", label("btn.shop_new"), callback_data="u:plans", style="primary")],
        [
            user_menu_button("services", label("btn.services"), callback_data="u:services", style="success"),
            user_menu_button("orders", label("btn.orders_history"), callback_data="u:orders", style="primary"),
        ],
        [
            user_button(label("btn.language"), callback_data="u:lang", style="primary"),
        ],
        [
            user_button(label("btn.invoice"), callback_data="u:invoice", style="primary"),
            user_button(label("btn.settings"), callback_data="u:settings", style="primary"),
        ],
        [
            user_button(
                label("btn.vip_club"),
                callback_data="u:vip",
                style="primary",
                icon_custom_emoji_id=CUSTOM_EMOJI_COUPON_ID,
            ),
            user_menu_button("wallet", label("btn.wallet"), callback_data="u:wallet", style="success"),
        ],
        [user_menu_button("referral", label("btn.referral"), callback_data="u:referral", style="success")],
        [
            user_menu_button("support", label("btn.support"), callback_data="u:support", style="danger"),
            user_menu_button("home", label("btn.home"), callback_data="u:home", style="danger"),
        ],
    ])

def _count_badge(label: str, count: int) -> str:
    """Append a live count to a menu button label when it is non-zero."""
    return f"{label} ({count})" if count else label


def page_nav_buttons(
    page: int,
    total_pages: int,
    make_cb,
) -> list:
    """Nav keyboard rows for a paged list: ⬅️ قبلی / بعدی ➡️ plus a jump row.

    ``make_cb(page_index)`` returns the callback data for a 0-based page.
    The "صفحه X از Y" line belongs in the message body (:func:`page_header`),
    not on a button — Telegram buttons must carry a callback.
    """
    if total_pages <= 0:
        total_pages = 1
    page = max(0, min(page, total_pages - 1))
    row = []
    if page > 0:
        row.append(InlineKeyboardButton("⬅️ قبلی", callback_data=make_cb(page - 1)))
    if page < total_pages - 1:
        row.append(InlineKeyboardButton("بعدی ➡️", callback_data=make_cb(page + 1)))
    out = [row] if row else []
    if 2 <= total_pages <= 9:
        out.append([
            InlineKeyboardButton(str(i + 1), callback_data=make_cb(i))
            for i in range(total_pages)
        ])
    return out


def page_header(page: int, total_pages: int, prefix: str = "") -> str:
    """A 'صفحه X از Y' line for the message body (RTL-safe within Persian)."""
    line = f"📄 صفحه {page + 1} از {total_pages}"
    return f"{prefix} \u2022 {line}\n" if prefix else f"{line}\n"


def page_total_pages(count: int, per_page: int) -> int:
    """Number of pages for a row count at a fixed page size."""
    if per_page <= 0:
        return 1
    return max(1, (count + per_page - 1) // per_page)


def sparkline(values: list[int]) -> str:
    """Unicode block sparkline for a list of non-negative integers.

    Pure text so it renders inside a Telegram message. Empty input -> "".
    All-zero input -> flat low blocks so the chart is still visible.
    """
    vals = [max(0, int(v)) for v in values if v is not None]
    if not vals:
        return ""
    blocks = "▁▂▃▄▅▆▇█"
    hi = max(vals)
    if hi <= 0:
        return blocks[0] * len(vals)
    out = []
    for v in vals:
        idx = int(round(v / hi * (len(blocks) - 1)))
        out.append(blocks[max(0, min(idx, len(blocks) - 1))])
    return "".join(out)


def admin_stats_text() -> str:
    """The dashboard body: live sales metrics + revenue sparklines."""
    s = dashboard_metrics()
    xs = xui_dashboard_metrics()
    spark7 = sparkline(daily_revenue(7))
    spark30 = sparkline(daily_revenue(30))
    return (
        "📊 <b>داشبورد حرفه‌ای فروش</b>\n\n"
        f"👥 کل کاربران: <b>{s['users']}</b>\n"
        f"🛒 کل سفارش‌ها: <b>{s['orders']}</b>\n"
        f"✅ خرید تکمیل‌شده: <b>{s['completed']}</b>\n"
        f"🎯 نرخ تبدیل سفارش به خرید: <b>{s['conversion']:.1f}%</b>\n"
        f"{divider()}\n"
        f"💰 فروش کل: <b>{money(s['revenue'])}</b>\n"
        f"📅 فروش ۷ روز: <b>{money(s['rev7'])}</b>\n"
        f"‭{spark7}‮\n"
        f"🗓 فروش ۳۰ روز: <b>{money(s['rev30'])}</b>\n"
        f"‭{spark30}‮\n"
        f"🏆 پرفروش‌ترین: <b>{esc(s['top'])}</b>\n"
        f"{divider()}\n"
        f"💎 سرویس فعال: <b>{s['active']}</b>\n"
        f"🔄 تمدید موفق: <b>{s['renewals']}</b>\n"
        f"👤 خریدار یکتا: <b>{s['buyers']}</b>\n"
        f"❤️ مشتری برگشتی: <b>{s['repeat']}</b>\n"
        f"💳 مانده کیف پول کاربران: <b>{money(s['wallet_total'])}</b>\n"
        f"{divider()}\n"
        f"🔌 سرویس‌های ثبت‌شده 3X-UI: <b>{xs['total']}</b>\n"
        f"🟢 فعال در آخرین Sync: <b>{xs['active']}</b>\n"
        f"⚠️ دارای خطای Sync: <b>{xs['errors']}</b>\n"
        f"📡 مصرف ثبت‌شده: <b>{human_bytes(xs['used_bytes'])}</b>"
    )


def admin_stats_kb(uid: Optional[int] = None, live: bool = False) -> InlineKeyboardMarkup:
    toggle_label = "⏹ توقف زنده" if live else "🟢 زنده"
    rows = [
        [
            InlineKeyboardButton("🔄 بروزرسانی", callback_data="a:stats"),
            InlineKeyboardButton(toggle_label, callback_data="a:statslive"),
        ],
        [
            InlineKeyboardButton("📈 گزارش‌ها", callback_data="a:reports"),
            InlineKeyboardButton("📤 خروجی CSV", callback_data="a:export:orders"),
        ],
        [
            InlineKeyboardButton("📊 تحلیل مشتریان", callback_data="a:analytics"),
            InlineKeyboardButton("👑 سگمنت مشتری‌ها", callback_data="a:segments"),
        ],
        [InlineKeyboardButton("🔙 پنل", callback_data="a:panel")],
    ]
    return InlineKeyboardMarkup(_visible_rows(uid, rows))


def admin_kb(uid: Optional[int] = None) -> InlineKeyboardMarkup:
    """
    Main admin page: frequent operations only.
    Nothing is removed; less-frequent tools are grouped under the extra-tools menu.
    Buttons the caller's role cannot use are dropped, so the menu never offers a
    button the gate would deny. ``uid=None`` renders the full menu (owner view).
    """
    n = notification_counts()
    inbox_total = (
        n["pending_receipts"] + n["wallet_topups"]
        + n["test_reviews"] + n["tickets"]
    )
    rows = [
        [
            InlineKeyboardButton(_count_badge("🧾 فیش‌ها", n["pending_receipts"]), callback_data="a:pending:0"),
            InlineKeyboardButton("🛒 سفارش‌ها", callback_data="a:orders"),
        ],
        [
            InlineKeyboardButton("⚡ موجودی", callback_data="a:stock"),
            InlineKeyboardButton("📦 پلن‌ها", callback_data="a:plans"),
        ],
        [
            InlineKeyboardButton("👥 کاربران", callback_data="a:users"),
            InlineKeyboardButton(_count_badge("💳 کیف پول‌ها", n["wallet_topups"]), callback_data="a:wallets"),
        ],
        [
            InlineKeyboardButton("🏦 پرداخت‌ها", callback_data="a:pay"),
        ],
        [
            InlineKeyboardButton("🔔 اعلان‌ها", callback_data="a:notifications"),
            InlineKeyboardButton(_count_badge("🎫 تیکت‌ها", n["tickets"]), callback_data="a:tickets:0"),
        ],
        [
            InlineKeyboardButton(_count_badge("📥 کارهای امروز", inbox_total), callback_data="a:inbox"),
            InlineKeyboardButton(_count_badge("🚨 ضدتقلب", n["flagged"]), callback_data="a:fraud"),
        ],
        [
            InlineKeyboardButton("🔍 جستجوی سراسری", callback_data="a:globalsearch"),
            InlineKeyboardButton("🔎 جستجوی کانفیگ", callback_data="a:configsearch"),
        ],
        [
            InlineKeyboardButton("🎨 ظاهر منوی کاربر", callback_data="a:usericons"),
            InlineKeyboardButton("⚙️ تنظیمات", callback_data="a:settings"),
        ],
        [
            InlineKeyboardButton("📊 داشبورد", callback_data="a:stats"),
            InlineKeyboardButton("🧰 ابزارهای بیشتر", callback_data="a:more"),
        ],
        [InlineKeyboardButton("🏠 منوی کاربر", callback_data="u:home")],
    ]
    return InlineKeyboardMarkup(_visible_rows(uid, rows))

def admin_more_kb(uid: Optional[int] = None) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton("🎟 تخفیف", callback_data="a:coupons"),
            InlineKeyboardButton("🎯 پیام هدفمند", callback_data="a:target"),
        ],
        [
            InlineKeyboardButton("🛡 ضدتقلب", callback_data="a:fraud"),
            InlineKeyboardButton("👑 مشتری‌ها", callback_data="a:segments"),
        ],
        [
            InlineKeyboardButton("📤 خروجی CSV", callback_data="a:exports"),
            InlineKeyboardButton("📢 همگانی", callback_data="a:broadcast"),
        ],
        [
            InlineKeyboardButton("📈 گزارش فروش", callback_data="a:reports"),
            InlineKeyboardButton("📜 تاریخچه تحویل", callback_data="a:deliverylog"),
        ],
        [
            InlineKeyboardButton("🔌 مرکز 3X-UI", callback_data="a:xui"),
            InlineKeyboardButton("💾 بکاپ", callback_data="a:backup"),
        ],
        [
            InlineKeyboardButton("🛡 مدیران", callback_data="a:admins"),
            InlineKeyboardButton("🎡 گردونه شانس", callback_data="a:wheel"),
        ],
        [
            InlineKeyboardButton("🧺 انتخاب گروهی", callback_data="a:batch"),
            InlineKeyboardButton("↩️ بازگردانی", callback_data="a:undo"),
        ],
        [
            InlineKeyboardButton("📣 کمپین‌های فروش", callback_data="a:campaigns"),
            InlineKeyboardButton("📊 تحلیل مشتریان", callback_data="a:analytics"),
        ],
        [
            InlineKeyboardButton("🩺 وضعیت سیستم", callback_data="a:sysstatus"),
            InlineKeyboardButton("🔙 پنل اصلی", callback_data="a:panel"),
        ],
    ]
    return InlineKeyboardMarkup(_visible_rows(uid, rows))

def _plan_price_suffix(p) -> str:
    cap = plan_capacity_state(p)
    if cap["limit"] > 0:
        return " • تکمیل ⛔" if cap["sold_out"] else f" • {cap['left']} ظرفیت"
    return ""

def plan_plan_button_label(p, *, with_product: bool = False) -> str:
    title = str(p["display_title"] if with_product else (p["title"] or p["display_title"] or ""))
    return f"⚡ {title} • {money(p['price'])}{_plan_price_suffix(p)}"

def plans_kb() -> InlineKeyboardMarkup:
    rows = []
    for p in active_plans():
        rows.append([
            user_button(
                plan_plan_button_label(p, with_product=True),
                callback_data=f"u:plan:{p['id']}",
                style="primary",
                icon_custom_emoji_id=CUSTOM_EMOJI_SHOP_ID,
            )
        ])
    rows.append([
        user_button("↩️ بازگشت", callback_data="u:home", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_BACK_ID)
    ])
    return InlineKeyboardMarkup(rows)

def catalog_root_kb() -> InlineKeyboardMarkup:
    """Catalog root: category groups + any legacy product-less plans."""
    rows = []
    for g in catalog_categories():
        rows.append([
            user_button(
                f"🗂 {g['title']} • {len(g['products'])} محصول",
                callback_data=f"u:cat:{g['id']}",
                style="primary",
                icon_custom_emoji_id=CUSTOM_EMOJI_SHOP_ID,
            )
        ])
    for p in orphan_active_plans():
        rows.append([
            user_button(
                plan_plan_button_label(p, with_product=True),
                callback_data=f"u:plan:{p['id']}",
                style="primary",
                icon_custom_emoji_id=CUSTOM_EMOJI_SHOP_ID,
            )
        ])
    rows.append([
        user_button("↩️ بازگشت", callback_data="u:home", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_BACK_ID)
    ])
    return InlineKeyboardMarkup(rows)

def category_products_kb(category_id: int) -> InlineKeyboardMarkup:
    if category_id == 0:
        products = products_with_plans(active_only=True, category_id=0)
    else:
        products = products_with_plans(active_only=True, category_id=category_id)
    rows = []
    for pr in products:
        kind = str(pr["kind"] or "vpn")
        kind_icon = "🔐" if kind == "vpn" else ("🔑" if kind == "license" else ("👤" if kind == "account" else "🧩"))
        rows.append([
            user_button(
                f"{kind_icon} {pr['title']}",
                callback_data=f"u:product:{pr['id']}",
                style="primary",
                icon_custom_emoji_id=CUSTOM_EMOJI_SHOP_ID,
            )
        ])
    rows.append([
        user_button("↩️ دسته‌بندی‌ها", callback_data="u:plans", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_BACK_ID)
    ])
    return InlineKeyboardMarkup(rows)

def product_plans_kb(product_id: int) -> InlineKeyboardMarkup:
    rows = []
    for p in plans_for_product(product_id, active_only=True):
        name = str(p["title"] or "").strip() or str(p["product_title"] or "")
        suffix = _plan_price_suffix(p)
        if plan_has_no_expiry(p):
            suffix += " • ♾"
        rows.append([
            user_button(
                f"⚡ {name} • {money(p['price'])}{suffix}",
                callback_data=f"u:plan:{p['id']}",
                style="primary",
                icon_custom_emoji_id=CUSTOM_EMOJI_SHOP_ID,
            )
        ])
    pr = get_product(product_id)
    back_cat = str(pr["category_id"]) if pr and pr["category_id"] else "0"
    rows.append([
        user_button("↩️ بازگشت", callback_data=f"u:cat:{back_cat}", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_BACK_ID)
    ])
    return InlineKeyboardMarkup(rows)

def card_code(number: str, *, masked: bool = False) -> str:
    """A card number that reads left-to-right inside a Persian message.

    The four-digit groups are separated by spaces, which the bidi algorithm
    reorders ("2233 5544 9911 6037") when the content sits inside an RTL
    paragraph. The existing ``rtl_safe`` pass deliberately leaves ``<code>``
    contents alone so users copy clean values, so the isolate is placed
    *outside* the code tag: Telegram lays the groups in order and tapping the
    code still copies only the digits and spaces (no invisible U+2066).
    """
    return f"{LRI}<code>{esc(format_card(number, masked=masked))}</code>{PDI}"


def order_card_block(o) -> str:
    """The destination card the buyer must pay to, as frozen on the order.

    Falls back to the currently active card for orders created before the card
    table existed, so old open orders keep showing something payable.
    """
    number = str(o["card_number_snapshot"] or "") if o is not None else ""
    holder = str(o["card_holder_snapshot"] or "") if o is not None else ""
    bank = ""
    if number:
        card = get_card(o["card_id"]) if o["card_id"] else None
        bank = str(card["bank"] or "") if card else ""
    else:
        card = active_card()
        if card:
            number, holder, bank = card["card_number"], card["holder"], str(card["bank"] or "")
        else:
            number, holder = setting("card_number"), setting("card_holder")
    if not number:
        return (
            "⚠️ <b>در حال حاضر کارت فعالی برای واریز تعریف نشده است.</b>\n"
            "لطفاً با پشتیبانی تماس بگیرید."
        )
    block = (
        "💳 <b>شماره کارت جهت واریز</b>\n"
        f"{card_code(number)}\n"
        f"👤 به نام: <b>{esc(holder or '—')}</b>"
    )
    if bank:
        block += f"\n🏦 {esc(bank)}"
    return block


def active_card_block() -> str:
    """Same block for screens that are not tied to an order (wallet top-up)."""
    return order_card_block(None)


def payer_card_line(o) -> str:
    """The card the buyer said they would pay from, masked to first six + last four."""
    number = str(o["payer_card"] or "") if o is not None else ""
    if not number:
        return ""
    bank = str(o["payer_card_bank"] or "") if o is not None else ""
    line = f"🧾 کارت پرداخت‌کننده: {card_code(number, masked=True)}"
    if bank:
        line += f" • {esc(bank)}"
    return line


def crypto_order_block(o) -> str:
    """USDT payment instructions for an order that has a bound crypto invoice."""
    chain = str(o["crypto_chain"] or "")
    asset = str(o["crypto_asset"] or "USDT")
    status = str(o["crypto_status"] or "pending")
    network = str(o["crypto_network"] or "mainnet")
    lines = ["───────────────────"]
    if network != "mainnet":
        # A testnet invoice must never be mistaken for a real payment.
        lines.append("🧪 <b>شبکه آزمایشی (TESTNET) — این پرداخت پول واقعی نیست.</b>")
    lines += [
        f"🌐 شبکه: <b>{esc(crypto_pay.chain_label(chain))}</b>",
        f"💰 مبلغ دقیق: <b>{esc(o['crypto_amount'])} {esc(asset)}</b>",
        "📬 آدرس واریز:",
        f"<code>{esc(o['crypto_address'])}</code>",
    ]
    if o["crypto_expires_at"]:
        lines.append(f"⏳ مهلت پرداخت تا: <b>{esc(o['crypto_expires_at'])}</b>")
    lines.append(f"📌 وضعیت: <b>{esc(crypto_pay.status_label(status))}</b>")
    lines.append("")
    if status in crypto_pay.TERMINAL_PAID:
        lines.append("✅ پرداخت شما روی شبکه تأیید شد.")
    elif status in crypto_pay.TERMINAL_DEAD:
        lines.append("⛔ این فاکتور منقضی شده است؛ می‌توانید روش پرداخت دیگری انتخاب کنید.")
    else:
        lines.append(
            "⚠️ فقط همان شبکه و همان توکن را واریز کنید و مبلغ را دقیقاً رعایت کنید.\n"
            "پس از تأیید شبکه، سفارش خودکار تأیید و سرویس تحویل می‌شود."
        )
    return "\n".join(lines)


def payment_kb(oid: int) -> InlineKeyboardMarkup:
    o = get_order(oid)
    rows = []
    # Always offered on an open order, not only when the balance already covers
    # it: hiding the button behind the balance check made the wallet look like
    # a feature that did not exist. Pressing it with a short balance explains
    # the exact shortfall instead.
    if o and o["status"] in (AWAIT_RECEIPT, REJECTED):
        rows.append([
            user_button(
                "⚡ پرداخت از کیف پول",
                callback_data=f"u:walletpay:{oid}",
                style="success",
                icon_custom_emoji_id=CUSTOM_EMOJI_RECEIPT_ID,
            )
        ])

    crypto_status = str(o["crypto_status"] or "") if o else ""
    crypto_open = bool(o and o["crypto_invoice_id"]) and crypto_status not in crypto_pay.TERMINAL_PAID
    if o and o["status"] in (AWAIT_RECEIPT, REJECTED):
        if crypto_open:
            rows.append([user_button(
                "🔄 بررسی پرداخت کریپتو", callback_data=f"u:cryptocheck:{oid}", style="primary",
                icon_custom_emoji_id=CUSTOM_EMOJI_SERVICE_ID
            )])
        elif crypto_pay.enabled_flag() and crypto_pay.enabled_chains():
            rows.append([user_button(
                "💠 پرداخت با ارز دیجیتال", callback_data=f"u:paymethod:{oid}", style="primary",
                icon_custom_emoji_id=CUSTOM_EMOJI_SERVICE_ID
            )])

    rows += [
        [user_button(
            "💸 ارسال فیش واریز", callback_data=f"u:receipt:{oid}", style="success",
            icon_custom_emoji_id=CUSTOM_EMOJI_RECEIPT_ID
        )],
        [user_button(
            "🎟️ کد تخفیف", callback_data=f"u:coupon:{oid}", style="primary",
            icon_custom_emoji_id=CUSTOM_EMOJI_COUPON_ID
        )],
        [user_button(
            "📦 سفارش‌های من", callback_data="u:orders", style="primary",
            icon_custom_emoji_id=CUSTOM_EMOJI_ORDERS_ID
        )],
        [user_button("🏠 منوی اصلی", callback_data="u:home", style="danger")],
    ]
    return InlineKeyboardMarkup(rows)

def payment_text(o) -> str:
    exp_label = "بدون انقضا ♾" if order_has_no_expiry(o) else fmt_days(o['duration_days'] or 30)
    vol_line = "" if order_is_manual(o) else f"📊 حجم سرویس: {fmt_gb(o['xui_traffic_gb_snapshot'])}\n"
    head = (
        f"✅ <b>سفارش #{o['id']} با موفقیت ثبت شد</b>\n\n"
        f"📦 سرویس انتخابی: {esc(o['plan_title'])}\n"
        f"📅 مدت اعتبار: {exp_label}\n"
        f"{vol_line}"
        f"🧾 تاریخ ثبت سفارش: <b>{jalali_date(o['created_at'])}</b>\n"
        "⏳ اعتبار سرویس از زمان فعال‌سازی/تحویل شروع می‌شود.\n"
        f"💵 قیمت پایه: {money(o['base_amount'])}\n"
        f"🎟 تخفیف شما: {money(o['discount_amount'])}\n"
        f"💰 مبلغ قابل پرداخت: <b>{money(o['final_amount'])}</b>\n"
        f"💳 موجودی کیف پول: <b>{money(wallet_balance(int(o['user_id'])))}</b>\n"
    )

    if str(o["payment_method"] or "") == "crypto" and o["crypto_invoice_id"]:
        return head + crypto_order_block(o)

    body = ["───────────────────", order_card_block(o)]
    payer = payer_card_line(o)
    if payer:
        body.append(payer)
    body.append("───────────────────")
    body.append(
        "لطفاً پس از واریز، تصویر فیش پرداختتون رو همینجا ارسال کنید تا فرایند فعال‌سازی انجام بشه 🙏"
    )
    return head + "\n".join(body)

def user_order_text(o) -> str:
    exp_label = "بدون انقضا ♾" if order_has_no_expiry(o) else fmt_days(o['duration_days'] or 30)
    vol_line = "" if order_is_manual(o) else f"📊 حجم سرویس: {fmt_gb(o['xui_traffic_gb_snapshot'])}\n"
    alias = service_alias(int(o["id"]))
    alias_line = f"🏷 نام سرویس: <b>{esc(alias)}</b>\n" if alias else ""
    s = (
        f"📦 <b>سفارش #{o['id']}</b>\n\n"
        f"{alias_line}"
        f"⚡ {esc(o['plan_title'])}\n"
        f"📅 مدت اعتبار: {exp_label}\n"
        f"{vol_line}"
        f"💵 قیمت پایه: {money(o['base_amount'])}\n"
        f"🎟 تخفیف: {money(o['discount_amount'])}\n"
        f"💰 مبلغ نهایی: <b>{money(o['final_amount'])}</b>\n"
        f"📌 وضعیت: {STATUS.get(o['status'], esc(o['status']))}"
    )
    if str(o["payment_method"] or "card") == "crypto" and o["crypto_invoice_id"]:
        s += f"\n🌐 روش پرداخت: <b>{esc(crypto_pay.chain_label(str(o['crypto_chain'] or '')))}</b>"
        s += f"\n💰 مبلغ کریپتو: <b>{esc(o['crypto_amount'])} {esc(o['crypto_asset'] or 'USDT')}</b>"
        s += f"\n📌 وضعیت پرداخت: {esc(crypto_pay.status_label(str(o['crypto_status'] or '')))}"
    payer = payer_card_line(o)
    if payer:
        s += f"\n{payer}"
    if o["purchased_at"]:
        s += f"\n🛒 تاریخ خرید: <b>{jalali_date(o['purchased_at'])}</b>"
    if o["expires_at"]:
        s += f"\n📅 پایان اعتبار: <b>{jalali_date(o['expires_at'])}</b>"
        if o["status"] == COMPLETED:
            rem = service_remaining_days(o)
            s += f"\n⏳ وضعیت اعتبار: <b>{service_state(o)}</b>"
            if rem:
                s += f"\n⏱ باقی‌مانده: <b>{rem} روز</b>"
    elif order_has_no_expiry(o):
        s += "\n♾ اعتبار: بدون انقضا"
    if o["renew_parent_order_id"]:
        s += f"\n🔄 تمدید سرویس: <code>#{o['renew_parent_order_id']}</code>"
    try:
        if o["status"] == COMPLETED and int(o["auto_renew"] or 0):
            s += "\n🔁 تمدید خودکار: <b>روشن ✅</b>"
    except (KeyError, IndexError, TypeError):
        pass

    xsvc = xui_service_for_order(int(o["id"]))
    if xsvc and str(xsvc["remote_status"]) != "deleted":
        state = {"active": "فعال ✅", "disabled": "غیرفعال ⛔"}.get(
            str(xsvc["remote_status"]), "نامشخص"
        )
        s += f"\n\n📡 وضعیت سرویس: <b>{esc(state)}</b>"

    gift = gift_for_order(int(o["id"])) if int(o["is_gift"] or 0) else None
    if gift:
        state = "دریافت‌شده ✅" if gift["status"] == "redeemed" else "آماده هدیه 🎁"
        s += (
            f"\n\n🎁 <b>سرویس هدیه</b> • {state}"
            f"\nکد هدیه: <code>{esc(gift['code'])}</code>"
        )

    if o["status"] == COMPLETED and (o["delivered_config"] or o["delivered_file_id"]) and not int(o["is_gift"] or 0):
        cfg = str(o["delivered_config"] or "")
        # Show regular configs/links directly in the order details.
        if cfg and len(cfg) <= 1800:
            s += (
                "\n\n🔐 <b>کانفیگ / لینک تحویل‌شده:</b>\n"
                f"<code>{esc(cfg)}</code>"
            )
        else:
            s += "\n\n🔐 <b>کانفیگ تحویل‌شده ثبت شده است.</b>"

    if o["rejection_reason"]:
        s += f"\n\n❗ دلیل رد: {esc(o['rejection_reason'])}"
    return s

def account_text(tg_user) -> str:
    """Account screen body, labelled in the customer's own language."""
    from .i18n import t_user

    uid = tg_user.id
    lab = lambda key, **kw: t_user(uid, key, **kw)  # noqa: E731
    user = get_user(uid)
    stats = account_stats(uid)
    level = vip_tier(uid)[0]
    last = stats["last_order"]
    ref_stats = referral_wallet_stats(uid)

    username = username_text(tg_user.username)
    joined = user["created_at"] if user else "—"

    if last:
        last_part = (
            f"#{last['id']} • {esc(last['plan_title'])}\n"
            f"{STATUS.get(last['status'], esc(last['status']))} • {money(last['final_amount'])}"
        )
    else:
        last_part = lab("account.no_order")

    return (
        f"╭━━━ {lab('account.title')} ━━━╮\n\n"
        f"{lab('account.name')}: <b>{esc(tg_user.full_name)}</b>\n"
        f"{lab('account.username')}: {esc(username)}\n"
        f"{lab('account.uid')}: <code>{uid}</code>\n"
        f"{lab('account.tier')}: {level}\n"
        f"{lab('account.wallet')}: <b>{money(wallet_balance(uid))}</b>\n"
        f"{lab('account.joined')}: {esc(joined)}\n"
        "───────────────────\n"
        f"{lab('account.total_orders')}: <b>{lab('account.count', n=stats['total_orders'])}</b>\n"
        f"{lab('account.successful')}: <b>{lab('account.count', n=stats['successful'])}</b>\n"
        f"{lab('account.active_services')}: <b>{lab('account.count', n=stats['delivered'])}</b>\n"
        f"{lab('account.pending')}: <b>{lab('account.count', n=stats['pending'])}</b>\n"
        f"{lab('account.spent')}: <b>{money(stats['spent'])}</b>\n"
        f"{lab('account.invited')}: <b>{lab('account.people', n=ref_stats['invited'])}</b>\n"
        f"{lab('account.invite_income')}: <b>{money(ref_stats['earned'])}</b>\n"
        "───────────────────\n"
        f"{lab('account.last_order')}\n"
        f"{last_part}"
    )

TX_LABELS = {
    "topup": "شارژ کیف پول",
    "purchase": "خرید سرویس",
    "fast_renew": "تمدید فوری",
    "admin_adjust": "تنظیم توسط پشتیبانی",
    "wheel_cost": "هزینه گردونه",
    "wheel_prize": "جایزه گردونه",
    "referral_commission": "کمیسیون دعوت",
    "referral_welcome_bonus": "هدیه اولین خرید",
    "bonus_code": "کد هدیه",
}

def tx_label(tx_type: str, uid: int = 0) -> str:
    """Persian label for a wallet transaction type.

    The wallet screen is user-facing, so raw machine identifiers
    (``referral_commission``) never reach it.
    """
    key = str(tx_type or "").strip().lower()
    if uid:
        from .i18n import CATALOG, t_user

        name = f"tx.{key}"
        if any(name in CATALOG[code] for code in CATALOG):
            return t_user(uid, name)
    return TX_LABELS.get(key) or key.replace("_", " ")

def referral_text(uid: int, bot_username: str) -> str:
    """The one referral screen. ``/ref`` and the ``u:referral`` button both use it."""
    cfg = referral_settings()
    wallet = referral_wallet_stats(uid)
    milestone = referral_stats(uid)
    frozen = referral_locked_rates(uid)

    if cfg["enabled"]:
        body = (
            "هر کسی با لینک اختصاصی تو وارد بشه و خرید موفق انجام بده، "
            f"<b>{cfg['percent']}٪ مبلغ خریدش</b> به کیف پول تو واریز می‌شه.\n"
            f"🎉 خودش هم روی اولین خرید موفق تا <b>{money(cfg['buyer_bonus_cap'])}</b> هدیه می‌گیره."
        )
        if cfg["buyer_bonus_percent"] < 100:
            body += f"\n(هدیه برابر {cfg['buyer_bonus_percent']}٪ مبلغ خرید، حداکثر تا سقف بالا)"
        body += (
            "\n📌 درصدی که موقع ورود دوستت فعال بوده، برای همان دوست قفل می‌شود؛ "
            "تغییر درصد فقط روی ورودی‌های جدید اثر دارد."
        )
        if frozen:
            locked = " • ".join(f"{row['rate']}٪ ({row['count']} نفر)" for row in frozen)
            body += f"\n🔒 درصدهای قفل‌شده‌ی دعوت‌های تو: {locked}"
        if wallet["max_invites"] > 0:
            body += (
                f"\n🎫 پورسانت برای <b>{wallet['earning']}</b> از "
                f"<b>{wallet['max_invites']}</b> دعوت اول پرداخت می‌شود."
            )
    else:
        body = "⛔ برنامه دعوت فعلاً غیرفعال است؛ کمیسیون و هدیه‌ای پرداخت نمی‌شود."

    milestone_part = ""
    if milestone["enabled"]:
        milestone_part = "\n\n🏆 <b>جایزه مرحله‌ای</b>\n" + referral_milestone_hint(milestone)
        if milestone["claimable"]:
            milestone_part += "\n🎉 این مرحله آماده دریافت است."
        elif milestone["rewards"]:
            milestone_part = (
                "\n\n🏆 <b>جایزه مرحله‌ای</b>\n"
                f"تا الان <b>{milestone['rewards']}</b> جایزه گرفته‌ای.\n"
                + referral_milestone_hint(milestone)
            )

    return (
        "🎁 <b>دعوت دوستان، شارژ کیف پول</b>\n\n"
        f"{body}\n\n"
        f"👥 دعوت‌شده‌ها: <b>{wallet['invited']}</b>\n"
        f"🛒 دوستان خریدار: <b>{wallet['buyers']}</b>\n"
        f"✅ خریدهای پورسانت‌دار: <b>{wallet['orders']}</b>\n"
        f"💰 درآمد دعوت: <b>{money(wallet['earned'])}</b>\n"
        f"💳 موجودی کیف پول: <b>{money(wallet_balance(uid))}</b>"
        f"{milestone_part}\n\n"
        "🔗 <b>لینک اختصاصی شما:</b>\n"
        f"<code>{esc(f'https://t.me/{bot_username}?start=ref_{uid}')}</code>"
    )

def share_url(link: str, text: str) -> str:
    """Telegram share sheet URL (``t.me/share/url``) for a link + message."""
    return (
        "https://t.me/share/url?url="
        + quote(str(link or ""), safe="")
        + "&text="
        + quote(str(text or ""), safe="")
    )


def referral_kb(uid: int, bot_username: str, *, claimable: bool = False) -> InlineKeyboardMarkup:
    """Keyboard that matches referral_text(): share, claim, rewards, wallet."""
    link = f"https://t.me/{bot_username}?start=ref_{uid}"
    share = share_url(
        link,
        f"با لینک من بیا {brand()}؛ اولین خریدت هدیه کیف پول داره، منم پورسانت می‌گیرم 👇",
    )
    rows = [[InlineKeyboardButton("📨 فرستادن لینک برای رفیق", url=share, style="primary")]]
    if claimable:
        rows.append([
            user_menu_button(
                "referral", "🎁 دریافت جایزه مرحله",
                callback_data="u:refclaim", style="success"
            )
        ])
    rows.append([
        user_menu_button("referral", "🏆 جایزه‌های من", callback_data="u:refrewards", style="primary"),
        user_menu_button("wallet", "کیف پول", callback_data="u:wallet", style="success"),
    ])
    rows.append([user_menu_button("home", "منوی اصلی", callback_data="u:home", style="danger")])
    return InlineKeyboardMarkup(rows)

def invoice_text(o) -> str:
    invoice_id = f"ZK-{str(o['purchased_at'] or o['created_at'])[:10].replace('-', '')}-{o['id']}"
    return (
        f"🧾 <b>فاکتور دیجیتال {esc(brand())}</b>\n\n"
        f"شماره فاکتور: <code>{invoice_id}</code>\n"
        f"شماره سفارش: <code>#{o['id']}</code>\n"
        f"📦 سرویس: <b>{esc(o['plan_title'])}</b>\n"
        f"💵 مبلغ پایه: {money(o['base_amount'])}\n"
        f"🎟 تخفیف: {money(o['discount_amount'])}\n"
        f"💰 مبلغ پرداختی: <b>{money(o['final_amount'])}</b>\n"
        f"🛒 تاریخ خرید: <b>{jalali_date(o['purchased_at'])}</b>\n"
        f"📅 پایان اعتبار: {('<b>' + jalali_date(o['expires_at']) + '</b>') if o['expires_at'] else 'بدون انقضا ♾'}\n"
        f"📌 وضعیت: <b>{STATUS.get(o['status'], esc(o['status']))}</b>"
    )

def remaining_duration_text(seconds: float) -> str:
    if seconds <= 0:
        return "منقضی شده ⛔"
    total = int(seconds)
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days >= 1:
        if days < 3 and hours:
            return f"{days} روز و {hours} ساعت"
        return f"{days} روز"
    if hours >= 1:
        return f"{hours} ساعت" + (f" و {minutes} دقیقه" if minutes else "")
    return f"{max(1, minutes)} دقیقه"


def _service_expiry_datetime(o, xsvc=None):
    exp = parse_db_dt(o["expires_at"]) if o is not None and o["expires_at"] else None
    if exp is None and xsvc is not None and int(xsvc["expiry_ms"] or 0) > 0:
        exp = datetime.fromtimestamp(
            int(xsvc["expiry_ms"]) / 1000, tz=timezone.utc
        ).astimezone(IRAN_TZ)
    return exp


def usage_bar(used, total, width: int = 10) -> str:
    """Text traffic bar (``▓▓░░░░░░░░ 23٪``); "" when the quota is unlimited."""
    try:
        used_i, total_i = int(used or 0), int(total or 0)
    except (TypeError, ValueError):
        return ""
    if total_i <= 0:
        return ""
    size = max(4, min(20, int(width)))
    pct = max(0, min(100, used_i * 100 // total_i))
    filled = max(0, min(size, round(pct * size / 100)))
    return f"{'▓' * filled}{'░' * (size - filled)} {pct}٪"


def service_usage_block(o, xsvc=None) -> str:
    """Remaining quota + remaining time for an order/service (multi-line)."""
    lines: list[str] = []
    if xsvc is not None:
        total = int(xsvc["total_bytes"] or 0)
        used = int(xsvc["last_used_bytes"] or 0)
        if total > 0:
            remaining = max(0, total - used)
            lines.append(f"📊 مصرف: <b>{human_bytes(used)}</b> از <b>{human_bytes(total)}</b>")
            bar = usage_bar(used, total)
            if bar:
                lines.append(f"<code>{bar}</code>")
            lines.append(f"📥 باقی‌مانده حجم: <b>{human_bytes(remaining)}</b>")
        else:
            lines.append(f"📊 مصرف: <b>{human_bytes(used)}</b> • حجم: <b>نامحدود</b>")
    exp = _service_expiry_datetime(o, xsvc)
    if exp is None:
        if o is not None and order_has_no_expiry(o):
            lines.append("📅 اعتبار: <b>بدون انقضا ♾</b>")
        else:
            lines.append("📅 اعتبار: <b>بدون انقضای ثبت‌شده</b>")
    else:
        left = remaining_duration_text((exp - iran_now()).total_seconds())
        lines.append(
            f"📅 پایان اعتبار: <b>{jalali_date(exp)}</b> • باقی‌مانده: <b>{left}</b>"
        )
    return "\n".join(lines)


def service_compact_usage(o, xsvc=None) -> str:
    """One-line remaining quota/time for user-profile service lists."""
    parts: list[str] = []
    if xsvc is not None:
        total = int(xsvc["total_bytes"] or 0)
        used = int(xsvc["last_used_bytes"] or 0)
        if total > 0:
            parts.append(f"📥 {human_bytes(max(0, total - used))} از {human_bytes(total)} مانده")
        else:
            parts.append(f"📥 {human_bytes(used)} مصرف • نامحدود")
    exp = _service_expiry_datetime(o, xsvc)
    if exp is None:
        if o is not None and order_has_no_expiry(o):
            parts.append("♾ بدون انقضا")
        else:
            parts.append("⏳ بدون انقضای ثبت‌شده")
    else:
        parts.append("⏳ " + remaining_duration_text((exp - iran_now()).total_seconds()))
    return " • ".join(parts)


def admin_order_text(o) -> str:
    xsvc = xui_service_for_order(int(o["id"]))
    xui_part = ""
    if xsvc:
        xui_part = (
            f"\n🔌 3X-UI: <code>{esc(xsvc['client_email'])}</code>"
            f" • <b>{esc(xsvc['remote_status'])}</b>"
        )
        if xsvc["last_sync_at"]:
            xui_part += f"\n🔄 آخرین Sync: <b>{esc(xsvc['last_sync_at'])}</b>"
        if xsvc["last_error"]:
            xui_part += f"\n⚠️ <code>{esc(str(xsvc['last_error'])[:180])}</code>"
    alias = service_alias(int(o["id"]))
    if alias:
        xui_part += f"\n🏷 نام سرویس کاربر: <b>{esc(alias)}</b>"
    # Payment detail an admin needs to reconcile a transfer: which card the buyer
    # said they would pay from, and which destination card / chain we showed.
    method = str(o["payment_method"] or "card")
    pay_lines: list[str] = []
    if method == "crypto" and o["crypto_invoice_id"]:
        chain_line = f"🌐 کریپتو: <b>{esc(crypto_pay.chain_label(str(o['crypto_chain'] or '')))}</b>"
        if str(o["crypto_network"] or "mainnet") != "mainnet":
            chain_line += " 🧪 TESTNET"
        pay_lines.append(chain_line)
        pay_lines.append(
            f"💰 {esc(o['crypto_amount'])} {esc(o['crypto_asset'] or 'USDT')}"
            f" • {esc(crypto_pay.status_label(str(o['crypto_status'] or '')))}"
        )
        pay_lines.append(f"📬 <code>{esc(o['crypto_address'])}</code>")
    else:
        snapshot = str(o["card_number_snapshot"] or "")
        if snapshot:
            pay_lines.append(f"💳 کارت مقصد: {card_code(snapshot)}")
    if o["payer_card"]:
        payer = f"🧾 کارت پرداخت‌کننده: {card_code(str(o['payer_card']))}"
        if o["payer_card_bank"]:
            payer += f" • {esc(o['payer_card_bank'])}"
        pay_lines.append(payer)
    pay_part = ("\n" + "\n".join(pay_lines)) if pay_lines else ""

    usage_part = ""
    if xsvc is not None or (o["status"] == COMPLETED and o["expires_at"]):
        usage_part = "\n" + service_usage_block(o, xsvc)
    return (
        f"🧾 <b>سفارش #{o['id']}</b>\n\n"
        f"👤 {esc(o['full_name'])}\n"
        f"🆔 <code>{o['user_id']}</code>\n"
        f"🔗 {esc(username_text(o['username']))}\n"
        f"{divider()}\n"
        f"📦 {esc(o['plan_title'])}\n"
        f"💵 پایه: {money(o['base_amount'])}\n"
        f"🎟 تخفیف: {money(o['discount_amount'])}\n"
        f"💰 نهایی: <b>{money(o['final_amount'])}</b>\n"
        f"🗓 خرید: <b>{jalali_date(o['purchased_at'])}</b>\n"
        f"✅ تکمیل: <b>{jalali_date(o['completed_at']) if o['completed_at'] else '—'}</b>\n"
        f"🎁 نوع: <b>{'هدیه' if int(o['is_gift'] or 0) else 'خرید عادی'}</b>"
        f"{pay_part}\n"
        f"📌 {STATUS.get(o['status'], esc(o['status']))}"
        f"{usage_part}"
        f"{xui_part}"
    )

# ======================== Support ticket UI ========================
# Bot API has no threaded chat widget, so the conversation view is a transcript
# digest plus a keyboard that keeps both sides inside the ticket. That is what
# turns one-shot forwarding into a continuous conversation.

def _ticket_time(value) -> str:
    raw = str(value or "")
    return raw[11:16] if len(raw) >= 16 else ""

def ticket_category_text(t, uid: int = 0) -> str:
    key = str(t["category"] or "other") if t is not None else "other"
    if uid:
        from .i18n import CATALOG, t_user

        name = f"ticket_cat.{key}"
        if any(name in CATALOG[code] for code in CATALOG):
            return t_user(uid, name)
    return TICKET_CATEGORIES.get(key, TICKET_CATEGORIES["other"])

def ticket_priority_text(t, uid: int = 0) -> str:
    key = str(t["priority"] or "normal")
    icon = TICKET_PRIORITY_ICONS.get(key, "")
    label = TICKET_PRIORITY_LABELS.get(key, key)
    if uid:
        from .i18n import CATALOG, t_user

        name = f"ticket_prio.{key}"
        if any(name in CATALOG[code] for code in CATALOG):
            label = t_user(uid, name)
    return f"{icon} {label}".strip()

def status_label(status: str, uid: int = 0) -> str:
    """Order status text in the customer's language (falls back to STATUS)."""
    key = str(status or "")
    if uid:
        from .i18n import CATALOG, t_user

        name = f"status.{key}"
        if any(name in CATALOG[code] for code in CATALOG):
            return t_user(uid, name)
    return STATUS.get(key, key)


def ticket_status_text(t, uid: int = 0) -> str:
    key = str(t["status"] or "open")
    if uid:
        from .i18n import CATALOG, t_user

        name = f"ticket_status.{key}"
        if any(name in CATALOG[code] for code in CATALOG):
            return t_user(uid, name)
    return TICKET_STATUS_LABELS.get(key, "باز")

def ticket_age_badge(t, *, now_dt=None) -> str:
    """``⏳ 2h`` for an open ticket nobody has claimed yet ("" otherwise)."""
    if str(t["status"] or "") != "open":
        return ""
    try:
        if int(t["assigned_to"] or 0):
            return ""
    except (KeyError, IndexError, TypeError):
        pass
    try:
        from datetime import timedelta

        from .utils import iran_now, parse_db_dt

        created = parse_db_dt(str(t["created_at"] or ""))
        if created is None:
            return ""
        minutes = int(((now_dt or iran_now()) - created).total_seconds() // 60)
    except Exception:
        return ""
    if minutes < 60:
        return ""
    if minutes < 24 * 60:
        return f"⏳ {minutes // 60}h"
    return f"⏳ {minutes // (24 * 60)}d"


def ticket_list_label(t) -> str:
    dot = "🔴 " if int(t["unread_admin"] or 0) else ""
    icon = TICKET_PRIORITY_ICONS.get(str(t["priority"] or "normal"), "🟡")
    name = str(t["full_name"] or "کاربر")[:18]
    cat = ticket_category_text(t)
    age = ticket_age_badge(t)
    tail = f" • {age}" if age else ""
    return f"{dot}{icon} #{t['id']} • {cat} • {name}{tail}"

def ticket_message_line(
    m, *, for_admin: bool = False, user_name: str = "کاربر", uid: int = 0
) -> str:
    from .i18n import t_user

    def lab(key: str, default: str) -> str:
        return t_user(uid, key) if uid else default

    direction = str(m["direction"] or "in")
    if direction == "note":
        who = "🔒 <b>یادداشت داخلی</b>"
    elif direction == "out":
        who = lab("ticket.who_support", "🎧 <b>پشتیبانی</b>")
    else:
        who = (
            f"👤 <b>{esc(user_name)}</b>"
            if for_admin
            else lab("ticket.who_you", "👤 <b>شما</b>")
        )
    stamp = _ticket_time(m["created_at"])
    head = f"{who} • {stamp}" if stamp else who
    parts = [esc(str(m["body"] or "").strip())] if str(m["body"] or "").strip() else []
    if str(m["kind"] or "") == "photo":
        parts.append(lab("ticket.photo", "🖼 <i>عکس</i>"))
    body = "\n".join(p for p in parts if p) or lab("ticket.attachment", "📎 <i>پیوست</i>")
    return f"{head}\n{body}"

def ticket_transcript_text(t, msgs, *, for_admin: bool = False, uid: int = 0) -> str:
    from .i18n import t_user

    # Customer-facing copy follows the customer's language; the admin view keeps
    # its Persian operator layout.
    lang_uid = 0 if for_admin else uid
    name = str(t["full_name"] or "کاربر")
    if lang_uid:
        head_lines = [
            t_user(lang_uid, "ticket.header", id=t["id"], status=ticket_status_text(t, lang_uid)),
            t_user(
                lang_uid, "ticket.meta",
                cat=ticket_category_text(t, lang_uid),
                prio=ticket_priority_text(t, lang_uid),
            ),
        ]
    else:
        head_lines = [
            f"🎫 <b>تیکت #{t['id']}</b> • {ticket_status_text(t)}",
            f"🏷 موضوع: <b>{ticket_category_text(t)}</b> • ⚡ اولویت: <b>{ticket_priority_text(t)}</b>",
        ]
    lines = list(head_lines)
    if for_admin:
        lines.append(
            f"👤 {esc(name)} • 🆔 <code>{t['user_id']}</code>"
            f" • 🔗 {esc(username_text(t['username']))}"
        )
        if int(t["assigned_to"] or 0):
            lines.append(f"🙋 در دست: <code>{t['assigned_to']}</code>")
        try:
            tags = [x.strip() for x in str(t["tags"] or "").split(",") if x.strip()]
        except (KeyError, IndexError, TypeError):
            tags = []
        if tags:
            lines.append("🏷 برچسب‌ها: " + " • ".join(esc(x) for x in tags))
    if int(t["rating"] or 0):
        lines.append(
            t_user(lang_uid, "ticket.rating_line", n=int(t["rating"]))
            if lang_uid
            else f"⭐ امتیاز کاربر: <b>{int(t['rating'])}/5</b>"
        )
    lines.append(divider())
    if not msgs:
        lines.append(t_user(lang_uid, "ticket.empty") if lang_uid else "<i>هنوز پیامی ثبت نشده است.</i>")
    for m in msgs:
        lines.append(ticket_message_line(m, for_admin=for_admin, user_name=name, uid=lang_uid))
    lines.append(divider())
    key = "ticket.closed_hint" if str(t["status"]) == "closed" else "ticket.open_hint"
    lines.append(
        t_user(lang_uid, key) if lang_uid
        else (
            "✅ این تیکت بسته شده است؛ اگر موضوع ادامه دارد می‌توانید بازش کنید."
            if str(t["status"]) == "closed"
            else "✍️ پیام بعدی را همین‌جا بفرستید؛ گفتگو ادامه پیدا می‌کند."
        )
    )
    return "\n".join(lines)

def ticket_stats_line() -> str:
    s = ticket_stats()
    line = (
        f"📊 باز: <b>{s['open']}</b> • بدون پاسخ: <b>{s['unanswered']}</b>"
        f" • میانگین اولین پاسخ: <b>{s['avg_first_minutes']}</b> دقیقه"
    )
    if s["rated"]:
        line += f" • رضایت: <b>⭐ {s['avg_rating']}</b> ({s['rated']} نظر)"
    return line

def ticket_category_kb(uid: int = 0) -> InlineKeyboardMarkup:
    from .i18n import t_user

    rows = [
        [user_button(
            f"🏷 {t_user(uid, f'ticket_cat.{key}') if uid else label}",
            callback_data=f"u:tnew:{key}",
            style="primary",
        )]
        for key, label in TICKET_CATEGORIES.items()
    ]
    rows.append([user_menu_button("home", t_user(uid, "btn.home") if uid else "منوی اصلی", callback_data="u:home", style="danger")])
    return InlineKeyboardMarkup(rows)

def support_hub_kb(t, unread: int = 0, uid: int = 0) -> InlineKeyboardMarkup:
    from .i18n import t_user

    defaults = {
        "btn.continue_chat": "💬 ادامه گفتگو",
        "btn.view_chat": "📄 مشاهده گفتگو",
        "btn.view_chat_count": "📄 مشاهده گفتگو ({count})",
        "btn.new_ticket": "🎫 ثبت تیکت جدید",
        "btn.home": "منوی اصلی",
    }

    def lab(key: str, **kw) -> str:
        return t_user(uid, key, **kw) if uid else defaults[key].format(**kw)

    if t:
        rows = [[user_button(
            lab("btn.continue_chat"), callback_data=f"u:tsend:{t['id']}", style="success",
            icon_custom_emoji_id=CUSTOM_EMOJI_SUPPORT_ID,
        )]]
        label = lab("btn.view_chat_count", count=unread) if unread else lab("btn.view_chat")
        rows.append([user_button(label, callback_data=f"u:ticket:{t['id']}", style="primary")])
    else:
        rows = [[user_button(
            lab("btn.new_ticket"), callback_data="u:tnew:other", style="success",
            icon_custom_emoji_id=CUSTOM_EMOJI_SUPPORT_ID,
        )]]
    rows.append([user_menu_button("home", lab("btn.home"), callback_data="u:home", style="danger")])
    return InlineKeyboardMarkup(rows)

def ticket_thread_kb(t, uid: int = 0) -> InlineKeyboardMarkup:
    from .i18n import t_user

    defaults = {
        "btn.write_msg": "✍️ نوشتن پیام",
        "btn.close_ticket": "✅ بستن تیکت",
        "btn.reopen_ticket": "🔄 بازگشایی تیکت",
        "btn.rate_ticket": "⭐ ثبت امتیاز",
        "btn.back_support": "🔙 بازگشت به پشتیبانی",
        "btn.home": "منوی اصلی",
    }

    def lab(key: str) -> str:
        return t_user(uid, key) if uid else defaults[key]

    tid = int(t["id"])
    rows = []
    if str(t["status"]) == "open":
        rows.append([user_button(
            lab("btn.write_msg"), callback_data=f"u:tsend:{tid}", style="success",
            icon_custom_emoji_id=CUSTOM_EMOJI_SUPPORT_ID,
        )])
        rows.append([user_button(lab("btn.close_ticket"), callback_data=f"u:tclose:{tid}", style="danger")])
    else:
        rows.append([user_button(lab("btn.reopen_ticket"), callback_data=f"u:treopen:{tid}", style="success")])
        if not int(t["rating"] or 0):
            rows.append([user_button(lab("btn.rate_ticket"), callback_data=f"u:trate:{tid}:0", style="primary")])
    rows.append([user_button(lab("btn.back_support"), callback_data="u:support", style="danger")])
    rows.append([user_menu_button("home", lab("btn.home"), callback_data="u:home", style="danger")])
    return InlineKeyboardMarkup(rows)

def ticket_csat_kb(tid: int) -> InlineKeyboardMarkup:
    stars = [
        user_button(f"{n} ⭐", callback_data=f"u:trate:{tid}:{n}", style="primary")
        for n in range(1, 6)
    ]
    return InlineKeyboardMarkup([
        stars,
        [user_button("✍️ نوشتن نظر", callback_data=f"u:tcomment:{tid}", style="primary")],
    ])

def ticket_ack_kb(tid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        user_button("📄 دیدن گفتگو", callback_data=f"u:ticket:{tid}", style="primary"),
        user_button("✅ بستن تیکت", callback_data=f"u:tclose:{tid}", style="danger"),
    ]])

def ticket_reply_kb(tid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        user_button("↩️ ادامه گفتگو", callback_data=f"u:tsend:{tid}", style="success"),
        user_button("📄 دیدن گفتگو", callback_data=f"u:ticket:{tid}", style="primary"),
    ]])

def ticket_admin_notify_kb(tid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✍️ پاسخ", callback_data=f"a:treply:{tid}"),
        InlineKeyboardButton("🎫 مشاهده تیکت", callback_data=f"a:ticket:{tid}"),
    ]])

def admin_ticket_kb(tid: int, uid: Optional[int] = None, t=None) -> InlineKeyboardMarkup:
    rows = [[
        InlineKeyboardButton("✍️ پاسخ", callback_data=f"a:treply:{tid}"),
        InlineKeyboardButton("⚡ پاسخ سریع", callback_data=f"a:tq:{tid}"),
    ], [
        InlineKeyboardButton("🙋 اختصاص به من", callback_data=f"a:tassign:{tid}"),
        InlineKeyboardButton("🔒 یادداشت داخلی", callback_data=f"a:tnote:{tid}"),
    ], [
        InlineKeyboardButton("🏷 برچسب‌ها", callback_data=f"a:ttag:{tid}"),
        InlineKeyboardButton("📊 کیفیت پشتیبانی", callback_data="a:supportq"),
    ]]
    if t is not None and str(t["status"]) == "closed":
        rows.append([InlineKeyboardButton("🔄 بازگشایی", callback_data=f"a:treopen:{tid}")])
    else:
        rows.append([InlineKeyboardButton("✅ بستن", callback_data=f"a:tclose:{tid}")])
    user_button_data = f"a:user:{int(t['user_id'])}" if t is not None else "a:users"
    rows.append([
        InlineKeyboardButton("👤 پروفایل کاربر", callback_data=user_button_data),
        InlineKeyboardButton("🔙 تیکت‌ها", callback_data="a:tickets:0"),
    ])
    rows.append([InlineKeyboardButton("🏠 پنل", callback_data="a:panel")])
    return InlineKeyboardMarkup(_visible_rows(uid, rows))

def ticket_quick_reply_kb(tid: int, uid: Optional[int] = None) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(f"⚡ {label}", callback_data=f"a:tq:{tid}:{idx}")]
        for idx, (label, _body) in enumerate(ticket_quick_replies())
    ]
    rows.append([InlineKeyboardButton("🔙 بازگشت به تیکت", callback_data=f"a:ticket:{tid}")])
    return InlineKeyboardMarkup(_visible_rows(uid, rows))

def rate_limit(context, uid: int, bucket: str, cool: float) -> bool:
    store = context.application.bot_data.setdefault("_rl", {})
    n = time.monotonic()

    if len(store) > 50000:
        cutoff = n - 3600
        for key in [k for k, value in store.items() if value < cutoff]:
            store.pop(key, None)
        if len(store) > 50000:
            newest = sorted(store.items(), key=lambda kv: kv[1], reverse=True)[:25000]
            store.clear()
            store.update(newest)

    k = (bucket, uid)
    old = store.get(k, 0.0)
    store[k] = n
    return n - old < cool

