# -*- coding: utf-8 -*-
"""Create the watch-only xpub the bot needs, and keep the seed off the server.

Run this **on your own machine, offline**, never on the bot host and never over
a chat. It prints only the public values the bot needs (``PAYMENTS_TRON_XPUB``
and ``PAYMENTS_EVM_XPUB_*``) and writes the 24-word seed to a file you keep.

The derivation itself lives in ``payments_core.keys`` — the same package that does
the invoice work — so there is exactly one implementation of "seed phrase to
account xpub", and it is the one covered by upstream tests. This script only adds
the file handling and the operator-facing output.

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

from payments_core import account_path, seed_fingerprint, xpubs_from_mnemonic
from payments_core.config import CHAINS
from payments_core.derivation import derive_address

# Which env var each chain's xpub belongs in, and how to label it.
ENV_NAMES = {
    "tron": "PAYMENTS_TRON_XPUB",
    "bsc": "PAYMENTS_EVM_XPUB_BSC",
    "polygon": "PAYMENTS_EVM_XPUB_POLYGON",
    "ethereum": "PAYMENTS_EVM_XPUB_ETHEREUM",
}
LABELS = {
    "tron": "Tron (TRC20)",
    "bsc": "BNB Smart Chain (BEP20)",
    "polygon": "Polygon",
    "ethereum": "Ethereum",
}

WORDS = {12, 15, 18, 21, 24}


def read_mnemonic(path: Path) -> str:
    words = " ".join(path.read_text(encoding="utf-8").split())
    if not words:
        raise SystemExit(f"{path} is empty")
    if len(words.split()) not in WORDS:
        raise SystemExit(f"{path} does not look like a BIP39 mnemonic (word count)")
    return words


def write_seed(path: Path, mnemonic: str) -> None:
    """Create the seed file exclusively, owner-readable only."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(mnemonic.strip() + "\n")


def generate_mnemonic() -> str:
    from bip_utils import Bip39MnemonicGenerator, Bip39WordsNum

    # FromWordsNumber() returns a Bip39Mnemonic object, not a str; the file is
    # only created once a real string exists, so a failure cannot leave an empty
    # seed file behind that looks like a usable backup.
    return str(Bip39MnemonicGenerator().FromWordsNumber(Bip39WordsNum.WORDS_NUM_24))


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
        mnemonic = generate_mnemonic()
        write_seed(out, mnemonic)
        print(f"seed written to {out} (mode 600) — back it up offline, never share it")
    else:
        path = args.from_file.expanduser()
        if not path.exists():
            print(f"no such file: {path}", file=sys.stderr)
            return 2
        mnemonic = read_mnemonic(path)
        print(f"using the existing seed in {path}")

    # A short non-reversible fingerprint: enough to tell two seeds apart in a
    # note, useless to anyone who wants to spend from it.
    print(f"seed fingerprint: {seed_fingerprint(mnemonic)}")

    xpubs = xpubs_from_mnemonic(mnemonic)

    print()
    print("Paste these into the bot's environment (.env / Dokploy env vars).")
    print("They are public keys: they cannot spend, only receive.")
    print()
    for chain in CHAINS:
        xpub = xpubs.get(chain)
        if not xpub:
            continue
        print(f"# {LABELS.get(chain, chain)}  ({account_path(chain)})")
        print(f"{ENV_NAMES.get(chain, chain.upper())}={xpub}")
        print()

    if args.addresses > 0:
        print("First deposit addresses (the Tron ones are the pool to pre-fund):")
        for chain in ("tron", "bsc"):
            xpub = xpubs.get(chain)
            if not xpub:
                continue
            print(f"  {LABELS.get(chain, chain)}:")
            for index in range(args.addresses):
                print(f"    [{index}] {derive_address(xpub, chain, index)}")
        print()

    print("Next: fund each Tron address with ~1.5 TRX (a Tron address cannot send")
    print("until it is activated), then seed the same count in the panel. BEP20")
    print("addresses need nothing up front — they only need BNB to withdraw.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
