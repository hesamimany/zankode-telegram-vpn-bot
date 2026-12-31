# -*- coding: utf-8 -*-
"""Role tiers and the capability map that gates the admin panel.

Three roles exist:

``owner``    the env ``ADMIN_USER_ID``. Grants and revokes roles, owns settings,
             the 3X-UI integration and database backups.
``admin``    everything operational: approvals, plans/pricing, stock, coupons,
             users, wallets, tickets, broadcast and exports.
``support``  customer ops only: receipts, tickets, wallet top-ups, user lookup.

Two rules keep this honest:

* Every admin callback is resolved to a capability in **one** place
  (:func:`capability_for`), called from the single ``a:`` gate in
  ``handlers/router.py``. Per-branch checks get forgotten as branches are
  added; one gate cannot be.
* An unknown prefix is **denied**, not allowed. A new branch that nobody mapped
  fails closed and is reported by ``tests/test_admin_roles.py``, which asserts
  every callback literal in ``handlers/admin.py`` resolves to a capability.

The admin keyboard is filtered with :func:`can_see` so a support user never sees
a button they cannot press — an invisible button and a denied callback must
agree, otherwise the UI lies about authority.
"""

from __future__ import annotations

from typing import Optional

from . import config as _cfg
from .storage import (
    ADMIN_ROLES, ROLE_ADMIN, ROLE_OWNER, ROLE_SUPPORT,
    role_of, grant_admin, revoke_admin, list_admins,
)

# ======================== Capabilities ========================

CAP_PANEL = "panel.view"
CAP_RECEIPTS = "receipts.approve"
CAP_TICKETS = "tickets.reply"
CAP_WALLETS = "wallets.topups"
CAP_WALLET_ADJUST = "wallets.adjust"
CAP_MODERATE = "users.moderate"
CAP_PLANS = "plans.manage"
CAP_STOCK = "stock.manage"
CAP_COUPONS = "coupons.manage"
CAP_BROADCAST = "broadcast.send"
CAP_REPORTS = "reports.view"
CAP_EXPORTS = "data.export"
CAP_XUI = "xui.manage"
CAP_SETTINGS = "settings.manage"
CAP_BACKUP = "backup.run"
CAP_ADMINS = "admins.manage"
CAP_PAYMENTS = "payments.manage"

# Longest prefix wins, so "a:testreviews:" (panel) beats "a:test" (settings).
CAPABILITY_PREFIXES: dict[str, tuple[str, ...]] = {
    CAP_PANEL: (
        "a:panel", "a:more", "a:stats", "a:statslive", "a:notifications", "a:inbox",
        "a:inbox:", "a:undo", "a:undook:",
        "a:globalsearch", "a:configsearch", "a:sysstatus",
        "a:fraud", "a:fraudusers:", "a:segments", "a:segmentlist:",
        "a:users", "a:user:", "a:unote:", "a:unotedel:",
        "a:deliverylog", "a:deliveryorders:", "a:deliveryitem:",
        "a:testdeliveries:", "a:testdeliveryitem:",
        "a:testreviews:", "a:testapprove:", "a:testreject:",
        "a:testreviewreset:", "a:testsuspect:",
    ),
    CAP_RECEIPTS: (
        "a:pending:", "a:orders", "a:olist:", "a:order:",
        "a:approve:", "a:reject:", "a:rej:", "a:deliver:",
        "a:buyers:", "a:buyerorders:", "a:inboxappr:",
        "a:batch", "a:batchsel:", "a:batchdo", "a:batchpage:", "a:batchapprove",
        "a:batchreject", "a:batchrej:", "a:batchclear",
    ),
    CAP_TICKETS: (
        "a:tickets:", "a:ticket:", "a:treply:", "a:tclose:", "a:tclosed:",
        "a:tcat:", "a:tq:", "a:tassign:", "a:tnote:", "a:treopen:", "a:tsearch",
        "a:supportq", "a:tquick", "a:tquickadd", "a:tquicklit:",
        "a:ttag:", "a:ttagset:", "a:ttagadd:",
    ),
    CAP_WALLETS: (
        "a:wallets", "a:wtopups:", "a:wtopup:", "a:wapprove:", "a:wreject:",
    ),
    CAP_WALLET_ADJUST: ("a:walletadj:",),
    CAP_MODERATE: ("a:ublock:", "a:ublockok:"),
    CAP_PLANS: (
        "a:plans", "a:products", "a:padd", "a:plan:", "a:pedit:", "a:pbinb:", "a:pbinbok:",
        "a:pmode:", "a:ptoggle:", "a:pflag:", "a:pdel:", "a:pdelok:", "a:planstats:",
        "a:cat:", "a:catadd", "a:catedit:", "a:cattoggle:", "a:catup:", "a:catdn:",
        "a:catdel:", "a:catdelok:", "a:catadd:", "a:cats",
        "a:product:", "a:prodadd", "a:prodadd:", "a:prodaddplan:", "a:prodedit:",
        "a:prodkind:", "a:prodkindset:", "a:prodcat:", "a:prodcatset:",
        "a:prodtoggle:",
    ),
    CAP_STOCK: (
        "a:stock", "a:stockp:", "a:stocklist:", "a:stockitem:",
        "a:stockdelone:", "a:stockadd:", "a:stockclear:",
        "a:teststock", "a:testlist:", "a:testitem:", "a:testdelone:",
    ),
    CAP_COUPONS: (
        "a:coupons", "a:cadd", "a:cnew:", "a:cquick", "a:cbadd", "a:coupon:",
        "a:ctoggle:", "a:cdel:", "a:cscope:", "a:cscopeprod:", "a:cscopecat:",
        "a:cscopeplan:",
        "a:campaigns", "a:campadd", "a:camptoggle:", "a:campdel:",
    ),
    CAP_BROADCAST: (
        "a:broadcast", "a:bcsend", "a:bctest", "a:bccancel", "a:bcstop:",
        "a:target", "a:targetplans", "a:targetseg:",
    ),
    CAP_REPORTS: ("a:reports", "a:report:", "a:analytics"),
    CAP_EXPORTS: ("a:exports", "a:export:"),
    CAP_XUI: (
        "a:xui", "a:xuic:", "a:xuiv:", "a:xuinew", "a:xuitog:", "a:xuiq:",
        "a:xuid:", "a:xuir:", "a:xuidel:", "a:xuidelok:", "a:xretry:",
        "a:xsync:", "a:xdelete:", "a:xdeleteok:",
    ),
    CAP_SETTINGS: (
        "a:settings", "a:fj", "a:test", "a:set:",
        "a:usericons", "a:usericon:", "a:usericonsreset",
        # Referral program: commissions and milestone coupons pay wallet value,
        # so they sit next to the wheel in the owner-only settings group.
        "a:referral", "a:reftoggle", "a:refset:",
        # Wheel of fortune: it pays real wallet money, so it stays owner-only.
        "a:wheel", "a:wtoggle", "a:wset:", "a:wprizes", "a:wprizeadd",
        "a:wprizedel:", "a:wreset",
        "a:loyalty", "a:loytoggle", "a:loyprompt:",
        "a:lifeset", "a:lifetoggle:", "a:lifeprompt:",
        "a:portalset",
        "a:sfind", "a:sexport", "a:simport",
    ),
    CAP_BACKUP: ("a:backup", "a:backupset"),
    CAP_ADMINS: ("a:admins", "a:arole:", "a:agrant:", "a:arevoke:", "a:arevokeok:"),
    # Card-to-card destination cards + crypto invoices. Prefix order matters
    # only for readability; resolution is longest-prefix-wins.
    CAP_PAYMENTS: (
        "a:pay", "a:cards", "a:cardsadd", "a:cardshuffle:", "a:card:",
        "a:cardact:", "a:carddel:", "a:carddelok:", "a:cardedit:",
        "a:crypto", "a:cryptochain:", "a:cryptotoggle", "a:cryptorate",
        "a:cryptottl", "a:cryptoseed", "a:cryptorefresh",
        # Withdrawal destination + address list for manual withdrawal.
        "a:paywithdraw", "a:paywithdrawset:", "a:payaddrs:",
    ),
}

_PREFIX_TO_CAP: dict[str, str] = {
    prefix: cap
    for cap, prefixes in CAPABILITY_PREFIXES.items()
    for prefix in prefixes
}

ALL_CAPABILITIES = frozenset(CAPABILITY_PREFIXES)

SUPPORT_CAPABILITIES = frozenset({
    CAP_PANEL, CAP_RECEIPTS, CAP_TICKETS, CAP_WALLETS,
})

ADMIN_CAPABILITIES = SUPPORT_CAPABILITIES | frozenset({
    CAP_WALLET_ADJUST, CAP_MODERATE, CAP_PLANS, CAP_STOCK,
    CAP_COUPONS, CAP_BROADCAST, CAP_REPORTS, CAP_EXPORTS,
    CAP_PAYMENTS,
})

ROLE_CAPABILITIES: dict[str, frozenset[str]] = {
    ROLE_OWNER: ALL_CAPABILITIES,
    ROLE_ADMIN: ADMIN_CAPABILITIES,
    ROLE_SUPPORT: SUPPORT_CAPABILITIES,
}

ROLE_LABELS = {
    ROLE_OWNER: "مالک",
    ROLE_ADMIN: "مدیر",
    ROLE_SUPPORT: "پشتیبان",
}

ROLE_BADGES = {
    ROLE_OWNER: "👑",
    ROLE_ADMIN: "🛡",
    ROLE_SUPPORT: "🎧",
}

# ======================== Text-entry admin actions ========================
# handlers/messages.py dispatches pending actions by name after the callback
# that staged them already passed the gate. These are checked again so a role
# revoked mid-flow cannot finish a privileged write.
ACTION_CAPABILITIES: dict[str, str] = {
    "user_icon_set": CAP_SETTINGS,
    "emoji_setup": CAP_SETTINGS,
    "deliver": CAP_RECEIPTS,
    "reject_custom": CAP_RECEIPTS,
    "plan_add": CAP_PLANS,
    "plan_bulk_inbounds": CAP_PLANS,
    "product_add": CAP_PLANS,
    "product_edit_title": CAP_PLANS,
    "product_edit_desc": CAP_PLANS,
    "cat_add": CAP_PLANS,
    "cat_edit": CAP_PLANS,
    "test_stock_add": CAP_STOCK,
    "stock_add": CAP_STOCK,
    "coupon_add": CAP_COUPONS,
    "coupon_step": CAP_COUPONS,
    "coupon_bulk": CAP_COUPONS,
    "campaign_add": CAP_COUPONS,
    "loyalty_set": CAP_SETTINGS,
    "lifecycle_set": CAP_SETTINGS,
    "wheel_cost": CAP_SETTINGS,
    "wheel_cooldown": CAP_SETTINGS,
    # Referral program settings (payout rates and milestone targets).
    "ref_percent": CAP_SETTINGS,
    "ref_bonus": CAP_SETTINGS,
    "ref_bonus_percent": CAP_SETTINGS,
    "ref_max_invites": CAP_SETTINGS,
    "ref_milestone_percent": CAP_SETTINGS,
    "ref_invites": CAP_SETTINGS,
    "ref_buys": CAP_SETTINGS,
    "wheel_prize_add": CAP_SETTINGS,
    "target_broadcast": CAP_BROADCAST,
    "wallet_adjust": CAP_WALLET_ADJUST,
    "global_search": CAP_PANEL,
    "config_search": CAP_PANEL,
    "user_note": CAP_PANEL,
    "user_search": CAP_PANEL,
    "setting": CAP_SETTINGS,
    "settings_search": CAP_SETTINGS,
    "settings_import": CAP_SETTINGS,
    "xui_new_client": CAP_XUI,
    "xui_set_days": CAP_XUI,
    "xui_set_quota": CAP_XUI,
    "ticket_reply": CAP_TICKETS,
    "ticket_note": CAP_TICKETS,
    "ticket_search": CAP_TICKETS,
    "ticket_quick_add": CAP_TICKETS,
    "ticket_tag_add": CAP_TICKETS,
    "broadcast": CAP_BROADCAST,
    "card_add": CAP_PAYMENTS,
    "card_edit": CAP_PAYMENTS,
    "crypto_rate": CAP_PAYMENTS,
    "crypto_ttl": CAP_PAYMENTS,
    "crypto_seedpool": CAP_PAYMENTS,
    "crypto_withdraw": CAP_PAYMENTS,
}


# ======================== Resolution ========================

def capability_for(callback_data: str) -> Optional[str]:
    """Capability that owns a callback string, or None when unmapped."""
    data = str(callback_data or "")
    best_prefix = ""
    for prefix in _PREFIX_TO_CAP:
        if data.startswith(prefix) and len(prefix) > len(best_prefix):
            best_prefix = prefix
    return _PREFIX_TO_CAP.get(best_prefix) if best_prefix else None


def capabilities_of(role: Optional[str]) -> frozenset[str]:
    return ROLE_CAPABILITIES.get(str(role or ""), frozenset())


def has_capability(uid, capability: str) -> bool:
    return str(capability) in capabilities_of(role_of(uid))


def can(uid, callback_data: str) -> bool:
    """True when the user's role may handle this admin callback."""
    cap = capability_for(callback_data)
    if not cap:
        return False
    return has_capability(uid, cap)


def is_admin_action(action_name: str) -> bool:
    """True for actions staged in the admin namespace (including dynamic edits)."""
    name = str(action_name or "")
    return (
        name in ACTION_CAPABILITIES
        or name.startswith("plan_edit_")
        or name.startswith("product_edit_")
    )


def can_action(uid, action_name: str) -> bool:
    """True when the user's role may finish this staged text-entry action."""
    name = str(action_name or "")
    cap = ACTION_CAPABILITIES.get(name)
    if cap is None:
        if name.startswith("plan_edit_") or name.startswith("product_edit_"):
            cap = CAP_PLANS
    if not cap:
        return False
    return has_capability(uid, cap)


def can_see(uid, callback_data: str) -> bool:
    """Keyboard filter: same answer as the gate, so the UI cannot lie."""
    return can(uid, callback_data)


def is_owner(uid) -> bool:
    return role_of(uid) == ROLE_OWNER


def role_label(uid) -> str:
    role = role_of(uid)
    if not role:
        return "—"
    return f"{ROLE_BADGES.get(role, '')} {ROLE_LABELS.get(role, role)}".strip()


def admin_ids_with(capability: str) -> list:
    """Every chat that should receive work items for this capability.

    Owner first so an alert's original recipient still sees it first, then the
    granted roles that hold the capability.
    """
    cap = str(capability or "")
    cap_set = frozenset({cap})
    out: list = []
    owner_id = int(getattr(_cfg, "ADMIN_USER_ID", 0) or 0)
    if owner_id and cap_set <= capabilities_of(ROLE_OWNER):
        out.append(owner_id)
    try:
        rows = list_admins()
    except Exception:
        rows = []
    for row in rows:
        try:
            uid = int(row["user_id"])
        except (TypeError, ValueError):
            continue
        if uid in out:
            continue
        if cap_set <= capabilities_of(str(row["role"])):
            out.append(uid)
    return out
