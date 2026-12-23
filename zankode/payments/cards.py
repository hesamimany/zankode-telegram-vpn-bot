# -*- coding: utf-8 -*-
"""Card-to-card payment cards: validation, CRUD and the single active card.

The shop used to hold exactly one destination card in two flat settings
(``card_number`` / ``card_holder``). That cannot express "add a second card,
switch to it, delete the old one", and it leaves no audit trail of which card a
buyer was actually told to pay. This module owns the ``payment_cards`` table
instead:

* **One active card at a time**, enforced by a partial unique index
  (``is_active = 1``) rather than by convention, so a bug cannot ship two
  "active" cards and make the invoice screen ambiguous.
* **A frozen snapshot per order.** ``activate_card`` only changes the default
  for *future* orders; every order stores the number and holder it displayed
  (see ``storage.create_order`` / ``snapshot_card``), so an admin editing the
  card list never rewrites history a payer already acted on.
* **Backward compatibility.** Whenever the active card changes, the legacy
  ``card_number`` / ``card_holder`` settings are mirrored, so any remaining
  reader keeps showing the same card the new panel shows.

Card numbers are validated (16 digits, Luhn, known Iranian BIN) but never
treated as a secret: the payer sends their own card number so an admin can match
an incoming transfer, and the last four digits plus the BIN are shown back.
"""

from __future__ import annotations

import random
import re
from typing import Any, Optional

from ..storage import _insert_returning_id, audit, db, now, set_setting, setting
from ..utils import normalize_digits

# Issuer identification numbers (first six digits) for Iranian bank cards.
# A BIN is a display nicety, never a validity rule: an unknown prefix still
# makes a perfectly usable card, so it resolves to "نامشخص" instead of failing.
BANK_BINS: dict[str, str] = {
    "603799": "بانک ملی ایران",
    "603770": "بانک ملی ایران",
    "610433": "بانک ملت",
    "991020": "بانک ملت",
    "627412": "بانک اقتصاد نوین",
    "627381": "بانک انصار",
    "505785": "بانک ایران زمین",
    "636214": "بانک کشاورزی",
    "627488": "بانک کشاورزی",
    "627648": "بانک توسعه صادرات ایران",
    "628023": "بانک مسکن",
    "622106": "بانک پارسیان",
    "627353": "بانک پاسارگاد",
    "627884": "بانک پاسارگاد",
    "639347": "بانک پاسارگاد",
    "639607": "بانک سرمایه",
    "639346": "بانک سینا",
    "627961": "بانک صنعت و معدن",
    "589210": "بانک سپه",
    "589463": "بانک رفاه کارگران",
    "502938": "بانک دی",
    "585983": "بانک مهر اقتصاد",
    "636949": "بانک حکمت ایرانیان",
    "627760": "پست بانک ایران",
    "621986": "بانک سامان",
}

CARD_LENGTH = 16

_DIGITS_RE = re.compile(r"\d+")


def normalize_card_number(value: Any) -> Optional[str]:
    """Return the 16 digit form of a card number, or ``None``.

    Accepts Persian/Arabic digits, spaces, dashes and dots, because that is what
    people type and what a bank receipt shows.
    """
    raw = normalize_digits(str(value or ""))
    digits = "".join(_DIGITS_RE.findall(raw))
    if len(digits) != CARD_LENGTH:
        return None
    return digits


def luhn_valid(number: str) -> bool:
    """Standard Luhn checksum. Every Iranian bank card satisfies it."""
    digits = [int(c) for c in number if c.isdigit()]
    if len(digits) != CARD_LENGTH:
        return False
    total = 0
    for index, digit in enumerate(reversed(digits)):
        if index % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def bank_for(number: str) -> str:
    """Bank name for a card number, or an empty string when the BIN is unknown."""
    return BANK_BINS.get(str(number or "")[:6], "")


def format_card(number: str, *, masked: bool = False) -> str:
    """Group a card number in fours; ``masked`` hides the middle eight digits."""
    digits = str(number or "")
    if masked and len(digits) == CARD_LENGTH:
        digits = f"{digits[:6]}{'*' * 6}{digits[-4:]}"
    return " ".join(digits[i:i + 4] for i in range(0, len(digits), 4))


def parse_card_input(value: Any) -> tuple[Optional[str], str]:
    """Validate a user/admin supplied card number.

    Returns ``(number, "")`` on success or ``(None, reason)`` where ``reason`` is
    already user-facing Persian so callers do not invent their own wording.
    """
    raw = str(value or "").strip()
    if not raw:
        return None, "شماره کارت خالی است."
    digits = normalize_card_number(raw)
    if digits is None:
        return None, "شماره کارت باید ۱۶ رقم باشد."
    if not luhn_valid(digits):
        return None, "شماره کارت معتبر نیست؛ ارقام را دوباره بررسی کنید."
    return digits, ""


# ======================== Storage ========================

def _row_to_card(row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "card_number": str(row["card_number"]),
        "holder": str(row["holder"] or ""),
        "bank": str(row["bank"] or ""),
        "note": str(row["note"] or ""),
        "is_active": int(row["is_active"] or 0),
        "in_shuffle": int(row["in_shuffle"] or 0),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_cards() -> list[dict[str, Any]]:
    with db() as c:
        rows = c.execute(
            "SELECT * FROM payment_cards ORDER BY is_active DESC, id ASC"
        ).fetchall()
    return [_row_to_card(r) for r in rows]


def get_card(card_id: Any) -> Optional[dict[str, Any]]:
    try:
        cid = int(card_id)
    except (TypeError, ValueError):
        return None
    with db() as c:
        row = c.execute("SELECT * FROM payment_cards WHERE id=?", (cid,)).fetchone()
    return _row_to_card(row) if row else None


def active_card() -> Optional[dict[str, Any]]:
    """The card new orders must pay to, or ``None`` when none is active."""
    with db() as c:
        row = c.execute(
            "SELECT * FROM payment_cards WHERE is_active=1 ORDER BY id LIMIT 1"
        ).fetchone()
    return _row_to_card(row) if row else None


def shuffle_cards() -> list[dict[str, Any]]:
    """Cards currently in the random-rotation pool, stable order by id."""
    with db() as c:
        rows = c.execute(
            "SELECT * FROM payment_cards WHERE in_shuffle=1 ORDER BY id ASC"
        ).fetchall()
    return [_row_to_card(r) for r in rows]


def destination_card_for_order() -> Optional[dict[str, Any]]:
    """Pick the destination card a new order will freeze.

    When at least one card is added to the shuffle pool, a random member of
    that pool is used so orders rotate between cards; otherwise the single
    active card is the destination, exactly as before.
    """
    pool = shuffle_cards()
    if pool:
        return random.choice(pool)
    return active_card()


def set_shuffle(card_id: Any, enabled: bool, actor: Optional[int] = None) -> bool:
    """Add a card to, or remove it from, the random-rotation pool."""
    card = get_card(card_id)
    if not card:
        return False
    with db() as c:
        c.execute(
            "UPDATE payment_cards SET in_shuffle=?, updated_at=? WHERE id=?",
            (1 if enabled else 0, now(), card["id"]),
        )
    audit(actor, "card_shuffle", f"card={card['id']};{'on' if enabled else 'off'}")
    return True


def count_cards() -> int:
    with db() as c:
        return int(c.execute("SELECT COUNT(*) FROM payment_cards").fetchone()[0])


def _mirror_legacy_settings(card: Optional[dict[str, Any]]) -> None:
    """Keep the flat ``card_number`` / ``card_holder`` settings in step.

    Wallet top-ups and older screens still read them; two sources of truth that
    disagree is how a buyer pays to a card the panel no longer shows.
    """
    if not card:
        set_setting("card_number", "")
        set_setting("card_holder", "")
        return
    set_setting("card_number", format_card(card["card_number"]))
    set_setting("card_holder", card["holder"])


def activate_card(card_id: Any, actor: Optional[int] = None) -> bool:
    """Make ``card_id`` the only active card. Clears first, so the partial
    unique index on ``is_active=1`` can never see two active rows."""
    card = get_card(card_id)
    if not card:
        return False
    stamp = now()
    with db() as c:
        c.execute("UPDATE payment_cards SET is_active=0, updated_at=? WHERE is_active=1", (stamp,))
        c.execute(
            "UPDATE payment_cards SET is_active=1, updated_at=? WHERE id=?",
            (stamp, card["id"]),
        )
    _mirror_legacy_settings(get_card(card["id"]))
    audit(actor, "card_activate", f"card={card['id']};{card['card_number'][-4:]}")
    return True


def add_card(
    card_number: Any,
    holder: str,
    *,
    bank: str = "",
    note: str = "",
    actor: Optional[int] = None,
) -> tuple[Optional[int], str]:
    """Insert a card. The first card added becomes active automatically."""
    number, error = parse_card_input(card_number)
    if number is None:
        return None, error
    holder = str(holder or "").strip()
    if not holder:
        return None, "نام صاحب کارت را وارد کنید."
    with db() as c:
        existing = c.execute(
            "SELECT id FROM payment_cards WHERE card_number=?", (number,)
        ).fetchone()
        if existing:
            return None, "این شماره کارت قبلاً ثبت شده است."
        stamp = now()
        # Backend-neutral: SQLite exposes lastrowid, Postgres needs RETURNING id.
        # Using lastrowid directly crashed startup on Postgres in the legacy-card
        # import below, where this INSERT actually runs.
        new_id = _insert_returning_id(
            c,
            "INSERT INTO payment_cards(card_number,holder,bank,note,is_active,created_at,updated_at) "
            "VALUES(?,?,?,?,0,?,?)",
            (number, holder[:80], (bank or bank_for(number))[:60], str(note or "")[:200], stamp, stamp),
        )
        has_active = c.execute(
            "SELECT 1 FROM payment_cards WHERE is_active=1 LIMIT 1"
        ).fetchone()
        if not has_active:
            c.execute("UPDATE payment_cards SET is_active=1 WHERE id=?", (new_id,))
    if not has_active:
        _mirror_legacy_settings(get_card(new_id))
    audit(actor, "card_add", f"card={new_id};{number[-4:]}")
    return new_id, ""


def update_card(
    card_id: Any,
    *,
    holder: Optional[str] = None,
    bank: Optional[str] = None,
    note: Optional[str] = None,
    actor: Optional[int] = None,
) -> tuple[bool, str]:
    """Edit the descriptive fields. The number itself is immutable on purpose:
    changing it in place would silently redirect every open order that has not
    been paid yet. Add a new card and activate it instead."""
    card = get_card(card_id)
    if not card:
        return False, "کارت پیدا نشد."
    fields: list[str] = []
    values: list[Any] = []
    if holder is not None:
        holder = str(holder).strip()
        if not holder:
            return False, "نام صاحب کارت نمی‌تواند خالی باشد."
        fields.append("holder=?")
        values.append(holder[:80])
    if bank is not None:
        fields.append("bank=?")
        values.append(str(bank).strip()[:60])
    if note is not None:
        fields.append("note=?")
        values.append(str(note).strip()[:200])
    if not fields:
        return False, "چیزی برای تغییر نیست."
    fields.append("updated_at=?")
    values.append(now())
    values.append(card["id"])
    with db() as c:
        c.execute(f"UPDATE payment_cards SET {','.join(fields)} WHERE id=?", values)
    if card["is_active"]:
        _mirror_legacy_settings(get_card(card["id"]))
    audit(actor, "card_edit", f"card={card['id']}")
    return True, ""


def delete_card(card_id: Any, actor: Optional[int] = None) -> bool:
    """Delete a card. Deleting the active one promotes the oldest remaining card
    so card payments never end up silently unavailable after an admin cleanup."""
    card = get_card(card_id)
    if not card:
        return False
    with db() as c:
        c.execute("DELETE FROM payment_cards WHERE id=?", (card["id"],))
    audit(actor, "card_delete", f"card={card['id']};{card['card_number'][-4:]}")
    if card["is_active"]:
        remaining = list_cards()
        if remaining:
            activate_card(remaining[0]["id"], actor)
        else:
            _mirror_legacy_settings(None)
    return True


def ensure_legacy_card() -> Optional[int]:
    """Import the pre-existing single card setting once, as the active card.

    Existing installs have a card in ``settings`` and an empty
    ``payment_cards`` table. Without this the shop would start refusing card
    payments after the upgrade. Idempotent: only runs while the table is empty.
    """
    if count_cards() > 0:
        return None
    legacy_number = setting("card_number", "").strip()
    number, error = parse_card_input(legacy_number)
    if number is None:
        return None
    holder = setting("card_holder", "").strip() or "صاحب کارت"
    new_id, error = add_card(number, holder, note="واردشده از تنظیمات قبلی")
    return new_id


def summary_line() -> str:
    """One-line status for the admin hub."""
    cards = list_cards()
    if not cards:
        return "بدون کارت فعال"
    active = next((c for c in cards if c["is_active"]), None)
    shuffled = sum(1 for c in cards if c["in_shuffle"])
    tail = active["card_number"][-4:] if active else ""
    if not active:
        base = f"{len(cards)} کارت • هیچ‌کدام فعال نیست"
    else:
        base = f"{len(cards)} کارت • فعال: ****{tail}"
    if shuffled:
        base += f" • 🔀 چرخش: {shuffled} کارت"
    return base


__all__ = [
    "BANK_BINS",
    "CARD_LENGTH",
    "activate_card",
    "active_card",
    "add_card",
    "bank_for",
    "count_cards",
    "delete_card",
    "destination_card_for_order",
    "ensure_legacy_card",
    "format_card",
    "get_card",
    "list_cards",
    "luhn_valid",
    "normalize_card_number",
    "parse_card_input",
    "set_shuffle",
    "shuffle_cards",
    "summary_line",
    "update_card",
]
