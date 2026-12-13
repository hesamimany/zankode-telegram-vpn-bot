# -*- coding: utf-8 -*-
"""Copy a Zankode SQLite database into PostgreSQL.

The schema is created by ``storage.init_db()`` (the same code the bot runs), so
the target always matches what the application expects. Rows are then copied
table by table in foreign-key order, identity sequences are advanced past the
copied ids, and every table's row count is compared on both sides.

Usage::

    python -m scripts.migrate_sqlite_to_postgres \\
        --sqlite /data/config_shop.db \\
        --dsn postgresql://user:pw@host:5432/zankode

The SQLite file is only ever read. Nothing is written back to it, so the old
database stays a valid rollback target.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

# Make `zankode` importable when run as a script from the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def sqlite_tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [r[0] for r in rows]


def sqlite_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def foreign_keys(conn: sqlite3.Connection, table: str) -> set[str]:
    """Parent tables referenced by `table` (SQLite FK metadata)."""
    try:
        rows = conn.execute(f"PRAGMA foreign_key_list({table})").fetchall()
    except sqlite3.Error:
        return set()
    return {r[2] for r in rows if r[2] and r[2] != table}


def dependency_order(conn: sqlite3.Connection, tables: list[str]) -> list[str]:
    """Sort tables so every parent is copied before its children.

    Alphabetical order breaks on coupon_uses -> coupons. Cycles are tolerated:
    the remaining tables keep their original order, and any FK failure then
    reports the real table instead of failing on an unrelated one.
    """
    deps = {t: foreign_keys(conn, t) & set(tables) for t in tables}
    ordered, placed = [], set()
    remaining = list(tables)
    while remaining:
        ready = [t for t in remaining if deps[t] <= placed]
        if not ready:                     # cycle: take the rest as-is
            ordered.extend(remaining)
            break
        for t in ready:
            ordered.append(t)
            placed.add(t)
        remaining = [t for t in remaining if t not in placed]
    return ordered


def count_sqlite(conn: sqlite3.Connection, table: str) -> int:
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    except sqlite3.Error:
        return -1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sqlite", required=True, help="path to config_shop.db")
    ap.add_argument("--dsn", required=True, help="postgresql:// DSN")
    ap.add_argument("--dry-run", action="store_true",
                    help="report what would be copied, change nothing")
    ap.add_argument("--force", action="store_true",
                    help="copy even when the target already has rows")
    args = ap.parse_args(argv)

    src_path = Path(args.sqlite)
    if not src_path.exists():
        print(f"error: {src_path} not found", file=sys.stderr)
        return 2

    # Configure the backend layer before importing storage, because the module
    # reads these on first connection.
    os.environ["DB_BACKEND"] = "postgres"
    os.environ["DB_DSN"] = args.dsn

    from zankode import db as dbmod            # noqa: E402
    from zankode import storage                # noqa: E402

    src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row

    tables = dependency_order(src, sqlite_tables(src))
    print(f"source: {src_path} ({len(tables)} tables, FK-ordered)")

    if args.dry_run:
        for t in tables:
            cols = sqlite_columns(src, t)
            print(f"  {t:32} {count_sqlite(src, t):6} rows  {len(cols)} cols")
        return 0

    print("creating schema on target ...")
    storage.init_db()

    with storage.db() as dst:
        existing = dst.table_columns("users")
        if not existing:
            print("error: target schema was not created", file=sys.stderr)
            return 3

        # Refuse to overwrite a database that already holds real users.
        users_now = dst.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        if users_now and not args.force:
            print(f"error: target already has {users_now} users; pass --force "
                  f"to import anyway", file=sys.stderr)
            return 4

        # init_db() seeds default settings and plans, so the target is never
        # truly empty. Clear it, otherwise the copied ids collide with the
        # seeded rows (duplicate key on plans_pkey).
        present = [t for t in tables if dst.table_columns(t)]
        if present:
            print(f"clearing {len(present)} seeded tables on target ...")
            dst.execute("TRUNCATE " + ", ".join(present) + " RESTART IDENTITY CASCADE")

        copied = {}
        for table in tables:
            src_cols = sqlite_columns(src, table)
            if not src_cols:
                continue
            dst_cols = dst.table_columns(table)
            if not dst_cols:
                print(f"  skip {table}: no such table on target")
                continue
            # Copy the intersection so a schema that gained or lost a column
            # still imports; anything dropped is reported.
            cols = [c for c in src_cols if c in dst_cols]
            missing = [c for c in src_cols if c not in dst_cols]
            if missing:
                print(f"  note {table}: dropping source-only columns {missing}")
            if not cols:
                continue

            rows = src.execute(
                f"SELECT {','.join(cols)} FROM {table}").fetchall()
            if not rows:
                copied[table] = 0
                continue

            placeholders = ",".join("?" for _ in cols)
            col_list = ",".join(cols)
            sql = f"INSERT INTO {table}({col_list}) VALUES({placeholders})"
            data = [tuple(r[c] for c in cols) for r in rows]
            dst.executemany(sql, data)
            copied[table] = len(data)
            print(f"  {table:32} {len(data):6} rows")

        # Identity columns start at 1; without this the next INSERT collides
        # with an imported primary key.
        print("advancing identity sequences ...")
        for table in tables:
            cols = dst.table_columns(table)
            for col, meta in cols.items():
                if meta.get("identity") or "nextval" in str(meta.get("default", "")):
                    try:
                        dst.execute(
                            f"SELECT setval(pg_get_serial_sequence('{table}','{col}'), "
                            f"COALESCE((SELECT MAX({col}) FROM {table}), 1))")
                    except Exception as exc:      # pragma: no cover
                        print(f"  warn {table}.{col}: {exc}")

    # ---- verification ----
    print("\nverifying ...")
    problems = []
    with storage.db() as dst:
        for table in tables:
            want = count_sqlite(src, table)
            if want < 0:
                continue
            try:
                got = dst.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
            except Exception as exc:
                problems.append(f"{table}: {exc}")
                continue
            if want != got:
                problems.append(f"{table}: sqlite={want} postgres={got}")

    src.close()

    if problems:
        print("MISMATCH:")
        for p in problems:
            print(f"  {p}")
        return 1

    total = sum(copied.values())
    print(f"OK: {len(copied)} tables, {total} rows copied, all counts match")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
