# -*- coding: utf-8 -*-
"""Application bootstrap and Telegram handler registration."""

import os

from . import config as cfg
from .config import *
from .utils import validate_config
from .storage import (
    init_db, database_integrity_check, recover_stale_reservations,
    recover_incomplete_gift_redemptions, setting,
)
from .rtlbot import RTLBot
from .services import operations_watch_loop, crypto_watch_loop, dashboard_watch_loop
from .payments.cards import ensure_legacy_card
from .payments.crypto import enabled_chains as crypto_enabled_chains
from .payments.crypto import persistence_warning as crypto_persistence_warning
from .payments.crypto import ensure_ledger_database as crypto_ensure_ledger_db
from .payments.crypto import settings_summary as crypto_settings_summary
from .payments.crypto import crypto_db_url
from .forcejoin import on_chat_member_update
from .handlers.commands import (
    start, cmd_account, cmd_emoji, cmd_ref, cmd_id, cmd_admin, cmd_cancel, cmd_backup,
    cmd_lang,
)
from .handlers.router import callbacks
from .handlers.messages import receipt_photo, messages
from .handlers.admin_views import schedule_unfinished_broadcasts

async def errors(update: object, context: ContextTypes.DEFAULT_TYPE):
    log.exception("Unhandled error", exc_info=context.error)
    try:
        from .features.observability import record_error

        record_error(context.error, where="unhandled")
    except Exception:
        pass
    if isinstance(update, Update) and update.effective_chat:
        try:
            await context.bot.send_message(update.effective_chat.id, "⚠️ خطای موقت؛ دوباره امتحان کن.")
        except TelegramError: pass

async def post_init(app: Application):
    saved_pool = [
        x.strip()
        for x in setting("premium_emoji_pool", "").split(",")
        if x.strip()
    ]

    fallback_ids = [
        CUSTOM_EMOJI_SHOP_ID,
        CUSTOM_EMOJI_ACCOUNT_ID,
        CUSTOM_EMOJI_SERVICE_ID,
        CUSTOM_EMOJI_ORDERS_ID,
        CUSTOM_EMOJI_SUPPORT_ID,
        CUSTOM_EMOJI_RECEIPT_ID,
        CUSTOM_EMOJI_COUPON_ID,
    ]

    configured_emoji_ids = list(dict.fromkeys(saved_pool or fallback_ids))

    if USE_CUSTOM_EMOJI and configured_emoji_ids:
        try:
            stickers = await app.bot.get_custom_emoji_stickers(configured_emoji_ids)

            valid_custom_emoji_ids = {
                str(s.custom_emoji_id)
                for s in stickers
                if getattr(s, "custom_emoji_id", None)
            }

            animated_custom_emoji_ids = {
                str(s.custom_emoji_id)
                for s in stickers
                if getattr(s, "custom_emoji_id", None)
                and (
                    bool(getattr(s, "is_animated", False))
                    or bool(getattr(s, "is_video", False))
                )
            }

            animated_ordered = [
                eid for eid in configured_emoji_ids
                if eid in animated_custom_emoji_ids
            ]
            valid_ordered = [
                eid for eid in configured_emoji_ids
                if eid in valid_custom_emoji_ids
            ]
            premium_emoji_pool = animated_ordered or valid_ordered

            cfg.VALID_CUSTOM_EMOJI_IDS.clear()
            cfg.VALID_CUSTOM_EMOJI_IDS.update(valid_custom_emoji_ids)
            cfg.ANIMATED_CUSTOM_EMOJI_IDS.clear()
            cfg.ANIMATED_CUSTOM_EMOJI_IDS.update(animated_custom_emoji_ids)
            cfg.PREMIUM_EMOJI_POOL.clear()
            cfg.PREMIUM_EMOJI_POOL.extend(premium_emoji_pool)

            log.info(
                "Premium Emoji: %s valid, %s animated/video, %s configured",
                len(cfg.VALID_CUSTOM_EMOJI_IDS),
                len(cfg.ANIMATED_CUSTOM_EMOJI_IDS),
                len(configured_emoji_ids),
            )

            if not cfg.VALID_CUSTOM_EMOJI_IDS:
                log.warning(
                    "No configured Custom Emoji IDs were accepted. "
                    "Unicode fallback remains active."
                )
            elif not cfg.ANIMATED_CUSTOM_EMOJI_IDS:
                log.warning(
                    "Custom Emoji IDs are valid but none reported animated/video; "
                    "Premium static icons will be used."
                )

        except TelegramError:
            cfg.VALID_CUSTOM_EMOJI_IDS.clear()
            cfg.ANIMATED_CUSTOM_EMOJI_IDS.clear()
            cfg.PREMIUM_EMOJI_POOL.clear()
            log.exception(
                "Premium Custom Emoji validation failed; safe Unicode fallback enabled."
            )
    else:
        cfg.VALID_CUSTOM_EMOJI_IDS.clear()
        cfg.ANIMATED_CUSTOM_EMOJI_IDS.clear()
        cfg.PREMIUM_EMOJI_POOL.clear()

    # Record the boot time for the status screen; heartbeat comes from the loop.
    try:
        from .storage import set_setting
        from .utils import now as _now
        set_setting("bot_started_at", _now())
    except Exception:
        pass

    # Maintenance must start even if an optional Telegram startup call fails.
    if "operations_task" not in app.bot_data:
        app.bot_data["operations_task"] = asyncio.create_task(operations_watch_loop(app), name="operations-watch")
    # Announce what changed since the last released version (owner + admins).
    # Runs after maintenance starts and swallows its own errors: a broken
    # CHANGELOG or an unreachable Telegram must never delay boot.
    try:
        from .features.release_notes import notify_release
        notified = await notify_release(app)
        if notified:
            log.info("announced release notes for %s", notified)
    except Exception:
        log.exception("release notification failed")
    try:
        resumed = schedule_unfinished_broadcasts(app)
        if resumed:
            log.warning("resumed %s unfinished broadcast job(s)", resumed)
    except Exception:
        log.exception("could not resume unfinished broadcasts")
    # The crypto watcher is its own task: a slow chain RPC must never delay
    # receipts, deliveries or reports.
    if "crypto_task" not in app.bot_data:
        app.bot_data["crypto_task"] = asyncio.create_task(crypto_watch_loop(app), name="crypto-watch")
        if setting("crypto_enabled", "0") == "1" and not crypto_enabled_chains():
            log.warning(
                "crypto payments are enabled in the panel but no chain is ready "
                "(missing xpub in .env); buyers will not be offered crypto"
            )
    # Optional config portal HTTP server (PORTAL_ENABLED=1 or portal_base_url).
    try:
        from .features.portal import maybe_start_portal_server
        portal_base = maybe_start_portal_server()
        if portal_base:
            log.info("config portal ready at %s", portal_base)
    except Exception:
        log.warning("config portal did not start", exc_info=True)

    # Re-renders admins' opted-in live dashboards; no-ops when none are live.
    if "dashboard_task" not in app.bot_data:
        app.bot_data["dashboard_task"] = asyncio.create_task(
            dashboard_watch_loop(app), name="dashboard-watch"
        )

    try:
        # Only /start is visible in Telegram's command menu.
        # Hidden handlers remain registered; no functionality is removed.
        await app.bot.set_my_commands([
            BotCommand("start", "شروع ربات"),
        ])
        me = await app.bot.get_me()
        log.info("Bot started @%s id=%s | Premium Everything Mode=ON", me.username, me.id)
    except TelegramError:
        log.warning("post_init telegram call failed; maintenance loop is still active")

async def _stop_operations_task(app: Application):
    for key in ("operations_task", "crypto_task", "dashboard_task"):
        task = app.bot_data.get(key)
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


async def post_stop(app: Application):
    # Stop our raw maintenance task before the Bot request layer is shut down.
    await _stop_operations_task(app)
    try:
        from .features.portal import stop_portal_server
        stop_portal_server()
    except Exception:
        pass


async def post_shutdown(app: Application):
    # Idempotent safety net for unusual shutdown paths.
    await _stop_operations_task(app)


def main():
    """Initialize the database, register Telegram handlers, and start polling."""
    if os.name != "nt":
        try:
            os.umask(0o077)
        except OSError:
            pass

    validate_config()
    init_db()
    database_integrity_check()
    recover_stale_reservations()
    # Import a pre-existing single card setting into the card table once, so an
    # upgraded shop keeps taking card-to-card payments.
    if ensure_legacy_card():
        log.info("imported the legacy card setting as the first payment card")
    warning = crypto_persistence_warning()
    if warning:
        log.error("crypto payments: %s", warning)
    # The ledger lives in its own database; payments_core only creates its
    # tables. On a clean server the database is missing, so create it now
    # instead of logging "database does not exist" on every write for months.
    ledger_problem = crypto_ensure_ledger_db()
    if ledger_problem:
        log.error("crypto payments: %s", ledger_problem)
    # One masked line, so an operator (or a deploy check) can tell from the logs
    # whether the payment env actually reached the container. Values are never
    # printed: an xpub is watch-only but a leaked API key is still a leaked key.
    try:
        summary = crypto_settings_summary()
        log.info(
            "crypto config: network=%s enabled=%s chains=%s rate=%s invoice_db=%s "
            "trongrid_key=%s tronscan_key=%s",
            summary["network"],
            "on" if summary["enabled"] else "off",
            ",".join(summary["enabled_chains"]) or "none",
            summary["rate"] or "unset",
            crypto_db_url(),
            "set" if os.getenv("PAYMENTS_TRONGRID_API_KEY", "").strip() else "MISSING",
            "set" if os.getenv("PAYMENTS_TRONSCAN_API_KEY", "").strip() else "MISSING",
        )
    except Exception:                        # pragma: no cover - never block startup
        log.exception("could not summarise the crypto configuration")
    recovered_gifts = recover_incomplete_gift_redemptions()
    if recovered_gifts:
        log.warning("Recovered %s crash-interrupted gift redemption(s)", recovered_gifts)
    database_integrity_check()

    app = (
        Application.builder()
        # RTLBot rewrites outgoing text so Latin/numeric fragments keep their
        # order inside Persian messages; see zankode/rtlbot.py.
        .bot(RTLBot(BOT_TOKEN.strip()))
        .post_init(post_init)
        .post_stop(post_stop)
        .post_shutdown(post_shutdown)
        .build()
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("lang", cmd_lang))
    app.add_handler(CommandHandler("account", cmd_account))
    app.add_handler(CommandHandler("emoji", cmd_emoji))
    app.add_handler(CommandHandler("ref", cmd_ref))
    app.add_handler(CommandHandler("id", cmd_id))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CommandHandler("backup", cmd_backup))

    app.add_handler(CallbackQueryHandler(callbacks))

    # Real-time join/leave events for the forced-join gate (bot must be channel admin).
    app.add_handler(ChatMemberHandler(on_chat_member_update, ChatMemberHandler.CHAT_MEMBER))

    # Receipt photos must be handled before generic messages.
    app.add_handler(MessageHandler(filters.PHOTO, receipt_photo), group=0)

    # Other messages: text, documents, videos, and similar content.
    app.add_handler(
        MessageHandler(~filters.COMMAND & ~filters.PHOTO, messages),
        group=1,
    )

    app.add_error_handler(errors)

    log.info("Starting polling...")
    app.run_polling(
        drop_pending_updates=False,
        allowed_updates=["message", "callback_query", "chat_member"],
    )
