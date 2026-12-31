# -*- coding: utf-8 -*-
"""Monthly restore drill: prove the newest backup still restores.

A backup that has never been restored is a hope, not a backup. Once a month this
pass takes the newest archive, restores it into a scratch SQLite file next to the
database, verifies the checksum and counts the core tables, then deletes the
scratch copy and tells the owner the result. It never touches the live database.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Optional

from ..config import *  # noqa: F401,F403
from ..storage import setting, set_setting
from ..utils import iran_now

CORE_TABLES = ("users", "orders", "settings", "xui_services")
SETTING_LAST_MONTH = "restore_drill_last_month"


def latest_archive() -> Optional[Path]:
    """Newest backup file in the backup directory (".enc" included)."""
    try:
        from .backup import backup_dir

        candidates = [
            p for p in backup_dir().iterdir()
            if p.is_file() and (p.name.endswith(".sqlite3") or p.name.endswith(".enc"))
        ]
    except Exception:
        return None
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)


def row_counts(path: str | Path) -> dict[str, int]:
    """Row count per core table in a SQLite file (missing tables → -1)."""
    out: dict[str, int] = {}
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        for table in CORE_TABLES:
            try:
                out[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            except Exception:
                out[table] = -1
    finally:
        conn.close()
    return out


def live_counts() -> dict[str, int]:
    from ..storage import db

    out: dict[str, int] = {}
    try:
        with db() as c:
            for table in CORE_TABLES:
                try:
                    row = c.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()
                    out[table] = int(row["n"] or 0)
                except Exception:
                    out[table] = -1
    except Exception:
        pass
    return out


def drill_once(archive: Optional[Path] = None) -> dict[str, Any]:
    """Restore the newest archive into a scratch file and verify it.

    Returns ``{"ok": bool, "reason": str, "archive": str, "restored": {...},
    "live": {...}}``. Never raises.
    """
    from .backup import restore_backup_file

    src = archive or latest_archive()
    if src is None or not Path(src).exists():
        return {"ok": False, "reason": "no-archive", "archive": "", "restored": {}, "live": {}}
    try:
        from .backup import backup_dir

        scratch = backup_dir() / ".restore_drill_tmp.sqlite3"
        if scratch.exists():
            scratch.unlink()
    except Exception:
        return {"ok": False, "reason": "scratch-unavailable", "archive": str(src),
                "restored": {}, "live": {}}
    try:
        import os

        restore_backup_file(src, scratch, passphrase=os.getenv("BACKUP_PASSPHRASE", "").strip())
    except Exception as exc:
        return {"ok": False, "reason": f"restore-failed: {exc}", "archive": str(src),
                "restored": {}, "live": {}}
    try:
        restored = row_counts(scratch)
    except Exception as exc:
        return {"ok": False, "reason": f"unreadable: {exc}", "archive": str(src),
                "restored": {}, "live": {}}
    finally:
        for suffix in ("", "-wal", "-shm"):
            try:
                Path(str(scratch) + suffix).unlink()
            except OSError:
                pass
    missing = [t for t, n in restored.items() if n < 0]
    ok = not missing and restored.get("users", 0) >= 0
    return {
        "ok": ok,
        "reason": "" if ok else f"missing-tables: {','.join(missing)}",
        "archive": str(src),
        "restored": restored,
        "live": live_counts(),
    }


def drill_text(report: dict[str, Any]) -> str:
    """Owner-facing summary of one drill."""
    if not report.get("ok"):
        return (
            "🧪 <b>تمرین بازیابی بکاپ ناموفق بود</b>\n\n"
            f"📄 آرشیو: <code>{str(report.get('archive') or '—')}</code>\n"
            f"⛔ دلیل: {str(report.get('reason') or 'نامشخص')}\n\n"
            "بکاپ‌ها را بررسی کن پیش از آنکه به آن‌ها نیاز واقعی پیدا کنی."
        )
    restored = report.get("restored") or {}
    live = report.get("live") or {}
    lines = ["🧪 <b>تمرین بازیابی بکاپ موفق بود</b>", ""]
    lines.append(f"📄 آرشیو: <code>{str(report.get('archive') or '—')}</code>")
    lines.append("")
    for table in CORE_TABLES:
        lines.append(
            f"• {table}: بازیابی‌شده <b>{restored.get(table, -1)}</b>"
            f" • فعلی <b>{live.get(table, '—')}</b>"
        )
    return "\n".join(lines)


async def process_restore_drill(bot, *, now_dt=None, archive: Optional[Path] = None) -> dict[str, Any]:
    """Run the drill at most once per month and tell the owner the result."""
    try:
        from ..config import ADMIN_USER_ID, premium_html

        n = now_dt or iran_now()
        month = n.strftime("%Y-%m")
        if archive is None and str(setting(SETTING_LAST_MONTH, "") or "") == month:
            return {"ok": True, "reason": "already-done", "archive": "", "restored": {}, "live": {}}
        report = drill_once(archive)
        if archive is None:
            set_setting(SETTING_LAST_MONTH, month)
        if ADMIN_USER_ID:
            try:
                await bot.send_message(
                    ADMIN_USER_ID, premium_html(drill_text(report)), parse_mode="HTML"
                )
            except Exception:
                pass
        return report
    except Exception:
        return {"ok": False, "reason": "internal-error", "archive": "", "restored": {}, "live": {}}
