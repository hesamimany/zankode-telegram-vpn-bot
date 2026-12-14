# -*- coding: utf-8 -*-
"""Create the watch-only xpub the bot needs, and keep the seed off the server.

Run this **on your own machine, offline**, never on the bot host and never over
a chat. It prints only the two public values the bot needs (``PAYMENTS_TRON_XPUB``
and ``PAYMENTS_EVM_XPUB_*``) and writes the 24-word seed to a file you keep.

Why this shape:

* The bot and the watcher derive every deposit address from the **account-level
  xpub** (m/44'/195'/0' for Tron, m/44'/60'/0' for EVM). An xpub cannot spend a
  single atom, so handing it over is safe.
* The seed (the thing that *can* spend) never leaves your machine. It is needed
  later by a sweeper on a separate host, so keep the file somewhere durable and
  offline.
* Use a **dedicated** seed for this shop. Reusing your personal wallet's seed
  puts every address you own behind a bot bug.

Usage::

    python -m scripts.crypto_wallet_setup --out ~/zankode-seed.txt
    python -m scripts.crypto_wallet_setup --out ~/zankode-seed.txt --addresses 5

    # or reuse a seed you already have (it is never printed):
    python -m scripts.crypto_wallet_setup --from-file ~/zankode-seed.txt --addresses 5

Refuses to overwrite an existing seed file: a second run that silently replaced
the seed would orphan every address already funded.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from bip_utils import (
    Bip39MnemonicGenerator,
    Bip39SeedGenerator,
    Bip39WordsNum,
    Bip44,
    Bip44Changes,
    Bip44Coins,
)

# (label, coin, env var the value belongs to)
CHAINS: tuple[tuple[str, Bip44Coins, str], ...] = (
    ("Tron (TRC20)", Bip44Coins.TRON, "PAYMENTS_TRON_XPUB"),
    ("EVM (BSC/Polygon/Ethereum)", Bip44Coins.ETHEREUM, "PAYMENTS_EVM_XPUB_BSC"),
)


def read_mnemonic(path: Path) -> str:
    words = " ".join(path.read_text(encoding="utf-8").split())
    if not words:
        raise SystemExit(f"{path} is empty")
    if len(words.split()) not in {12, 15, 18, 21, 24}:
        raise SystemExit(f"{path} does not look like a BIP39 mnemonic (word count)")
    return words


def write_seed(path: Path, mnemonic: str) -> None:
    """Create the seed file exclusively, owner-readable only."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(mnemonic.strip() + "\n")


def account(mnemonic: str, coin: Bip44Coins) -> Bip44:
    """The account node at m/44'/<coin>'/0'.

    ``Change()`` at master depth raises ``Bip44DepthError``, so the account node
    is built explicitly instead of going through the master key.
    """
    seed = Bip39SeedGenerator(mnemonic).Generate()
    return Bip44.FromSeed(seed, coin).Purpose().Coin().Account(0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--out", type=Path, help="write a NEW seed to this file")
    source.add_argument("--from-file", type=Path, help="reuse an existing seed file")
    parser.add_argument(
        "--addresses", type=int, default=0,
        help="also print the first N deposit addresses per chain (for funding)",
    )
    args = parser.parse_args(argv)

    if args.out:
        out = args.out.expanduser()
        if out.exists():
            print(
                f"refusing to overwrite {out}: replacing the seed would orphan every "
                "address already funded. Move it aside first if that is really what "
                "you want.",
                file=sys.stderr,
            )
            return 2
        out.parent.mkdir(parents=True, exist_ok=True)
        # FromWordsNumber() returns a Bip39Mnemonic object, not a str; the file is
        # only created once a real string exists, so a failure cannot leave an
        # empty seed file behind that looks like a usable backup.
        mnemonic = str(Bip39MnemonicGenerator().FromWordsNumber(Bip39WordsNum.WORDS_NUM_24))
        write_seed(out, mnemonic)
        print(f"seed written to {out} (mode 600) — back it up offline, never share it")
    else:
        path = args.from_file.expanduser()
        if not path.exists():
            print(f"no such file: {path}", file=sys.stderr)
            return 2
        mnemonic = read_mnemonic(path)
        print(f"using the existing seed in {path}")

    print()
    print("Paste these into the bot's environment (.env / Dokploy env vars).")
    print("They are public keys: they cannot spend, only receive.")
    print()
    for label, coin, env_name in CHAINS:
        node = account(mnemonic, coin)
        xpub = node.PublicKey().ToExtended()
        print(f"# {label}")
        print(f"{env_name}={xpub}")
        print()
        if args.addresses > 0:
            change = node.Change(Bip44Changes.CHAIN_EXT)
            for index in range(args.addresses):
                address = change.AddressIndex(index).PublicKey().ToAddress()
                print(f"  [{index}] {address}")
            print()

    print("Next: fund the Tron addresses above with ~1.5 TRX each (a Tron address")
    print("cannot send until it is activated), then seed the same count in the panel.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
