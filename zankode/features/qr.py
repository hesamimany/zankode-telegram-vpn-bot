# -*- coding: utf-8 -*-
"""QR rendering for subscription payloads.

A subscription URL is long and easy to mistype on a phone, so the delivery
screens can attach a QR image next to the text. ``qrcode`` (+ Pillow, already
required for the wheel) is imported lazily: a slim image without it still runs
and simply hides the QR button instead of crashing on import.
"""

from __future__ import annotations

import io
from typing import Optional

MAX_PAYLOAD_CHARS = 1200


def available() -> bool:
    """True when the QR renderer can be imported in this image."""
    try:
        import qrcode  # noqa: F401

        return True
    except Exception:
        return False


def qr_png(payload: str, box_size: int = 8, border: int = 2) -> bytes:
    """Render ``payload`` as a PNG QR code and return the raw bytes.

    Raises ``ValueError`` for an empty or oversized payload (a subscription URL
    longer than the cap would produce an unscannable, huge image).
    """
    text = str(payload or "").strip()
    if not text:
        raise ValueError("QR payload is empty")
    if len(text) > MAX_PAYLOAD_CHARS:
        raise ValueError("QR payload is too long")
    import qrcode

    img = qrcode.make(
        text,
        box_size=max(2, min(20, int(box_size))),
        border=max(0, min(8, int(border))),
    )
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def qr_bytes_or_none(payload: str) -> Optional[bytes]:
    """Render or return ``None`` — the UI path never raises on bad input."""
    try:
        return qr_png(payload)
    except Exception:
        return None
