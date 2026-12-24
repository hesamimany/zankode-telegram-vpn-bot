#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Verify and restore a Zankode backup.

Examples:
    python scripts/restore_backup.py --verify backups/shop_backup_....sqlite3
    BACKUP_PASSPHRASE=... python scripts/restore_backup.py \\
        --file backups/shop_backup_....sqlite3.enc --dst /tmp/restored.sqlite3
    python scripts/restore_backup.py --file ... --sha <hex> --dst /data/config_shop.db --force
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from zankode.features.backup import (  # noqa: E402
    BackupError, restore_backup_file, sha256_file, verify_file,
)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Verify/restore a Zankode backup")
    ap.add_argument("--file", required=True, help="backup path (.sqlite3 or .enc)")
    ap.add_argument("--dst", help="destination SQLite DB path for restore")
    ap.add_argument("--sha", default="", help="expected SHA-256 checksum")
    ap.add_argument("--verify", action="store_true", help="only verify checksum/existence")
    ap.add_argument("--force", action="store_true", help="overwrite existing destination")
    args = ap.parse_args(argv)

    path = Path(args.file)
    if not path.exists():
        print(f"missing: {path}", file=sys.stderr)
        return 2
    digest = sha256_file(path)
    if args.sha and digest.lower() != args.sha.lower():
        print(f"checksum mismatch: expected {args.sha}, got {digest}", file=sys.stderr)
        return 1
    print(f"sha256: {digest}")
    if args.verify:
        ok = verify_file(path, args.sha)
        print("verified" if ok else "verification failed")
        return 0 if ok else 1
    if not args.dst:
        print("--dst is required unless --verify is used", file=sys.stderr)
        return 2
    dst = Path(args.dst)
    if dst.exists() and not args.force:
        print(f"destination exists; pass --force to overwrite: {dst}", file=sys.stderr)
        return 1
    try:
        out = restore_backup_file(
            path, dst,
            passphrase=os.getenv("BACKUP_PASSPHRASE", "").strip(),
            expected_sha=args.sha,
        )
    except BackupError as exc:
        print(f"restore failed: {exc}", file=sys.stderr)
        return 1
    print(f"restored into {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
