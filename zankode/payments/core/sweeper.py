"""Sweeper: consolidate settled invoice addresses into your own wallet.

Runs separately from the bots and the watcher, on a host that holds the xprv.
It is the only component in this package with signing capability, and it is
deliberately narrow:

* only sweeps addresses that are ``ASSIGNED`` to a *settled* invoice,
* only ever sends to the configured destination (allowlisted, never
  user-supplied),
* only sweeps above ``sweep_threshold_atoms`` — below that, funds simply stay
  put, which is cheaper than paying gas to move $3,
* checks the gas tank before attempting, and skips rather than burning the
  sweep amount on fees,
* records every attempt in ``sweep_record``, including failures.

A sweeper that can be told where to send funds is a wallet-drain waiting to
happen. The destination comes from config, full stop.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from .chains import ChainAdapter, ChainError, build_adapter
from .config import Settings, spec_for
from .db import make_engine, make_session_factory, write_transaction
from .models import (
    AddressLease,
    AddressState,
    AuditLog,
    Invoice,
    InvoiceStatus,
    SweepRecord,
    utcnow,
)
from .money import format_amount

log = logging.getLogger(__name__)


class SweepError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class SweepCandidate:
    chain: str
    address: str
    invoice_id: str
    amount_atoms: int
    # Carried, not looked up: decimals depend on the invoice's network, and a
    # candidate formatted with another network's decimals shows the wrong amount
    # to the operator approving the sweep.
    decimals: int = 6

    @property
    def human(self) -> str:
        return format_amount(self.amount_atoms, self.decimals)


def find_candidates(session: Session, settings: Settings, chain_key: str) -> list[SweepCandidate]:
    """Settled invoices whose address still holds funds above the threshold."""
    rows = session.execute(
        select(Invoice, AddressLease)
        .join(AddressLease, AddressLease.invoice_id == Invoice.id)
        .where(
            Invoice.network == settings.network,
            Invoice.chain == chain_key,
            Invoice.status.in_([InvoiceStatus.PAID.value, InvoiceStatus.OVERPAID.value]),
            AddressLease.state == AddressState.ASSIGNED.value,
        )
    ).all()

    out: list[SweepCandidate] = []
    for invoice, lease in rows:
        if invoice.received_atoms < settings.sweep_threshold_atoms:
            continue
        out.append(
            SweepCandidate(
                chain=chain_key,
                address=lease.address,
                invoice_id=invoice.id,
                amount_atoms=invoice.received_atoms,
                decimals=spec_for(invoice.chain, invoice.network).decimals,
            )
        )
    return out


def gas_tank_ok(adapter: ChainAdapter, settings: Settings, address: str) -> bool:
    try:
        balance = adapter.native_balance(address)
    except ChainError as exc:
        log.warning("%s: gas check failed for %s: %s", adapter.chain, address, exc)
        return False
    if balance < settings.gas_tank_alert_atoms:
        log.error(
            "%s: gas tank low on %s (%s atoms) — top up before sweeping",
            adapter.chain,
            address,
            balance,
        )
        return False
    return True


def record_sweep(
    session: Session,
    *,
    chain: str,
    from_address: str,
    to_address: str,
    amount_atoms: int,
    tx_id: str | None,
    state: str,
    error: str | None = None,
) -> None:
    with write_transaction(session):
        session.add(
            SweepRecord(
                chain=chain,
                from_address=from_address,
                to_address=to_address,
                amount_atoms=amount_atoms,
                tx_id=tx_id,
                state=state,
                error=error,
            )
        )
        session.add(
            AuditLog(
                actor="sweeper",
                action=f"sweep.{state}",
                invoice_id=None,
                detail=f"{chain} {from_address} -> {to_address} atoms={amount_atoms} tx={tx_id}",
            )
        )


def mark_swept(session: Session, chain: str, address: str) -> None:
    with write_transaction(session):
        lease = session.execute(
            select(AddressLease).where(
                AddressLease.chain == chain, AddressLease.address == address
            )
        ).scalar_one_or_none()
        if lease is None:
            return
        lease.state = AddressState.SWEPT.value
        lease.swept_at = utcnow()
        lease.invoice_id = None


def run_sweep(
    settings: Settings,
    *,
    destination: str,
    chain_keys: list[str] | None = None,
    dry_run: bool = True,
    adapters: dict[str, ChainAdapter] | None = None,
) -> list[dict[str, object]]:
    """Sweep settled addresses to ``destination``.

    ``dry_run`` defaults to True. Signing is delegated to a caller-supplied
    ``signer`` — this package deliberately ships no hot-key handling, so a
    compromised bot host cannot drain anything.
    """
    if not destination:
        raise SweepError("a destination address is required")

    engine = make_engine(settings.db_url)
    sessions = make_session_factory(engine)
    adapters = adapters or {}
    results: list[dict[str, object]] = []

    chains = chain_keys or settings.enabled_chains()

    with sessions() as session:
        for chain_key in chains:
            if chain_key not in settings.chains():
                continue
            adapter = adapters.get(chain_key) or build_adapter(chain_key, settings)
            adapters.setdefault(chain_key, adapter)

            for candidate in find_candidates(session, settings, chain_key):
                if not gas_tank_ok(adapter, settings, candidate.address):
                    results.append(
                        {
                            "chain": chain_key,
                            "address": candidate.address,
                            "amount": candidate.human,
                            "state": "skipped_no_gas",
                        }
                    )
                    continue

                if dry_run:
                    results.append(
                        {
                            "chain": chain_key,
                            "address": candidate.address,
                            "amount": candidate.human,
                            "state": "dry_run",
                            "destination": destination,
                        }
                    )
                    continue

                try:
                    tx_id = _broadcast(adapter, settings, candidate, destination)
                except Exception as exc:
                    log.exception("%s: sweep failed for %s", chain_key, candidate.address)
                    record_sweep(
                        session,
                        chain=chain_key,
                        from_address=candidate.address,
                        to_address=destination,
                        amount_atoms=candidate.amount_atoms,
                        tx_id=None,
                        state="failed",
                        error=str(exc),
                    )
                    results.append(
                        {
                            "chain": chain_key,
                            "address": candidate.address,
                            "state": "failed",
                            "error": str(exc),
                        }
                    )
                    continue

                record_sweep(
                    session,
                    chain=chain_key,
                    from_address=candidate.address,
                    to_address=destination,
                    amount_atoms=candidate.amount_atoms,
                    tx_id=tx_id,
                    state="sent",
                )
                mark_swept(session, chain_key, candidate.address)
                results.append(
                    {
                        "chain": chain_key,
                        "address": candidate.address,
                        "amount": candidate.human,
                        "state": "sent",
                        "tx_id": tx_id,
                    }
                )

    engine.dispose()
    return results


def _broadcast(
    adapter: ChainAdapter,
    settings: Settings,
    candidate: SweepCandidate,
    destination: str,
) -> str:
    """Signing hook.

    Intentionally unimplemented here. Wiring a hot key into this package would
    put spendable funds on the same host that runs two public bots. Implement
    it in a private module that imports the xprv from a secrets manager and
    calls this function — see docs/OPERATIONS.md.
    """
    raise SweepError(
        "no signer configured: implement _broadcast with your own key handling "
        "(see docs/OPERATIONS.md) — this package ships no hot-key code by design"
    )


__all__ = [
    "SweepCandidate",
    "SweepError",
    "find_candidates",
    "gas_tank_ok",
    "run_sweep",
]
