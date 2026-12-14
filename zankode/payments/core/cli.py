"""Operator CLI. Deliberately small and non-networked.

Every subcommand except ``watch`` and ``sweep`` is a local database operation,
so an operator never needs a web admin panel — which would be another
authentication surface in front of money.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys

from .config import MAINNET_CHAINS, get_settings, spec_for
from .db import init_schema, make_engine, make_session_factory
from .invoices import cancel_invoice, create_invoice, seed_pool, to_view
from .models import AuditLog, Invoice, PaymentEvent
from .money import format_amount
from .sweeper import run_sweep

# Both registries carry the same chain keys, so the CLI can offer every chain and
# let the configured network decide which contract and endpoint that means.
ALL_CHAINS = tuple(sorted(MAINNET_CHAINS))


def _session():
    settings = get_settings()
    engine = make_engine(settings.db_url)
    init_schema(engine)
    return settings, engine, make_session_factory(engine)


def cmd_init_db(_args: argparse.Namespace) -> int:
    settings, engine, _ = _session()
    init_schema(engine)
    print(f"schema ready at {settings.db_url}")
    engine.dispose()
    return 0


def cmd_seed_pool(args: argparse.Namespace) -> int:
    settings, engine, sessions = _session()
    with sessions() as session:
        from .db import write_transaction

        with write_transaction(session):
            created = seed_pool(
                session,
                settings,
                args.chain,
                start_index=args.start_index,
                count=args.count,
            )
        for address in created:
            print(address)
        print(f"created {len(created)} leases on {args.chain}")
    engine.dispose()
    return 0


def cmd_create_invoice(args: argparse.Namespace) -> int:
    settings, engine, sessions = _session()
    with sessions() as session:
        invoice = create_invoice(
            session,
            settings,
            bot_id=args.bot_id,
            user_id=args.user_id,
            chain=args.chain,
            amount=args.amount,
            reference=args.reference,
            ttl_seconds=args.ttl,
        )
        view = to_view(session, invoice)
        print(
            json.dumps(
                {
                    "id": view.id,
                    "status": view.status,
                    "chain": view.chain,
                    "network": view.network,
                    "address": view.address,
                    "amount": view.expected_human,
                    "asset": view.asset,
                    "expires_at": view.expires_at.isoformat(),
                    "uri": view.amount_uri,
                },
                indent=2,
            )
        )
    engine.dispose()
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    _settings, engine, sessions = _session()
    with sessions() as session:
        invoice = session.get(Invoice, args.invoice_id)
        if invoice is None:
            print(f"no such invoice: {args.invoice_id}", file=sys.stderr)
            engine.dispose()
            return 1
        decimals = spec_for(invoice.chain, invoice.network).decimals
        print(f"id          {invoice.id}")
        print(f"bot/user    {invoice.bot_id} / {invoice.user_id}")
        print(f"chain       {invoice.chain} on {invoice.network} ({invoice.asset})")
        print(f"status      {invoice.status}")
        print(f"address     {invoice.address}")
        print(
            f"expected    {format_amount(invoice.expected_atoms, decimals)}"
            f"  received {format_amount(invoice.received_atoms, decimals)}"
            f"  credited {format_amount(invoice.credited_atoms, decimals)}"
        )
        print(f"expires     {invoice.expires_at.isoformat()}")
        events = session.query(PaymentEvent).filter_by(invoice_id=invoice.id).all()
        if events:
            print("events:")
            for event in events:
                print(
                    f"  {event.state:<10} {format_amount(event.amount_atoms, decimals):>12}"
                    f"  {event.tx_id[:16]}…  conf={event.confirmations}"
                )
    engine.dispose()
    return 0


def cmd_cancel(args: argparse.Namespace) -> int:
    _settings, engine, sessions = _session()
    with sessions() as session:
        ok = cancel_invoice(session, args.invoice_id, actor="operator")
    engine.dispose()
    print("cancelled" if ok else "not cancellable")
    return 0 if ok else 1


def cmd_audit(args: argparse.Namespace) -> int:
    _settings, engine, sessions = _session()
    with sessions() as session:
        query = session.query(AuditLog).order_by(AuditLog.id.desc()).limit(args.limit)
        for row in query:
            print(
                f"{row.at.isoformat()}  {row.actor:<9} {row.action:<24}"
                f" {row.invoice_id or '-'}  {row.detail or ''}"
            )
    engine.dispose()
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    from .watcher import Watcher

    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    watcher = Watcher(settings)
    try:
        watcher.run_forever(max_iterations=args.iterations)
    finally:
        watcher.close()
    return 0


def cmd_doctor(_args: argparse.Namespace) -> int:
    """Preflight: prove the configured network profile can actually settle.

    Checks the things that fail silently in production — an endpoint that is
    reachable but refuses eth_getLogs, a chain id belonging to another network, a
    token whose decimals disagree with the registry (12 orders of magnitude), and
    a chain enabled with no token contract at all.
    """
    from .chains import ChainError, build_adapter
    from .chains.evm import EvmAdapter

    settings = get_settings()
    problems: list[str] = []
    print(f"network   {settings.network.upper()}")
    print(f"db        {settings.db_url}")

    enabled = settings.enabled_chains()
    if not enabled:
        print("chains    none enabled — set at least one PAYMENTS_*_XPUB")
        return 1
    for chain_key in enabled:
        spec = settings.spec_for(chain_key)
        print(f"\n[{chain_key}] {spec.label}")
        print(f"  contract      {spec.contract or '<MISSING>'}")
        print(f"  decimals      {spec.decimals}  confirmations {spec.confirmations}")

        if not spec.has_contract:
            problems.append(
                f"{chain_key}: no token contract for {settings.network}; "
                f"set PAYMENTS_CONTRACT_{chain_key.upper()}"
            )
            continue

        try:
            adapter = build_adapter(chain_key, settings)
        except ChainError as exc:
            problems.append(str(exc))
            continue

        try:
            print(f"  endpoint      {adapter.rpc_url}")
            head = adapter.latest_block()
            print(f"  head          {head}")
            if head <= 0:
                problems.append(f"{chain_key}: endpoint reports no blocks")

            if isinstance(adapter, EvmAdapter):
                actual_id = adapter.chain_id()
                expected_id = spec.chain_id
                verdict = "OK" if actual_id == expected_id else "MISMATCH"
                print(f"  chain_id      {actual_id} (expected {expected_id}) {verdict}")
                if actual_id != expected_id:
                    problems.append(
                        f"{chain_key}: endpoint is chain {actual_id}, but "
                        f"{settings.network} expects {expected_id}"
                    )
                decimals = adapter.token_decimals()
                verdict = "OK" if decimals == spec.decimals else "MISMATCH"
                print(f"  token decimals {decimals} (expected {spec.decimals}) {verdict}")
                if decimals != spec.decimals:
                    problems.append(
                        f"{chain_key}: contract reports {decimals} decimals, registry "
                        f"says {spec.decimals} — every amount would be wrong"
                    )

            # One real watcher pass at the chain's own width. Tron needs a
            # base58 probe address, so use the token contract itself — a valid
            # address that always exists.
            probe = (
                spec.contract
                if spec.kind == "tron"
                else "0x000000000000000000000000000000000000dEaD"
            )
            rows = adapter.fetch_transfers([probe], head - spec.max_block_range, head)
            print(f"  getLogs       OK at width {spec.max_block_range} ({len(rows)} rows)")
        except ChainError as exc:
            problems.append(f"{chain_key}: {exc}")
        finally:
            adapter.close()

    print()
    if problems:
        print(f"{len(problems)} problem(s):")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print("all checks passed")
    return 0


def cmd_sweep(args: argparse.Namespace) -> int:
    settings = get_settings()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    results = run_sweep(
        settings,
        destination=args.destination,
        chain_keys=args.chain or None,
        dry_run=not args.execute,
    )
    print(json.dumps(results, indent=2, default=str))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="payments-core",
        description="Self-custodial crypto invoicing for Telegram bots",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-db", help="create tables")
    p.set_defaults(func=cmd_init_db)

    p = sub.add_parser("seed-pool", help="pre-derive / pre-activate addresses")
    p.add_argument("--chain", required=True, choices=ALL_CHAINS)
    p.add_argument("--start-index", type=int, default=0)
    p.add_argument("--count", type=int, default=10)
    p.set_defaults(func=cmd_seed_pool)

    p = sub.add_parser("create-invoice", help="create an invoice (testing/ops)")
    p.add_argument("--chain", required=True, choices=ALL_CHAINS)
    p.add_argument("--amount", required=True, help="human amount, e.g. 12.50")
    p.add_argument("--bot-id", default="cli")
    p.add_argument("--user-id", default="cli")
    p.add_argument("--reference")
    p.add_argument("--ttl", type=int)
    p.set_defaults(func=cmd_create_invoice)

    p = sub.add_parser("show", help="inspect an invoice and its events")
    p.add_argument("invoice_id")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("cancel", help="cancel an open invoice")
    p.add_argument("invoice_id")
    p.set_defaults(func=cmd_cancel)

    p = sub.add_parser("audit", help="tail the append-only audit log")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_audit)

    p = sub.add_parser("watch", help="run the chain watcher")
    p.add_argument("--iterations", type=int, help="stop after N passes (testing)")
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("doctor", help="preflight the configured network and endpoints")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("sweep", help="consolidate settled addresses")
    p.add_argument("--destination", required=True)
    p.add_argument("--chain", action="append", choices=ALL_CHAINS)
    p.add_argument(
        "--execute",
        action="store_true",
        help="actually sign and broadcast (default is a dry run)",
    )
    p.set_defaults(func=cmd_sweep)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
