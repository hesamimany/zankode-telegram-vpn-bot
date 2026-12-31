# -*- coding: utf-8 -*-
"""Release notes for the running version.

After an update the owner and the admins receive a short digest of what
changed (see :func:`zankode.features.release_notes.notify_release`). The text
comes from ``CHANGELOG.md``, which the Docker image ships next to the package
(``COPY CHANGELOG.md ./``). When the file is missing or unparsable the caller
still announces the version number — parsing never raises.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

MAX_BULLETS = 10
MAX_BULLET_CHARS = 220

_HEADING = re.compile(r"^##\s+(?P<name>\S.*?)\s*$")
_GROUP = re.compile(r"^###\s+(?P<name>\S.*?)\s*$")
_BULLET = re.compile(r"^(?P<indent>[ \t]*)[-*]\s+(?P<text>\S.*?)\s*$")
_VERSION_SPLIT = re.compile(r"\s+[—–-]\s+")


def current_version() -> str:
    """Version of the running package (``zankode.__version__``)."""
    from .. import __version__

    return str(__version__ or "").strip()


def changelog_path() -> Path:
    """``CHANGELOG.md`` at the project root (image: ``/app/CHANGELOG.md``)."""
    return Path(__file__).resolve().parent.parent.parent / "CHANGELOG.md"


def _clean(text: str) -> str:
    text = text.replace("**", "").replace("`", "")
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > MAX_BULLET_CHARS:
        text = text[: MAX_BULLET_CHARS - 1].rstrip() + "…"
    return text


def parse_sections(text: str) -> dict[str, dict[str, list[str]]]:
    """Group ``CHANGELOG.md`` bullets by version, then by ``###`` section.

    ``## 2.2.1 — 2026-08-18`` keys as ``"2.2.1"``; ``## Unreleased`` keys as
    ``"Unreleased"``. Indented sub-bullets are folded into the bullet above
    them so one bullet stays one line in the Telegram digest.
    """
    sections: dict[str, dict[str, list[str]]] = {}
    version: Optional[str] = None
    group = ""
    for raw in (text or "").splitlines():
        line = raw.rstrip()
        heading = _HEADING.match(line)
        if heading:
            name = heading.group("name").strip()
            name = _VERSION_SPLIT.split(name)[0].strip()
            version = name or None
            group = ""
            if version:
                sections.setdefault(version, {})
            continue
        if version is None:
            continue
        group_heading = _GROUP.match(line)
        if group_heading:
            group = group_heading.group("name").strip()
            sections[version].setdefault(group, [])
            continue
        bullet = _BULLET.match(line)
        if not bullet:
            continue
        body = _clean(bullet.group("text"))
        if not body:
            continue
        bucket = sections[version].setdefault(group, [])
        if bucket and len(bullet.group("indent")) >= 2:
            bucket[-1] = _clean(f"{bucket[-1]} — {body}")
        else:
            bucket.append(body)
    return sections


def notes_for(version: str, text: Optional[str] = None) -> list[str]:
    """Bullets for ``version``; falls back to ``Unreleased``, then to ``[]``.

    Returns at most :data:`MAX_BULLETS` cleaned lines. Never raises: an
    unreadable or malformed changelog yields an empty list and the caller
    announces the version number alone.
    """
    if text is None:
        try:
            text = changelog_path().read_text(encoding="utf-8")
        except OSError:
            return []
    try:
        sections = parse_sections(text)
    except Exception:
        return []
    section = sections.get(str(version or "").strip()) or sections.get("Unreleased") or {}
    out: list[str] = []
    for group in section:
        for bullet in section[group]:
            if bullet not in out:
                out.append(bullet)
            if len(out) >= MAX_BULLETS:
                return out
    return out


def digest_text(version: str, bullets: list[str], *, extra: int = 0) -> str:
    """Persian digest body for the admin notification."""
    lines = [f"🚀 <b>نسخه جدید نصب شد: {version}</b>"]
    if bullets:
        lines.append("")
        lines.extend(f"• {b}" for b in bullets)
        if extra > 0:
            lines.append(f"• … و {extra} مورد دیگر")
    else:
        lines.append("")
        lines.append("فهرست تغییرات برای این نسخه در دسترس نیست.")
    return "\n".join(lines)


def build_digest(version: str, text: Optional[str] = None) -> tuple[str, dict[str, Any]]:
    """``(message_body, meta)`` for ``notify_release``; safe on any input."""
    bullets = notes_for(version, text)
    total = len(bullets)
    shown = bullets[:MAX_BULLETS]
    return digest_text(version, shown, extra=max(0, total - len(shown))), {
        "bullets": len(shown),
        "version": version,
    }


SETTING_KEY = "last_notified_version"


async def notify_release(context) -> str:
    """Tell owner and admins once per version what changed. Returns the version.

    Rules:

    * unchanged version → nothing (0 sends);
    * first ever run (no stored value) → record the version silently, so a
      fresh install does not announce an upgrade that never happened;
    * stored value differs → send the digest through ``notify_admins``;
    * the stored value only advances when at least one admin received it, so a
      Telegram outage retries on the next boot instead of swallowing the note.

    Never raises: a broken changelog or a failed send must not stop the bot
    from starting.
    """
    try:
        from ..storage import audit, set_setting, setting
        from ..notify import notify_admins
        from ..roles import CAP_PANEL
    except Exception:                                    # pragma: no cover
        return ""
    try:
        version = current_version()
        stored = str(setting(SETTING_KEY, "") or "").strip()
        if not version or stored == version:
            return ""
        if not stored:
            set_setting(SETTING_KEY, version)
            return ""
        body, meta = build_digest(version)
        sent = await notify_admins(context, CAP_PANEL, body, kind="")
        if not sent:
            return ""
        set_setting(SETTING_KEY, version)
        audit(None, "release_notified", f"{version};sent={sent};bullets={meta['bullets']}")
        return version
    except Exception:
        try:
            import logging

            logging.getLogger("zankode-vpn").exception("release notification failed")
        except Exception:                                # pragma: no cover
            pass
        return ""
