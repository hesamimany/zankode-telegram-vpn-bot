"""Withdrawal config: address validation, the BSC 18-decimal path, balances.

The money-losing mistakes this file guards against:

* a mistyped withdrawal destination (checksums are enforced, not decorative);
* BEP20 priced with 6 decimals — 12 orders of magnitude wrong;
* a balance read that fails and is displayed as "0", which would get skipped
  during a manual withdrawal;
* an auto-sweep quietly existing (it must not: the bot holds no signing key).
"""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from zankode import storage
from zankode.payments import crypto as crypto_pay

TEST_TRON_XPUB = (
    "xpub6D1AabNHCupeiLM65ZR9UStMhJ1vCpyV4XbZdyhMZBiJXALQtmn9p42VTQckoHVn8WNqS7dqn"
    "JokZHAHcHGoaQgmv8D45oNUKx6DZMNZBCd"
)
TEST_EVM_XPUB = (
    "xpub6DCoCpSuQZB2jawqnGMEPS63ePKWkwWPH4TU45Q7LPXWuNd8TMtVxRrgjtEshuqpK3mdhaWHPF"
    "sBngh5GFZaM6si3yZdUsT8ddYM3PwnATt"
)
TRON_ADDR = "TB7sqyWn48KM8RNh4ZjSYxfL3oQU7qtf8o"
EVM_ADDR = "0x86bE1a56AAd1f0d3C1de54b3cbeED8Dc266cF2cA"


class _WithdrawBase(unittest.IsolatedAsyncioTestCase):
    ENV_KEYS = (
        "PAYMENTS_DB_URL", "PAYMENTS_NETWORK", "PAYMENTS_TRON_XPUB",
        "PAYMENTS_EVM_XPUB_BSC", "PAYMENTS_EVM_XPUB_POLYGON",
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
        for key in self.ENV_KEYS:
            if key != "PAYMENTS_DB_URL":
                os.environ[key] = ""
        os.environ["PAYMENTS_TRON_XPUB"] = TEST_TRON_XPUB
        os.environ["PAYMENTS_EVM_XPUB_BSC"] = TEST_EVM_XPUB
        storage.set_setting("crypto_enabled", "1")
        storage.set_setting("crypto_chains", "tron,bsc")
        storage.set_setting("crypto_usdt_toman", "100000")
        crypto_pay.reset_state()
        crypto_pay.seed_address_pool("tron", 3)
        crypto_pay.seed_address_pool("bsc", 3)

    def tearDown(self):
        crypto_pay.reset_state()
        storage.DB_PATH = self._old_db
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()


class AddressValidationTest(_WithdrawBase):
    async def test_tron_checksum_is_enforced(self):
        ok, _ = crypto_pay.validate_address("tron", TRON_ADDR)
        self.assertEqual(ok, TRON_ADDR)
        # One character changed: base58check must catch it.
        broken = TRON_ADDR[:-1] + ("p" if TRON_ADDR[-1] != "p" else "q")
        bad, error = crypto_pay.validate_address("tron", broken)
        self.assertEqual(bad, "")
        self.assertIn("checksum", error)

    async def test_evm_checksum_is_enforced_only_when_case_is_mixed(self):
        # Valid EIP-55 mixed case is accepted and normalised to lowercase.
        ok, _ = crypto_pay.validate_address("bsc", EVM_ADDR)
        self.assertEqual(ok, EVM_ADDR.lower())
        # All-lowercase carries no checksum to verify, so it is accepted as-is.
        ok, _ = crypto_pay.validate_address("bsc", EVM_ADDR.lower())
        self.assertEqual(ok, EVM_ADDR.lower())
        # Mixed case with a wrong checksum is refused.
        bad, error = crypto_pay.validate_address("bsc", EVM_ADDR[:-1] + "B")
        self.assertEqual(bad, "")
        self.assertIn("checksum", error)

    async def test_wrong_chain_and_short_input_are_refused(self):
        for chain, value in (
            ("tron", EVM_ADDR), ("bsc", TRON_ADDR),
            ("bsc", "0xdeadbeef"), ("bsc", "deadbeef" * 5), ("tron", ""),
        ):
            address, error = crypto_pay.validate_address(chain, value)
            self.assertEqual(address, "", f"{chain}:{value} should be refused")
            self.assertTrue(error)

    async def test_a_bad_address_is_never_stored(self):
        ok, error = crypto_pay.set_withdraw_address("tron", "nope")
        self.assertFalse(ok)
        self.assertTrue(error)
        self.assertEqual(crypto_pay.withdraw_address("tron"), "")

    async def test_withdraw_address_round_trips_per_chain(self):
        self.assertTrue(crypto_pay.set_withdraw_address("tron", TRON_ADDR)[0])
        self.assertTrue(crypto_pay.set_withdraw_address("bsc", EVM_ADDR)[0])
        self.assertEqual(crypto_pay.withdraw_address("tron"), TRON_ADDR)
        self.assertEqual(crypto_pay.withdraw_address("bsc"), EVM_ADDR.lower())
        # Chains are independent: setting one must not leak into the other.
        self.assertNotEqual(crypto_pay.withdraw_address("tron"),
                            crypto_pay.withdraw_address("bsc"))

    async def test_a_testnet_destination_never_shows_up_on_mainnet(self):
        self.assertTrue(crypto_pay.set_withdraw_address("tron", TRON_ADDR)[0])
        self.assertEqual(crypto_pay.withdraw_address("tron"), TRON_ADDR)

        os.environ["PAYMENTS_NETWORK"] = "testnet"
        crypto_pay.reset_state()
        # Same address format on both networks, so a shared key would make this
        # mistake invisible — the whole reason the key carries the network.
        self.assertEqual(crypto_pay.withdraw_address("tron"), "")
        self.assertTrue(crypto_pay.set_withdraw_address("tron", TRON_ADDR)[0])

        os.environ["PAYMENTS_NETWORK"] = "mainnet"
        crypto_pay.reset_state()
        self.assertEqual(crypto_pay.withdraw_address("tron"), TRON_ADDR)


class Bep20PricingTest(_WithdrawBase):
    async def test_bep20_uses_eighteen_decimals(self):
        self.assertEqual(crypto_pay.build_settings().spec_for("bsc").decimals, 18)
        self.assertEqual(crypto_pay.build_settings().spec_for("tron").decimals, 6)

        self.assertEqual(crypto_pay.amount_for_order(250_000), "2.50")
        oid = self._order()
        crypto_pay.create_invoice_for_order(storage.get_order(oid), "bsc")
        order = storage.get_order(oid)
        # 2.5 USDT at 18 decimals. Getting this wrong by 12 orders of magnitude
        # is the classic BEP20 bug, so the exact atom count is asserted.
        self.assertEqual(order["crypto_expected_atoms"], str(25 * 10**17))
        self.assertEqual(crypto_pay.format_token(int(order["crypto_expected_atoms"]), "bsc"), "2.5")
        # ...and the same amount on Tron is six decimals.
        self.assertEqual(crypto_pay.format_token(2_500_000, "tron"), "2.5")

    async def test_a_large_bep20_amount_survives_the_atom_encoding(self):
        # 1000 USDT at 18 decimals is 1e21: past int64, which is exactly why the
        # core stores atoms as strings.
        oid = self._order(price=100_000_000)
        crypto_pay.create_invoice_for_order(storage.get_order(oid), "bsc")
        atoms = int(storage.get_order(oid)["crypto_expected_atoms"])
        self.assertGreater(atoms, 2**63 - 1)
        self.assertEqual(crypto_pay.format_token(atoms, "bsc"), "1000")

    def _order(self, price=250_000, uid=811):
        storage.upsert_user(type("U", (), {"id": uid, "username": "u", "full_name": "U"})())
        stamp = storage.now()
        with storage.db() as c:
            pid = int(c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,stock_limit,is_active,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,0,1,?,?)",
                ("p", price, "", 30, "inventory", "", 0, 1, stamp, stamp),
            ).lastrowid)
        return storage.create_order(uid, storage.get_plan(pid), storage.iran_now(), "t")


class BalanceReadTest(_WithdrawBase):
    async def test_evm_batch_response_is_mapped_per_address(self):
        # Two addresses -> four calls (token + native each), keyed by id parity.
        payload = [
            {"jsonrpc": "2.0", "id": 0, "result": hex(2_500_000_000_000_000_000)},
            {"jsonrpc": "2.0", "id": 1, "result": hex(10**16)},
            {"jsonrpc": "2.0", "id": 2, "result": hex(0)},
            {"jsonrpc": "2.0", "id": 3, "result": hex(0)},
        ]
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = payload
        client = MagicMock()
        client.post.return_value = response
        with patch("httpx.Client") as factory:
            factory.return_value.__enter__.return_value = client
            balances, error = crypto_pay.address_balances(
                "bsc", [EVM_ADDR.lower(), "0x" + "11" * 20]
            )
        self.assertEqual(error, "")
        self.assertEqual(balances[EVM_ADDR.lower()]["token"], 2_500_000_000_000_000_000)
        self.assertEqual(balances[EVM_ADDR.lower()]["native"], 10**16)
        self.assertEqual(balances["0x" + "11" * 20]["token"], 0)

    async def test_a_dead_endpoint_is_an_error_not_a_zero_balance(self):
        with patch("httpx.Client") as factory:
            factory.return_value.__enter__.return_value.post.side_effect = OSError("boom")
            balances, error = crypto_pay.address_balances("bsc", [EVM_ADDR.lower()])
        self.assertEqual(balances, {})
        self.assertTrue(error, "a failed read must be reported, not shown as 0")

    async def test_tron_balances_read_the_trc20_entry_for_the_right_contract(self):
        contract = crypto_pay.build_settings().spec_for("tron").contract
        payload = {"data": [{
            "balance": 1_500_000,                    # 1.5 TRX in sun
            "trc20": [{contract: "2500000"}, {"TSomeOtherToken": "999999"}],
        }]}
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = payload
        client = MagicMock()
        client.get.return_value = response
        with patch("httpx.Client") as factory:
            factory.return_value.__enter__.return_value = client
            balances, error = crypto_pay.address_balances("tron", [TRON_ADDR])
        self.assertEqual(error, "")
        self.assertEqual(balances[TRON_ADDR]["token"], 2_500_000)
        self.assertEqual(balances[TRON_ADDR]["native"], 1_500_000)
        self.assertEqual(crypto_pay.format_token(2_500_000, "tron"), "2.5")
        self.assertEqual(crypto_pay.format_token(1_500_000, "tron"), "1.5")


class NoAutoSweepTest(_WithdrawBase):
    async def test_nothing_in_the_bot_glue_touches_the_sweeper(self):
        # Withdrawal is manual by decision. If this ever fails, an automatic
        # sweep has been wired in and that decision was silently reversed.
        # Matched on the sweeper's own entry points, not the word "broadcast"
        # (which is the admin messaging feature and unrelated).
        repo = Path(__file__).resolve().parents[1]
        needles = ("run_sweep", "core.sweeper", "from .sweeper", "sweeper.")
        offenders = []
        for path in (repo / "zankode").rglob("*.py"):
            if "payments/core" in str(path):
                continue          # the vendored package may expose a sweeper
            text = path.read_text(encoding="utf-8")
            if any(needle in text for needle in needles):
                offenders.append(path.name)
        self.assertEqual(offenders, [], f"auto-sweep wiring found in {offenders}")

    async def test_addresses_are_listed_per_chain_for_manual_withdrawal(self):
        tron = crypto_pay.chain_addresses("tron")
        bsc = crypto_pay.chain_addresses("bsc")
        self.assertEqual(len(tron), 3)
        self.assertEqual(len(bsc), 3)
        self.assertTrue(all(a["address"].startswith("T") for a in tron))
        self.assertTrue(all(a["address"].startswith("0x") for a in bsc))
        self.assertTrue(all(a["state"] == "free" for a in tron))


class WithdrawHandlerTest(_WithdrawBase):
    """Drive the real message handler, not just the storage functions."""

    def _update(self, text):
        message = MagicMock()
        message.text = text
        message.replies = []

        async def reply_text(body, **kwargs):
            message.replies.append(body)
            return MagicMock()

        message.reply_text = reply_text
        return SimpleNamespace(
            effective_user=SimpleNamespace(id=4242, username="owner", full_name="Owner"),
            effective_message=message,
            effective_chat=SimpleNamespace(id=4242, type="private"),
        )

    async def _send(self, text, *, admin=True):
        from zankode.handlers import messages as msg_handlers

        update = self._update(text)
        context = SimpleNamespace(bot=MagicMock(), application=SimpleNamespace(bot_data={}))
        # The gate itself is covered by test_admin_roles; here the point is the
        # handler branch, so both checks are stubbed to "this is the owner".
        with patch.object(msg_handlers, "is_admin", lambda uid: admin), \
                patch.object(msg_handlers, "can_action", lambda uid, name: admin):
            await msg_handlers.messages(update, context)
        return update.effective_message

    async def test_valid_address_is_saved_and_confirmed(self):
        storage.set_action(4242, "crypto_withdraw", "tron")
        message = await self._send(TRON_ADDR)

        self.assertEqual(crypto_pay.withdraw_address("tron"), TRON_ADDR)
        self.assertIsNone(storage.get_action(4242))
        self.assertIn("ذخیره شد", message.replies[-1])

    async def test_a_bad_checksum_keeps_the_flow_open_and_saves_nothing(self):
        storage.set_action(4242, "crypto_withdraw", "bsc")
        message = await self._send(EVM_ADDR[:-1] + "B")

        self.assertEqual(crypto_pay.withdraw_address("bsc"), "")
        self.assertEqual(storage.get_action(4242)["action"], "crypto_withdraw")
        self.assertIn("checksum", message.replies[-1])

        # The retry succeeds without restarting the flow.
        message = await self._send(EVM_ADDR)
        self.assertEqual(crypto_pay.withdraw_address("bsc"), EVM_ADDR.lower())
        self.assertIsNone(storage.get_action(4242))

    async def test_a_non_admin_cannot_set_the_withdrawal_destination(self):
        storage.set_action(4242, "crypto_withdraw", "tron")
        await self._send(TRON_ADDR, admin=False)
        # Never saved. The staged action survives but is unreachable: the admin
        # branch is gated on is_admin, so a plain user cannot execute it.
        self.assertEqual(crypto_pay.withdraw_address("tron"), "")


if __name__ == "__main__":
    unittest.main()
