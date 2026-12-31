# -*- coding: utf-8 -*-
"""Coupon and bonus-code persistence extracted from the storage monolith."""

from __future__ import annotations

from ..config import *
from ..utils import *
from ..storage import (
    db, now, setting, set_setting, to_int, _insert_returning_id,
    referral_reward_owner, mark_referral_reward_used, INTEGRITY_ERRORS,
)

def coupon_by_code(code: str):
    with db() as c:
        return c.execute(
            "SELECT * FROM coupons WHERE code=? COLLATE NOCASE", (code.strip(),)
        ).fetchone()

# Coupon kinds. ``wallet`` is a bonus code: it credits the wallet and is never
# applied to an order, so the order flow must refuse it and vice versa.
KIND_PERCENT = "percent"
KIND_FIXED = "fixed"
KIND_WALLET = "wallet"
COUPON_KINDS = (KIND_PERCENT, KIND_FIXED, KIND_WALLET)

COUPON_KIND_LABELS = {
    KIND_PERCENT: "درصدی",
    KIND_FIXED: "مبلغ ثابت",
    KIND_WALLET: "هدیه نقدی (کیف پول)",
}

# Where a discount code is valid. `all` is the historical behaviour; the other
# scopes pin a code to a product, a product category, or one plan variant.
COUPON_SCOPE_ALL = "all"
COUPON_SCOPE_PRODUCT = "product"
COUPON_SCOPE_CATEGORY = "category"
COUPON_SCOPE_PLAN = "plan"
COUPON_SCOPES = (
    COUPON_SCOPE_ALL, COUPON_SCOPE_PRODUCT, COUPON_SCOPE_CATEGORY, COUPON_SCOPE_PLAN,
)
COUPON_SCOPE_LABELS = {
    COUPON_SCOPE_ALL: "عمومی",
    COUPON_SCOPE_PRODUCT: "محصول",
    COUPON_SCOPE_CATEGORY: "دسته‌بندی",
    COUPON_SCOPE_PLAN: "پلن",
}
_COUPON_SCOPE_TABLES = {
    COUPON_SCOPE_PRODUCT: "products",
    COUPON_SCOPE_CATEGORY: "plan_categories",
    COUPON_SCOPE_PLAN: "plans",
}

# A wallet code without a use cap would be an unlimited money printer, and a
# single redemption above this ceiling is an accounting incident, not a promo.
WALLET_CODE_MIN = 1_000
WALLET_CODE_MAX = 5_000_000


def _coupon_field(row, key: str, default: Any = 0):
    """Read a later-added coupon column without breaking older row shapes."""
    try:
        value = row[key]
    except (IndexError, KeyError, TypeError):
        return default
    return default if value is None else value


def coupon_expiry_from_days(days: int) -> str:
    """``expires_at`` for a code that lives ``days`` days; ``""`` means forever."""
    if not days or int(days) <= 0:
        return ""
    return db_dt(iran_now() + timedelta(days=int(days)))


def coupon_limits(cp) -> dict[str, Any]:
    """Later-added limits, safe to read on rows created before they existed."""
    return {
        "expires_at": str(_coupon_field(cp, "expires_at", "") or ""),
        "min_amount": int(_coupon_field(cp, "min_amount", 0) or 0),
        "max_discount": int(_coupon_field(cp, "max_discount", 0) or 0),
        "scope_type": str(_coupon_field(cp, "scope_type", COUPON_SCOPE_ALL) or COUPON_SCOPE_ALL),
        "scope_id": int(_coupon_field(cp, "scope_id", 0) or 0),
    }


def coupon_scope(cp) -> tuple[str, int]:
    """Validated ``(scope_type, scope_id)`` of a coupon row."""
    st = str(_coupon_field(cp, "scope_type", COUPON_SCOPE_ALL) or COUPON_SCOPE_ALL).strip().lower()
    if st not in COUPON_SCOPES:
        st = COUPON_SCOPE_ALL
    try:
        sid = int(_coupon_field(cp, "scope_id", 0) or 0)
    except (TypeError, ValueError):
        sid = 0
    return st, sid


def _coupon_scope_title(c, scope_type: str, scope_id: int) -> str:
    st = str(scope_type or COUPON_SCOPE_ALL).strip().lower()
    if st == COUPON_SCOPE_ALL or st not in COUPON_SCOPES:
        return "عمومی (همه محصولات)"
    sid = int(scope_id or 0)
    title = ""
    variant = ""
    if st == COUPON_SCOPE_PRODUCT:
        row = c.execute("SELECT title FROM products WHERE id=?", (sid,)).fetchone()
        title = str(row["title"] or "") if row else ""
    elif st == COUPON_SCOPE_CATEGORY:
        row = c.execute("SELECT title FROM plan_categories WHERE id=?", (sid,)).fetchone()
        title = str(row["title"] or "") if row else ""
    else:
        row = c.execute(
            "SELECT COALESCE(NULLIF(pr.title,''), p.title) AS title, p.title AS variant "
            "FROM plans p LEFT JOIN products pr ON pr.id=p.product_id WHERE p.id=?",
            (sid,),
        ).fetchone()
        if row:
            title = str(row["title"] or "")
            variant = str(row["variant"] or "")
    if variant and title and variant != title:
        title = f"{title} — {variant}"
    label = COUPON_SCOPE_LABELS.get(st, st)
    return f"{label} «{title}»" if title else f"{label} (نامشخص)"


def coupon_scope_title(scope_type: str, scope_id: int = 0) -> str:
    with db() as c:
        return _coupon_scope_title(c, scope_type, scope_id)


def coupon_scope_label(cp) -> str:
    st, sid = coupon_scope(cp)
    return coupon_scope_title(st, sid)


def normalize_coupon_scope(scope_type, scope_id) -> tuple[Optional[str], Optional[int], str]:
    """Validate a requested scope; returns ``(type, id, error)``."""
    st = str(scope_type or COUPON_SCOPE_ALL).strip().lower()
    if st not in COUPON_SCOPES:
        return None, None, "محدوده کد نامعتبر است."
    if st == COUPON_SCOPE_ALL:
        return st, 0, ""
    try:
        sid = int(scope_id or 0)
    except (TypeError, ValueError):
        sid = 0
    if sid <= 0:
        return None, None, "برای کد محدودشده باید یک مورد را انتخاب کنی."
    table = _COUPON_SCOPE_TABLES[st]
    with db() as c:
        row = c.execute(f"SELECT id FROM {table} WHERE id=?", (sid,)).fetchone()
    if not row:
        return None, None, "محدوده انتخاب‌شده پیدا نشد."
    return st, sid, ""


def parse_coupon_scope_token(token: Any) -> Optional[tuple[str, int]]:
    """Parse the compact text-form scope token: ``all`` or ``product:3``.

    Accepts ``cat``/``category`` and a few Persian aliases; returns ``None``
    for anything unparseable so the caller can refuse the whole form.
    """
    raw = str(token or "").strip().lower()
    if not raw or raw in ("all", "*", "عمومی", "همه"):
        return (COUPON_SCOPE_ALL, 0)
    aliases = {
        "cat": COUPON_SCOPE_CATEGORY,
        "دسته": COUPON_SCOPE_CATEGORY,
        "دسته‌بندی": COUPON_SCOPE_CATEGORY,
        "محصول": COUPON_SCOPE_PRODUCT,
        "پلن": COUPON_SCOPE_PLAN,
    }
    parts = re.split(r"[:=]", raw, maxsplit=1)
    if len(parts) == 2:
        st = aliases.get(parts[0].strip(), parts[0].strip())
        if st in (COUPON_SCOPE_PRODUCT, COUPON_SCOPE_CATEGORY, COUPON_SCOPE_PLAN):
            num = to_int(parts[1].strip())
            if num is not None and num > 0:
                return (st, num)
    return None


def _coupon_scope_error(c, cp, order) -> Optional[str]:
    """Why this coupon cannot apply to this order's plan, or ``None``."""
    st, sid = coupon_scope(cp)
    if st == COUPON_SCOPE_ALL:
        return None
    plan = None
    if order["plan_id"]:
        plan = c.execute(
            "SELECT p.id,p.product_id,pr.category_id AS product_category_id "
            "FROM plans p LEFT JOIN products pr ON pr.id=p.product_id WHERE p.id=?",
            (int(order["plan_id"]),),
        ).fetchone()
    if st == COUPON_SCOPE_PLAN:
        if plan and int(plan["id"]) == sid:
            return None
    elif st == COUPON_SCOPE_PRODUCT:
        if plan and plan["product_id"] and int(plan["product_id"]) == sid:
            return None
    elif st == COUPON_SCOPE_CATEGORY:
        if plan and plan["product_category_id"] and int(plan["product_category_id"]) == sid:
            return None
    return (
        f"این کد فقط برای {_coupon_scope_title(c, st, sid)} است "
        "و برای این سفارش قابل استفاده نیست."
    )


def coupon_expired(cp) -> bool:
    expires_at = str(_coupon_field(cp, "expires_at", "") or "")
    return bool(expires_at) and expires_at <= now()


def coupon_expiry_label(cp) -> str:
    """Human countdown for a coupon ("۳ روز مانده" / "منقضی"); "" when it never expires."""
    expires_at = str(_coupon_field(cp, "expires_at", "") or "")
    if not expires_at:
        return ""
    if expires_at <= now():
        return "منقضی"
    try:
        from ..utils import parse_db_dt

        then = parse_db_dt(expires_at)
        if then is None:
            return ""
        seconds = (then - iran_now()).total_seconds()
    except Exception:
        return ""
    if seconds <= 0:
        return "منقضی"
    days = int(seconds // 86400)
    if days >= 1:
        return f"{days} روز مانده"
    hours = max(1, int((seconds + 3599) // 3600))
    return f"{hours} ساعت مانده"


def coupon_remaining(cp) -> Optional[int]:
    """Uses left, or ``None`` when the code has no cap."""
    max_uses = int(cp["max_uses"] or 0)
    if max_uses <= 0:
        return None
    return max(0, max_uses - int(cp["used_count"] or 0))


def coupon_value_label(cp) -> str:
    kind = str(cp["kind"] or "")
    if kind == KIND_PERCENT:
        return f"{int(cp['value'])}%"
    return money(int(cp["value"]))


COUPON_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _coupon_rule_error(kind: str, value: int, max_uses: int) -> Optional[str]:
    """Why a coupon's kind/value/uses combination is invalid, or None."""
    if kind not in COUPON_KINDS:
        return "نوع کد نامعتبر است."
    if kind == KIND_PERCENT:
        if not (0 < value <= 100):
            return "درصد باید بین ۱ تا ۱۰۰ باشد."
    elif kind == KIND_WALLET:
        if not (WALLET_CODE_MIN <= value <= WALLET_CODE_MAX):
            return (
                f"مبلغ هدیه باید بین {money(WALLET_CODE_MIN)} و {money(WALLET_CODE_MAX)} باشد."
            )
        if max_uses <= 0:
            return "کد هدیه نقدی باید سقف استفاده داشته باشد (حداقل ۱)."
    else:  # KIND_FIXED
        if value <= 0:
            return "مبلغ کد باید بزرگ‌تر از صفر باشد."
    return None


def issue_personal_coupon(
    uid: int,
    percent: int,
    days: int,
    *,
    prefix: str = "WB",
    max_uses: int = 1,
) -> str:
    """Create a personal one-use percentage coupon for ``uid``.

    Returns the code, or ``""`` when no code could be minted (collision retry
    exhausted). Used by the win-back and trial-follow-up passes.
    """
    import secrets
    from datetime import timedelta

    from ..utils import db_dt, iran_now

    expires_at = db_dt(iran_now() + timedelta(days=max(1, int(days))))
    head = str(prefix or "WB").strip().upper()[:6] or "WB"
    for _ in range(3):
        code = head + "".join(secrets.choice(COUPON_CODE_ALPHABET) for _ in range(6))
        ok, _reason = create_coupon(
            code, KIND_PERCENT, int(percent), int(max_uses),
            expires_at=expires_at, owner_user_id=int(uid),
        )
        if ok:
            return code
    return ""


def bulk_create_coupons(
    count: int,
    kind: str,
    value: int,
    max_uses: int,
    *,
    min_len: int = 8,
    max_len: int = 8,
    prefix: str = "",
    expires_at: str = "",
    min_amount: int = 0,
    max_discount: int = 0,
    scope_type: str = COUPON_SCOPE_ALL,
    scope_id: int = 0,
) -> tuple[bool, Any]:
    """Create several random coupon codes in one transaction.

    Lengths can vary per code (`min_len`..`max_len` for the random part); an
    optional prefix is prepended. Returns (True, [codes]) or (False, reason).
    """
    count = int(count or 0)
    if not (1 <= count <= 200):
        return False, "تعداد کد باید بین ۱ تا ۲۰۰ باشد."
    kind = str(kind or "").strip().lower()
    value = int(value or 0)
    max_uses = int(max_uses or 0)
    min_amount = max(0, int(min_amount or 0))
    max_discount = max(0, int(max_discount or 0))
    min_len = int(min_len or 0)
    max_len = int(max_len or 0)
    if min_len > max_len:
        min_len, max_len = max_len, min_len
    prefix = str(prefix or "").strip().upper().replace(" ", "")
    if prefix and not re.fullmatch(r"[A-Z0-9_-]{1,6}", prefix):
        return False, "پیشوند باید ۱ تا ۶ کاراکتر انگلیسی/عدد باشد (مثل ZK یا OFF)."
    if min_len < 2 or max_len > 30 or len(prefix) + max_len > 30:
        return False, "طول بخش تصادفی باید بین ۲ تا ۳۰ (منهای طول پیشوند) باشد."
    rule_error = _coupon_rule_error(kind, value, max_uses)
    if rule_error:
        return False, rule_error
    norm_type, norm_id, scope_error = normalize_coupon_scope(scope_type, scope_id)
    if scope_error:
        return False, scope_error
    scope_type = str(norm_type or COUPON_SCOPE_ALL)
    scope_id = int(norm_id or 0)
    if kind == KIND_WALLET and scope_type != COUPON_SCOPE_ALL:
        return False, "کد هدیه نقدی محدوده محصول ندارد؛ محدوده را عمومی بگذار."

    codes: list[str] = []
    seen: set[str] = set()
    with db() as c:
        for _ in range(count):
            created = None
            for _attempt in range(80):
                length = min_len if min_len == max_len else secrets.choice(
                    range(min_len, max_len + 1)
                )
                candidate = prefix + "".join(secrets.choice(COUPON_CODE_ALPHABET) for _ in range(length))
                if candidate in seen:
                    continue
                exists = c.execute("SELECT 1 FROM coupons WHERE code=?", (candidate,)).fetchone()
                if exists:
                    continue
                try:
                    c.execute(
                        "INSERT INTO coupons(code,kind,value,max_uses,used_count,is_active,"
                        "created_at,expires_at,min_amount,max_discount,scope_type,scope_id) "
                        "VALUES(?,?,?,?,0,1,?,?,?,?,?,?)",
                        (candidate, kind, value, max_uses, now(), expires_at or None,
                         min_amount, max_discount, scope_type, scope_id),
                    )
                except INTEGRITY_ERRORS:
                    continue
                created = candidate
                break
            if not created:
                raise RuntimeError("فضای کدهای تصادفی کافی نیست؛ طول یا تعداد را کم کن.")
            seen.add(created)
            codes.append(created)
    return True, codes


def create_coupon(
    code: str,
    kind: str,
    value: int,
    max_uses: int,
    *,
    expires_at: str = "",
    min_amount: int = 0,
    max_discount: int = 0,
    owner_user_id: int = 0,
    scope_type: str = COUPON_SCOPE_ALL,
    scope_id: int = 0,
) -> tuple[bool, str]:
    """Create a coupon/bonus code with the limits its kind actually needs.

    Every rule lives here so the legacy pipe form and the guided admin flow
    cannot create a code that the redemption path would have to reject.
    """
    code = (code or "").strip().replace(" ", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{2,30}", code):
        return False, "کد باید ۲ تا ۳۰ کاراکتر انگلیسی/عدد باشد."
    if kind not in COUPON_KINDS:
        return False, "نوع کد نامعتبر است."

    value = int(value or 0)
    max_uses = int(max_uses or 0)
    min_amount = max(0, int(min_amount or 0))
    max_discount = max(0, int(max_discount or 0))

    rule_error = _coupon_rule_error(kind, value, max_uses)
    if rule_error:
        return False, rule_error
    norm_type, norm_id, scope_error = normalize_coupon_scope(scope_type, scope_id)
    if scope_error:
        return False, scope_error
    scope_type = str(norm_type or COUPON_SCOPE_ALL)
    scope_id = int(norm_id or 0)
    if kind == KIND_WALLET and scope_type != COUPON_SCOPE_ALL:
        return False, "کد هدیه نقدی محدوده محصول ندارد؛ محدوده را عمومی بگذار."

    try:
        with db() as c:
            c.execute(
                "INSERT INTO coupons(code,kind,value,max_uses,used_count,is_active,"
                "created_at,expires_at,min_amount,max_discount,owner_user_id,"
                "scope_type,scope_id) "
                "VALUES(?,?,?,?,0,1,?,?,?,?,?,?,?)",
                (code, kind, value, max_uses, now(), expires_at or None,
                 min_amount, max_discount, int(owner_user_id) or None,
                 scope_type, scope_id),
            )
    except INTEGRITY_ERRORS:
        return False, "این کد قبلاً ساخته شده است."
    return True, code


def coupons_overview(limit: int = 30, offset: int = 0) -> list:
    """Coupons with the numbers an admin actually needs to judge a code."""
    with db() as c:
        return c.execute(
            "SELECT cp.*, "
            "COALESCE((SELECT SUM(o.discount_amount) FROM orders o "
            "          WHERE o.coupon_code=cp.code COLLATE NOCASE),0) AS discount_total, "
            "COALESCE((SELECT COUNT(*) FROM coupon_uses cu WHERE cu.coupon_id=cp.id),0) AS redemptions "
            "FROM coupons cp ORDER BY cp.id DESC LIMIT ? OFFSET ?",
            (max(1, int(limit)), max(0, int(offset))),
        ).fetchall()


def redeem_bonus_code(uid: int, code: str) -> tuple[bool, str]:
    """Spend a wallet (bonus) code: credit the wallet exactly once.

    The wallet write happens on this transaction's own connection on purpose:
    ``change_wallet`` opens its own connection and ``BEGIN IMMEDIATE``, which
    would nest and see a stale balance.
    """
    code = (code or "").strip()
    if not code:
        return False, "کد را بفرست."

    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")

        cp = c.execute(
            "SELECT * FROM coupons WHERE code=? COLLATE NOCASE", (code,)
        ).fetchone()
        if not cp or not int(cp["is_active"]):
            c.rollback()
            return False, "کد معتبر نیست."
        if str(cp["kind"]) != KIND_WALLET:
            c.rollback()
            return False, "این کد کد تخفیف سفارش است؛ در صفحه سفارش ثبتش کن."
        if coupon_expired(cp):
            c.rollback()
            return False, "این کد منقضی شده است."
        remaining = coupon_remaining(cp)
        if remaining is not None and remaining <= 0:
            c.rollback()
            return False, "ظرفیت این کد تمام شده است."

        rr = c.execute(
            "SELECT * FROM referral_rewards WHERE coupon_code=? COLLATE NOCASE",
            (cp["code"],),
        ).fetchone()
        owner = int(_coupon_field(cp, "owner_user_id", 0) or 0)
        if owner and owner != int(uid):
            c.rollback()
            return False, "این کد برای حساب شما صادر نشده است."
        if rr and int(rr["owner_user_id"]) != int(uid):
            c.rollback()
            return False, "این کد برای حساب شما صادر نشده است."
        if rr and rr["used_at"]:
            c.rollback()
            return False, "این کد قبلاً استفاده شده است."

        previous = c.execute(
            "SELECT 1 FROM coupon_uses WHERE coupon_id=? AND user_id=?",
            (cp["id"], uid),
        ).fetchone()
        if previous:
            c.rollback()
            return False, "قبلاً از این کد استفاده کردی."

        row = c.execute(
            "SELECT wallet_balance FROM users WHERE user_id=?", (uid,)
        ).fetchone()
        if not row:
            c.rollback()
            return False, "حساب کاربری پیدا نشد."

        amount = int(cp["value"])
        new_balance = int(row["wallet_balance"] or 0) + amount
        c.execute("UPDATE users SET wallet_balance=? WHERE user_id=?", (new_balance, uid))
        c.execute(
            "INSERT INTO wallet_transactions(user_id,amount,tx_type,reference_type,"
            "reference_id,note,created_at) VALUES(?,?,?,?,?,?,?)",
            (uid, amount, "bonus_code", "coupon", int(cp["id"]),
             f"کد هدیه {cp['code']}", now()),
        )
        # order_id 0 marks a redemption that has no order behind it.
        c.execute(
            "INSERT INTO coupon_uses(coupon_id,user_id,order_id,created_at) VALUES(?,?,0,?)",
            (cp["id"], uid, now()),
        )
        c.execute(
            "UPDATE coupons SET used_count=used_count+1 WHERE id=?", (cp["id"],)
        )
        if rr:
            c.execute(
                "UPDATE referral_rewards SET used_at=? "
                "WHERE coupon_code=? COLLATE NOCASE AND used_at IS NULL",
                (now(), cp["code"]),
            )
        c.commit()
        return True, f"{money(amount)} به کیف پول شما اضافه شد."

    except INTEGRITY_ERRORS:
        c.rollback()
        return False, "این کد همین حالا استفاده شد؛ دوباره تلاش کن."
    except Exception:
        c.rollback()
        log.exception("bonus code redeem failed uid=%s code=%s", uid, code[:30])
        return False, "خطای موقت در ثبت کد؛ دوباره تلاش کن."
    finally:
        c.close()

def apply_coupon(uid: int, oid: int, code: str) -> tuple[bool, str]:
    code = code.strip()
    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")

        order = c.execute(
            "SELECT * FROM orders WHERE id=? AND user_id=?",
            (oid, uid)
        ).fetchone()
        if not order or order["status"] != AWAIT_RECEIPT:
            c.rollback()
            return False, "سفارش قابل تخفیف نیست."
        if order["coupon_code"]:
            c.rollback()
            return False, "قبلاً روی این سفارش تخفیف اعمال شده."

        cp = c.execute(
            "SELECT * FROM coupons WHERE code=? COLLATE NOCASE",
            (code,)
        ).fetchone()
        if not cp or not cp["is_active"]:
            c.rollback()
            return False, "کد تخفیف معتبر نیست."
        if str(cp["kind"]) == KIND_WALLET:
            c.rollback()
            return False, "این کد هدیه نقدی است؛ از کیف پول ثبتش کن."
        if coupon_expired(cp):
            c.rollback()
            return False, "این کد تخفیف منقضی شده است."

        rr = c.execute(
            "SELECT * FROM referral_rewards WHERE coupon_code=? COLLATE NOCASE",
            (cp["code"],)
        ).fetchone()
        owner = int(_coupon_field(cp, "owner_user_id", 0) or 0)
        if owner and owner != int(uid):
            c.rollback()
            return False, "این کد برای حساب شما صادر نشده است."
        if rr and int(rr["owner_user_id"]) != int(uid):
            c.rollback()
            return False, "این کد جایزه شخصی است و برای حساب شما صادر نشده."
        if rr and rr["used_at"]:
            c.rollback()
            return False, "این کد جایزه قبلاً استفاده شده."

        scope_error = _coupon_scope_error(c, cp, order)
        if scope_error:
            c.rollback()
            return False, scope_error

        if cp["max_uses"] > 0 and cp["used_count"] >= cp["max_uses"]:
            c.rollback()
            return False, "ظرفیت کد تخفیف تمام شده."

        previous = c.execute(
            "SELECT 1 FROM coupon_uses WHERE coupon_id=? AND user_id=?",
            (cp["id"], uid)
        ).fetchone()
        if previous:
            c.rollback()
            return False, "قبلاً از این کد استفاده کردی."

        base = int(order["base_amount"])
        min_amount = int(_coupon_field(cp, "min_amount", 0) or 0)
        if min_amount and base < min_amount:
            c.rollback()
            return False, f"این کد برای سفارش‌های بالای {money(min_amount)} است."

        if cp["kind"] == KIND_PERCENT:
            discount = int(base * min(max(int(cp["value"]), 0), 100) / 100)
            cap = int(_coupon_field(cp, "max_discount", 0) or 0)
            if cap:
                discount = min(discount, cap)
        elif cp["kind"] == KIND_FIXED:
            discount = min(max(int(cp["value"]), 0), base)
        else:
            c.rollback()
            return False, "نوع کد تخفیف معتبر نیست."

        final = max(0, base - discount)

        cur = c.execute(
            "UPDATE orders SET discount_amount=?,final_amount=?,coupon_code=?,updated_at=? "
            "WHERE id=? AND user_id=? AND status=? AND coupon_code IS NULL",
            (discount, final, cp["code"], now(), oid, uid, AWAIT_RECEIPT)
        )
        if cur.rowcount != 1:
            c.rollback()
            return False, "وضعیت سفارش تغییر کرده؛ دوباره تلاش کن."

        c.execute(
            "INSERT INTO coupon_uses(coupon_id,user_id,order_id,created_at) VALUES(?,?,?,?)",
            (cp["id"], uid, oid, now())
        )
        c.execute(
            "UPDATE coupons SET used_count=used_count+1 WHERE id=?",
            (cp["id"],)
        )

        if rr:
            c.execute(
                "UPDATE referral_rewards SET used_at=? "
                "WHERE coupon_code=? COLLATE NOCASE AND used_at IS NULL",
                (now(), cp["code"])
            )

        c.commit()
        return True, f"{money(discount)} تخفیف اعمال شد."

    except INTEGRITY_ERRORS:
        c.rollback()
        return False, "این کد قبلاً استفاده یا رزرو شده."
    except Exception:
        c.rollback()
        log.exception("coupon apply failed uid=%s order=%s", uid, oid)
        return False, "خطای موقت در اعمال کد؛ دوباره تلاش کن."
    finally:
        c.close()
