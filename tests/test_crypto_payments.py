# -*- coding: utf-8 -*-
"""Crypto payments: Toman->USDT conversion, invoice binding and settlement.

The rules this file pins down:

* a shop with no rate set refuses to create an invoice instead of guessing one;
* an invoice is bound to exactly one open order and carries the amount the
  buyer was shown;
* only a chain read settles an order, and it does so at most once;
* a payment that lands on a closed order is escalated to a human, never
  auto-credited.
"""
import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from zankode import storage, ui
from zankode.payments import crypto as crypto_pay
from payments_core.chains.base import Transfer
from payments_core.invoices import expire_due_invoices, get_invoice
from payments_core.ledger import apply_transfers
from zankode.utils import now

# m/44'/195'/0' of the BIP39 test mnemonic ("abandon ... about"), the same
# account-level xpub payments-core derives its fixtures from.
TEST_TRON_XPUB = (
    "xpub6D1AabNHCupeiLM65ZR9UStMhJ1vCpyV4XbZdyhMZBiJXALQtmn9p42VTQckoHVn8WNqS7dqn"
    "JokZHAHcHGoaQgmv8D45oNUKx6DZMNZBCd"
)
# m/44'/60'/0' of the same mnemonic.
TEST_EVM_XPUB = (
    "xpub6DCoCpSuQZB2jawqnGMEPS63ePKWkwWPH4TU45Q7LPXWuNd8TMtVxRrgjtEshuqpK3mdhaWHPF"
    "sBngh5GFZaM6si3yZdUsT8ddYM3PwnATt"
)

RATE = 100_000        # Toman per USDT
PRICE = 250_000       # Toman -> 2.50 USDT


class _User:
    def __init__(self, uid):
        self.id = uid
        self.username = f"u{uid}"
        self.full_name = f"User {uid}"
        self.first_name = f"User {uid}"
        self.last_name = ""


def _context():
    """Minimal PTB context: notify helpers only need ``.bot``."""
    return SimpleNamespace(bot=AsyncMock(), application=SimpleNamespace(bot_data={}))


class _CryptoTestBase(unittest.IsolatedAsyncioTestCase):
    # Every env var these tests read or blank. Captured before the fixture runs
    # and restored after, so a developer's real .env never leaks into a test and
    # a test never leaks into the next one.
    ENV_KEYS = (
        "PAYMENTS_DB_URL", "PAYMENTS_NETWORK", "PAYMENTS_TRONGRID",
        "PAYMENTS_TRON_XPUB", "PAYMENTS_EVM_XPUB_BSC", "PAYMENTS_EVM_XPUB_POLYGON",
        "PAYMENTS_EVM_XPUB_ETHEREUM", "PAYMENTS_CONTRACT_TRON",
        "PAYMENTS_CONTRACT_BSC", "PAYMENTS_CONTRACT_POLYGON",
        "PAYMENTS_CONTRACT_ETHEREUM",
    )

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db = storage.DB_PATH
        self._old_env = {k: os.environ.get(k) for k in self.ENV_KEYS}
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        os.environ["PAYMENTS_DB_URL"] = f"sqlite:///{Path(self._tmp.name) / 'payments.db'}"
        # Hermetic fixture: a developer's real .env must not change what these
        # tests observe. Blank every xpub/contract first, then set only what the
        # case needs, so "no xpub configured" really means none.
        for key in self.ENV_KEYS:
            if key != "PAYMENTS_DB_URL":
                os.environ[key] = ""
        os.environ["PAYMENTS_TRON_XPUB"] = TEST_TRON_XPUB
        storage.set_setting("crypto_enabled", "1")
        storage.set_setting("crypto_chains", "tron")
        storage.set_setting("crypto_usdt_toman", str(RATE))
        crypto_pay.reset_state()
        # Tron invoices come from a pre-activated address pool (a fresh Tron
        # address cannot send until funded), so an operator seeds it from the
        # panel before the first invoice. Same here.
        created, error = crypto_pay.seed_address_pool("tron", 10)
        self.assertEqual(error, "")
        self.assertEqual(created, 10)

    def tearDown(self):
        crypto_pay.reset_state()
        storage.DB_PATH = self._old_db
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()
    def make_order(self, uid=601, price=PRICE):
        storage.upsert_user(_User(uid))
        stamp = now()
        with storage.db() as c:
            cur = c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,stock_limit,is_active,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,0,1,?,?)",
                ("crypto plan", price, "", 30, "inventory", "", 0, 1, stamp, stamp),
            )
            plan_id = int(cur.lastrowid)
        return storage.create_order(uid, storage.get_plan(plan_id), storage.iran_now(), "test")

    def mark_paid(self, order, *, amount_atoms=None, confirmations=25, tx_id="tx-1"):
        """Insert a confirmed on-chain transfer for this order's invoice.

        This is the same path a real adapter feeds, minus the network: the
        adapter's job is to produce a ``Transfer``, the ledger's is to credit it.
        """
        settings = crypto_pay.build_settings()
        invoice_id = order["crypto_invoice_id"]
        amount = int(amount_atoms if amount_atoms is not None else order["crypto_expected_atoms"])
        transfer = Transfer(
            chain="tron",
            tx_id=tx_id,
            log_index=0,
            from_address="TFromAddressForTests000000000000",
            to_address=order["crypto_address"],
            amount_atoms=amount,
            block_number=1_000,
            block_hash="",
            confirmations=confirmations,
        )
        with crypto_pay._session_factory()() as session:
            invoice = get_invoice(session, invoice_id)
            apply_transfers(session, settings, invoice, [transfer])
            return invoice.status


class CryptoAmountTest(_CryptoTestBase):
    async def test_toman_is_converted_at_the_admin_rate(self):
        self.assertEqual(crypto_pay.amount_for_order(PRICE), "2.50")
        self.assertEqual(crypto_pay.amount_for_order(RATE), "1.00")

    async def test_conversion_rounds_up_so_the_shop_never_undercharges(self):
        self.assertEqual(crypto_pay.amount_for_order(PRICE + 1), "2.51")

    async def test_no_rate_means_refusal_not_a_guessed_price(self):
        storage.set_setting("crypto_usdt_toman", "0")
        with self.assertRaises(crypto_pay.CryptoError):
            crypto_pay.amount_for_order(PRICE)

    async def test_bsc_uses_eighteen_decimals_and_tron_six(self):
        from payments_core.config import CHAINS
        self.assertEqual(CHAINS["tron"].decimals, 6)
        self.assertEqual(CHAINS["bsc"].decimals, 18)


class CryptoInvoiceTest(_CryptoTestBase):
    async def test_invoice_is_bound_to_the_order_it_was_created_for(self):
        oid = self.make_order()
        order = storage.get_order(oid)
        info = crypto_pay.create_invoice_for_order(order, "tron")

        order = storage.get_order(oid)
        self.assertEqual(order["payment_method"], "crypto")
        self.assertEqual(order["crypto_invoice_id"], info["invoice_id"])
        self.assertEqual(order["crypto_chain"], "tron")
        self.assertEqual(order["crypto_amount"], "2.5")
        self.assertTrue(str(order["crypto_address"]).startswith("T"))
        self.assertTrue(order["crypto_expires_at"])

        view = crypto_pay.invoice_view(info["invoice_id"])
        self.assertEqual(view["status"], "pending")
        self.assertEqual(view["address"], order["crypto_address"])

    async def test_chain_must_be_enabled_and_derivable(self):
        oid = self.make_order()
        order = storage.get_order(oid)
        with self.assertRaises(crypto_pay.CryptoError):
            crypto_pay.create_invoice_for_order(order, "bsc")     # no BSC xpub

        storage.set_setting("crypto_chains", "tron,bsc")
        with self.assertRaises(crypto_pay.CryptoError):
            crypto_pay.create_invoice_for_order(order, "bsc")

    async def test_disabled_crypto_refuses_invoice_creation(self):
        storage.set_setting("crypto_enabled", "0")
        oid = self.make_order()
        with self.assertRaises(crypto_pay.CryptoError):
            crypto_pay.create_invoice_for_order(storage.get_order(oid), "tron")

    async def test_two_orders_never_share_an_address(self):
        first = crypto_pay.create_invoice_for_order(storage.get_order(self.make_order(701)), "tron")
        second = crypto_pay.create_invoice_for_order(storage.get_order(self.make_order(702)), "tron")
        self.assertNotEqual(first["address"], second["address"])


class CryptoNetworkTest(_CryptoTestBase):
    async def test_testnet_invoices_are_marked_and_need_a_contract(self):
        os.environ["PAYMENTS_NETWORK"] = "testnet"
        crypto_pay.reset_state()

        self.assertEqual(crypto_pay.network(), "testnet")
        self.assertIn("Nile", crypto_pay.chain_label("tron"))
        self.assertTrue(crypto_pay.chain_has_contract("tron"))       # canonical test USDT
        self.assertFalse(crypto_pay.chain_has_contract("polygon"))   # none on Amoy

        created, error = crypto_pay.seed_address_pool("tron", 3)
        self.assertEqual(error, "")
        self.assertGreater(created, 0)

        oid = self.make_order(801)
        crypto_pay.create_invoice_for_order(storage.get_order(oid), "tron")
        order = storage.get_order(oid)
        self.assertEqual(order["crypto_network"], "testnet")
        # A testnet invoice must announce itself, or a buyer pays worthless
        # tokens believing it was a real payment.
        self.assertIn("TESTNET", ui.payment_text(order))

        # A chain with no contract can never be watched, so it is not offered.
        storage.set_setting("crypto_chains", "tron,polygon")
        os.environ["PAYMENTS_EVM_XPUB_POLYGON"] = TEST_TRON_XPUB
        self.assertIn("polygon", crypto_pay.configured_chains())
        self.assertNotIn("polygon", crypto_pay.enabled_chains())
        self.assertIn("polygon", crypto_pay.missing_contracts())

    async def test_invalid_network_env_falls_back_to_mainnet(self):
        os.environ["PAYMENTS_NETWORK"] = "regtest"
        crypto_pay.reset_state()
        self.assertEqual(crypto_pay.network(), "mainnet")
        self.assertEqual(crypto_pay.build_settings().network, "mainnet")

    async def test_chain_selection_reads_the_configured_network_registry(self):
        # selected_chains()/toggle_chain() used to validate against the mainnet
        # alias, so a chain that exists only on one network would be dropped (or
        # accepted) by accident. They must read the configured network.
        os.environ["PAYMENTS_NETWORK"] = "testnet"
        crypto_pay.reset_state()
        storage.set_setting("crypto_chains", "tron")
        self.assertEqual(crypto_pay.selected_chains(), ["tron"])
        self.assertEqual(set(crypto_pay.chain_keys()),
                         {"tron", "bsc", "polygon", "ethereum"})
        self.assertFalse(crypto_pay.toggle_chain("dogecoin"))

        # A chain that cannot be watched (no token contract on this network) is
        # refused when seeding, with the reason that names the real problem —
        # not the xpub message, which is already satisfied here.
        os.environ["PAYMENTS_EVM_XPUB_POLYGON"] = TEST_TRON_XPUB
        created, error = crypto_pay.seed_address_pool("polygon", 3)
        self.assertEqual(created, 0)
        self.assertIn("قرارداد توکن", error)


class CryptoSettlementTest(_CryptoTestBase):
    async def test_confirmed_payment_approves_the_order_exactly_once(self):
        oid = self.make_order()
        crypto_pay.create_invoice_for_order(storage.get_order(oid), "tron")
        self.assertEqual(self.mark_paid(storage.get_order(oid)), "paid")

        context = _context()
        self.assertEqual(await crypto_pay.settle_pending_orders(context), 1)

        order = storage.get_order(oid)
        self.assertEqual(order["status"], storage.APPROVED)
        self.assertEqual(order["crypto_status"], "paid")
        self.assertTrue(order["crypto_settled_at"])
        self.assertEqual(context.bot.send_message.await_count, 1)

        # A second pass must not approve or notify again.
        self.assertEqual(await crypto_pay.settle_pending_orders(context), 0)
        self.assertEqual(context.bot.send_message.await_count, 1)

    async def test_below_the_confirmation_window_credits_nothing(self):
        oid = self.make_order()
        crypto_pay.create_invoice_for_order(storage.get_order(oid), "tron")
        self.assertEqual(self.mark_paid(storage.get_order(oid), confirmations=3), "pending")

        await crypto_pay.settle_pending_orders(_context())
        self.assertEqual(storage.get_order(oid)["status"], storage.AWAIT_RECEIPT)

    async def test_dust_below_the_credit_floor_does_not_settle(self):
        oid = self.make_order()
        crypto_pay.create_invoice_for_order(storage.get_order(oid), "tron")
        # 0.5 USDT: confirmed, but under min_credit_atoms (1 USDT at 6 decimals).
        self.mark_paid(storage.get_order(oid), amount_atoms=500_000)

        await crypto_pay.settle_pending_orders(_context())
        self.assertEqual(storage.get_order(oid)["status"], storage.AWAIT_RECEIPT)

    async def test_payment_on_a_cancelled_order_is_escalated_not_credited(self):
        oid = self.make_order()
        crypto_pay.create_invoice_for_order(storage.get_order(oid), "tron")
        storage.update_status(oid, storage.CANCELLED)
        self.mark_paid(storage.get_order(oid))

        with patch.object(crypto_pay, "notify_admins", new=AsyncMock(return_value=1)) as alert:
            await crypto_pay.settle_pending_orders(_context())

        self.assertEqual(storage.get_order(oid)["status"], storage.CANCELLED)
        self.assertEqual(alert.await_count, 1)
        self.assertIn("سفارش بسته", alert.await_args.args[2])

    async def test_expired_invoice_is_reported_to_the_buyer_once(self):
        oid = self.make_order()
        info = crypto_pay.create_invoice_for_order(storage.get_order(oid), "tron")

        settings = crypto_pay.build_settings()
        with crypto_pay._session_factory()() as session:
            invoice = get_invoice(session, info["invoice_id"])
            # Past the expiry *and* past the grace window: a payment that lands
            # inside the grace window is still honoured by design.
            invoice.expires_at = invoice.created_at - timedelta(hours=2)
            session.commit()
            expire_due_invoices(session, settings)

        context = _context()
        await crypto_pay.settle_pending_orders(context)
        order = storage.get_order(oid)
        self.assertEqual(order["crypto_status"], "expired")
        self.assertEqual(order["status"], storage.AWAIT_RECEIPT)
        self.assertEqual(context.bot.send_message.await_count, 1)

        # Nothing new to say on the next pass.
        await crypto_pay.settle_pending_orders(context)
        self.assertEqual(context.bot.send_message.await_count, 1)

    async def test_crypto_invoice_text_carries_the_amount_address_and_network(self):
        from zankode import ui
        oid = self.make_order()
        info = crypto_pay.create_invoice_for_order(storage.get_order(oid), "tron")
        text = ui.payment_text(storage.get_order(oid))

        self.assertIn("2.5 USDT", text)
        self.assertIn(info["address"], text)
        self.assertIn("Tron", text)
        self.assertNotIn("شماره کارت جهت واریز", text)


class LedgerSnapshotTest(_CryptoTestBase):
    """The backup reads the ledger through its own connection.

    The ledger is a separate database, so the shop's dump cannot reach it with the
    shop's connection. ``ledger_snapshot`` is what the admin backup uses, and it
    must read the ledger's tables — invoices and address leases are the two things
    the bot cannot rebuild from the chain.
    """

    async def test_the_snapshot_returns_the_ledger_tables(self):
        snapshot = {name: (cols, rows) for name, cols, rows in crypto_pay.ledger_snapshot()}
        self.assertIn("invoice", snapshot)
        self.assertIn("address_lease", snapshot)
        cols, rows = snapshot["address_lease"]
        self.assertIn("chain", cols)
        self.assertGreater(len(rows), 0, "the seeded pool must be visible")

    async def test_only_ledger_tables_are_snapshotted(self):
        """The shop's tables live in another database; they must not be copied."""
        names = {name for name, _cols, _rows in crypto_pay.ledger_snapshot()}
        self.assertNotIn("users", names)
        self.assertNotIn("orders", names)
        self.assertNotIn("payment_cards", names)


class CryptoPersistenceTest(unittest.IsolatedAsyncioTestCase):
    """The invoice DB must live on the container's persistent volume.

    If it does not, a redeploy deletes the invoices while orders still reference
    them: settlement stops silently and a new invoice can re-lease an address
    that already holds money. The check is cheap, so it runs at startup.
    """

    def setUp(self):
        self._old_env = os.environ.get("PAYMENTS_DB_URL")
        self._old_volume = crypto_pay.DATA_VOLUME
        self._tmp = tempfile.TemporaryDirectory()
        crypto_pay.DATA_VOLUME = Path(self._tmp.name)

    def tearDown(self):
        crypto_pay.DATA_VOLUME = self._old_volume
        if self._old_env is None:
            os.environ.pop("PAYMENTS_DB_URL", None)
        else:
            os.environ["PAYMENTS_DB_URL"] = self._old_env
        self._tmp.cleanup()

    async def test_a_db_inside_the_volume_is_accepted(self):
        os.environ["PAYMENTS_DB_URL"] = f"sqlite:///{Path(self._tmp.name) / 'payments.db'}"
        self.assertEqual(crypto_pay.persistence_warning(), "")

    async def test_a_db_outside_the_volume_is_reported(self):
        os.environ["PAYMENTS_DB_URL"] = "sqlite:////app/payments.db"
        warning = crypto_pay.persistence_warning()
        self.assertIn("/app/payments.db", warning)
        self.assertIn("PAYMENTS_DB_URL", warning)

    async def test_a_server_backed_db_needs_no_check(self):
        os.environ["PAYMENTS_DB_URL"] = "postgresql://u:p@db:5432/payments"
        self.assertEqual(crypto_pay.persistence_warning(), "")

    async def test_outside_the_container_there_is_nothing_to_warn_about(self):
        # Dev machines and CI have no /data; warning there would be noise.
        crypto_pay.DATA_VOLUME = Path(self._tmp.name) / "not-a-volume"
        os.environ["PAYMENTS_DB_URL"] = "sqlite:////app/payments.db"
        self.assertEqual(crypto_pay.persistence_warning(), "")

    def _with_bot_db(self, backend: str, dsn_value: str):
        """Run with the bot's own DB backend/DSN set, then restore."""
        saved = {k: os.environ.get(k) for k in ("DB_BACKEND", "DB_DSN")}
        os.environ.pop("PAYMENTS_DB_URL", None)
        os.environ["DB_BACKEND"] = backend
        os.environ["DB_DSN"] = dsn_value
        return saved

    def _restore(self, saved):
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    async def test_ledger_lands_on_the_bot_postgres_by_default(self):
        """Production runs on Postgres; the ledger must not be a second store.

        Only the database name changes, so the credentials are not duplicated in
        a second env var. The driver is explicit because a bare postgresql://
        makes SQLAlchemy pick psycopg2, which the image does not ship.
        """
        saved = self._with_bot_db(
            "postgres", "postgresql://xui:secret@db:5432/zankode")
        try:
            self.assertEqual(
                crypto_pay.crypto_db_url(),
                "postgresql+psycopg://xui:secret@db:5432/payments",
            )
            self.assertEqual(crypto_pay.persistence_warning(), "",
                             "a server-backed ledger is persistent by definition")
        finally:
            self._restore(saved)

    async def test_ledger_dsn_keeps_connection_parameters(self):
        saved = self._with_bot_db(
            "postgres", "postgresql://xui:pw@db:5432/zankode?sslmode=require")
        try:
            self.assertIn("?sslmode=require", crypto_pay.crypto_db_url())
        finally:
            self._restore(saved)

    async def test_an_explicit_ledger_dsn_wins_over_the_bot_postgres(self):
        saved = self._with_bot_db(
            "postgres", "postgresql://xui:secret@db:5432/zankode")
        try:
            os.environ["PAYMENTS_DB_URL"] = "postgresql+psycopg://other@db:5432/ledger"
            self.assertEqual(
                crypto_pay.crypto_db_url(),
                "postgresql+psycopg://other@db:5432/ledger",
            )
        finally:
            self._restore(saved)

    async def test_a_sqlite_bot_keeps_its_ledger_beside_it(self):
        saved = self._with_bot_db("sqlite", "")
        try:
            self.assertTrue(crypto_pay.crypto_db_url().startswith("sqlite:///"))
        finally:
            self._restore(saved)


class _CryptoSettingsBase(unittest.IsolatedAsyncioTestCase):
    """Isolate the payment env, without the DB/pool setup the invoice tests need.

    ``build_settings()`` reads the invoice TTL out of the bot's settings table, so
    this needs its own initialised database. Without it the tests pass or fail
    depending on whether an earlier class left a usable ``DB_PATH`` behind —
    which is exactly what happened: green locally, red in CI.
    """

    ENV_KEYS = (
        "PAYMENTS_DB_URL", "PAYMENTS_NETWORK", "PAYMENTS_TRON_XPUB",
        "PAYMENTS_EVM_XPUB_BSC", "PAYMENTS_MIN_CREDIT_USDT",
        "PAYMENTS_MIN_CREDIT_ATOMS", "PAYMENTS_SWEEP_THRESHOLD_ATOMS",
        "PAYMENTS_CONTRACT_TRON",
    )

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db = storage.DB_PATH
        self._old_env = {k: os.environ.get(k) for k in self.ENV_KEYS}
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        for key in self.ENV_KEYS:
            os.environ.pop(key, None)
        os.environ["PAYMENTS_DB_URL"] = f"sqlite:///{Path(self._tmp.name) / 'p.db'}"
        os.environ["PAYMENTS_TRON_XPUB"] = TEST_TRON_XPUB
        os.environ["PAYMENTS_EVM_XPUB_BSC"] = TEST_EVM_XPUB
        crypto_pay.reset_state()

    def tearDown(self):
        crypto_pay.reset_state()
        storage.DB_PATH = self._old_db
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()


class PaymentsPackageTest(unittest.IsolatedAsyncioTestCase):
    """payments-core is a dependency, not a vendored copy.

    A local fork of address derivation, confirmation counting or exactly-once
    crediting is how two shops end up disagreeing about what a payment is. The
    package is published, so the bot must consume it and must not carry a copy.
    """

    async def test_no_vendored_copy_of_the_core_exists(self):
        repo = Path(__file__).resolve().parents[1]
        self.assertFalse(
            (repo / "zankode" / "payments" / "core").exists(),
            "zankode/payments/core is back; the core must come from PyPI",
        )

    async def test_imports_resolve_to_the_installed_package(self):
        import payments_core

        module_path = Path(payments_core.__file__).resolve()
        repo = Path(__file__).resolve().parents[1]
        self.assertNotIn(str(repo), str(module_path), "importing a repo copy")
        # Version comes from the installed distribution metadata.
        self.assertNotEqual(payments_core.__version__, "0.0.0.dev0")

    async def test_the_bot_glue_imports_the_package_by_name(self):
        repo = Path(__file__).resolve().parents[1]
        glue = (repo / "zankode" / "payments" / "crypto.py").read_text(encoding="utf-8")
        self.assertIn("from payments_core.", glue)
        self.assertNotIn("from .core", glue)


class ThresholdSettingsTest(_CryptoSettingsBase):
    """Thresholds are whole USDT now; the atom names are rejected outright."""

    async def test_min_credit_usdt_is_read_as_whole_usdt(self):
        os.environ["PAYMENTS_MIN_CREDIT_USDT"] = "2.5"
        crypto_pay.reset_state()
        settings = crypto_pay.build_settings()
        self.assertEqual(str(settings.min_credit_usdt), "2.5")
        # Converted per chain, so the same number means the same USDT everywhere.
        self.assertEqual(settings.min_credit_atoms_for("tron"), 2_500_000)
        self.assertEqual(settings.min_credit_atoms_for("bsc"), 25 * 10**17)

    async def test_the_old_atom_setting_is_rejected_loudly(self):
        # Silently ignoring it would leave the default in place, which is the bug
        # the upstream validator exists to prevent.
        os.environ["PAYMENTS_MIN_CREDIT_ATOMS"] = "1000000"
        crypto_pay.reset_state()
        with self.assertRaises(Exception) as caught:
            crypto_pay.build_settings()
        self.assertIn("MIN_CREDIT_USDT", str(caught.exception))

    async def test_a_seed_pasted_where_an_xpub_belongs_is_refused(self):
        # The realistic mistake: the two values sit next to each other in a wallet.
        os.environ["PAYMENTS_TRON_XPUB"] = (
            "abandon abandon abandon abandon abandon abandon abandon abandon "
            "abandon abandon abandon about"
        )
        crypto_pay.reset_state()
        with self.assertRaises(Exception) as caught:
            crypto_pay.build_settings()
        self.assertIn("seed phrase", str(caught.exception))


class LedgerDatabaseTest(unittest.TestCase):
    """The ledger's *database* (not just its tables) must exist on a clean server.

    `payments_core.init_schema` only creates tables inside an existing database,
    so a fresh deployment used to log `database "payments" does not exist` and
    leave crypto disabled forever. `ensure_ledger_database()` closes that gap;
    the Postgres side of it is covered in `tests/test_postgres_backend.py`.
    """

    def setUp(self):
        self._old_env = os.environ.get("PAYMENTS_DB_URL")

    def tearDown(self):
        if self._old_env is None:
            os.environ.pop("PAYMENTS_DB_URL", None)
        else:
            os.environ["PAYMENTS_DB_URL"] = self._old_env

    def test_a_sqlite_ledger_is_a_file_and_needs_nothing(self):
        os.environ["PAYMENTS_DB_URL"] = "sqlite:////tmp/payments-probe.db"
        self.assertEqual(crypto_pay.ensure_ledger_database(), "")

    def test_a_dangerous_database_name_is_refused_before_connecting(self):
        os.environ["PAYMENTS_DB_URL"] = 'postgresql://u:p@db:5432/pay"ments;drop'
        message = crypto_pay.ensure_ledger_database()
        self.assertIn("refusing", message)
        self.assertIn("pay", message)

    def test_a_dsn_without_a_database_name_is_reported(self):
        os.environ["PAYMENTS_DB_URL"] = "postgresql://u:p@db:5432"
        self.assertIn("no database name", crypto_pay.ensure_ledger_database())


if __name__ == "__main__":
    unittest.main()
