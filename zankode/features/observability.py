# -*- coding: utf-8 -*-
"""Heartbeat, system-status snapshot and healthcheck helpers.

The bot has no HTTP port, so Dokploy cannot probe it with curl. Instead the
operations loop touches a small heartbeat file next to the database every pass;
``python -m zankode.health`` (used as the Docker HEALTHCHECK) fails when the
heartbeat is stale or the database is unreachable. The admin panel's
"🩺 وضعیت سیستم" screen renders the same facts for a human.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Optional

from ..config import *  # noqa: F401,F403
from ..storage import is_postgres, setting
from ..utils import esc, iran_now, jalali_date, now

_HEARTBEAT_FILE = ".zankode_heartbeat.json"
_HEARTBEAT_MAX_AGE = 2 * OPERATIONS_CHECK_SECONDS + 300

# Errors the bot handled (never crashed on) since boot, keyed by call site.
# C5.1 owner alerting and the /metrics endpoint read this instead of grepping
# logs: silence in `docker logs` is not the same as "no errors happened".
_ERROR_COUNTS: dict[str, int] = {}
_ERROR_TOTAL = 0


def record_error(exc: Optional[BaseException] = None, where: str = "") -> int:
    """Count one handled error; returns the new total since boot."""
    global _ERROR_TOTAL
    key = str(where or "").strip()
    if not key:
        key = type(exc).__name__ if exc is not None else "error"
    _ERROR_COUNTS[key] = _ERROR_COUNTS.get(key, 0) + 1
    _ERROR_TOTAL += 1
    return _ERROR_TOTAL


def error_counts() -> dict[str, int]:
    """Snapshot of handled-error counts (``{"total": n, "<where>": n2, …}``)."""
    out: dict[str, int] = {"total": _ERROR_TOTAL}
    out.update(dict(sorted(_ERROR_COUNTS.items(), key=lambda kv: (-kv[1], kv[0]))))
    return out


def reset_error_counts() -> None:
    """Test hook: clear the counter (production never resets before restart)."""
    global _ERROR_TOTAL
    _ERROR_COUNTS.clear()
    _ERROR_TOTAL = 0


def metrics_text() -> str:
    """Prometheus exposition text for the /metrics endpoint.

    Small on purpose: what an operator pages on — order funnel, revenue today,
    live services, handled errors, backup age and uptime. Read-only and cheap
    enough to scrape every 30 s.
    """
    from ..storage import COMPLETED, db

    lines: list[str] = []

    def metric(name: str, value, labels=None, help_text: str = "") -> None:
        if help_text:
            lines.append(f"# HELP {name} {help_text}")
            lines.append(f"# TYPE {name} gauge")
        if labels:
            label = ",".join(
                '{}="{}"'.format(k, str(v).replace('"', "")) for k, v in labels.items()
            )
            lines.append(f"{name}{{{label}}} {value}")
        else:
            lines.append(f"{name} {value}")

    try:
        with db() as c:
            rows = c.execute(
                "SELECT status, COUNT(*) AS n FROM orders GROUP BY status"
            ).fetchall()
            today = iran_now().strftime("%Y-%m-%d 00:00:00")
            revenue = c.execute(
                "SELECT COALESCE(SUM(final_amount),0) AS total FROM orders "
                "WHERE status=? AND created_at>=?",
                (COMPLETED, today),
            ).fetchone()
            active = c.execute(
                "SELECT COUNT(*) AS n FROM xui_services "
                "WHERE COALESCE(remote_status,'active') <> 'deleted'"
            ).fetchone()
    except Exception:
        rows, revenue, active = [], None, None

    lines.append("# HELP zankode_order_status_total Orders by status")
    lines.append("# TYPE zankode_order_status_total gauge")
    for row in rows:
        lines.append(
            'zankode_order_status_total{{status="{}"}} {}'.format(
                str(row["status"] or ""), int(row["n"] or 0)
            )
        )
    metric("zankode_revenue_today_toman", int(revenue["total"] or 0) if revenue else 0,
           help_text="Completed order revenue today (Toman)")
    metric("zankode_active_services", int(active["n"] or 0) if active else 0,
           help_text="Provisioned panel services not marked deleted")
    counts = error_counts()
    lines.append("# HELP zankode_errors_total Handled errors since boot")
    lines.append("# TYPE zankode_errors_total gauge")
    lines.append(f"zankode_errors_total {int(counts.get('total', 0))}")
    for where, n in counts.items():
        if where == "total":
            continue
        lines.append(f'zankode_errors_by_site_total{{site="{where}"}} {int(n)}')
    try:
        from .backup import latest_backup_run
        from ..utils import parse_db_dt

        last = latest_backup_run()
        created = parse_db_dt(str(last["created_at"])) if last else None
        age = max(0, int((iran_now() - created).total_seconds())) if created else -1
        metric("zankode_backup_age_seconds", age, help_text="Seconds since the last backup run (-1 = none)")
    except Exception:
        pass
    try:
        hb = heartbeat_age_seconds()
        metric("zankode_heartbeat_age_seconds", int(hb) if hb is not None else -1,
               help_text="Seconds since the operations loop last wrote a heartbeat")
    except Exception:
        pass
    return "\n".join(lines) + "\n"


def heartbeat_path() -> Path:
    from .. import storage as _storage
    return Path(getattr(_storage.DB_PATH, "parent", Path.cwd())) / _HEARTBEAT_FILE


def record_heartbeat(extra: Optional[dict[str, Any]] = None) -> None:
    payload = {
        "at": now(),
        "epoch": int(time.time()),
        "pid": os.getpid(),
    }
    if extra:
        payload.update(extra)
    try:
        path = heartbeat_path()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        log.warning("could not write heartbeat file", exc_info=True)


def read_heartbeat() -> Optional[dict[str, Any]]:
    try:
        return json.loads(heartbeat_path().read_text(encoding="utf-8"))
    except Exception:
        return None


def heartbeat_age_seconds() -> Optional[float]:
    data = read_heartbeat()
    if not data or not data.get("epoch"):
        return None
    try:
        return max(0.0, time.time() - float(data["epoch"]))
    except (TypeError, ValueError):
        return None


def health_snapshot() -> dict[str, Any]:
    """Facts for the admin status screen; every probe is guarded."""
    from ..storage import db
    from ..migrations import LATEST_VERSION, applied_versions, ensure_migration_table

    out: dict[str, Any] = {
        "now": now(),
        "backend": "postgres" if is_postgres() else "sqlite",
        "db_ok": False,
        "db_error": "",
        "migrations": [],
        "latest_migration": LATEST_VERSION,
        "users": 0,
        "orders": 0,
        "open_tickets": 0,
        "bot_started": setting("bot_started_at", ""),
    }
    try:
        with db() as c:
            c.execute("SELECT 1").fetchone()
            ensure_migration_table(c)
            out["migrations"] = sorted(applied_versions(c))
            for key, table in (("users", "users"), ("orders", "orders"), ("open_tickets", "tickets")):
                sql = f"SELECT COUNT(*) FROM {table}"
                if key == "open_tickets":
                    sql += " WHERE status='open'"
                out[key] = int(c.execute(sql).fetchone()[0] or 0)
        out["db_ok"] = True
    except Exception as exc:
        out["db_error"] = str(exc)[:200]
    return out


def system_status_text(*, xui_ok: Optional[bool] = None, xui_detail: str = "") -> str:
    from .backup import latest_backup_run
    from ..settings_schema import setting_int

    snap = health_snapshot()
    hb = read_heartbeat()
    age = heartbeat_age_seconds()
    lines = [
        "🩺 <b>وضعیت سیستم</b>",
        "",
        f"⏱ اکنون: <b>{snap['now']}</b>",
        f"🗄 دیتابیس: <b>{snap['backend']}</b> • "
        + ("✅ متصل" if snap["db_ok"] else f"⛔ {esc(snap['db_error'])}"),
        f"🧬 مایگریشن‌ها: <b>{len(snap['migrations'])}</b> از <b>{snap['latest_migration']}</b>"
        + (" ✅" if snap["migrations"] and snap["migrations"][-1] >= snap["latest_migration"] else " ⚠️"),
        f"👥 کاربران: <b>{snap['users']}</b> • 🛒 سفارش‌ها: <b>{snap['orders']}</b>"
        f" • 🎫 تیکت باز: <b>{snap['open_tickets']}</b>",
        "",
        "💓 <b>ضربان عملیات</b>",
    ]
    if age is None:
        lines.append("⚠️ هنوز ضربانی ثبت نشده است.")
    else:
        dot = "🟢" if age <= _HEARTBEAT_MAX_AGE else "🔴"
        lines.append(f"{dot} آخرین ضربان: <b>{hb.get('at', '—')}</b> ({int(age)} ثانیه پیش)")

    last = latest_backup_run()
    hours = setting_int("backup_schedule_hours", 24)
    lines.append("")
    lines.append("💾 <b>بکاپ</b>")
    lines.append(f"⏱ زمان‌بندی: <b>{'خاموش' if hours <= 0 else f'هر {hours} ساعت'}</b>")
    lines.append(f"🧹 نگهداری: <b>{setting_int('backup_retention', 7)}</b> نسخه")
    lines.append(
        "🔐 رمزنگاری: "
        + ("روشن ✅" if setting("backup_encrypt", "0") == "1" else "خاموش")
        + (" (عبارت عبور تنظیم نشده ⚠️)"
           if setting("backup_encrypt", "0") == "1" and not os.getenv("BACKUP_PASSPHRASE", "").strip()
           else "")
    )
    if last:
        lines.append(
            f"📦 آخرین: <b>{esc(str(last['filename'])[:40] or '—')}</b> • {esc(str(last['status']))}"
            f" • {esc(str(last['created_at']))}"
        )
        if last["sha256"]:
            lines.append(f"🔑 <code>{esc(str(last['sha256'])[:16])}…</code>")
    else:
        lines.append("📦 هنوز بکاپی ثبت نشده است.")

    lines.append("")
    lines.append("🔌 <b>3X-UI</b>")
    if xui_ok is None:
        lines.append("⚪ وضعیت از این صفحه بررسی نشد.")
    elif xui_ok:
        lines.append("🟢 متصل" + (f" • {esc(xui_detail)}" if xui_detail else ""))
    else:
        lines.append("🔴 اتصال ناموفق" + (f" • {esc(xui_detail)}" if xui_detail else ""))

    try:
        from ..payments import crypto as crypto_pay
        lines.append("")
        lines.append("💠 <b>کریپتو</b>")
        lines.append(
            "🟢 روشن" if crypto_pay.enabled_flag() else "⚪ خاموش"
        )
        lines.append("🌐 شبکه‌های فعال: <b>" + esc(", ".join(crypto_pay.enabled_chains()) or "—") + "</b>")
    except Exception:
        pass
    return "\n".join(lines)
