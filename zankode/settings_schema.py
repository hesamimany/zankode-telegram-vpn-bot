# -*- coding: utf-8 -*-
"""Typed validation for runtime settings.

Settings are stored as text in ``settings``. Handlers used to validate each
value ad hoc, so a range rule lived in one prompt and was missing in another
path. This module is the single description of every constrained key:

* ``kind`` says how to parse/coerce the raw value;
* ``minimum``/``maximum`` bound numeric values;
* ``choices`` restrains enums;
* ``default`` documents the value seeded into ``DEFAULTS``.

Unknown keys pass through untouched (plugins, migration flags, free-form
metadata), while a constrained key is rejected with ``ValueError`` before it can
poison a screen or a payout calculation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .utils import normalize_digits, to_int


@dataclass(frozen=True)
class SettingSpec:
    kind: str = "string"          # string | bool | int | float | csv_ints | choice
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    choices: tuple[str, ...] = ()
    default: str = ""
    max_len: int = 4000


def _b(default: str = "0") -> SettingSpec:
    return SettingSpec("bool", default=default)


def _i(default: str = "0", lo: Optional[int] = None, hi: Optional[int] = None) -> SettingSpec:
    return SettingSpec("int", minimum=lo, maximum=hi, default=default)


def _f(default: str = "0", lo: Optional[float] = None, hi: Optional[float] = None) -> SettingSpec:
    return SettingSpec("float", minimum=lo, maximum=hi, default=default)


def _s(default: str = "", max_len: int = 4000) -> SettingSpec:
    return SettingSpec("string", default=default, max_len=max_len)


def _csv(default: str = "", lo: int = 0, hi: int = 100000) -> SettingSpec:
    return SettingSpec("csv_ints", minimum=lo, maximum=hi, default=default)


def _c(choices: tuple[str, ...], default: str = "") -> SettingSpec:
    return SettingSpec("choice", choices=choices, default=default)


SCHEMA: dict[str, SettingSpec] = {
    # shop / basic
    "shop_name": _s("Zankode VPN", 120),
    "card_number": _s("6037-XXXX-XXXX-XXXX", 40),
    "card_holder": _s("نام صاحب کارت", 120),
    "support_username": _s("@YourSupport", 80),
    "welcome_text": _s("", 2000),
    "auto_delivery": _b("1"),
    "maintenance": _b("0"),
    "premium_emoji_pool": _s("", 4000),
    "low_stock_threshold": _i("3", 0, 1000),
    "last_daily_report": _s("", 40),
    "last_monthly_report": _s("", 40),
    # Last version announced to admins after an update (see features/release_notes.py).
    "last_notified_version": _s("", 40),
    "unpaid_order_expiry_hours": _i("24", 0, 8760),
    "expiry_grace_hours": _i("0", 0, 720),
    # wheel
    "wheel_enabled": _b("0"),
    "wheel_cost": _i("0", 0, 10_000_000),
    "wheel_cooldown_hours": _i("24", 0, 8760),
    "wheel_prizes": _s("", 4000),
    # test accounts
    "test_low_stock_threshold": _i("3", 0, 1000),
    "test_low_stock_alerted": _b("0"),
    "test_enabled": _b("1"),
    "test_mode": _c(("inventory", "xui"), "inventory"),
    "test_xui_inbound_ids": _s("", 400),
    "test_xui_traffic_gb": _f("1", 0, 100000),
    "test_xui_days": _f("1", 0.01, 36500),
    "test_xui_ip_limit": _i("1", 0, 1000),
    "test_category_id": _i("0", 0, 10_000_000),
    # customers / VIP
    "lost_customer_days": _i("60", 1, 3650),
    "vip_min_purchases": _i("8", 1, 3650),
    "special_min_purchases": _i("4", 1, 3650),
    "wallet_min_topup": _i("50000", 1000, 100_000_000),
    # referral
    "referral_enabled": _b("1"),
    "referral_commission_percent": _i("10", 0, 100),
    "referral_buyer_bonus": _i("10000", 0, 1_000_000_000),
    "referral_buyer_bonus_percent": _i("100", 0, 100),
    "referral_max_invites": _i("0", 0, 1_000_000),
    "referral_milestone_enabled": _b("1"),
    "referral_milestone_invites": _i("10", 0, 1_000_000),
    "referral_milestone_buys": _i("3", 0, 1_000_000),
    "referral_milestone_percent": _i("10", 0, 100),
    # crypto
    "crypto_enabled": _b("0"),
    "crypto_chains": _s("tron", 200),
    "crypto_usdt_toman": _i("0", 0, 10_000_000_000),
    "crypto_invoice_ttl_minutes": _i("30", 1, 10080),
    "crypto_rate_updated_at": _s("", 40),
    "crypto_rate_max_age_hours": _i("24", 0, 8760),
    "crypto_rate_alerted": _s("", 40),
    # win-back
    "winback_enabled": _b("0"),
    "winback_stages": _s("3,10", 60),
    "winback_coupon_percent": _i("10", 1, 90),
    "winback_coupon_days": _i("7", 1, 60),
    # trial follow-up
    "trial_followup_days": _i("2", 0, 30),
    "trial_followup_percent": _i("10", 0, 90),
    "trial_followup_coupon_days": _i("7", 1, 60),
    # flood guard
    "flood_new_user_per_min": _i("0", 0, 100000),
    "flood_alerted_at": _s("", 40),
    "reconcile_last_day": _s("", 40),
    "owner_alert_error_spike": _i("10", 1, 100000),
    "owner_alert_error_baseline": _s("0", 40),
    "restore_drill_last_month": _s("", 40),
    # force join
    "force_join_enabled": _b("0"),
    "force_join_channel": _s("", 400),
    # Install guide overrides (see features/install_guide.py); empty = default.
    "install_guide_android": _s("", 2000),
    "install_guide_ios": _s("", 2000),
    "install_guide_windows": _s("", 2000),
    # tickets
    "ticket_sla_minutes": _i("30", 0, 525600),
    "ticket_nudge_days": _i("3", 0, 3650),
    "ticket_autoclose_days": _i("7", 0, 3650),
    "ticket_quick_replies": _s("", 8000),
    # lifecycle
    "expiry_reminder_days": _csv("7,3,1", 0, 365),
    "auto_renew_enabled": _b("1"),
    "auto_renew_hours": _i("24", 1, 720),
    "usage_alert_percent": _i("80", 1, 100),
    "quota_addon_price_per_gb": _i("20000", 0, 1_000_000_000),
    "quota_addon_options": _csv("1,2,5", 1, 10000),
    # loyalty
    "loyalty_enabled": _b("0"),
    "loyalty_points_per_1000": _i("1", 0, 100000),
    "loyalty_point_toman": _i("100", 1, 1_000_000),
    "loyalty_min_redeem": _i("100", 1, 10_000_000),
    "loyalty_expire_days": _i("0", 0, 3650),
    "loyalty_streak_reward": _i("0", 0, 10_000),
    "loyalty_streak_last_day": _s("", 40),
    "loyalty_tier_silver": _i("500", 0, 1_000_000_000),
    "loyalty_tier_gold": _i("2000", 0, 1_000_000_000),
    # campaigns
    "campaign_enabled": _b("1"),
    # backups
    "backup_schedule_hours": _i("24", 0, 8760),
    "backup_retention": _i("7", 1, 365),
    "backup_encrypt": _b("0"),
    "backup_last_run": _s("", 40),
    # portal
    "portal_base_url": _s("", 400),
    "portal_token_ttl_hours": _i("24", 1, 8760),
    "system_status_heartbeat": _s("", 40),
    "ui_language": _c(("fa", "en"), "fa"),
}

# Keys added later in config.DEFAULTS don't have to be listed above; those keep
# the free-form string behaviour. Every schema default is also seeded there.
for _key, _spec in SCHEMA.items():
    if _spec.default:
        try:
            from . import config as _cfg
            _cfg.DEFAULTS.setdefault(_key, _spec.default)
        except Exception:                        # pragma: no cover - import guard
            pass


def spec_for(key: str) -> Optional[SettingSpec]:
    return SCHEMA.get(str(key or ""))


def validate_setting(key: str, raw, *, strict: bool = True) -> str:
    """Return the normalised stored value, or raise ``ValueError``.

    ``strict=True`` (admin prompts) rejects out-of-range input. ``strict=False``
    (the storage write path) clamps numeric values into range instead, keeping
    old programmatic callers that relied on clamping working while still
    preventing nonsense from reaching a screen or payout.
    """
    spec = spec_for(key)
    value = "" if raw is None else str(raw)
    if spec is None:
        return value

    if spec.kind == "string":
        if len(value) > spec.max_len:
            if strict:
                raise ValueError("متن بیش از حد طولانی است.")
            return value[:spec.max_len]
        return value

    if spec.kind == "bool":
        low = value.strip().lower()
        if low in {"1", "true", "yes", "on"}:
            return "1"
        if low in {"0", "false", "no", "off", ""}:
            return "0"
        if strict:
            raise ValueError("مقدار باید روشن (1) یا خاموش (0) باشد.")
        return "0"

    if spec.kind == "choice":
        val = value.strip().lower()
        if val not in spec.choices:
            if strict:
                raise ValueError("گزینه معتبر نیست: " + ", ".join(spec.choices))
            return spec.default or (spec.choices[0] if spec.choices else value)
        return val

    if spec.kind == "int":
        num = to_int(value)
        if num is None:
            if strict:
                raise ValueError("عدد صحیح معتبر بفرست.")
            return value
        if spec.minimum is not None and num < spec.minimum:
            if strict:
                raise ValueError(f"عدد باید حداقل {int(spec.minimum)} باشد.")
            num = int(spec.minimum)
        if spec.maximum is not None and num > spec.maximum:
            if strict:
                raise ValueError(f"عدد باید حداکثر {int(spec.maximum)} باشد.")
            num = int(spec.maximum)
        return str(num)

    if spec.kind == "float":
        cleaned = normalize_digits(value).strip().replace(" ", "")
        try:
            num = float(cleaned)
        except (ValueError, TypeError):
            if strict:
                raise ValueError("عدد معتبر بفرست.") from None
            return value
        if num != num or num in (float("inf"), float("-inf")):
            if strict:
                raise ValueError("عدد معتبر بفرست.")
            return spec.default or "0"
        if spec.minimum is not None and num < spec.minimum:
            if strict:
                raise ValueError(f"عدد باید حداقل {spec.minimum} باشد.")
            num = float(spec.minimum)
        if spec.maximum is not None and num > spec.maximum:
            if strict:
                raise ValueError(f"عدد باید حداکثر {spec.maximum} باشد.")
            num = float(spec.maximum)
        return str(int(num)) if float(num).is_integer() else str(num)

    if spec.kind == "csv_ints":
        out: list[int] = []
        for part in normalize_digits(value).replace(";", ",").split(","):
            token = part.strip()
            if not token:
                continue
            num = to_int(token)
            if num is None:
                if strict:
                    raise ValueError("فهرست باید فقط شامل اعداد صحیح باشد.")
                continue
            if spec.minimum is not None and num < spec.minimum:
                if strict:
                    raise ValueError(f"هر عدد باید حداقل {int(spec.minimum)} باشد.")
                num = int(spec.minimum)
            if spec.maximum is not None and num > spec.maximum:
                if strict:
                    raise ValueError(f"هر عدد باید حداکثر {int(spec.maximum)} باشد.")
                num = int(spec.maximum)
            if num not in out:
                out.append(num)
        if not out:
            if strict:
                raise ValueError("حداقل یک عدد معتبر وارد کن.")
            return spec.default or value
        return ",".join(str(x) for x in out)

    return value


def setting_int(key: str, default: int = 0) -> int:
    spec = spec_for(key)
    fallback = spec.default if spec and spec.default != "" else str(default)
    raw = _read(key, fallback)
    try:
        return int(float(validate_setting(key, raw)))
    except (ValueError, TypeError):
        try:
            return int(float(fallback))
        except (ValueError, TypeError):
            return default


def setting_float(key: str, default: float = 0.0) -> float:
    spec = spec_for(key)
    fallback = spec.default if spec and spec.default != "" else str(default)
    raw = _read(key, fallback)
    try:
        return float(validate_setting(key, raw))
    except (ValueError, TypeError):
        try:
            return float(fallback)
        except (ValueError, TypeError):
            return default


def setting_bool(key: str) -> bool:
    spec = spec_for(key)
    raw = _read(key, spec.default if spec else "0")
    try:
        return validate_setting(key, raw) == "1"
    except ValueError:
        return False


def setting_csv_ints(key: str, default: str = "") -> list[int]:
    spec = spec_for(key)
    raw = _read(key, spec.default if spec else default)
    try:
        clean = validate_setting(key, raw)
    except ValueError:
        clean = spec.default if spec else default
    out: list[int] = []
    for part in str(clean).split(","):
        num = to_int(part)
        if num is not None and num not in out:
            out.append(num)
    return out


def defaults_snapshot() -> dict[str, str]:
    """Every schema key with its effective default (for the status screen)."""
    return {k: v.default for k, v in SCHEMA.items() if v.default != ""}


# Lazy bridge so importing the schema in tests before a database exists never
# touches the storage layer.
def _read(key: str, fallback: str) -> str:
    try:
        from .storage import setting
        value = setting(key, fallback)
    except Exception:
        return fallback
    return value if value not in (None, "") else fallback
