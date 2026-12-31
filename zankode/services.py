# -*- coding: utf-8 -*-
"""Telegram-facing business services, delivery workflows, notifications, and maintenance jobs."""

import io

from .config import *
from .utils import *
from .db import DATABASE_ERRORS
from .storage import *
from .roles import CAP_RECEIPTS, CAP_STOCK, CAP_TICKETS, CAP_WALLETS, can_see
from .notify import admin_actor_label, bot_of, notify_admins, notify_admins_photo
from .notify import resolution_detail, resolve_admin_alerts, stale_alert_text
from .ui import *
from .xui import XUIClient, XUIError, bytes_from_gb
from .forcejoin import force_join_enabled, is_member, require_join
from .payments import crypto as crypto_pay

async def notify_referrer_progress(
    context: ContextTypes.DEFAULT_TYPE,
    referrer_uid: int,
    *,
    joined_now: bool = False,
) -> None:
    """Nudge a referrer when their milestone progress moves."""
    try:
        stats = referral_stats(int(referrer_uid))
    except Exception:
        log.exception("referral progress lookup failed for %s", referrer_uid)
        return
    if not stats["enabled"]:
        return

    head = (
        "👥 <b>یک دوست با لینک تو عضو شد</b>\n\n"
        if joined_now else
        "🏆 <b>وضعیت جایزه مرحله‌ای</b>\n\n"
    )
    text = head + referral_milestone_hint(stats)
    if stats["claimable"]:
        text += "\n🎉 جایزه این مرحله آماده دریافت است."
    try:
        await context.bot.send_message(
            int(referrer_uid),
            premium_html(text),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[
                user_menu_button(
                    "referral", "🎁 دعوت دوستان", callback_data="u:referral", style="success"
                )
            ]]),
        )
    except TelegramError:
        pass

async def notify_referral_qualified(
    context: ContextTypes.DEFAULT_TYPE,
    referred_uid: int,
    order_id: Optional[int] = None,
):
    if order_id is None:
        with db() as c:
            row = c.execute(
                "SELECT o.id FROM orders o "
                "WHERE o.user_id=? AND o.status=? AND o.final_amount>0 "
                "AND NOT EXISTS(SELECT 1 FROM referral_commissions rc WHERE rc.order_id=o.id) "
                "ORDER BY o.id DESC LIMIT 1",
                (referred_uid, COMPLETED)
            ).fetchone()
        if not row:
            return
        order_id = int(row["id"])

    # Loyalty points are awarded for every delivered order, independent of
    # whether a referral is attached.
    try:
        from .features.loyalty import award_order_points
        loyalty_oid = int(order_id)
        points = award_order_points(loyalty_oid)
        if points > 0:
            try:
                await context.bot.send_message(
                    referred_uid,
                    premium_html(
                        f"⭐ <b>{points} امتیاز باشگاه گرفتی!</b>\n\n"
                        f"🧾 بابت سفارش #{loyalty_oid}\n"
                        "از بخش «باشگاه امتیازها» در کیف پول امتیازها را به اعتبار تبدیل کن."
                    ),
                    parse_mode="HTML",
                    reply_markup=InlineKeyboardMarkup([[
                        user_menu_button("wallet", "⭐ باشگاه امتیازها", callback_data="u:loyalty", style="success")
                    ]]),
                )
            except TelegramError:
                pass
    except Exception:
        log.warning("loyalty award failed order=%s", order_id, exc_info=True)

    reward = apply_referral_wallet_rewards(int(order_id))
    if not reward:
        return

    referrer_uid = int(reward["referrer_uid"])
    audit(
        referrer_uid,
        "referral_wallet_commission",
        f"order={order_id};buyer={reward['referred_uid']};"
        f"amount={reward['commission']};rate={reward['rate']};capped={reward['capped'] or '-'}"
    )

    if int(reward["commission"]) > 0:
        try:
            await context.bot.send_message(
                referrer_uid,
                premium_html(
                    "🎉 <b>رفیقت خرید کرد!</b>\n\n"
                    f"💰 <b>{money(reward['commission'])}</b> "
                    f"({reward['rate']}٪ خرید) به کیف پولت اضافه شد.\n"
                    f"💳 موجودی جدید: <b>{money(reward['referrer_balance'])}</b>"
                ),
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([
                    [user_menu_button("wallet", "مشاهده کیف پول", callback_data="u:wallet", style="success")],
                    [user_menu_button("referral", "دعوت دوستان", callback_data="u:referral", style="primary")],
                ])
            )
        except TelegramError:
            pass
    elif reward["capped"] == "invite_cap":
        # Tell them once per order why this purchase paid nothing.
        try:
            await context.bot.send_message(
                referrer_uid,
                premium_html(
                    "🎫 <b>سقف دعوت‌های پورسانت‌دار پر شده</b>\n\n"
                    "این خرید دوستت پورسانت نداشت چون تعداد دعوت‌های پورسانت‌دار تو "
                    "به سقف تعیین‌شده رسیده است."
                ),
                parse_mode="HTML",
            )
        except TelegramError:
            pass

    if reward["buyer_bonus"] > 0:
        audit(
            reward["referred_uid"],
            "referral_buyer_bonus",
            f"order={order_id};amount={reward['buyer_bonus']}"
        )
        try:
            await context.bot.send_message(
                reward["referred_uid"],
                premium_html(
                    f"🎁 <b>هدیه اولین خرید {esc(brand())}</b>\n\n"
                    f"چون با لینک دعوت دوستت وارد شدی و اولین خریدت رو انجام دادی، "
                    f"<b>{money(reward['buyer_bonus'])}</b> به کیف پولت اضافه شد.\n"
                    f"💳 موجودی جدید: <b>{money(reward['buyer_balance'])}</b>"
                ),
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([
                    [user_menu_button("wallet", "مشاهده کیف پول", callback_data="u:wallet", style="success")]
                ])
            )
        except TelegramError:
            pass

    # A payout is exactly when milestone progress changes, so tell the referrer.
    if int(reward["commission"]) > 0:
        await notify_referrer_progress(context, referrer_uid)

async def check_low_stock(bot, pid: int):
    p = get_plan(pid)
    if not p:
        return
    # Only an active inventory plan can run out of config stock. XUI plans are
    # provisioned on the panel, manual plans have no stock, and a disabled plan
    # or disabled product must never alert.
    if not int(p["is_active"] or 0):
        return
    if not plan_uses_inventory(p):
        return
    if p["product_id"] and p["product_is_active"] is not None and not int(p["product_is_active"] or 0):
        return
    threshold_raw = to_int(setting("low_stock_threshold", "3"))
    threshold = max(0, threshold_raw if threshold_raw is not None else 3)
    level = stock_count(pid)
    with db() as c:
        alert = c.execute("SELECT * FROM stock_alerts WHERE plan_id=?", (pid,)).fetchone()
        if level > threshold:
            if alert:
                c.execute("DELETE FROM stock_alerts WHERE plan_id=?", (pid,))
            return
        if alert:
            return
    try:
        sent = await notify_admins(
            bot, CAP_STOCK,
            (
                f"⚠️ <b>هشدار موجودی کم</b>\n\n"
                f"📦 پلن: <b>{esc(p['display_title'] or p['title'])}</b>\n"
                f"⚡ موجودی فعلی: <b>{level}</b>\n"
                f"📌 حد هشدار: <b>{threshold}</b>"
            ),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⚡ مدیریت موجودی", callback_data=f"a:stockp:{pid}")],
                [InlineKeyboardButton("🛡 پنل مدیریت", callback_data="a:panel")],
            ])
        )
    except TelegramError:
        sent = 0
    if not sent:
        log.warning("low-stock alert send failed plan=%s level=%s", pid, level)
        return

    # Record the alert only after Telegram actually accepted it. If sending fails,
    # the next maintenance cycle can retry instead of suppressing the warning forever.
    with db() as c:
        c.execute(
            "INSERT OR REPLACE INTO stock_alerts(plan_id,last_level,alerted_at) VALUES(?,?,?)",
            (pid, level, now())
        )

async def _apply_expiry_grace(bot, order, exp, grace_end, sent_stages) -> None:
    """Keep an expired-in-grace service connected and tell its owner once.

    The panel enforces expiry itself (``expiryTime``), so the grace window has
    to be pushed to 3X-UI; if that call fails the customer keeps the normal
    hard cutoff and only the reminder is recorded.
    """
    order_id = int(order["id"])
    target_uid = int(order["service_owner_user_id"] or order["user_id"])
    if int(order["is_gift"] or 0):
        gift = gift_for_order(order_id)
        if gift and gift["status"] == "redeemed" and gift["recipient_user_id"]:
            target_uid = int(gift["recipient_user_id"])
    svc = xui_service_for_order(order_id)
    if svc and str(svc["client_email"] or "").strip():
        try:
            xui = XUIClient()
            if xui.configured:
                await xui.update_client(
                    str(svc["client_email"]),
                    expiryTime=int(grace_end.timestamp() * 1000),
                    enable=True,
                )
        except Exception:
            log.warning("expiry grace extension failed order=%s", order_id, exc_info=True)
    kb_rows = []
    if not int(order["is_gift"] or 0) and order_allows_renew(order):
        kb_rows.append([InlineKeyboardButton("🔄 تمدید سریع", callback_data=f"u:renew:{order_id}")])
    kb_rows.append([InlineKeyboardButton("🏠 منوی اصلی", callback_data="u:home")])
    try:
        await bot.send_message(
            target_uid,
            premium_html(
                f"⏳ <b>مهلت تمدید سرویس #{order_id}</b>\n\n"
                f"💎 {esc(order['plan_title'])}\n"
                f"📅 پایان اعتبار: <b>{jalali_date(exp)}</b>\n"
                f"♻️ تا <b>{jalali_date(grace_end)}</b> سرویس وصل می‌ماند؛ "
                "بعد از آن قطع می‌شود.\n\n"
                "برای ادامه، همین حالا تمدید کن."
            ),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(kb_rows),
        )
    except TelegramError:
        log.warning("expiry grace notification failed order=%s user=%s", order_id, target_uid)
    stages = ",".join(sorted(set(sent_stages) | {"grace"}))
    with db() as c:
        c.execute(
            "UPDATE orders SET expiry_remind_stage=?, updated_at=? WHERE id=?",
            (stages, now(), order_id),
        )


async def process_expiry_notifications(bot):
    """Expiry reminders (configurable thresholds, e.g. 7/3/1 days) and expiry notice.

    Each threshold is sent once per service; `expiry_remind_stage` stores the
    stages already sent so a restart never repeats a reminder. A renewable
    service gets a one-tap renewal button, plus a fast wallet renewal when the
    balance already covers the plan.
    """
    from .settings_schema import setting_csv_ints, setting_int, setting_bool
    n = iran_now()
    grace_hours = max(0, min(720, setting_int("expiry_grace_hours", 0)))
    thresholds = sorted({int(d) for d in setting_csv_ints("expiry_reminder_days", "7,3,1") if int(d) > 0}, reverse=True)
    with db() as c:
        rows = c.execute(
            "SELECT * FROM orders WHERE status=? AND id=COALESCE(service_root_order_id,id) "
            "AND expires_at IS NOT NULL AND (expired_notified_at IS NULL OR "
            "expiry_remind_stage NOT IN ('expired','done'))",
            (COMPLETED,)
        ).fetchall()
    for o in rows:
        exp = parse_db_dt(o["expires_at"])
        if not exp:
            continue
        target_uid = int(o["service_owner_user_id"] or o["user_id"])
        gift = gift_for_order(int(o["id"])) if int(o["is_gift"] or 0) else None
        if gift and gift["status"] == "redeemed" and gift["recipient_user_id"]:
            target_uid = int(gift["recipient_user_id"])
        renewable = bool(not int(o["is_gift"] or 0) and order_allows_renew(o))
        plan = get_plan(int(o["plan_id"])) if o["plan_id"] else None
        can_fast = bool(
            renewable and plan and plan["is_active"]
            and wallet_balance(target_uid) >= int(plan["price"])
            and not pending_renewal(target_uid, int(o["id"]))
        )
        renew_rows = []
        if renewable:
            renew_rows.append([InlineKeyboardButton("🔄 تمدید سریع", callback_data=f"u:renew:{o['id']}")])
            if can_fast:
                renew_rows.append([InlineKeyboardButton("⚡ تمدید فوری با کیف پول", callback_data=f"u:renewfast:{o['id']}")])
        if exp <= n and grace_hours > 0 and not o["expired_notified_at"]:
            from datetime import timedelta

            grace_end = exp + timedelta(hours=grace_hours)
            if n < grace_end:
                stage_set = {
                    part.strip()
                    for part in str(o["expiry_remind_stage"] or "").split(",")
                    if part.strip()
                }
                if "grace" not in stage_set:
                    await _apply_expiry_grace(bot, o, exp, grace_end, stage_set)
                continue
        if exp <= n and not o["expired_notified_at"]:
            kb = InlineKeyboardMarkup(
                renew_rows + [[InlineKeyboardButton("🏠 منوی اصلی", callback_data="u:home")]]
                if renewable else
                [[InlineKeyboardButton("🛒 خرید سرویس", callback_data="u:plans")],
                 [InlineKeyboardButton("🏠 منوی اصلی", callback_data="u:home")]]
            )
            try:
                await bot.send_message(
                    target_uid,
                    premium_html(
                        f"⛔ <b>اعتبار سرویس #{o['id']} به پایان رسید.</b>\n\n"
                        f"💎 {esc(o['plan_title'])}\n📅 تاریخ پایان: <b>{jalali_date(exp)}</b>\n\n"
                        "برای ادامه سرویس، تمدید سریع را بزن."
                    ),
                    parse_mode="HTML",
                    reply_markup=kb,
                )
            except TelegramError:
                log.warning("expiry notification failed order=%s user=%s", o["id"], target_uid)
            else:
                with db() as c:
                    c.execute(
                        "UPDATE orders SET expired_notified_at=?,expiry_remind_stage='expired' WHERE id=?",
                        (now(), o["id"]),
                    )
            continue
        if not (n < exp):
            continue
        days_left = max(1, int(((exp - n).total_seconds() + 86399) // 86400))
        sent = {part.strip() for part in str(o["expiry_remind_stage"] or "").split(",") if part.strip()}
        applicable = [d for d in thresholds if days_left <= d]
        if not applicable:
            continue
        stage = min(applicable)
        if str(stage) in sent:
            continue
        try:
            await bot.send_message(
                target_uid,
                premium_html(
                    f"⏳ <b>اعتبار سرویس شما رو به اتمامه</b>\n\n"
                    f"💎 {esc(o['plan_title'])}\n📅 پایان: <b>{jalali_date(exp)}</b>\n"
                    f"⏱ حدود <b>{days_left} روز</b> باقی مونده."
                ),
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(
                    renew_rows + [[InlineKeyboardButton("💎 سرویس‌های من", callback_data="u:services")]]
                    if renewable else
                    [[InlineKeyboardButton("🛒 خرید سرویس", callback_data="u:plans")],
                     [InlineKeyboardButton("💎 سرویس‌های من", callback_data="u:services")]]
                ),
            )
        except TelegramError:
            log.warning("expiry warning failed order=%s user=%s", o["id"], target_uid)
        else:
            sent.add(str(stage))
            with db() as c:
                c.execute(
                    "UPDATE orders SET expiry_warned_at=?,expiry_remind_stage=? WHERE id=?",
                    (now(), ",".join(sorted(sent)), o["id"]),
                )

async def process_old_unpaid_orders(bot):
    for row in cancel_old_unpaid_orders():
        audit(None, "auto_cancel_unpaid", f"order={row['id']}")
        try:
            await bot.send_message(
                row["user_id"],
                premium_html(
                    f"♻️ <b>سفارش #{row['id']} لغو شد.</b>\n\n"
                    f"چون طی {row['hours']} ساعت فیش ارسال نشد، سفارش خودکار بسته شد.\n"
                    "اگر هنوز سرویس می‌خوای، سفارش جدید ثبت کن."
                ),
                parse_mode="HTML",
                reply_markup=main_kb(row["user_id"])
            )
        except TelegramError:
            pass

async def check_test_low_stock(bot):
    threshold = to_int(setting("test_low_stock_threshold", "3"))
    threshold = max(0, threshold if threshold is not None else 3)
    level = test_stock_count()
    alerted = setting_on("test_low_stock_alerted")

    if level <= threshold and not alerted:
        try:
            sent = await notify_admins(
                bot, CAP_STOCK,
                (
                    "🚨 <b>هشدار موجودی تست</b>\n\n"
                    f"🧪 موجودی کانفیگ تست: <b>{ltr(level)}</b>\n"
                    f"📌 حد هشدار: <b>{threshold}</b>"
                ),
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🧪 مدیریت تست", callback_data="a:teststock")]
                ])
            )
        except TelegramError:
            sent = 0
        # Only mark as alerted when the warning actually reached someone,
        # otherwise the next cycle retries instead of staying silent.
        if sent:
            set_setting("test_low_stock_alerted", "1")
    elif level > threshold and alerted:
        set_setting("test_low_stock_alerted", "0")

def trim_bot_log_if_needed(
    max_bytes: int = 8 * 1024 * 1024,
    keep_bytes: int = 3 * 1024 * 1024,
):
    """
    Prevent bot.log created by nohup redirection from growing forever.
    Truncates in-place so the already-open append file descriptor remains usable.
    """
    path = BASE_DIR / "bot.log"
    try:
        if not path.exists():
            return
        size = path.stat().st_size
        if size <= max_bytes:
            return

        with path.open("rb") as f:
            f.seek(max(0, size - keep_bytes))
            tail = f.read()

        nl = tail.find(b"\n")
        if nl >= 0:
            tail = tail[nl + 1:]

        with path.open("wb") as f:
            f.write(b"--- bot.log trimmed; newest entries preserved ---\n")
            f.write(tail)

        if os.name != "nt":
            os.chmod(path, 0o600)
    except OSError:
        log.warning("bot.log size maintenance failed")

async def retry_staged_deliveries(app: Application):
    """Retry credentials safely staged before a prior Telegram/crash failure."""
    cutoff = db_dt(iran_now() - timedelta(seconds=30))
    with db() as c:
        rows = c.execute(
            "SELECT id FROM orders WHERE status=? AND COALESCE(is_gift,0)=0 "
            "AND (COALESCE(delivered_config,'')<>'' OR COALESCE(delivered_file_id,'')<>'') "
            "AND COALESCE(delivery_attempts,0)<5 AND updated_at<=? "
            "ORDER BY updated_at,id LIMIT 10",
            (APPROVED, cutoff),
        ).fetchall()
    for row in rows:
        try:
            await fulfill_approved_order(app, int(row["id"]), actor="recovery")
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("staged delivery retry failed order=%s", row["id"])


async def operations_watch_loop(app: Application):
    while True:
        try:
            # Heartbeat + scheduled backup run first: even if one later job
            # raises, the container is known alive and the backup window met.
            try:
                from .features.observability import record_heartbeat
                record_heartbeat({"task": "operations"})
            except Exception:
                log.warning("heartbeat failed", exc_info=True)
            try:
                from .features.backup import maybe_run_scheduled_backup
                await maybe_run_scheduled_backup(app.bot)
            except Exception:
                log.warning("scheduled backup pass failed", exc_info=True)
            trim_bot_log_if_needed()
            await retry_staged_deliveries(app)
            try:
                from .features.provision_queue import process_provision_queue
                await process_provision_queue(app)
            except Exception:
                log.warning("provision queue pass failed", exc_info=True)
            try:
                from .features.auto_renew import process_auto_renewals
                await process_auto_renewals(app.bot)
            except Exception:
                log.warning("auto-renew pass failed", exc_info=True)
            await process_expiry_notifications(app.bot)
            try:
                from .features.usage import process_usage_alerts
                await process_usage_alerts(app.bot)
            except Exception:
                log.warning("usage alert pass failed", exc_info=True)
            try:
                from .features.winback import process_winback
                await process_winback(app.bot)
            except Exception:
                log.warning("win-back pass failed", exc_info=True)
            try:
                from .features.trial_followup import process_trial_followup
                await process_trial_followup(app.bot)
            except Exception:
                log.warning("trial follow-up pass failed", exc_info=True)
            try:
                from .features.loyalty import process_loyalty_daily
                await run_in_thread(process_loyalty_daily)
            except Exception:
                log.warning("loyalty daily pass failed", exc_info=True)
            try:
                from .features.reconcile import process_reconcile
                await process_reconcile(app.bot)
            except Exception:
                log.warning("reconcile pass failed", exc_info=True)
            try:
                from .features.owner_alerts import process_owner_alerts
                await process_owner_alerts(app.bot)
            except Exception:
                log.warning("owner alert pass failed", exc_info=True)
            try:
                from .features.restore_drill import process_restore_drill
                await process_restore_drill(app.bot)
            except Exception:
                log.warning("restore drill pass failed", exc_info=True)
            await process_old_unpaid_orders(app.bot)
            await check_test_low_stock(app.bot)
            await process_ticket_sla(app.bot)
            for p in active_plans():
                await check_low_stock(app.bot, int(p["id"]))

            n = iran_now()
            today_key = n.strftime("%Y-%m-%d")
            if n.hour >= 23 and setting("last_daily_report") != today_key:
                daily_text = await run_in_thread(today_report_text)
                await app.bot.send_message(
                    ADMIN_USER_ID, premium_html(daily_text), parse_mode="HTML"
                )
                set_setting("last_daily_report", today_key)

            month_text, prev_key = await run_in_thread(month_report_text, current=False)
            jy, jm, jd = gregorian_to_jalali(n.year, n.month, n.day)
            if jd == 1 and n.hour >= 9 and setting("last_monthly_report") != prev_key:
                await app.bot.send_message(
                    ADMIN_USER_ID, premium_html(month_text), parse_mode="HTML"
                )
                set_setting("last_monthly_report", prev_key)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("operations_watch_loop error")
        await asyncio.sleep(OPERATIONS_CHECK_SECONDS)

async def _alert_stale_crypto_rate(app: Application) -> None:
    """One owner alert per day when the Toman rate is older than the window."""
    try:
        if not crypto_pay.rate_is_stale():
            return
        today = iran_now().strftime("%Y-%m-%d")
        if setting("crypto_rate_alerted", "") == today:
            return
        age = crypto_pay.rate_age_hours()
        age_text = "نامشخص" if age is None else f"{age:.1f} ساعت"
        await app.bot.send_message(
            ADMIN_USER_ID,
            premium_html(
                "⏳ <b>نرخ تتر قدیمی است</b>\n\n"
                f"💰 نرخ فعلی: <b>{money(crypto_pay.rate_toman())}</b> تومان\n"
                f"🕘 عمر نرخ: <b>{age_text}</b>\n"
                f"⚙️ سقف مجاز: <b>{crypto_pay.rate_max_age_hours()}</b> ساعت\n\n"
                "تا به‌روزرسانی نرخ، پرداخت کریپتو برای کاربران بسته است.\n"
                "از بخش «💠 پرداخت کریپتو ← نرخ تتر» نرخ را ذخیره کن."
            ),
            parse_mode="HTML",
        )
        set_setting("crypto_rate_alerted", today)
    except Exception:
        log.warning("crypto stale-rate alert failed", exc_info=True)


async def crypto_watch_loop(app: Application):
    """Poll the enabled chains and settle paid crypto orders.

    Runs inside the bot process so a single container is enough. Every step is
    guarded: an RPC outage or a database hiccup must never kill the loop, and
    must never be read as "nobody paid".
    """
    while True:
        try:
            if crypto_pay.enabled_flag() and crypto_pay.enabled_chains():
                stats = await asyncio.to_thread(crypto_pay.run_pass)
                if stats.get("transfers"):
                    log.info("crypto watcher pass: %s", stats)
                await crypto_pay.settle_pending_orders(app)
                await _alert_stale_crypto_rate(app)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("crypto_watch_loop error")
        await asyncio.sleep(CRYPTO_WATCH_SECONDS)


async def dashboard_watch_loop(app: Application):
    """Re-render every admin's opted-in live dashboard on a timer.

    An entry whose message can no longer be edited (deleted, blocked, or the
    admin navigated away) is dropped silently — a dashboard refresh must never
    surface an error to the admin.
    """
    while True:
        try:
            store = app.bot_data.get(LIVE_DASHBOARDS_KEY) or {}
            for uid, ref in list(store.items()):
                try:
                    await app.bot.edit_message_text(
                        chat_id=int(ref["chat_id"]),
                        message_id=int(ref["message_id"]),
                        text=premium_html(await run_in_thread(admin_stats_text)),
                        parse_mode="HTML",
                        reply_markup=admin_stats_kb(int(uid), live=True),
                    )
                except BadRequest as exc:
                    if "Message is not modified" in str(exc):
                        continue
                    store.pop(uid, None)
                except TelegramError:
                    store.pop(uid, None)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("dashboard_watch_loop error")
        await asyncio.sleep(DASHBOARD_REFRESH_SECONDS)


async def answer(q, text: str = "", alert: bool = False):
    try:
        await q.answer(text=text, show_alert=alert)
        return
    except TelegramError:
        pass
    # The callback router answers every press once to stop the button spinner,
    # and Telegram rejects a second answerCallbackQuery. A warning raised by a
    # handler after that used to vanish with no trace; deliver it as a short
    # reply instead so "nothing happens" cannot hide a refusal.
    if not text:
        return
    msg = getattr(q, "message", None)
    if msg is None:
        return
    try:
        await msg.reply_text(text)
    except TelegramError:
        pass

def filter_admin_keyboard(uid, kb):
    """Drop any `a:` button the given user's role cannot press.

    Menus filter themselves with _visible_rows, but sub-screens (order page,
    delivery history, delivery item, …) can include a restricted button. If the
    button is shown it must work, so every admin keyboard is filtered at the
    single render point (edit) as a final guarantee.
    """
    if kb is None or not uid or not getattr(kb, "inline_keyboard", None):
        return kb
    rows = []
    for row in kb.inline_keyboard:
        kept = []
        for button in row:
            data = getattr(button, "callback_data", "") or ""
            if data.startswith("a:") and not can_see(uid, data):
                continue
            kept.append(button)
        if kept:
            rows.append(kept)
    if not rows:
        return None
    return InlineKeyboardMarkup(rows)


async def edit(q, text: str, kb: Optional[InlineKeyboardMarkup] = None):
    text = premium_html(text)
    uid = getattr(getattr(q, "from_user", None), "id", None)
    if kb is not None:
        kb = filter_admin_keyboard(uid, kb)
    try:
        await q.edit_message_text(text, parse_mode="HTML", reply_markup=kb)
    except BadRequest as e:
        if "Message is not modified" in str(e):
            return
        try:
            await q.message.reply_text(text, parse_mode="HTML", reply_markup=kb)
        except TelegramError:
            pass

async def access_ok(update: Update) -> bool:
    u = update.effective_user
    chat = update.effective_chat
    if not u:
        return False

    # Sales/account/config data must never be handled in groups/channels.
    if chat and chat.type != "private":
        if update.effective_message:
            try:
                await update.effective_message.reply_text(
                    "🔒 برای امنیت حساب و کانفیگ، ربات فقط در گفت‌وگوی خصوصی قابل استفاده است."
                )
            except TelegramError:
                pass
        return False

    if is_admin(u.id):
        return True
    if blocked(u.id):
        if update.effective_message:
            await update.effective_message.reply_text("⛔ دسترسی شما به ربات مسدود شده.")
        return False
    if setting_on("maintenance"):
        if update.effective_message:
            await update.effective_message.reply_text("🛠 ربات موقتاً در حالت تعمیرات است.")
        return False
    # Forced channel join: last gate, so admins/blocked/maintenance keep priority.
    if force_join_enabled() and not await is_member(update.get_bot(), u.id):
        await require_join(update.get_bot(), u.id, reply=update.effective_message)
        return False
    return True

async def send_protected_credential(
    bot,
    uid: int,
    heading_html: str,
    config: str,
    filename: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
):
    """Send one credential atomically as a protected message or protected text file."""
    inline_text = premium_html(f"{heading_html}\n\n<code>{esc(config)}</code>")
    if len(config) <= 3000 and len(inline_text) <= 3900:
        await bot.send_message(
            uid,
            inline_text,
            parse_mode="HTML",
            protect_content=PROTECT_CONTENT,
            reply_markup=reply_markup,
        )
        return

    payload = io.BytesIO(config.encode("utf-8"))
    payload.name = filename
    await bot.send_document(
        uid,
        document=payload,
        filename=filename,
        caption=premium_html(
            f"{heading_html}\n\n"
            "به‌دلیل طول زیاد، کانفیگ به‌صورت فایل متنی محافظت‌شده ارسال شد."
        ),
        parse_mode="HTML",
        protect_content=PROTECT_CONTENT,
        reply_markup=reply_markup,
    )


async def send_delivery_payload(
    bot,
    uid: int,
    heading_html: str,
    text: str = "",
    file_id: str = "",
    file_type: str = "",
    filename: str = "zankode_order.txt",
    reply_markup=None,
) -> None:
    """Send one staged payload: text via protected credential, or a file with caption.

    Manual products can hand over a photo/document (license file, account sheet)
    with optional instructions. Long instructions that do not fit a caption are
    sent as a second protected message right after the file.
    """
    text = str(text or "")
    fid = str(file_id or "")
    if not fid:
        await send_protected_credential(
            bot, uid, heading_html, text, filename, reply_markup=reply_markup
        )
        return
    caption = heading_html
    remainder = ""
    if text:
        candidate = f"{heading_html}\n\n<code>{esc(text)}</code>"
        if len(candidate) <= 900:
            caption = candidate
        else:
            remainder = text
            caption = f"{heading_html}\n\n📎 فایل ضمیمه ارسال شد؛ توضیحات در پیام بعدی."
    markup = None if remainder else reply_markup
    if str(file_type or "").lower() == "photo":
        await bot.send_photo(
            uid, fid, caption=premium_html(caption), parse_mode="HTML",
            protect_content=PROTECT_CONTENT, reply_markup=markup,
        )
    else:
        await bot.send_document(
            uid, fid, caption=premium_html(caption), parse_mode="HTML",
            protect_content=PROTECT_CONTENT, reply_markup=markup,
        )
    if remainder:
        await send_protected_credential(
            bot, uid, "📄 <b>توضیحات سفارش</b>", remainder,
            "zankode_order_notes.txt", reply_markup=reply_markup,
        )


async def send_config(
    context, uid: int, oid: int, plan_title: str, config: str,
    *, file_id: str = "", file_type: str = "",
) -> bool:
    """Stage one credential/payload, deliver it, then atomically activate the service."""
    try:
        payload = stage_delivery_payload(oid, config, file_id, file_type)
    except Exception:
        log.exception("credential staging failed order=%s", oid)
        return False
    text = str(payload.get("text") or "")
    fid = str(payload.get("file_id") or "")
    ftype = str(payload.get("file_type") or "")
    try:
        await send_delivery_payload(
            context.bot,
            uid,
            f"🎉 <b>سفارش #{oid} آماده شد</b>\n📦 {esc(plan_title)}",
            text,
            file_id=fid,
            file_type=ftype,
            filename=f"zankode_order_{oid}.txt",
        )
    except TelegramError:
        log.exception("config payload delivery failed order=%s", oid)
        attempts = 0
        try:
            with db() as c:
                c.execute(
                    "UPDATE orders SET delivery_attempts=COALESCE(delivery_attempts,0)+1,updated_at=? WHERE id=?",
                    (now(), int(oid)),
                )
                row = c.execute("SELECT delivery_attempts FROM orders WHERE id=?", (int(oid),)).fetchone()
                attempts = int(row["delivery_attempts"] or 0) if row else 0
        except DATABASE_ERRORS:
            log.exception("failed to record delivery attempt order=%s", oid)
        if attempts == 5:
            try:
                await notify_admins(
                    context, CAP_RECEIPTS,
                    (
                        f"⚠️ <b>تحویل خودکار سفارش #{oid} متوقف شد</b>\n\n"
                        "پنج تلاش ارسال ناموفق بود. Credential همچنان به همین سفارش قفل است؛ "
                        "بعد از بررسی کاربر/تلگرام، از پنل ادمین Retry دستی بزن."
                    ),
                    parse_mode="HTML",
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("🧾 سفارش", callback_data=f"a:order:{oid}")
                    ]]),
                )
            except TelegramError:
                pass
        return False

    persisted = False
    for attempt in range(3):
        try:
            persisted = finalize_service_delivery(oid, text, owner_uid=uid)
            if persisted:
                break
        except DATABASE_ERRORS:
            log.exception("delivery persistence failed order=%s attempt=%s", oid, attempt + 1)
            await asyncio.sleep(0.15 * (attempt + 1))
        except Exception:
            log.exception("unexpected delivery persistence failure order=%s", oid)
            break

    if not persisted:
        # The secret already reached Telegram, so never release/reuse the same stock.
        audit(None, "delivery_persistence_critical", f"order={oid}")
        try:
            await context.bot.send_message(
                ADMIN_USER_ID,
                premium_html(
                    f"⚠️ <b>هشدار ثبت تحویل سفارش #{oid}</b>\n\n"
                    "کانفیگ به کاربر ارسال شد اما ثبت نهایی دیتابیس ناموفق بود. "
                    "این سفارش را دستی بررسی کن و همان کانفیگ را دوباره به موجودی برنگردان."
                ),
                parse_mode="HTML",
            )
        except TelegramError:
            pass

    try:
        await context.bot.send_message(
            uid,
            premium_html("✅ سرویس تحویل شد و داخل «💎 سرویس‌های من» ثبت شد."),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [user_button(
                    "💎 سرویس‌های من",
                    callback_data="u:services",
                    style="success",
                    icon_custom_emoji_id=CUSTOM_EMOJI_SERVICE_ID
                )],
                [user_button(
                    "👤 حساب من",
                    callback_data="u:account",
                    style="primary",
                    icon_custom_emoji_id=CUSTOM_EMOJI_ACCOUNT_ID
                )],
            ])
        )
    except TelegramError:
        log.warning("config delivered; final confirmation failed order=%s", oid)

    return True

def finalize_gift_order(oid: int, config: Optional[str] = None,
                        file_id: Optional[str] = None,
                        file_type: Optional[str] = None) -> str:
    """Finalize the *purchase* of a gift without starting service validity.

    Inventory gifts may already carry a reserved credential. XUI gifts intentionally
    carry no credential until the recipient redeems the code, so remote expiry starts
    at redemption rather than at the buyer's payment time.
    """
    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")
        o = c.execute(
            "SELECT id,user_id,status,is_gift,approved_at,purchased_at FROM orders WHERE id=?",
            (oid,)
        ).fetchone()
        if not o or not int(o["is_gift"] or 0):
            raise ValueError("gift order not found")

        existing = c.execute(
            "SELECT code FROM gift_codes WHERE order_id=?",
            (oid,)
        ).fetchone()
        if existing:
            code = str(existing["code"])
        else:
            code = ""
            for _ in range(30):
                candidate = "ZKG-" + secrets.token_hex(8).upper()
                cur = c.execute(
                    "INSERT OR IGNORE INTO gift_codes(order_id,buyer_user_id,code,status,created_at) "
                    "VALUES(?,?,?,'active',?)",
                    (oid, int(o["user_id"]), candidate, now())
                )
                if cur.rowcount == 1:
                    code = candidate
                    break
                same = c.execute("SELECT code FROM gift_codes WHERE order_id=?", (oid,)).fetchone()
                if same:
                    code = str(same["code"])
                    break
            if not code:
                raise RuntimeError("gift code generation failed")

        n = now()
        cur = c.execute(
            "UPDATE orders SET delivered_config=CASE WHEN ? IS NULL THEN delivered_config ELSE ? END,"
            "delivered_file_id=CASE WHEN ? IS NULL THEN delivered_file_id ELSE ? END,"
            "delivered_file_type=CASE WHEN ? IS NULL THEN delivered_file_type ELSE ? END,"
            "status=?,purchased_at=COALESCE(purchased_at,approved_at,?),completed_at=COALESCE(completed_at,?),updated_at=? "
            "WHERE id=? AND status IN (?,?)",
            (config, config, file_id, file_id, file_type, file_type,
             COMPLETED, n, n, n, oid, APPROVED, COMPLETED)
        )
        if cur.rowcount != 1:
            raise RuntimeError("gift order state changed concurrently")
        c.commit()
        return code
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()

async def complete_gift_with_config(context, oid: int, config: Optional[str] = None,
                                    *, file_id: Optional[str] = None,
                                    file_type: Optional[str] = None) -> bool:
    o = get_order(oid)
    if not o:
        return False
    try:
        code = finalize_gift_order(oid, config, file_id=file_id, file_type=file_type)
    except Exception:
        log.exception("gift critical finalization failed order=%s", oid)
        return False

    try:
        await context.bot.send_message(
            int(o["user_id"]),
            premium_html(
                f"🎁 <b>هدیه سفارش #{oid} آماده شد</b>\n\n"
                f"📦 {esc(o['plan_title'])}\n"
                "این کد را برای دریافت‌کننده بفرست:\n"
                f"<code>{esc(code)}</code>\n\n"
                "اعتبار سرویس از زمان دریافت هدیه فعال می‌شود.\n"
                "اگر این پیام پاک شد، کد هدیه داخل جزئیات سفارش شما هم باقی می‌ماند."
            ),
            parse_mode="HTML",
            protect_content=PROTECT_CONTENT,
            reply_markup=main_kb(int(o["user_id"]))
        )
    except TelegramError:
        log.warning("gift finalized but notification failed order=%s; code remains recoverable", oid)
    return True


def _xui_expiry_ms(o) -> int:
    exp = parse_db_dt(o["expires_at"])
    if not exp:
        return 0
    return int(exp.timestamp() * 1000)


def _xui_client_email(o, owner_uid: Optional[int] = None) -> str:
    root_id = service_root_id(int(o["id"]))
    if int(o["is_gift"] or 0):
        return f"zk_gift_{root_id}"
    owner = int(owner_uid or o["service_owner_user_id"] or o["user_id"])
    return f"zk_{owner}_{root_id}"


XUI_COMMENT_MAX = 250


def _one_line(value) -> str:
    return " ".join(str(value or "").split())


def xui_identity_label(owner_uid: int) -> str:
    """`tg <id> @username <full name>` — the identity half of a panel comment."""
    uid = max(0, int(owner_uid or 0))
    parts = [f"tg {uid}"]
    user = get_user(uid) if uid else None
    if user is not None:
        uname = _one_line(user["username"]).lstrip("@")
        if uname:
            parts.append(f"@{uname}")
        name = _one_line(user["full_name"])
        if name and name != str(uid):
            parts.append(name)
    return " ".join(parts)


def compose_xui_comment(head: str, middle: str, identity: str, limit: int = XUI_COMMENT_MAX) -> str:
    """Assemble `head | middle | identity`, trimming the middle when the cap bites.

    The head (service key) and the Telegram identity are kept; only the
    middle (alias / plan title) shrinks, so a long name can never push the
    customer identity out of the panel comment.
    """
    text = " | ".join(p for p in (head, middle, identity) if p)
    if len(text) <= limit:
        return text
    room = limit - len(head) - len(identity) - 6  # two " | " separators
    if middle and room > 0:
        short = middle[:room].rstrip(" |")
        if short:
            return " | ".join(p for p in (head, short, identity) if p)
    if head and identity:
        keep = max(0, limit - len(head) - 3)
        return f"{head} | {identity[:keep]}"
    return text[:limit]


def xui_client_comment(root_id: int, owner_uid: int, *, alias: Optional[str] = None) -> str:
    """The one canonical 3X-UI panel comment for a service.

    Create, renew and alias re-stamp all call this with the ROOT order id, so
    the panel string is identical wherever it was stamped from and always
    carries: brand, service key, alias (or plan title), plan title, and the
    customer identity (tg id, @username, name).
    """
    root_id = int(root_id)
    order = get_order(root_id)
    plan_title = _one_line(order["plan_title"] if order else "")
    if alias is None:
        try:
            alias = order["service_alias"] if order else ""
        except (KeyError, IndexError):
            alias = ""
    alias = _one_line(alias)
    head = f"{_one_line(brand())} | svc #{root_id}"
    middle = " | ".join(p for p in (alias, plan_title) if p)
    return compose_xui_comment(head, middle, xui_identity_label(owner_uid))


def xui_test_client_comment(owner_uid: int) -> str:
    """Panel comment for the free ``test-<uid>`` client."""
    return compose_xui_comment(f"{_one_line(brand())} | test account", "", xui_identity_label(owner_uid))


async def restamp_xui_comment(order_id: int) -> bool:
    """Push the canonical comment (+ tgId) to 3X-UI after an alias change."""
    root_id = service_root_id(int(order_id))
    svc = xui_service_for_order(root_id)
    order = get_order(root_id)
    if not svc or not order:
        return False
    xui = XUIClient()
    if not xui.configured:
        return False
    owner_uid = int(order["service_owner_user_id"] or order["user_id"])
    try:
        await xui.update_client(
            str(svc["client_email"]),
            tgId=max(0, owner_uid),
            comment=xui_client_comment(root_id, owner_uid),
        )
    except Exception as exc:
        log.warning("could not restamp xui comment for #%s: %s", root_id, exc)
        return False
    return True


async def _xui_credential(xui: XUIClient, sub_id: str, email: str) -> str:
    return await xui.delivery_credential(sub_id, email)


async def sync_xui_order_status(oid: int):
    root_id = service_root_id(int(oid))
    svc = xui_service_for_order(root_id)
    if not svc:
        return None
    xui = XUIClient()
    if not xui.configured:
        raise XUIError("تنظیمات XUI کامل نیست")
    try:
        status = await xui.status(str(svc["client_email"]))
    except Exception as exc:
        with db() as c:
            c.execute(
                "UPDATE xui_services SET last_error=?,last_sync_at=?,updated_at=? WHERE order_id=?",
                (str(exc)[:500], now(), now(), root_id)
            )
        raise
    update_xui_service_sync(
        root_id,
        total_bytes=status.total_bytes,
        expiry_ms=status.expiry_ms,
        ip_limit=status.limit_ip,
        used_bytes=status.used_bytes,
        enabled=status.enabled,
        last_error="",
    )
    if status.expiry_ms > 0:
        try:
            remote_dt = datetime.fromtimestamp(status.expiry_ms / 1000, tz=timezone.utc).astimezone(IRAN_TZ)
            with db() as c:
                c.execute(
                    "UPDATE orders SET expires_at=?,expiry_warned_at=NULL,expired_notified_at=NULL,expiry_remind_stage='',updated_at=? WHERE id=?",
                    (db_dt(remote_dt), now(), root_id),
                )
        except Exception:
            log.exception("failed to align local XUI expiry root_order=%s", root_id)
    return status


async def _ensure_xui_for_order(xui: XUIClient, o, *, owner_uid: int):
    """Create/recover/renew the one canonical remote client for an order."""
    oid = int(o["id"])
    root_id = service_root_id(oid)
    _, target_expiry = prepare_service_activation(oid, owner_uid=owner_uid)
    target_ms = int(target_expiry.timestamp() * 1000) if target_expiry else 0
    inbound_ids = order_xui_inbound_ids(o)
    if not inbound_ids:
        raise XUIError("Inbound ID برای این سفارش تعیین نشده است")
    total_bytes = bytes_from_gb(order_xui_traffic_gb(o))
    ip_limit = order_xui_ip_limit(o)
    svc = xui_service_for_order(root_id)

    if int(o["renew_parent_order_id"] or 0):
        if not svc:
            raise XUIError("سرویس اصلی 3X-UI برای تمدید پیدا نشد")
        email = str(svc["client_email"])
        if o["remote_applied_at"]:
            status = await xui.status(email)
            # If an admin manually shortened the client after payment but before
            # delivery retry, restore the deterministic paid target.
            if int(status.expiry_ms or 0) != target_ms or int(status.total_bytes or 0) != total_bytes or int(status.limit_ip or 0) != ip_limit:
                status = await xui.renew_client(
                    email,
                    target_expiry_ms=target_ms,
                    total_bytes=total_bytes,
                    limit_ip=ip_limit,
                    reset_traffic=False,
                    tg_id=owner_uid,
                    comment=xui_client_comment(root_id, owner_uid),
                )
        else:
            # Reconcile before mutating. If the previous process crashed after the
            # remote renewal but before writing remote_applied_at, the exact paid
            # target already proves the renewal reached 3X-UI. In that case we
            # recover state without resetting traffic a second time.
            current = await xui.status(email)
            already_applied = (
                int(current.expiry_ms or 0) == target_ms
                and int(current.total_bytes or 0) == total_bytes
                and int(current.limit_ip or 0) == ip_limit
            )
            if already_applied:
                status = current
            else:
                status = await xui.renew_client(
                    email,
                    target_expiry_ms=target_ms,
                    total_bytes=total_bytes,
                    limit_ip=ip_limit,
                    reset_traffic=True,
                    tg_id=owner_uid,
                    comment=xui_client_comment(root_id, owner_uid),
                )
            stamp = now()
            with db() as c:
                c.execute("UPDATE orders SET remote_applied_at=?,updated_at=? WHERE id=?", (stamp, stamp, oid))
        sub_id = status.sub_id or str(svc["sub_id"] or "")
        inbound_ids = status.inbound_ids or parse_inbound_ids(str(svc["inbound_ids"] or "")) or inbound_ids
        upsert_xui_service(
            root_id, owner_uid, int(o["plan_id"]) if o["plan_id"] else None, email,
            str(svc["client_uuid"] or ""), sub_id, inbound_ids,
            status.total_bytes, status.expiry_ms, status.limit_ip,
            remote_status="active" if status.enabled else "disabled",
            used_bytes=status.used_bytes,
        )
        return email, sub_id

    email = str(svc["client_email"]) if svc else _xui_client_email(o, owner_uid)
    if svc and o["remote_applied_at"]:
        status = await xui.status(email)
        sub_id = status.sub_id or str(svc["sub_id"] or "")
        upsert_xui_service(
            root_id, owner_uid, int(o["plan_id"]) if o["plan_id"] else None, email,
            str(svc["client_uuid"] or ""), sub_id, status.inbound_ids or inbound_ids,
            status.total_bytes, status.expiry_ms, status.limit_ip,
            remote_status="active" if status.enabled else "disabled", used_bytes=status.used_bytes,
        )
        return email, sub_id

    provisioned = await xui.create_client(
        email=email,
        inbound_ids=inbound_ids,
        total_bytes=total_bytes,
        expiry_ms=target_ms,
        limit_ip=ip_limit,
        tg_id=owner_uid,
        comment=xui_client_comment(root_id, owner_uid),
        flow=os.getenv("XUI_DEFAULT_FLOW", "").strip(),
    )
    upsert_xui_service(
        root_id, owner_uid, int(o["plan_id"]) if o["plan_id"] else None, provisioned.email,
        provisioned.uuid, provisioned.sub_id, provisioned.inbound_ids,
        provisioned.total_bytes, provisioned.expiry_ms, provisioned.limit_ip,
    )
    with db() as c:
        c.execute("UPDATE orders SET remote_applied_at=?,updated_at=? WHERE id=?", (now(), now(), oid))
    return provisioned.email, provisioned.sub_id


async def provision_xui_order(context, oid: int, actor: str = "system") -> bool:
    o = get_order(oid)
    if not o or o["status"] != APPROVED or not order_is_xui(o):
        return False

    # Gift purchase creates only a voucher. The remote client is created when the
    # recipient redeems it so service validity starts at the correct moment.
    if int(o["is_gift"] or 0):
        return await complete_gift_with_config(context, oid, None)

    xui = XUIClient()
    if not xui.configured:
        audit(None, "xui_not_configured", f"order={oid}")
        try:
            await context.bot.send_message(
                ADMIN_USER_ID,
                premium_html(
                    f"⚠️ <b>سفارش XUI #{oid} آماده ساخت است اما اتصال 3X-UI تنظیم نشده.</b>\n\n"
                    "XUI_PANEL_URL و XUI_API_TOKEN را در .env تنظیم کن. Subscription URL اختیاری است."
                ),
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🧾 سفارش", callback_data=f"a:order:{oid}")]])
            )
        except TelegramError:
            pass
        return False

    try:
        owner_uid = int(o["service_owner_user_id"] or o["user_id"])
        email, sub_id = await _ensure_xui_for_order(xui, o, owner_uid=owner_uid)
        credential = await _xui_credential(xui, sub_id, email)
        delivered = await send_config(context, owner_uid, oid, o["plan_title"], credential)
        if not delivered:
            return False
        audit(
            int(o["user_id"]) if actor != "admin" else None,
            "xui_auto_deliver",
            f"order={oid};root={service_root_id(oid)};client={email};actor={actor}",
        )
        if get_order(oid) and get_order(oid)["status"] == COMPLETED:
            await notify_referral_qualified(context, int(o["user_id"]), oid)
        return True
    except XUIError as exc:
        log.warning("XUI provision failed order=%s: %s", oid, exc)
        root_id = service_root_id(oid)
        with db() as c:
            c.execute(
                "UPDATE xui_services SET last_error=?,updated_at=? WHERE order_id=?",
                (str(exc)[:500], now(), root_id)
            )
        audit(None, "xui_provision_failed", f"order={oid};error={str(exc)[:200]}")
        try:
            await context.bot.send_message(
                ADMIN_USER_ID,
                premium_html(
                    f"⚠️ <b>تحویل خودکار XUI سفارش #{oid} ناموفق بود</b>\n\n"
                    f"{esc(str(exc))}\n\nسفارش در وضعیت تأییدشده باقی ماند و دوباره قابل تلاش است."
                ),
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔄 تلاش مجدد XUI", callback_data=f"a:xretry:{oid}")],
                    [InlineKeyboardButton("🧾 سفارش", callback_data=f"a:order:{oid}")],
                ])
            )
        except TelegramError:
            pass
        return False
    except Exception:
        log.exception("unexpected XUI provision failure order=%s", oid)
        audit(None, "xui_provision_exception", f"order={oid}")
        return False


async def redeem_gift_service(context, gift_row, recipient_uid: int) -> bool:
    """Activate a reserved gift for its recipient with crash-safe ownership."""
    gid = int(gift_row["id"])
    oid = int(gift_row["order_id"])
    o = get_order(oid)
    if not o or o["status"] != COMPLETED or not int(o["is_gift"] or 0):
        return False

    credential = str(o["delivered_config"] or "")
    gift_file = str(o["delivered_file_id"] or "")
    gift_file_type = str(o["delivered_file_type"] or "")
    try:
        if order_is_xui(o):
            xui = XUIClient()
            if not xui.configured:
                raise XUIError("اتصال 3X-UI برای فعال‌سازی هدیه تنظیم نشده است")
            email, sub_id = await _ensure_xui_for_order(xui, o, owner_uid=int(recipient_uid))
            credential = await _xui_credential(xui, sub_id, email)
        if not credential and not gift_file:
            raise RuntimeError("credential for gift is not available")

        # Durable ownership first. If Telegram fails after this point, the recipient
        # can reopen My Services and retrieve the credential without losing the gift.
        finalize_service_delivery(oid, credential, owner_uid=int(recipient_uid))
        finish_gift_redeem(gid, True)
        audit(recipient_uid, "gift_redeem", f"gift={gid};order={oid}")

        try:
            await send_delivery_payload(
                context.bot,
                int(recipient_uid),
                "🎉 <b>هدیه شما فعال شد</b>\n" f"📦 {esc(o['plan_title'])}",
                credential,
                file_id=gift_file,
                file_type=gift_file_type,
                filename=f"zankode_gift_{gid}.txt",
                reply_markup=main_kb(int(recipient_uid)),
            )
        except TelegramError:
            log.warning("gift activated but Telegram delivery failed gift=%s user=%s", gid, recipient_uid)
        try:
            await context.bot.send_message(
                int(gift_row["buyer_user_id"]),
                f"🎁 هدیه سفارش #{oid} توسط کاربر <code>{int(recipient_uid)}</code> فعال شد.",
                parse_mode="HTML"
            )
        except TelegramError:
            pass
        return True
    except Exception as exc:
        log.exception("gift activation failed gift=%s order=%s", gid, oid)
        audit(recipient_uid, "gift_redeem_failed", f"gift={gid};order={oid};error={str(exc)[:180]}")
        # Keep `redeeming` for XUI partial failures so only the same recipient can
        # resume the deterministic remote operation with the same gift code.
        if not order_is_xui(o):
            finish_gift_redeem(gid, False)
        return False


async def delete_xui_service(oid: int) -> bool:
    root_id = service_root_id(int(oid))
    svc = xui_service_for_order(root_id)
    if not svc:
        return False
    xui = XUIClient()
    if not xui.configured:
        raise XUIError("تنظیمات XUI کامل نیست")
    await xui.delete_client(str(svc["client_email"]))
    with db() as c:
        c.execute(
            "UPDATE xui_services SET remote_status='deleted',last_sync_at=?,last_error='',updated_at=? WHERE order_id=?",
            (now(), now(), root_id)
        )
    audit(None, "xui_client_delete", f"order={oid};root={root_id};client={svc['client_email']}")
    return True


async def bulk_apply_plan_inbounds(pid: int, inbound_ids: list[int], actor: Optional[int] = None) -> dict:
    """Push one inbound set onto every live 3X-UI client of a plan.

    The plan default is updated too, so later purchases inherit the same set.
    Each client is reconciled independently: attach missing, detach extra.
    """
    ids = [int(x) for x in inbound_ids if int(x) > 0]
    if not ids:
        raise XUIError("حداقل یک Inbound ID معتبر لازم است")
    plan = get_plan(int(pid))
    if not plan or not plan_is_xui(plan):
        raise XUIError("این پلن حالت تحویل 3X-UI ندارد")

    xui = XUIClient()
    if not xui.configured:
        raise XUIError("تنظیمات XUI کامل نیست")

    rows = xui_services_for_plan(int(pid))
    ok = 0
    failed = 0
    errors: list[str] = []
    for row in rows:
        email = str(row["client_email"] or "")
        oid = int(row["order_id"])
        if not email:
            failed += 1
            errors.append(f"#{oid}: شناسه کلاینت خالی است")
            continue
        try:
            await xui.reconcile_inbounds(email, ids)
        except Exception as exc:
            failed += 1
            errors.append(f"#{oid}: {str(exc)[:120]}")
            try:
                set_xui_service_error(oid, str(exc))
            except DATABASE_ERRORS:
                log.exception("bulk inbound error persist failed order=%s", oid)
            continue
        set_xui_service_inbounds(oid, ids)
        ok += 1

    set_plan_inbound_ids(int(pid), ids)
    audit(
        actor,
        "plan_bulk_inbounds",
        f"plan={pid};ids={','.join(str(x) for x in ids)};ok={ok};failed={failed}",
    )
    return {
        "plan_id": int(pid),
        "inbound_ids": ids,
        "total": len(rows),
        "ok": ok,
        "failed": failed,
        "errors": errors[:5],
    }


async def fulfill_approved_order(context, oid: int, actor: str = "system") -> bool:
    o = get_order(oid)
    if not o or o["status"] != APPROVED:
        return False

    # Crash/retry path: once a credential is staged it is the only credential that
    # may ever be delivered for this order, regardless of later stock/plan changes.
    staged_text = str(o["delivered_config"] or "")
    staged_file = str(o["delivered_file_id"] or "")
    if (staged_text or staged_file) and not int(o["is_gift"] or 0):
        delivered = await send_config(
            context, int(o["service_owner_user_id"] or o["user_id"]), oid,
            o["plan_title"], staged_text,
            file_id=staged_file, file_type=str(o["delivered_file_type"] or ""),
        )
        if delivered:
            commit_stock_for_order(oid)
            await notify_referral_qualified(context, int(o["user_id"]), oid)
        return delivered

    if order_is_xui(o):
        delivered = await provision_xui_order(context, oid, actor=actor)
        if not delivered and actor != "outbox":
            # Panel down / provisioning error: queue it so the operations loop
            # retries instead of leaving a paid order undelivered.
            try:
                from .features.provision_queue import enqueue

                enqueue(oid, f"provision_failed;actor={actor}")
            except Exception:
                log.warning("provision queue enqueue failed order=%s", oid, exc_info=True)
        if delivered and int(o["is_gift"] or 0):
            await notify_referral_qualified(context, int(o["user_id"]), oid)
        return delivered

    # Manual/general products never draw from stock and never auto-deliver: the
    # admin hand-fulfills each paid order (text, file, or any external product).
    if not order_is_manual(o) and setting_on("auto_delivery") and o["plan_id"]:
        cfg = pop_stock(int(o["plan_id"]), oid)
        if cfg:
            if int(o["is_gift"] or 0):
                delivered = await complete_gift_with_config(context, oid, cfg)
            else:
                delivered = await send_config(context, int(o["user_id"]), oid, o["plan_title"], cfg)
            if delivered:
                commit_stock_for_order(oid)
                audit(int(o["user_id"]) if actor != "admin" else None, "auto_deliver", f"order={oid};actor={actor}")
                await notify_referral_qualified(context, int(o["user_id"]), oid)
                await check_low_stock(context.bot, int(o["plan_id"]))
                return True
            release_stock_for_order(oid)
            return False

    await notify_admins(
        context, CAP_RECEIPTS,
        f"📤 سفارش #{oid} پرداخت شده ولی نیاز به تحویل دستی دارد.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("📤 ارسال کانفیگ", callback_data=f"a:deliver:{oid}")],
            [InlineKeyboardButton("🧾 سفارش", callback_data=f"a:order:{oid}")],
        ]),
        kind="deliver", entity_id=oid,
    )
    return False

async def send_wallet_topup_admin(context, tid: int):
    t = get_wallet_topup(tid)
    if not t or not t["receipt_file_id"]:
        return
    caption = (
        f"💳 <b>شارژ کیف پول #{tid}</b>\n\n"
        f"👤 {esc(t['full_name'])}\n🆔 <code>{t['user_id']}</code>\n"
        f"💰 مبلغ شارژ: <b>{money(t['amount'])}</b>"
    )
    try:
        await notify_admins_photo(
            context, CAP_WALLETS, t["receipt_file_id"], caption,
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ تأیید شارژ", callback_data=f"a:wapprove:{tid}", style="success"),
                InlineKeyboardButton("❌ رد", callback_data=f"a:wreject:{tid}", style="danger"),
            ]]),
            kind="topup", entity_id=tid,
        )
    except TelegramError:
        log.exception("wallet topup admin send failed")

async def send_receipt_admin(context, oid: int):
    o = get_order(oid)
    if not o:
        return
    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ تأیید", callback_data=f"a:approve:{oid}"),
            InlineKeyboardButton("❌ رد", callback_data=f"a:reject:{oid}"),
        ],
        [InlineKeyboardButton("🔎 جزئیات", callback_data=f"a:order:{oid}")],
    ])
    try:
        await notify_admins_photo(
            context, CAP_RECEIPTS, o["receipt_file_id"], admin_order_text(o), reply_markup=kb,
            kind="receipt", entity_id=oid,
        )
    except TelegramError:
        log.exception("send receipt admin failed")

# Extracted modules re-exported so `from .services import *` keeps its surface.
from .features.ticket_service import send_ticket_reply, process_ticket_sla  # noqa: E402,F401
from .features.backup_service import backup_db, _build_backup_file, _dump_postgres_backup  # noqa: E402,F401
