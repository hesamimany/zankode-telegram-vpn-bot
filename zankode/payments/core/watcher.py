"""The watcher: the only component that reads chain state.

Runs as a standalone process. Polls open invoices, feeds observed transfers to
the ledger, promotes confirmations, and rolls back reorgs. It never signs
anything and never sees a private key.

Failure policy: an RPC error on one chain is logged and the loop continues to
the next chain. A chain that is down must not stop the others, and must never
be interpreted as "no payments arrived".
"""

from __future__ import annotations

import logging
import signal
import time
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .chains import ChainAdapter, ChainError, build_adapter
from .config import Settings
from .db import make_engine, make_session_factory, write_transaction
from .derivation import normalise_address
from .invoices import expire_due_invoices, list_open_invoices
from .ledger import apply_transfers, promote_confirmations, rollback_orphans
from .models import ChainCursor, Invoice, InvoiceStatus, utcnow

log = logging.getLogger(__name__)


class Watcher:
    def __init__(
        self,
        settings: Settings,
        *,
        adapters: dict[str, ChainAdapter] | None = None,
    ) -> None:
        self.settings = settings
        self.engine = make_engine(settings.db_url)
        self.sessions = make_session_factory(self.engine)
        self._adapters = adapters or {}
        self._stop = False

    # -- adapters ----------------------------------------------------------
    def adapter(self, chain_key: str) -> ChainAdapter:
        if chain_key not in self._adapters:
            self._adapters[chain_key] = build_adapter(chain_key, self.settings)
        return self._adapters[chain_key]

    # -- cursor ------------------------------------------------------------
    # Keyed by (network, chain): a mainnet cursor is meaningless as a testnet
    # cursor, and reusing it would scan from a block number the testnet head has
    # not reached (or skip the window entirely).
    def _key(self, chain: str) -> dict[str, str]:
        # Dict form, not a tuple: the composite primary key is (chain, network)
        # in declaration order, and a positional tuple silently misses.
        return {"chain": chain, "network": self.settings.network}

    def _read_cursor(self, session: Session, chain: str) -> int | None:
        row = session.get(ChainCursor, self._key(chain))
        return None if row is None else row.last_block

    def _write_cursor(self, session: Session, chain: str, block: int) -> None:
        row = session.get(ChainCursor, self._key(chain))
        if row is None:
            session.add(
                ChainCursor(network=self.settings.network, chain=chain, last_block=block)
            )
        elif block > row.last_block:
            row.last_block = block
            row.updated_at = utcnow()

    # -- one pass ----------------------------------------------------------
    def poll_chain(self, chain_key: str) -> dict[str, int]:
        """One polling pass for one chain. Returns counters for observability."""
        spec = self.settings.spec_for(chain_key)
        adapter = self.adapter(chain_key)
        counters = {"invoices": 0, "transfers": 0, "settled": 0}

        head = adapter.latest_block()

        with self.sessions() as session:
            # Scoped to this network: a testnet invoice must never be settled by
            # a mainnet scan, and vice versa.
            open_invoices = list_open_invoices(
                session, chain_key, network=self.settings.network
            )

            if not open_invoices:
                with write_transaction(session):
                    self._write_cursor(session, chain_key, head)
                return counters

            cursor = self._read_cursor(session, chain_key)
            if cursor is None:
                # First run with open invoices: look back one confirmation
                # window, no further. History before the invoice existed is
                # irrelevant and expensive to scan.
                from_block = max(0, head - spec.confirmations)
            else:
                # Re-scan the confirmation window each pass so pending events
                # advance and reorgs are visible.
                from_block = max(0, cursor - spec.confirmations)

            # Normalise per chain: EVM is case-insensitive, Tron base58 is
            # not. Lower-casing a Tron address produces a string that is not an
            # address at all, so the adapter would reject every invoice.
            by_address: dict[str, Invoice] = {}
            for invoice in open_invoices:
                by_address[normalise_address(chain_key, invoice.address)] = invoice

            transfers = adapter.fetch_transfers(list(by_address), from_block, head)
            counters["transfers"] = len(transfers)

            grouped: dict[str, list] = {}
            for transfer in transfers:
                invoice = by_address.get(normalise_address(chain_key, transfer.to_address))
                if invoice is None:
                    log.warning(
                        "%s: transfer to unknown address %s tx=%s",
                        chain_key,
                        transfer.to_address,
                        transfer.tx_id,
                    )
                    continue
                grouped.setdefault(invoice.id, []).append(transfer)

            for invoice in open_invoices:
                counters["invoices"] += 1
                batch = grouped.get(invoice.id, [])
                if batch:
                    result = apply_transfers(session, self.settings, invoice, batch)
                else:
                    result = promote_confirmations(session, self.settings, invoice, [])
                if result is not None and result.transitioned:
                    counters["settled"] += 1
                    log.info(
                        "%s: invoice %s %s -> %s",
                        chain_key,
                        invoice.id,
                        result.old_status,
                        result.new_status,
                    )

            with write_transaction(session):
                self._write_cursor(session, chain_key, head)

        return counters

    def check_reorgs(self, chain_key: str) -> int:
        """Re-verify recently settled invoices against canonical block hashes.

        Only chains that expose block hashes can be checked this way; Tron's
        finalized view is handled by its own confirmation window instead.
        """
        adapter = self.adapter(chain_key)
        if not getattr(adapter, "supports_reorg_check", False):
            return 0

        orphaned = 0
        with self.sessions() as session:
            settled = list(
                session.execute(
                    select(Invoice).where(
                        Invoice.network == self.settings.network,
                        Invoice.chain == chain_key,
                        Invoice.status.in_(
                            [InvoiceStatus.PAID.value, InvoiceStatus.OVERPAID.value]
                        ),
                        Invoice.settled_at > utcnow() - timedelta(hours=24),
                    )
                ).scalars()
            )

            for invoice in settled:
                blocks = sorted({e.block_number for e in invoice.events if e.block_hash})
                if not blocks:
                    continue
                hashes: dict[int, str] = {}
                for block in blocks:
                    try:
                        hashes[block] = adapter.block_hash(block)  # type: ignore[attr-defined]
                    except ChainError as exc:
                        log.warning("%s: reorg probe failed at %s: %s", chain_key, block, exc)
                if not hashes:
                    continue
                result = rollback_orphans(session, self.settings, invoice, hashes)
                if result is not None and result.transitioned:
                    orphaned += 1
                    log.warning(
                        "%s: invoice %s reorged %s -> %s",
                        chain_key,
                        invoice.id,
                        result.old_status,
                        result.new_status,
                    )
        return orphaned

    # -- loop --------------------------------------------------------------
    def run_forever(self, *, max_iterations: int | None = None) -> None:
        signal.signal(signal.SIGTERM, self._handle_stop)
        signal.signal(signal.SIGINT, self._handle_stop)
        chains = self.settings.enabled_chains()
        if not chains:
            raise ChainError("no chains enabled — set at least one xpub in the environment")
        missing = self.settings.missing_contracts()
        if missing:
            raise ChainError(
                "no token contract configured for "
                + ", ".join(f"{c} (set PAYMENTS_CONTRACT_{c.upper()})" for c in missing)
            )
        # Loud, every start: pointing a testnet build at mainnet endpoints is
        # the expensive direction of this mistake, and it is invisible in logs
        # that only ever say "bsc".
        log.info(
            "watcher starting: network=%s chains=%s interval=%ss",
            self.settings.network.upper(),
            chains,
            self.settings.poll_interval_seconds,
        )
        if self.settings.is_testnet():
            log.warning(
                "TESTNET MODE: tokens are worthless; contracts are the testnet "
                "registry, not mainnet USDT"
            )

        iteration = 0
        while not self._stop:
            iteration += 1
            for chain_key in chains:
                try:
                    counters = self.poll_chain(chain_key)
                    if counters["transfers"]:
                        log.info("%s: %s", chain_key, counters)
                except ChainError as exc:
                    log.error("%s: chain error, will retry: %s", chain_key, exc)
                except Exception:
                    log.exception("%s: unexpected watcher failure", chain_key)

            try:
                with self.sessions() as session:
                    expired = expire_due_invoices(session, self.settings)
                    if expired:
                        log.info("expired %d stale invoices", expired)
            except Exception:
                log.exception("expiry pass failed")

            if max_iterations is not None and iteration >= max_iterations:
                break
            self._sleep(self.settings.poll_interval_seconds)

    def _sleep(self, seconds: int) -> None:
        deadline = time.monotonic() + seconds
        while not self._stop and time.monotonic() < deadline:
            time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))

    def _handle_stop(self, signum: int, frame: object) -> None:
        log.info("watcher stopping on signal %s", signum)
        self._stop = True

    def close(self) -> None:
        for adapter in self._adapters.values():
            adapter.close()
        self.engine.dispose()


def main() -> None:
    from .config import get_settings

    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    watcher = Watcher(settings)
    try:
        watcher.run_forever()
    finally:
        watcher.close()


__all__ = ["Watcher", "main"]
