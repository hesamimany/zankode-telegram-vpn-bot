# -*- coding: utf-8 -*-
"""Callback handlers for newer admin screens (status, analytics, campaigns,
loyalty, lifecycle, backup, portal, support quality, canned replies, tags).

Returns True when the callback was handled, so ``admin_callback`` stays focused
on the core order/user flows.
"""

from __future__ import annotations

from ..config import *  # noqa: F401,F403
from ..utils import *  # noqa: F401,F403
from ..storage import *  # noqa: F401,F403
from ..ui import *  # noqa: F401,F403
from ..notify import *  # noqa: F401,F403
from .admin_views import *  # noqa: F401,F403
from .admin_panels import *  # noqa: F401,F403


async def handle_extra_callback(q, context, data: str, aid: int) -> bool:
    if data == "a:sysstatus":
        clear_action(aid)
        await render_system_status(q, context)
        return

    if data == "a:supportq":
        clear_action(aid)
        await render_support_quality(q)
        return

    if data == "a:tquick":
        clear_action(aid)
        await render_quick_replies(q)
        return

    if data == "a:tquickadd":
        clear_action(aid)
        set_action(aid, "ticket_quick_add")
        await context.bot.send_message(
            aid,
            "⚡ <b>افزودن پاسخ آماده</b>\n\n"
            "فرمت: <code>عنوان::متن پاسخ</code>\n"
            "مثال: <code>پیگیری::سلام، در حال بررسی هستم و نتیجه را اعلام می‌کنم.</code>",
            parse_mode="HTML",
        )
        return

    if data.startswith("a:tquicklit:"):
        key = data.rsplit(":", 1)[1]
        from ..features.support_quality import delete_quick_reply, save_quick_replies
        if key == "reset":
            save_quick_replies([])
            audit(aid, "ticket_quick_reset")
        else:
            idx = to_int(key)
            if idx is not None:
                delete_quick_reply(idx)
                audit(aid, "ticket_quick_delete", str(idx))
        await render_quick_replies(q)
        return

    if data.startswith("a:ttag:"):
        tid = to_int(data.rsplit(":", 1)[1])
        if tid is not None:
            await render_ticket_tags(q, tid)
        return

    if data.startswith("a:ttagset:"):
        parts = data.split(":")
        tid = to_int(parts[2]) if len(parts) > 2 else None
        idx = to_int(parts[3]) if len(parts) > 3 else None
        if tid is not None and idx is not None:
            from ..features.support_quality import DEFAULT_TAGS, ticket_tags, toggle_ticket_tag
            t = get_ticket(tid)
            if t:
                tags = list(dict.fromkeys(list(DEFAULT_TAGS) + ticket_tags(t)))
                if 0 <= idx < len(tags):
                    toggle_ticket_tag(tid, tags[idx], t=t)
                    audit(aid, "ticket_tag", f"{tid}:{tags[idx]}")
            await render_ticket_tags(q, tid)
        return

    if data.startswith("a:ttagadd:"):
        tid = to_int(data.rsplit(":", 1)[1])
        if tid is not None:
            set_action(aid, "ticket_tag_add", str(tid))
            await context.bot.send_message(aid, f"✏️ برچسب دلخواه برای تیکت #{tid} را بفرست.")
        return

    if data == "a:loyalty":
        clear_action(aid)
        await render_loyalty_admin(q)
        return

    if data == "a:loytoggle":
        new_state = "0" if setting_on("loyalty_enabled") else "1"
        set_setting("loyalty_enabled", new_state)
        audit(aid, "loyalty_toggle", new_state)
        await render_loyalty_admin(q)
        return

    if data.startswith("a:loyprompt:"):
        key = data.rsplit(":", 1)[1]
        prompts = {
            "rate": ("loyalty_points_per_1000", "📈 به ازای هر ۱۰۰۰ تومان خرید چند امتیاز؟ (۰ = خاموش)"),
            "value": ("loyalty_point_toman", "💸 هر امتیاز چند تومان اعتبار است؟"),
            "min": ("loyalty_min_redeem", "🔁 حداقل چند امتیاز برای تبدیل به کیف پول؟"),
            "silver": ("loyalty_tier_silver", "🥈 آستانه امتیاز سطح نقره‌ای؟"),
            "gold": ("loyalty_tier_gold", "🥇 آستانه امتیاز سطح طلایی؟"),
            "expire": ("loyalty_expire_days", "⌛ امتیازها بعد از چند روز منقضی شوند؟ (۰ = هرگز)"),
            "streak": ("loyalty_streak_reward", "📅 امتیاز هدیه برای هر روز حضور پشت‌سرهم؟ (۰ = خاموش)"),
        }
        entry = prompts.get(key)
        if not entry:
            await answer(q, "گزینه پیدا نشد.", True)
            return
        set_action(aid, "loyalty_set", entry[0])
        await context.bot.send_message(aid, entry[1], parse_mode="HTML")
        return

    if data == "a:lifeset":
        clear_action(aid)
        await render_lifecycle_settings(q)
        return

    if data.startswith("a:lifetoggle:"):
        key = data.rsplit(":", 1)[1]
        if key in {"auto_renew_enabled", "backup_encrypt", "winback_enabled"}:
            new_state = "0" if setting_on(key) else "1"
            set_setting(key, new_state)
            audit(aid, "lifecycle_toggle", f"{key}:{new_state}")
            if key == "backup_encrypt":
                await render_backup_settings(q)
            else:
                await render_lifecycle_settings(q)
        return

    if data == "a:backupset":
        clear_action(aid)
        await render_backup_settings(q)
        return

    if data == "a:portalset":
        clear_action(aid)
        await render_portal_settings(q)
        return

    if data.startswith("a:lifeprompt:"):
        key = data.rsplit(":", 1)[1]
        mapping = {
            "remind": ("expiry_reminder_days", "🔔 روزهای یادآوری انقضا را با کاما بفرست (مثل <code>7,3,1</code>)."),
            "auto_hours": ("auto_renew_hours", "⏱ چند ساعت قبل از انقضا تمدید خودکار اجرا شود؟"),
            "usage_pct": ("usage_alert_percent", "⚠️ هشدار مصرف از چند درصد حجم؟ (۱ تا ۱۰۰)"),
            "quota_price": ("quota_addon_price_per_gb", "➕ قیمت هر گیگ حجم اضافه به تومان؟ (۰ = غیرفعال)"),
            "quota_options": ("quota_addon_options", "📦 گزینه‌های حجم اضافه (گیگ) با کاما، مثل <code>1,2,5</code>."),
            "backup_hours": ("backup_schedule_hours", "⏱ هر چند ساعت بکاپ بگیرم؟ (۰ = خاموش)"),
            "backup_keep": ("backup_retention", "🧹 چند نسخه آخر نگه داشته شود؟"),
            "portal_base": ("portal_base_url", "🔗 آدرس پایه پورتال (مثل <code>https://cfg.example.com</code>). خالی = خودکار."),
            "portal_ttl": ("portal_token_ttl_hours", "⏳ لینک مرورگر چند ساعت معتبر باشد؟"),
            "grace": ("expiry_grace_hours", "♻️ بعد از انقضا چند ساعت سرویس متصل بماند؟ (۰ = خاموش، تا ۷۲۰)"),
            "wb_stages": ("winback_stages", "💤 روزهای پیام بازگشت مشتری (روز بعد از انقضا) با کاما، مثل <code>3,10</code>."),
            "wb_percent": ("winback_coupon_percent", "🎟 درصد تخفیف کد بازگشت مشتری؟ (۱ تا ۹۰)"),
            "wb_days": ("winback_coupon_days", "⏳ کد تخفیف بازگشت چند روز معتبر باشد؟ (۱ تا ۶۰)"),
            "ts_days": ("trial_followup_days", "🧪 چند روز بعد از پایان اکانت تست پیام بفرست؟ (۰ تا ۳۰)"),
            "ts_percent": ("trial_followup_percent", "🎟 درصد تخفیف کد بعد از تست؟ (۰ = خاموش)"),
        }
        entry = mapping.get(key)
        if not entry:
            await answer(q, "گزینه پیدا نشد.", True)
            return
        set_action(aid, "lifecycle_set", entry[0])
        await context.bot.send_message(aid, entry[1], parse_mode="HTML")
        return

    if data == "a:analytics":
        clear_action(aid)
        await render_analytics(q, 30)
        return

    if data.startswith("a:analytics:"):
        clear_action(aid)
        await render_analytics(q, to_int(data.rsplit(":", 1)[1]) or 30)
        return

    if data == "a:campaigns":
        clear_action(aid)
        await render_campaigns(q, context)
        return

    if data == "a:campadd":
        clear_action(aid)
        set_action(aid, "campaign_add")
        await context.bot.send_message(
            aid,
            "📣 <b>ساخت کمپین</b>\n\n"
            "فرمت: <code>code | عنوان | درصد تخفیف | سقف استفاده</code>\n"
            "سقف ۰ = نامحدود. مثال:\n"
            "<code>summer | فروش تابستانی | 15 | 50</code>",
            parse_mode="HTML",
        )
        return

    if data.startswith("a:camptoggle:"):
        cid = to_int(data.rsplit(":", 1)[1])
        from ..features.campaigns import toggle_campaign
        state = toggle_campaign(cid) if cid is not None else None
        if state is None:
            await answer(q, "کمپین پیدا نشد.", True)
            return
        audit(aid, "campaign_toggle", f"{cid}:{int(state)}")
        await render_campaigns(q, context)
        return

    if data.startswith("a:campdel:"):
        cid = to_int(data.rsplit(":", 1)[1])
        from ..features.campaigns import delete_campaign
        if cid is not None:
            delete_campaign(cid)
            audit(aid, "campaign_delete", str(cid))
        await render_campaigns(q, context)
        return
    return False
