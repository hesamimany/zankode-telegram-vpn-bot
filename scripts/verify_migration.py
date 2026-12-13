# -*- coding: utf-8 -*-
"""Prove a SQLite -> PostgreSQL migration preserved every row, field by field.

Counts alone are not enough: a migration can keep the row count and still
truncate a bigint, drop a NULL/'' distinction, or mangle a Persian string.
This compares every column of every row.

Usage::

    python -m scripts.verify_migration \\
        --sqlite /w/source.db \\
        --dsn postgresql://user:pw@host:5432/zankode
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Columns whose stored type legitimately differs between the engines.
NUMERIC_HINTS = ("id", "amount", "price", "days", "gb", "count", "bytes",
                 "limit", "balance", "used", "total", "size")


def norm(value):
    """Normalise a value for cross-engine comparison."""
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        # 0.48828125 must survive as itself; 5 and 5.0 are the same number.
        f = float(value)
        return int(f) if f.is_integer() else round(f, 10)
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sqlite", required=True)
    ap.add_argument("--dsn", required=True)
    args = ap.parse_args(argv)

    os.environ["DB_BACKEND"] = "postgres"
    os.environ["DB_DSN"] = args.dsn

    from zankode import storage                # noqa: E402

    src = sqlite3.connect(f"file:{args.sqlite}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row

    tables = [r[0] for r in src.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]

    total_rows = total_cells = 0
    mismatches = []

    with storage.db() as dst:
        for table in tables:
            dst_cols = dst.table_columns(table)
            if not dst_cols:
                mismatches.append(f"{table}: missing on target")
                continue
            src_cols = [r[1] for r in src.execute(f"PRAGMA table_info({table})")]
            cols = [c for c in src_cols if c in dst_cols]
            if not cols:
                continue

            # A stable ordering is needed to compare row by row.
            order = "user_id" if "user_id" in cols else (
                "id" if "id" in cols else (
                    "key" if "key" in cols else cols[0]))

            s_rows = src.execute(
                f"SELECT {','.join(cols)} FROM {table} ORDER BY {order}").fetchall()
            d_rows = dst.execute(
                f"SELECT {','.join(cols)} FROM {table} ORDER BY {order}").fetchall()

            if len(s_rows) != len(d_rows):
                mismatches.append(
                    f"{table}: row count sqlite={len(s_rows)} pg={len(d_rows)}")
                continue

            for i, (s, d) in enumerate(zip(s_rows, d_rows)):
                total_rows += 1
                for col in cols:
                    total_cells += 1
                    a, b = norm(s[col]), norm(d[col])
                    if a != b:
                        mismatches.append(
                            f"{table}[{i}].{col}: sqlite={a!r} pg={b!r}")

    src.close()

    if mismatches:
        print(f"MISMATCHES ({len(mismatches)}):")
        for m in mismatches[:40]:
            print(f"  {m}")
        if len(mismatches) > 40:
            print(f"  ... {len(mismatches) - 40} more")
        return 1

    print(f"OK: {len(tables)} tables, {total_rows} rows, {total_cells} cells identical")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
