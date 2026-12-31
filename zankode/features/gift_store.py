# -*- coding: utf-8 -*-
"""VIP tiers and gift-code persistence.

Extracted from :mod:`zankode.storage`, which re-exports every name here.
"""

from __future__ import annotations

import secrets

from ..config import *  # noqa: F401,F403
from ..utils import *  # noqa: F401,F403
from ..storage import db, get_order, now, setting

def vip_tier(uid: int) -> tuple[str, int, int]:
    with db() as c:
        n = int(c.execute(
            "SELECT COUNT(*) FROM orders WHERE user_id=? AND status=?", (uid, COMPLETED)
        ).fetchone()[0])
    vip_min = max(1, to_int(setting("vip_min_purchases", "8")) or 8)
    special_min = max(1, to_int(setting("special_min_purchases", "4")) or 4)
    if n >= vip_min:
        return "👑 VIP", n, vip_min
    if n >= special_min:
        return "💎 ویژه", n, vip_min
    if n >= 1:
        return "🟢 مشتری", n, special_min
    return "🌱 تازه‌وارد", n, 1

def vip_progress_text(uid: int) -> str:
    tier, purchases, next_goal = vip_tier(uid)
    if tier.startswith("👑"):
        return f"{tier}\n✅ شما در بالاترین سطح باشگاه هستید.\n🛒 خریدهای موفق: {purchases}"
    left = max(0, next_goal - purchases)
    return f"{tier}\n🛒 خرید موفق: {purchases}\n🎯 تا سطح بعدی: {left} خرید"

def generate_gift_code() -> str:
    for _ in range(20):
        code = "ZKG-" + secrets.token_hex(8).upper()
        with db() as c:
            if not c.execute("SELECT 1 FROM gift_codes WHERE code=?", (code,)).fetchone():
                return code
    raise RuntimeError("gift code generation failed")

def ensure_gift_code(oid: int) -> str:
    o = get_order(oid)
    if not o:
        raise ValueError("order not found")
    with db() as c:
        old = c.execute("SELECT code FROM gift_codes WHERE order_id=?", (oid,)).fetchone()
        if old:
            return str(old["code"])
    code = generate_gift_code()
    with db() as c:
        c.execute(
            "INSERT INTO gift_codes(order_id,buyer_user_id,code,status,created_at) VALUES(?,?,?,'active',?)",
            (oid, int(o["user_id"]), code, now())
        )
    return code

def gift_for_order(oid: int):
    with db() as c:
        return c.execute("SELECT * FROM gift_codes WHERE order_id=?", (oid,)).fetchone()

def reserve_gift_redeem(uid: int, code: str):
    """Atomically reserve a gift for one recipient, allowing same-user crash resume."""
    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")
        g = c.execute(
            "SELECT g.*,o.delivered_config,o.delivered_file_id,o.delivered_file_type,o.plan_title,"
            "o.status order_status,o.provision_mode_snapshot,"
            "o.xui_inbound_ids_snapshot,o.xui_traffic_gb_snapshot,o.xui_ip_limit_snapshot,o.duration_days "
            "FROM gift_codes g JOIN orders o ON o.id=g.order_id "
            "WHERE g.code=? COLLATE NOCASE", (code.strip(),)
        ).fetchone()
        if not g or g["order_status"] != COMPLETED:
            c.rollback()
            return None
        is_xui = str(g["provision_mode_snapshot"] or "inventory").lower() == "xui"
        if not is_xui and not g["delivered_config"] and not g["delivered_file_id"]:
            c.rollback()
            return None
        status = str(g["status"] or "")
        if status == "redeeming" and int(g["recipient_user_id"] or 0) == int(uid):
            c.commit()
            return g
        if status != "active":
            c.rollback()
            return None
        cur = c.execute(
            "UPDATE gift_codes SET status='redeeming',recipient_user_id=? WHERE id=? AND status='active'",
            (uid, g["id"])
        )
        if cur.rowcount != 1:
            c.rollback()
            return None
        c.commit()
        return c.execute(
            "SELECT g.*,o.delivered_config,o.delivered_file_id,o.delivered_file_type,o.plan_title,"
            "o.status order_status,o.provision_mode_snapshot,"
            "o.xui_inbound_ids_snapshot,o.xui_traffic_gb_snapshot,o.xui_ip_limit_snapshot,o.duration_days "
            "FROM gift_codes g JOIN orders o ON o.id=g.order_id WHERE g.id=?",
            (g["id"],),
        ).fetchone()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()

def finish_gift_redeem(gid: int, success: bool):
    with db() as c:
        if success:
            c.execute(
                "UPDATE gift_codes SET status='redeemed',redeemed_at=? WHERE id=? AND status='redeeming'",
                (now(), gid)
            )
        else:
            c.execute(
                "UPDATE gift_codes SET status='active',recipient_user_id=NULL WHERE id=? AND status='redeeming'",
                (gid,)
            )

def recover_incomplete_gift_redemptions() -> int:
    """Recover gift claims without stealing ownership or inventing delivery.

    If a credential is already durable, finalizing the claim is safe because the
    recipient can retrieve it from "My services" after restart.  XUI claims that
    crashed before credential persistence remain `redeeming` so the same recipient
    can resume with the same code and deterministic remote client.
    """
    with db() as c:
        cur = c.execute(
            "UPDATE gift_codes SET status='redeemed',redeemed_at=COALESCE(redeemed_at,?) "
            "WHERE status='redeeming' AND recipient_user_id IS NOT NULL "
            "AND EXISTS(SELECT 1 FROM orders o WHERE o.id=gift_codes.order_id AND "
            "(COALESCE(o.delivered_config,'')<>'' OR COALESCE(o.delivered_file_id,'')<>''))",
            (now(),)
        )
        return int(cur.rowcount or 0)


def received_gifts(uid: int):
    with db() as c:
        return c.execute(
            "SELECT g.*,o.plan_title,o.expires_at,o.delivered_config,o.delivered_file_id,o.delivered_file_type,"
            "o.id order_id,xs.remote_status AS xui_remote_status "
            "FROM gift_codes g JOIN orders o ON o.id=g.order_id "
            "LEFT JOIN xui_services xs ON xs.order_id=COALESCE(o.service_root_order_id,o.id) "
            "WHERE g.recipient_user_id=? AND g.status='redeemed' ORDER BY g.redeemed_at DESC",
            (uid,)
        ).fetchall()

def received_gift(gid: int, uid: int):
    with db() as c:
        return c.execute(
            "SELECT g.*,o.plan_title,o.expires_at,o.delivered_config,o.delivered_file_id,o.delivered_file_type,"
            "o.id order_id,xs.remote_status AS xui_remote_status "
            "FROM gift_codes g JOIN orders o ON o.id=g.order_id "
            "LEFT JOIN xui_services xs ON xs.order_id=COALESCE(o.service_root_order_id,o.id) "
            "WHERE g.id=? AND g.recipient_user_id=? AND g.status='redeemed'",
            (gid,uid)
        ).fetchone()
