# -*- coding: utf-8 -*-
"""One follow-up after a free test account, with a first-purchase discount.

The trial is the shop's best sales pitch, but nothing used to happen after it
ended. This pass messages the trial user a few days after expiry (``trial_followup_days``)
with a personal one-use percentage coupon, and never messages twice, never
nudges someone who already bought, admins, blocked users or a trial that is
still running.

Dedupe lives in the ``audit`` table (``action='trial_followup'``), like the
win-back pass.
"""

from __future__ import annotations

from datetime import timedelta

from ..config import *  # noqa: F401,F403
from ..settings_schema import setting_int
from ..storage import COMPLETED, audit, db, setting_on, user_wants_reminders
from ..utils import iran_now, parse_db_dt

MAX_SENDS_PER_RUN = 50
ACTION = "trial_followup"


def _days() -> int:
    return max(0, min(30, setting_int("trial_followup_days", 2)))


def _percent() -> int:
    return max(0, min(90, setting_int("trial_followup_percent", 10)))


def _trial_days() -> float:
    """How long the free test lasts according to the test settings.

    Only 3X-UI trials carry a duration (``test_xui_days``); inventory trials
    have no expiry, so the follow-up is measured from the claim itself.
    """
    try:
        from ..storage import setting

        value = float(str(setting("test_xui_days", "1") or 1).replace(",", "."))
    except Exception:
        value = 1.0
    return max(0.0, value)


def already_nudged(uid: int) -> bool:
    try:
        with db() as c:
            row = c.execute(
                "SELECT 1 FROM audit WHERE action=? AND details LIKE ? LIMIT 1",
                (ACTION, f"uid={int(uid)};%"),
            ).fetchone()
    except Exception:
        return False
    return row is not None


def _bought(uid: int) -> bool:
    try:
        with db() as c:
            row = c.execute(
                "SELECT 1 FROM orders WHERE user_id=? AND status=? LIMIT 1",
                (int(uid), COMPLETED),
            ).fetchone()
    except Exception:
        return False
    return row is not None


def _claims():
    with db() as c:
        return c.execute(
            "SELECT tc.*, u.is_blocked FROM test_claims tc "
            "JOIN users u ON u.user_id = tc.user_id"
        ).fetchall()


async def process_trial_followup(bot) -> int:
    """One coupon-carrying follow-up per trial user, a few days after expiry."""
    if _percent() <= 0:
        return 0
    from ..ui import is_admin, user_button

    n = iran_now()
    follow_days = _days()
    percent = _percent()
    trial_days = _trial_days()
    sent = 0
    for claim in _claims():
        if sent >= MAX_SENDS_PER_RUN:
            break
        uid = int(claim["user_id"])
        if int(claim["is_blocked"] or 0):
            continue
        if not user_wants_reminders(uid):
            continue
        try:
            if is_admin(uid):
                continue
        except Exception:
            pass
        claimed_at = parse_db_dt(claim["claimed_at"])
        if claimed_at is None:
            continue
        mode = str(claim["mode"] or "inventory")
        window = timedelta(days=(trial_days if mode == "xui" else 0.0) + follow_days)
        if n < claimed_at + window:
            continue
        if already_nudged(uid) or _bought(uid):
            continue
        from .coupon_store import issue_personal_coupon

        code = issue_personal_coupon(uid, percent, 7, prefix="TS")
        lines = [
            "🧪 <b>اکانت تست‌ت تموم شد</b>",
            "",
            "اگر تست برایت کار کرد، همین حالا سرویس اصلی‌ات را بگیر.",
            "",
        ]
        if code:
            lines.extend([
                f"🎟 کد تخفیف <b>{percent}٪</b> اولین خرید: <code>{code}</code>",
                "⏳ اعتبار کد: <b>۷</b> روز • یک‌بار مصرف",
                "",
            ])
        lines.append("از منوی خرید، پلن مناسب را انتخاب کن.")
        try:
            await bot.send_message(
                uid,
                premium_html("\n".join(lines)),
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([
                    [user_button("🛍 خرید سرویس", callback_data="u:plans", style="success")],
                    [user_button("🏠 منوی اصلی", callback_data="u:home", style="danger")],
                ]),
            )
        except TelegramError:
            continue
        except Exception:
            continue
        audit(uid, ACTION, f"uid={uid};code={code}")
        sent += 1
    return sent
