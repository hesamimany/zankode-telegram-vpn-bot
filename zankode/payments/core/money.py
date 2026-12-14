"""Integer-only money handling.

Every amount in this package is an integer count of token atoms (the smallest
indivisible unit). Floats are never used for money anywhere in the codebase —
a float round-trip on an 18-decimal value silently loses atoms, and that
mismatch is indistinguishable from an underpayment.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

__all__ = [
    "AmountError",
    "atoms_to_decimal",
    "classify_payment",
    "compute_amount_atoms",
    "decimal_to_atoms",
    "format_amount",
    "is_within_tolerance",
    "parse_decimal",
]


class AmountError(ValueError):
    """Raised when an amount cannot be represented exactly."""


def parse_decimal(value: str | int | Decimal) -> Decimal:
    """Parse a human-entered amount. Rejects floats outright."""
    if isinstance(value, float):
        raise AmountError("floats are not accepted for money; pass a string or Decimal")
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise AmountError(f"not a valid amount: {value!r}") from exc
    if parsed.is_nan() or parsed.is_infinite():
        raise AmountError(f"not a finite amount: {value!r}")
    return parsed


def decimal_to_atoms(amount: str | int | Decimal, decimals: int) -> int:
    """Convert a human amount to atoms, refusing to silently truncate."""
    parsed = parse_decimal(amount)
    scaled = parsed.scaleb(decimals)
    if scaled != scaled.to_integral_value():
        raise AmountError(
            f"{parsed} has more precision than {decimals} decimals allows; "
            "rounding here would corrupt the ledger"
        )
    atoms = int(scaled)
    if atoms < 0:
        raise AmountError("amount must be non-negative")
    return atoms


def atoms_to_decimal(atoms: int, decimals: int) -> Decimal:
    if not isinstance(atoms, int):
        raise AmountError("atoms must be an int")
    return Decimal(atoms).scaleb(-decimals)


def format_amount(atoms: int, decimals: int) -> str:
    """Render atoms as a fixed-point string without scientific notation."""
    value = atoms_to_decimal(atoms, decimals)
    return f"{value:.{decimals}f}".rstrip("0").rstrip(".") or "0"


def is_within_tolerance(
    paid_atoms: int,
    expected_atoms: int,
    underpay_bps: int = 50,
    overpay_bps: int = 200,
) -> bool:
    """True when ``paid`` counts as settling ``expected``.

    A payer whose exchange skims a network fee routinely lands 1-30 bps short;
    treating that as unpaid loses the sale. The window is deliberately tight
    on both sides: generous underpay tolerance lets a payer settle a $100
    invoice with $99, generous overpay tolerance hides a mis-sent amount.
    """
    if expected_atoms <= 0:
        raise AmountError("expected amount must be positive")
    if paid_atoms <= 0:
        return False
    low = expected_atoms * (10_000 - underpay_bps) // 10_000
    high = expected_atoms * (10_000 + overpay_bps) // 10_000
    return low <= paid_atoms <= high


def compute_amount_atoms(
    amount: str | int | Decimal,
    decimals: int,
    *,
    round_to: int = 0,
) -> int:
    """Atoms for a human amount, optionally snapped to a ``round_to`` quantum.

    Snapping exists so invoices read ``12.34`` rather than ``12.339914``; a
    unique-looking decimal is also a mild anti-collision measure when several
    invoices are open on the same address family. It rounds *up*, so the
    merchant never asks for less than the stated price.
    """
    atoms = decimal_to_atoms(amount, decimals)
    if round_to > 0:
        remainder = atoms % round_to
        if remainder:
            atoms += round_to - remainder
    return atoms


def classify_payment(
    paid_atoms: int,
    expected_atoms: int,
    underpay_bps: int = 50,
    overpay_bps: int = 200,
) -> str:
    """Classify a payment relative to an invoice: under | ok | over."""
    if paid_atoms <= 0:
        return "under"
    low = expected_atoms * (10_000 - underpay_bps) // 10_000
    high = expected_atoms * (10_000 + overpay_bps) // 10_000
    if paid_atoms < low:
        return "under"
    if paid_atoms > high:
        return "over"
    return "ok"
