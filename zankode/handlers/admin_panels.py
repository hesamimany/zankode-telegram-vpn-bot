# -*- coding: utf-8 -*-
"""Admin settings and dashboard panels for the newer feature set.

Split out of ``admin_views.py`` so the 2k-line list renderer module does not
keep growing with every new screen (analytics, campaigns, support quality,
loyalty, lifecycle, backups, portal, system status).
"""

from .admin_views import *  # noqa: F401,F403
from ..config import *  # noqa: F401,F403
from ..utils import *  # noqa: F401,F403
from ..storage import *  # noqa: F401,F403
from ..ui import *  # noqa: F401,F403
from ..services import *  # noqa: F401,F403
from ..notify import *  # noqa: F401,F403

async def render_system_status(q, context):
    """🩺 System status: DB, migrations, heartbeat, backup and 3X-UI health."""
    from ..features.observability import system_status_text
    xui_ok = None
    xui_detail = ""
    try:
        xui = XUIClient()
        if xui.configured:
            health = await xui.health()
            obj = health.get("obj") if isinstance(health, dict) else health
            xui_ok = True
            xui_detail = f"{len(obj) if isinstance(obj, list) else 0} inbound"
        else:
            xui_detail = "تنظیم نشده"
    except Exception as exc:
        xui_ok = False
        xui_detail = str(exc)[:120]
    body = await run_in_thread(lambda: system_status_text(xui_ok=xui_ok, xui_detail=xui_detail))
    await edit(q, body, InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 بروزرسانی", callback_data="a:sysstatus")],
        [InlineKeyboardButton("🔙 ابزارها", callback_data="a:more")],
    ]))


async def render_campaigns(q, context=None):
    """📣 Campaign promo links with visits, conversion and revenue."""
    from ..features.campaigns import campaign_line, campaign_stats
    stats = await run_in_thread(campaign_stats)
    bot_username = getattr(getattr(context, "bot", None), "username", None) or ""
    lines = ["📣 <b>کمپین‌های فروش</b>", ""]
    if not stats:
        lines.append("هنوز کمپینی ساخته نشده است.")
    else:
        for s in stats:
            lines.append(campaign_line(s))
            link = (
                f"https://t.me/{bot_username}?start=camp_{s['code']}"
                if bot_username else f"/start camp_{s['code']}"
            )
            lines.append(f"   🔗 <code>{esc(link)}</code>")
        lines.append("")
    rows = [[InlineKeyboardButton("➕ ساخت کمپین", callback_data="a:campadd")]]
    from ..features.campaigns import campaign_share_url

    for s in stats[:8]:
        link = campaign_share_url(bot_username, s["code"], brand(), s.get("discount_percent") or 0)
        row = [
            InlineKeyboardButton(
                f"{'🟢' if s['is_active'] else '⛔'} {s['code']}",
                callback_data=f"a:camptoggle:{s['id']}",
            ),
        ]
        if link:
            row.append(InlineKeyboardButton("📤 اشتراک‌گذاری", url=link))
        row.append(InlineKeyboardButton("🗑 حذف", callback_data=f"a:campdel:{s['id']}"))
        rows.append(row)
    rows.append([InlineKeyboardButton("🔙 ابزارها", callback_data="a:more")])
    await edit(q, "\n".join(lines), InlineKeyboardMarkup(rows))


async def render_analytics(q, days: int = 30):
    """📊 Customer analytics: LTV, ARPU, funnel, cohorts, renewal and churn."""
    from ..features.analytics import analytics_text
    days = 7 if int(days or 30) == 7 else (90 if int(days or 30) == 90 else 30)
    body = await run_in_thread(analytics_text, days)
    rows = [[
        InlineKeyboardButton("۷ روز" + (" ✅" if days == 7 else ""), callback_data="a:analytics:7"),
        InlineKeyboardButton("۳۰ روز" + (" ✅" if days == 30 else ""), callback_data="a:analytics:30"),
        InlineKeyboardButton("۹۰ روز" + (" ✅" if days == 90 else ""), callback_data="a:analytics:90"),
    ], [InlineKeyboardButton("🔄 بروزرسانی", callback_data=f"a:analytics:{days}")],
       [InlineKeyboardButton("📊 داشبورد", callback_data="a:stats"),
        InlineKeyboardButton("🔙 ابزارها", callback_data="a:more")]]
    await edit(q, body, InlineKeyboardMarkup(rows))


async def render_support_quality(q):
    """📊 Support quality: CSAT trend, FRT, per-agent stats and ticket tags."""
    from ..features.support_quality import support_quality_snapshot
    s = await run_in_thread(support_quality_snapshot)
    lines = [
        "📊 <b>کیفیت پشتیبانی</b>",
        "",
        f"🎫 باز: <b>{s['open']}</b> • بدون پاسخ: <b>{s['unanswered']}</b>"
        f" • بسته: <b>{s['closed']}</b>",
        f"⏱ میانگین اولین پاسخ: <b>{s['avg_first_minutes']}</b> دقیقه"
        f" • میانگین حل: <b>{s['avg_resolve_hours']}</b> ساعت",
        f"⭐ رضایت (CSAT): <b>{s['avg_rating'] if s['rated'] else '—'}</b>"
        + (f" از ۵ ({s['rated']} نظر)" if s["rated"] else ""),
    ]
    if s["rating_dist"]:
        dist = " • ".join(
            f"{star}⭐:{s['rating_dist'].get(star, 0)}" for star in range(5, 0, -1)
        )
        lines.append(f"📈 توزیع امتیاز: {dist}")
    if s["priority_open"]:
        pr = " • ".join(
            f"{TICKET_PRIORITY_LABELS.get(k, k)}: {v}"
            for k, v in s["priority_open"].items()
        )
        lines.append(f"🚦 تیکت‌های باز بر اساس اولویت: {pr}")
    if s["csat_trend"]:
        lines.append("")
        lines.append("📅 <b>روند CSAT ماهانه</b>")
        for row in s["csat_trend"]:
            lines.append(f"• {row['month']}: ⭐ {row['avg']} ({row['count']} نظر)")
    if s["agents"]:
        lines.append("")
        lines.append("🎧 <b>عملکرد اعضا</b>")
        for a in s["agents"]:
            lines.append(
                f"• <code>{a['uid']}</code> — 💬 {a['replies']} پاسخ"
                f" • 📥 {a['assigned']} اختصاص"
                f" • ✅ {a['closed']} بسته"
                f" • ⏱ {a['avg_first_minutes']} دقیقه"
            )
    if s["tag_counts"]:
        lines.append("")
        lines.append("🏷 <b>برچسب‌های پرکاربرد</b>")
        lines.append(" • ".join(f"{t} ({n})" for t, n in s["tag_counts"]))
    rows = [
        [InlineKeyboardButton("🔄 بروزرسانی", callback_data="a:supportq")],
        [
            InlineKeyboardButton("⚡ پاسخ‌های آماده", callback_data="a:tquick"),
            InlineKeyboardButton("🎫 تیکت‌ها", callback_data="a:tickets:0"),
        ],
        [InlineKeyboardButton("🔙 پنل", callback_data="a:panel")],
    ]
    await edit(q, "\n".join(lines), InlineKeyboardMarkup(rows))


async def render_quick_replies(q):
    """⚡ Canned-answer manager: list, add and delete quick replies."""
    from ..features.support_quality import available_tags, save_quick_replies
    replies = ticket_quick_replies()
    lines = ["⚡ <b>پاسخ‌های آماده</b>", ""]
    if not replies:
        lines.append("پاسخی ثبت نشده است.")
    for idx, (label, body) in enumerate(replies, start=1):
        lines.append(f"{idx}. <b>{esc(label)}</b> — {esc(body[:90])}")
    lines.append("")
    lines.append("با حذف همه، متن‌های پیش‌فرض برمی‌گردند.")
    rows = [[InlineKeyboardButton("➕ افزودن پاسخ", callback_data="a:tquickadd")]]
    for idx, (label, _body) in enumerate(replies):
        rows.append([InlineKeyboardButton(f"🗑 {label}", callback_data=f"a:tquicklit:{idx}")])
    rows.append([InlineKeyboardButton("♻️ بازگردانی پیش‌فرض‌ها", callback_data="a:tquicklit:reset")])
    rows.append([InlineKeyboardButton("🔙 کیفیت پشتیبانی", callback_data="a:supportq")])
    await edit(q, "\n".join(lines), InlineKeyboardMarkup(rows))


async def render_ticket_tags(q, tid: int):
    """🏷 Tag picker for one ticket."""
    from ..features.support_quality import DEFAULT_TAGS, ticket_tags
    t = get_ticket(tid)
    if not t:
        await edit(q, "تیکت پیدا نشد.", admin_kb(getattr(getattr(q, "from_user", None), "id", None)))
        return
    tags = ticket_tags(t)
    all_tags = list(dict.fromkeys(list(DEFAULT_TAGS) + tags))
    lines = [
        f"🏷 <b>برچسب‌های تیکت #{tid}</b>",
        "",
        "فعلی: " + (" • ".join(esc(x) for x in tags) if tags else "—"),
        "برای تغییر، روی هر برچسب بزن:",
    ]
    rows = []
    for idx, tag in enumerate(all_tags):
        mark = "✅ " if tag in tags else ""
        rows.append([InlineKeyboardButton(
            f"{mark}{tag}", callback_data=f"a:ttagset:{tid}:{idx}"
        )])
    rows.append([InlineKeyboardButton("✏️ برچسب دلخواه", callback_data=f"a:ttagadd:{tid}")])
    rows.append([InlineKeyboardButton("↩️ بازگشت به تیکت", callback_data=f"a:ticket:{tid}")])
    await edit(q, "\n".join(lines), InlineKeyboardMarkup(rows))


async def render_loyalty_admin(q):
    """⭐ Loyalty/cashback settings screen."""
    from ..settings_schema import setting_int
    on = setting("loyalty_enabled", "0") == "1"
    await edit(
        q,
        "⭐ <b>باشگاه امتیاز و کش‌بک</b>\n\n"
        f"وضعیت: {'روشن ✅' if on else 'خاموش ⛔'}\n"
        f"📈 امتیاز به ازای هر ۱۰۰۰ تومان: <b>{setting_int('loyalty_points_per_1000', 1)}</b>\n"
        f"💸 ارزش هر امتیاز: <b>{money(setting_int('loyalty_point_toman', 100))}</b>\n"
        f"🔁 حداقل امتیاز تبدیل: <b>{setting_int('loyalty_min_redeem', 100)}</b>\n"
        f"🥈 آستانه نقره‌ای: <b>{setting_int('loyalty_tier_silver', 500)}</b> امتیاز\n"
        f"🥇 آستانه طلایی: <b>{setting_int('loyalty_tier_gold', 2000)}</b> امتیاز\n"
        f"⌛ انقضای امتیاز: <b>{setting_int('loyalty_expire_days', 0)}</b> روز{' (خاموش)' if setting_int('loyalty_expire_days', 0) <= 0 else ''}\n"
        f"📅 امتیاز حضور روزانه: <b>{setting_int('loyalty_streak_reward', 0)}</b>{' (خاموش)' if setting_int('loyalty_streak_reward', 0) <= 0 else ''}\n\n"
        "ضریب سطح‌ها: برنزی ×۱ • نقره‌ای ×۱.۲۵ • طلایی ×۱.۵",
        InlineKeyboardMarkup([
            [InlineKeyboardButton(
                "⛔ خاموش کردن" if on else "✅ روشن کردن",
                callback_data="a:loytoggle",
            )],
            [
                InlineKeyboardButton("📈 نرخ امتیاز", callback_data="a:loyprompt:rate"),
                InlineKeyboardButton("💸 ارزش امتیاز", callback_data="a:loyprompt:value"),
            ],
            [
                InlineKeyboardButton("🔁 حداقل تبدیل", callback_data="a:loyprompt:min"),
                InlineKeyboardButton("🥈 آستانه نقره", callback_data="a:loyprompt:silver"),
            ],
            [
                InlineKeyboardButton("🥇 آستانه طلا", callback_data="a:loyprompt:gold"),
                InlineKeyboardButton("⌛ انقضای امتیاز", callback_data="a:loyprompt:expire"),
            ],
            [InlineKeyboardButton("📅 امتیاز حضور روزانه", callback_data="a:loyprompt:streak")],
            [InlineKeyboardButton("🔙 تنظیمات", callback_data="a:settings")],
        ]),
    )


async def render_lifecycle_settings(q):
    """⏳ Expiry reminders, auto-renew, usage alerts and quota add-ons."""
    from ..settings_schema import setting_int, setting_csv_ints
    auto_on = setting("auto_renew_enabled", "1") == "1"
    await edit(
        q,
        "⏳ <b>چرخه سرویس و حجم</b>\n\n"
        f"🔔 روزهای یادآوری انقضا: <b>{','.join(str(x) for x in setting_csv_ints('expiry_reminder_days', '7,3,1'))}</b>\n"
        f"🔁 تمدید خودکار: {'روشن ✅' if auto_on else 'خاموش ⛔'}"
        f" • پنجره: <b>{setting_int('auto_renew_hours', 24)}</b> ساعت\n"
        f"♻️ مهلت بعد از انقضا: <b>{setting_int('expiry_grace_hours', 0)}</b> ساعت\n"
        f"💤 پیام بازگشت مشتری: {'روشن ✅' if setting_on('winback_enabled') else 'خاموش ⛔'}"
        f" • روزها: <b>{setting('winback_stages', '3,10')}</b>"
        f" • کد: <b>{setting_int('winback_coupon_percent', 10)}٪</b>\n"
        f"⚠️ هشدار مصرف: <b>{setting_int('usage_alert_percent', 80)}٪</b>\n"
        f"➕ قیمت هر گیگ اضافه: <b>{money(setting_int('quota_addon_price_per_gb', 20000))}</b>\n"
        f"📦 گزینه‌های حجم اضافه: <b>{','.join(str(x) for x in setting_csv_ints('quota_addon_options', '1,2,5'))}</b> گیگ",
        InlineKeyboardMarkup([
            [
                InlineKeyboardButton("🔔 روزهای یادآوری", callback_data="a:lifeprompt:remind"),
                InlineKeyboardButton("🔁 تمدید خودکار", callback_data="a:lifetoggle:auto_renew_enabled"),
            ],
            [
                InlineKeyboardButton("⏱ پنجره تمدید", callback_data="a:lifeprompt:auto_hours"),
                InlineKeyboardButton("⚠️ درصد هشدار", callback_data="a:lifeprompt:usage_pct"),
            ],
            [
                InlineKeyboardButton("➕ قیمت هر گیگ", callback_data="a:lifeprompt:quota_price"),
                InlineKeyboardButton("📦 گزینه‌ها", callback_data="a:lifeprompt:quota_options"),
            ],
            [InlineKeyboardButton("♻️ مهلت بعد از انقضا", callback_data="a:lifeprompt:grace")],
            [
                InlineKeyboardButton(
                    "💤 پیام بازگشت مشتری: " + ("روشن ✅" if setting_on("winback_enabled") else "خاموش ⛔"),
                    callback_data="a:lifetoggle:winback_enabled",
                ),
            ],
            [
                InlineKeyboardButton("💤 روزهای بازگشت", callback_data="a:lifeprompt:wb_stages"),
                InlineKeyboardButton("🎟 درصد کد", callback_data="a:lifeprompt:wb_percent"),
            ],
            [InlineKeyboardButton("⏳ اعتبار کد بازگشت", callback_data="a:lifeprompt:wb_days")],
            [
                InlineKeyboardButton("🧪 پیگیری بعد از تست (روز)", callback_data="a:lifeprompt:ts_days"),
                InlineKeyboardButton("🎟 درصد کد تست", callback_data="a:lifeprompt:ts_percent"),
            ],
            [InlineKeyboardButton("🔙 تنظیمات", callback_data="a:settings")],
        ]),
    )


async def render_backup_settings(q):
    """💾 Scheduled backup settings + last run details."""
    from ..settings_schema import setting_int
    from ..features.backup import latest_backup_run
    hours = setting_int("backup_schedule_hours", 24)
    enc = setting("backup_encrypt", "0") == "1"
    last = await run_in_thread(latest_backup_run)
    lines = [
        "💾 <b>بکاپ زمان‌بندی‌شده</b>",
        "",
        f"⏱ فاصله اجرا: <b>{'خاموش' if hours <= 0 else f'هر {hours} ساعت'}</b>",
        f"🧹 تعداد نسخه‌های نگهداری: <b>{setting_int('backup_retention', 7)}</b>",
        f"🔐 رمزنگاری: {'روشن ✅' if enc else 'خاموش ⛔'}",
        f"🕘 آخرین اجرا: <b>{esc(setting('backup_last_run', '') or '—')}</b>",
    ]
    if last:
        lines += [
            f"📦 آخرین فایل: <code>{esc(str(last['filename'])[:50] or '—')}</code>"
            f" • {esc(str(last['status']))}",
            f"🔑 SHA-256: <code>{esc(str(last['sha256'])[:24] or '—')}…</code>",
        ]
    lines += [
        "",
        "عبارت عبور از متغیر محیطی <code>BACKUP_PASSPHRASE</code> خوانده می‌شود.",
        "بازگردانی: <code>python scripts/restore_backup.py --file ... --dst ...</code>",
    ]
    await edit(
        q,
        "\n".join(lines),
        InlineKeyboardMarkup([
            [
                InlineKeyboardButton("⏱ فاصله اجرا", callback_data="a:lifeprompt:backup_hours"),
                InlineKeyboardButton("🧹 تعداد نگهداری", callback_data="a:lifeprompt:backup_keep"),
            ],
            [InlineKeyboardButton(
                "🔐 رمزنگاری: روشن" if enc else "🔐 رمزنگاری: خاموش",
                callback_data="a:lifetoggle:backup_encrypt",
            )],
            [InlineKeyboardButton("💾 اجرای بکاپ الان", callback_data="a:backup")],
            [InlineKeyboardButton("🔙 تنظیمات", callback_data="a:settings")],
        ]),
    )


async def render_portal_settings(q):
    """🌐 Config portal: base URL and link TTL."""
    from ..settings_schema import setting_int
    from ..features.portal import public_base_url
    await edit(
        q,
        "🌐 <b>پورتال کانفیگ (لینک مرورگر)</b>\n\n"
        f"🔗 آدرس پایه: <code>{esc(public_base_url())}</code>\n"
        f"⏳ مدت اعتبار لینک: <b>{setting_int('portal_token_ttl_hours', 24)}</b> ساعت\n\n"
        "سرور پورتال با <code>PORTAL_ENABLED=1</code> یا تنظیم آدرس پایه فعال می‌شود.\n"
        "امضای لینک با <code>PORTAL_SECRET</code> (پیش‌فرض: BOT_TOKEN) انجام می‌شود و "
        "لینک‌ها در دیتابیس منقضی می‌شوند.",
        InlineKeyboardMarkup([
            [
                InlineKeyboardButton("🔗 آدرس پایه", callback_data="a:lifeprompt:portal_base"),
                InlineKeyboardButton("⏳ مدت اعتبار", callback_data="a:lifeprompt:portal_ttl"),
            ],
            [InlineKeyboardButton("🔙 تنظیمات", callback_data="a:settings")],
        ]),
    )
