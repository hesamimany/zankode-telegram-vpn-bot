"""Payments core: self-custodial crypto invoicing for Telegram bots.

VENDORED, not forked. This package is a verbatim copy of the upstream
``payments-core`` project (``src/payments_core``) and is imported here as
``zankode.payments.core``. Every module keeps its original relative imports, so
syncing a new upstream release is a directory copy:

    rsync -a --exclude __pycache__ \\
        ../payments-core/src/payments_core/ zankode/payments/core/

Do not edit these files in place — a local fix here is lost on the next sync and
diverges from the tests upstream keeps. Bot-specific glue lives one level up in
``zankode/payments/cards.py`` and ``zankode/payments/crypto.py``. This docstring
is the only intentional difference from upstream; keep it when re-syncing.
"""

from __future__ import annotations

__version__ = "0.1.0"

from .config import CHAINS, ChainSpec, Settings, get_settings
from .money import AmountError, atoms_to_decimal, decimal_to_atoms, format_amount

__all__ = [
    "CHAINS",
    "AmountError",
    "ChainSpec",
    "Settings",
    "__version__",
    "atoms_to_decimal",
    "decimal_to_atoms",
    "format_amount",
    "get_settings",
]
