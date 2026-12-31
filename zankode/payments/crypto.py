# -*- coding: utf-8 -*-
"""Crypto payments (USDT) for the bot, on top of the ``payments-core`` package.

Division of labour, and why it is split this way:

* ``payments_core`` (installed from PyPI) derives addresses from an **xpub**,
  creates invoices, reads the chain and credits a payment exactly once. It owns
  its own SQLAlchemy database (``payments.db``) and never sees a private key.
* This module is the only glue: it maps the shop's admin settings onto the
  package's ``Settings``, converts a Toman order total into a USDT amount, binds
  an invoice to an order row, and turns a settled invoice into a paid order.

The bot never trusts a user for payment proof. Only the watcher's own chain read
settles an order — no txid, screenshot or "the exchange says it went through".

Two settings are load-bearing and admin-owned:

``crypto_usdt_toman``  Toman per USDT. 0 means "not priced", which disables the
                       flow instead of guessing a rate and mispricing an order.
``crypto_chains``      Which chains are offered. A chain additionally needs its
                       xpub in the environment; without one the core cannot
                       derive an address and the chain is not offered.
"""

from __future__ import annotations

import os
import re
import threading
import time
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit, urlunsplit

from ..config import DB_PATH, log, premium_html
from ..db import dsn as bot_db_dsn
from ..db import is_postgres
from ..notify import notify_admins
from ..roles import CAP_PAYMENTS
from ..storage import (
    approve_crypto_order,
    audit,
    crypto_open_orders,
    get_order,
    set_crypto_status,
    set_order_crypto_invoice,
    setting,
    set_setting,
)
from ..utils import db_dt, esc, money
# payments-core is installed from PyPI, not vendored: address derivation,
# confirmation counting and exactly-once crediting are the code that loses money
# when it drifts, so there must be one published copy and no local fork of it.
from payments_core.chains import ChainError
from payments_core.config import CHAINS, Settings
from payments_core.db import init_schema, make_engine, make_session_factory
from payments_core.invoices import (
    InvoiceError,
    cancel_invoice,
    create_invoice,
    expire_due_invoices,
    get_invoice,
    seed_pool,
    to_view,
)
from payments_core.watcher import Watcher

BOT_ID = "zankode"

DEFAULT_TTL_MINUTES = 30
MIN_TTL_MINUTES = 5
MAX_TTL_MINUTES = 240

DEFAULT_CHAINS = "tron"

# TronGrid is read one address at a time for balances. Spacing matters more than
# retries: at 0.35s the same key returned HTTP 429 on the third request, at 1.2s
# all of them succeed. Measured, not guessed — and a 429 misread as "0" would
# hide money during a withdrawal.
TRON_READ_INTERVAL = 1.0

# Public USDT/Toman feeds tried in order by the "refresh rate" button. Neither is
# authoritative; the admin value is what invoices use, and a failed refresh
# leaves it untouched rather than zeroing a live shop.
RATE_SOURCES: tuple[tuple[str, str], ...] = (
    ("https://api.wallex.ir/v1/markets", "wallex"),
    ("https://api.nobitex.ir/v2/orderbook/USDTIRT", "nobitex"),
)

_STATUS_LABELS = {
    "pending": "در انتظار پرداخت",
    "partial": "پرداخت ناقص",
    "paid": "پرداخت شد ✅",
    "overpaid": "بیش از مبلغ پرداخت شد ✅",
    "expired": "منقضی شد ⛔",
    "expired_paid": "پرداخت بعد از انقضا ⚠️",
    "cancelled": "لغو شد",
    "refunded": "بازگشت داده شد",
}

TERMINAL_PAID = ("paid", "overpaid")
TERMINAL_DEAD = ("expired", "expired_paid", "cancelled", "refunded")


class CryptoError(RuntimeError):
    """A refusal with a user-facing message (missing rate, disabled chain...)."""


# ======================== Settings ========================

def _int_setting(key: str, default: int) -> int:
    try:
        return int(str(setting(key, str(default))).strip() or default)
    except (TypeError, ValueError):
        return default


def enabled_flag() -> bool:
    return str(setting("crypto_enabled", "0")).strip() == "1"


def ttl_minutes() -> int:
    value = _int_setting("crypto_invoice_ttl_minutes", DEFAULT_TTL_MINUTES)
    return max(MIN_TTL_MINUTES, min(MAX_TTL_MINUTES, value))


def rate_toman() -> int:
    """Toman per USDT as set by an admin. 0 = not priced yet."""
    return max(0, _int_setting("crypto_usdt_toman", 0))


def rate_updated_at() -> str:
    return str(setting("crypto_rate_updated_at", "") or "")


DEFAULT_RATE_MAX_AGE_HOURS = 24


def rate_max_age_hours() -> int:
    """Hours after which the stored Toman rate counts as stale (0 = no guard)."""
    return max(0, min(8760, _int_setting("crypto_rate_max_age_hours", DEFAULT_RATE_MAX_AGE_HOURS)))


def rate_age_hours(now_dt=None) -> Optional[float]:
    """Age of the stored rate in hours, or ``None`` when no timestamp exists."""
    raw = rate_updated_at().strip()
    if not raw:
        return None
    try:
        from ..utils import iran_now, parse_db_dt

        then = parse_db_dt(raw)
        if then is None:
            return None
        return ((now_dt or iran_now()) - then).total_seconds() / 3600.0
    except Exception:
        return None


def rate_is_stale(now_dt=None) -> bool:
    """True when a priced rate is older than the configured window.

    An unpriced rate (0) is not "stale" — it is simply not configured, and the
    existing "rate not set" message already covers it. A priced rate with no
    recorded timestamp has unknown age and is left alone as well: blocking
    payments on data we never stored would break shops whose rate predates
    ``crypto_rate_updated_at``.
    """
    window = rate_max_age_hours()
    if window <= 0 or rate_toman() <= 0:
        return False
    age = rate_age_hours(now_dt)
    return age is not None and age > window


def selected_chains() -> list[str]:
    raw = str(setting("crypto_chains", DEFAULT_CHAINS) or "")
    known = set(chain_keys())          # network-aware, not the mainnet alias
    out: list[str] = []
    for part in raw.replace(";", ",").split(","):
        key = part.strip().lower()
        if key in known and key not in out:
            out.append(key)
    return out


def toggle_chain(key: str) -> bool:
    """Flip a chain in ``crypto_chains``. Returns the new state."""
    key = str(key or "").strip().lower()
    if key not in set(chain_keys()):
        return False
    current = selected_chains()
    if key in current:
        current.remove(key)
        state = False
    else:
        current.append(key)
        state = True
    set_setting("crypto_chains", ",".join(current))
    return state


PAYMENTS_DB_NAME = "payments"


def _ledger_url_from_bot_db() -> str:
    """Point the ledger at the bot's own Postgres, on its own database.

    The bot already runs on Postgres in production, so the ledger belongs on the
    same server instead of a second SQLite file: one store to back up, one place
    where an operator looks. Only the database name differs, which means the
    credentials are not duplicated into a second env var that can drift.

    The driver is spelled out (``postgresql+psycopg``) because SQLAlchemy would
    otherwise resolve a bare ``postgresql://`` to psycopg2, which is not
    installed — the project ships psycopg 3.
    """
    if not is_postgres():
        return ""
    raw = bot_db_dsn()
    if not raw:
        return ""
    parts = urlsplit(raw)
    if not parts.netloc:
        return ""
    return urlunsplit(("postgresql+psycopg", parts.netloc, f"/{PAYMENTS_DB_NAME}", parts.query, ""))


def crypto_db_url() -> str:
    """The invoice ledger's DSN.

    Order of precedence: ``PAYMENTS_DB_URL`` (explicit override) -> the bot's own
    Postgres, database ``payments`` -> a SQLite file beside the bot database for
    local runs and tests, which have no server to talk to.
    """
    explicit = os.getenv("PAYMENTS_DB_URL", "").strip()
    if explicit:
        return explicit
    derived = _ledger_url_from_bot_db()
    if derived:
        return derived
    return f"sqlite:///{Path(DB_PATH).parent / 'payments.db'}"


# The container mounts its persistent volume at /data. If the invoice database
# ends up outside it, every redeploy silently deletes the invoices while orders
# still reference them: settlement stops (the invoice row is gone) and a new
# invoice can re-lease an address that already holds money. Cheap to detect,
# catastrophic to miss — so it is checked at startup, not assumed.
DATA_VOLUME = Path("/data")


def ensure_ledger_database() -> str:
    """Create the ledger database when the server does not have it yet.

    ``payments_core.init_schema`` creates the ledger's *tables* inside an
    existing database; nothing ever created the database itself, so a clean
    deploy logged ``database "payments" does not exist`` and crypto stayed off.
    Creating it here — same server, same credentials as the bot's own database —
    makes a fresh deployment self-healing.

    Returns ``""`` on success, or the reason it could not be done (already logged)
    so a caller can surface it instead of dying later with an opaque traceback.
    """
    url = crypto_db_url()
    if not url.startswith("postgresql"):
        return ""                        # a SQLite ledger is a file: nothing to create
    try:
        import psycopg                   # the driver the ledger already requires
    except ImportError:                  # pragma: no cover - postgres without psycopg
        return "psycopg is not installed"

    parts = urlsplit(url.replace("postgresql+psycopg://", "postgresql://", 1))
    dbname = parts.path.lstrip("/")
    if not dbname:
        return "the ledger DSN has no database name"
    if not re.fullmatch(r"[A-Za-z0-9_]{1,60}", dbname):
        return f"refusing to create an unexpectedly named database: {dbname!r}"

    try:
        with psycopg.connect(url.replace("postgresql+psycopg://", "postgresql://", 1),
                             connect_timeout=10):
            return ""                    # already reachable
    except psycopg.OperationalError as exc:
        if "does not exist" not in str(exc):
            return f"could not reach the ledger database: {exc}"

    maintenance = urlunsplit((parts.scheme, parts.netloc, "/postgres", parts.query, ""))
    maintenance = maintenance.replace("postgresql+psycopg://", "postgresql://", 1)
    try:
        with psycopg.connect(maintenance, connect_timeout=10, autocommit=True) as conn:
            role = conn.execute("SELECT current_user").fetchone()[0]
            conn.execute(f'CREATE DATABASE "{dbname}" OWNER "{role}"')
    except Exception as exc:
        message = (
            f'the crypto ledger database "{dbname}" is missing and could not be '
            f"created ({exc}). Create it once on that server: "
            f'CREATE DATABASE "{dbname}" OWNER <bot role>;'
        )
        log.error("%s", message)
        return message
    log.info("created the crypto ledger database %s", dbname)
    return ""


def persistence_warning() -> str:
    """Return a warning when the invoice DB is not on the persistent volume."""
    url = crypto_db_url()
    if not url.startswith("sqlite"):
        return ""                       # a server-backed DB is persistent elsewhere
    raw = url.split("sqlite:///", 1)[-1].lstrip("/")
    path = Path("/" + raw) if url.startswith("sqlite:////") else Path(raw).resolve()
    if not DATA_VOLUME.is_dir():
        return ""                       # not the container layout (dev, tests)
    try:
        path.relative_to(DATA_VOLUME)
    except ValueError:
        return (
            f"crypto invoice DB {path} is outside the persistent volume "
            f"{DATA_VOLUME}; invoices (and the address pool) are lost on "
            "redeploy. Leave PAYMENTS_DB_URL unset to use the bot's own Postgres "
            "(database \"payments\"), or point it inside the volume"
        )
    return ""


def network() -> str:
    """``mainnet`` or ``testnet``, from ``PAYMENTS_NETWORK``.

    The core keeps two full chain registries (different token contracts, different
    endpoints) and stamps every invoice with the network it was created on, so a
    testnet build can never silently credit a mainnet invoice or the reverse.
    """
    value = os.getenv("PAYMENTS_NETWORK", "").strip().lower()
    return value if value in {"mainnet", "testnet"} else "mainnet"


def is_testnet() -> bool:
    return network() == "testnet"


def _env_overrides() -> dict[str, Any]:
    """Map ``PAYMENTS_*`` environment variables onto core ``Settings`` fields.

    Explicit kwargs instead of letting pydantic-settings discover the file: the
    bot's ``.env`` lives next to ``config.py``, not in the process cwd.
    """
    text_fields = (
        "evm_xpub_bsc", "evm_xpub_polygon", "evm_xpub_ethereum", "tron_xpub",
        "rpc_bsc", "rpc_polygon", "rpc_ethereum", "trongrid", "trongrid_api_key",
        "tronscan", "tronscan_api_key",
        # Testnets without a canonical USDT need the contract supplied.
        "contract_tron", "contract_bsc", "contract_polygon", "contract_ethereum",
    )
    int_fields = (
        "evm_max_block_range",
        "underpay_tolerance_bps", "overpay_tolerance_bps",
    )
    # Thresholds are denominated in whole USDT, not atoms: one atom value means a
    # different amount on every chain (1e6 is 1 USDT at 6 decimals and 1e-12 at
    # 18), so payments-core rejects the old atom names outright.
    decimal_fields = ("min_credit_usdt", "sweep_threshold_usdt")
    kwargs: dict[str, Any] = {"db_url": crypto_db_url()}
    for field in text_fields:
        value = os.getenv(f"PAYMENTS_{field.upper()}", "").strip()
        if value:
            kwargs[field] = value
    for field in int_fields:
        raw = os.getenv(f"PAYMENTS_{field.upper()}", "").strip()
        if not raw:
            continue
        try:
            kwargs[field] = int(raw)
        except ValueError:
            log.warning("ignoring non-numeric PAYMENTS_%s=%r", field.upper(), raw)
    for field in decimal_fields:
        raw = os.getenv(f"PAYMENTS_{field.upper()}", "").strip()
        if not raw:
            continue
        try:
            kwargs[field] = Decimal(raw)
        except InvalidOperation:
            log.warning("ignoring non-numeric PAYMENTS_%s=%r", field.upper(), raw)
    return kwargs


def build_settings() -> Settings:
    # ``network`` is passed explicitly and sanitised: pydantic-settings would
    # otherwise read a raw PAYMENTS_NETWORK and raise on a typo, taking down
    # every payment screen instead of falling back to mainnet.
    return Settings(
        **_env_overrides(),
        network=network(),
        invoice_ttl_seconds=ttl_minutes() * 60,
    )


def chain_keys() -> list[str]:
    """Every chain the configured network knows about, in registry order."""
    try:
        return list(build_settings().chains())
    except Exception:                        # pragma: no cover - defensive
        return list(CHAINS)


# chain_label() runs on every rendered invoice; keyed by network so a testnet
# build and a mainnet build cannot serve each other's labels.
_label_cache: dict[tuple[str, str], str] = {}


def chain_label(key: str) -> str:
    ident = str(key or "")
    cache_key = (network(), ident)
    cached = _label_cache.get(cache_key)
    if cached:
        return cached
    try:
        label = build_settings().spec_for(ident).label
    except Exception:
        label = ident
    _label_cache[cache_key] = label
    return label


def chain_has_contract(key: str) -> bool:
    """False on a testnet chain with no canonical token and no configured contract.

    An empty contract matches no transfer: the watcher would scan forever and
    settle nothing, silently. Such a chain is never offered to a buyer.
    """
    try:
        return bool(build_settings().spec_for(str(key or "")).has_contract)
    except Exception:
        return False


def configured_chains() -> list[str]:
    """Chains whose xpub is present, i.e. that the core can actually derive for."""
    settings = build_settings()
    return [key for key in settings.chains() if settings.xpub_for(key)]


def missing_contracts() -> list[str]:
    """Enabled chains that still need a token contract (testnets without USDT)."""
    ready = set(configured_chains())
    return [key for key in selected_chains() if key in ready and not chain_has_contract(key)]


def enabled_chains() -> list[str]:
    """Selected by an admin, derivable, and with a token contract to watch.

    Anything else cannot work, so it is never offered to a buyer.
    """
    ready = set(configured_chains())
    return [
        key for key in selected_chains()
        if key in ready and chain_has_contract(key)
    ]


def chain_ready(key: str) -> bool:
    return str(key or "") in set(configured_chains())


def status_label(status: str) -> str:
    return _STATUS_LABELS.get(str(status or ""), str(status or ""))


# ======================== Core plumbing ========================

_lock = threading.RLock()
_engine = None
_sessions = None
_engine_url = ""
_watcher: Optional[Watcher] = None
_watcher_chains: tuple[str, ...] = ()


def _session_factory():
    """Session factory for the core database, (re)built when the URL changes.

    Tests point ``DB_PATH`` at a temporary directory; keying on the resolved URL
    keeps them from sharing an engine with a previous case.
    """
    global _engine, _sessions, _engine_url
    with _lock:
        url = crypto_db_url()
        if _sessions is None or _engine_url != url:
            if _engine is not None:
                try:
                    _engine.dispose()
                except Exception:            # pragma: no cover - best effort
                    pass
            _engine = make_engine(url)
            init_schema(_engine)
            _sessions = make_session_factory(_engine)
            _engine_url = url
            _close_watcher()
        return _sessions


def _close_watcher() -> None:
    global _watcher, _watcher_chains
    if _watcher is not None:
        try:
            _watcher.close()
        except Exception:                    # pragma: no cover - best effort
            pass
    _watcher = None
    _watcher_chains = ()


def reset_state() -> None:
    """Drop cached engine/watcher. Used by tests and after a settings change."""
    global _engine, _sessions, _engine_url
    with _lock:
        _close_watcher()
        _label_cache.clear()
        if _engine is not None:
            try:
                _engine.dispose()
            except Exception:                # pragma: no cover
                pass
        _engine = None
        _sessions = None
        _engine_url = ""


def _watcher_for(chains: list[str]) -> Optional[Watcher]:
    global _watcher, _watcher_chains
    wanted = tuple(chains)
    if not wanted:
        return None
    with _lock:
        if _watcher is None or _watcher_chains != wanted:
            _close_watcher()
            _watcher = Watcher(build_settings())
            _watcher_chains = wanted
        return _watcher


# ======================== Money ========================

def amount_for_order(toman: int) -> str:
    """USDT amount for a Toman total, rounded **up** to the cent.

    Rounding up means the shop never asks for less than the listed price; the
    core's underpay tolerance (50 bps) then absorbs exchange skimming without
    ever letting a materially short payment settle an invoice.
    """
    rate = rate_toman()
    if rate <= 0:
        raise CryptoError("نرخ تبدیل تتر تنظیم نشده است.")
    if rate_is_stale():
        raise CryptoError(
            "نرخ تبدیل تتر قدیمی است؛ تا مدیر آن را به‌روزرسانی کند پرداخت کریپتو "
            "فعال نیست. لطفاً کارت‌به‌کارت پرداخت کن."
        )
    try:
        value = (Decimal(int(toman)) / Decimal(rate)).quantize(
            Decimal("0.01"), rounding=ROUND_CEILING
        )
    except (InvalidOperation, ValueError) as exc:
        raise CryptoError("مبلغ سفارش قابل تبدیل به تتر نیست.") from exc
    if value <= 0:
        raise CryptoError("مبلغ سفارش برای پرداخت کریپتویی بسیار کم است.")
    return f"{value:f}"


# ======================== Invoices ========================

def create_invoice_for_order(order, chain_key: str) -> dict[str, Any]:
    """Create a chain invoice for an open order and bind it to the order row."""
    if not enabled_flag():
        raise CryptoError("پرداخت با ارز دیجیتال غیرفعال است.")
    key = str(chain_key or "").strip().lower()
    if key not in enabled_chains():
        raise CryptoError("این شبکه برای پرداخت فعال نیست.")

    oid = int(order["id"])
    amount = amount_for_order(int(order["final_amount"]))
    settings = build_settings()

    try:
        with _session_factory()() as session:
            invoice = create_invoice(
                session,
                settings,
                bot_id=BOT_ID,
                user_id=str(order["user_id"]),
                chain=key,
                amount=amount,
                reference=f"order:{oid}",
                metadata={"order_id": oid, "toman": int(order["final_amount"])},
                ttl_seconds=ttl_minutes() * 60,
            )
            view = to_view(session, invoice)
    except InvoiceError as exc:
        raise CryptoError(str(exc)) from exc

    bound = set_order_crypto_invoice(
        oid,
        invoice_id=view.id,
        chain=key,
        network=view.network,
        asset=view.asset,
        amount=view.expected_human,
        address=view.address,
        expected_atoms=view.expected_atoms,
        expires_at=db_dt(view.expires_at),
    )
    if not bound:
        # The order moved on (paid, cancelled) while the invoice was created.
        # Release the address immediately instead of leaving it leased.
        try:
            with _session_factory()() as session:
                cancel_invoice(session, view.id, actor="bot")
        except Exception:                    # pragma: no cover - best effort
            log.warning("could not cancel orphan crypto invoice %s", view.id)
        raise CryptoError("سفارش در وضعیت قابل پرداخت نیست.")

    log.info(
        "crypto invoice created order=%s chain=%s amount=%s %s",
        oid, key, view.expected_human, view.asset,
    )
    return {
        "invoice_id": view.id,
        "chain": key,
        "chain_label": chain_label(key),
        "asset": view.asset,
        "amount": view.expected_human,
        "address": view.address,
        "expires_at": db_dt(view.expires_at),
        "ttl_minutes": ttl_minutes(),
    }


def invoice_view(invoice_id: str) -> Optional[dict[str, Any]]:
    """Current chain-side status of an invoice, or ``None`` when unknown."""
    ident = str(invoice_id or "").strip()
    if not ident:
        return None
    try:
        with _session_factory()() as session:
            invoice = get_invoice(session, ident)
            if invoice is None:
                return None
            view = to_view(session, invoice)
    except Exception:                        # pragma: no cover - db failure
        log.exception("could not read crypto invoice %s", ident)
        return None
    return {
        "id": view.id,
        "status": view.status,
        "chain": view.chain,
        "network": view.network,
        "asset": view.asset,
        "address": view.address,
        "expected_human": view.expected_human,
        "received_human": view.received_human,
        "expires_at": db_dt(view.expires_at),
        "is_open": view.is_open,
        "amount_uri": view.amount_uri,
    }


def cancel_invoice_for_order(invoice_id: str) -> bool:
    ident = str(invoice_id or "").strip()
    if not ident:
        return False
    try:
        with _session_factory()() as session:
            return bool(cancel_invoice(session, ident, actor="bot"))
    except Exception:                        # pragma: no cover - db failure
        log.exception("could not cancel crypto invoice %s", ident)
        return False


# ======================== Watcher ========================

def run_pass() -> dict[str, int]:
    """One blocking watcher pass over every enabled chain.

    A failure on one chain is logged and the next chain still runs: an RPC
    outage must never be read as "no payments arrived".
    """
    chains = enabled_chains()
    totals = {"chains": len(chains), "transfers": 0, "settled": 0, "errors": 0}
    if not chains:
        return totals
    watcher = _watcher_for(chains)
    if watcher is None:                      # pragma: no cover - defensive
        return totals
    for key in chains:
        try:
            counters = watcher.poll_chain(key)
        except ChainError as exc:
            totals["errors"] += 1
            log.error("crypto: %s chain error, will retry: %s", key, exc)
            continue
        except Exception:
            totals["errors"] += 1
            log.exception("crypto: unexpected watcher failure on %s", key)
            continue
        totals["transfers"] += int(counters.get("transfers", 0))
        totals["settled"] += int(counters.get("settled", 0))
    try:
        with watcher.sessions() as session:
            expire_due_invoices(session, watcher.settings)
    except Exception:                        # pragma: no cover - db failure
        log.exception("crypto: expiry pass failed")
    return totals


async def settle_pending_orders(context) -> int:
    """Turn chain-settled invoices into paid orders and deliver them.

    Runs after every watcher pass. The invoice status is read from the core
    database, so this works whether the watcher ran in this process or on a
    separate host.
    """
    settled = 0
    for order in crypto_open_orders():
        oid = int(order["id"])
        view = invoice_view(order["crypto_invoice_id"])
        if view is None:
            continue
        status = str(view["status"])

        if status in TERMINAL_PAID:
            if approve_crypto_order(oid, chain=view["chain"], amount=view["received_human"]):
                settled += 1
                log.info(
                    "crypto settled order=%s chain=%s received=%s %s",
                    oid, view["chain"], view["received_human"], view["asset"],
                )
                await _deliver_and_notify(context, oid, view)
            elif set_crypto_status(oid, status):
                # Paid on chain, but the order is no longer open (cancelled or
                # already handled). Never auto-credit; a human decides.
                await notify_admins(
                    context,
                    CAP_PAYMENTS,
                    "⚠️ <b>پرداخت کریپتو روی سفارش بسته</b>\n\n"
                    f"🧾 سفارش: <code>#{oid}</code>\n"
                    f"🌐 شبکه: {esc(chain_label(view['chain']))}\n"
                    f"💰 دریافتی: <b>{esc(view['received_human'])} {esc(view['asset'])}</b>\n\n"
                    "سفارش در وضعیت باز نیست؛ پرداخت به‌صورت خودکار ثبت نشد و نیاز به بررسی دستی دارد.",
                )
            continue

        if status in TERMINAL_DEAD and set_crypto_status(oid, status):
            await _notify_expired(context, order, view)
    return settled


async def _deliver_and_notify(context, oid: int, view: dict[str, Any]) -> None:
    from ..services import fulfill_approved_order
    from ..ui import main_kb

    order = get_order(oid)
    delivered = False
    try:
        delivered = await fulfill_approved_order(context, oid, actor="crypto")
    except Exception:
        log.exception("crypto delivery failed order=%s", oid)

    if not order:
        return
    text = (
        "✅ <b>پرداخت کریپتویی تأیید شد</b>\n\n"
        f"🧾 سفارش: <code>#{oid}</code>\n"
        f"🌐 شبکه: {esc(chain_label(view['chain']))}\n"
        f"💰 دریافتی: <b>{esc(view['received_human'])} {esc(view['asset'])}</b>\n\n"
        + ("⚡ سرویس شما تحویل داده شد." if delivered else "📦 سفارش برای تحویل ثبت شد.")
    )
    try:
        await context.bot.send_message(
            int(order["user_id"]),
            premium_html(text),
            parse_mode="HTML",
            reply_markup=main_kb(int(order["user_id"])),
        )
    except Exception:
        log.warning("could not notify user %s about crypto settlement", order["user_id"])


async def _notify_expired(context, order, view: dict[str, Any]) -> None:
    from ..ui import main_kb

    oid = int(order["id"])
    text = (
        "⛔ <b>زمان پرداخت این فاکتور کریپتویی تمام شد</b>\n\n"
        f"🧾 سفارش: <code>#{oid}</code>\n"
        f"🌐 شبکه: {esc(chain_label(view['chain']))}\n\n"
        "اگر مبلغی واریز کرده‌اید، چند دقیقه صبر کنید یا با پشتیبانی تماس بگیرید. "
        "می‌توانید روش پرداخت دیگری انتخاب کنید."
    )
    try:
        await context.bot.send_message(
            int(order["user_id"]), premium_html(text), parse_mode="HTML",
            reply_markup=main_kb(int(order["user_id"])),
        )
    except Exception:
        log.warning("could not notify user %s about crypto expiry", order["user_id"])


# ======================== Withdrawal addresses ========================
# There is no automatic sweep and there will not be one: the package ships no
# signing code, so the bot could never broadcast a transfer anyway. Withdrawal is
# a manual operation — the operator sends gas to an address, then sends the USDT
# out from their own wallet. What the bot owes that workflow is the two facts it
# is uniquely able to know: *where* the funds should go, and *which* addresses
# hold them. Those are below.

WITHDRAW_PREFIX = "crypto_withdraw_"


def _withdraw_key(chain_key: str) -> str:
    """Setting key for a chain's destination, scoped to the active network.

    Without the network in the key, a destination set while testing on a testnet
    would keep being displayed after switching to mainnet — same address format,
    so the mistake is invisible until money goes to the wrong chain.
    """
    return f"{WITHDRAW_PREFIX}{network()}_{chain_key}"


def validate_address(chain_key: str, value: str) -> tuple[str, str]:
    """Return ``(normalised, "")`` or ``("", reason)``.

    Checksums are enforced, not decorative: a single mistyped character in a
    withdrawal destination sends the money to an address nobody controls, and it
    cannot be undone. Tron is base58check; EVM is EIP-55 when the caller supplied
    mixed case (all-lower / all-upper carries no checksum to verify).
    """
    from bip_utils import EthAddrDecoder, TrxAddrDecoder

    key = str(chain_key or "").strip().lower()
    try:
        spec = build_settings().spec_for(key)
    except Exception:
        return "", "شبکه نامعتبر است."

    raw = str(value or "").strip()
    if not raw:
        return "", "آدرس خالی است."

    if spec.kind == "tron":
        try:
            TrxAddrDecoder().DecodeAddr(raw)
        except Exception:
            return "", "آدرس Tron معتبر نیست (طول یا checksum اشتباه است)."
        return raw, ""

    if not raw.startswith(("0x", "0X")):
        return "", "آدرس EVM باید با <code>0x</code> شروع شود."
    body = raw[2:]
    if len(body) != 40:
        return "", "آدرس EVM باید ۴۰ رقم هگز باشد."
    try:
        int(body, 16)
    except ValueError:
        return "", "آدرس EVM فقط رقم هگز می‌پذیرد."
    lowered = body.lower()
    if body not in (lowered, lowered.upper()):
        # Mixed case: EIP-55 checksum is present and must be valid.
        try:
            EthAddrDecoder().DecodeAddr("0x" + body)
        except Exception:
            return "", "checksum آدرس EVM معتبر نیست؛ آدرس را دوباره کپی کنید."
    return "0x" + lowered, ""


def withdraw_address(chain_key: str) -> str:
    return str(setting(_withdraw_key(str(chain_key or "").strip().lower()), "") or "").strip()


def set_withdraw_address(
    chain_key: str, value: str, actor: Optional[int] = None
) -> tuple[bool, str]:
    key = str(chain_key or "").strip().lower()
    if key not in set(chain_keys()):
        return False, "شبکه نامعتبر است."
    address, error = validate_address(key, value)
    if not address:
        return False, error
    set_setting(_withdraw_key(key), address)
    audit(actor, "crypto_withdraw_address", f"{network()};{key};{address[:12]}")
    return True, ""


def chain_addresses(chain_key: str, limit: int = 20) -> list[dict[str, Any]]:
    """Deposit addresses on this chain/network, oldest first, with their state."""
    from sqlalchemy import select

    from payments_core.models import AddressLease

    key = str(chain_key or "").strip().lower()
    out: list[dict[str, Any]] = []
    try:
        with _session_factory()() as session:
            rows = session.execute(
                select(
                    AddressLease.address, AddressLease.state, AddressLease.derivation_index
                )
                .where(AddressLease.chain == key, AddressLease.network == network())
                .order_by(AddressLease.derivation_index)
                .limit(max(1, int(limit)))
            ).all()
    except Exception:                        # pragma: no cover - db failure
        log.exception("could not list %s addresses", key)
        return out
    for address, state, index in rows:
        out.append({"address": str(address), "state": str(state), "index": int(index)})
    return out


def address_balances(
    chain_key: str, addresses: list[str], *, timeout: float = 8.0
) -> tuple[dict[str, dict[str, int]], str]:
    """Best-effort ``{address: {"token": atoms, "native": atoms}}``.

    Read-only and per-address, because the operator needs to know which of these
    holds USDT before deciding where to send gas. Any failure returns what was
    collected plus a reason, so a dead endpoint is never read as "balance zero".
    """
    import httpx

    key = str(chain_key or "").strip().lower()
    wanted = [str(a) for a in addresses if str(a or "").strip()][:25]
    if not wanted:
        return {}, ""
    try:
        settings = build_settings()
        spec = settings.spec_for(key)
    except Exception:
        return {}, "شبکه نامعتبر است."

    balances: dict[str, dict[str, int]] = {}
    try:
        with httpx.Client(timeout=timeout, headers={"accept": "application/json"}) as client:
            if spec.kind == "evm":
                calls: list[dict[str, Any]] = []
                for address in wanted:
                    # balanceOf(address) on the canonical token contract.
                    data = "0x70a08231" + "0" * 24 + address[2:].lower()
                    calls.append({
                        "jsonrpc": "2.0", "id": len(calls), "method": "eth_call",
                        "params": [{"to": spec.contract, "data": data}, "latest"],
                    })
                    calls.append({
                        "jsonrpc": "2.0", "id": len(calls), "method": "eth_getBalance",
                        "params": [address, "latest"],
                    })
                resp = client.post(settings.rpc_for(key), json=calls)
                resp.raise_for_status()
                payload = resp.json()
                if not isinstance(payload, list):
                    return {}, "پاسخ RPC قابل خواندن نبود."
                for item in payload:
                    ident = int(item.get("id", -1))
                    if ident < 0 or ident // 2 >= len(wanted):
                        continue
                    address = wanted[ident // 2]
                    slot = balances.setdefault(address, {"token": 0, "native": 0})
                    raw = item.get("result")
                    if not isinstance(raw, str) or not raw.startswith("0x"):
                        continue
                    value = int(raw, 16) if len(raw) > 2 else 0
                    slot["token" if ident % 2 == 0 else "native"] = value
                return balances, ""
            return _tron_balances(client, settings, wanted)
    except Exception as exc:
        log.warning("balance check failed on %s: %s", key, exc)
        return balances, "بررسی موجودی ناموفق بود؛ دوباره تلاش کنید."


def _tron_balances(
    client, settings: Settings, addresses: list[str]
) -> tuple[dict[str, dict[str, int]], str]:
    """TronGrid account endpoint: TRX balance plus the token's trc20 amount.

    Two things this endpoint demands, both learned from real 429s:

    * the API key — anonymous callers are throttled much harder;
    * pacing. Three requests fired back to back trip the per-second limit even
      with a key, and a 429 that is not retried looks exactly like an empty
      address. During a withdrawal that means money silently gets skipped, so
      requests are spaced and a 429 is retried with a real backoff.
    """
    contract = settings.spec_for("tron").contract
    headers = {}
    if settings.trongrid_api_key:
        headers["TRON-PRO-API-KEY"] = settings.trongrid_api_key
    out: dict[str, dict[str, int]] = {}
    errors = 0
    for position, address in enumerate(addresses):
        if position:
            time.sleep(TRON_READ_INTERVAL)      # pace, do not burst
        payload = None
        for attempt in range(3):
            try:
                resp = client.get(
                    f"{settings.rpc_for('tron')}/v1/accounts/{address}", headers=headers
                )
                if resp.status_code == 429 and attempt < 2:
                    wait = _retry_after(resp) or (2.0 * (attempt + 1))
                    log.warning(
                        "tron balance read for %s rate-limited, waiting %.1fs",
                        address[:8], wait,
                    )
                    time.sleep(wait)
                    continue
                if resp.status_code in (500, 502, 503, 504) and attempt < 2:
                    log.warning(
                        "tron balance read for %s got HTTP %s, retrying",
                        address[:8], resp.status_code,
                    )
                    time.sleep(0.5 * (attempt + 1))
                    continue
                resp.raise_for_status()
                payload = resp.json()
                break
            except Exception as exc:
                # Logged, not swallowed: a silent retry loop is how "balance
                # unknown" turns into an unexplained empty screen.
                log.warning(
                    "tron balance read for %s failed (attempt %s/3): %s",
                    address[:8], attempt + 1, exc,
                )
                if attempt == 2:
                    break
                time.sleep(0.5 * (attempt + 1))
        if payload is None:
            errors += 1
            continue
        data = payload.get("data") or [{}]
        account = data[0] if data else {}
        token = 0
        for entry in account.get("trc20") or []:
            if isinstance(entry, dict) and contract in entry:
                try:
                    token = int(entry[contract])
                except (TypeError, ValueError):
                    token = 0
        out[address] = {"token": token, "native": int(account.get("balance") or 0)}
    if errors and not out:
        return out, "بررسی موجودی ناموفق بود؛ دوباره تلاش کنید."
    if errors:
        return out, f"موجودی {errors} آدرس خوانده نشد؛ دوباره تلاش کنید."
    return out, ""


def _retry_after(resp) -> float:
    """``Retry-After`` in seconds, capped so a hostile value cannot stall the bot."""
    raw = resp.headers.get("Retry-After") if hasattr(resp, "headers") else None
    if raw is None:
        return 0.0
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(value, 5.0))


def withdrawable_addresses(chain_key: str, limit: int = 20) -> list[dict[str, Any]]:
    """Addresses that could actually hold money: leased at least once.

    A ``free`` pool address has never been shown to a buyer, so it cannot have
    received anything and does not need a chain call. Checking only the used ones
    keeps the balance screen to a handful of requests, which matters because
    TronGrid rate-limits this endpoint hard.
    """
    return [
        item for item in chain_addresses(chain_key, limit=limit)
        if str(item["state"]) != "free"
    ]


def format_token(atoms: int, chain_key: str) -> str:
    """Render atoms in the chain's own decimals (18 on BSC, 6 elsewhere)."""
    try:
        decimals = build_settings().spec_for(str(chain_key or "")).decimals
    except Exception:
        decimals = 6
    from payments_core.money import format_amount
    try:
        return format_amount(int(atoms or 0), decimals)
    except Exception:
        return "0"


def format_native(atoms: int, chain_key: str) -> str:
    """Render native-coin atoms (wei / sun) using the chain's *native* decimals.

    Not the token's: they coincide on Tron and BSC but that is a coincidence, and
    reading a gas balance with token decimals is how a funded address is shown as
    empty.
    """
    try:
        spec = build_settings().spec_for(str(chain_key or ""))
        decimals = spec.native_decimals
    except Exception:
        decimals = 18
    from payments_core.money import format_amount
    try:
        return format_amount(int(atoms or 0), decimals)
    except Exception:
        return "0"


def native_symbol(chain_key: str) -> str:
    try:
        return build_settings().spec_for(str(chain_key or "")).native_symbol
    except Exception:
        return ""


# ======================== Admin: pool + rate ========================

def ledger_snapshot() -> list[tuple[str, list[str], list[tuple]]]:
    """Every ledger table with its columns and rows, for the admin backup.

    The ledger is a separate database on the bot's server (and may share that
    server with the bot's own tables), so only payments-core's tables are read:
    a backup of the shop must not grow a second copy of the shop's tables under a
    ``payments/`` prefix. The database name is the only thing the caller needs to
    know — restore is ``psql \\copy <table> FROM ...`` into it.
    """
    from sqlalchemy import inspect, text

    from payments_core.models import Base

    engine = make_engine(crypto_db_url())
    try:
        present = set(Base.metadata.tables) & set(inspect(engine).get_table_names())
        out: list[tuple[str, list[str], list[tuple]]] = []
        with engine.connect() as conn:
            for table in sorted(present):
                res = conn.execute(text(f'SELECT * FROM "{table}"'))
                out.append((table, list(res.keys()), [tuple(row) for row in res.fetchall()]))
        return out
    finally:
        engine.dispose()


def pool_status() -> dict[str, dict[str, int]]:
    """Address-lease counts per chain and state on the configured network.

    Scoped to the network on purpose: a mainnet pool and a testnet pool are
    different addresses, and showing both would make "free addresses" a lie.
    """
    from sqlalchemy import func, select

    from payments_core.models import AddressLease

    out: dict[str, dict[str, int]] = {}
    try:
        with _session_factory()() as session:
            rows = session.execute(
                select(AddressLease.chain, AddressLease.state, func.count())
                .where(AddressLease.network == network())
                .group_by(AddressLease.chain, AddressLease.state)
            ).all()
    except Exception:                        # pragma: no cover - db failure
        log.exception("could not read the address pool")
        return out
    for chain, state, count in rows:
        out.setdefault(str(chain), {})[str(state)] = int(count)
    return out


def seed_address_pool(chain_key: str, count: int) -> tuple[int, str]:
    """Pre-derive (and for Tron pre-activate) invoice addresses."""
    key = str(chain_key or "").strip().lower()
    if key not in set(chain_keys()):
        return 0, "شبکه نامعتبر است."
    if not chain_ready(key):
        return 0, "برای این شبکه xpub تنظیم نشده است."
    if not chain_has_contract(key):
        return 0, "برای این شبکه قرارداد توکن تنظیم نشده است."
    total = max(1, min(100, int(count or 0)))
    settings = build_settings()
    try:
        with _session_factory()() as session:
            created = seed_pool(session, settings, key, count=total)
            session.commit()
    except InvoiceError as exc:
        return 0, str(exc)
    except Exception as exc:                 # pragma: no cover - db failure
        log.exception("could not seed the %s address pool", key)
        return 0, f"خطا در ساخت آدرس‌ها: {exc}"
    return len(created), ""


def refresh_rate() -> tuple[bool, str]:
    """Fetch a USDT/Toman price from a public exchange and store it.

    Best effort by design: the admin-entered rate is authoritative, so a feed
    outage returns an error message and leaves the live rate untouched.
    """
    import httpx

    for url, provider in RATE_SOURCES:
        try:
            with httpx.Client(timeout=8.0, headers={"accept": "application/json"}) as client:
                resp = client.get(url)
            if resp.status_code != 200:
                continue
            price = _parse_rate(provider, resp.json())
        except Exception as exc:
            log.warning("rate refresh from %s failed: %s", provider, exc)
            continue
        if price and price > 0:
            set_setting("crypto_usdt_toman", str(int(price)))
            from ..storage import now as _now
            set_setting("crypto_rate_updated_at", _now())
            return True, f"نرخ از {provider} به‌روز شد: {money(int(price))} برای هر تتر"
    return False, "دریافت نرخ از منابع عمومی ناموفق بود؛ نرخ فعلی تغییر نکرد."


def _parse_rate(provider: str, payload: Any) -> Optional[int]:
    """Extract a Toman-per-USDT price from a provider response, or ``None``."""
    try:
        if provider == "wallex":
            symbols = (payload or {}).get("result", {}).get("symbols", {})
            raw = symbols.get("USDTTMN", {}).get("stats", {}).get("lastPrice")
            return int(float(raw)) if raw else None
        if provider == "nobitex":
            raw = (payload or {}).get("lastTradePrice")
            # Nobitex quotes Rial; the shop works in Toman.
            return int(float(raw) / 10) if raw else None
    except (TypeError, ValueError, AttributeError):
        return None
    return None


def settings_summary() -> dict[str, Any]:
    ready = set(configured_chains())
    return {
        "enabled": enabled_flag(),
        "network": network(),
        "rate": rate_toman(),
        "rate_updated_at": rate_updated_at(),
        "ttl_minutes": ttl_minutes(),
        "selected": selected_chains(),
        "configured": sorted(ready),
        "enabled_chains": enabled_chains(),
        "missing_contracts": missing_contracts(),
        "db_url": crypto_db_url(),
        "pool": pool_status(),
    }


__all__ = [
    "CryptoError",
    "address_balances",
    "amount_for_order",
    "build_settings",
    "cancel_invoice_for_order",
    "chain_addresses",
    "chain_has_contract",
    "chain_keys",
    "chain_label",
    "chain_ready",
    "configured_chains",
    "create_invoice_for_order",
    "enabled_chains",
    "enabled_flag",
    "ensure_ledger_database",
    "format_native",
    "format_token",
    "invoice_view",
    "is_testnet",
    "missing_contracts",
    "native_symbol",
    "network",
    "pool_status",
    "persistence_warning",
    "rate_toman",
    "rate_updated_at",
    "refresh_rate",
    "reset_state",
    "run_pass",
    "seed_address_pool",
    "selected_chains",
    "set_withdraw_address",
    "settings_summary",
    "settle_pending_orders",
    "status_label",
    "toggle_chain",
    "ttl_minutes",
    "validate_address",
    "withdraw_address",
    "withdrawable_addresses",
]
