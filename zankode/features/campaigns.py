# -*- coding: utf-8 -*-
"""Campaign promo deep links: /start camp_<code>.

A campaign is a short code with an optional discount percent. The first time a
user opens the link they are attributed to it and receive a personal one-use
coupon (auto-issued). Orders they later place carry the campaign code, so the
admin screen can show visits, conversions and revenue per campaign.
"""

from __future__ import annotations

import re
from typing import Optional

from ..config import *  # noqa: F401,F403
from ..storage import (
    APPROVED, COMPLETED, KIND_PERCENT, _insert_returning_id, create_coupon,
    db, now,
)
from ..utils import esc, iran_now, money

CODE_RE = re.compile(r"^[a-z0-9_-]{2,24}$")


def _norm_code(code: str) -> str:
    return re.sub(r"[^a-z0-9_-]", "", str(code or "").strip().lower())


def _campaign_row(cid: int):
    with db() as c:
        return c.execute("SELECT * FROM campaigns WHERE id=?", (int(cid),)).fetchone()


def campaign_by_code(code: str):
    with db() as c:
        return c.execute(
            "SELECT * FROM campaigns WHERE code=? COLLATE NOCASE", (_norm_code(code),)
        ).fetchone()


def _campaign_paid_count(cid: int) -> int:
    with db() as c:
        return int(c.execute(
            "SELECT COUNT(*) FROM orders WHERE campaign_id=? AND status=? "
            "AND renew_parent_order_id IS NULL",
            (int(cid), COMPLETED),
        ).fetchone()[0] or 0)


def create_campaign(code: str, title: str, discount_percent: int,
                    max_redemptions: int = 0) -> tuple[bool, str]:
    slug = _norm_code(code)
    if not CODE_RE.match(slug):
        return False, "کد کمپین باید ۲ تا ۲۴ کاراکتر انگلیسی/عدد باشد."
    try:
        pct = int(discount_percent)
    except (TypeError, ValueError):
        return False, "درصد تخفیف معتبر نیست."
    if not (0 <= pct <= 100):
        return False, "درصد تخفیف باید بین ۰ تا ۱۰۰ باشد."
    try:
        cap = max(0, int(max_redemptions or 0))
    except (TypeError, ValueError):
        cap = 0
    n = now()
    try:
        with db() as c:
            cid = _insert_returning_id(
                c,
                "INSERT INTO campaigns(code,title,discount_percent,max_redemptions,"
                "is_active,created_at,updated_at) VALUES(?,?,?,?,1,?,?)",
                (slug, str(title or "").strip()[:120], pct, cap, n, n),
            )
    except Exception as exc:
        if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
            return False, "این کد کمپین قبلاً ساخته شده است."
        raise
    return True, f"کمپین #{cid} ({slug}) ساخته شد."


def toggle_campaign(cid: int) -> Optional[bool]:
    row = _campaign_row(cid)
    if not row:
        return None
    new = 0 if int(row["is_active"] or 0) else 1
    with db() as c:
        c.execute(
            "UPDATE campaigns SET is_active=?,updated_at=? WHERE id=?",
            (new, now(), int(cid)),
        )
    return bool(new)


def delete_campaign(cid: int) -> None:
    with db() as c:
        c.execute("DELETE FROM campaign_visits WHERE campaign_id=?", (int(cid),))
        c.execute("DELETE FROM campaigns WHERE id=?", (int(cid),))


def _issue_personal_coupon(campaign, uid: int) -> str:
    """Create a one-use coupon bound to this user, or return the stored one."""
    pct = int(campaign["discount_percent"] or 0)
    if pct <= 0:
        return ""
    code = f"CMP{campaign['id']}{uid % 100000:05d}"[:30]
    expires = (iran_now() + timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
    ok, result = create_coupon(
        code, KIND_PERCENT, pct, 1,
        expires_at=expires, owner_user_id=int(uid),
    )
    if ok:
        return str(result)
    # Already exists: the caller stores it in attribution anyway.
    return code if result else ""


def visit_campaign(uid: int, code: str) -> Optional[dict]:
    """Record a campaign visit and issue/return the user's personal coupon."""
    campaign = campaign_by_code(code)
    if not campaign or not int(campaign["is_active"] or 0):
        return None
    cid = int(campaign["id"])
    cap = int(campaign["max_redemptions"] or 0)
    if cap > 0 and _campaign_paid_count(cid) >= cap:
        return None
    n = now()
    with db() as c:
        c.execute(
            "INSERT INTO campaign_visits(campaign_id,user_id,created_at) VALUES(?,?,?) "
            "ON CONFLICT(campaign_id,user_id) DO NOTHING",
            (cid, int(uid), n),
        )
        existing = c.execute(
            "SELECT * FROM campaign_attributions WHERE user_id=?", (int(uid),)
        ).fetchone()
    if existing:
        return {
            "campaign_id": cid,
            "code": campaign["code"],
            "title": campaign["title"],
            "coupon_code": existing["coupon_code"],
            "new_attribution": False,
        }
    coupon = _issue_personal_coupon(campaign, int(uid))
    with db() as c:
        c.execute(
            "INSERT INTO campaign_attributions(user_id,campaign_id,campaign_code,coupon_code,created_at) "
            "VALUES(?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET "
            "campaign_id=excluded.campaign_id,campaign_code=excluded.campaign_code,"
            "coupon_code=excluded.coupon_code",
            (int(uid), cid, campaign["code"], coupon, n),
        )
    return {
        "campaign_id": cid,
        "code": campaign["code"],
        "title": campaign["title"],
        "coupon_code": coupon,
        "new_attribution": True,
    }


def attribution_for_user(uid: int):
    try:
        with db() as c:
            return c.execute(
                "SELECT * FROM campaign_attributions WHERE user_id=?", (int(uid),)
            ).fetchone()
    except Exception:
        return None


def campaign_stats() -> list[dict]:
    """One row per campaign with visits, paid orders, revenue and conversion."""
    with db() as c:
        rows = c.execute("SELECT * FROM campaigns ORDER BY id DESC").fetchall()
        out = []
        for row in rows:
            cid = int(row["id"])
            visits = int(c.execute(
                "SELECT COUNT(*) FROM campaign_visits WHERE campaign_id=?", (cid,)
            ).fetchone()[0] or 0)
            paid = c.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(final_amount),0) AS rev "
                "FROM orders WHERE campaign_id=? AND status=? AND renew_parent_order_id IS NULL",
                (cid, COMPLETED),
            ).fetchone()
            orders_n = int(paid["n"] or 0)
            revenue = int(paid["rev"] or 0)
            out.append({
                "id": cid,
                "code": row["code"],
                "title": row["title"],
                "discount_percent": int(row["discount_percent"] or 0),
                "max_redemptions": int(row["max_redemptions"] or 0),
                "is_active": bool(int(row["is_active"] or 0)),
                "visits": visits,
                "orders": orders_n,
                "revenue": revenue,
                "conversion": round((orders_n / visits * 100), 1) if visits else 0.0,
            })
        return out


def campaign_link(bot_username: str, code: str) -> str:
    """Deep link a customer opens to be attributed to this campaign."""
    name = str(bot_username or "").strip().lstrip("@")
    code = str(code or "").strip()
    if not name or not code:
        return ""
    return f"https://t.me/{name}?start=camp_{code}"


def campaign_share_url(bot_username: str, code: str, brand_name: str = "", discount: int = 0) -> str:
    """Telegram share-sheet URL for a campaign promo ("" when there is no link)."""
    from ..ui import share_url

    link = campaign_link(bot_username, code)
    if not link:
        return ""
    title = str(brand_name or "فروشگاه").strip()
    perk = f" با {int(discount)}٪ تخفیف" if int(discount or 0) > 0 else ""
    return share_url(link, f"🎁 {title}{perk} — از این لینک وارد شو 👇")


def campaign_line(s: dict) -> str:
    cap = f" / سقف {s['max_redemptions']}" if s["max_redemptions"] else ""
    return (
        f"{'🟢' if s['is_active'] else '⛔'} <b>{esc(s['code'])}</b>"
        + (f" • {esc(s['title'])}" if s["title"] else "")
        + f"\n   ├ 👥 بازدید: {s['visits']}{cap} • 🛒 خرید: {s['orders']}"
        f" • 🎯 تبدیل: {s['conversion']}%\n"
        f"   └ 💰 فروش: {money(s['revenue'])} • 🎟 {s['discount_percent']}٪"
    )
