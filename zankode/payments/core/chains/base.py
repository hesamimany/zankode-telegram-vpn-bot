"""Chain adapters: read-only views of the chain.

Adapters answer one question — "what token transfers landed on these addresses
in this block range" — and return normalised, chain-agnostic records. Everything
above this layer is chain-independent.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass

from ..config import ChainSpec


class ChainError(RuntimeError):
    """RPC/API failure. Never silently treated as 'no payments'."""


@dataclass(frozen=True, slots=True)
class Transfer:
    """A token transfer observed on chain, normalised across chains."""

    chain: str
    tx_id: str
    log_index: int
    from_address: str
    to_address: str
    amount_atoms: int
    block_number: int
    block_hash: str
    confirmations: int

    def as_key(self) -> tuple[str, str, int]:
        return (self.chain, self.tx_id, self.log_index)


class ChainAdapter(abc.ABC):
    """Read-only chain interface. No signing methods exist here by design."""

    def __init__(self, spec: ChainSpec, rpc_url: str, api_key: str | None = None) -> None:
        self.spec = spec
        self.rpc_url = rpc_url.rstrip("/")
        self.api_key = api_key

    @property
    def chain(self) -> str:
        return self.spec.key

    @abc.abstractmethod
    def latest_block(self) -> int:
        """Current chain head."""

    @abc.abstractmethod
    def fetch_transfers(
        self, addresses: list[str], from_block: int, to_block: int
    ) -> list[Transfer]:
        """All token transfers to ``addresses`` in ``(from_block, to_block]``.

        Must only return transfers of the canonical token contract in
        ``self.spec.contract``. Anything else is a different asset.
        """

    @abc.abstractmethod
    def native_balance(self, address: str) -> int:
        """Gas-tank balance in native atoms (wei / sun)."""

    def close(self) -> None:  # pragma: no cover - optional override
        return None

    @property
    def supports_reorg_check(self) -> bool:
        """Whether ``block_hash`` reflects a canonical, re-orgable block."""
        return False


__all__ = ["ChainAdapter", "ChainError", "Transfer"]
