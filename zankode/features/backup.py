# -*- coding: utf-8 -*-
"""Scheduled, checksummed and optionally encrypted database backups.

The manual ``a:backup`` button still exists; this adds a background schedule
that writes the archive to disk, records its SHA-256 in ``backup_runs``, keeps
the newest N copies and sends the fresh one to the owner chat. Encryption is
optional (``backup_encrypt=1`` + ``BACKUP_PASSPHRASE``) and uses Fernet with a
PBKDF2-derived key so a leaked Telegram file is not a readable database.
"""

from __future__ import annotations

import base64
import hashlib
import os
import shutil
import tempfile
from pathlib import Path
from typing import Optional

from ..config import *  # noqa: F401,F403 - shared config/log/datetime names
from ..settings_schema import setting_int
from ..storage import audit, db, is_postgres, setting, set_setting
from ..utils import iran_now, now, parse_db_dt, run_in_thread

ENC_MAGIC = b"ZKENCR1\n"


class BackupError(RuntimeError):
    pass


def backup_dir() -> Path:
    """Where archives are stored; BACKUP_DIR overrides the default next to the DB."""
    from .. import storage as _storage
    raw = os.getenv("BACKUP_DIR", "").strip()
    if raw:
        path = Path(raw)
    else:
        path = Path(getattr(_storage.DB_PATH, "parent", Path.cwd())) / "backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _build_source_backup() -> tuple[str, str]:
    """Create the raw backup file; returns (path, filename)."""
    if is_postgres():
        from .backup_service import _dump_postgres_backup
        return _dump_postgres_backup()
    with tempfile.NamedTemporaryFile(prefix="shop_", suffix=".sqlite3", delete=False) as f:
        tmp_path = f.name
    from .. import storage as _storage
    src = sqlite3.connect(_storage.DB_PATH)
    dst = sqlite3.connect(tmp_path)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()
    filename = f"shop_backup_{iran_now().strftime('%Y%m%d_%H%M%S')}.sqlite3"
    return tmp_path, filename


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _fernet(passphrase: str, salt: bytes):
    try:
        from cryptography.fernet import Fernet
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise BackupError(
            "کتابخانه cryptography نصب نیست؛ رمزنگاری بکاپ ممکن نیست."
        ) from exc
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(), length=32, salt=salt, iterations=200_000,
    )
    key = base64.urlsafe_b64encode(kdf.derive(passphrase.encode("utf-8")))
    return Fernet(key)


def encrypt_file(src: str | Path, passphrase: str) -> str:
    """Encrypt ``src`` in place to ``src + '.enc'`` and return the new path."""
    if not passphrase:
        raise BackupError("عبارت عبور بکاپ تنظیم نشده است.")
    salt = os.urandom(16)
    token = _fernet(passphrase, salt).encrypt(Path(src).read_bytes())
    dst = f"{src}.enc"
    with open(dst, "wb") as f:
        f.write(ENC_MAGIC + salt + token)
    return dst


def decrypt_file(src: str | Path, passphrase: str, dst: str | Path) -> Path:
    raw = Path(src).read_bytes()
    if not raw.startswith(ENC_MAGIC):
        raise BackupError("فایل رمزنگاری‌شده معتبر نیست.")
    body = raw[len(ENC_MAGIC):]
    salt, token = body[:16], body[16:]
    plain = _fernet(passphrase, salt).decrypt(token)
    out = Path(dst)
    out.write_bytes(plain)
    return out


def verify_file(path: str | Path, expected_sha: str = "") -> bool:
    if expected_sha and sha256_file(path) != expected_sha:
        return False
    return Path(path).exists()


def _prune_old(keep: int) -> list[str]:
    files = sorted(
        backup_dir().glob("shop_backup_*"),
        key=lambda p: p.stat().st_mtime, reverse=True,
    )
    removed = []
    for path in files[max(1, int(keep)):]:
        try:
            path.unlink()
            removed.append(path.name)
        except OSError:
            pass
    return removed


def _record_run(filename: str, digest: str, size: int, encrypted: int,
                status: str = "ok", detail: str = "") -> None:
    try:
        with db() as c:
            c.execute(
                "INSERT INTO backup_runs(filename,sha256,size,encrypted,status,detail,created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (filename, digest, int(size), encrypted, status, detail[:500], now()),
            )
    except Exception:
        log.warning("could not record backup run", exc_info=True)


def create_backup() -> dict:
    """Create one backup archive, record it, prune retention. Blocking."""
    raw_path = None
    try:
        raw_path, filename = _build_source_backup()
        digest = sha256_file(raw_path)
        size = Path(raw_path).stat().st_size
        final_path = backup_dir() / filename
        shutil.move(raw_path, final_path)
        raw_path = None
        encrypted = 0
        if setting("backup_encrypt", "0") == "1":
            passphrase = os.getenv("BACKUP_PASSPHRASE", "").strip()
            if passphrase:
                enc_path = encrypt_file(final_path, passphrase)
                encrypted = 1
                try:
                    final_path.unlink()
                except OSError:
                    pass
                final_path = Path(enc_path)
            else:
                log.warning("backup encryption enabled but BACKUP_PASSPHRASE is empty")
        removed = _prune_old(setting_int("backup_retention", 7))
        _record_run(
            final_path.name, digest, size, encrypted,
            detail=("pruned=" + ",".join(removed)) if removed else "",
        )
        set_setting("backup_last_run", now())
        audit(None, "backup_create", f"{final_path.name};sha={digest[:16]};enc={encrypted}")
        return {
            "path": str(final_path), "filename": final_path.name,
            "sha256": digest, "size": size, "encrypted": bool(encrypted),
            "removed": removed,
        }
    finally:
        if raw_path and os.path.exists(raw_path):
            try:
                os.remove(raw_path)
            except OSError:
                pass


def scheduled_backup_due() -> bool:
    hours = setting_int("backup_schedule_hours", 24)
    if hours <= 0:
        return False
    last = parse_db_dt(setting("backup_last_run", ""))
    if not last:
        return True
    return (iran_now() - last).total_seconds() >= hours * 3600


async def maybe_run_scheduled_backup(bot, *, force: bool = False) -> Optional[dict]:
    """Run the scheduled backup when due (or forced) and send it to the owner."""
    if not force and not scheduled_backup_due():
        return None
    try:
        info = await run_in_thread(create_backup)
    except Exception:
        log.exception("scheduled backup failed")
        _record_run("", "", 0, 0, status="failed", detail="exception")
        try:
            await bot.send_message(
                ADMIN_USER_ID,
                premium_html("❌ <b>بکاپ زمان‌بندی‌شده ناموفق بود.</b>\nلاگ سرور را بررسی کن."),
                parse_mode="HTML",
            )
        except TelegramError:
            pass
        return None
    try:
        with open(info["path"], "rb") as fh:
            await bot.send_document(
                ADMIN_USER_ID, fh,
                filename=info["filename"],
                caption=(
                    f"💾 بکاپ زمان‌بندی‌شده • <code>{info['sha256'][:16]}…</code>"
                    + (" • 🔐 رمزنگاری‌شده" if info["encrypted"] else "")
                ),
                parse_mode="HTML",
                protect_content=PROTECT_CONTENT,
            )
    except TelegramError:
        log.warning("scheduled backup created but telegram send failed")
    return info


def latest_backup_run() -> Optional[object]:
    try:
        with db() as c:
            return c.execute(
                "SELECT * FROM backup_runs ORDER BY id DESC LIMIT 1"
            ).fetchone()
    except Exception:
        return None


def restore_backup_file(src: str | Path, dst: str | Path, *,
                        passphrase: str = "", expected_sha: str = "") -> Path:
    """Restore a SQLite backup into ``dst`` after checking/decrypting it.

    PostgreSQL dumps are plain SQL (or gzip); they are restored with ``psql``,
    so this helper refuses them with the exact command instead of writing SQL
    bytes into a database file.
    """
    src_path = Path(src)
    if not src_path.exists():
        raise BackupError("فایل بکاپ پیدا نشد.")
    if expected_sha and sha256_file(src_path) != expected_sha:
        raise BackupError("چک‌سام SHA-256 با فایل مطابقت ندارد.")
    work = src_path
    tmp: Optional[Path] = None
    try:
        if src_path.read_bytes()[:len(ENC_MAGIC)] == ENC_MAGIC:
            if not passphrase:
                raise BackupError("فایل رمزنگاری‌شده است؛ عبارت عبور را بده.")
            fd, tmp_name = tempfile.mkstemp(prefix="zk_restore_", suffix=".bin")
            os.close(fd)
            tmp = Path(tmp_name)
            work = decrypt_file(src_path, passphrase, tmp)
        head = work.read_bytes()[:32]
        if head.lstrip().startswith((b"--", b"SET ", b"CREATE ")) or work.suffix == ".sql":
            raise BackupError(
                "این یک دامپ PostgreSQL است؛ با psql بازگردانی کن: "
                f"psql \"$DB_DSN\" -f {work}"
            )
        out = Path(dst)
        out.parent.mkdir(parents=True, exist_ok=True)
        # sqlite3 backup API is safe even if the destination exists.
        src_conn = sqlite3.connect(str(work))
        dst_conn = sqlite3.connect(str(out))
        try:
            src_conn.backup(dst_conn)
        finally:
            src_conn.close()
            dst_conn.close()
        return out
    finally:
        if tmp and tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
