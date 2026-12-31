# -*- coding: utf-8 -*-
"""Admin rendering, exports, list views, and broadcast helpers."""

import asyncio
import json
import time

from ..config import *
from ..utils import *
from ..storage import *
from ..roles import (
    ROLE_ADMIN, ROLE_SUPPORT, ROLE_BADGES, ROLE_LABELS, can_see, role_label,
)
from ..ui import *
from ..services import *
from ..ui import _user_icon_preview
from ..payments import crypto as crypto_pay
from ..payments.cards import format_card, get_card, list_cards
from ..payments.cards import summary_line as card_summary_line
from .. import wheel as wheelmod

async def render_user_icon_settings(q):
    rows = []
    for slot, meta in USER_MENU_ICON_SLOTS.items():
        rows.append([
            InlineKeyboardButton(
                f"{_user_icon_preview(slot)} {meta[0]}",
                callback_data=f"a:usericon:{slot}"
            )
        ])
    rows.append([
        InlineKeyboardButton("♻️ بازگشت همه به پیش‌فرض", callback_data="a:usericonsreset")
    ])
    rows.append([InlineKeyboardButton("↩️ تنظیمات", callback_data="a:settings")])

    await edit(
        q,
        "🎨 <b>ویرایش ایموجی‌های منوی کاربر</b>\n\n"
        "هر گزینه را جداگانه انتخاب کن و فقط ایموجی همان بخش را تغییر بده.\n"
        "می‌توانی یک ایموجی معمولی یا یک Custom Emoji پریمیوم واقعی بفرستی.\n\n"
        "این تنظیم فقط ظاهر بخش کاربر را تغییر می‌دهد؛ پنل ادمین دست‌نخورده است.",
        InlineKeyboardMarkup(rows)
    )


def _inbox_receipt_rows(items, page):
    """Rows + text for the pending-receipt section of the work inbox."""
    rows = []
    lines = []
    for o in items:
        name = str(o["full_name"] or "")[:20]
        lines.append(
            f"🧾 #{o['id']} • {esc(name)} • {money(o['final_amount'])}"
        )
        rows.append([
            InlineKeyboardButton(
                f"✅ تأیید #{o['id']}",
                callback_data=f"a:inboxappr:{o['id']}:{page}",
                style="success",
            ),
            InlineKeyboardButton("❌ رد", callback_data=f"a:reject:{o['id']}", style="danger"),
            InlineKeyboardButton("👤", callback_data=f"a:user:{o['user_id']}"),
        ])
    return rows, lines


async def render_inbox(q, page: int = 0):
    """Today's-work inbox: pending receipts with inline approve."""
    n = notification_counts()
    ds = list_orders(AWAIT_ADMIN, page)
    items = ds[:PAGE_SIZE]
    if page and not items and page > 0:
        page = max(0, page - 1)
        ds = list_orders(AWAIT_ADMIN, page)
        items = ds[:PAGE_SIZE]

    header = (
        "📥 <b>کارهای امروز</b>\n\n"
        f"🧾 فیش در انتظار: <b>{n['pending_receipts']}</b>\n"
        f"💳 شارژ کیف پول: <b>{n['wallet_topups']}</b>\n"
        f"🛡 بررسی تست: <b>{n['test_reviews']}</b>\n"
        f"🎫 تیکت باز: <b>{n['tickets']}</b>\n"
        f"🚨 کاربران Flag: <b>{n['flagged']}</b>"
    )

    rows = []
    body = header
    if not items:
        body += "\n\n✅ موردی در انتظار نیست."
        rows.append([
            InlineKeyboardButton("🧾 همه فیش‌ها", callback_data="a:pending:0"),
            InlineKeyboardButton("💳 شارژها", callback_data="a:wtopups:0"),
        ])
    else:
        total_pages = page_total_pages(count_orders(AWAIT_ADMIN), PAGE_SIZE)
        body += "\n\n" + page_header(page, total_pages, "<b>🧾 فیش‌های در انتظار تأیید:</b>")
        item_rows, lines = _inbox_receipt_rows(items, page)
        body += "\n".join(lines)
        rows.extend(item_rows)
        rows.extend(page_nav_buttons(page, total_pages, lambda p: f"a:inbox:{p}"))
        rows.append([
            InlineKeyboardButton("🧾 همه فیش‌ها", callback_data="a:pending:0"),
            InlineKeyboardButton("💳 شارژها", callback_data="a:wtopups:0"),
            InlineKeyboardButton("🛡 تست‌ها", callback_data="a:testreviews:0"),
        ])
    rows.append([
        InlineKeyboardButton("🧺 انتخاب گروهی", callback_data="a:batch"),
        InlineKeyboardButton("↩️ بازگردانی", callback_data="a:undo"),
    ])
    rows.append([
        InlineKeyboardButton("🔔 اعلان‌ها", callback_data="a:notifications"),
        InlineKeyboardButton("🔙 پنل", callback_data="a:panel"),
    ])
    await edit(q, body, InlineKeyboardMarkup(rows))

async def render_undo(q, admin_id: int):
    """Recent reversible actions for this admin (undo window)."""
    rows_data = admin_undo_recent(admin_id)
    labels = {
        "reject": "❌ رد سفارش",
        "block": "⛔ تغییر مسدودی کاربر",
        "role": "🛡 تغییر نقش مدیریتی",
    }
    rows = []
    for r in rows_data:
        kind = str(r["kind"])
        entity = int(r["entity"])
        label = labels.get(kind, kind)
        rows.append([
            InlineKeyboardButton(
                f"↩️ بازگردانی: {label} #{entity}",
                callback_data=f"a:undook:{r['id']}",
            )
        ])
    rows.append([InlineKeyboardButton("🔙 پنل", callback_data="a:panel")])
    if not rows_data:
        body = (
            "↩️ <b>بازگردانی</b>\n\n"
            "در ۵ دقیقهٔ اخیر عملیاتی برای بازگردانی ثبت نشده."
        )
    else:
        body = (
            "↩️ <b>بازگردانی</b>\n\n"
            "آخرین عملیات‌های قابل بازگردانی شما (تا ۵ دقیقه):\n"
            "روی مورد بزن تا به حالت قبل برگردد."
        )
    await edit(q, body, InlineKeyboardMarkup(rows))


async def render_batch(q, admin_id: int, page: int = 0):
    """Batch selection over pending receipts: toggle rows, then approve/reject."""
    ds = list_orders(AWAIT_ADMIN, page)
    items = ds[:PAGE_SIZE]
    selected = set(batch_selection(admin_id))
    if not items and page > 0:
        page = max(0, page - 1)
        ds = list_orders(AWAIT_ADMIN, page)
        items = ds[:PAGE_SIZE]

    if not items:
        await edit(
            q,
            "🧺 <b>انتخاب گروهی فیش‌ها</b>\n\n✅ فیش در انتظاری وجود ندارد.",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 پنل", callback_data="a:panel")]
            ]),
        )
        return

    rows = []
    lines = ["🧺 <b>انتخاب گروهی فیش‌ها</b>\n"]
    for o in items:
        oid = int(o["id"])
        mark = "✅" if oid in selected else "⬜"
        name = str(o["full_name"] or "")[:20]
        lines.append(f"{mark} #{oid} • {esc(name)} • {money(o['final_amount'])}")
        rows.append([InlineKeyboardButton(
            f"{mark} #{oid} • {esc(name)}",
            callback_data=f"a:batchsel:{oid}",
        )])

    total_pages = page_total_pages(count_orders(AWAIT_ADMIN), PAGE_SIZE)
    rows.extend(page_nav_buttons(page, total_pages, lambda p: f"a:batchpage:{p}"))

    if selected:
        rows.append([
            InlineKeyboardButton(
                f"✅ تأیید {len(selected)} مورد",
                callback_data="a:batchdo:approve",
                style="success",
            ),
            InlineKeyboardButton(
                f"❌ رد {len(selected)} مورد",
                callback_data="a:batchdo:reject",
                style="danger",
            ),
        ])
        rows.append([InlineKeyboardButton("🧹 پاک کردن انتخاب", callback_data="a:batchclear")])
    rows.append([InlineKeyboardButton("🔙 پنل", callback_data="a:panel")])
    await edit(q, "\n".join(lines), InlineKeyboardMarkup(rows))


async def render_wallet_topups(q, page: int):
    ds = pending_wallet_topups(page)
    items = ds[:10]
    if not items:
        await edit(q, "💳 <b>شارژهای کیف پول</b>\n\nموردی در انتظار نیست.", InlineKeyboardMarkup([[InlineKeyboardButton("↩️ کیف پول‌ها", callback_data="a:wallets")]]))
        return
    rows = []
    for t in items:
        rows.append([
            InlineKeyboardButton(
                f"💳 #{t['id']} • {t['full_name']} • {money(t['amount'])}",
                callback_data=f"a:wtopup:{t['id']}"
            ),
            InlineKeyboardButton("✅", callback_data=f"a:wapprove:{t['id']}:{page}", style="success"),
            InlineKeyboardButton("❌", callback_data=f"a:wreject:{t['id']}:{page}", style="danger"),
        ])
    total_pages = page_total_pages(count_pending_wallet_topups(), 10)
    rows.extend(page_nav_buttons(page, total_pages, lambda p: f"a:wtopups:{p}"))
    rows.append([InlineKeyboardButton("↩️ کیف پول‌ها", callback_data="a:wallets")])
    await edit(q, page_header(page, total_pages, "💳 <b>شارژهای منتظر تأیید</b>"), InlineKeyboardMarkup(rows))

async def render_fraud_users(q, page: int):
    ds = fraud_candidates(page)
    items = ds[:10]
    if not items:
        await edit(q, "🛡 <b>کاربران مشکوک</b>\n\nموردی با معیارهای فعلی پیدا نشد.", InlineKeyboardMarkup([[InlineKeyboardButton("↩️ ضدتقلب", callback_data="a:fraud")]]))
        return
    rows = []
    lines = ["🛡 <b>کاربران نیازمند توجه</b>\n"]
    for r in items:
        flags = []
        if r["test_review_required"]: flags.append("تست Flag")
        if r["pending_test"]: flags.append("تست منتظر")
        if int(r["cancelled7"] or 0) >= 3: flags.append(f"لغو۷روز:{r['cancelled7']}")
        if int(r["refs"] or 0) >= 15: flags.append(f"دعوت:{r['refs']}")
        lines.append(f"\n👤 {esc(r['full_name'])} • <code>{r['user_id']}</code>\n⚠️ {esc('، '.join(flags) or 'بررسی دستی')}")
        rows.append([InlineKeyboardButton(f"👤 {r['full_name']}", callback_data=f"a:user:{r['user_id']}")])
    total_pages = page_total_pages(count_fraud_candidates(), 10)
    rows.extend(page_nav_buttons(page, total_pages, lambda p: f"a:fraudusers:{p}"))
    rows.append([InlineKeyboardButton("↩️ ضدتقلب", callback_data="a:fraud")])
    await edit(q, page_header(page, total_pages) + "\n".join(lines), InlineKeyboardMarkup(rows))

async def render_segments(q):
    kinds = [
        ("buyers", "✅ خریداران"), ("no_purchase", "🌱 بدون خرید"),
        ("active", "💎 سرویس فعال"), ("expiring3", "⏳ انقضا ۳ روز"),
        ("vip", "👑 VIP"), ("loyal", "❤️ وفادار"),
        ("lost", "💤 از‌دست‌رفته"), ("suspicious", "🚨 مشکوک"),
    ]
    rows=[]
    lines=["👑 <b>مدیریت سگمنت مشتری‌ها</b>\n"]
    for kind,label in kinds:
        n=len(segment_user_ids(kind))
        lines.append(f"{label}: <b>{n}</b>")
        rows.append([InlineKeyboardButton(f"{label} • {n}", callback_data=f"a:segmentlist:{kind}:0")])
    rows.append([InlineKeyboardButton("🎯 پیام هدفمند", callback_data="a:target")])
    rows.append([InlineKeyboardButton("🔙 پنل", callback_data="a:panel")])
    await edit(q, "\n".join(lines), InlineKeyboardMarkup(rows))

async def render_segment_users(q, kind: str, page: int):
    ds = segment_rows(kind, page)
    items=ds[:10]
    rows=[[InlineKeyboardButton(f"👤 {r['full_name']} • {r['user_id']}", callback_data=f"a:user:{r['user_id']}")] for r in items]
    total = len(segment_user_ids(kind))
    total_pages = page_total_pages(total, 10)
    rows.extend(page_nav_buttons(page, total_pages, lambda p: f"a:segmentlist:{kind}:{p}"))
    rows.append([InlineKeyboardButton("↩️ سگمنت‌ها", callback_data="a:segments")])
    count_line = f"📍 کل: <b>{total}</b>"
    await edit(
        q,
        page_header(page, total_pages, f"👥 <b>لیست سگمنت {esc(kind)}</b>")
        + count_line,
        InlineKeyboardMarkup(rows),
    )


def _csv_safe(value):
    """Prevent spreadsheet formula execution from user-controlled CSV cells."""
    if isinstance(value, str) and value[:1] in {"=", "+", "-", "@"}:
        return "'" + value
    return value


def _csv_row(writer, values):
    writer.writerow([_csv_safe(v) for v in values])

def _write_csv_file(kind: str) -> str:
    """Build the export next to the OS tempdir (blocking; run in a thread)."""
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8-sig", newline="", suffix=f"_{kind}.csv", delete=False) as f:
        tmp = f.name
        w = csv.writer(f)
        with db() as c:
            if kind=="users":
                w.writerow(["user_id","username","full_name","wallet_balance","created_at","last_seen"])
                for r in c.execute("SELECT user_id,username,full_name,wallet_balance,created_at,last_seen FROM users ORDER BY user_id"):
                    _csv_row(w, list(r))
            elif kind=="orders":
                w.writerow(["id","user_id","username","full_name","plan","base","discount","final","status","purchased_at","expires_at","completed_at","is_gift"])
                for r in c.execute(
                    "SELECT o.id,o.user_id,u.username,u.full_name,o.plan_title,o.base_amount,"
                    "o.discount_amount,o.final_amount,o.status,o.purchased_at,o.expires_at,"
                    "o.completed_at,o.is_gift FROM orders o JOIN users u ON u.user_id=o.user_id "
                    "ORDER BY o.id"
                ):
                    _csv_row(w, list(r))
            elif kind=="deliveries":
                w.writerow(["order_id","user_id","plan","config","completed_at"])
                for r in c.execute("SELECT id,user_id,plan_title,delivered_config,completed_at FROM orders WHERE delivered_config IS NOT NULL ORDER BY id"):
                    _csv_row(w, list(r))
            elif kind=="inventory":
                w.writerow(["id","plan_id","config","status","order_id","created_at","used_at"])
                for r in c.execute("SELECT id,plan_id,config_text,status,order_id,created_at,used_at FROM inventory ORDER BY id"):
                    _csv_row(w, list(r))
            elif kind=="wallet":
                w.writerow(["id","user_id","amount","type","reference_type","reference_id","note","created_at"])
                for r in c.execute("SELECT id,user_id,amount,tx_type,reference_type,reference_id,note,created_at FROM wallet_transactions ORDER BY id"):
                    _csv_row(w, list(r))
            else:
                w.writerow(["unsupported"])
    return tmp


async def export_csv(context, kind: str, actor: Optional[int] = None):
    tmp = None
    try:
        tmp = await run_in_thread(_write_csv_file, kind)
        with open(tmp, "rb") as fh:
            await context.bot.send_document(
                actor or ADMIN_USER_ID, fh,
                filename=f"zankode_{kind}_{iran_now().strftime('%Y%m%d_%H%M')}.csv",
                protect_content=PROTECT_CONTENT,
            )
        audit(actor, "csv_export", kind)
    finally:
        if tmp:
            try: os.remove(tmp)
            except OSError: pass

def _retry_after_seconds(exc: RetryAfter) -> float:
    value = getattr(exc, "retry_after", 1)
    if hasattr(value, "total_seconds"):
        try:
            return max(1.0, float(value.total_seconds()))
        except Exception:
            return 1.0
    try:
        return max(1.0, float(value))
    except Exception:
        return 1.0

BROADCAST_DELAY_SECONDS = 0.05
BROADCAST_PROGRESS_EVERY = 25
BROADCAST_PERSIST_EVERY = 10
BROADCAST_CANCEL_CHECK_EVERY = 10
BROADCAST_PENDING_TTL_SECONDS = 30 * 60
_DEAD_CHAT_HINTS = (
    "chat not found", "user is deactivated", "user not found",
    "bot was blocked", "blocked by the user", "peer_id_invalid",
    "user_not_participant", "forbidden",
)
_SEGMENT_LABELS = {
    "all": "همه کاربران",
    "buyers": "همه خریداران",
    "no_purchase": "بدون خرید",
    "active": "سرویس فعال",
    "expiring3": "انقضا ۳ روز",
    "vip": "VIP",
    "loyal": "وفادار",
    "lost": "از‌دست‌رفته",
    "suspicious": "مشکوک",
}


def segment_display_label(segment: str) -> str:
    s = str(segment or "")
    if s.startswith("plan_"):
        pid = to_int(s[5:])
        p = get_plan(pid) if pid else None
        return f"پلن {p['display_title'] or p['title']}" if p else s
    return _SEGMENT_LABELS.get(s, s or "—")


def create_broadcast_pending(aid: int, *, scope: str, segment: str,
                             from_chat_id: int, message_id: int, count: int) -> dict:
    payload = {
        "scope": scope,
        "segment": segment or "",
        "from_chat_id": int(from_chat_id),
        "message_id": int(message_id),
        "count": int(count),
        "created_ts": time.time(),
    }
    set_setting(f"broadcast_pending_{int(aid)}", json.dumps(payload))
    return payload


def load_broadcast_pending(aid: int) -> Optional[dict]:
    raw = setting(f"broadcast_pending_{int(aid)}", "")
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except Exception:
        return None
    if time.time() - float(data.get("created_ts") or 0) > BROADCAST_PENDING_TTL_SECONDS:
        clear_broadcast_pending(aid)
        return None
    return data if isinstance(data, dict) else None


def clear_broadcast_pending(aid: int) -> None:
    set_setting(f"broadcast_pending_{int(aid)}", "")


def broadcast_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ ارسال به گیرندگان", callback_data="a:bcsend", style="success")],
        [InlineKeyboardButton("🧪 ارسال تست به خودم", callback_data="a:bctest", style="primary")],
        [InlineKeyboardButton("❌ انصراف", callback_data="a:bccancel", style="danger")],
    ])


def _is_dead_chat_error(exc) -> bool:
    text = str(exc).lower()
    return any(hint in text for hint in _DEAD_CHAT_HINTS)


async def deliver_broadcast_copy(
    bot, *, chat_id: int, from_chat_id: int, message_id: int, max_attempts: int = 3
) -> str:
    """One broadcast copy classified as ok / dead / bad / flood / transient.

    `dead` means Telegram says the chat is gone (blocked bot, deactivated, chat
    not found); those users are flagged so later broadcasts skip them.
    """
    for attempt in range(max_attempts):
        try:
            await bot.copy_message(
                chat_id=chat_id,
                from_chat_id=from_chat_id,
                message_id=message_id,
            )
            return "ok"
        except RetryAfter as exc:
            if attempt >= max_attempts - 1:
                return "flood"
            await asyncio.sleep(min(60.0, _retry_after_seconds(exc) + 0.5))
        except Forbidden:
            return "dead"
        except BadRequest as exc:
            return "dead" if _is_dead_chat_error(exc) else "bad"
        except NetworkError:
            if attempt >= max_attempts - 1:
                return "transient"
            await asyncio.sleep(1.0 + attempt)
        except TelegramError:
            if attempt >= max_attempts - 1:
                return "transient"
            await asyncio.sleep(0.75 + attempt)
    return "transient"


async def copy_message_with_retry(
    bot,
    *,
    chat_id: int,
    from_chat_id: int,
    message_id: int,
) -> bool:
    """Boolean wrapper kept for callers that only need success/failure."""
    return await deliver_broadcast_copy(
        bot, chat_id=chat_id, from_chat_id=from_chat_id, message_id=message_id
    ) == "ok"


def _broadcast_lock(context) -> asyncio.Lock:
    app = getattr(context, "application", context)
    bot_data = app.bot_data
    lock = bot_data.get("broadcast_lock")
    if lock is None:
        lock = asyncio.Lock()
        bot_data["broadcast_lock"] = lock
    return lock


def _broadcast_title(job) -> str:
    if str(job["kind"] or "") == "segment":
        return segment_display_label(str(job["label"] or ""))
    return "همه کاربران"


def _broadcast_progress_text(job, cursor: int, total: int, sent: int,
                             blocked: int, failed: int, *,
                             final_status: str = "") -> str:
    title = esc(_broadcast_title(job))
    if final_status == "cancelled":
        return (
            "⏹ <b>ارسال متوقف شد</b>\n"
            f"🎯 گیرندگان: <b>{title}</b>\n"
            f"📊 پیشرفت: <b>{cursor}</b> از <b>{total}</b>\n"
            f"✅ موفق: <b>{sent}</b>\n"
            f"⛔ بلاک/حذف‌شده: <b>{blocked}</b>\n"
            f"❌ ناموفق: <b>{failed}</b>"
        )
    if final_status == "done":
        return (
            "✅ <b>تمام شد.</b>\n"
            f"🎯 گیرندگان: <b>{title}</b>\n"
            f"📊 پیشرفت: <b>{cursor}</b> از <b>{total}</b>\n"
            f"✅ موفق: <b>{sent}</b>\n"
            f"⛔ بلاک/حذف‌شده: <b>{blocked}</b> (از ارسال‌های بعدی حذف شدند)\n"
            f"❌ ناموفق: <b>{failed}</b>"
        )
    if final_status == "failed":
        return (
            "⚠️ <b>ارسال ناتمام ماند</b>\n"
            f"🎯 گیرندگان: <b>{title}</b>\n"
            f"📊 پیشرفت: <b>{cursor}</b> از <b>{total}</b>\n"
            f"✅ موفق: <b>{sent}</b> • ⛔ {blocked} • ❌ {failed}"
        )
    return (
        f"📢 <b>ارسال {title}</b>\n"
        f"📊 پیشرفت: <b>{cursor}</b> از <b>{total}</b>\n"
        f"✅ {sent} • ⛔ {blocked} • ❌ {failed}"
    )


async def run_broadcast_job(bot, application, job_id: int) -> None:
    """Drive one persistent broadcast job; safe to resume after a restart.

    Progress (cursor + counters) is stored in `broadcast_jobs`; dead chats are
    flagged `is_blocked=1` so they never fail again; cancellation is checked
    through the job row, so the job can be stopped from any admin message.
    """
    async with _broadcast_lock(application):
        job = get_broadcast_job(job_id)
        if not job or str(job["status"] or "") not in ("running", "cancelling"):
            return
        try:
            recipients = json.loads(str(job["recipients"] or "[]"))
            recipients = [int(x) for x in recipients]
        except Exception:
            recipients = []
        total = len(recipients)
        cursor = int(job["cursor"] or 0)
        sent = int(job["sent"] or 0)
        blocked = int(job["blocked"] or 0)
        failed = int(job["failed"] or 0)
        status_chat = job["status_chat_id"]
        status_msg = job["status_message_id"]
        from_chat_id = int(job["from_chat_id"])
        message_id = int(job["message_id"])

        if status_chat and not status_msg:
            try:
                sent_msg = await bot.send_message(
                    int(status_chat),
                    _broadcast_progress_text(job, cursor, total, sent, blocked, failed),
                    parse_mode="HTML",
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("⏹ توقف ارسال", callback_data=f"a:bcstop:{job_id}")
                    ]]),
                )
                status_msg = getattr(sent_msg, "message_id", None)
                if status_msg:
                    set_broadcast_job_status_message(job_id, int(status_msg))
            except TelegramError:
                log.warning("broadcast job %s: could not send status message", job_id)

        dead_batch: list[int] = []
        last_edit = 0.0
        cancelled = str(job["status"] or "") == "cancelling"
        try:
            for index in range(cursor, total):
                if not cancelled and (index - cursor) % BROADCAST_CANCEL_CHECK_EVERY == 0:
                    if broadcast_job_status(job_id) == "cancelling":
                        cancelled = True
                        break
                outcome = await deliver_broadcast_copy(
                    bot, chat_id=int(recipients[index]),
                    from_chat_id=from_chat_id, message_id=message_id,
                )
                if outcome == "ok":
                    sent += 1
                elif outcome == "dead":
                    blocked += 1
                    dead_batch.append(int(recipients[index]))
                    if len(dead_batch) >= 20:
                        flag_users_blocked(dead_batch)
                        dead_batch.clear()
                else:
                    failed += 1
                cursor = index + 1

                if cursor % BROADCAST_PERSIST_EVERY == 0:
                    update_broadcast_job_progress(job_id, cursor, sent, blocked, failed)

                now_mono = time.monotonic()
                if (
                    status_chat and status_msg
                    and (cursor % BROADCAST_PROGRESS_EVERY == 0 or now_mono - last_edit >= 4.0)
                ):
                    last_edit = now_mono
                    try:
                        await bot.edit_message_text(
                            chat_id=int(status_chat), message_id=int(status_msg),
                            text=_broadcast_progress_text(job, cursor, total, sent, blocked, failed),
                            parse_mode="HTML",
                            reply_markup=InlineKeyboardMarkup([[
                                InlineKeyboardButton("⏹ توقف ارسال", callback_data=f"a:bcstop:{job_id}")
                            ]]),
                        )
                    except TelegramError:
                        pass
                await asyncio.sleep(BROADCAST_DELAY_SECONDS)

            if dead_batch:
                flag_users_blocked(dead_batch)
            if broadcast_job_status(job_id) == "cancelling":
                cancelled = True
            final_status = "cancelled" if cancelled else "done"
            update_broadcast_job_progress(job_id, cursor, sent, blocked, failed)
            finish_broadcast_job(job_id, final_status)
            audit(job["actor_id"], "broadcast",
                  f"{job['kind']}:{job['label']}:{sent}/{blocked}/{failed}:{final_status}")
            if status_chat and status_msg:
                try:
                    await bot.edit_message_text(
                        chat_id=int(status_chat), message_id=int(status_msg),
                        text=_broadcast_progress_text(
                            job, cursor, total, sent, blocked, failed,
                            final_status=final_status,
                        ),
                        parse_mode="HTML",
                        reply_markup=admin_kb(int(job["actor_id"])) if job["actor_id"] else None,
                    )
                except TelegramError:
                    pass
        except asyncio.CancelledError:
            update_broadcast_job_progress(job_id, cursor, sent, blocked, failed)
            raise
        except Exception as exc:
            log.exception("broadcast job %s failed", job_id)
            update_broadcast_job_progress(job_id, cursor, sent, blocked, failed)
            finish_broadcast_job(job_id, "failed", str(exc)[:500])
            if status_chat and status_msg:
                try:
                    await bot.edit_message_text(
                        chat_id=int(status_chat), message_id=int(status_msg),
                        text=_broadcast_progress_text(
                            job, cursor, total, sent, blocked, failed,
                            final_status="failed",
                        ),
                        parse_mode="HTML",
                    )
                except TelegramError:
                    pass


def start_broadcast_job(
    application, bot, *, actor_id: int, kind: str, label: str,
    from_chat_id: int, message_id: int, recipients: list[int],
    status_chat_id: Optional[int] = None,
) -> int:
    """Persist a broadcast job and run it in the background."""
    job_id = create_broadcast_job(
        actor_id, kind, label, from_chat_id, message_id, recipients,
        status_chat_id=status_chat_id if status_chat_id is not None else actor_id,
    )
    application.create_task(
        run_broadcast_job(bot, application, job_id),
        name=f"broadcast-{job_id}",
    )
    return job_id


def schedule_unfinished_broadcasts(app) -> int:
    """Resume jobs that were running when the process stopped."""
    resumed = 0
    for job in unfinished_broadcast_jobs():
        app.create_task(
            run_broadcast_job(app.bot, app, int(job["id"])),
            name=f"resume-broadcast-{job['id']}",
        )
        resumed += 1
    return resumed
async def render_orders(q, status: Optional[str], page: int, title: str, *,
                        sort: str = "newest", days: int = 0):
    rows_data = list_orders(status, page, sort=sort, days=days)
    items = rows_data[:PAGE_SIZE]
    if not items:
        await edit(
            q, f"{title}\n\n📭 موردی نیست.",
            InlineKeyboardMarkup([[InlineKeyboardButton("↩️ بازگشت به سفارش‌ها", callback_data="a:orders")]])
        )
        return
    rows = []
    for o in items:
        status_badge = STATUS.get(o["status"], "")
        rows.append([InlineKeyboardButton(
            f"{status_badge} #{o['id']} • {str(o['full_name'])[:18]} • {money(o['final_amount'])}\n"
            f"{str(o['plan_title'])[:30]}",
            callback_data=f"a:order:{o['id']}"
        )])
    st = status or "all"
    total_pages = page_total_pages(
        count_orders(None if st == "all" else st, days=days), PAGE_SIZE
    )
    rows.extend(page_nav_buttons(page, total_pages, lambda p: f"a:olist:{st}:{sort}:{days}:{p}"))
    # sort + recency filter row (stateless: encoded in the callback)
    sort_cb = {
        "newest": "oldest", "oldest": "amount", "amount": "newest",
    }.get(sort, "newest")
    days_cb = {0: 7, 7: 30, 30: 0}.get(days, 0)
    filter_labels = {
        "newest": "🕘 جدیدترین", "oldest": "📆 قدیمی‌ترین", "amount": "💰 بیشترین",
    }
    day_labels = {0: "همه", 7: "۷ روز", 30: "۳۰ روز"}
    rows.append([
        InlineKeyboardButton(
            f"مرتب‌سازی: {filter_labels.get(sort, sort)}",
            callback_data=f"a:olist:{st}:{sort_cb}:{days}:0",
        ),
        InlineKeyboardButton(
            f"بازه: {day_labels.get(days, days)}",
            callback_data=f"a:olist:{st}:{sort}:{days_cb}:0",
        ),
    ])
    rows.append([InlineKeyboardButton("↩️ بازگشت به سفارش‌ها", callback_data="a:orders")])
    await edit(q, page_header(page, total_pages, f"<b>{esc(title)}</b>"), InlineKeyboardMarkup(rows))

async def render_order_admin(q, context, oid: int):
    o = get_order(oid)
    if not o:
        await answer(q, "سفارش پیدا نشد.", True)
        return
    rows = []
    plan = get_plan(int(o["plan_id"])) if o["plan_id"] else None
    svc = xui_service_for_order(oid)
    if o["status"] == AWAIT_ADMIN:
        rows.append([
            InlineKeyboardButton("✅ تأیید", callback_data=f"a:approve:{oid}"),
            InlineKeyboardButton("❌ رد", callback_data=f"a:reject:{oid}"),
        ])
    elif o["status"] == APPROVED:
        if plan_is_xui(plan):
            rows.append([InlineKeyboardButton("🔄 تلاش تحویل 3X-UI", callback_data=f"a:xretry:{oid}")])
        rows.append([InlineKeyboardButton("📤 تحویل دستی", callback_data=f"a:deliver:{oid}")])
    if svc and str(svc["remote_status"] or "") != "deleted":
        rows.append([
            InlineKeyboardButton("🔄 Sync 3X-UI", callback_data=f"a:xsync:{oid}"),
            InlineKeyboardButton("🗑 حذف Client", callback_data=f"a:xdelete:{oid}"),
        ])
    rows.append([InlineKeyboardButton("👤 کاربر", callback_data=f"a:user:{o['user_id']}")])
    rows.append([InlineKeyboardButton("↩️ بازگشت به سفارش‌ها", callback_data="a:orders")])
    kb = InlineKeyboardMarkup(rows)
    uid = getattr(getattr(q, "from_user", None), "id", None)
    kb = filter_admin_keyboard(uid, kb) or kb
    if o["receipt_file_id"]:
        try:
            await context.bot.send_photo(
                q.from_user.id, o["receipt_file_id"],
                caption=premium_html(admin_order_text(o)), parse_mode="HTML", reply_markup=kb
            )
            return
        except TelegramError:
            pass
    await edit(q, admin_order_text(o), kb)

async def render_plans_admin(q):
    rows = []
    for pr in list_products():
        cat = f" • {pr['category_title']}" if pr["category_title"] else " • بدون دسته"
        kind = PLAN_KINDS.get(str(pr["kind"] or "vpn"), str(pr["kind"] or ""))
        rows.append([InlineKeyboardButton(
            f"{'✅' if pr['is_active'] else '⛔'} {pr['title']} • {kind}{cat}",
            callback_data=f"a:product:{pr['id']}"
        )])
    rows += [
        [InlineKeyboardButton("🗂 دسته‌بندی‌ها", callback_data="a:cats")],
        [InlineKeyboardButton("➕ افزودن محصول", callback_data="a:prodadd")],
        [InlineKeyboardButton("🔙 پنل", callback_data="a:panel")],
    ]
    await edit(
        q,
        "📦 <b>مدیریت محصولات و پلن‌ها</b>\n\n"
        "هر محصول می‌تواند چند تنوع/پلن داشته باشد: VPN، لایسنس، اکانت یا هر سرویس دیگر.",
        InlineKeyboardMarkup(rows)
    )


async def render_product_admin(q, product_id: int):
    pr = get_product(product_id)
    if not pr:
        await answer(q, "محصول پیدا نشد.", True)
        await render_plans_admin(q)
        return
    variants = plans_for_product(product_id, active_only=False)
    rows = []
    for p in variants:
        mode = PROVISION_MODE_LABELS.get(str(p["provision_mode"] or "inventory"), "—")
        name = str(p["title"] or "").strip() or "پیش‌فرض"
        rows.append([InlineKeyboardButton(
            f"{'✅' if p['is_active'] else '⛔'} {name} • {money(p['price'])} • {mode}",
            callback_data=f"a:plan:{p['id']}"
        )])
    kind = str(pr["kind"] or "vpn")
    cat = pr["category_title"] or "بدون دسته"
    rows += [
        [
            InlineKeyboardButton("✏️ عنوان", callback_data=f"a:prodedit:{product_id}:title"),
            InlineKeyboardButton("🏷 دسته", callback_data=f"a:prodcat:{product_id}"),
        ],
        [
            InlineKeyboardButton("🧩 نوع", callback_data=f"a:prodkind:{product_id}"),
            InlineKeyboardButton("📝 توضیحات", callback_data=f"a:prodedit:{product_id}:desc"),
        ],
        [InlineKeyboardButton("➕ افزودن تنوع/پلن", callback_data=f"a:prodaddplan:{product_id}")],
        [InlineKeyboardButton(
            "🔁 فعال/غیرفعال محصول",
            callback_data=f"a:prodtoggle:{product_id}"
        )],
        [InlineKeyboardButton("↩️ محصولات", callback_data="a:plans")],
    ]
    await edit(
        q,
        f"🧩 <b>{esc(pr['title'])}</b>\n\n"
        f"🧩 نوع: <b>{PLAN_KINDS.get(kind, kind)}</b>\n"
        f"🏷 دسته: <b>{esc(cat)}</b>\n"
        f"📝 {esc(pr['description'] or '—')}\n"
        f"📌 {'فعال ✅' if pr['is_active'] else 'غیرفعال ⛔'}\n"
        f"🔢 تعداد تنوع‌ها: <b>{len(variants)}</b>",
        InlineKeyboardMarkup(rows)
    )


async def render_categories(q):
    cats = list_plan_categories()
    rows = [
        [InlineKeyboardButton(
            f"{'✅' if c['is_active'] else '⛔'} {c['title']}",
            callback_data=f"a:cat:{c['id']}"
        )]
        for c in cats
    ]
    rows += [
        [InlineKeyboardButton("➕ افزودن دسته‌بندی", callback_data="a:catadd")],
        [InlineKeyboardButton("↩️ محصولات", callback_data="a:plans")],
    ]
    body = "🗂 <b>دسته‌بندی محصولات</b>\n\n"
    body += "برای گروه‌بندی محصولات در فروشگاه، دسته بساز." if not cats else "روی هر دسته بزن تا ویرایش، جابه‌جایی یا حذف کنی."
    await edit(q, body, InlineKeyboardMarkup(rows))


async def render_category(q, cid: int):
    cat = get_plan_category(cid)
    if not cat:
        await answer(q, "دسته پیدا نشد.", True)
        await render_categories(q)
        return
    members = products_with_plans(active_only=False, category_id=int(cid))
    await edit(
        q,
        f"🗂 <b>{esc(cat['title'])}</b>\n\n"
        f"📌 {'فعال ✅' if cat['is_active'] else 'غیرفعال ⛔'}\n"
        f"🧩 محصولات این دسته: <b>{len(members)}</b>",
        InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✏️ تغییر نام", callback_data=f"a:catedit:{cid}"),
                InlineKeyboardButton("🔁 فعال/غیرفعال", callback_data=f"a:cattoggle:{cid}"),
            ],
            [
                InlineKeyboardButton("⬆️ بالا", callback_data=f"a:catup:{cid}"),
                InlineKeyboardButton("⬇️ پایین", callback_data=f"a:catdn:{cid}"),
            ],
            [InlineKeyboardButton("🗑 حذف دسته", callback_data=f"a:catdel:{cid}")],
            [InlineKeyboardButton("↩️ دسته‌بندی‌ها", callback_data="a:cats")],
        ])
    )


async def render_product_kind_picker(q, product_id: int):
    pr = get_product(product_id)
    if not pr:
        await answer(q, "محصول پیدا نشد.", True)
        return
    rows = [
        [InlineKeyboardButton(
            ("✅ " if str(pr["kind"] or "") == key else "") + label,
            callback_data=f"a:prodkindset:{product_id}:{key}"
        )]
        for key, label in PLAN_KINDS.items()
    ]
    rows.append([InlineKeyboardButton("↩️ محصول", callback_data=f"a:product:{product_id}")])
    await edit(q, "🧩 <b>نوع محصول</b>\n\nنوع فقط برای دسته‌بندی نمایشی است؛ نحوه تحویل را «حالت تحویل» هر پلن تعیین می‌کند.", InlineKeyboardMarkup(rows))


async def render_product_category_picker(q, product_id: int):
    pr = get_product(product_id)
    if not pr:
        await answer(q, "محصول پیدا نشد.", True)
        return
    current = pr["category_id"]
    rows = [[InlineKeyboardButton(
        ("✅ " if current is None else "") + "بدون دسته",
        callback_data=f"a:prodcatset:{product_id}:0"
    )]]
    for c in list_plan_categories():
        rows.append([InlineKeyboardButton(
            ("✅ " if current is not None and int(current) == int(c["id"]) else "") + c["title"],
            callback_data=f"a:prodcatset:{product_id}:{c['id']}"
        )])
    rows.append([InlineKeyboardButton("↩️ محصول", callback_data=f"a:product:{product_id}")])
    await edit(q, "🏷 <b>دسته‌بندی محصول</b>", InlineKeyboardMarkup(rows))


async def render_add_product_category_picker(q):
    rows = [[InlineKeyboardButton("بدون دسته", callback_data="a:prodadd:0")]]
    for c in list_plan_categories(active_only=True):
        rows.append([InlineKeyboardButton(c["title"], callback_data=f"a:prodadd:{c['id']}")])
    rows.append([InlineKeyboardButton("↩️ محصولات", callback_data="a:plans")])
    await edit(q, "🏷 <b>دسته‌بندی محصول جدید</b>", InlineKeyboardMarkup(rows))

async def render_plan_stats(q, pid: int):
    s = plan_detailed_stats(pid)
    if not s:
        await answer(q, "پلن پیدا نشد.", True)
        return

    await edit(
        q,
        f"📊 <b>آمار پلن {esc(s['title'])}</b>\n\n"
        f"💰 قیمت فعلی: <b>{money(s['price'])}</b>\n"
        f"📅 اعتبار: <b>{s['duration_days']} روز</b>\n"
        f"{divider()}\n"
        f"✅ فروش تکمیل‌شده: <b>{s['completed_n']}</b>\n"
        f"👥 خریدار یکتا: <b>{s['buyers_n']}</b>\n"
        f"🔄 تمدیدها: <b>{s['renewals_n']}</b>\n"
        f"💵 درآمد پلن: <b>{money(s['revenue'])}</b>\n"
        f"🕘 آخرین فروش: <b>{esc(s['last_sale'] or '—')}</b>\n"
        f"{divider()}\n"
        f"🟢 موجودی آزاد: <b>{s['available_n']}</b>\n"
        f"🟡 رزروشده: <b>{s['reserved_n']}</b>\n"
        f"🔐 مصرف‌شده: <b>{s['used_n']}</b>",
        InlineKeyboardMarkup([
            [InlineKeyboardButton("⚡ موجودی پلن", callback_data=f"a:stockp:{pid}")],
            [InlineKeyboardButton("↩️ خود پلن", callback_data=f"a:plan:{pid}")],
        ])
    )

async def render_stock(q):
    rows = []
    total = 0
    xui_n = 0
    manual_n = 0
    for p in all_plans():
        label_name = str(p["display_title"] or p["title"] or "")
        if plan_is_manual(p):
            manual_n += 1
            label = f"✋ {label_name} • تحویل دستی"
        elif plan_is_xui(p):
            xui_n += 1
            label = f"🔌 {label_name} • XUI"
        else:
            n = stock_count(p["id"]); total += n
            label = f"⚡ {label_name} • {n}"
        rows.append([InlineKeyboardButton(label, callback_data=f"a:stockp:{p['id']}")])
    rows.append([InlineKeyboardButton("🔙 پنل", callback_data="a:panel")])
    await edit(
        q,
        f"⚡ <b>انبار و تأمین سرویس</b>\n\nموجودی کانفیگ دستی: <b>{total}</b>\n"
        f"پلن XUI خودکار: <b>{xui_n}</b>\nپلن تحویل دستی: <b>{manual_n}</b>",
        InlineKeyboardMarkup(rows)
    )

async def render_stock_plan(q, pid: int):
    p = get_plan(pid)
    if not p:
        return
    plan_name = str(p["display_title"] or p["title"] or "")
    if plan_is_manual(p):
        await edit(
            q,
            f"✋ <b>{esc(plan_name)}</b>\n\n"
            "این پلن تحویل دستی دارد: بعد از تأیید پرداخت، سفارش در کارت تحویل ادمین می‌آید "
            "و متن یا فایل دلخواه (کانفیگ، کد، لایسنس، اکانت و…) ارسال می‌شود. انبار کانفیگ لازم ندارد.",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("📦 تنظیم پلن", callback_data=f"a:plan:{pid}")],
                [InlineKeyboardButton("🔙 انبار", callback_data="a:stock")],
            ])
        )
        return
    if plan_is_xui(p):
        await edit(
            q,
            f"🔌 <b>{esc(plan_name)}</b>\n\n"
            "این پلن از انبار دستی استفاده نمی‌کند و سرویس را مستقیم در 3X-UI می‌سازد.\n"
            f"🛰 Inbound IDs: <code>{esc(p['xui_inbound_ids'] or '—')}</code>\n"
            f"📊 حجم: <b>{ltr(fmt_gb(p['xui_traffic_gb']))}</b>\n"
            f"📱 IP Limit: <b>{int(p['xui_ip_limit'] or 0)}</b>",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("🔌 مرکز 3X-UI", callback_data="a:xui")],
                [InlineKeyboardButton("📦 تنظیم پلن", callback_data=f"a:plan:{pid}")],
                [InlineKeyboardButton("🔙 انبار", callback_data="a:stock")],
            ])
        )
        return
    await edit(
        q,
        f"⚡ <b>{esc(plan_name)}</b>\n\n"
        f"موجودی آزاد: <b>{stock_count(pid)}</b>\n"
        f"تحویل خودکار: {'روشن ✅' if setting_on('auto_delivery') else 'خاموش ⛔'}",
        InlineKeyboardMarkup([
            [InlineKeyboardButton("👁 مشاهده کانفیگ‌ها", callback_data=f"a:stocklist:{pid}:0")],
            [InlineKeyboardButton("➕ افزودن موجودی", callback_data=f"a:stockadd:{pid}")],
            [InlineKeyboardButton("🔙 انبار", callback_data="a:stock")],
        ])
    )

def _config_preview(value: str, limit: int = 42) -> str:
    one_line = " ".join(str(value or "").split())
    if len(one_line) <= limit:
        return one_line
    return one_line[:limit - 1] + "…"

async def render_stock_items(q, pid: int, page: int):
    p = get_plan(pid)
    if not p:
        await answer(q, "پلن پیدا نشد.", True)
        return
    rows_data = inventory_available_rows(pid, page)
    items = rows_data[:10]
    if not items:
        await edit(
            q,
            f"👁 <b>کانفیگ‌های {esc(p['display_title'] or p['title'])}</b>\n\n📭 موجودی آزادی وجود ندارد.",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("➕ افزودن موجودی", callback_data=f"a:stockadd:{pid}")],
                [InlineKeyboardButton("↩️ موجودی پلن", callback_data=f"a:stockp:{pid}")],
            ])
        )
        return

    rows = [
        [InlineKeyboardButton(
            f"🔐 #{r['id']} • {_config_preview(r['config_text'])}",
            callback_data=f"a:stockitem:{pid}:{r['id']}:{page}"
        )]
        for r in items
    ]
    total_pages = page_total_pages(stock_count(pid), 10)
    rows.extend(page_nav_buttons(page, total_pages, lambda p: f"a:stocklist:{pid}:{p}"))
    rows.append([InlineKeyboardButton("↩️ موجودی پلن", callback_data=f"a:stockp:{pid}")])
    await edit(
        q,
        page_header(page, total_pages, f"👁 <b>کانفیگ‌های آزاد {esc(p['display_title'] or p['title'])}</b>")
        + f"موجودی کل: <b>{stock_count(pid)}</b>\n\n"
        "برای دیدن کامل یا حذف، روی کانفیگ بزن:",
        InlineKeyboardMarkup(rows)
    )

async def render_stock_item(q, pid: int, iid: int, page: int):
    r = inventory_item(iid)
    if not r or int(r["plan_id"]) != int(pid) or r["status"] != "available":
        await answer(q, "کانفیگ آزاد پیدا نشد.", True)
        await render_stock_items(q, pid, page)
        return
    await edit(
        q,
        f"🔐 <b>کانفیگ #{iid}</b>\n"
        f"📦 پلن: {esc(r['plan_title'] or '—')}\n"
        f"📅 اضافه‌شده: {esc(r['created_at'])}\n\n"
        f"<code>{esc(r['config_text'])}</code>",
        InlineKeyboardMarkup([
            [InlineKeyboardButton(
                "🗑 حذف همین کانفیگ",
                callback_data=f"a:stockdelone:{pid}:{iid}:{page}",
                style="danger",
            )],
            [InlineKeyboardButton("↩️ لیست کانفیگ‌ها", callback_data=f"a:stocklist:{pid}:{page}")],
        ])
    )

async def render_test_items(q, page: int):
    rows_data = test_inventory_rows(page)
    items = rows_data[:10]
    if not items:
        await edit(
            q,
            "🧪 <b>کانفیگ‌های تست</b>\n\n📭 فعلاً موجودی تست نداریم.",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("➕ افزودن کانفیگ تست", callback_data="a:teststock:add")],
                [InlineKeyboardButton("↩️ مدیریت تست", callback_data="a:teststock")],
            ])
        )
        return

    rows = [
        [InlineKeyboardButton(
            f"🧪 #{r['id']} • {_config_preview(r['config_text'])}",
            callback_data=f"a:testitem:{r['id']}:{page}"
        )]
        for r in items
    ]
    total_pages = page_total_pages(test_stock_count(), 10)
    rows.extend(page_nav_buttons(page, total_pages, lambda p: f"a:testlist:{p}"))
    rows.append([InlineKeyboardButton("↩️ مدیریت تست", callback_data="a:teststock")])
    await edit(
        q,
        page_header(page, total_pages, "🧪 <b>کانفیگ‌های تست آزاد</b>")
        + f"موجودی: <b>{test_stock_count()}</b>\n\n"
        "برای دیدن کامل یا حذف، روی مورد بزن:",
        InlineKeyboardMarkup(rows)
    )

async def render_test_item(q, iid: int, page: int):
    r = test_inventory_item(iid)
    if not r or r["status"] != "available":
        await answer(q, "این کانفیگ تست دیگر آزاد نیست.", True)
        await render_test_items(q, page)
        return
    await edit(
        q,
        f"🧪 <b>کانفیگ تست #{iid}</b>\n"
        f"📅 اضافه‌شده: {esc(r['created_at'])}\n\n"
        f"<code>{esc(r['config_text'])}</code>",
        InlineKeyboardMarkup([
            [InlineKeyboardButton(
                "🗑 حذف همین تست",
                callback_data=f"a:testdelone:{iid}:{page}",
                style="danger",
            )],
            [InlineKeyboardButton("↩️ لیست تست‌ها", callback_data=f"a:testlist:{page}")],
        ])
    )

async def render_delivery_history(q, page: int):
    ds = delivery_history_rows(page)
    items = ds[:10]

    if not items:
        await edit(
            q,
            "💎 <b>سرویس‌های تحویل‌شده</b>\n\n"
            "📭 هنوز کانفیگ تحویل‌شده‌ای با اطلاعات قابل نمایش ثبت نشده.",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("↩️ تاریخچه تحویل", callback_data="a:deliverylog")]
            ])
        )
        return

    rows = []
    for r in items:
        name = str(r["full_name"] or "کاربر")
        preview = _config_preview(r["delivered_config"], 24)
        rows.append([
            InlineKeyboardButton(
                f"🔐 #{r['order_id']} • {name} • {preview}",
                callback_data=f"a:deliveryitem:{r['order_id']}:{page}"
            )
        ])

    nav = []
    nav = []
    total_pages = page_total_pages(count_delivery_history(), 10)
    rows.extend(page_nav_buttons(page, total_pages, lambda p: f"a:deliveryorders:{p}"))

    rows.append([
        InlineKeyboardButton("↩️ تاریخچه تحویل", callback_data="a:deliverylog")
    ])

    await edit(
        q,
        page_header(page, total_pages, "💎 <b>سرویس‌های فروخته‌شده</b>")
        + "\nهر ردیف: شماره سفارش • کاربر • پیش‌نمایش کانفیگ\n"
        "برای دیدن اطلاعات کامل روی مورد بزن:",
        InlineKeyboardMarkup(rows)
    )

async def render_delivery_history_item(q, oid: int, page: int):
    r = delivery_history_item(oid)
    if not r:
        await answer(q, "این تحویل پیدا نشد.", True)
        await render_delivery_history(q, page)
        return

    delivery_type = "خودکار از موجودی ⚡" if r["auto_delivery"] else "تحویل دستی 📤"
    delivered_at = r["completed_at"] or r["updated_at"] or "—"
    file_note = ""
    if r["delivered_file_id"]:
        ftype = "عکس" if str(r["delivered_file_type"] or "") == "photo" else "فایل"
        file_note = f"\n📎 ضمیمه: <b>{ftype}</b>"
    text_body = (
        "🔐 <b>محتوا/توضیح تحویل‌شده:</b>\n"
        f"<code>{esc(r['delivered_config'] or '—')}</code>"
    ) if (r["delivered_config"] or not r["delivered_file_id"]) else "📎 بدون توضیح متنی"

    await edit(
        q,
        f"🔐 <b>جزئیات تحویل سفارش #{r['order_id']}</b>\n\n"
        f"👤 کاربر: <b>{esc(r['full_name'] or '—')}</b>\n"
        f"🆔 آیدی: <code>{r['user_id']}</code>\n"
        f"🔗 یوزرنیم: {esc(username_text(r['username']))}\n"
        f"📦 پلن: <b>{esc(r['plan_title'])}</b>\n"
        f"💰 مبلغ: <b>{money(r['final_amount'])}</b>\n"
        f"📤 نوع تحویل: <b>{delivery_type}</b>\n"
        f"🕘 تاریخ تحویل: <b>{esc(delivered_at)}</b>\n"
        f"📅 تاریخ شمسی: <b>{jalali_date(delivered_at)}</b>"
        + file_note
        + f"\n\n{text_body}",
        InlineKeyboardMarkup([
            [
                InlineKeyboardButton(
                    "🧾 مشاهده سفارش",
                    callback_data=f"a:order:{r['order_id']}"
                ),
                InlineKeyboardButton(
                    "👤 پروفایل کاربر",
                    callback_data=f"a:user:{r['user_id']}"
                ),
            ],
            [InlineKeyboardButton(
                "↩️ لیست تحویل‌ها",
                callback_data=f"a:deliveryorders:{page}"
            )],
        ])
    )

async def render_test_delivery_history(q, page: int):
    ds = test_delivery_history_rows(page)
    items = ds[:10]

    if not items:
        await edit(
            q,
            "🧪 <b>تست‌های تحویل‌شده</b>\n\n"
            "📭 هنوز اکانت تستی تحویل داده نشده.",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("↩️ تاریخچه تحویل", callback_data="a:deliverylog")]
            ])
        )
        return

    rows = []
    for r in items:
        name = str(r["full_name"] or "کاربر")
        preview = _config_preview(r["config_text"], 24)
        rows.append([
            InlineKeyboardButton(
                f"🧪 {name} • {preview}",
                callback_data=f"a:testdeliveryitem:{r['user_id']}:{page}"
            )
        ])

    total_pages = page_total_pages(count_test_delivery_history(), 10)
    rows.extend(page_nav_buttons(page, total_pages, lambda p: f"a:testdeliveries:{p}"))

    rows.append([
        InlineKeyboardButton("↩️ تاریخچه تحویل", callback_data="a:deliverylog")
    ])

    await edit(
        q,
        page_header(page, total_pages, "🧪 <b>تست‌های تحویل‌شده</b>")
        + "\nبرای دیدن کاربر و کانفیگ کامل روی مورد بزن:",
        InlineKeyboardMarkup(rows)
    )

async def render_test_delivery_history_item(q, uid: int, page: int):
    r = test_delivery_history_item(uid)
    if not r:
        await answer(q, "این تست پیدا نشد.", True)
        await render_test_delivery_history(q, page)
        return

    await edit(
        q,
        "🧪 <b>جزئیات اکانت تست تحویل‌شده</b>\n\n"
        f"👤 کاربر: <b>{esc(r['full_name'] or '—')}</b>\n"
        f"🆔 آیدی: <code>{r['user_id']}</code>\n"
        f"🔗 یوزرنیم: {esc(username_text(r['username']))}\n"
        f"📦 شناسه موجودی تست: <code>#{r['inventory_id']}</code>\n"
        f"🕘 تاریخ تحویل: <b>{esc(r['claimed_at'])}</b>\n"
        f"📅 تاریخ شمسی: <b>{jalali_date(r['claimed_at'])}</b>\n\n"
        "🔐 <b>کانفیگ تست:</b>\n"
        f"<code>{esc(r['config_text'])}</code>",
        InlineKeyboardMarkup([
            [InlineKeyboardButton(
                "👤 پروفایل کاربر",
                callback_data=f"a:user:{r['user_id']}"
            )],
            [InlineKeyboardButton(
                "↩️ لیست تست‌های تحویل‌شده",
                callback_data=f"a:testdeliveries:{page}"
            )],
        ])
    )

async def render_buyers(q, page: int):
    ds = buyer_rows(page)
    items = ds[:10]
    if not items:
        await edit(
            q,
            "👥 <b>خریداران</b>\n\n📭 هنوز خرید تکمیل‌شده‌ای ثبت نشده.",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("↩️ سفارش‌ها", callback_data="a:orders")]
            ])
        )
        return

    rows = [
        [InlineKeyboardButton(
            f"👤 {r['full_name']} • {r['purchase_count']} خرید • {money(r['spent'])}",
            callback_data=f"a:buyerorders:{r['user_id']}:0"
        )]
        for r in items
    ]
    total_pages = page_total_pages(count_buyers(), 10)
    rows.extend(page_nav_buttons(page, total_pages, lambda p: f"a:buyers:{p}"))
    rows.append([InlineKeyboardButton("↩️ سفارش‌ها", callback_data="a:orders")])
    await edit(
        q,
        page_header(page, total_pages, "👥 <b>خریداران</b>") + "\n"
        "فقط کاربرانی که حداقل یک سفارش تکمیل‌شده دارند:",
        InlineKeyboardMarkup(rows)
    )

async def render_buyer_orders(q, uid: int, page: int):
    u = get_user(uid)
    if not u:
        await answer(q, "کاربر پیدا نشد.", True)
        return

    ds = buyer_orders(uid, page)
    items = ds[:10]

    with db() as c:
        stats = c.execute(
            "SELECT COUNT(*) n,COALESCE(SUM(final_amount),0) spent "
            "FROM orders WHERE user_id=? AND status=?",
            (uid, COMPLETED)
        ).fetchone()

    rows = [
        [InlineKeyboardButton(
            f"🧾 #{o['id']} • {str(o['plan_title'])[:24]} • {money(o['final_amount'])} • {jalali_date(o['completed_at'] or o['purchased_at'])}",
            callback_data=f"a:order:{o['id']}"
        )]
        for o in items
    ]
    nav = []
    total_pages = page_total_pages(count_buyer_orders(uid), 10)
    rows.extend(page_nav_buttons(page, total_pages, lambda p: f"a:buyerorders:{uid}:{p}"))
    rows.append([InlineKeyboardButton("👤 پروفایل کاربر", callback_data=f"a:user:{uid}")])
    rows.append([InlineKeyboardButton("↩️ خریداران", callback_data="a:buyers:0")])

    await edit(
        q,
        page_header(page, total_pages, f"👤 <b>{esc(u['full_name'])}</b>")
        + f"🆔 <code>{uid}</code>\n"
        f"🔗 {esc(username_text(u['username']))}\n"
        f"✅ خرید موفق: <b>{stats['n']}</b>\n"
        f"💰 مجموع خرید: <b>{money(stats['spent'])}</b>\n\n"
        "سفارش‌های تکمیل‌شده:",
        InlineKeyboardMarkup(rows)
    )

async def render_coupons(q, page: int = 0):
    """Coupon list: what each code is, what is left, and whether it still lives."""
    per_page = 10
    page = max(0, int(page or 0))
    cps = coupons_overview(limit=per_page + 1, offset=page * per_page)
    cps = cps[:per_page]

    rows = []
    for cp in cps:
        remaining = coupon_remaining(cp)
        dead = coupon_expired(cp) or not int(cp["is_active"]) or remaining == 0
        mark = "⛔" if dead else "✅"
        if coupon_scope(cp)[0] != COUPON_SCOPE_ALL:
            mark += "🧩"
        left = "∞" if remaining is None else str(remaining)
        countdown = coupon_expiry_label(cp)
        tail = f" • ⏳ {countdown}" if countdown else ""
        rows.append([InlineKeyboardButton(
            f"{mark} {cp['code']} • {coupon_value_label(cp)} • مانده {left}{tail}",
            callback_data=f"a:coupon:{cp['id']}"
        )])

    nav = [
        InlineKeyboardButton("➕ ساخت کد", callback_data="a:cadd"),
        InlineKeyboardButton("⚡ ساخت گروهی", callback_data="a:cbadd"),
    ]
    total_pages = page_total_pages(count_coupons(), per_page)
    rows.extend(page_nav_buttons(page, total_pages, lambda p: f"a:coupons:{p}"))
    rows.append(nav)
    rows.append([InlineKeyboardButton("🔙 پنل", callback_data="a:panel")])

    kinds = {key: 0 for key in COUPON_KINDS}
    for cp in cps:
        kinds[str(cp["kind"])] = kinds.get(str(cp["kind"]), 0) + 1
    summary = " • ".join(
        f"{COUPON_KIND_LABELS[key]}: {count}" for key, count in kinds.items() if count
    ) or "هنوز کدی ساخته نشده"

    await edit(
        q,
        page_header(page, total_pages, "🎟 <b>کدهای تخفیف و هدیه</b>")
        + f"\n{summary}",
        InlineKeyboardMarkup(rows),
    )


async def render_coupon_scope_menu(q, kind: str):
    """Pick where a discount code is valid: all products, or one target."""
    await edit(
        q,
        "🎟 <b>محدوده اعمال کد</b>\n\n"
        "کد روی کدام محصول‌ها اعمال شود؟",
        InlineKeyboardMarkup([
            [InlineKeyboardButton(
                "🌐 عمومی (همه محصولات)", callback_data=f"a:cscope:{kind}:all:0"
            )],
            [InlineKeyboardButton(
                "🧩 محصول خاص", callback_data=f"a:cscopeprod:{kind}"
            )],
            [InlineKeyboardButton(
                "🗂 دسته‌بندی خاص", callback_data=f"a:cscopecat:{kind}"
            )],
            [InlineKeyboardButton(
                "⚙️ پلن خاص", callback_data=f"a:cscopeplan:{kind}"
            )],
            [InlineKeyboardButton("🔙 کدها", callback_data="a:coupons")],
        ]),
    )


async def render_coupon_scope_picker(q, kind: str, scope_type: str):
    """List concrete products/categories/plans to pin a code to."""
    rows = []
    if scope_type == COUPON_SCOPE_PRODUCT:
        heading = "🧩 <b>انتخاب محصول</b>"
        for pr in list_products():
            title = str(pr["title"] or "").strip() or f"#{pr['id']}"
            rows.append([InlineKeyboardButton(
                f"🧩 {title}",
                callback_data=f"a:cscope:{kind}:product:{pr['id']}",
            )])
    elif scope_type == COUPON_SCOPE_CATEGORY:
        heading = "🗂 <b>انتخاب دسته‌بندی</b>"
        for cat in list_plan_categories():
            rows.append([InlineKeyboardButton(
                f"🗂 {cat['title']}",
                callback_data=f"a:cscope:{kind}:category:{cat['id']}",
            )])
    elif scope_type == COUPON_SCOPE_PLAN:
        heading = "⚙️ <b>انتخاب پلن</b>"
        for p in all_plans():
            title = plan_display_title(p) or str(p["title"] or "") or f"#{p['id']}"
            rows.append([InlineKeyboardButton(
                f"⚙️ {title[:50]}",
                callback_data=f"a:cscope:{kind}:plan:{p['id']}",
            )])
    else:
        await render_coupon_scope_menu(q, kind)
        return
    if not rows:
        await edit(
            q,
            heading + "\n\n⚠️ هنوز موردی ثبت نشده است.",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 محدوده", callback_data=f"a:cnew:{kind}")]
            ]),
        )
        return
    rows.append([InlineKeyboardButton(
        "🔙 محدوده", callback_data=f"a:cnew:{kind}"
    )])
    await edit(q, heading + "\n\nیکی را انتخاب کن:", InlineKeyboardMarkup(rows))

async def render_wheel_admin(q):
    """Owner view: switch, price, cadence, sectors, and what the wheel has paid."""
    cfg = wheel_settings()
    stats = wheel_stats()
    prizes = cfg["prizes"]
    cost_text = "رایگان" if not cfg["cost"] else money(cfg["cost"])

    await edit(
        q,
        "🎡 <b>گردونه شانس</b>\n\n"
        f"وضعیت: {'روشن ✅' if cfg['enabled'] else 'خاموش ⛔'}\n"
        f"💵 هزینه هر چرخش: <b>{cost_text}</b>\n"
        f"⏱ فاصله چرخش‌ها: <b>{cfg['cooldown_hours']} ساعت</b>\n\n"
        f"<b>سکتورها ({len(prizes)}):</b>\n{wheelmod.sector_table(prizes)}\n\n"
        f"📊 {stats['spins']} چرخش • {stats['players']} کاربر\n"
        f"💰 پرداختی: <b>{money(stats['paid'])}</b>\n"
        f"🧾 دریافتی از چرخش‌ها: <b>{money(stats['charged'])}</b>",
        InlineKeyboardMarkup([
            [InlineKeyboardButton(
                "⛔ خاموش کن" if cfg["enabled"] else "✅ روشن کن",
                callback_data="a:wtoggle",
            )],
            [
                InlineKeyboardButton("💵 هزینه چرخش", callback_data="a:wset:cost"),
                InlineKeyboardButton("⏱ فاصله چرخش", callback_data="a:wset:cooldown"),
            ],
            [InlineKeyboardButton("✏️ ویرایش سکتورها", callback_data="a:wprizes")],
            [
                InlineKeyboardButton("➕ افزودن سکتور", callback_data="a:wprizeadd"),
                InlineKeyboardButton("♻️ سکتورهای پیش‌فرض", callback_data="a:wreset"),
            ],
            [InlineKeyboardButton("🔙 ابزارهای بیشتر", callback_data="a:more")],
        ]),
    )


async def render_wheel_prizes(q):
    """Sector editor: one delete button per sector, plus the add/reset path."""
    prizes = wheel_settings()["prizes"]
    rows = [
        [InlineKeyboardButton(
            f"🗑 {index}. {prize['label']} • وزن {int(prize['weight'])}",
            callback_data=f"a:wprizedel:{index - 1}",
        )]
        for index, prize in enumerate(prizes, start=1)
    ]
    rows.append([InlineKeyboardButton("➕ افزودن سکتور", callback_data="a:wprizeadd")])
    rows.append([InlineKeyboardButton("🔙 گردونه", callback_data="a:wheel")])
    await edit(
        q,
        "✏️ <b>سکتورهای گردونه</b>\n\n"
        f"{wheelmod.sector_table(prizes)}\n\n"
        "برای حذف، روی همان سکتور بزن. حداقل ۲ سکتور باید بماند.",
        InlineKeyboardMarkup(rows),
    )


async def render_user(q, uid: int):
    u = get_user(uid)
    if not u:
        await answer(q, "کاربر پیدا نشد.", True)
        return

    with db() as c:
        total_orders = c.execute(
            "SELECT COUNT(*) FROM orders WHERE user_id=?", (uid,)
        ).fetchone()[0]
        successful = c.execute(
            "SELECT COUNT(*) FROM orders WHERE user_id=? AND status=?",
            (uid, COMPLETED)
        ).fetchone()[0]
        spent = c.execute(
            "SELECT COALESCE(SUM(final_amount),0) FROM orders "
            "WHERE user_id=? AND status=?",
            (uid, COMPLETED)
        ).fetchone()[0]

    recent_purchases = list(buyer_orders(uid, 0, 3))[:3]
    if recent_purchases:
        recent_purchase_text = "\n".join(
            f"• #{o['id']} | {esc(o['plan_title'])} | {money(o['final_amount'])} | "
            f"{jalali_date(o['completed_at'] or o['purchased_at'])}"
            for o in recent_purchases
        )
    else:
        recent_purchase_text = "خرید تکمیل‌شده‌ای ندارد."

    # Remaining quota + time of the user's purchased services (one line each).
    service_orders = delivered_services(uid)[:5]
    if service_orders:
        service_lines = []
        for so in service_orders:
            xs = xui_service_for_order(int(so["id"]))
            state = service_state(so)
            svc_alias = service_alias(int(so["id"]))
            svc_title = esc(svc_alias) if svc_alias else esc(so["plan_title"])
            service_lines.append(
                f"• #{so['id']} | {svc_title} | {esc(state)}\n"
                f"   {service_compact_usage(so, xs)}"
            )
        services_text = "\n".join(service_lines)
    else:
        services_text = "سرویس تحویل‌شده‌ای ندارد."

    note = get_user_note(uid)
    review = get_test_review(uid)
    review_state = "—"
    if review:
        review_state = {
            "pending": "در انتظار تأیید 🟡",
            "approved": "تأییدشده ✅",
            "rejected": "ردشده ⛔",
        }.get(review["status"], str(review["status"]))

    suspicious = bool(u["test_review_required"])
    rows = [
        [InlineKeyboardButton(
            "✅ رفع مسدودی" if u["is_blocked"] else "⛔ مسدود کردن",
            callback_data=f"a:ublock:{uid}"
        )],
        [
            InlineKeyboardButton("📝 ثبت/ویرایش یادداشت", callback_data=f"a:unote:{uid}"),
            InlineKeyboardButton("💳 تغییر کیف پول", callback_data=f"a:walletadj:{uid}"),
        ],
        [
            InlineKeyboardButton(
                "✅ رفع بررسی تست" if suspicious else "🚨 مشکوک برای تست",
                callback_data=f"a:testsuspect:{uid}"
            ),
        ],
    ]

    # Only the owner may change roles; the row is hidden from everyone else so
    # the menu never offers a callback the gate would deny.
    actor_id = getattr(getattr(q, "from_user", None), "id", None)
    if actor_id and can_see(actor_id, f"a:arole:{uid}"):
        rows.append([
            InlineKeyboardButton("🛡 تعیین نقش مدیریتی", callback_data=f"a:arole:{uid}", style="primary")
        ])

    if successful:
        rows.append([
            InlineKeyboardButton("🛒 همه خریدهای این کاربر", callback_data=f"a:buyerorders:{uid}:0", style="primary")
        ])

    if note:
        rows.append([
            InlineKeyboardButton("🗑 پاک‌کردن یادداشت", callback_data=f"a:unotedel:{uid}")
        ])

    if review and review["status"] == "pending":
        rows.append([
            InlineKeyboardButton("✅ تأیید تست", callback_data=f"a:testapprove:{uid}", style="success"),
            InlineKeyboardButton("❌ رد تست", callback_data=f"a:testreject:{uid}", style="danger"),
        ])

    if review:
        rows.append([
            InlineKeyboardButton("♻️ ریست وضعیت بررسی تست", callback_data=f"a:testreviewreset:{uid}")
        ])

    rows.extend([
        [InlineKeyboardButton("🔎 جست‌وجوی جدید", callback_data="a:users")],
        [InlineKeyboardButton("🔙 پنل", callback_data="a:panel")],
    ])

    await edit(
        q,
        f"👤 <b>پروفایل کاربر</b>\n\n"
        f"نام: {esc(u['full_name'])}\n"
        f"Username: {esc(username_text(u['username']))}\n"
        f"ID: <code>{uid}</code>\n"
        f"وضعیت: {'مسدود ⛔' if u['is_blocked'] else 'فعال ✅'}\n"
        f"{divider()}\n"
        f"🛒 کل سفارش‌ها: <b>{total_orders}</b>\n"
        f"✅ خرید موفق: <b>{successful}</b>\n"
        f"💰 مجموع خرید: <b>{money(spent)}</b>\n"
        f"🧾 <b>۳ خرید موفق اخیر:</b>\n{recent_purchase_text}\n"
        f"📡 <b>سرویس‌های خریداری‌شده (حجم/زمان باقی‌مانده):</b>\n{services_text}\n"
        f"💳 کیف پول: <b>{money(wallet_balance(uid))}</b>\n"
        f"👑 سطح: <b>{esc(vip_tier(uid)[0])}</b>\n"
        f"🛡 نقش مدیریتی: <b>{role_label(uid)}</b>\n"
        f"🧪 وضعیت بررسی تست: <b>{review_state}</b>\n"
        f"🚨 بررسی اجباری تست: <b>{'فعال' if suspicious else 'خاموش'}</b>\n"
        f"{divider()}\n"
        f"📝 <b>یادداشت ادمین:</b>\n{esc(note) if note else 'ندارد'}",
        InlineKeyboardMarkup(rows)
    )

async def render_admins(q):
    """Owner-only roster of granted roles."""
    granted = list_admins()
    lines = [
        "🛡 <b>مدیران ربات</b>",
        "",
        f"👑 مالک: <code>{ADMIN_USER_ID}</code>",
        "مالک از تنظیمات سرور (ADMIN_USER_ID) تعیین می‌شود و قابل تغییر در ربات نیست.",
        divider(),
    ]
    rows = []
    if not granted:
        lines.append("هنوز نقش دیگری اعطا نشده است.")
    for r in granted:
        badge = ROLE_BADGES.get(str(r["role"]), "🛡")
        label = ROLE_LABELS.get(str(r["role"]), str(r["role"]))
        name = str(r["full_name"] or "—")
        lines.append(f"{badge} {esc(name)} • <code>{r['user_id']}</code> • {esc(label)}")
        rows.append([
            InlineKeyboardButton(
                f"{badge} {name}",
                callback_data=f"a:arole:{r['user_id']}",
            )
        ])
    rows.append([InlineKeyboardButton("🔙 پنل", callback_data="a:panel")])
    await edit(q, "\n".join(lines), InlineKeyboardMarkup(rows))

async def render_role_picker(q, uid: int):
    """Owner-only: choose the role for one user."""
    u = get_user(uid)
    if not u:
        await answer(q, "کاربر پیدا نشد.", True)
        return
    if int(uid) == int(ADMIN_USER_ID or 0):
        await answer(q, "نقش مالک از تنظیمات سرور تعیین می‌شود.", True)
        return

    current = role_of(uid)
    lines = [
        "🛡 <b>تعیین نقش مدیریتی</b>",
        "",
        f"👤 {esc(u['full_name'])}",
        f"🆔 <code>{uid}</code>",
        f"🔗 {esc(username_text(u['username']))}",
        f"نقش فعلی: <b>{role_label(uid)}</b>",
        divider(),
        "🎧 <b>پشتیبان</b>: فیش‌ها، تیکت‌ها، شارژ کیف پول، پروفایل کاربران.",
        "🛡 <b>مدیر</b>: همه عملیات فروشگاه به‌جز تنظیمات، 3X-UI و بکاپ.",
        "👑 <b>مالک</b>: فقط از تنظیمات سرور.",
    ]
    rows = []
    if current != ROLE_SUPPORT:
        rows.append([InlineKeyboardButton("🎧 ارتقا به پشتیبان", callback_data=f"a:agrant:{uid}:{ROLE_SUPPORT}", style="success")])
    if current != ROLE_ADMIN:
        rows.append([InlineKeyboardButton("🛡 ارتقا به مدیر", callback_data=f"a:agrant:{uid}:{ROLE_ADMIN}", style="primary")])
    if current:
        rows.append([InlineKeyboardButton("🚫 سلب دسترسی", callback_data=f"a:arevoke:{uid}", style="danger")])
    rows.append([InlineKeyboardButton("👤 پروفایل کاربر", callback_data=f"a:user:{uid}")])
    rows.append([InlineKeyboardButton("🔙 مدیران", callback_data="a:admins")])
    await edit(q, "\n".join(lines), InlineKeyboardMarkup(rows))

async def render_test_reviews(q, page: int):
    ds = pending_test_reviews(page)
    items = ds[:10]

    if not items:
        await edit(
            q,
            "🛡 <b>درخواست‌های بررسی تست</b>\n\n"
            "✅ موردی در انتظار تأیید نیست.",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("↩️ مدیریت تست", callback_data="a:teststock")]
            ])
        )
        return

    rows = []
    for r in items:
        rows.append([
            InlineKeyboardButton(
                f"👤 {r['full_name']} • {r['user_id']}",
                callback_data=f"a:user:{r['user_id']}"
            )
        ])
        rows.append([
            InlineKeyboardButton("✅ تأیید تست", callback_data=f"a:testapprove:{r['user_id']}", style="success"),
            InlineKeyboardButton("❌ رد", callback_data=f"a:testreject:{r['user_id']}", style="danger"),
        ])

    total_pages = page_total_pages(pending_test_review_count(), 10)
    rows.extend(page_nav_buttons(page, total_pages, lambda p: f"a:testreviews:{p}"))

    rows.append([InlineKeyboardButton("↩️ مدیریت تست", callback_data="a:teststock")])
    await edit(
        q,
        page_header(page, total_pages, "🛡 <b>درخواست‌های تست نیازمند بررسی</b>")
        + "\nاین کاربران تا تأیید شما هیچ کانفیگ تستی دریافت نمی‌کنند:",
        InlineKeyboardMarkup(rows)
    )

async def render_tickets(q, page: int, status: str = "open", category: Optional[str] = None):
    """Ticket inbox: unread first, category filters, and a closed archive tab."""
    status = status if status in ("open", "closed") else "open"
    category = category if category in TICKET_CATEGORIES else None
    ds = list_tickets(page, status=status, category=category)
    ds = ds[:PAGE_SIZE]

    rows = [
        [InlineKeyboardButton(ticket_list_label(t), callback_data=f"a:ticket:{t['id']}")]
        for t in ds
    ]

    rows.append([
        InlineKeyboardButton("📥 باز" + (" ✅" if status == "open" else ""), callback_data="a:tickets:0"),
        InlineKeyboardButton("🗄 بسته" + (" ✅" if status == "closed" else ""), callback_data="a:tclosed:0"),
    ])
    rows.append([InlineKeyboardButton("🔍 جستجوی تیکت", callback_data="a:tsearch")])
    rows.append([
        InlineKeyboardButton("📊 کیفیت پشتیبانی", callback_data="a:supportq"),
        InlineKeyboardButton("⚡ پاسخ‌های آماده", callback_data="a:tquick"),
    ])
    if status == "open":
        chips = [InlineKeyboardButton(
            "همه" + (" ✅" if not category else ""),
            callback_data="a:tcat:open:all:0",
        )]
        for key, label in TICKET_CATEGORIES.items():
            chips.append(InlineKeyboardButton(
                label + (" ✅" if category == key else ""),
                callback_data=f"a:tcat:open:{key}:0",
            ))
        rows.append(chips[:3])
        rows.append(chips[3:])

    total_pages = page_total_pages(count_tickets(status, category), PAGE_SIZE)
    rows.extend(page_nav_buttons(
        page, total_pages,
        lambda p: f"a:tcat:{status}:{category or 'all'}:{p}",
    ))
    rows.append([InlineKeyboardButton("🔙 پنل", callback_data="a:panel")])

    title = "تیکت‌های باز" if status == "open" else "تیکت‌های بسته‌شده"
    if category:
        title += f" • {TICKET_CATEGORIES[category]}"
    await edit(
        q,
        page_header(page, total_pages, f"🎫 <b>{title}</b>")
        + ticket_stats_line(),
        InlineKeyboardMarkup(rows),
    )


async def render_ticket(q, context, tid: int):
    """Conversation view for one ticket: transcript, quick actions, ack."""
    t = get_ticket(tid)
    if not t:
        await edit(q, "🎫 تیکت پیدا نشد.", admin_kb(getattr(q.from_user, "id", None)))
        return

    unread = int(t["unread_admin"] or 0)
    if unread:
        mark_ticket_seen(int(t["id"]), "admin")
        last = ticket_last_inbound(int(t["id"]))
        if last and int(last["tg_message_id"] or 0):
            try:
                await context.bot.set_message_reaction(
                    chat_id=int(t["user_id"]),
                    message_id=int(last["tg_message_id"]),
                    reaction=[ReactionTypeEmoji("👀")],
                )
            except TelegramError:
                pass
        if not t["ack_at"]:
            try:
                await context.bot.send_message(
                    int(t["user_id"]),
                    "👀 پیام شما توسط تیم پشتیبانی دیده شد.",
                )
            except TelegramError:
                pass
            mark_ticket_acknowledged(int(t["id"]))
        t = get_ticket(tid)

    await edit(
        q,
        ticket_transcript_text(t, ticket_messages(tid, 6, include_notes=True), for_admin=True),
        admin_ticket_kb(tid, getattr(q.from_user, "id", None), t),
    )

async def render_referral_admin(q):
    """Owner view: what the referral program pays, and to whom."""
    cfg = referral_settings()
    totals = referral_admin_summary()

    top_lines = []
    for i, row in enumerate(totals["top"], 1):
        who = row["name"] or f"#{row['uid']}"
        if row["username"]:
            who += f" (@{row['username']})"
        top_lines.append(
            f"{i}. {esc(who)} — <b>{money(row['earned'])}</b>"
            f" • {row['orders']} خرید"
        )

    rate_lines = " • ".join(
        f"{row['rate']}٪: {row['count']}" for row in totals["rates"]
    ) or "—"
    cap_text = "بدون سقف" if cfg["max_invites"] <= 0 else f"{cfg['max_invites']} دعوت"

    await edit(
        q,
        "🎁 <b>برنامه دعوت دوستان</b>\n\n"
        f"وضعیت: {'روشن ✅' if cfg['enabled'] else 'خاموش ⛔'}\n"
        f"💰 کمیسیون معرف: <b>{cfg['percent']}٪</b> از هر خرید — فقط روی "
        "<b>ورودی‌های جدید</b> اثر دارد؛ هر دعوت درصد روز ورودش را نگه می‌دارد\n"
        f"🎫 سقف دعوت پورسانت‌دار هر معرف: <b>{cap_text}</b>\n"
        f"🎉 هدیه خریدار: <b>{money(cfg['buyer_bonus_cap'])}</b>"
        f" • {cfg['buyer_bonus_percent']}٪ مبلغ خرید (هر کدام کمتر بود)\n\n"
        f"🏆 <b>جایزه مرحله‌ای</b> {'روشن ✅' if cfg['milestone_enabled'] else 'خاموش ⛔'}\n"
        f"🎯 هر <b>{cfg['milestone_invites']}</b> دعوت یا هر <b>{cfg['milestone_buys']}</b> خریدار\n"
        f"🎟 جایزه: کد تخفیف <b>{cfg['milestone_percent']}٪</b>\n\n"
        f"👥 معرف‌ها: <b>{totals['referrers']}</b> • دعوت‌شده‌ها: <b>{totals['invited']}</b>\n"
        f"🔒 درصدهای قفل‌شده: {rate_lines}\n"
        f"🛒 خریدهای پورسانت‌دار: <b>{totals['orders']}</b>"
        f" • خریداران: <b>{totals['buyers']}</b>\n"
        f"💸 مجموع کمیسیون: <b>{money(totals['paid'])}</b>\n"
        f"🎁 مجموع هدیه خریداران: <b>{money(totals['bonuses'])}</b>\n"
        f"🏅 جایزه‌های مرحله‌ای صادرشده: <b>{totals['rewards']}</b>\n\n"
        + (
            "🥇 <b>بیشترین درآمد دعوت:</b>\n" + "\n".join(top_lines)
            if top_lines else "هنوز کمیسیونی پرداخت نشده."
        ),
        InlineKeyboardMarkup([
            [InlineKeyboardButton(
                "⛔ خاموش کن" if cfg["enabled"] else "✅ روشن کن",
                callback_data="a:reftoggle",
            )],
            [InlineKeyboardButton(
                "🏆 جایزه مرحله‌ای" + (" را خاموش کن" if cfg["milestone_enabled"] else " را روشن کن"),
                callback_data="a:refset:milestonetoggle",
            )],
            [
                InlineKeyboardButton("💰 درصد کمیسیون", callback_data="a:refset:percent"),
                InlineKeyboardButton("🎫 سقف دعوت", callback_data="a:refset:maxinvites"),
            ],
            [
                InlineKeyboardButton("🎉 سقف هدیه", callback_data="a:refset:bonus"),
                InlineKeyboardButton("📊 درصد هدیه", callback_data="a:refset:bonuspercent"),
            ],
            [
                InlineKeyboardButton("🎟 درصد کد جایزه", callback_data="a:refset:milestonepercent"),
                InlineKeyboardButton("🎯 تعداد دعوت", callback_data="a:refset:invites"),
            ],
            [InlineKeyboardButton("🛒 تعداد خریدار", callback_data="a:refset:buys")],
            [InlineKeyboardButton("🔙 تنظیمات", callback_data="a:settings")],
        ]),
    )

async def render_settings(q):
    unpaid_h = to_int(setting("unpaid_order_expiry_hours", "24"))
    test_low = to_int(setting("test_low_stock_threshold", "3"))
    unpaid_text = "خاموش" if not unpaid_h else f"{unpaid_h} ساعت"
    card_line = card_summary_line()

    await edit(
        q,
        "⚙️ <b>تنظیمات فروشگاه</b>\n\n"
        f"🏪 {esc(setting('shop_name'))}\n"
        f"🏦 کارت‌های پرداخت: <b>{esc(card_line)}</b>\n"
        f"🆘 {esc(setting('support_username'))}\n"
        f"⚡ تحویل خودکار: {'روشن ✅' if setting_on('auto_delivery') else 'خاموش ⛔'}\n"
        f"🛠 تعمیرات: {'روشن ⛔' if setting_on('maintenance') else 'خاموش ✅'}\n"
        f"♻️ لغو سفارش بدون فیش: <b>{unpaid_text}</b>\n"
        f"🚨 حد هشدار موجودی تست: <b>{test_low if test_low is not None else 3}</b>\n"
        f"📣 عضویت اجباری کانال: {'روشن ✅' if setting_on('force_join_enabled') else 'خاموش ⛔'}",
        InlineKeyboardMarkup([
            [
                InlineKeyboardButton("🏪 نام فروشگاه", callback_data="a:set:shop"),
                InlineKeyboardButton("🏦 کارت‌های پرداخت", callback_data="a:cards"),
            ],
            [
                InlineKeyboardButton("💠 پرداخت کریپتو", callback_data="a:crypto"),
                InlineKeyboardButton("🆘 پشتیبانی", callback_data="a:set:support"),
            ],
            [InlineKeyboardButton("💬 متن خوش‌آمد", callback_data="a:set:welcome")],
            [
                InlineKeyboardButton("⚡ تحویل خودکار", callback_data="a:set:auto"),
                InlineKeyboardButton("🛠 تعمیرات", callback_data="a:set:maint"),
            ],
            [
                InlineKeyboardButton("♻️ زمان لغو سفارش", callback_data="a:set:unpaidhours"),
                InlineKeyboardButton("🚨 حد هشدار تست", callback_data="a:set:testlow"),
            ],
            [
                InlineKeyboardButton("💤 روز مشتری ازدست‌رفته", callback_data="a:set:lostdays"),
                InlineKeyboardButton("👑 حد VIP", callback_data="a:set:vipmin"),
            ],
            [InlineKeyboardButton("📣 عضویت اجباری", callback_data="a:fj")],
            [InlineKeyboardButton("🧪 اکانت تست", callback_data="a:test")],
            [InlineKeyboardButton("🎁 برنامه دعوت دوستان", callback_data="a:referral")],
            [InlineKeyboardButton("⏳ چرخه سرویس و حجم", callback_data="a:lifeset")],
            [InlineKeyboardButton("⭐ باشگاه امتیاز", callback_data="a:loyalty")],
            [InlineKeyboardButton("💾 بکاپ زمان‌بندی‌شده", callback_data="a:backupset")],
            [InlineKeyboardButton("🌐 پورتال کانفیگ", callback_data="a:portalset")],
            [InlineKeyboardButton("🎨 ظاهر منوی کاربر", callback_data="a:usericons")],
            [InlineKeyboardButton("🧪 موجودی کانفیگ تست", callback_data="a:teststock")],
            [
                InlineKeyboardButton("🔍 جستجوی تنظیمات", callback_data="a:sfind"),
                InlineKeyboardButton("📤 خروجی", callback_data="a:sexport"),
            ],
            [InlineKeyboardButton("📥 ورود تنظیمات (JSON)", callback_data="a:simport")],
            [InlineKeyboardButton("🔙 پنل", callback_data="a:panel")],
        ])
    )


async def render_force_join(q):
    """Dedicated settings page for the forced channel-join feature."""
    from ..forcejoin import force_join_channels

    enabled = setting_on("force_join_enabled")
    channels = force_join_channels()
    if channels:
        chan_lines = "\n".join(f"   • <code>{esc(c)}</code>" for c in channels)
        chan_block = f"📋 کانال‌ها ({len(channels)}):\n{chan_lines}"
    else:
        chan_block = "📋 کانال‌ها: <b>تنظیم نشده</b>"

    await edit(
        q,
        "📣 <b>عضویت اجباری</b>\n\n"
        f"وضعیت: {'روشن ✅' if enabled else 'خاموش ⛔'}\n"
        f"{chan_block}\n\n"
        "کاربران باید در <b>همه‌ی</b> کانال‌های بالا عضو باشند تا بتوانند از ربات استفاده کنند.\n"
        "⚠️ ربات باید در هر کانال <b>ادمین</b> باشد.",
        InlineKeyboardMarkup([
            [InlineKeyboardButton(
                "⛔ خاموش کردن" if enabled else "✅ روشن کردن",
                callback_data="a:set:jointoggle",
            )],
            [InlineKeyboardButton("🔗 تعیین کانال‌ها", callback_data="a:set:joinchannel")],
            [InlineKeyboardButton("🩺 بررسی کانال‌ها", callback_data="a:set:joincheck")],
            [InlineKeyboardButton("🔙 تنظیمات", callback_data="a:settings")],
        ]),
    )


async def render_test_settings(q):
    """Dedicated settings page for the free test account."""
    from ..testaccounts import (
        test_category_title, test_days, test_enabled, test_inbound_ids,
        test_ip_limit, test_is_xui, test_ready, test_traffic_gb,
    )

    enabled = test_enabled()
    xui = test_is_xui()
    ok, reason = test_ready()
    cat_title = test_category_title() or "—"

    if xui:
        inb = test_inbound_ids()
        gb = test_traffic_gb()
        mode_block = (
            "🚚 روش تحویل: <b>3X-UI خودکار</b>\n"
            f"🛰 Inbound IDs: <code>{esc(','.join(str(i) for i in inb) or '—')}</code>\n"
            f"📊 حجم: <b>{ltr(fmt_gb(gb))}</b>\n"
            f"📅 مدت: <b>{test_days()} روز</b>\n"
            f"📱 IP Limit: <b>{test_ip_limit()}</b>"
        )
    else:
        mode_block = (
            "🚚 روش تحویل: <b>انبار کانفیگ</b>\n"
            f"⚡ موجودی: <b>{stock_count_test()}</b>"
        )

    status = "آماده ✅" if ok else f"غیرفعال ⛔ — {esc(reason)}"
    claims_n = count_test_claims()
    rows = [
        [InlineKeyboardButton(
            "⛔ خاموش کردن تست" if enabled else "✅ روشن کردن تست",
            callback_data="a:set:testtoggle",
        )],
        [InlineKeyboardButton("🚚 تغییر روش تحویل", callback_data="a:set:testmode")],
    ]
    if xui:
        rows += [
            [InlineKeyboardButton("🛰 Inbound IDs", callback_data="a:set:testinbounds")],
            [InlineKeyboardButton("📊 حجم تست", callback_data="a:set:testtraffic"),
             InlineKeyboardButton("📅 مدت تست", callback_data="a:set:testdays")],
            [InlineKeyboardButton("📱 IP Limit", callback_data="a:set:testip")],
        ]
    else:
        rows += [[InlineKeyboardButton("⚡ موجودی تست", callback_data="a:set:teststock")]]
    rows.append([InlineKeyboardButton("🗂 دسته محصول تست", callback_data="a:set:testcat")])
    rows.append([InlineKeyboardButton("♻️ بازنشانی تست همه کاربران", callback_data="a:set:testreset")])
    rows.append([InlineKeyboardButton("🔙 تنظیمات", callback_data="a:settings")])

    await edit(
        q,
        "🧪 <b>اکانت تست</b>\n\n"
        f"وضعیت: {status}\n"
        f"🗂 دسته: <b>{esc(cat_title)}</b>\n"
        f"👥 تست‌گرفته‌ها: <b>{claims_n}</b>\n"
        f"{mode_block}\n\n"
        "🔒 هر حساب تلگرام فقط یک بار تست می‌گیرد.",
        InlineKeyboardMarkup(rows),
    )


async def render_test_reset_confirm(q):
    """Confirm wiping every user's free-test claim."""
    claims = count_test_claims()
    pending = pending_test_review_count()
    await edit(
        q,
        "♻️ <b>بازنشانی اکانت تست همه کاربران</b>\n\n"
        f"👥 تست‌های گرفته‌شده: <b>{claims}</b> — همه پاک می‌شوند و هر کاربر دوباره می‌تواند تست بگیرد.\n"
        f"🛡 بررسی‌های منتظر: <b>{pending}</b> — صف بررسی و محدودیت دستی تست هم برداشته می‌شود.\n\n"
        "⚠️ کانفیگ‌های قبلی که تحویل داده شده‌اند برنمی‌گردند و موجودی انبار تست دست‌نخورده می‌ماند.\n"
        "در حالت 3X-UI، مصرف کلاینت تست هر کاربر موقع دریافت تست بعدی صفر می‌شود.\n\n"
        "مطمئنی؟",
        InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ بله، همه را بازنشانی کن", callback_data="a:set:testresetok", style="danger")],
            [InlineKeyboardButton("↩️ انصراف", callback_data="a:test")],
        ]),
    )


async def render_test_category_picker(q):
    """Pick the product category the free test belongs to."""
    from ..testaccounts import test_category_id

    cur = test_category_id()
    rows = []
    for cat in list_plan_categories():
        cid = int(cat["id"])
        mark = "✅ " if cid == cur else ""
        off = " ⛔" if not int(cat["is_active"] or 0) else ""
        rows.append([InlineKeyboardButton(
            f"{mark}🗂 {cat['title']}{off}",
            callback_data=f"a:set:testcat:{cid}",
        )])
    rows.append([InlineKeyboardButton(
        "🚫 بدون دسته" + (" ✅" if not cur else ""),
        callback_data="a:set:testcat:0",
    )])
    rows.append([InlineKeyboardButton("🔙 اکانت تست", callback_data="a:test")])
    await edit(
        q,
        "🗂 <b>دسته محصول اکانت تست</b>\n\n"
        "دسته‌ای که این اکانت تست به آن تعلق دارد را انتخاب کن.\n"
        "نام همین دسته روی دکمه‌ی تست در منوی کاربر و در صفحه‌ی تست نمایش داده می‌شود.",
        InlineKeyboardMarkup(rows),
    )


def stock_count_test() -> int:
    from ..storage import test_stock_count
    return test_stock_count()


# ======================== Payments: cards + crypto ========================

async def render_payments(q):
    """Hub for everything that decides where a buyer's money lands."""
    cards = list_cards()
    active = next((c for c in cards if c["is_active"]), None)
    summary = crypto_pay.settings_summary()

    if not cards:
        card_line = "هیچ کارتی ثبت نشده ⚠️"
    elif active:
        card_line = (
            f"{len(cards)} کارت • فعال: {card_code(active['card_number'])}"
            f" ({esc(active['holder'])})"
        )
    else:
        card_line = f"{len(cards)} کارت • هیچ‌کدام فعال نیست ⚠️"
    shuffled = sum(1 for c in cards if c["in_shuffle"])
    if shuffled:
        card_line += f"\n🔀 چرخش تصادفی: {shuffled} کارت (هر سفارش یکی را تصادفی نشان می‌دهد)"

    crypto_line = "روشن ✅" if summary["enabled"] else "خاموش ⛔"
    if summary["network"] != "mainnet":
        crypto_line += " 🧪 TESTNET"
    if summary["enabled"]:
        if summary["rate"]:
            crypto_line += f" • نرخ هر تتر {money(summary['rate'])}"
        else:
            crypto_line += " • نرخ تنظیم نشده ⚠️"
        ready = [crypto_pay.chain_label(k) for k in summary["enabled_chains"]]
        crypto_line += "\n🌐 شبکه‌های آماده: " + (", ".join(ready) if ready else "هیچ ⚠️")

    await edit(
        q,
        "💳 <b>مدیریت پرداخت‌ها</b>\n\n"
        f"🏦 کارت‌به‌کارت: {card_line}\n"
        f"💠 ارز دیجیتال: {crypto_line}\n\n"
        "خریدار برای کارت‌به‌کارت اول شماره کارت خودش را می‌فرستد تا واریزی قابل تطبیق باشد، "
        "سپس فاکتور با کارت فعال نمایش داده می‌شود.",
        InlineKeyboardMarkup([
            [InlineKeyboardButton("🏦 کارت‌های پرداخت", callback_data="a:cards", style="primary")],
            [InlineKeyboardButton("💠 پرداخت با ارز دیجیتال", callback_data="a:crypto", style="primary")],
            [InlineKeyboardButton("🔙 پنل", callback_data="a:panel")],
        ]),
    )


async def render_cards(q):
    cards = list_cards()
    rows = []
    for card in cards:
        mark = "✅ " if card["is_active"] else "▫️ "
        if card["in_shuffle"]:
            mark += "🔀 "
        bank = f" • {card['bank']}" if card["bank"] else ""
        rows.append([InlineKeyboardButton(
            f"{mark}{ltr(format_card(card['card_number']))}{bank}",
            callback_data=f"a:card:{card['id']}",
        )])
    rows.append([InlineKeyboardButton("➕ افزودن کارت", callback_data="a:cardsadd", style="success")])
    rows.append([InlineKeyboardButton("🔙 پرداخت‌ها", callback_data="a:pay")])

    if cards:
        body = f"{len(cards)} کارت ثبت شده است. کارت فعال با ✅ و کارت‌های در چرخش با 🔀 مشخص می‌شوند."
    else:
        body = "هنوز کارتی ثبت نشده است. بدون کارت فعال، خرید کارت‌به‌کارت نمایش داده نمی‌شود."
    await edit(
        q,
        "🏦 <b>کارت‌های پرداخت</b>\n\n"
        f"{body}\n\n"
        "فقط یک کارت می‌تواند فعال باشد و اگر هیچ کارتی در چرخش نباشد، فاکتور جدید به کارت فعال اشاره می‌کند. "
        "هر کارتی که به چرخش اضافه شود، برای فاکتورهای جدید به‌صورت تصادفی انتخاب می‌شود. "
        "فاکتورهای باز، همان کارتی را که هنگام ثبت نمایش داده شده نگه می‌دارند.",
        InlineKeyboardMarkup(rows),
    )


async def render_card(q, card_id):
    card = get_card(card_id)
    if not card:
        await edit(
            q, "❌ کارت پیدا نشد.",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 کارت‌ها", callback_data="a:cards")]]),
        )
        return

    rows = [
        [InlineKeyboardButton("👤 نام صاحب کارت", callback_data=f"a:cardedit:{card['id']}:holder")],
        [InlineKeyboardButton("🏦 نام بانک", callback_data=f"a:cardedit:{card['id']}:bank")],
        [InlineKeyboardButton("📝 یادداشت", callback_data=f"a:cardedit:{card['id']}:note")],
    ]
    if not card["is_active"]:
        rows.append([InlineKeyboardButton(
            "✅ فعال کردن این کارت", callback_data=f"a:cardact:{card['id']}", style="success"
        )])
    rows.append([InlineKeyboardButton(
        "⏹ حذف از چرخش" if card["in_shuffle"] else "🔀 افزودن به چرخش",
        callback_data=f"a:cardshuffle:{card['id']}",
        style="danger" if card["in_shuffle"] else "success",
    )])
    rows.append([InlineKeyboardButton(
        "🗑 حذف کارت", callback_data=f"a:carddel:{card['id']}", style="danger"
    )])
    rows.append([InlineKeyboardButton("🔙 کارت‌ها", callback_data="a:cards")])

    await edit(
        q,
        f"🏦 <b>کارت {esc(ltr(format_card(card['card_number'])))}</b>\n\n"
        f"👤 صاحب کارت: <b>{esc(card['holder'] or '—')}</b>\n"
        f"🏦 بانک: {esc(card['bank'] or 'نامشخص')}\n"
        f"📝 یادداشت: {esc(card['note'] or '—')}\n"
        f"📌 وضعیت: {'فعال ✅' if card['is_active'] else 'غیرفعال'}\n"
        f"🔀 چرخش تصادفی: {'روشن ✅' if card['in_shuffle'] else 'خاموش'}\n\n"
        "ℹ️ شماره کارت قابل ویرایش نیست؛ برای تغییر شماره، کارت جدید اضافه و فعال کنید "
        "تا فاکتورهای باز به کارت اشتباه هدایت نشوند.",
        InlineKeyboardMarkup(rows),
    )


async def render_card_delete(q, card_id):
    card = get_card(card_id)
    if not card:
        await render_cards(q)
        return
    await edit(
        q,
        f"🗑 <b>حذف کارت {esc(ltr(format_card(card['card_number'])))}</b>\n\n"
        f"👤 {esc(card['holder'])}\n\n"
        "این کارت از فهرست حذف می‌شود. فاکتورهایی که قبلاً با این کارت صادر شده‌اند تغییری نمی‌کنند."
        + ("\n\n⚠️ این کارت فعال است؛ پس از حذف، قدیمی‌ترین کارت باقی‌مانده فعال می‌شود."
           if card["is_active"] else ""),
        InlineKeyboardMarkup([
            [InlineKeyboardButton(
                "✅ تأیید حذف", callback_data=f"a:carddelok:{card['id']}", style="danger"
            )],
            [InlineKeyboardButton("↩️ انصراف", callback_data=f"a:card:{card['id']}")],
        ]),
    )


async def render_crypto(q):
    s = crypto_pay.settings_summary()
    network_line = (
        "🧪 <b>TESTNET</b> — پرداخت‌های آزمایشی، پول واقعی نیست"
        if s["network"] != "mainnet"
        else "🌍 mainnet"
    )
    lines = [
        "💠 <b>پرداخت با ارز دیجیتال</b>",
        "",
        f"وضعیت: {'روشن ✅' if s['enabled'] else 'خاموش ⛔'}",
        f"شبکه: {network_line}",
        "نرخ هر تتر: "
        + (f"<b>{money(s['rate'])}</b>" if s["rate"] else "<b>تنظیم نشده ⚠️</b>")
        + (f" • آخرین به‌روزرسانی: {esc(s['rate_updated_at'])}" if s["rate_updated_at"] else ""),
        f"مهلت فاکتور: <b>{s['ttl_minutes']} دقیقه</b>",
        "",
        "🌐 شبکه‌ها:",
    ]
    for key in crypto_pay.chain_keys():
        configured = key in s["configured"]
        selected = key in s["selected"]
        if key in s["enabled_chains"]:
            state = "فعال ✅"
        elif selected and not configured:
            state = "انتخاب شده، اما xpub تنظیم نشده ⚠️"
        elif selected and not crypto_pay.chain_has_contract(key):
            state = "انتخاب شده، اما قرارداد توکن تنظیم نشده ⚠️"
        else:
            state = "خاموش"
        lines.append(f" • {esc(crypto_pay.chain_label(key))}: {state}")

    pool = s["pool"]
    if pool:
        labels = {
            "free": "آزاد",
            "assigned": "تخصیص‌یافته",
            "swept": "تسویه‌شده",
            "retired": "بازنشسته",
        }
        lines.append("")
        lines.append("📦 استخر آدرس‌ها:")
        for key in sorted(pool):
            parts = ", ".join(
                f"{labels.get(state, state)}={count}" for state, count in sorted(pool[key].items())
            )
            lines.append(f" • {esc(crypto_pay.chain_label(key))}: {esc(parts)}")

    if not s["configured"]:
        lines += [
            "",
            "⚠️ هیچ شبکه‌ای xpub ندارد. مقدار <code>PAYMENTS_TRON_XPUB</code> یا "
            "<code>PAYMENTS_EVM_XPUB_*</code> را در <code>.env</code> تنظیم کنید و ربات را ری‌استارت کنید.",
        ]

    rows = [
        [InlineKeyboardButton(
            "⛔ خاموش کردن" if s["enabled"] else "✅ روشن کردن",
            callback_data="a:cryptotoggle",
            style="danger" if s["enabled"] else "success",
        )],
        [
            InlineKeyboardButton("💱 تعیین نرخ تتر", callback_data="a:cryptorate"),
            InlineKeyboardButton("🔄 دریافت نرخ خودکار", callback_data="a:cryptorefresh"),
        ],
        [InlineKeyboardButton("⏳ مهلت پرداخت", callback_data="a:cryptottl")],
    ]
    for key in crypto_pay.chain_keys():
        label = crypto_pay.chain_label(key)
        on = key in s["selected"]
        rows.append([InlineKeyboardButton(
            f"{'✅' if on else '⬜️'} {label}",
            callback_data=f"a:cryptochain:{key}",
        )])
        if on and key in s["configured"] and crypto_pay.chain_has_contract(key):
            rows.append([InlineKeyboardButton(
                f"📦 ساخت آدرس {label}", callback_data=f"a:cryptoseed:{key}"
            )])
    rows.append([InlineKeyboardButton("🏦 آدرس برداشت", callback_data="a:paywithdraw")])
    rows.append([InlineKeyboardButton("🔙 پرداخت‌ها", callback_data="a:pay")])

    await edit(q, "\n".join(lines), InlineKeyboardMarkup(rows))


async def render_withdrawals(q):
    """Where funds go, and the fact that moving them is a manual job.

    There is no auto-sweep: the bot holds no signing key, so it cannot send a
    transfer even if it wanted to. This screen exists to answer the two
    questions the operator actually has when they decide to withdraw — "to which
    address?" and "which of my deposit addresses hold money?".
    """
    rows = []
    lines = [
        "🏦 <b>برداشت (دستی)</b>",
        "",
        "ربات کلید خصوصی ندارد و <b>هیچ برداشت خودکاری</b> انجام نمی‌دهد.",
        "برای برداشت: به آدرس مقصدِ زیر واریز کنید، سپس از کیف پول خودتان USDT را منتقل کنید.",
        "",
    ]
    for key in crypto_pay.chain_keys():
        if key not in crypto_pay.enabled_chains():
            continue
        target = crypto_pay.withdraw_address(key)
        label = crypto_pay.chain_label(key)
        symbol = crypto_pay.native_symbol(key)
        if target:
            lines.append(f"✅ <b>{esc(label)}</b>")
            lines.append(f"<code>{esc(target)}</code>")
        else:
            lines.append(f"⚠️ <b>{esc(label)}</b>: آدرس مقصد تنظیم نشده")
        rows.append([InlineKeyboardButton(
            f"🏦 مقصد {label}", callback_data=f"a:paywithdrawset:{key}"
        )])
        rows.append([InlineKeyboardButton(
            f"📋 آدرس‌های {label} ({symbol})", callback_data=f"a:payaddrs:{key}"
        )])
        lines.append("")

    if not rows:
        lines.append("⚠️ هیچ شبکه‌ای فعال نیست؛ ابتدا یک شبکه را در صفحه قبل فعال کنید.")

    lines.append(
        f"ℹ️ هر آدرس Tron برای ارسال به حدود ۱.۵ TRX و هر آدرس BEP20 به کمی BNB نیاز دارد."
    )
    rows.append([InlineKeyboardButton("🔙 پرداخت کریپتو", callback_data="a:crypto")])
    await edit(q, "\n".join(lines), InlineKeyboardMarkup(rows))


async def render_withdraw_prompt(q, chain_key: str):
    key = str(chain_key or "").strip().lower()
    if key not in crypto_pay.enabled_chains():
        await render_withdrawals(q)
        return
    kind = "Tron (TRC20)" if key == "tron" else "EVM (BEP20)"
    current = crypto_pay.withdraw_address(key)
    await edit(
        q,
        f"🏦 <b>آدرس مقصد برداشت — {esc(crypto_pay.chain_label(key))}</b>\n\n"
        + (f"مقدار فعلی:\n<code>{esc(current)}</code>\n\n" if current else "")
        + f"یک آدرس {kind} بفرست تا به‌عنوان مقصد برداشت ذخیره شود.\n"
        "checksum آدرس بررسی می‌شود؛ یک کاراکتر اشتباه یعنی پول از دست رفته.",
        InlineKeyboardMarkup([[
            InlineKeyboardButton("🔙 برداشت‌ها", callback_data="a:paywithdraw")
        ]]),
    )


async def render_chain_addresses(
    q, chain_key: str, balances=None, error: str = "", checked=None
):
    """The deposit addresses on a chain, so a manual withdrawal can start from them."""
    key = str(chain_key or "").strip().lower()
    if key not in crypto_pay.chain_keys():
        await render_withdrawals(q)
        return

    addresses = crypto_pay.chain_addresses(key, limit=20)
    label = crypto_pay.chain_label(key)
    symbol = crypto_pay.native_symbol(key)
    asked = set(checked or ())
    states = {
        "free": "آزاد", "assigned": "در حال استفاده",
        "swept": "برداشت‌شده", "retired": "بازنشسته",
    }
    lines = [f"📋 <b>آدرس‌های {esc(label)}</b>", ""]
    if not addresses:
        lines.append("آدرسی ساخته نشده است.")
    for item in addresses:
        state = states.get(item["state"], item["state"])
        line = f"<code>{esc(item['address'])}</code>\n   {esc(state)}"
        if item["address"] in asked:
            if item["address"] in (balances or {}):
                slot = (balances or {})[item["address"]]
                token = crypto_pay.format_token(slot.get("token", 0), key)
                native = crypto_pay.format_native(slot.get("native", 0), key)
                line += f" • <b>{esc(token)} USDT</b> • {esc(native)} {esc(symbol)}"
            else:
                # We asked and the read failed. Showing 0 here would look like an
                # empty address and get skipped during a withdrawal.
                line += " • موجودی نامشخص ⚠️"
        lines.append(line)
    if error:
        lines.append("")
        lines.append(f"⚠️ {esc(error)}")
    if balances is None and addresses:
        used = sum(1 for item in addresses if str(item["state"]) != "free")
        if used:
            lines.append("")
            lines.append(
                f"🩺 «بررسی موجودی» موجودی {used} آدرسِ استفاده‌شده را می‌خواند. "
                "آدرس‌های آزاد هرگز به خریدار نشان داده نشده‌اند و خالی‌اند."
            )
        else:
            lines.append("")
            lines.append("ℹ️ هنوز هیچ آدرسی استفاده نشده؛ موجودی همه صفر است.")

    rows = [
        [InlineKeyboardButton("🩺 بررسی موجودی", callback_data=f"a:payaddrs:{key}:bal")],
        [InlineKeyboardButton("🏦 برداشت‌ها", callback_data="a:paywithdraw")],
    ]
    await edit(q, "\n".join(lines), InlineKeyboardMarkup(rows))
