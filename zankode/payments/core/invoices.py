"""Invoice lifecycle: create, allocate an address, expire, cancel, read status.

Every state transition writes an ``audit_log`` row, so "why was this user
credited / not credited" is answerable after the fact without re-deriving
anything from chain state.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import ChainSpec, Settings, spec_for
from .db import write_transaction
from .derivation import derive_address
from .models import (
    AddressLease,
    AddressState,
    AuditLog,
    Invoice,
    InvoiceStatus,
    utcnow,
)
from .money import compute_amount_atoms, format_amount


class InvoiceError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class InvoiceView:
    """Chain-agnostic snapshot for the bot layer."""

    id: str
    status: str
    chain: str
    network: str
    asset: str
    address: str
    expected_atoms: int
    received_atoms: int
    expected_human: str
    received_human: str
    expires_at: datetime
    is_open: bool
    amount_uri: str


def _audit(
    session: Session,
    *,
    action: str,
    invoice_id: str | None = None,
    actor: str = "system",
    detail: dict[str, Any] | None = None,
) -> None:
    session.add(
        AuditLog(
            action=action,
            invoice_id=invoice_id,
            actor=actor,
            detail=json.dumps(detail, default=str) if detail else None,
        )
    )


def _allocate_lease(session: Session, settings: Settings, chain_key: str) -> AddressLease:
    """Row-locked lease allocation — two invoices can never share an address."""
    spec = settings.spec_for(chain_key)
    xpub = settings.xpub_for(chain_key)
    if not xpub:
        raise InvoiceError(f"no xpub configured for chain {chain_key!r}")

    stmt = (
        select(AddressLease)
        .where(
            AddressLease.network == settings.network,
            AddressLease.chain == chain_key,
            AddressLease.state == AddressState.FREE.value,
        )
        .order_by(AddressLease.derivation_index)
        .limit(1)
    )
    if session.bind is not None and session.bind.dialect.name != "sqlite":
        stmt = stmt.with_for_update(skip_locked=True)

    lease = session.execute(stmt).scalar_one_or_none()
    if lease is not None:
        return lease

    if spec.address_strategy == "pool":
        raise InvoiceError(
            "tron address pool exhausted — pre-activate more addresses "
            "(~1.1 TRX each) and insert them as state='free'"
        )

    # Fresh-derivation chains: mint the next index under a lock.
    max_index = session.execute(
        select(func.max(AddressLease.derivation_index)).where(
            AddressLease.network == settings.network, AddressLease.chain == chain_key
        )
    ).scalar()
    next_index = 0 if max_index is None else int(max_index) + 1
    lease = AddressLease(
        chain=chain_key,
        network=settings.network,
        address=derive_address(xpub, chain_key, next_index),
        derivation_index=next_index,
        state=AddressState.FREE.value,
        activated=True,  # EVM addresses need no activation
    )
    session.add(lease)
    session.flush()
    return lease


def seed_pool(
    session: Session,
    settings: Settings,
    chain_key: str,
    *,
    start_index: int = 0,
    count: int = 10,
    mark_activated: bool = True,
) -> list[str]:
    """Insert a pre-activated address pool (Tron) or pre-derive indices (EVM)."""
    xpub = settings.xpub_for(chain_key)
    if not xpub:
        raise InvoiceError(f"no xpub configured for chain {chain_key!r}")

    existing = set(
        session.execute(
            select(AddressLease.derivation_index).where(
                AddressLease.network == settings.network, AddressLease.chain == chain_key
            )
        ).scalars()
    )
    created: list[str] = []
    for index in range(start_index, start_index + count):
        if index in existing:
            continue
        address = derive_address(xpub, chain_key, index)
        session.add(
            AddressLease(
                chain=chain_key,
                network=settings.network,
                address=address,
                derivation_index=index,
                state=AddressState.FREE.value,
                activated=mark_activated,
            )
        )
        created.append(address)
    return created


def create_invoice(
    session: Session,
    settings: Settings,
    *,
    bot_id: str,
    user_id: str,
    chain: str,
    amount: str | int,
    reference: str | None = None,
    metadata: dict[str, Any] | None = None,
    ttl_seconds: int | None = None,
) -> Invoice:
    """Create an invoice and bind an address to it atomically."""
    if chain not in settings.chains():
        raise InvoiceError(f"unknown chain {chain!r} on {settings.network}")
    spec = settings.spec_for(chain)
    if not spec.has_contract:
        raise InvoiceError(
            f"no token contract configured for {chain} on {settings.network}; "
            f"set PAYMENTS_CONTRACT_{chain.upper()}"
        )
    expected_atoms = compute_amount_atoms(amount, spec.decimals)
    if expected_atoms <= 0:
        raise InvoiceError("invoice amount must be positive")

    ttl = ttl_seconds or settings.invoice_ttl_seconds

    with write_transaction(session):
        lease = _allocate_lease(session, settings, chain)
        lease.state = AddressState.ASSIGNED.value

        invoice = Invoice(
            bot_id=bot_id,
            user_id=user_id,
            chain=chain,
            network=settings.network,
            asset=spec.asset,
            expected_atoms=expected_atoms,
            address=lease.address,
            derivation_index=lease.derivation_index,
            status=InvoiceStatus.PENDING.value,
            expires_at=utcnow() + timedelta(seconds=ttl),
            reference=reference,
            metadata_json=json.dumps(metadata, default=str) if metadata else None,
        )
        session.add(invoice)
        session.flush()
        lease.invoice_id = invoice.id
        _audit(
            session,
            action="invoice.created",
            invoice_id=invoice.id,
            detail={
                "chain": chain,
                "network": settings.network,
                "expected_atoms": expected_atoms,
                "address": lease.address,
                "bot_id": bot_id,
            },
        )
    return invoice


def to_view(session: Session, invoice: Invoice) -> InvoiceView:
    # Resolved from the invoice's own network, not current settings: flipping
    # PAYMENTS_NETWORK must not re-point a live invoice at a test token.
    spec = spec_for(invoice.chain, invoice.network)
    return InvoiceView(
        id=invoice.id,
        status=invoice.status,
        chain=invoice.chain,
        network=invoice.network,
        asset=invoice.asset,
        address=invoice.address,
        expected_atoms=invoice.expected_atoms,
        received_atoms=invoice.received_atoms,
        expected_human=format_amount(invoice.expected_atoms, spec.decimals),
        received_human=format_amount(invoice.received_atoms, spec.decimals),
        expires_at=invoice.expires_at,
        is_open=invoice.is_open,
        amount_uri=payment_uri(spec, invoice.address),
    )


def payment_uri(spec: ChainSpec, address: str) -> str:
    """Best-effort wallet deep link. Falls back to the bare address.

    Takes the spec rather than a chain name: the contract address embedded here
    is what the payer's wallet will send, so it must be the contract of the
    network the invoice was created on.
    """
    if spec.kind == "tron":
        return f"tron:{address}?token={spec.contract}"
    return f"ethereum:{address}@1?address={address}&token={spec.contract}"


def get_invoice(session: Session, invoice_id: str) -> Invoice | None:
    return session.get(Invoice, invoice_id)


def expire_due_invoices(session: Session, settings: Settings) -> int:
    """Move stale open invoices to ``expired``. Returns the count moved.

    A payment that lands after expiry is never silently accepted: the invoice
    goes to ``expired_paid`` and waits for a human. Auto-crediting a late
    payment is how "I paid but got nothing" turns into a support fight.
    """
    now = utcnow()
    moved = 0
    with write_transaction(session):
        rows = session.execute(
            select(Invoice).where(
                Invoice.status.in_(
                    [InvoiceStatus.PENDING.value, InvoiceStatus.PARTIAL.value]
                ),
                Invoice.expires_at < now,
            )
        ).scalars()
        for invoice in rows:
            grace_end = invoice.expires_at + timedelta(seconds=settings.grace_seconds)
            if invoice.received_atoms > 0 or now < grace_end:
                continue
            invoice.status = InvoiceStatus.EXPIRED.value
            _release_lease(session, invoice)
            _audit(session, action="invoice.expired", invoice_id=invoice.id)
            moved += 1
    return moved


def _release_lease(session: Session, invoice: Invoice) -> None:
    # Match on the binding, not on the address string. The lease stores the
    # checksummed EVM address while normalise_address() lower-cases it, so an
    # address comparison never matched on EVM — every expired or cancelled EVM
    # invoice leaked its address as ASSIGNED forever.
    lease = session.execute(
        select(AddressLease).where(
            AddressLease.network == invoice.network,
            AddressLease.invoice_id == invoice.id,
        )
    ).scalar_one_or_none()
    if lease is None:
        return
    if lease.state == AddressState.ASSIGNED.value:
        lease.state = AddressState.FREE.value
        lease.invoice_id = None


def cancel_invoice(session: Session, invoice_id: str, *, actor: str = "bot") -> bool:
    with write_transaction(session):
        invoice = session.get(Invoice, invoice_id)
        if invoice is None or not invoice.is_open:
            return False
        invoice.status = InvoiceStatus.CANCELLED.value
        _release_lease(session, invoice)
        _audit(session, action="invoice.cancelled", invoice_id=invoice_id, actor=actor)
    return True


def list_open_invoices(
    session: Session, chain: str | None = None, *, network: str | None = None
) -> list[Invoice]:
    stmt = select(Invoice).where(
        Invoice.status.in_([InvoiceStatus.PENDING.value, InvoiceStatus.PARTIAL.value])
    )
    if chain:
        stmt = stmt.where(Invoice.chain == chain)
    if network:
        stmt = stmt.where(Invoice.network == network)
    return list(session.execute(stmt).scalars())


__all__ = [
    "InvoiceError",
    "InvoiceView",
    "cancel_invoice",
    "create_invoice",
    "expire_due_invoices",
    "get_invoice",
    "list_open_invoices",
    "payment_uri",
    "seed_pool",
    "to_view",
]
