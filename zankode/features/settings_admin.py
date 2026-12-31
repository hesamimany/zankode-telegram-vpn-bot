# -*- coding: utf-8 -*-
"""Search, export and import for runtime settings.

80+ keys live across ``config.DEFAULTS`` and ``settings_schema.SCHEMA`` and the
per-feature admin screens only reach the popular ones. These helpers back a
small admin screen: free-text search over key + current value, plus a JSON
export/import that validates every value through the typed schema before it is
written.

Secrets (tokens, passphrases, API keys, DSNs) never leave in an export: an
export is a chat message, and a leaked ``XUI_API_TOKEN`` is a takeover.
"""

from __future__ import annotations

import json
from typing import Any

from ..config import DEFAULTS
from ..settings_schema import SCHEMA, validate_setting
from ..storage import set_setting, setting

# Substrings that mark a key as a credential. Exported settings are pasted into
# chats and files, so anything that authenticates stays behind.
_SECRET_HINTS = (
    "secret", "token", "passphrase", "password", "api_key", "apikey",
    "private_key", "dsn",
)

MAX_SEARCH_HITS = 10


def all_keys() -> list[str]:
    """Every known settings key, sorted."""
    return sorted(set(DEFAULTS) | set(SCHEMA))


def is_secret(key: str) -> bool:
    low = str(key or "").strip().lower()
    return any(hint in low for hint in _SECRET_HINTS)


def current_value(key: str) -> str:
    return str(setting(key, DEFAULTS.get(key, "")) or "")


def search(query: str, limit: int = MAX_SEARCH_HITS) -> list[tuple[str, str]]:
    """Keys whose name or current value contains ``query`` (case-insensitive)."""
    term = str(query or "").strip().lower()
    if not term:
        return []
    hits: list[tuple[str, str]] = []
    for key in all_keys():
        value = current_value(key)
        if term in key.lower() or term in value.lower():
            hits.append((key, value))
        if len(hits) >= max(1, int(limit)):
            break
    return hits


def export_payload() -> dict[str, str]:
    """Current value of every non-secret key (ready for ``json.dumps``)."""
    return {key: current_value(key) for key in all_keys() if not is_secret(key)}


def export_json() -> str:
    return json.dumps(export_payload(), ensure_ascii=False, indent=1, sort_keys=True)


def _coerce(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if value is None:
        return ""
    return str(value)


def import_payload(data: Any) -> tuple[list[str], list[str]]:
    """Validate and apply ``{key: value}``; returns ``(applied, errors)``.

    Unknown keys and values the typed schema rejects are reported and skipped —
    one bad row never aborts the rest, and nothing is written before it passes
    ``validate_setting(strict=True)``.
    """
    applied: list[str] = []
    errors: list[str] = []
    if not isinstance(data, dict):
        return applied, ["ساختار JSON باید یک آبجکت کلید/مقدار باشد."]
    known = set(all_keys())
    for raw_key, raw_value in data.items():
        key = str(raw_key or "").strip()
        if key not in known:
            errors.append(f"{key or '?'}: کلید ناشناخته")
            continue
        if is_secret(key):
            errors.append(f"{key}: کلید حساس از ورود مستثنی است")
            continue
        try:
            clean = validate_setting(key, _coerce(raw_value), strict=True)
        except ValueError as exc:
            errors.append(f"{key}: {exc}")
            continue
        set_setting(key, clean)
        applied.append(key)
    return applied, errors


def import_json(text: str) -> tuple[list[str], list[str]]:
    """Parse JSON text and apply it through :func:`import_payload`."""
    try:
        data = json.loads(str(text or ""))
    except (TypeError, ValueError) as exc:
        return [], [f"JSON نامعتبر است: {exc}"]
    return import_payload(data)
