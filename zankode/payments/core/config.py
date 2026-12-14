"""Chain registry and runtime settings.

The registry is the single source of truth for per-chain constants, and it comes
in two flavours selected by ``PAYMENTS_NETWORK``:

* ``mainnet`` — real money.
* ``testnet`` — worthless tokens on a public test chain, for exercising the whole
  pipeline before real money is involved.

Three constants are load-bearing and easy to get wrong:

* ``decimals`` — USDT is 6 decimals on Ethereum/Polygon/Tron but **18** on BSC.
  Getting this wrong misprices every invoice by 12 orders of magnitude.
* ``contract`` — the canonical token contract. Anything else arriving at an
  invoice address is not your money and must never be credited.
* ``network`` — the token contract differs per network, so the *invoice* records
  the network it was created on. Resolving a spec from current settings alone
  would let a config change silently re-point a live invoice at a worthless test
  token. See ``spec_for`` and ``Invoice.network``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ChainKind = Literal["evm", "tron"]
AddressStrategy = Literal["fresh", "pool"]
Network = Literal["mainnet", "testnet"]


@dataclass(frozen=True, slots=True)
class ChainSpec:
    """Immutable per-chain constants for one network."""

    key: str
    kind: ChainKind
    coin_index: int
    decimals: int
    contract: str
    confirmations: int
    address_strategy: AddressStrategy
    native_symbol: str
    label: str
    asset: str = "USDT"
    network: Network = "mainnet"
    # Widest eth_getLogs range the default endpoint accepts. Public endpoints
    # differ by orders of magnitude here (one advertises 50 blocks), and a
    # width that is merely slow on one chain is rejected outright on another.
    # Unused for Tron, which pages an address feed instead of scanning ranges.
    max_block_range: int = 1000
    # EIP-155 chain id, used to prove an endpoint is the network you think it
    # is. ``None`` for Tron, which has no equivalent.
    chain_id: int | None = None

    @property
    def atom_scale(self) -> int:
        return 10**self.decimals

    @property
    def has_contract(self) -> bool:
        """False when the token address must be supplied by configuration."""
        return bool(self.contract)


MAINNET_CHAINS: dict[str, ChainSpec] = {
    # TRC20. 19 confirmations (~1 min at 3s blocks) is the exchange norm.
    # Addresses must be activated before they can *send*; hence a pre-activated
    # pool rather than fresh derivation per invoice.
    "tron": ChainSpec(
        key="tron",
        kind="tron",
        coin_index=195,
        decimals=6,
        contract="TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
        confirmations=19,
        address_strategy="pool",
        native_symbol="TRX",
        label="Tron (TRC20)",
    ),
    # BEP20 USDT is 18 decimals — the classic footgun.
    # BSC's default endpoint caps a query by *result count* (20000), not by
    # block count, so a catch-up scan can be refused even at a modest width.
    # The adapter narrows on that error; 1000 is the width the endpoint accepts
    # for a normally filtered query, measured rather than guessed.
    "bsc": ChainSpec(
        key="bsc",
        kind="evm",
        coin_index=60,
        decimals=18,
        contract="0x55d398326f99059fF775485246999027B3197955",
        confirmations=25,
        address_strategy="fresh",
        native_symbol="BNB",
        label="BNB Smart Chain (BEP20)",
        max_block_range=1000,
        chain_id=56,
    ),
    "polygon": ChainSpec(
        key="polygon",
        kind="evm",
        coin_index=60,
        decimals=6,
        contract="0xc2132D05D31c914a87C6611C10748AEb04B58e8F",
        confirmations=64,
        address_strategy="fresh",
        native_symbol="POL",
        label="Polygon (ERC20)",
        max_block_range=3000,
        chain_id=137,
    ),
    # Mainnet gas makes small tickets uneconomic for the payer. Keep it off
    # unless someone actually needs it.
    "ethereum": ChainSpec(
        key="ethereum",
        kind="evm",
        coin_index=60,
        decimals=6,
        contract="0xdAC17F958D2ee523a2206206994597C13D831ec7",
        confirmations=12,
        address_strategy="fresh",
        native_symbol="ETH",
        label="Ethereum (ERC20)",
        max_block_range=2000,
        chain_id=1,
    ),
}

# Testnets. Decimals and confirmation counts deliberately match mainnet, so the
# testnet rung exercises the same arithmetic and the same confirmation path —
# a testnet that needs fewer confirmations would hide a timing bug.
#
# Tron Nile and BSC testnet both have a canonical test USDT (verified live: 6 and
# 18 decimals respectively). Sepolia and Amoy have none, so ``contract`` is empty
# and must be supplied — deploy a throwaway ERC20 with ``decimals() == 6`` and an
# open mint. That is also the only way to mint an exact invoice amount, including
# deliberate under- and overpayments.
TESTNET_CHAINS: dict[str, ChainSpec] = {
    "tron": ChainSpec(
        key="tron",
        kind="tron",
        coin_index=195,
        decimals=6,
        contract="TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf",
        confirmations=19,
        address_strategy="pool",
        native_symbol="TRX",
        label="Tron Nile (TRC20 test)",
        network="testnet",
    ),
    "bsc": ChainSpec(
        key="bsc",
        kind="evm",
        coin_index=60,
        decimals=18,
        contract="0x337610d27c682E347C9cD60BD4b3b107C9d34dDd",
        confirmations=25,
        address_strategy="fresh",
        native_symbol="tBNB",
        label="BSC testnet (BEP20 test)",
        network="testnet",
        max_block_range=1000,
        chain_id=97,
    ),
    "polygon": ChainSpec(
        key="polygon",
        kind="evm",
        coin_index=60,
        decimals=6,
        # No canonical USDT on Amoy. Deploy one and set PAYMENTS_CONTRACT_POLYGON.
        contract="",
        confirmations=64,
        address_strategy="fresh",
        native_symbol="POL",
        label="Polygon Amoy (test)",
        network="testnet",
        max_block_range=3000,
        chain_id=80002,
    ),
    "ethereum": ChainSpec(
        key="ethereum",
        kind="evm",
        coin_index=60,
        decimals=6,
        # No canonical USDT on Sepolia. Deploy one and set PAYMENTS_CONTRACT_ETHEREUM.
        contract="",
        confirmations=12,
        address_strategy="fresh",
        native_symbol="ETH",
        label="Ethereum Sepolia (test)",
        network="testnet",
        max_block_range=2000,
        chain_id=11155111,
    ),
}

NETWORKS: dict[str, dict[str, ChainSpec]] = {
    "mainnet": MAINNET_CHAINS,
    "testnet": TESTNET_CHAINS,
}

# Default endpoints per network. Only used when the corresponding
# ``PAYMENTS_RPC_*`` / ``PAYMENTS_TRONGRID`` is unset, so an operator with a
# private node still wins. Chosen by probing eth_getLogs with the real contract
# filter, not by reputation: bsc-dataseed.binance.org answers -32005 "limit
# exceeded" for every range and polygon-rpc.com answers 403 "tenant disabled".
_DEFAULT_RPC: dict[str, dict[str, str]] = {
    "mainnet": {
        "bsc": "https://bsc-rpc.publicnode.com",
        "polygon": "https://polygon-bor-rpc.publicnode.com",
        "ethereum": "https://ethereum-rpc.publicnode.com",
        "tron": "https://api.trongrid.io",
        "tronscan": "https://apilist.tronscanapi.com",
    },
    "testnet": {
        "bsc": "https://bsc-testnet-rpc.publicnode.com",
        "polygon": "https://polygon-amoy-bor-rpc.publicnode.com",
        "ethereum": "https://ethereum-sepolia-rpc.publicnode.com",
        "tron": "https://nile.trongrid.io",
        "tronscan": "https://nileapi.tronscan.org",
    },
}

# Backwards-compatible alias. Anything that must respect the configured network
# should ask ``Settings.spec_for`` instead — this is mainnet, always.
CHAINS = MAINNET_CHAINS


def chains_for(network: str) -> dict[str, ChainSpec]:
    try:
        return NETWORKS[network]
    except KeyError:
        raise ValueError(
            f"unknown network {network!r}; expected one of {sorted(NETWORKS)}"
        ) from None


def spec_for(chain_key: str, network: str = "mainnet") -> ChainSpec:
    """Registry lookup scoped to a network.

    Callers that have an invoice should pass ``invoice.network``, not the current
    settings: a network switch must not re-point an existing invoice at another
    network's token contract.
    """
    registry = chains_for(network)
    try:
        return registry[chain_key]
    except KeyError:
        raise ValueError(f"unknown chain {chain_key!r} on {network}") from None


class Settings(BaseSettings):
    """Runtime configuration. Secrets live in env / .env, never in the repo."""

    model_config = SettingsConfigDict(
        env_prefix="PAYMENTS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    db_url: str = "sqlite:///./payments.db"

    # mainnet | testnet. Selects the whole per-chain registry, not just endpoints.
    network: Network = "mainnet"

    # Watch-only public keys (account level, m/44'/coin'/0').
    evm_xpub_bsc: str | None = None
    evm_xpub_polygon: str | None = None
    evm_xpub_ethereum: str | None = None
    tron_xpub: str | None = None

    # Signing keys — sweeper host only.
    evm_xprv_bsc: str | None = None
    evm_xprv_polygon: str | None = None
    tron_xprv: str | None = None

    # Endpoint overrides. Unset means "use the default for this network".
    rpc_bsc: str | None = None
    rpc_polygon: str | None = None
    rpc_ethereum: str | None = None
    trongrid: str | None = None
    trongrid_api_key: str | None = None
    tronscan: str | None = None
    # Tronscan rate-limits anonymous callers hard (observed: HTTP 429
    # "allowed_rps(3)" with a ~2 minute suspension). The adapter makes one feed
    # request per address per page, so a pool of addresses trips it quickly.
    tronscan_api_key: str | None = None

    # Token contract overrides. Required on testnets with no canonical USDT
    # (Sepolia, Amoy); also the seam for a re-deployed or non-standard token.
    contract_tron: str | None = None
    contract_bsc: str | None = None
    contract_polygon: str | None = None
    contract_ethereum: str | None = None

    invoice_ttl_seconds: int = 1800
    grace_seconds: int = 3600
    underpay_tolerance_bps: int = 50
    overpay_tolerance_bps: int = 200

    sweep_threshold_atoms: int = 100_000_000  # 100 USDT at 6 decimals
    gas_tank_alert_atoms: int = 50_000_000_000_000_000
    min_credit_atoms: int = 1_000_000  # 1 USDT at 6 decimals; below = dust

    poll_interval_seconds: int = 15
    # Override the per-chain default from the registry. Leave unset unless an
    # endpoint needs something narrower: one global width is wrong for every
    # chain but one.
    evm_max_block_range: int | None = None
    reorg_check_depth: int = 64

    log_level: str = "INFO"

    @field_validator("db_url")
    @classmethod
    def _require_db_url(cls, v: str) -> str:
        if not v:
            raise ValueError("db_url must be set")
        return v

    # -- registry ----------------------------------------------------------
    def chains(self) -> dict[str, ChainSpec]:
        """The registry for the configured network."""
        return chains_for(self.network)

    def spec_for(self, chain_key: str) -> ChainSpec:
        """The chain's spec on the configured network, with contract overrides."""
        spec = spec_for(chain_key, self.network)
        override = getattr(self, f"contract_{chain_key}", None)
        return replace(spec, contract=override) if override else spec

    def is_testnet(self) -> bool:
        return self.network == "testnet"

    # -- keys --------------------------------------------------------------
    def xpub_for(self, chain_key: str) -> str | None:
        spec = self.spec_for(chain_key)
        if spec.kind == "tron":
            return self.tron_xpub
        return getattr(self, f"evm_xpub_{chain_key}", None)

    def xprv_for(self, chain_key: str) -> str | None:
        spec = self.spec_for(chain_key)
        if spec.kind == "tron":
            return self.tron_xprv
        return getattr(self, f"evm_xprv_{chain_key}", None)

    # -- endpoints ---------------------------------------------------------
    def tronscan_for(self, chain_key: str) -> str:
        """Transfer-feed base URL. Only Tron has a separate feed host."""
        return self.tronscan or _DEFAULT_RPC[self.network]["tronscan"]

    def rpc_for(self, chain_key: str) -> str:
        spec = self.spec_for(chain_key)
        if spec.kind == "tron":
            return self.trongrid or _DEFAULT_RPC[self.network]["tron"]
        override = getattr(self, f"rpc_{chain_key}", None)
        return override or _DEFAULT_RPC[self.network][chain_key]

    def enabled_chains(self) -> list[str]:
        return [k for k in self.chains() if self.xpub_for(k)]

    def missing_contracts(self) -> list[str]:
        """Enabled chains whose token contract must be supplied explicitly.

        A testnet with no canonical USDT cannot be scanned without one, and an
        empty contract would make every transfer a look-alike. Fail loudly
        instead of silently watching nothing.
        """
        return [k for k in self.enabled_chains() if not self.spec_for(k).has_contract]


def get_settings(**overrides: Any) -> Settings:
    return Settings(**overrides)


__all__ = [
    "CHAINS",
    "MAINNET_CHAINS",
    "NETWORKS",
    "TESTNET_CHAINS",
    "ChainSpec",
    "Network",
    "Settings",
    "chains_for",
    "get_settings",
    "spec_for",
]
