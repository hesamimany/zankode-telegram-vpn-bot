# -*- coding: utf-8 -*-
"""Manual backup delivery, extracted from the services monolith.

Scheduled/encrypted backups live in :mod:`zankode.features.backup`; this keeps
the original on-demand ``backup_db`` button and the Postgres CSV-zip dump.
"""

from __future__ import annotations

from ..config import *  # noqa: F401,F403
from ..utils import *  # noqa: F401,F403
from ..storage import *  # noqa: F401,F403
from ..payments import crypto as crypto_pay
from .. import storage as _storage

def _build_backup_file() -> tuple[str, str]:
    """Create the backup archive on disk (blocking; call via run_in_thread)."""
    if is_postgres():
        return _dump_postgres_backup()
    with tempfile.NamedTemporaryFile(
            prefix="shop_", suffix=".sqlite3", delete=False) as f:
        tmp_path = f.name
    src = sqlite3.connect(_storage.DB_PATH)
    dst = sqlite3.connect(tmp_path)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()
    filename = f"shop_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.sqlite3"
    return tmp_path, filename


async def backup_db(context, actor: Optional[int] = None):
    tmp_path = None
    try:
        # SQLite backup / pg_dump is blocking; keep the event loop responsive.
        tmp_path, filename = await run_in_thread(_build_backup_file)
        with open(tmp_path, "rb") as f:
            await context.bot.send_document(
                ADMIN_USER_ID, f,
                filename=filename,
                caption="💾 بکاپ دیتابیس",
                protect_content=PROTECT_CONTENT,
            )
        audit(actor, "backup")
    except Exception:
        log.exception("backup failed")
        await context.bot.send_message(ADMIN_USER_ID, "❌ بکاپ ناموفق بود.")
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _dump_postgres_backup() -> tuple[str, str]:
    """Dump every table to a zip of CSVs (restore with psql \\copy).

    PostgreSQL has no equivalent of sqlite3's backup API and pg_dump is not
    guaranteed to exist in this image, so the tables are streamed out with
    COPY. The archive keeps the table names, which is what a restore needs.
    """
    import zipfile

    from ..db import connect as _connect

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    fd, path = tempfile.mkstemp(prefix="shop_", suffix=".zip")
    os.close(fd)

    conn = _connect(_storage.DB_PATH)
    try:
        tables = conn.table_names()
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            for table in tables:
                rows = conn.execute(f"SELECT * FROM {table}").fetchall()
                # Always write the header, even with no rows: a backup that
                # silently omits empty tables is misleading on restore.
                cols = (list(rows[0].keys()) if rows
                        else list(conn.table_columns(table).keys()))
                if not cols:
                    continue
                lines = [",".join(cols)]
                for r in rows:
                    lines.append(",".join(
                        "" if r[c] is None else str(r[c]).replace(",", "\\,")
                        for c in cols))
                zf.writestr(f"{table}.csv", "\n".join(lines))
            # The crypto ledger is its own database on the same server. A backup
            # that skipped it would drop every invoice and address lease, and the
            # bot cannot rebuild either from the chain.
            try:
                ledger = crypto_pay.ledger_snapshot()
            except Exception as exc:          # ledger down must not hide the rest
                log.exception("could not include the crypto ledger in the backup")
                zf.writestr(
                    "payments/ERROR.txt",
                    "the crypto ledger was NOT included in this backup: "
                    f"{type(exc).__name__}\nsee the bot log for the reason; "
                    "this archive is therefore incomplete\n",
                )
                ledger = []
            for table, cols, rows in ledger:
                lines = [",".join(cols)]
                for r in rows:
                    lines.append(",".join(
                        "" if v is None else str(v).replace(",", "\\,") for v in r))
                zf.writestr(f"payments/{table}.csv", "\n".join(lines))
            zf.writestr(
                "README.txt",
                "Zankode PostgreSQL backup\n"
                f"created: {stamp}\n"
                "restore: psql \\copy <table> FROM '<table>.csv' CSV HEADER\n"
                "         (the payments/ folder restores into the crypto ledger "
                "database, 'payments' by default)\n",
            )
    finally:
        conn.close()
    return path, f"shop_backup_{stamp}.zip"
