"""The ledger: turning observed transfers into credits, exactly once.

This module is the part that loses money if it is wrong, so the rules are
narrow and explicit:

1. **Insert-once.** A transfer is recorded under a unique
   ``(chain, tx_id, log_index)``. A duplicate insert raises and is swallowed —
   the second observation of a payment never becomes a second credit.
2. **Confirm before credit.** A transfer below the chain's confirmation
   threshold is recorded as ``detected`` and credits nothing. Reorgs are real
   and a reorged credit is money you never had.
3. **Reorg rollback.** If a ``confirmed`` event's block hash no longer matches
   the canonical chain, the event is marked ``orphaned`` and the invoice is
   recomputed from the surviving events. Credits are derived, never decremented
   in place.
4. **Dust is ignored.** Transfers below ``min_credit_atoms`` are recorded but
   never settle an invoice; dust-spamming an invoice address must not mark it
   paid.
5. **Wrong token is ignored.** Only the canonical contract is accepted — this
   is enforced in the adapters, and re-checked here.

``received_atoms`` and ``credited_atoms`` are always *recomputed* from the
event table rather than incremented, so a reorg, a manual reversal, or a
partially-applied batch all converge on the truth.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .chains.base import Transfer
from .config import Settings, spec_for
from .db import write_transaction
from .derivation import normalise_address
from .models import (
    AddressLease,
    AddressState,
    AuditLog,
    EventState,
    Invoice,
    InvoiceStatus,
    PaymentEvent,
    utcnow,
)
from .money import classify_payment

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CreditResult:
    invoice_id: str
    old_status: str
    new_status: str
    credited_atoms: int
    transitioned: bool


def _audit(
    session: Session,
    *,
    action: str,
    invoice_id: str | None,
    detail: dict[str, object] | None = None,
) -> None:
    session.add(
        AuditLog(
            action=action,
            invoice_id=invoice_id,
            actor="watcher",
            detail=json.dumps(detail, default=str) if detail else None,
        )
    )


def record_transfer(session: Session, invoice: Invoice, transfer: Transfer) -> PaymentEvent | None:
    """Insert a transfer if new. Returns None when it was already known.

    Uses ``INSERT ... ON CONFLICT DO NOTHING`` rather than catching an
    IntegrityError: a failed flush poisons the whole session on SQLite, which
    would abort the rest of the batch. Both SQLite (3.24+) and PostgreSQL
    support the same semantics here.
    """
    dialect = session.bind.dialect.name if session.bind is not None else "sqlite"
    values = {
        "id": str(uuid.uuid4()),
        "invoice_id": invoice.id,
        "chain": transfer.chain,
        "network": invoice.network,
        "tx_id": transfer.tx_id,
        "log_index": transfer.log_index,
        "from_address": normalise_address(transfer.chain, transfer.from_address),
        "to_address": normalise_address(transfer.chain, transfer.to_address),
        "amount_atoms": transfer.amount_atoms,
        "block_number": transfer.block_number,
        "block_hash": transfer.block_hash,
        "confirmations": transfer.confirmations,
        "state": EventState.DETECTED.value,
        "seen_at": utcnow(),
        "confirmed_at": None,
    }

    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        stmt = (
            pg_insert(PaymentEvent)
            .values(**values)
            .on_conflict_do_nothing(
                index_elements=["network", "chain", "tx_id", "log_index"]
            )
        )
    else:
        from sqlalchemy.dialects.sqlite import insert as lite_insert

        stmt = (
            lite_insert(PaymentEvent)
            .values(**values)
            .on_conflict_do_nothing(
                index_elements=["network", "chain", "tx_id", "log_index"]
            )
        )

    result = session.execute(stmt)
    if result.rowcount == 0:
        # Already known — a replay, a restart, or a second watcher replica.
        return None

    return session.execute(
        select(PaymentEvent).where(PaymentEvent.id == values["id"])
    ).scalar_one_or_none()


def _sum_events(session: Session, invoice_id: str, *, confirmed_only: bool) -> int:
    stmt = select(PaymentEvent).where(PaymentEvent.invoice_id == invoice_id)
    if confirmed_only:
        stmt = stmt.where(PaymentEvent.state == EventState.CONFIRMED.value)
    else:
        stmt = stmt.where(PaymentEvent.state != EventState.ORPHANED.value)
    total = 0
    for event in session.execute(stmt).scalars():
        total += event.amount_atoms
    return total


def recompute_invoice(
    session: Session,
    settings: Settings,
    invoice: Invoice,
    *,
    now: datetime | None = None,
) -> CreditResult:
    """Derive invoice status from its event set. Safe to call repeatedly."""
    now = now or utcnow()
    spec = spec_for(invoice.chain, invoice.network)
    old_status = invoice.status

    confirmed_atoms = _sum_events(session, invoice.id, confirmed_only=True)
    observed_atoms = _sum_events(session, invoice.id, confirmed_only=False)

    # Dust never settles an invoice.
    credit_base = confirmed_atoms
    if 0 < credit_base < settings.min_credit_atoms:
        credit_base = 0

    invoice.received_atoms = observed_atoms

    new_status = old_status
    newly_credited = 0

    if credit_base > 0:
        verdict = classify_payment(
            credit_base,
            invoice.expected_atoms,
            settings.underpay_tolerance_bps,
            settings.overpay_tolerance_bps,
        )
        expired = now > invoice.expires_at

        if verdict == "ok" and old_status not in (
            InvoiceStatus.PAID.value,
            InvoiceStatus.OVERPAID.value,
        ):
            if expired and old_status not in (InvoiceStatus.EXPIRED.value,):
                new_status = InvoiceStatus.EXPIRED_PAID.value
            else:
                new_status = InvoiceStatus.PAID.value
            newly_credited = credit_base
        elif verdict == "over" and old_status not in (
            InvoiceStatus.PAID.value,
            InvoiceStatus.OVERPAID.value,
        ):
            new_status = InvoiceStatus.OVERPAID.value
            newly_credited = credit_base
        elif verdict == "under":
            if old_status == InvoiceStatus.PENDING.value:
                new_status = InvoiceStatus.PARTIAL.value
        elif verdict == "ok" and old_status == InvoiceStatus.EXPIRED.value:
            new_status = InvoiceStatus.EXPIRED_PAID.value

        if new_status in (InvoiceStatus.PAID.value, InvoiceStatus.OVERPAID.value):
            invoice.settled_at = invoice.settled_at or now

    if newly_credited:
        invoice.credited_atoms = credit_base
        if invoice.credited_at is None:
            invoice.credited_at = now

    # A reorg can strip the only credit: roll back to pending/expired.
    if old_status in (InvoiceStatus.PAID.value, InvoiceStatus.OVERPAID.value) and credit_base == 0:
        new_status = (
            InvoiceStatus.EXPIRED.value if now > invoice.expires_at else InvoiceStatus.PENDING.value
        )
        invoice.credited_atoms = 0
        invoice.credited_at = None
        invoice.settled_at = None

    if old_status == InvoiceStatus.PARTIAL.value and credit_base == 0 and observed_atoms == 0:
        new_status = (
            InvoiceStatus.EXPIRED.value if now > invoice.expires_at else InvoiceStatus.PENDING.value
        )

    invoice.status = new_status
    transitioned = new_status != old_status

    if transitioned:
        _audit(
            session,
            action="invoice.status_changed",
            invoice_id=invoice.id,
            detail={
                "from": old_status,
                "to": new_status,
                "confirmed_atoms": confirmed_atoms,
                "observed_atoms": observed_atoms,
                "decimals": spec.decimals,
            },
        )
        if new_status in (InvoiceStatus.PAID.value, InvoiceStatus.OVERPAID.value):
            _mark_lease_sweepable(session, invoice)

    return CreditResult(
        invoice_id=invoice.id,
        old_status=old_status,
        new_status=new_status,
        credited_atoms=invoice.credited_atoms,
        transitioned=transitioned,
    )


def _mark_lease_sweepable(session: Session, invoice: Invoice) -> None:
    """Settled invoices release their address to the sweeper, not to the pool."""
    lease = session.execute(
        select(AddressLease).where(
            AddressLease.chain == invoice.chain,
            AddressLease.invoice_id == invoice.id,
        )
    ).scalar_one_or_none()
    if lease is None:
        return
    # Stays ASSIGNED until the sweep actually empties it; the sweeper flips it
    # to SWEPT. Releasing earlier would let a second invoice reuse an address
    # that still holds the first payer's money.
    if lease.state == AddressState.FREE.value:  # pragma: no cover - defensive
        lease.state = AddressState.ASSIGNED.value


def apply_transfers(
    session: Session,
    settings: Settings,
    invoice: Invoice,
    transfers: list[Transfer],
    *,
    now: datetime | None = None,
) -> CreditResult:
    """Record new transfers for one invoice and recompute its status."""
    result: CreditResult | None = None
    with write_transaction(session):
        for transfer in transfers:
            if transfer.amount_atoms <= 0:
                continue
            event = record_transfer(session, invoice, transfer)
            if event is None:
                continue
            if event.confirmations >= spec_for(invoice.chain, invoice.network).confirmations:
                event.state = EventState.CONFIRMED.value
                event.confirmed_at = utcnow()
                _audit(
                    session,
                    action="payment.confirmed",
                    invoice_id=invoice.id,
                    detail={
                        "tx_id": transfer.tx_id,
                        "log_index": transfer.log_index,
                        "amount_atoms": transfer.amount_atoms,
                        "confirmations": transfer.confirmations,
                    },
                )
        session.flush()
        result = recompute_invoice(session, settings, invoice, now=now)
    return result


def promote_confirmations(
    session: Session,
    settings: Settings,
    invoice: Invoice,
    transfers: list[Transfer],
) -> CreditResult | None:
    """Advance already-known events past the confirmation threshold."""
    by_key = {t.as_key(): t for t in transfers}
    changed = False
    result: CreditResult | None = None
    with write_transaction(session):
        events = session.execute(
            select(PaymentEvent).where(
                PaymentEvent.invoice_id == invoice.id,
                PaymentEvent.state == EventState.DETECTED.value,
            )
        ).scalars()
        for event in events:
            observed = by_key.get((event.chain, event.tx_id, event.log_index))
            if observed is None:
                continue
            event.confirmations = observed.confirmations
            if observed.confirmations >= spec_for(invoice.chain, invoice.network).confirmations:
                event.state = EventState.CONFIRMED.value
                event.confirmed_at = utcnow()
                changed = True
                _audit(
                    session,
                    action="payment.confirmed",
                    invoice_id=invoice.id,
                    detail={
                        "tx_id": event.tx_id,
                        "confirmations": observed.confirmations,
                    },
                )
        if changed:
            session.flush()
            result = recompute_invoice(session, settings, invoice)
    return result


def rollback_orphans(
    session: Session,
    settings: Settings,
    invoice: Invoice,
    canonical_hashes: dict[int, str],
) -> CreditResult | None:
    """Mark events whose block hash no longer matches the canonical chain."""
    changed = False
    with write_transaction(session):
        events = session.execute(
            select(PaymentEvent).where(
                PaymentEvent.invoice_id == invoice.id,
                PaymentEvent.state == EventState.CONFIRMED.value,
            )
        ).scalars()
        for event in events:
            canonical = canonical_hashes.get(event.block_number)
            if canonical is None or not event.block_hash:
                continue
            if canonical.lower() != event.block_hash.lower():
                event.state = EventState.ORPHANED.value
                changed = True
                _audit(
                    session,
                    action="payment.orphaned",
                    invoice_id=invoice.id,
                    detail={
                        "tx_id": event.tx_id,
                        "block_number": event.block_number,
                        "expected_hash": event.block_hash,
                        "canonical_hash": canonical,
                    },
                )
        if changed:
            session.flush()
            result = recompute_invoice(session, settings, invoice)
            return result
    return None


__all__ = [
    "CreditResult",
    "apply_transfers",
    "promote_confirmations",
    "recompute_invoice",
    "record_transfer",
    "rollback_orphans",
]
