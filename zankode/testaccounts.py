# -*- coding: utf-8 -*-
"""Free test-account issuance, configurable to either delivery mode.

Two modes, mirroring how plans work:

- ``inventory`` — hand out a pre-uploaded config from ``test_inventory``.
  Nothing is created on the panel; the quota is only a label.
- ``3x-ui``    — create a real client on the configured inbounds with a real
  traffic quota and expiry, so the cap is actually enforced by X-Ray.

The one-per-Telegram-ID rule is enforced in both modes by ``test_claims``.
"""

import time

from .config import *
from .utils import *
from .storage import (
    audit,
    get_plan_category,
    get_test_claim,
    plan_has_no_expiry,
    plan_is_manual,
    plans_for_product,
    pop_test_stock_for_user,
    products_with_plans,
    record_test_claim_xui,
    setting,
    setting_on,
    test_stock_count,
)

TEST_MODE_INVENTORY = "inventory"
TEST_MODE_XUI = "xui"


def test_mode() -> str:
    mode = str(setting("test_mode", TEST_MODE_INVENTORY) or "").strip().lower()
    return TEST_MODE_XUI if mode == TEST_MODE_XUI else TEST_MODE_INVENTORY


def test_is_xui() -> bool:
    return test_mode() == TEST_MODE_XUI


def test_inbound_ids() -> list[int]:
    from .storage import parse_inbound_ids

    return parse_inbound_ids(setting("test_xui_inbound_ids", ""))


def test_traffic_gb() -> float:
    """Quota in GB; decimals allowed (0.5 = 500 MB, 0 = unlimited)."""
    value = to_float(setting("test_xui_traffic_gb", "1"))
    return max(0.0, value if value is not None else 0.0)


def test_days() -> float:
    """Duration in days; decimals allowed (0.5 = 12 hours)."""
    days = to_float(setting("test_xui_days", "1"))
    return days if days and days > 0 else 1.0


def test_ip_limit() -> int:
    limit = to_int(setting("test_xui_ip_limit", "1"))
    return limit if limit is not None and limit >= 0 else 1


def test_enabled() -> bool:
    return setting_on("test_enabled")


def test_ready() -> tuple[bool, str]:
    """Can a test be issued right now? Returns (ok, reason-if-not)."""
    if not test_enabled():
        return False, "تست رایگان غیرفعال است."
    if test_is_xui():
        if not test_inbound_ids():
            return False, "برای تست، Inbound ID تنظیم نشده است."
        return True, ""
    if test_stock_count() <= 0:
        return False, "فعلاً اکانت تست نداریم."
    return True, ""


def test_summary() -> str:
    """One-line description for the user-facing button/screen."""
    if test_is_xui():
        return f"{ltr(fmt_gb(test_traffic_gb()))} • {fmt_days(test_days())}"
    return "کانفیگ آماده"


def test_category_id() -> int:
    """Product category the free test belongs to (0 = not bound)."""
    cid = to_int(setting("test_category_id", "0"))
    return cid if cid and cid > 0 else 0


def test_category():
    """Category row the free test is attached to, or None when unset/gone."""
    cid = test_category_id()
    if not cid:
        return None
    return get_plan_category(cid)


def test_category_title() -> str:
    cat = test_category()
    return str(cat["title"]) if cat else ""


def test_plan_lines(limit: int = 12) -> list[str]:
    """Catalog preview of the attached category: products, descriptions, plans."""
    cat = test_category()
    if not cat:
        return []
    lines: list[str] = []
    for prod in products_with_plans(active_only=True, category_id=int(cat["id"])):
        if len(lines) >= limit:
            break
        lines.append(f"🧩 <b>{esc(prod['title'])}</b>")
        desc = str(prod["description"] or "").strip()
        if desc:
            lines.append(f"📝 {esc(desc)}")
        for p in plans_for_product(int(prod["id"]), active_only=True):
            if len(lines) >= limit:
                break
            name = str(p["display_title"] or p["title"] or "")
            parts = [esc(name), money(p["price"])]
            parts.append("♾ بدون انقضا" if plan_has_no_expiry(p) else fmt_days(p["duration_days"] or 30))
            if not plan_is_manual(p):
                parts.append(fmt_gb(p["xui_traffic_gb"]))
            lines.append("• " + " • ".join(parts))
    return lines


def test_landing_text() -> str:
    """The page shown after pressing the free-test button, before issuing."""
    cat = test_category()
    lines = ["🧪 <b>اکانت تست رایگان</b>"]
    if cat:
        lines.append(f"🗂 دسته: <b>{esc(cat['title'])}</b>")
    lines.append("")
    if test_is_xui():
        lines += [
            f"📊 حجم: <b>{ltr(fmt_gb(test_traffic_gb()))}</b>",
            f"📅 مدت: <b>{fmt_days(test_days())}</b>",
            f"📱 کاربر همزمان: <b>{test_ip_limit()}</b>",
        ]
    else:
        lines.append("📦 کانفیگ آماده‌ی تست")
    preview = test_plan_lines()
    if preview:
        lines += ["", "🧩 <b>پلن‌های این دسته:</b>", *preview]
    lines += [
        "",
        "🔒 هر حساب تلگرام فقط یک بار می‌تواند اکانت تست بگیرد.",
    ]
    return premium_html("\n".join(lines))


async def issue_test(xui, uid: int, bot=None):
    """Issue one test for `uid`.

    Returns (ok, payload) where payload is the credential text on success, or a
    short Persian reason on failure. Never raises for expected conditions.
    """
    existing = get_test_claim(uid)
    if existing:
        return False, "already_claimed"

    ok, reason = test_ready()
    if not ok:
        return False, reason

    if not test_is_xui():
        config = pop_test_stock_for_user(uid)
        if not config:
            return False, "out_of_stock"
        return True, config

    # ---- 3x-ui mode ----
    inbound_ids = test_inbound_ids()
    email = f"test-{uid}"
    total_bytes = int(test_traffic_gb() * 1024 ** 3)
    expiry_ms = int((time.time() + test_days() * 86400) * 1000)

    # After an admin reset the panel client `test-<uid>` still exists; its old
    # usage must be wiped so the new test really starts with the full quota.
    reused = None
    try:
        reused = await xui.get_client_optional(email)
    except Exception:
        reused = None

    try:
        from .services import xui_test_client_comment

        test_comment = xui_test_client_comment(int(uid))
    except Exception:
        test_comment = "free test account"
    try:
        provisioned = await xui.create_client(
            email=email,
            inbound_ids=inbound_ids,
            total_bytes=total_bytes,
            expiry_ms=expiry_ms,
            limit_ip=test_ip_limit(),
            tg_id=int(uid),
            comment=test_comment,
        )
    except Exception as exc:                    # XUIError and transport errors
        # A previous attempt may have created the panel client but failed to
        # record the claim (e.g. a local write error). Reuse it instead of
        # leaving the user with a dead test and an unrecoverable state.
        log.warning("test provisioning failed for %s: %s", uid, exc)
        existing = None
        try:
            existing = await xui.get_client_optional(email)
        except Exception:
            existing = None
        if not existing:
            return False, f"provision_failed:{str(exc)[:120]}"
        try:
            await xui.update_client(
                email,
                totalGB=total_bytes,
                expiryTime=expiry_ms,
                limitIp=test_ip_limit(),
                tgId=int(uid),
                comment=test_comment,
                enable=True,
            )
        except Exception as exc2:
            log.warning("could not repair existing test client %s: %s", email, exc2)
            return False, f"provision_failed:{str(exc2)[:120]}"
        provisioned = existing

    if reused is not None:
        try:
            await xui.reset_traffic(email)
        except Exception as exc:
            log.warning("could not reset traffic for reused test client %s: %s", email, exc)

    sub_id = str(getattr(provisioned, "sub_id", "") or "")
    if not sub_id and isinstance(provisioned, dict):
        sub_id = str((provisioned.get("client") or {}).get("subId") or "")
    try:
        credential = await xui.delivery_credential(sub_id, email)
    except Exception as exc:
        log.warning("test credential fetch failed for %s: %s", uid, exc)
        credential = ""

    record_test_claim_xui(uid, email=email, sub_id=sub_id, config_text=credential)
    audit(uid, "test_account_claim", f"mode=xui;email={email};sub={sub_id}")
    return True, credential


def test_result_text(payload: str) -> str:
    size = test_summary()
    return premium_html(
        "🎉 <b>اکانت تست شما آماده شد</b>\n\n"
        f"📦 {esc(size)}\n\n"
        "🔐 کانفیگ تست:\n"
        f"<code>{esc(payload)}</code>\n\n"
        "این تست فقط یک‌بار برای هر حساب صادر می‌شود."
    )
