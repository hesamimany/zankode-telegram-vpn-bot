# -*- coding: utf-8 -*-
"""Admin callback-query flows and approval/rejection operations."""

import asyncio

from ..config import *
from ..utils import *
from ..storage import *
from ..roles import ROLE_ADMIN, ROLE_SUPPORT, role_of, role_label
from ..ui import *
from ..ui import _user_icon_setting_key
from ..services import *
from ..forcejoin import invalidate, validate_channels, validate_report
from ..notify import resolution_detail, resolve_admin_alerts, stale_alert_text
from .admin_views import *
from .admin_panels import *
from .admin_extras import handle_extra_callback
from .xuiactions import (
    email_for, render_client_detail, render_clients_list,
)
from ..xuimanage import reset_client_traffic, set_client_enabled
from .. import wheel as wheelmod
from ..payments import crypto as crypto_pay
from ..payments.cards import (
    activate_card, delete_card, ensure_legacy_card, get_card, set_shuffle,
)

def _live_dashboards(context):
    """The per-app registry of admins whose dashboard auto-refreshes."""
    app = getattr(context, "application", None)
    if app is None:
        return None
    return app.bot_data.setdefault(LIVE_DASHBOARDS_KEY, {})


def _is_live_dashboard(context, aid: int) -> bool:
    store = _live_dashboards(context)
    return bool(store and aid in store)


def _stop_live_dashboard(context, aid: int) -> None:
    store = _live_dashboards(context)
    if store:
        store.pop(aid, None)


def _toggle_live_dashboard(context, q, aid: int) -> bool:
    """Turn auto-refresh on for this admin's current dashboard message, or off."""
    store = _live_dashboards(context)
    if store is None:
        return False
    if aid in store:
        store.pop(aid, None)
        return False
    msg = getattr(q, "message", None)
    chat = getattr(msg, "chat", None)
    chat_id = getattr(chat, "id", None)
    message_id = getattr(msg, "message_id", None)
    if chat_id is None or message_id is None:
        return False
    store[aid] = {"chat_id": int(chat_id), "message_id": int(message_id)}
    return True


async def admin_callback(q, context, data: str):
    aid = q.from_user.id

    # Navigating away from the dashboard stops its live refresh: the loop must
    # never overwrite a screen the admin moved on to.
    if data not in ("a:stats", "a:statslive"):
        _stop_live_dashboard(context, aid)

    if await handle_extra_callback(q, context, data, aid):
        return

    if data == "a:panel":
        clear_action(aid)
        await edit(
            q,
            "🛡 <b>مرکز مدیریت</b>\n\n"
            "بخش‌های پرکاربرد جلوی دست هستند؛ هیچ قابلیتی حذف نشده.",
            admin_kb(aid)
        )
        return

    if data == "a:more":
        clear_action(aid)
        await edit(
            q,
            "🧰 <b>ابزارهای بیشتر مدیریت</b>\n\n"
            "ابزارهای قبلی اینجا مرتب شده‌اند:",
            admin_more_kb(aid)
        )
        return

    if data == "a:inbox":
        clear_action(aid)
        await render_inbox(q, 0)
        return

    if data.startswith("a:inbox:"):
        clear_action(aid)
        await render_inbox(q, int(data.rsplit(":", 1)[1]))
        return

    if data.startswith("a:inboxappr:"):
        clear_action(aid)
        _, _, rest = data.split(":", 2)
        try:
            oid_s, page_s = rest.split(":", 1)
        except ValueError:
            oid_s, page_s = rest, "0"
        oid = int(oid_s)
        page = int(page_s)
        if await _approve_core(q, context, oid):
            try:
                await fulfill_approved_order(context, oid, actor="admin")
            except Exception:
                pass
        await render_inbox(q, page)
        return

    # ---------------- Group D: undo + batch ----------------

    if data == "a:undo":
        clear_action(aid)
        await render_undo(q, aid)
        return

    if data.startswith("a:undook:"):
        entry_id = to_int(data.rsplit(":", 1)[1])
        if entry_id is None:
            await answer(q, "مورد نامعتبر است.", True)
            return
        row = admin_undo_pop(entry_id, aid)
        if not row:
            await answer(q, "مهلت بازگردانی این مورد تمام شده یا مال شما نیست.", True)
            await render_undo(q, aid)
            return
        kind = str(row["kind"])
        entity = int(row["entity"])
        payload = str(row["payload"] or "")
        ok = False
        if kind == "reject":
            ok = undo_reject_order(entity)
            if ok:
                audit(aid, "undo_reject", str(entity))
        elif kind == "block":
            set_block(entity, payload == "1")
            audit(aid, "undo_block", str(entity))
            ok = True
        elif kind == "role":
            if payload:
                ok = grant_admin(entity, payload, actor=aid)
            else:
                ok = revoke_admin(entity, actor=aid)
            if ok:
                audit(aid, "undo_role", f"{entity}:{payload or 'revoked'}")
        if ok:
            await answer(q, "↩️ بازگردانی انجام شد.")
        else:
            await answer(q, "این عملیات دیگر قابل بازگردانی نیست.", True)
        await render_undo(q, aid)
        return

    if data == "a:batch":
        clear_action(aid)
        await render_batch(q, aid, 0)
        return

    if data.startswith("a:batchpage:"):
        clear_action(aid)
        await render_batch(q, aid, int(data.rsplit(":", 1)[1]))
        return

    if data.startswith("a:batchsel:"):
        clear_action(aid)
        oid = to_int(data.rsplit(":", 1)[1])
        if oid is None:
            return
        batch_toggle(aid, oid)
        await render_batch(q, aid, 0)
        return

    if data == "a:batchclear":
        clear_action(aid)
        batch_clear(aid)
        await render_batch(q, aid, 0)
        return

    if data.startswith("a:batchdo:"):
        clear_action(aid)
        action = data.rsplit(":", 1)[1]
        sel = batch_selection(aid)
        if not sel:
            await answer(q, "هیچ موردی انتخاب نشده.", True)
            return
        if action == "approve":
            done = 0
            for oid in sel:
                o = get_order(oid)
                if not o or o["status"] != AWAIT_ADMIN or not o["receipt_file_id"]:
                    continue
                if await _approve_core(q, context, oid):
                    try:
                        await fulfill_approved_order(context, oid, actor="admin")
                    except Exception:
                        pass
                    done += 1
            batch_clear(aid)
            await answer(q, f"✅ {done} سفارش تأیید شد.")
            await render_inbox(q, 0)
            return
        if action == "reject":
            await edit(
                q,
                "❌ <b>رد گروهی</b>\n\nدلیل رد همهٔ موارد انتخاب‌شده را انتخاب کن:",
                InlineKeyboardMarkup([
                    [InlineKeyboardButton("💸 مبلغ اشتباه", callback_data="a:batchrej:amount")],
                    [InlineKeyboardButton("🧾 فیش نامعتبر", callback_data="a:batchrej:receipt")],
                    [InlineKeyboardButton("♻️ فیش تکراری", callback_data="a:batchrej:duplicate")],
                    [InlineKeyboardButton("❌ انصراف", callback_data="a:batch")],
                ]),
            )
            return
        await answer(q, "عملیات نامعتبر.", True)
        return

    if data.startswith("a:batchrej:"):
        clear_action(aid)
        reason_key = data.rsplit(":", 1)[1]
        reasons = {
            "amount": "مبلغ واریزی با سفارش مطابقت ندارد.",
            "receipt": "فیش ارسالی معتبر یا خوانا نیست.",
            "duplicate": "فیش تکراری است یا قبلاً استفاده شده.",
        }
        reason = reasons.get(reason_key, "")
        if not reason:
            await answer(q, "دلیل نامعتبر.", True)
            return
        sel = batch_selection(aid)
        rejected = 0
        for oid in sel:
            o = get_order(oid)
            if not o or o["status"] != AWAIT_ADMIN:
                continue
            await reject(context, oid, reason, actor=aid)
            rejected += 1
        batch_clear(aid)
        await answer(q, f"❌ {rejected} سفارش رد شد.")
        await render_inbox(q, 0)
        return


    if data == "a:admins":
        clear_action(aid)
        await render_admins(q)
        return

    if data.startswith("a:arole:"):
        clear_action(aid)
        await render_role_picker(q, int(data.rsplit(":", 1)[1]))
        return

    if data.startswith("a:agrant:"):
        _, _, s_uid, role = data.split(":", 3)
        uid = int(s_uid)
        prev = role_of(uid)
        if not grant_admin(uid, role, actor=aid):
            await answer(q, "این نقش قابل اعطا نیست.", True)
            return
        audit(aid, "admin_grant", f"{uid}:{role}")
        admin_undo_push(aid, "role", uid, prev or "")
        await answer(q, f"نقش «{ROLE_LABELS.get(role, role)}» اعطا شد.")
        await render_role_picker(q, uid)
        return

    if data.startswith("a:arevoke:"):
        uid = int(data.rsplit(":", 1)[1])
        prev = role_of(uid)
        if not prev:
            await answer(q, "این کاربر نقش فعالی ندارد یا مالک است.", True)
            return
        await edit(
            q,
            "⚠️ <b>سلب دسترسی مدیریتی</b>\n\n"
            f"واقعاً دسترسی «{role_label(uid)}» از این کاربر سلب شود؟",
            InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    "✅ بله، سلب کن",
                    callback_data=f"a:arevokeok:{uid}",
                    style="danger",
                )],
                [InlineKeyboardButton("❌ انصراف", callback_data=f"a:arole:{uid}")],
            ]),
        )
        return

    if data.startswith("a:arevokeok:"):
        uid = int(data.rsplit(":", 1)[1])
        prev = role_of(uid)
        if not revoke_admin(uid, actor=aid):
            await answer(q, "این کاربر نقش فعالی ندارد یا مالک است.", True)
            return
        audit(aid, "admin_revoke", str(uid))
        admin_undo_push(aid, "role", uid, prev or "")
        await answer(q, "دسترسی مدیریتی سلب شد.")
        await render_role_picker(q, uid)
        return

    if data == "a:stats":
        live = _is_live_dashboard(context, aid)
        await edit(q, await run_in_thread(admin_stats_text), admin_stats_kb(aid, live=live))
        return

    if data == "a:statslive":
        live = _toggle_live_dashboard(context, q, aid)
        await edit(q, await run_in_thread(admin_stats_text), admin_stats_kb(aid, live=live))
        await answer(
            q,
            "🟢 بروزرسانی زنده روشن شد." if live else "⏹ بروزرسانی زنده خاموش شد.",
        )
        return

    if data == "a:notifications":
        n = notification_counts()
        await edit(
            q,
            "🔔 <b>مرکز اعلان ادمین</b>\n\n"
            f"🧾 فیش‌های منتظر: <b>{n['pending_receipts']}</b>\n"
            f"💳 شارژ کیف پول منتظر: <b>{n['wallet_topups']}</b>\n"
            f"🛡 تست نیازمند بررسی: <b>{n['test_reviews']}</b>\n"
            f"🎫 تیکت باز: <b>{n['tickets']}</b>\n"
            f"🚨 کاربران Flag شده: <b>{n['flagged']}</b>\n"
            f"⏳ سرویس تا ۳ روز آینده: <b>{n['expiring']}</b>\n"
            f"⚡ پلن‌های کم‌موجودی: <b>{n['low_plans']}</b>\n"
            f"🧪 موجودی تست: <b>{n['test_stock']}</b>",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("🧾 فیش‌ها", callback_data="a:pending:0"), InlineKeyboardButton("💳 شارژها", callback_data="a:wtopups:0")],
                [InlineKeyboardButton("🛡 بررسی تست", callback_data="a:testreviews:0"), InlineKeyboardButton("🎫 تیکت‌ها", callback_data="a:tickets:0")],
                [InlineKeyboardButton("🔄 بروزرسانی", callback_data="a:notifications")],
                [InlineKeyboardButton("🔙 پنل", callback_data="a:panel")],
            ])
        )
        return

    if data == "a:fraud":
        with db() as c:
            duplicate_receipts = int(c.execute(
                "SELECT COUNT(*) FROM audit WHERE action IN ('duplicate_receipt_blocked','duplicate_receipt_race_blocked')"
            ).fetchone()[0])
        await edit(
            q,
            "🛡 <b>مرکز ضدتقلب</b>\n\n"
            f"🚫 تلاش فیش تکراری ثبت‌شده: <b>{duplicate_receipts}</b>\n"
            f"🟡 بررسی تست منتظر: <b>{pending_test_review_count()}</b>\n"
            "کاربران مشکوک با ترکیب Flag تست، سفارش‌های لغوشده زیاد و Referral غیرعادی امتیاز می‌گیرند.",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("👥 کاربران مشکوک", callback_data="a:fraudusers:0")],
                [InlineKeyboardButton("🛡 تست‌های منتظر", callback_data="a:testreviews:0")],
                [InlineKeyboardButton("🔙 پنل", callback_data="a:panel")],
            ])
        )
        return

    if data.startswith("a:fraudusers:"):
        page = int(data.rsplit(":", 1)[1])
        await render_fraud_users(q, page)
        return

    if data == "a:target":
        await edit(
            q,
            "🎯 <b>پیام هدفمند</b>\n\nسگمنت را انتخاب کن؛ بعد پیام موردنظر را بفرست:",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ همه خریداران", callback_data="a:targetseg:buyers"), InlineKeyboardButton("🌱 بدون خرید", callback_data="a:targetseg:no_purchase")],
                [InlineKeyboardButton("💎 سرویس فعال", callback_data="a:targetseg:active"), InlineKeyboardButton("⏳ انقضا ۳ روز", callback_data="a:targetseg:expiring3")],
                [InlineKeyboardButton("👑 VIP", callback_data="a:targetseg:vip"), InlineKeyboardButton("❤️ وفادار", callback_data="a:targetseg:loyal")],
                [InlineKeyboardButton("💤 از‌دست‌رفته", callback_data="a:targetseg:lost"), InlineKeyboardButton("🚨 مشکوک", callback_data="a:targetseg:suspicious")],
                [InlineKeyboardButton("📦 بر اساس پلن", callback_data="a:targetplans")],
                [InlineKeyboardButton("🔙 پنل", callback_data="a:panel")],
            ])
        )
        return

    if data == "a:targetplans":
        rows = [[InlineKeyboardButton(pr["display_title"] or pr["title"], callback_data=f"a:targetseg:plan_{pr['id']}")] for pr in all_plans()]
        rows.append([InlineKeyboardButton("↩️ هدفمند", callback_data="a:target")])
        await edit(q, "📦 پلن را انتخاب کن:", InlineKeyboardMarkup(rows))
        return

    if data.startswith("a:targetseg:"):
        segment = data.split(":", 2)[2]
        ids = await run_in_thread(segment_user_ids, segment)
        if not ids:
            await answer(q, "این سگمنت فعلاً کاربری ندارد.", True)
            return
        set_action(aid, "target_broadcast", segment)
        await edit(
            q,
            f"🎯 این پیام برای <b>{len(ids)}</b> کاربر ارسال می‌شود.\n\nپیام/عکس/فایل را حالا بفرست.",
            InlineKeyboardMarkup([[InlineKeyboardButton("❌ انصراف", callback_data="a:panel")]])
        )
        return

    if data == "a:segments":
        await render_segments(q)
        return

    if data.startswith("a:segmentlist:"):
        _, _, kind, spage = data.split(":")
        await render_segment_users(q, kind, int(spage))
        return

    if data == "a:wallets":
        with db() as c:
            total = int(c.execute("SELECT COALESCE(SUM(wallet_balance),0) FROM users").fetchone()[0])
            pending = int(c.execute("SELECT COUNT(*) FROM wallet_topups WHERE status='awaiting_admin'").fetchone()[0])
        await edit(
            q,
            "💳 <b>مدیریت کیف پول</b>\n\n"
            f"💰 مجموع مانده کاربران: <b>{money(total)}</b>\n"
            f"🧾 شارژ منتظر تأیید: <b>{pending}</b>",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("🧾 شارژهای منتظر", callback_data="a:wtopups:0")],
                [InlineKeyboardButton("👥 کاربران", callback_data="a:users")],
                [InlineKeyboardButton("🔙 پنل", callback_data="a:panel")],
            ])
        )
        return

    if data.startswith("a:wtopups:"):
        await render_wallet_topups(q, int(data.rsplit(":", 1)[1]))
        return

    if data.startswith("a:wtopup:"):
        tid = int(data.rsplit(":", 1)[1])
        top = get_wallet_topup(tid)
        if not top:
            await answer(q, "درخواست پیدا نشد.", True)
            return
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ تأیید شارژ", callback_data=f"a:wapprove:{tid}", style="success"), InlineKeyboardButton("❌ رد", callback_data=f"a:wreject:{tid}", style="danger")],
            [InlineKeyboardButton("👤 کاربر", callback_data=f"a:user:{top['user_id']}")],
            [InlineKeyboardButton("↩️ شارژها", callback_data="a:wtopups:0")],
        ])
        if top["receipt_file_id"]:
            try:
                await context.bot.send_photo(
                    aid, top["receipt_file_id"],
                    caption=premium_html(
                        f"💳 <b>شارژ کیف پول #{tid}</b>\n\n👤 {esc(top['full_name'])}\n🆔 <code>{top['user_id']}</code>\n💰 مبلغ: <b>{money(top['amount'])}</b>\n📌 وضعیت: {esc(top['status'])}"
                    ), parse_mode="HTML", reply_markup=kb
                )
                return
            except TelegramError:
                pass
        await edit(q, f"💳 شارژ #{tid} • {money(top['amount'])} • {esc(top['status'])}", kb)
        return

    if data.startswith("a:wapprove:"):
        parts = data.split(":")
        tid = int(parts[2])
        ret_page = int(parts[3]) if len(parts) > 3 else 0
        ok, top, new_bal = approve_wallet_topup(tid, aid)
        if not ok or not top:
            await answer(
                q,
                stale_alert_text("topup", tid) or "قبلاً بررسی شده یا قابل تأیید نیست.",
                True,
            )
            return
        audit(aid, "wallet_topup_approve", f"topup={tid};user={top['user_id']}")
        top_user = get_user(int(top["user_id"]))
        await resolve_admin_alerts(
            context, "topup", tid,
            actor=aid,
            verdict=f"شارژ کیف پول #{tid} تأیید شد",
            extra=resolution_detail(
                user=str((top_user["full_name"] if top_user else "") or "—"),
                user_id=int(top["user_id"]),
                amount=int(top["amount"]),
            ),
        )
        try:
            await context.bot.send_message(
                int(top["user_id"]),
                f"✅ شارژ کیف پول #{tid} تأیید شد.\n💳 موجودی جدید: <b>{money(new_bal)}</b>",
                parse_mode="HTML", reply_markup=main_kb(int(top["user_id"]))
            )
        except TelegramError:
            pass
        await answer(q, "شارژ تأیید شد.")
        await render_wallet_topups(q, ret_page)
        return

    if data.startswith("a:wreject:"):
        parts = data.split(":")
        tid = int(parts[2])
        ret_page = int(parts[3]) if len(parts) > 3 else 0
        top = get_wallet_topup(tid)
        if not top or top["status"] != "awaiting_admin":
            await answer(q, "قابل رد نیست.", True)
            return
        if reject_wallet_topup(tid, "فیش شارژ تأیید نشد."):
            await resolve_admin_alerts(
                context, "topup", tid,
                actor=aid,
                verdict=f"شارژ کیف پول #{tid} رد شد",
            )
            try:
                await context.bot.send_message(int(top["user_id"]), f"❌ فیش شارژ کیف پول #{tid} تأیید نشد.", reply_markup=main_kb(int(top["user_id"])))
            except TelegramError:
                pass
        await render_wallet_topups(q, ret_page)
        return

    if data.startswith("a:walletadj:"):
        uid = int(data.rsplit(":", 1)[1])
        set_action(aid, "wallet_adjust", str(uid))
        await context.bot.send_message(
            aid,
            "💳 تغییر موجودی کیف پول:\n<code>مبلغ | توضیح</code>\nمثال افزایش: <code>100000 | جایزه</code>\nمثال کاهش: <code>-50000 | اصلاح</code>",
            parse_mode="HTML"
        )
        return

    if data == "a:exports":
        await edit(
            q,
            "📤 <b>خروجی CSV</b>\n\nنوع فایل را انتخاب کن:",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("👥 کاربران", callback_data="a:export:users"), InlineKeyboardButton("🧾 سفارش‌ها", callback_data="a:export:orders")],
                [InlineKeyboardButton("📜 تحویل‌ها", callback_data="a:export:deliveries"), InlineKeyboardButton("⚡ موجودی", callback_data="a:export:inventory")],
                [InlineKeyboardButton("💳 کیف پول", callback_data="a:export:wallet")],
                [InlineKeyboardButton("🔙 پنل", callback_data="a:panel")],
            ])
        )
        return

    if data.startswith("a:export:"):
        kind = data.rsplit(":", 1)[1]
        await export_csv(context, kind, actor=aid)
        await answer(q, "فایل ارسال شد.")
        return

    if data == "a:globalsearch":
        set_action(aid, "global_search")
        await edit(
            q,
            "🔍 <b>جستجوی سراسری</b>\n\nآیدی کاربر، @username، شماره سفارش، کد تخفیف یا بخشی از کانفیگ را بفرست.",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 پنل", callback_data="a:panel")]])
        )
        return

    if data == "a:sfind":
        set_action(aid, "settings_search")
        await edit(
            q,
            "🔍 <b>جستجوی تنظیمات</b>\n\nبخشی از نام کلید یا مقدار فعلی را بفرست.\n"
            "مثال: <code>test_xui</code> یا <code>100M</code>.",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 تنظیمات", callback_data="a:settings")]]),
        )
        return

    if data == "a:sexport":
        from ..features import settings_admin as sa
        payload = sa.export_json()
        try:
            await context.bot.send_document(
                aid,
                document=payload.encode("utf-8"),
                filename="zankode-settings.json",
                caption="📤 خروجی تنظیمات (کلیدهای حساس حذف شده‌اند)",
            )
        except Exception:
            await edit(
                q,
                f"📤 <b>خروجی تنظیمات</b>\n\n<pre>{esc(payload[:3500])}</pre>",
                InlineKeyboardMarkup([[InlineKeyboardButton("🔙 تنظیمات", callback_data="a:settings")]]),
            )
            return
        await edit(
            q,
            "📤 <b>خروجی تنظیمات ارسال شد.</b>\n\nکلیدهای حساس (توکن، رمز، DSN) در خروجی نیستند.",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 تنظیمات", callback_data="a:settings")]]),
        )
        return

    if data == "a:simport":
        set_action(aid, "settings_import")
        await edit(
            q,
            "📥 <b>ورود تنظیمات</b>\n\nJSON خروجی‌گرفته‌شده را بفرست.\n"
            "هر مقدار با طرح نوع‌دار اعتبارسنجی می‌شود؛ مقدار نامعتبر رد می‌شود و بقیه اعمال می‌شوند.\n"
            "کلیدهای حساس (توکن/رمز/DSN) پذیرفته نمی‌شوند.",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 تنظیمات", callback_data="a:settings")]]),
        )
        return

    if data == "a:configsearch":
        set_action(aid, "config_search")
        await edit(
            q,
            "🔎 <b>جستجوی کانفیگ</b>\n\n"
            "حداقل ۴ کاراکتر از لینک/کانفیگ را بفرست.\n"
            "موجودی، فروخته‌شده‌ها، تحویل دستی و تست‌ها جستجو می‌شوند.",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 پنل", callback_data="a:panel")]])
        )
        return

    if data == "a:reports":
        await edit(
            q,
            "📈 <b>گزارش‌های فروش</b>\n\nگزارش موردنظر را انتخاب کنید:",
            InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("📅 امروز", callback_data="a:report:today"),
                    InlineKeyboardButton("🗓 ماه جاری", callback_data="a:report:month"),
                ],
                [
                    InlineKeyboardButton("📆 ۷ روز اخیر", callback_data="a:report:7d"),
                    InlineKeyboardButton("📆 ۳۰ روز اخیر", callback_data="a:report:30d"),
                ],
                [
                    InlineKeyboardButton("🗓 ماه قبل", callback_data="a:report:prevmonth"),
                ],
                [InlineKeyboardButton("🔙 پنل", callback_data="a:panel")],
            ])
        )
        return

    if data == "a:report:today":
        await edit(q, await run_in_thread(today_report_text), InlineKeyboardMarkup([
            [InlineKeyboardButton("🔄 بروزرسانی", callback_data="a:report:today")],
            [InlineKeyboardButton("↩️ گزارش‌ها", callback_data="a:reports")],
        ]))
        return

    if data == "a:report:month":
        report, _ = await run_in_thread(month_report_text, current=True)
        await edit(q, report, InlineKeyboardMarkup([
            [InlineKeyboardButton("🔄 بروزرسانی", callback_data="a:report:month")],
            [InlineKeyboardButton("↩️ گزارش‌ها", callback_data="a:reports")],
        ]))
        return

    if data in ("a:report:7d", "a:report:30d"):
        days = 7 if data.endswith("7d") else 30
        await edit(q, await run_in_thread(rolling_report_text, days), InlineKeyboardMarkup([
            [InlineKeyboardButton("🔄 بروزرسانی", callback_data=data)],
            [InlineKeyboardButton("↩️ گزارش‌ها", callback_data="a:reports")],
        ]))
        return

    if data == "a:report:prevmonth":
        report, _ = await run_in_thread(month_report_text, current=False)
        await edit(q, report, InlineKeyboardMarkup([
            [InlineKeyboardButton("🔄 بروزرسانی", callback_data="a:report:prevmonth")],
            [InlineKeyboardButton("↩️ گزارش‌ها", callback_data="a:reports")],
        ]))
        return

    if data == "a:deliverylog":
        with db() as c:
            sold_n = int(c.execute(
                "SELECT COUNT(*) FROM orders WHERE status=? "
                "AND delivered_config IS NOT NULL AND delivered_config<>''",
                (COMPLETED,)
            ).fetchone()[0])
            test_n = int(c.execute(
                "SELECT COUNT(*) FROM test_claims"
            ).fetchone()[0])

        await edit(
            q,
            "📜 <b>تاریخچه تحویل کانفیگ</b>\n\n"
            f"💎 سرویس‌های تحویل‌شده: <b>{sold_n}</b>\n"
            f"🧪 تست‌های تحویل‌شده: <b>{test_n}</b>\n\n"
            "برای دیدن اینکه دقیقاً چه کانفیگی به چه کاربری داده شده، بخش موردنظر را انتخاب کن:",
            InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    "💎 سرویس‌های فروخته‌شده",
                    callback_data="a:deliveryorders:0"
                )],
                [InlineKeyboardButton(
                    "🧪 تست‌های تحویل‌شده",
                    callback_data="a:testdeliveries:0"
                )],
                [InlineKeyboardButton("🔙 پنل", callback_data="a:panel")],
            ])
        )
        return

    if data.startswith("a:deliveryorders:"):
        page = int(data.rsplit(":", 1)[1])
        await render_delivery_history(q, page)
        return

    if data.startswith("a:deliveryitem:"):
        _, _, soid, spage = data.split(":")
        await render_delivery_history_item(q, int(soid), int(spage))
        return

    if data.startswith("a:testdeliveries:"):
        page = int(data.rsplit(":", 1)[1])
        await render_test_delivery_history(q, page)
        return

    if data.startswith("a:testdeliveryitem:"):
        _, _, suid, spage = data.split(":")
        await render_test_delivery_history_item(q, int(suid), int(spage))
        return

    if data.startswith("a:planstats:"):
        pid = int(data.rsplit(":", 1)[1])
        await render_plan_stats(q, pid)
        return

    if data.startswith("a:pending:"):
        page = int(data.rsplit(":",1)[1])
        await render_orders(q, AWAIT_ADMIN, page, "🧾 فیش‌های در انتظار")
        return

    if data == "a:orders":
        await edit(
            q, "🛒 <b>مدیریت سفارش‌ها</b>",
            InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("🧾 منتظر", callback_data=f"a:olist:{AWAIT_ADMIN}:0"),
                    InlineKeyboardButton("✅ تأیید", callback_data=f"a:olist:{APPROVED}:0"),
                ],
                [
                    InlineKeyboardButton("🎉 تکمیل", callback_data=f"a:olist:{COMPLETED}:0"),
                    InlineKeyboardButton("❌ رد", callback_data=f"a:olist:{REJECTED}:0"),
                ],
                [InlineKeyboardButton("🕘 همه اخیر", callback_data="a:olist:all:0")],
                [InlineKeyboardButton("👥 خریداران", callback_data="a:buyers:0")],
                [InlineKeyboardButton("🔙 پنل", callback_data="a:panel")],
            ])
        )
        return

    if data.startswith("a:buyers:"):
        page = int(data.rsplit(":", 1)[1])
        await render_buyers(q, page)
        return

    if data.startswith("a:buyerorders:"):
        _, _, suid, spage = data.split(":")
        await render_buyer_orders(q, int(suid), int(spage))
        return

    if data.startswith("a:olist:"):
        parts = data.split(":")
        st = parts[2]
        # formats: a:olist:{status}:{page} or a:olist:{status}:{sort}:{days}:{page}
        try:
            sort = parts[3] if parts[3] in ("newest", "oldest", "amount") else "newest"
        except IndexError:
            sort = "newest"
        try:
            days = int(parts[4]) if parts[4].isdigit() else 0
        except IndexError:
            days = 0
        try:
            page = int(parts[5]) if len(parts) > 5 and parts[5].isdigit() else int(parts[-1])
        except ValueError:
            page = 0
        if st == "all":
            st = None
        await render_orders(q, st, page, "🛒 سفارش‌ها", sort=sort, days=days)
        return

    if data.startswith("a:order:"):
        oid = int(data.rsplit(":",1)[1])
        await render_order_admin(q, context, oid)
        return

    if data.startswith("a:approve:"):
        oid = int(data.rsplit(":",1)[1])
        await approve(q, context, oid)
        return

    if data.startswith("a:reject:"):
        oid = int(data.rsplit(":",1)[1])
        o = get_order(oid)
        if not o or o["status"] != AWAIT_ADMIN:
            await answer(
                q,
                stale_alert_text("receipt", oid) or "قبلاً بررسی شده.",
                True,
            )
            return
        await context.bot.send_message(
            aid, f"❌ دلیل رد سفارش #{oid}:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("💸 مبلغ اشتباه", callback_data=f"a:rej:{oid}:amount")],
                [InlineKeyboardButton("🧾 فیش نامعتبر", callback_data=f"a:rej:{oid}:receipt")],
                [InlineKeyboardButton("♻️ فیش تکراری", callback_data=f"a:rej:{oid}:duplicate")],
                [InlineKeyboardButton("✍️ دلیل دلخواه", callback_data=f"a:rej:{oid}:custom")],
            ])
        )
        return

    if data.startswith("a:rej:"):
        _, _, soid, reason = data.split(":")
        oid = int(soid)
        reasons = {
            "amount": "مبلغ واریزی با سفارش مطابقت ندارد.",
            "receipt": "فیش ارسالی معتبر یا خوانا نیست.",
            "duplicate": "فیش تکراری است یا قبلاً استفاده شده.",
        }
        if reason == "custom":
            set_action(aid, "reject_custom", str(oid))
            await context.bot.send_message(aid, f"✍️ دلیل رد سفارش #{oid} رو بفرست.")
        else:
            await reject(context, oid, reasons[reason], actor=aid)
            await context.bot.send_message(aid, f"❌ سفارش #{oid} رد شد.", reply_markup=admin_kb(aid))
        return

    if data.startswith("a:deliver:"):
        oid = int(data.rsplit(":",1)[1])
        o = get_order(oid)
        if not o or o["status"] != APPROVED:
            await answer(q, "قابل تحویل نیست.", True)
            return
        set_action(aid, "deliver", str(oid))
        await context.bot.send_message(
            aid,
            f"📤 محتوای سفارش #{oid} رو بفرست: متن/کانفیگ/کد، یا عکس/سند (با کپشن اختیاری)."
        )
        return

    if data in ("a:plans", "a:products"):
        await render_plans_admin(q)
        return

    if data == "a:prodadd":
        await answer(q)
        await render_add_product_category_picker(q)
        return

    if data.startswith("a:prodadd:"):
        cid = to_int(data.rsplit(":", 1)[1]) or 0
        set_action(aid, "product_add", "" if cid == 0 else str(cid))
        await answer(q)
        await context.bot.send_message(
            aid,
            "➕ <b>محصول جدید</b>\n\nفرمت: <code>عنوان محصول | توضیحات</code>\n"
            "توضیحات اختیاری است؛ نوع و دسته را بعداً از صفحه محصول تنظیم می‌کنی.",
            parse_mode="HTML",
        )
        return

    if data == "a:cats":
        await render_categories(q)
        return

    if data == "a:catadd":
        set_action(aid, "cat_add")
        await context.bot.send_message(aid, "🗂 عنوان دسته‌بندی جدید را بفرست:")
        return

    if data.startswith("a:cat:"):
        await render_category(q, int(data.rsplit(":", 1)[1]))
        return

    if data.startswith("a:catedit:"):
        cid = int(data.rsplit(":", 1)[1])
        set_action(aid, "cat_edit", str(cid))
        await context.bot.send_message(aid, "✏️ عنوان جدید دسته‌بندی را بفرست:")
        return

    if data.startswith("a:cattoggle:"):
        cid = int(data.rsplit(":", 1)[1])
        cat = get_plan_category(cid)
        if cat:
            update_plan_category(cid, is_active=0 if int(cat["is_active"] or 0) else 1)
            audit(aid, "category_toggle", str(cid))
        await render_categories(q)
        return

    if data.startswith("a:catup:") or data.startswith("a:catdn:"):
        head, cid_s = data.rsplit(":", 1)
        cid = int(cid_s)
        move_plan_category(cid, -1 if head == "a:catup" else 1)
        audit(aid, "category_move", f"{cid}:{head}")
        await render_categories(q)
        return

    if data.startswith("a:catdel:"):
        cid = int(data.rsplit(":", 1)[1])
        cat = get_plan_category(cid)
        if not cat:
            await answer(q, "دسته پیدا نشد.", True)
            return
        await edit(
            q,
            f"🗑 <b>حذف دسته «{esc(cat['title'])}»؟</b>\n\n"
            "محصولات این دسته حذف نمی‌شوند و به «بدون دسته» منتقل می‌شوند.",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ حذف کن", callback_data=f"a:catdelok:{cid}", style="danger")],
                [InlineKeyboardButton("↩️ انصراف", callback_data=f"a:cat:{cid}")],
            ])
        )
        return

    if data.startswith("a:catdelok:"):
        cid = int(data.rsplit(":", 1)[1])
        delete_plan_category(cid)
        audit(aid, "category_delete", str(cid))
        await render_categories(q)
        return

    if data.startswith("a:product:"):
        await render_product_admin(q, int(data.rsplit(":", 1)[1]))
        return

    if data.startswith("a:prodedit:"):
        _, _, spid, field = data.split(":", 3)
        pid = int(spid)
        field = field if field in ("title", "desc") else "title"
        set_action(aid, f"product_edit_{field}", str(pid))
        label = "عنوان جدید" if field == "title" else "توضیحات جدید"
        await context.bot.send_message(aid, f"✏️ {label} محصول #{pid} را بفرست:")
        return

    if data.startswith("a:prodkind:"):
        await render_product_kind_picker(q, int(data.rsplit(":", 1)[1]))
        return

    if data.startswith("a:prodkindset:"):
        _, _, spid, kind = data.split(":", 3)
        pid = int(spid)
        update_product(pid, kind=kind)
        audit(aid, "product_kind", f"{pid}:{kind}")
        await render_product_admin(q, pid)
        return

    if data.startswith("a:prodcat:"):
        await render_product_category_picker(q, int(data.rsplit(":", 1)[1]))
        return

    if data.startswith("a:prodcatset:"):
        _, _, spid, scid = data.split(":", 3)
        pid, cid = int(spid), int(scid)
        update_product(pid, category_id=cid or None)
        audit(aid, "product_category", f"{pid}:{cid}")
        await render_product_admin(q, pid)
        return

    if data.startswith("a:prodtoggle:"):
        pid = int(data.rsplit(":", 1)[1])
        pr = get_product(pid)
        if pr:
            update_product(pid, is_active=0 if int(pr["is_active"] or 0) else 1)
            audit(aid, "product_toggle", str(pid))
        await render_product_admin(q, pid)
        return

    if data.startswith("a:prodaddplan:"):
        pid = int(data.rsplit(":", 1)[1])
        if not get_product(pid):
            await answer(q, "محصول پیدا نشد.", True)
            return
        set_action(aid, "plan_add", str(pid))
        await context.bot.send_message(
            aid,
            "➕ <b>تنوع/پلن جدید</b>\n\n"
            "فرمت: <code>عنوان تنوع | قیمت | مدت(روز) | توضیحات</code>\n"
            "عنوان تنوع و توضیحات اختیاری‌اند؛ مثال: <code>۱ ماهه | 100000 | 30</code>",
            parse_mode="HTML",
        )
        return

    if data == "a:padd":
        products = list_products()
        if not products:
            set_action(aid, "product_add", "")
            await context.bot.send_message(
                aid,
                "➕ هنوز محصولی نداری. اول محصول بساز:\n<code>عنوان محصول | توضیحات</code>",
                parse_mode="HTML",
            )
            return
        rows = [[InlineKeyboardButton(pr["title"], callback_data=f"a:prodaddplan:{pr['id']}")] for pr in products]
        rows.append([InlineKeyboardButton("↩️ محصولات", callback_data="a:plans")])
        await edit(q, "➕ <b>افزودن پلن به کدام محصول؟</b>", InlineKeyboardMarkup(rows))
        return

    if data.startswith("a:plan:"):
        pid = int(data.rsplit(":", 1)[1])
        p = get_plan(pid)
        if not p:
            return
        plan_name = str(p["display_title"] or p["title"] or "")
        is_xui = plan_is_xui(p)
        is_manual = plan_is_manual(p)
        mode_label = PROVISION_MODE_LABELS.get(str(p["provision_mode"] or "inventory"), "—")
        cap = plan_capacity_state(p)
        cap_text = (
            "📦 ظرفیت: <b>بدون سقف</b>\n"
            if cap["limit"] <= 0
            else f"📦 ظرفیت: <b>{cap['sold']}</b> از <b>{cap['limit']}</b>"
            + (" • تکمیل ⛔\n" if cap["sold_out"] else f" • باقی‌مانده <b>{cap['left']}</b>\n")
        )
        product_line = ""
        if p["product_title"]:
            product_line = (
                f"🧩 محصول: <b>{esc(p['product_title'])}</b>"
                + (f" • {esc(p['category_title'])}" if p["category_title"] else "")
                + f" • {PLAN_KINDS.get(str(p['product_kind'] or 'vpn'), str(p['product_kind'] or ''))}\n"
            )
        delivery_line = f"🚚 حالت تحویل: <b>{mode_label}</b>\n"
        if is_xui:
            delivery_line += (
                f"🛰 Inbound IDs: <code>{esc(p['xui_inbound_ids'] or '—')}</code>\n"
                f"📊 حجم: <b>{ltr(fmt_gb(p['xui_traffic_gb']))}</b> • 📱 IP: <b>{ltr(int(p['xui_ip_limit'] or 0))}</b>\n"
            )
        elif is_manual:
            delivery_line += "✋ بدون انبار؛ هر سفارش دستی تحویل می‌شود.\n"
        else:
            delivery_line += f"⚡ موجودی: <b>{stock_count(pid)}</b>\n"
        expiry_label = "بدون انقضا ♾" if plan_has_no_expiry(p) else fmt_days(p["duration_days"] or 30)
        renew_label = "فعال ✅" if plan_allows_renew(p) else "غیرفعال ⛔"
        rows = [
            [
                InlineKeyboardButton("✏️ عنوان", callback_data=f"a:pedit:{pid}:title"),
                InlineKeyboardButton("💰 قیمت", callback_data=f"a:pedit:{pid}:price"),
            ],
            [
                InlineKeyboardButton("📝 توضیحات", callback_data=f"a:pedit:{pid}:desc"),
                InlineKeyboardButton("📅 مدت اعتبار", callback_data=f"a:pedit:{pid}:duration"),
            ],
            [
                InlineKeyboardButton("🔁 فعال/غیرفعال", callback_data=f"a:ptoggle:{pid}"),
                InlineKeyboardButton("🚚 حالت تحویل", callback_data=f"a:pmode:{pid}"),
            ],
        ]
        if is_xui:
            rows += [
                [
                    InlineKeyboardButton("🛰 Inbound IDs", callback_data=f"a:pedit:{pid}:xui_inbounds"),
                    InlineKeyboardButton("📊 حجم XUI", callback_data=f"a:pedit:{pid}:xui_traffic"),
                ],
                [InlineKeyboardButton("🛰 اعمال گروهی Inbound روی کاربران پلن", callback_data=f"a:pbinb:{pid}")],
                [InlineKeyboardButton("📱 IP Limit", callback_data=f"a:pedit:{pid}:xui_ip")],
            ]
        rows.append([
            InlineKeyboardButton("📦 ظرفیت فروش", callback_data=f"a:pedit:{pid}:stock_limit"),
            InlineKeyboardButton(
                "♾ بدون انقضا" + (" ✅" if plan_has_no_expiry(p) else ""),
                callback_data=f"a:pflag:{pid}:no_expiry",
            ),
        ])
        rows.append([
            InlineKeyboardButton(
                "🔄 قابل تمدید" + (" ✅" if plan_allows_renew(p) else " ⛔"),
                callback_data=f"a:pflag:{pid}:allow_renew",
            ),
        ])
        if not is_xui and not is_manual:
            rows.append([InlineKeyboardButton("⚡ موجودی", callback_data=f"a:stockp:{pid}")])
        rows.append([InlineKeyboardButton("📊 آمار دقیق پلن", callback_data=f"a:planstats:{pid}")])
        if p["product_id"]:
            rows.append([InlineKeyboardButton("🧩 صفحه محصول", callback_data=f"a:product:{p['product_id']}")])
        rows.append([InlineKeyboardButton("🗄 بایگانی", callback_data=f"a:pdel:{pid}")])
        rows.append([InlineKeyboardButton("↩️ محصولات", callback_data="a:plans")])
        await edit(
            q,
            f"📦 <b>{esc(plan_name)}</b>\n\n"
            + product_line
            + f"💰 {money(p['price'])}\n"
            + f"📅 اعتبار: <b>{expiry_label}</b>\n"
            + f"📝 {esc(p['description'] or p['product_description'] or '—')}\n"
            + delivery_line
            + cap_text
            + f"🔄 قابل تمدید: <b>{renew_label}</b>\n"
            + f"📌 {'فعال ✅' if p['is_active'] else 'غیرفعال ⛔'}",
            InlineKeyboardMarkup(rows)
        )
        return

    if data.startswith("a:pflag:"):
        _, _, spid, flag = data.split(":", 3)
        pid = int(spid)
        if flag in ("no_expiry", "allow_renew"):
            p = get_plan(pid)
            if p:
                current = 1 if (plan_has_no_expiry(p) if flag == "no_expiry" else plan_allows_renew(p)) else 0
                new_val = 0 if current else 1
                with db() as c:
                    c.execute(f"UPDATE plans SET {flag}=?,updated_at=? WHERE id=?", (new_val, now(), pid))
                audit(aid, "plan_flag", f"{pid}:{flag}:{new_val}")
        await admin_callback(q, context, f"a:plan:{pid}")
        return

    if data.startswith("a:pedit:"):
        _, _, spid, field = data.split(":")
        set_action(aid, f"plan_edit_{field}", spid)
        labels = {
            "title": "عنوان", "price": "قیمت", "desc": "توضیحات", "duration": "مدت اعتبار به روز",
            "xui_inbounds": "Inbound IDها مثل 1,2,5",
            "xui_traffic": "حجم XUI بر حسب GB (0=نامحدود)",
            "xui_ip": "محدودیت IP (0=بدون محدودیت)",
            "stock_limit": "ظرفیت فروش پلن (0=بدون سقف)",
        }
        await context.bot.send_message(
            aid,
            f"✏️ مقدار جدید {labels.get(field, field)} برای پلن #{spid} رو بفرست."
        )
        return

    if data.startswith("a:pbinb:"):
        pid = int(data.rsplit(":", 1)[1])
        p = get_plan(pid)
        if not p or not plan_is_xui(p):
            await answer(q, "این پلن حالت تحویل 3X-UI ندارد.", True)
            return
        count = len(xui_services_for_plan(pid))
        set_action(aid, "plan_bulk_inbounds", str(pid))
        await context.bot.send_message(
            aid,
            f"🛰 <b>اعمال گروهی Inbound</b> — پلن #{pid}\n\n"
            f"👥 سرویس‌های فعال/غیرفعال این پلن: <b>{count}</b>\n"
            f"🛰 Inbound فعلی پلن: <code>{esc(p['xui_inbound_ids'] or '—')}</code>\n\n"
            "لیست جدید Inbound ID را بفرست (مثل <code>1,2,5</code>).\n"
            "اینباندهای قبلی از کلاینت‌ها جدا و اینباندهای جدید اضافه می‌شوند؛ "
            "لینک ساب و حجم/انقضای کاربران تغییر نمی‌کند."
        )
        return

    if data.startswith("a:pbinbok:"):
        pid = int(data.rsplit(":", 1)[1])
        pending = setting(f"plan_bulk_pending_{aid}", "")
        set_setting(f"plan_bulk_pending_{aid}", "")
        ids = parse_inbound_ids(pending)
        if not ids:
            await answer(q, "درخواست منقضی شده؛ دوباره از پلن شروع کن.", True)
            return
        await answer(q)
        await edit(q, "⏳ <b>اعمال گروهی Inbound</b>\n\nدر حال اعمال روی سرویس‌های پلن…")
        try:
            res = await bulk_apply_plan_inbounds(pid, ids, actor=aid)
        except Exception as exc:
            await edit(
                q,
                "⛔ <b>اعمال گروهی ناموفق بود</b>\n\n"
                f"<code>{esc(str(exc)[:300])}</code>",
                InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔙 پلن", callback_data=f"a:plan:{pid}")],
                ]),
            )
            return
        body = (
            "✅ <b>اعمال گروهی Inbound انجام شد</b>\n\n"
            f"📦 پلن #{pid}\n"
            f"🛰 Inbound جدید: <code>{esc(','.join(str(x) for x in res['inbound_ids']))}</code>\n"
            f"👥 کل سرویس‌ها: <b>{res['total']}</b>\n"
            f"✅ موفق: <b>{res['ok']}</b> • ⛔ ناموفق: <b>{res['failed']}</b>"
        )
        if res["errors"]:
            body += "\n\n⚠️ نمونه خطاها:\n" + "\n".join(
                f"• <code>{esc(e)}</code>" for e in res["errors"]
            )
        await edit(
            q,
            body,
            InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 پلن", callback_data=f"a:plan:{pid}")],
            ]),
        )
        return

    if data.startswith("a:pmode:"):
        pid = int(data.rsplit(":", 1)[1])
        mode = "inventory"
        found = False
        with db() as c:
            r = c.execute("SELECT provision_mode FROM plans WHERE id=?", (pid,)).fetchone()
            if r:
                found = True
                current = str(r["provision_mode"] or "inventory").strip().lower()
                mode = {"xui": "inventory", "inventory": "manual", "manual": "xui"}.get(current, "inventory")
                c.execute("UPDATE plans SET provision_mode=?,updated_at=? WHERE id=?", (mode, now(), pid))
        audit(aid, "plan_provision_mode", f"{pid}:{mode if found else 'missing'}")
        if found:
            if mode == "xui":
                await answer(q, "حالت XUI خودکار فعال شد؛ Inbound ID و حجم/IP را تنظیم کن.")
            elif mode == "manual":
                await answer(q, "حالت تحویل دستی فعال شد؛ انبار و Inbound لازم ندارد.")
            else:
                await answer(q, "حالت انبار کانفیگ فعال شد.")
        await admin_callback(q, context, f"a:plan:{pid}")
        return

    if data == "a:xui":
        xui = XUIClient()
        metrics = xui_dashboard_metrics()
        if not xui.configured:
            await edit(
                q,
                "🔌 <b>مرکز 3X-UI</b>\n\n"
                "⛔ اتصال هنوز کامل تنظیم نشده.\n"
                "در <code>.env</code> حداقل XUI_PANEL_URL و XUI_API_TOKEN را قرار بده. XUI_SUB_URL_TEMPLATE اختیاری است.\n\n"
                f"📦 سرویس‌های ثبت‌شده محلی: <b>{metrics['total']}</b>",
                InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ابزارها", callback_data="a:more")]])
            )
            return
        try:
            health = await xui.health()
            inbounds = health.get("obj") if isinstance(health, dict) else []
            inbound_n = len(inbounds) if isinstance(inbounds, list) else 0
            state = "متصل ✅"
        except Exception as exc:
            inbound_n = 0
            state = f"خطا ⛔\n<code>{esc(str(exc))}</code>"
        await edit(
            q,
            "🔌 <b>مرکز 3X-UI</b>\n\n"
            f"وضعیت API: <b>{state}</b>\n"
            f"🛰 Inboundهای قابل مشاهده: <b>{inbound_n}</b>\n"
            f"💎 سرویس‌های XUI ثبت‌شده: <b>{metrics['total']}</b>\n"
            f"🟢 فعال محلی: <b>{metrics['active']}</b> • ⛔ غیرفعال: <b>{metrics['disabled']}</b>\n"
            f"⚠️ دارای خطا: <b>{metrics['errors']}</b>",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("👥 مدیریت کلاینت‌ها", callback_data="a:xuic:1")],
                [InlineKeyboardButton("➕ کلاینت جدید", callback_data="a:xuinew")],
                [InlineKeyboardButton("🔄 تست دوباره اتصال", callback_data="a:xui")],
                [InlineKeyboardButton("📦 پلن‌ها", callback_data="a:plans")],
                [InlineKeyboardButton("🔙 ابزارها", callback_data="a:more")],
            ])
        )
        return

    if data.startswith("a:xuic:"):
        page = to_int(data.rsplit(":", 1)[1]) or 1
        await render_clients_list(q, context, page)
        return

    if data.startswith("a:xuiv:"):
        await render_client_detail(q, data.rsplit(":", 1)[1])
        return

    if data == "a:xuinew":
        set_action(aid, "xui_new_client", "")
        await context.bot.send_message(
            aid,
            "➕ <b>کلاینت جدید 3X-UI</b>\n\n"
            "مشخصات را در یک خط بفرست، با کاما جدا شده:\n"
            "<code>email, حجم‌GB, روز, IP, inboundIDs</code>\n\n"
            "مثال:\n<code>ali-01, 30, 30, 2, 2,3</code>\n\n"
            "۰ برای حجم = نامحدود • ۰ برای IP = بدون محدودیت",
            parse_mode="HTML",
        )
        return

    if data.startswith("a:xuitog:"):
        tok = data.rsplit(":", 1)[1]
        email = email_for(tok)
        if not email:
            await answer(q, "⌛️ منقضی شده؛ لیست را دوباره باز کن.", True)
            return
        xui = XUIClient()
        try:
            cur = await xui.get_client(email)
            enabled = bool((cur.get("client") or {}).get("enable", True))
            await set_client_enabled(xui, email, not enabled)
            await answer(q, "غیرفعال شد ⛔" if enabled else "فعال شد ✅")
        except Exception as exc:
            await answer(q, str(exc)[:150], True)
        await render_client_detail(q, tok)
        return

    if data.startswith("a:xuiq:"):
        tok = data.rsplit(":", 1)[1]
        if not email_for(tok):
            await answer(q, "⌛️ منقضی شده.", True); return
        set_action(aid, "xui_set_quota", tok)
        await context.bot.send_message(aid, "📊 حجم جدید را به GB بفرست (۰ = نامحدود).")
        return

    if data.startswith("a:xuid:"):
        tok = data.rsplit(":", 1)[1]
        if not email_for(tok):
            await answer(q, "⌛️ منقضی شده.", True); return
        set_action(aid, "xui_set_days", tok)
        await context.bot.send_message(aid, "📅 چند روز از امروز تمدید شود؟")
        return

    if data.startswith("a:xuir:"):
        tok = data.rsplit(":", 1)[1]
        email = email_for(tok)
        if not email:
            await answer(q, "⌛️ منقضی شده.", True); return
        try:
            await reset_client_traffic(XUIClient(), email)
            await answer(q, "مصرف صفر شد 🔄")
        except Exception as exc:
            await answer(q, str(exc)[:150], True)
        await render_client_detail(q, tok)
        return

    if data.startswith("a:xuidel:"):
        tok = data.rsplit(":", 1)[1]
        email = email_for(tok)
        if not email:
            await answer(q, "⌛️ منقضی شده.", True); return
        await edit(
            q,
            f"⚠️ <b>حذف کلاینت</b>\n\nکلاینت <code>{esc(email)}</code> واقعاً از پنل حذف شود؟\n"
            "این کار اتصال کاربر را قطع می‌کند.",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ بله، حذف کن", callback_data=f"a:xuidelok:{tok}")],
                [InlineKeyboardButton("❌ انصراف", callback_data=f"a:xuiv:{tok}")],
            ]),
        )
        return

    if data.startswith("a:xuidelok:"):
        tok = data.rsplit(":", 1)[1]
        email = email_for(tok)
        if not email:
            await answer(q, "⌛️ منقضی شده.", True); return
        try:
            await XUIClient().delete_client(email)
            await answer(q, "کلاینت حذف شد.")
        except Exception as exc:
            await answer(q, str(exc)[:150], True)
        await render_clients_list(q, context, 1)
        return

    if data.startswith("a:xretry:"):
        oid = to_int(data.rsplit(":", 1)[1])
        if oid is None:
            return
        ok = await fulfill_approved_order(context, oid, actor="admin")
        await answer(q, "تحویل XUI انجام شد ✅" if ok else "هنوز تحویل نشد؛ جزئیات خطا ثبت شد.", not ok)
        return

    if data.startswith("a:xsync:"):
        oid = to_int(data.rsplit(":", 1)[1])
        if oid is None:
            return
        try:
            st = await sync_xui_order_status(oid)
            await answer(q, "وضعیت 3X-UI بروزرسانی شد ✅" if st else "سرویس XUI پیدا نشد.", not bool(st))
        except Exception as exc:
            await answer(q, str(exc)[:180], True)
        await render_order_admin(q, context, oid)
        return

    if data.startswith("a:xdelete:"):
        oid = to_int(data.rsplit(":", 1)[1])
        if oid is None:
            return
        await edit(
            q,
            f"⚠️ <b>حذف Client از 3X-UI</b>\n\nسرویس سفارش #{oid} واقعاً از پنل حذف شود؟ این کار اتصال مشتری را قطع می‌کند.",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ بله، حذف کن", callback_data=f"a:xdeleteok:{oid}", style="danger")],
                [InlineKeyboardButton("❌ انصراف", callback_data=f"a:order:{oid}")],
            ])
        )
        return

    if data.startswith("a:xdeleteok:"):
        oid = to_int(data.rsplit(":", 1)[1])
        if oid is None:
            return
        try:
            ok = await delete_xui_service(oid)
            await answer(q, "Client از 3X-UI حذف شد." if ok else "سرویس XUI پیدا نشد.", not ok)
        except Exception as exc:
            await answer(q, str(exc)[:180], True)
        await render_order_admin(q, context, oid)
        return

    if data.startswith("a:ptoggle:"):
        pid = int(data.rsplit(":",1)[1])
        with db() as c:
            r = c.execute("SELECT is_active FROM plans WHERE id=?", (pid,)).fetchone()
            if r:
                c.execute("UPDATE plans SET is_active=?,updated_at=? WHERE id=?",
                          (0 if r["is_active"] else 1, now(), pid))
        audit(aid, "plan_toggle", str(pid))
        await admin_callback(q, context, f"a:plan:{pid}")
        return

    if data.startswith("a:pdel:"):
        pid = int(data.rsplit(":",1)[1])
        await edit(
            q,
            "🗄 <b>بایگانی امن پلن</b>\n\n"
            "برای حفظ تاریخچه فروش و کانفیگ‌ها، پلن از دیتابیس پاک نمی‌شود؛ "
            "فقط غیرفعال می‌شود و هر زمان بخواهی می‌توانی دوباره فعالش کنی.",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("🗄 بایگانی امن", callback_data=f"a:pdelok:{pid}")],
                [InlineKeyboardButton("🔙 انصراف", callback_data=f"a:plan:{pid}")],
            ])
        )
        return

    if data.startswith("a:pdelok:"):
        pid = int(data.rsplit(":",1)[1])
        with db() as c:
            cur = c.execute(
                "UPDATE plans SET is_active=0,updated_at=? WHERE id=?",
                (now(), pid)
            )
        if cur.rowcount:
            audit(aid, "plan_archive", str(pid))
            await answer(q, "پلن بایگانی شد؛ تاریخچه و موجودی حذف نشد.")
        else:
            await answer(q, "پلن پیدا نشد.", True)
        await render_plans_admin(q)
        return

    if data == "a:stock":
        await render_stock(q)
        return

    if data.startswith("a:stockp:"):
        pid = int(data.rsplit(":",1)[1])
        await render_stock_plan(q, pid)
        return

    if data.startswith("a:stocklist:"):
        _, _, spid, spage = data.split(":")
        await render_stock_items(q, int(spid), int(spage))
        return

    if data.startswith("a:stockitem:"):
        _, _, spid, siid, spage = data.split(":")
        await render_stock_item(q, int(spid), int(siid), int(spage))
        return

    if data.startswith("a:stockdelone:"):
        _, _, spid, siid, spage = data.split(":")
        pid, iid, page = int(spid), int(siid), int(spage)
        ok = delete_inventory_item(iid, pid)
        if ok:
            audit(aid, "stock_delete_one", f"plan={pid},item={iid}")
            await answer(q, "کانفیگ حذف شد.")
        else:
            await answer(q, "این کانفیگ دیگر آزاد نیست یا قبلاً حذف شده.", True)
        await render_stock_items(q, pid, page)
        return

    if data.startswith("a:stockadd:"):
        pid = int(data.rsplit(":",1)[1])
        set_action(aid, "stock_add", str(pid))
        await context.bot.send_message(
            aid,
            "⚡ کانفیگ‌ها رو بفرست؛ هر کانفیگ در یک خط. حداکثر ۵۰۰ مورد در هر بار."
        )
        return

    if data.startswith("a:stockclear:"):
        pid = int(data.rsplit(":",1)[1])
        await answer(
            q,
            "حذف گروهی غیرفعال شده؛ کانفیگ‌ها را از لیست به‌صورت تکی حذف کن.",
            True
        )
        await render_stock_plan(q, pid)
        return

    if data == "a:coupons" or data.startswith("a:coupons:"):
        page = to_int(data.rsplit(":", 1)[1]) if data.startswith("a:coupons:") else 0
        await render_coupons(q, page or 0)
        return

    if data == "a:cadd":
        await edit(
            q,
            "🎟 <b>ساخت کد</b>\n\nنوع کد را انتخاب کن؛ بقیه‌ی مراحل قدم‌به‌قدم پرسیده می‌شود.",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("📉 درصدی", callback_data="a:cnew:percent")],
                [InlineKeyboardButton("💵 مبلغ ثابت تخفیف", callback_data="a:cnew:fixed")],
                [InlineKeyboardButton("💰 هدیه نقدی (کیف پول)", callback_data="a:cnew:wallet")],
                [InlineKeyboardButton("⌨️ فرم سریع متنی", callback_data="a:cquick")],
                [InlineKeyboardButton("🔙 کدها", callback_data="a:coupons")],
            ]),
        )
        return

    if data.startswith("a:cnew:"):
        kind = data.rsplit(":", 1)[1]
        if kind not in COUPON_KINDS:
            return
        if kind == KIND_WALLET:
            set_action(aid, "coupon_step", "|".join([kind, "code", "", "", "", "", "all", "0"]))
            await edit(
                q,
                f"🎟 <b>کد جدید — {COUPON_KIND_LABELS.get(kind, kind)}</b>\n\n"
                "کد را بفرست (۲ تا ۳۰ کاراکتر انگلیسی/عدد).\n"
                "مثال: <code>GIFT50</code>",
                InlineKeyboardMarkup([[InlineKeyboardButton("🔙 انصراف", callback_data="a:coupons")]]),
            )
            return
        await render_coupon_scope_menu(q, kind)
        return

    if data.startswith("a:cscopeprod:") or data.startswith("a:cscopecat:") or data.startswith("a:cscopeplan:"):
        parts = data.split(":")
        scope_kind = "product" if parts[1] == "cscopeprod" else (
            "category" if parts[1] == "cscopecat" else "plan"
        )
        kind = parts[2] if len(parts) > 2 else ""
        if kind not in COUPON_KINDS:
            return
        await render_coupon_scope_picker(q, kind, scope_kind)
        return

    if data.startswith("a:cscope:"):
        parts = data.split(":")
        if len(parts) < 5:
            return
        kind, scope_raw, scope_sid = parts[2], parts[3], parts[4]
        if kind not in COUPON_KINDS:
            return
        st, sid, error = normalize_coupon_scope(scope_raw, scope_sid)
        if error or not st or sid is None:
            await answer(q, error or "محدوده معتبر نیست.", True)
            await render_coupon_scope_menu(q, kind)
            return
        set_action(aid, "coupon_step", "|".join([kind, "code", "", "", "", "", st, str(sid)]))
        await edit(
            q,
            f"🎟 <b>کد جدید — {COUPON_KIND_LABELS.get(kind, kind)}</b>\n"
            f"محدوده: <b>{esc(coupon_scope_title(st, sid))}</b>\n\n"
            "کد را بفرست (۲ تا ۳۰ کاراکتر انگلیسی/عدد).\n"
            "مثال: <code>GIFT50</code>",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 انصراف", callback_data="a:coupons")]]),
        )
        return

    if data == "a:cbadd":
        set_action(aid, "coupon_bulk")
        await context.bot.send_message(
            aid,
            "⚡ <b>ساخت گروهی کد با کد تصادفی</b>\n\n"
            "فرمت:\n"
            "<code>تعداد | طول | نوع | مقدار | سقف | روز | پیشوند</code>\n\n"
            "• طول: یک عدد (مثل <code>8</code>) یا بازه برای طول تصادفی (مثل <code>8-12</code>)\n"
            "• نوع: <code>percent</code> / <code>fixed</code> / <code>wallet</code>\n"
            "• سقف: ۰ = نامحدود (برای wallet باید ≥۱ باشد)\n"
            "• روز: ۰ = بدون انقضا • پیشوند اختیاری (۱ تا ۶ کاراکتر)\n\n"
            "• محدوده اختیاری (فیلد هشتم): <code>product:ID</code> / <code>category:ID</code> / <code>plan:ID</code> (خالی = عمومی)\n"
            "مثال‌ها:\n"
            "<code>20 | 8 | percent | 15 | 10 | 7 | ZK</code>\n"
            "<code>50 | 6-10 | fixed | 20000 | 1 | 0 | OFF</code>\n"
            "<code>10 | 10 | wallet | 50000 | 1 | 30</code>",
            parse_mode="HTML",
        )
        return

    if data == "a:cquick":
        set_action(aid, "coupon_add")
        await context.bot.send_message(
            aid,
            "🎟 فرمت ساخت کد:\n"
            "<code>CODE | percent | 20 | 100</code>\n"
            "<code>OFF50 | fixed | 50000 | 20</code>\n"
            "<code>GIFT50 | wallet | 50000 | 100</code>\n\n"
            "فیلدهای اختیاری: <code>| days | min_amount | max_discount | scope</code>\n"
            "عدد چهارم سقف استفاده است (۰ = نامحدود؛ برای کد هدیه اجباری ≥۱).\n"
            "محدوده: <code>product:3</code> / <code>category:2</code> / <code>plan:5</code> (خالی = عمومی).",
            parse_mode="HTML",
        )
        return

    if data.startswith("a:coupon:"):
        cid = int(data.rsplit(":",1)[1])
        with db() as c: cp = c.execute("SELECT * FROM coupons WHERE id=?", (cid,)).fetchone()
        if not cp: return
        val = coupon_value_label(cp)
        remaining = coupon_remaining(cp)
        remaining_txt = "∞" if remaining is None else str(remaining)
        with db() as c:
            stats = c.execute(
                "SELECT COALESCE(SUM(o.discount_amount),0) AS discount_total, "
                "COALESCE((SELECT COUNT(*) FROM coupon_uses cu WHERE cu.coupon_id=?),0) AS redemptions "
                "FROM orders o WHERE o.coupon_code=? COLLATE NOCASE",
                (cid, cp["code"]),
            ).fetchone()
        limits = coupon_limits(cp)
        expires_at = limits["expires_at"]
        min_amount = limits["min_amount"]
        max_discount = limits["max_discount"]
        lines = [
            f"🎟 <b>{esc(cp['code'])}</b>",
            "",
            f"نوع: {COUPON_KIND_LABELS.get(str(cp['kind']), cp['kind'])} • مقدار: <b>{val}</b>",
            f"استفاده: {cp['used_count']} / {'∞' if remaining is None else cp['max_uses']}"
            f" • مانده: <b>{remaining_txt}</b>",
            f"وضعیت: {'فعال ✅' if cp['is_active'] else 'غیرفعال ⛔'}",
            f"انقضا: <b>{esc(expires_at) or 'بدون انقضا'}</b>"
            + (f" (⏳ {esc(coupon_expiry_label(cp))})" if coupon_expiry_label(cp) else ""),
            f"محدوده: <b>{esc(coupon_scope_label(cp))}</b>",
        ]
        if min_amount:
            lines.append(f"حداقل سفارش: <b>{money(min_amount)}</b>")
        if max_discount:
            lines.append(f"سقف تخفیف: <b>{money(max_discount)}</b>")
        lines.append(
            f"مصرف‌شده: <b>{int(stats['redemptions'])}</b> بار"
            + (f" • ارزش تخفیف: <b>{money(int(stats['discount_total']))}</b>"
               if int(stats["discount_total"]) else "")
        )
        await edit(
            q,
            "\n".join(lines),
            InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("🔁 فعال/غیرفعال", callback_data=f"a:ctoggle:{cid}"),
                    InlineKeyboardButton("🗑 حذف", callback_data=f"a:cdel:{cid}"),
                ],
                [InlineKeyboardButton("🔙 کدها", callback_data="a:coupons")],
            ])
        )
        return

    if data.startswith("a:ctoggle:"):
        cid = int(data.rsplit(":",1)[1])
        with db() as c:
            r = c.execute("SELECT is_active FROM coupons WHERE id=?", (cid,)).fetchone()
            if r: c.execute("UPDATE coupons SET is_active=? WHERE id=?", (0 if r["is_active"] else 1, cid))
        await render_coupons(q)
        return

    if data.startswith("a:cdel:"):
        cid = int(data.rsplit(":",1)[1])
        with db() as c: c.execute("DELETE FROM coupons WHERE id=?", (cid,))
        audit(aid, "coupon_delete", str(cid))
        await render_coupons(q)
        return

    # ---------------------------- Wheel of fortune ----------------------------
    if data == "a:wheel":
        await render_wheel_admin(q)
        return

    if data == "a:wtoggle":
        new_state = "0" if setting_on("wheel_enabled") else "1"
        set_setting("wheel_enabled", new_state)
        audit(aid, "wheel_toggle", new_state)
        await render_wheel_admin(q)
        return

    if data.startswith("a:wset:"):
        key = data.rsplit(":", 1)[1]
        if key == "cost":
            set_action(aid, "wheel_cost")
            await edit(
                q,
                "💵 هزینه هر چرخش را به تومان بفرست.\n"
                "۰ یعنی چرخش رایگان.\nمثال: <code>5000</code>",
                InlineKeyboardMarkup([[InlineKeyboardButton("🔙 گردونه", callback_data="a:wheel")]]),
            )
        elif key == "cooldown":
            set_action(aid, "wheel_cooldown")
            await edit(
                q,
                "⏱ فاصله بین دو چرخش را به ساعت بفرست.\n"
                "۰ یعنی بدون محدودیت.\nمثال: <code>24</code>",
                InlineKeyboardMarkup([[InlineKeyboardButton("🔙 گردونه", callback_data="a:wheel")]]),
            )
        return

    if data == "a:wprizes":
        await render_wheel_prizes(q)
        return

    if data == "a:wprizeadd":
        set_action(aid, "wheel_prize_add")
        await edit(
            q,
            "➕ یک سکتور در یک خط بفرست:\n"
            "<code>برچسب | wallet/coupon/none | مقدار | وزن</code>\n"
            "مثال: <code>۱۰ هزار تومان | wallet | 10000 | 20</code>\n"
            "مثال کد تخفیف: <code>تخفیف ۲۰٪ | coupon | 20 | 8</code>",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 سکتورها", callback_data="a:wprizes")]]),
        )
        return

    if data.startswith("a:wprizedel:"):
        index = to_int(data.rsplit(":", 1)[1])
        prizes = wheel_settings()["prizes"]
        if index is None or not (0 <= index < len(prizes)):
            await answer(q, "سکتور پیدا نشد.", True)
            return
        remaining = [p for i, p in enumerate(prizes) if i != index]
        if len(remaining) < wheelmod.MIN_SECTORS:
            await answer(q, "حداقل دو سکتور باید بماند.", True)
            return
        wheel_set_prizes(remaining)
        audit(aid, "wheel_prize_del", str(index))
        await render_wheel_prizes(q)
        return

    if data == "a:wreset":
        wheel_set_prizes([dict(p) for p in wheelmod.DEFAULT_PRIZES])
        audit(aid, "wheel_prize_reset", "")
        await render_wheel_admin(q)
        return

    if data == "a:users":
        set_action(aid, "user_search")
        await edit(
            q, "👥 <b>جست‌وجوی کاربر</b>\n\nآیدی عددی، @username یا نام رو بفرست.",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 پنل", callback_data="a:panel")]])
        )
        return

    if data.startswith("a:user:"):
        await render_user(q, int(data.rsplit(":",1)[1]))
        return

    if data.startswith("a:ublock:"):
        uid = int(data.rsplit(":",1)[1])
        if uid == ADMIN_USER_ID:
            await answer(q, "ادمین قابل بلاک نیست.", True)
            return
        u = get_user(uid)
        if not u:
            await answer(q, "کاربر پیدا نشد.", True)
            return
        blocked = bool(u["is_blocked"])
        action = "رفع مسدودی" if blocked else "مسدود کردن"
        await edit(
            q,
            f"⚠️ <b>{action} کاربر</b>\n\n"
            f"👤 {esc(u['full_name'])}\n"
            f"🆔 <code>{uid}</code>\n\n"
            f"واقعاً {action} شود؟",
            InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    f"✅ بله، {action} کن",
                    callback_data=f"a:ublockok:{uid}",
                    style="danger" if not blocked else "success",
                )],
                [InlineKeyboardButton("❌ انصراف", callback_data=f"a:user:{uid}")],
            ]),
        )
        return

    if data.startswith("a:ublockok:"):
        uid = int(data.rsplit(":", 1)[1])
        if uid == ADMIN_USER_ID:
            await answer(q, "ادمین قابل بلاک نیست.", True)
            return
        u = get_user(uid)
        if not u:
            await answer(q, "کاربر پیدا نشد.", True)
            return
        prev = bool(u["is_blocked"])
        set_block(uid, not prev)
        audit(aid, "user_block", str(uid))
        admin_undo_push(aid, "block", uid, "1" if prev else "0")
        await answer(q, "مسدود شد." if not prev else "مسدودی رفع شد.")
        await render_user(q, uid)
        return

    if data.startswith("a:unote:"):
        uid = int(data.rsplit(":", 1)[1])
        set_action(aid, "user_note", str(uid))
        note = get_user_note(uid)
        await context.bot.send_message(
            aid,
            "📝 یادداشت خصوصی ادمین را بفرست.\n"
            "برای پاک‌کردن یادداشت، فقط <code>-</code> بفرست."
            + (f"\n\nیادداشت فعلی:\n<code>{esc(note)}</code>" if note else ""),
            parse_mode="HTML"
        )
        return

    if data.startswith("a:unotedel:"):
        uid = int(data.rsplit(":", 1)[1])
        set_user_note(uid, "")
        audit(aid, "user_note_delete", str(uid))
        await answer(q, "یادداشت پاک شد.")
        await render_user(q, uid)
        return

    if data.startswith("a:testreviewreset:"):
        uid = int(data.rsplit(":", 1)[1])
        reset_test_review(uid)
        audit(aid, "test_review_reset", str(uid))
        await answer(q, "وضعیت بررسی تست ریست شد.")
        await render_user(q, uid)
        return

    if data.startswith("a:testsuspect:"):
        uid = int(data.rsplit(":", 1)[1])
        urow = get_user(uid)
        if not urow:
            return
        new_value = not bool(urow["test_review_required"])
        set_test_review_required(
            uid,
            new_value,
            "علامت‌گذاری دستی ادمین به‌عنوان حساب نیازمند بررسی تست" if new_value else ""
        )
        if not new_value:
            reset_test_review(uid)
        audit(aid, "test_suspect_toggle", f"{uid}:{int(new_value)}")
        await answer(
            q,
            "تست این کاربر از این پس نیاز به تأیید دستی دارد."
            if new_value else
            "بررسی اجباری تست برداشته و وضعیت بررسی ریست شد."
        )
        await render_user(q, uid)
        return

    if data.startswith("a:testreviews:"):
        page = int(data.rsplit(":", 1)[1])
        await render_test_reviews(q, page)
        return

    if data.startswith("a:testapprove:"):
        uid = int(data.rsplit(":", 1)[1])
        review = get_test_review(uid)
        if not review or review["status"] != "pending":
            await answer(q, "این درخواست دیگر در انتظار تأیید نیست.", True)
            return

        if get_test_claim(uid):
            finish_test_review(uid, "approved", aid)
            await answer(q, "این کاربر قبلاً تست گرفته.")
            await render_test_reviews(q, 0)
            return

        if test_stock_count() <= 0:
            await answer(q, "موجودی تست صفر است؛ اول تست اضافه کن.", True)
            return

        config = pop_test_stock_for_user(uid)
        if not config:
            await answer(q, "تحویل تست انجام نشد؛ موجودی را بررسی کن.", True)
            return

        finish_test_review(uid, "approved", aid)
        audit(aid, "test_review_approve", str(uid))
        await check_test_low_stock(context.bot)

        try:
            await context.bot.send_message(
                uid,
                premium_html(
                    "✅ <b>اکانت تست شما توسط ادمین تأیید شد.</b>\n\n"
                    "🔐 کانفیگ تست:\n"
                    f"<code>{esc(config)}</code>"
                ),
                parse_mode="HTML",
                protect_content=PROTECT_CONTENT,
                reply_markup=main_kb(uid)
            )
        except TelegramError:
            pass

        await answer(q, "تست تأیید و تحویل شد.")
        await render_test_reviews(q, 0)
        return

    if data.startswith("a:testreject:"):
        uid = int(data.rsplit(":", 1)[1])
        review = get_test_review(uid)
        if not review or review["status"] != "pending":
            await answer(q, "این درخواست دیگر در انتظار بررسی نیست.", True)
            return

        finish_test_review(uid, "rejected", aid)
        audit(aid, "test_review_reject", str(uid))
        try:
            await context.bot.send_message(
                uid,
                premium_html(
                    "⛔ <b>درخواست اکانت تست شما تأیید نشد.</b>\n\n"
                    "این محدودیت فقط مربوط به تست رایگان است."
                ),
                parse_mode="HTML",
                reply_markup=main_kb(uid)
            )
        except TelegramError:
            pass

        await answer(q, "درخواست تست رد شد.")
        await render_test_reviews(q, 0)
        return

    if data.startswith("a:tickets:"):
        await render_tickets(q, int(data.rsplit(":", 1)[1]))
        return

    if data.startswith("a:tclosed:"):
        await render_tickets(q, int(data.rsplit(":", 1)[1]), status="closed")
        return

    if data.startswith("a:tcat:"):
        # a:tcat:<status>:<category|all>:<page>
        parts = data.split(":")
        if len(parts) >= 5:
            cat = None if parts[3] == "all" else parts[3]
            await render_tickets(
                q, to_int(parts[4]) or 0, status=parts[2], category=cat
            )
        return

    if data == "a:tsearch":
        set_action(aid, "ticket_search")
        await edit(
            q,
            "🔍 <b>جستجوی تیکت</b>\n\n"
            "شماره تیکت، آیدی کاربر، نام یا یوزرنیم را بفرست.",
            InlineKeyboardMarkup([[
                InlineKeyboardButton("🔙 تیکت‌ها", callback_data="a:tickets:0")
            ]]),
        )
        return

    if data.startswith("a:ticket:"):
        tid = to_int(data.rsplit(":", 1)[1])
        if tid is None:
            return
        await render_ticket(q, context, tid)
        return

    if data.startswith("a:treply:"):
        tid = int(data.rsplit(":", 1)[1])
        t = get_ticket(tid)
        if not t or str(t["status"]) != "open":
            await answer(q, "این تیکت بسته است.", True)
            return
        set_action(aid, "ticket_reply", str(tid))
        await context.bot.send_message(
            aid,
            f"✍️ پاسخ تیکت #{tid} را بفرست؛ متن، عکس یا فایل.\n"
            "پاسخ به گفتگو اضافه می‌شود و کاربر دکمه «ادامه گفتگو» می‌گیرد.",
        )
        return

    if data.startswith("a:tq:"):
        parts = data.split(":")
        tid = to_int(parts[2]) if len(parts) > 2 else None
        t = get_ticket(tid) if tid is not None else None
        if not t:
            await answer(q, "تیکت پیدا نشد.", True)
            return
        if len(parts) == 3:
            await edit(
                q,
                f"⚡ <b>پاسخ سریع • تیکت #{tid}</b>\n\n"
                "یکی از پاسخ‌های آماده را انتخاب کن:",
                ticket_quick_reply_kb(int(t["id"]), aid),
            )
            return
        idx = to_int(parts[3])
        replies = ticket_quick_replies()
        if idx is None or not (0 <= idx < len(replies)):
            await answer(q, "پاسخ آماده معتبر نیست.", True)
            return
        label, body = replies[idx]
        if not await send_ticket_reply(context, int(t["id"]), actor=aid, text=body):
            await answer(q, "ارسال ناموفق بود.", True)
            return
        audit(aid, "ticket_quick_reply", f"{t['id']}:{label}")
        await answer(q, "✅ ارسال شد.")
        await render_ticket(q, context, int(t["id"]))
        return

    if data.startswith("a:tassign:"):
        tid = int(data.rsplit(":", 1)[1])
        status, row = claim_ticket(tid, aid)
        if status == "ok":
            audit(aid, "ticket_assign", str(tid))
            await answer(q, "به شما اختصاص یافت.")
            await render_ticket(q, context, tid)
            return
        if status == "mine":
            await answer(q, "این تیکت همین حالا مال شماست.")
            await render_ticket(q, context, tid)
            return
        if status == "taken" and row is not None:
            from ..notify import admin_actor_label

            who = admin_actor_label(int(row["assigned_to"]))
            await answer(q, f"این تیکت قبلاً توسط {who} گرفته شده است.", True)
            await render_ticket(q, context, tid)
            return
        await answer(q, "تیکت بسته است." if status == "closed" else "تیکت پیدا نشد.", True)
        return

    if data.startswith("a:tnote:"):
        tid = int(data.rsplit(":", 1)[1])
        t = get_ticket(tid)
        if not t:
            await answer(q, "تیکت پیدا نشد.", True)
            return
        set_action(aid, "ticket_note", str(tid))
        await context.bot.send_message(
            aid,
            f"🔒 یادداشت داخلی تیکت #{tid} را بفرست.\n"
            "کاربر این متن را نمی‌بیند؛ فقط تیم پشتیبانی.",
        )
        return

    if data.startswith("a:tclose:"):
        tid = int(data.rsplit(":", 1)[1])
        t = get_ticket(tid)
        if t and close_ticket(tid, aid):
            await resolve_admin_alerts(
                context, "ticket", tid,
                actor=aid,
                verdict=f"تیکت #{tid} بسته شد",
                extra=resolution_detail(
                    user=str(t["full_name"] or "—"), user_id=int(t["user_id"]),
                    category=ticket_category_text(t), priority=ticket_priority_text(t),
                ),
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🎫 مشاهده تیکت", callback_data=f"a:ticket:{tid}")
                ]]),
            )
            with db() as c:
                c.execute(
                    "INSERT INTO ticket_messages(ticket_id,sender_id,direction,kind,body,created_at) "
                    "VALUES(?,?,'note','text',?,?)",
                    (tid, aid, "تیکت توسط پشتیبانی بسته شد.", now()),
                )
            try:
                await context.bot.send_message(
                    int(t["user_id"]),
                    f"✅ <b>تیکت #{tid} بسته شد.</b>\n\n"
                    "اگر تجربه‌ات را ثبت کنی به بهتر شدن پشتیبانی کمک می‌کنی:",
                    parse_mode="HTML",
                    reply_markup=ticket_csat_kb(tid),
                )
            except TelegramError:
                pass
            audit(aid, "ticket_close", str(tid))
        await answer(q, "تیکت بسته شد.")
        await render_tickets(q, 0)
        return

    if data.startswith("a:treopen:"):
        tid = int(data.rsplit(":", 1)[1])
        t = get_ticket(tid)
        if not t:
            await answer(q, "تیکت پیدا نشد.", True)
            return
        if not reopen_ticket(tid):
            await answer(q, "این تیکت از قبل باز است.", True)
            return
        try:
            await context.bot.send_message(
                int(t["user_id"]),
                f"🔄 تیکت #{tid} دوباره باز شد؛ می‌توانید گفتگو را ادامه دهید.",
            )
        except TelegramError:
            pass
        audit(aid, "ticket_reopen", str(tid))
        await answer(q, "تیکت باز شد.")
        await render_ticket(q, context, tid)
        return

    if data == "a:bcsend":
        pending = load_broadcast_pending(aid)
        if not pending:
            await answer(q, "درخواست ارسال منقضی شده؛ دوباره از پیام همگانی شروع کن.", True)
            return
        if pending.get("scope") == "segment":
            ids = await run_in_thread(
                segment_user_ids, str(pending.get("segment") or "")
            )
            scope, segment = "segment", str(pending.get("segment") or "")
            title = segment_display_label(segment)
        else:
            ids = await run_in_thread(broadcast_recipient_ids)
            scope, segment = "all", ""
            title = "همه کاربران"
        clear_broadcast_pending(aid)
        if not ids:
            await answer(q, "کاربری برای ارسال پیدا نشد.", True)
            return
        job_id = start_broadcast_job(
            context.application, context.bot,
            actor_id=aid, kind=scope, label=segment,
            from_chat_id=int(pending["from_chat_id"]),
            message_id=int(pending["message_id"]),
            recipients=ids,
            status_chat_id=aid,
        )
        audit(aid, "broadcast_start", f"{job_id}:{scope}:{segment}:{len(ids)}")
        await answer(q, f"🚀 ارسال به {len(ids)} کاربر شروع شد.")
        await edit(
            q,
            f"🚀 <b>ارسال شروع شد</b>\n\n🎯 {esc(title)} • 👥 {len(ids)} کاربر\n"
            "گزارش زنده و دکمهٔ توقف در پیام بعدی می‌آید.",
            InlineKeyboardMarkup([[InlineKeyboardButton("🛡 پنل مدیریت", callback_data="a:panel")]])
        )
        return

    if data == "a:bctest":
        pending = load_broadcast_pending(aid)
        if not pending:
            await answer(q, "درخواست منقضی شده؛ دوباره پیام را بفرست.", True)
            return
        try:
            await context.bot.copy_message(
                chat_id=aid,
                from_chat_id=int(pending["from_chat_id"]),
                message_id=int(pending["message_id"]),
            )
        except TelegramError:
            await answer(q, "ارسال تست ناموفق بود.", True)
            return
        await answer(q, "🧪 پیش‌نمایش به خودت ارسال شد.")
        return

    if data == "a:bccancel":
        clear_broadcast_pending(aid)
        await answer(q, "لغو شد.")
        await edit(
            q,
            "❌ ارسال همگانی لغو شد.",
            InlineKeyboardMarkup([[InlineKeyboardButton("🛡 پنل مدیریت", callback_data="a:panel")]])
        )
        return

    if data.startswith("a:bcstop:"):
        jid = to_int(data.rsplit(":", 1)[1])
        if jid is None or not request_broadcast_cancel(jid):
            await answer(q, "ارسال فعالی برای توقف پیدا نشد.", True)
        else:
            await answer(q, "⏹ درخواست توقف ثبت شد؛ تا پایان پیام فعلی متوقف می‌شود.")
        return

    if data == "a:broadcast":
        set_action(aid, "broadcast")
        await edit(
            q,
            "📢 <b>پیام همگانی</b>\n\nپیام رو بفرست؛ متن، عکس، ویدیو یا فایل قابل قبوله.\n"
            "بعد از فرستادن پیام، کارت تأیید با تعداد گیرندگان و دکمهٔ تست نشان داده می‌شود؛ "
            "تا تأیید نکنی ارسالی انجام نمی‌شود.",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 پنل", callback_data="a:panel")]])
        )
        return

    if data == "a:teststock":
        count = test_stock_count()
        with db() as c:
            claimed = int(c.execute("SELECT COUNT(*) FROM test_claims").fetchone()[0])
        reviews_n = pending_test_review_count()

        await edit(
            q,
            "🧪 <b>مدیریت موجودی کانفیگ تست</b>\n\n"
            f"📦 موجودی آزاد: <b>{count}</b>\n"
            f"✅ تست صادرشده: <b>{claimed}</b>\n"
            f"🛡 در انتظار تأیید: <b>{reviews_n}</b>\n"
            "🔒 هر Telegram ID فقط یک تست می‌گیرد.\n\n"
            "برای اعمال محدودیت واقعی، حالت تحویل تست را روی 3X-UI بگذار.",
            InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    "👁 مشاهده کانفیگ‌های تست",
                    callback_data="a:testlist:0",
                    style="primary",
                )],
                [InlineKeyboardButton(
                    "➕ افزودن کانفیگ تست",
                    callback_data="a:teststock:add",
                    style="success",
                )],
                [InlineKeyboardButton(
                    f"🛡 درخواست‌های بررسی ({reviews_n})",
                    callback_data="a:testreviews:0",
                    style="primary",
                )],
                [InlineKeyboardButton(
                    "↩️ تنظیمات",
                    callback_data="a:settings",
                    style="danger",
                )],
            ])
        )
        return

    if data.startswith("a:testlist:"):
        page = int(data.rsplit(":", 1)[1])
        await render_test_items(q, page)
        return

    if data.startswith("a:testitem:"):
        _, _, siid, spage = data.split(":")
        await render_test_item(q, int(siid), int(spage))
        return

    if data.startswith("a:testdelone:"):
        _, _, siid, spage = data.split(":")
        iid, page = int(siid), int(spage)
        ok = delete_test_inventory_item(iid)
        if ok:
            audit(aid, "test_stock_delete_one", f"item={iid}")
            await answer(q, "کانفیگ تست حذف شد.")
        else:
            await answer(q, "این تست دیگر آزاد نیست یا قبلاً حذف شده.", True)
        await render_test_items(q, page)
        return

    if data == "a:teststock:add":
        set_action(aid, "test_stock_add")
        await context.bot.send_message(
            aid,
            "🧪 کانفیگ‌های تست را بفرست.\n"
            "هر کانفیگ در یک خط جدا باشد.\n\n"
            "ربات فقط کانفیگ را تحویل می‌دهد؛ برای اعمال محدودیت واقعی، حالت تحویل تست را روی 3X-UI بگذار."
        )
        return

    if data == "a:usericons":
        await render_user_icon_settings(q)
        return

    if data.startswith("a:usericon:"):
        slot = data.rsplit(":", 1)[1]
        if slot not in USER_MENU_ICON_SLOTS:
            await answer(q, "بخش نامعتبر است.", True)
            return
        set_action(aid, "user_icon_set", slot)
        await context.bot.send_message(
            aid,
            f"🎨 ایموجی جدید برای «{USER_MENU_ICON_SLOTS[slot][0]}» را بفرست.\n\n"
            "• یک ایموجی معمولی مثل 🔥\n"
            "• یا یک Custom Emoji پریمیوم واقعی\n\n"
            "فقط همان یک ایموجی را ارسال کن."
        )
        return

    if data == "a:usericonsreset":
        for slot in USER_MENU_ICON_SLOTS:
            set_setting(_user_icon_setting_key(slot), "")
        audit(aid, "user_icons_reset_all")
        await answer(q, "همه ایموجی‌های کاربر به پیش‌فرض برگشت.")
        await render_user_icon_settings(q)
        return

    if data == "a:pay":
        # Import the legacy single card once, so an upgraded shop keeps taking
        # card payments instead of silently losing its only card.
        ensure_legacy_card()
        await render_payments(q)
        return

    if data == "a:cards":
        await render_cards(q)
        return

    if data == "a:cardsadd":
        set_action(aid, "card_add")
        await context.bot.send_message(
            aid,
            "➕ <b>افزودن کارت پرداخت</b>\n\n"
            "شماره کارت، نام صاحب کارت و (اختیاری) نام بانک را در یک پیام بفرست:\n"
            "<code>6037 9911 2233 4455 | علی رضایی | بانک ملی</code>\n\n"
            "اولین کارت به‌صورت خودکار فعال می‌شود.",
            parse_mode="HTML",
        )
        return

    if data.startswith("a:card:"):
        await render_card(q, to_int(data.rsplit(":", 1)[1]))
        return

    if data.startswith("a:cardact:"):
        card_id = to_int(data.rsplit(":", 1)[1])
        if activate_card(card_id, actor=aid):
            await answer(q, "این کارت فعال شد.")
        else:
            await answer(q, "کارت پیدا نشد.", True)
        await render_card(q, card_id)
        return

    if data.startswith("a:cardshuffle:"):
        card_id = to_int(data.rsplit(":", 1)[1])
        card = get_card(card_id)
        if not card:
            await answer(q, "کارت پیدا نشد.", True)
            return
        enabled = not bool(card["in_shuffle"])
        if set_shuffle(card["id"], enabled, actor=aid):
            await answer(q, "به چرخش تصادفی اضافه شد." if enabled else "از چرخش تصادفی حذف شد.")
        else:
            await answer(q, "کارت پیدا نشد.", True)
        await render_card(q, card_id)
        return

    if data.startswith("a:carddel:"):
        await render_card_delete(q, to_int(data.rsplit(":", 1)[1]))
        return

    if data.startswith("a:carddelok:"):
        card_id = to_int(data.rsplit(":", 1)[1])
        card = get_card(card_id)
        if card and delete_card(card_id, actor=aid):
            await answer(q, "کارت حذف شد.")
        else:
            await answer(q, "کارت پیدا نشد.", True)
        await render_cards(q)
        return

    if data.startswith("a:cardedit:"):
        _, _, rest = data.partition("a:cardedit:")
        cid_raw, _, field = rest.partition(":")
        card = get_card(to_int(cid_raw) if cid_raw else None)
        if not card or field not in {"holder", "bank", "note"}:
            await answer(q, "کارت معتبر نیست.", True)
            return
        set_action(aid, "card_edit", f"{card['id']}:{field}")
        prompts = {
            "holder": "👤 نام صاحب کارت را بفرست.",
            "bank": "🏦 نام بانک را بفرست (خالی بفرست تا خودکار تشخیص داده شود).",
            "note": "📝 یادداشت این کارت را بفرست (مثلاً «کارت اصلی»).",
        }
        await context.bot.send_message(aid, prompts[field])
        return

    if data == "a:crypto":
        await render_crypto(q)
        return

    if data == "a:cryptotoggle":
        on = setting_on("crypto_enabled")
        set_setting("crypto_enabled", "0" if on else "1")
        crypto_pay.reset_state()
        audit(aid, "crypto_toggle", "off" if on else "on")
        await render_crypto(q)
        return

    if data == "a:cryptorate":
        set_action(aid, "crypto_rate")
        await context.bot.send_message(
            aid,
            "💱 قیمت هر تتر به تومان را بفرست.\nمثال: <code>95000</code>",
            parse_mode="HTML",
        )
        return

    if data == "a:cryptorefresh":
        ok, message = crypto_pay.refresh_rate()
        await answer(q, message, not ok)
        await render_crypto(q)
        return

    if data == "a:cryptottl":
        set_action(aid, "crypto_ttl")
        await context.bot.send_message(
            aid,
            f"⏳ مهلت پرداخت فاکتور کریپتو را به دقیقه بفرست "
            f"({crypto_pay.MIN_TTL_MINUTES} تا {crypto_pay.MAX_TTL_MINUTES}).",
        )
        return

    if data.startswith("a:cryptochain:"):
        key = data.rsplit(":", 1)[1]
        state = crypto_pay.toggle_chain(key)
        # The watcher caches its enabled-chain tuple; drop it so a toggle takes
        # effect on the next pass instead of at restart.
        crypto_pay.reset_state()
        audit(aid, "crypto_chain", f"{key}={'on' if state else 'off'}")
        await render_crypto(q)
        return

    if data.startswith("a:cryptoseed:"):
        key = data.rsplit(":", 1)[1]
        if not crypto_pay.chain_ready(key):
            await answer(q, "برای این شبکه xpub تنظیم نشده است.", True)
            return
        if not crypto_pay.chain_has_contract(key):
            await answer(q, "برای این شبکه قرارداد توکن تنظیم نشده است.", True)
            return
        set_action(aid, "crypto_seedpool", key)
        await context.bot.send_message(
            aid,
            f"📦 چند آدرس برای {crypto_pay.chain_label(key)} ساخته شود؟ (۱ تا ۱۰۰)",
        )
        return

    if data == "a:paywithdraw":
        await render_withdrawals(q)
        return

    if data.startswith("a:paywithdrawset:"):
        await render_withdraw_prompt(q, data.rsplit(":", 1)[1])
        return

    if data.startswith("a:payaddrs:"):
        parts = data.split(":")
        key = parts[2] if len(parts) > 2 else ""
        want_balance = len(parts) > 3 and parts[3] == "bal"
        if not want_balance:
            await render_chain_addresses(q, key)
            return
        await answer(q, "در حال بررسی موجودی…")
        # Only addresses that were actually leased can hold money, and each
        # TronGrid read must be paced, so this is deliberately a small set.
        addresses = [item["address"] for item in crypto_pay.withdrawable_addresses(key)]
        if not addresses:
            await answer(q, "هنوز هیچ آدرسی استفاده نشده است.", True)
            await render_chain_addresses(q, key)
            return
        # Chain reads are blocking HTTP; keep them off the event loop.
        balances, error = await asyncio.to_thread(
            crypto_pay.address_balances, key, addresses
        )
        await render_chain_addresses(
            q, key, balances=balances, error=error, checked=addresses
        )
        return

    if data == "a:settings":
        await render_settings(q)
        return

    if data == "a:referral":
        await render_referral_admin(q)
        return

    if data == "a:reftoggle":
        new_state = "0" if setting_on("referral_enabled") else "1"
        set_setting("referral_enabled", new_state)
        audit(aid, "referral_toggle", new_state)
        await render_referral_admin(q)
        return

    if data.startswith("a:refset:"):
        key = data.rsplit(":", 1)[1]
        if key == "milestonetoggle":
            new_state = "0" if setting_on("referral_milestone_enabled") else "1"
            set_setting("referral_milestone_enabled", new_state)
            audit(aid, "referral_milestone_toggle", new_state)
            await render_referral_admin(q)
            return
        prompts = {
            "percent": ("ref_percent", "💰 درصد کمیسیون معرف را بفرست (۰ تا ۱۰۰).\n"
                                      "فقط روی ورودی‌های جدید اثر دارد.\nمثال: <code>10</code>"),
            "maxinvites": ("ref_max_invites", "🎫 چند دعوت از هر معرف پورسانت بگیرد؟\n"
                                             "۰ = بدون سقف.\nمثال: <code>50</code>"),
            "bonus": ("ref_bonus", "🎉 سقف هدیه اولین خرید (تومان).\nمثال: <code>10000</code>"),
            "bonuspercent": ("ref_bonus_percent", "📊 هدیه چند درصد مبلغ خرید باشد؟ (۱۰۰ = همیشه تا سقف)\nمثال: <code>10</code>"),
            "milestonepercent": ("ref_milestone_percent", "🎟 درصد کد تخفیف جایزه مرحله‌ای.\nمثال: <code>10</code>"),
            "invites": ("ref_invites", "🎯 چند دعوت = یک جایزه؟ (۰ = این مسیر خاموش)\nمثال: <code>10</code>"),
            "buys": ("ref_buys", "🛒 چند خریدار = یک جایزه؟ (۰ = این مسیر خاموش)\nمثال: <code>3</code>"),
        }
        entry = prompts.get(key)
        if not entry:
            await answer(q, "گزینه پیدا نشد.", True)
            return
        action, prompt = entry
        set_action(aid, action)
        await edit(
            q,
            prompt,
            InlineKeyboardMarkup([[
                InlineKeyboardButton("🔙 برنامه دعوت", callback_data="a:referral")
            ]]),
        )
        return

    if data == "a:fj":
        await render_force_join(q)
        return

    if data == "a:test":
        await render_test_settings(q)
        return

    if data == "a:set:testreset":
        await render_test_reset_confirm(q)
        return

    if data == "a:set:testresetok":
        result = reset_all_test_claims()
        audit(aid, "test_claims_reset",
              f"claims={result['claims']};reviews={result['reviews']};flags={result['flags']}")
        await answer(q, "تست همه کاربران بازنشانی شد.")
        await render_test_settings(q)
        return

    if data == "a:set:testcat":
        await render_test_category_picker(q)
        return

    if data.startswith("a:set:testcat:"):
        cid = to_int(data.rsplit(":", 1)[1]) or 0
        if cid and not get_plan_category(cid):
            await answer(q, "دسته معتبر نیست.", True)
            return
        set_setting("test_category_id", str(cid if cid else 0))
        audit(aid, "setting", f"test_category_id={cid if cid else 0}")
        await render_test_category_picker(q)
        return

    if data.startswith("a:set:"):
        k = data.rsplit(":",1)[1]
        if k == "auto":
            set_setting("auto_delivery", "0" if setting_on("auto_delivery") else "1")
            await render_settings(q); return
        if k == "maint":
            set_setting("maintenance", "0" if setting_on("maintenance") else "1")
            await render_settings(q); return
        if k == "jointoggle":
            set_setting("force_join_enabled", "0" if setting_on("force_join_enabled") else "1")
            invalidate()
            await render_force_join(q); return
        if k == "testtoggle":
            set_setting("test_enabled", "0" if setting_on("test_enabled") else "1")
            await render_test_settings(q); return
        if k == "testmode":
            cur = str(setting("test_mode", "inventory") or "inventory").lower()
            set_setting("test_mode", "inventory" if cur == "xui" else "xui")
            await render_test_settings(q); return
        if k == "joincheck":
            rows = await validate_channels(context.bot)
            await edit(q, validate_report(rows), InlineKeyboardMarkup([
                [InlineKeyboardButton("🔄 بررسی مجدد", callback_data="a:set:joincheck")],
                [InlineKeyboardButton("🔙 تنظیمات", callback_data="a:settings")],
            ]))
            return
        mapping = {
            "shop":"shop_name",
            "support":"support_username", "welcome":"welcome_text",
            "joinchannel":"force_join_channel",
            "testinbounds":"test_xui_inbound_ids", "testtraffic":"test_xui_traffic_gb",
            "testdays":"test_xui_days", "testip":"test_xui_ip_limit",
            "teststock":"test_stock_input",
            "unpaidhours":"unpaid_order_expiry_hours",
            "testlow":"test_low_stock_threshold",
            "lostdays":"lost_customer_days",
            "vipmin":"vip_min_purchases",
        }
        if k in mapping:
            set_action(aid, "setting", mapping[k])
            prompts = {
                "unpaidhours": "♻️ چند ساعت بعد سفارش بدون فیش لغو شود؟ ۰ یعنی خاموش.",
                "testlow": "🚨 وقتی موجودی تست به چند عدد رسید هشدار بدهم؟",
                "lostdays": "💤 مشتری بعد از چند روز بدون خرید، از‌دست‌رفته حساب شود؟",
                "vipmin": "👑 حداقل چند خرید موفق برای سطح VIP؟",
                "testinbounds": "🛰 Inbound IDهای اکانت تست را بفرست (مثل <code>2,3</code>).",
                "testtraffic": (
                    "📊 حجم اکانت تست (۱ GB = ۱۰۲۴ MB).\n"
                    "مثال: <code>100M</code> برای ۱۰۰ مگابایت، "
                    "<code>0.5</code> برای ۵۱۲ مگابایت، <code>0</code> = نامحدود."
                ),
                "testdays": "📅 مدت اکانت تست به روز (مثلاً ۱ یا ۳).",
                "testip": "📱 محدودیت IP اکانت تست (۰ = بدون محدودیت).",
                "teststock": "⚡ کانفیگ‌های تست را بفرست؛ هر خط یک کانفیگ.",
                "joinchannel": (
                    "📣 آیدی یا لینک کانال(ها) را بفرست.\n"
                    "برای چند کانال، با کاما یا خط جدید جدا کن:\n"
                    "<code>@chan1, @chan2</code>\n\n"
                    "⚠️ ربات باید در <b>همه‌ی</b> کانال‌ها <b>ادمین</b> باشد تا بررسی عضویت کار کند."
                ),
            }
            await context.bot.send_message(
                aid,
                prompts.get(k, "⚙️ مقدار جدید رو بفرست."),
                parse_mode="HTML",
            )
        return

    if data == "a:backup":
        await backup_db(context, actor=aid)
        return

def atomic_approve_order(oid: int) -> bool:
    with db() as c:
        paid_at = now()
        cur = c.execute(
            "UPDATE orders SET status=?,updated_at=?,approved_at=?,purchased_at=COALESCE(purchased_at,?),"
            "time_source=COALESCE(time_source,'server-tehran') "
            "WHERE id=? AND status=? AND receipt_file_id IS NOT NULL",
            (APPROVED, paid_at, paid_at, paid_at, oid, AWAIT_ADMIN)
        )
        return cur.rowcount == 1

def atomic_reject_order(oid: int, reason: str) -> bool:
    with db() as c:
        cur = c.execute(
            "UPDATE orders SET status=?,updated_at=?,rejection_reason=? "
            "WHERE id=? AND status=?",
            (REJECTED, now(), reason, oid, AWAIT_ADMIN)
        )
        return cur.rowcount == 1

async def approve(q, context, oid: int):
    if not await _approve_core(q, context, oid):
        return
    try:
        await q.edit_message_reply_markup(reply_markup=None)
    except TelegramError:
        pass

    delivered = await fulfill_approved_order(context, oid, actor="admin")
    o = get_order(oid)
    if delivered:
        await context.bot.send_message(
            q.from_user.id,
            f"🎉 سفارش #{oid} تأیید و تحویل شد.",
            reply_markup=admin_kb(q.from_user.id)
        )
        return

    try:
        await context.bot.send_message(
            int(o["user_id"]),
            f"✅ <b>پرداخت سفارش #{oid} تأیید شد.</b>\nسفارش آماده تحویله.",
            parse_mode="HTML"
        )
    except TelegramError:
        pass


async def _approve_core(q, context, oid: int):
    """Validate + atomically approve + retire admin cards. Returns True on success."""
    o = get_order(oid)
    if not o or o["status"] != AWAIT_ADMIN or not o["receipt_file_id"]:
        await answer(
            q,
            stale_alert_text("receipt", oid) or "سفارش قابل تأیید نیست یا قبلاً بررسی شده.",
            True,
        )
        return False
    if not atomic_approve_order(oid):
        await answer(q, "سفارش هم‌زمان تغییر کرده؛ دوباره بازش کن.", True)
        return False
    audit(q.from_user.id, "approve", str(oid))
    await resolve_admin_alerts(
        context, "receipt", oid,
        actor=q.from_user.id,
        verdict=f"سفارش #{oid} تأیید شد",
    )
    return True

async def reject(context, oid: int, reason: str, actor: Optional[int] = None):
    o = get_order(oid)
    if not o or o["status"] != AWAIT_ADMIN:
        return
    if not atomic_reject_order(oid, reason):
        return
    audit(actor, "reject", f"{oid}:{reason}")
    if actor:
        admin_undo_push(actor, "reject", oid, reason[:200])
    await resolve_admin_alerts(
        context, "receipt", oid,
        actor=actor,
        verdict=f"سفارش #{oid} رد شد",
        extra=resolution_detail(reason=reason),
    )
    try:
        await context.bot.send_message(
            o["user_id"],
            f"❌ <b>پرداخت سفارش #{oid} تأیید نشد.</b>\n\nدلیل: {esc(reason)}",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📸 ارسال فیش جدید", callback_data=f"u:receipt:{oid}")],
                [InlineKeyboardButton("🎫 پشتیبانی", callback_data="u:support")],
            ])
        )
    except TelegramError: pass

