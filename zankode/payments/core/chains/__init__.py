"""Chain adapter factory."""

from __future__ import annotations

from ..config import ChainSpec, Settings
from .base import ChainAdapter, ChainError, Transfer
from .evm import EvmAdapter
from .tron import TronAdapter


def build_adapter(
    chain_key: str,
    settings: Settings,
    *,
    max_block_range: int | None = None,
    transport: object | None = None,
) -> ChainAdapter:
    if chain_key not in settings.chains():
        raise ChainError(f"unknown chain {chain_key!r} on {settings.network}")
    spec: ChainSpec = settings.spec_for(chain_key)
    if not spec.has_contract:
        # An empty contract matches no transfer, so the watcher would scan
        # forever and settle nothing — silently.
        raise ChainError(
            f"{chain_key}: no token contract for {settings.network}; "
            f"set PAYMENTS_CONTRACT_{chain_key.upper()}"
        )
    rpc = settings.rpc_for(chain_key)

    if spec.kind == "tron":
        return TronAdapter(
            spec,
            rpc,
            settings.trongrid_api_key,
            transport=transport,  # type: ignore[arg-type]
            api_base=settings.tronscan_for(chain_key),
            api_key_feed=settings.tronscan_api_key,
        )
    # Explicit argument > settings override > the chain's registry default.
    return EvmAdapter(
        spec,
        rpc,
        None,
        max_block_range=max_block_range or settings.evm_max_block_range,
        transport=transport,  # type: ignore[arg-type]
    )


__all__ = ["ChainAdapter", "ChainError", "Transfer", "build_adapter"]
