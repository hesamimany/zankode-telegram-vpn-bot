"""Schema.

Design invariants worth stating once:

* ``payment_event`` carries ``UNIQUE (chain, tx_id, log_index)``. Crediting is
  idempotent because the database refuses the second row — not because the
  watcher remembers what it has seen. Restart, replay, or a second watcher
  replica all converge on the same ledger.
* ``address_lease`` is allocated under a row lock, so two invoices can never
  share an address. A shared address makes payment attribution a guess.
* ``audit_log`` is append-only. Nothing in this package updates or deletes it.
* No private keys, seeds, or xprvs are ever stored in this schema.
* ``network`` is on every money-bearing row. The same chain name exists on
  mainnet and testnet with a *different* token contract, so a row that does not
  record its network resolves to the wrong asset as soon as configuration
  changes. It also scopes ``chain_cursor``: a mainnet cursor (block 139M) is
  meaningless as a testnet cursor, and reusing it silently skips the window.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .db import AtomAmount, UtcDateTime


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class InvoiceStatus(StrEnum):
    PENDING = "pending"          # awaiting payment
    PARTIAL = "partial"          # some atoms received, below tolerance
    PAID = "paid"                # settled within tolerance, credited once
    OVERPAID = "overpaid"        # settled, payer sent materially more
    EXPIRED = "expired"          # TTL passed with nothing received
    EXPIRED_PAID = "expired_paid"  # paid after expiry — manual review
    CANCELLED = "cancelled"      # cancelled before payment
    REFUNDED = "refunded"        # manually refunded


class EventState(StrEnum):
    DETECTED = "detected"        # seen, below confirmation threshold
    CONFIRMED = "confirmed"      # at/above threshold, credited
    ORPHANED = "orphaned"        # reorged out; credit reversed


class AddressState(StrEnum):
    FREE = "free"                # in the Tron pool, available
    ASSIGNED = "assigned"        # bound to an invoice
    SWEPT = "swept"              # funds moved out, reusable
    RETIRED = "retired"          # never reuse (compromised / manual)


class Invoice(Base):
    __tablename__ = "invoice"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    bot_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    chain: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    network: Mapped[str] = mapped_column(
        String(16), nullable=False, default="mainnet", server_default="mainnet", index=True
    )
    asset: Mapped[str] = mapped_column(String(16), nullable=False, default="USDT")

    expected_atoms: Mapped[int] = mapped_column(AtomAmount, nullable=False)
    received_atoms: Mapped[int] = mapped_column(AtomAmount, nullable=False, default=0)
    credited_atoms: Mapped[int] = mapped_column(AtomAmount, nullable=False, default=0)

    address: Mapped[str] = mapped_column(String(64), nullable=False)
    derivation_index: Mapped[int] = mapped_column(Integer, nullable=False)

    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default=InvoiceStatus.PENDING.value, index=True
    )
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    settled_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    credited_at: Mapped[datetime | None] = mapped_column(UtcDateTime)

    # Free-form per-bot payload: order id, product, plan, etc.
    reference: Mapped[str | None] = mapped_column(String(128))
    metadata_json: Mapped[str | None] = mapped_column(Text)

    events: Mapped[list[PaymentEvent]] = relationship(back_populates="invoice")

    __table_args__ = (
        Index("ix_invoice_status_expiry", "status", "expires_at"),
        Index("ix_invoice_chain_address", "network", "chain", "address"),
    )

    @property
    def is_terminal(self) -> bool:
        return self.status in {
            InvoiceStatus.PAID.value,
            InvoiceStatus.OVERPAID.value,
            InvoiceStatus.EXPIRED.value,
            InvoiceStatus.EXPIRED_PAID.value,
            InvoiceStatus.CANCELLED.value,
            InvoiceStatus.REFUNDED.value,
        }

    @property
    def is_open(self) -> bool:
        return self.status in {
            InvoiceStatus.PENDING.value,
            InvoiceStatus.PARTIAL.value,
        }


class PaymentEvent(Base):
    """One on-chain token transfer. Insert-once by construction."""

    __tablename__ = "payment_event"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    invoice_id: Mapped[str] = mapped_column(
        ForeignKey("invoice.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chain: Mapped[str] = mapped_column(String(16), nullable=False)
    network: Mapped[str] = mapped_column(
        String(16), nullable=False, default="mainnet", server_default="mainnet"
    )
    tx_id: Mapped[str] = mapped_column(String(128), nullable=False)
    log_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    from_address: Mapped[str] = mapped_column(String(64), nullable=False)
    to_address: Mapped[str] = mapped_column(String(64), nullable=False)
    amount_atoms: Mapped[int] = mapped_column(AtomAmount, nullable=False)

    block_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    block_hash: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    confirmations: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default=EventState.DETECTED.value, index=True
    )
    seen_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    confirmed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)

    invoice: Mapped[Invoice] = relationship(back_populates="events")

    __table_args__ = (
        # The idempotency guarantee. A replayed or double-submitted transfer
        # cannot produce a second credit, on any dialect.
        # Widened by network, never narrowed: the same transaction hash on
        # mainnet and testnet is genuinely two different payments.
        UniqueConstraint(
            "network", "chain", "tx_id", "log_index", name="uq_payment_event_chain_tx"
        ),
        Index("ix_payment_event_state_block", "state", "block_number"),
    )


class AddressLease(Base):
    """Address allocation. Row-locked on assignment, so no two invoices share."""

    __tablename__ = "address_lease"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chain: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    network: Mapped[str] = mapped_column(
        String(16), nullable=False, default="mainnet", server_default="mainnet", index=True
    )
    address: Mapped[str] = mapped_column(String(64), nullable=False)
    derivation_index: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default=AddressState.FREE.value, index=True
    )
    invoice_id: Mapped[str | None] = mapped_column(String(36), index=True)
    activated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    swept_at: Mapped[datetime | None] = mapped_column(UtcDateTime)

    __table_args__ = (
        UniqueConstraint("network", "chain", "derivation_index", name="uq_lease_chain_index"),
        # Scoped per chain, not globally: every EVM chain shares one address
        # space, so index 0 of a shared xpub is the *same* address on BSC and
        # Polygon. A global unique constraint made enabling two EVM chains on
        # one xpub fail on the second chain's first lease.
        UniqueConstraint("network", "chain", "address", name="uq_lease_chain_address"),
    )


class ChainCursor(Base):
    """Last block scanned per chain, so a restart resumes instead of rescanning."""

    __tablename__ = "chain_cursor"

    chain: Mapped[str] = mapped_column(String(16), primary_key=True)
    network: Mapped[str] = mapped_column(
        String(16), primary_key=True, default="mainnet", server_default="mainnet"
    )
    last_block: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        UtcDateTime, default=utcnow, onupdate=utcnow
    )


class SweepRecord(Base):
    """One consolidation transfer out of an invoice address."""

    __tablename__ = "sweep_record"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    chain: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    network: Mapped[str] = mapped_column(
        String(16), nullable=False, default="mainnet", server_default="mainnet"
    )
    from_address: Mapped[str] = mapped_column(String(64), nullable=False)
    to_address: Mapped[str] = mapped_column(String(64), nullable=False)
    amount_atoms: Mapped[int] = mapped_column(AtomAmount, nullable=False)
    tx_id: Mapped[str | None] = mapped_column(String(128))
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class AuditLog(Base):
    """Append-only. Never updated, never deleted."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    invoice_id: Mapped[str | None] = mapped_column(String(36), index=True)
    detail: Mapped[str | None] = mapped_column(Text)


__all__ = [
    "AddressLease",
    "AddressState",
    "AuditLog",
    "Base",
    "ChainCursor",
    "EventState",
    "Invoice",
    "InvoiceStatus",
    "PaymentEvent",
    "SweepRecord",
    "utcnow",
]
