"""Address derivation from an account-level xpub.

Watch-only by construction: the bot and the watcher receive an xpub and can
derive every address they will ever need, but cannot spend a single atom. The
matching xprv exists only on the sweeper host.

Path layout follows BIP44 for the chain's coin type:
  EVM  : m/44'/60'/0'/0/<index>
  Tron : m/44'/195'/0'/0/<index>
"""

from __future__ import annotations

import functools

from bip_utils import Bip44, Bip44Changes, Bip44Coins

from .config import CHAINS


class DerivationError(ValueError):
    pass


@functools.lru_cache(maxsize=64)
def _account_key(xpub: str, chain_key: str) -> Bip44:
    spec = CHAINS[chain_key]
    coin = Bip44Coins.TRON if spec.kind == "tron" else Bip44Coins.ETHEREUM
    try:
        return Bip44.FromExtendedKey(xpub, coin)
    except Exception as exc:
        raise DerivationError(
            f"invalid {chain_key} xpub (must be the account-level extended public key "
            f"at m/44'/{spec.coin_index}'/0'): {exc}"
        ) from exc


def derive_address(xpub: str, chain_key: str, index: int) -> str:
    """Return the receive address at ``index`` without touching a private key."""
    if index < 0:
        raise DerivationError("derivation index must be non-negative")
    if chain_key not in CHAINS:
        raise DerivationError(f"unknown chain {chain_key!r}")
    account = _account_key(xpub, chain_key)
    return (
        account.Change(Bip44Changes.CHAIN_EXT).AddressIndex(index).PublicKey().ToAddress()
    )


def normalise_address(chain_key: str, address: str) -> str:
    """Canonical comparison form.

    EVM addresses are case-insensitive (the checksum is only a typo guard), so
    lower-case them. Tron's base58 form is case-sensitive — never touch it.
    """
    spec = CHAINS[chain_key]
    if spec.kind == "evm":
        return address.lower()
    return address


def addresses_match(chain_key: str, a: str, b: str) -> bool:
    return normalise_address(chain_key, a) == normalise_address(chain_key, b)


__all__ = [
    "DerivationError",
    "addresses_match",
    "derive_address",
    "normalise_address",
]
