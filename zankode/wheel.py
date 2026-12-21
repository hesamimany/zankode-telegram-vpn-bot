# -*- coding: utf-8 -*-
"""Wheel-of-fortune: prize table, weighted draw, and the wheel image.

Kept free of database and Telegram imports so the storage layer can use the
pure helpers without a cycle. Rendering is optional: without Pillow the spin
still works and the result is delivered as text.
"""

import io
import json
import math
import random
from typing import Any, Optional

try:  # pragma: no cover - exercised by the image tests when installed
    from PIL import Image, ImageDraw, ImageFont
    PIL_AVAILABLE = True
except ImportError:  # pragma: no cover - deployment without Pillow
    Image = ImageDraw = ImageFont = None  # type: ignore[assignment]
    PIL_AVAILABLE = False

PRIZE_KIND_WALLET = "wallet"
PRIZE_KIND_COUPON = "coupon"
PRIZE_KIND_NONE = "none"
PRIZE_KINDS = (PRIZE_KIND_WALLET, PRIZE_KIND_COUPON, PRIZE_KIND_NONE)

MAX_SECTORS = 8
MIN_SECTORS = 2
MAX_PRIZE_VALUE = 5_000_000

# Six sectors, weights sum to 100 by convention (weights are relative, not
# percentages, but keeping them summing to 100 makes the odds readable).
DEFAULT_PRIZES: list[dict[str, Any]] = [
    {"label": "پوچ", "kind": PRIZE_KIND_NONE, "value": 0, "weight": 5},
    {"label": "۵ هزار تومان", "kind": PRIZE_KIND_WALLET, "value": 5_000, "weight": 40},
    {"label": "تخفیف ۱۵٪", "kind": PRIZE_KIND_COUPON, "value": 15, "weight": 22},
    {"label": "۱۰ هزار تومان", "kind": PRIZE_KIND_WALLET, "value": 10_000, "weight": 18},
    {"label": "۲۰ هزار تومان", "kind": PRIZE_KIND_WALLET, "value": 20_000, "weight": 10},
    {"label": "۵۰ هزار تومان", "kind": PRIZE_KIND_WALLET, "value": 50_000, "weight": 5},
]

_SECTOR_COLORS = [
    "#2ea6ff", "#31c48d", "#f5a524", "#ef5b5b",
    "#8b5cf6", "#14b8a6", "#ec4899", "#eab308",
]


def normalize_prizes(raw: Any) -> list[dict[str, Any]]:
    """Validate the admin's prize table; any unusable entry is dropped.

    A bad table must never make the wheel pay something the owner did not
    configure, so an empty/invalid table falls back to the defaults.
    """
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else []
        except (ValueError, TypeError):
            raw = []
    if not isinstance(raw, list):
        return [dict(p) for p in DEFAULT_PRIZES]

    prizes: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or PRIZE_KIND_NONE)
        if kind not in PRIZE_KINDS:
            continue
        try:
            value = int(item.get("value") or 0)
            weight = int(item.get("weight") or 0)
        except (TypeError, ValueError):
            continue
        if weight <= 0 or value < 0 or value > MAX_PRIZE_VALUE:
            continue
        if kind == PRIZE_KIND_COUPON and not (0 < value <= 100):
            continue
        if kind == PRIZE_KIND_WALLET and value <= 0:
            continue
        label = str(item.get("label") or "").strip()[:40]
        prizes.append({
            "label": label or _default_label(kind, value),
            "kind": kind,
            "value": value,
            "weight": weight,
        })
        if len(prizes) >= MAX_SECTORS:
            break

    if len(prizes) < MIN_SECTORS:
        return [dict(p) for p in DEFAULT_PRIZES]
    return prizes


def _default_label(kind: str, value: int) -> str:
    if kind == PRIZE_KIND_COUPON:
        return f"تخفیف {value}٪"
    if kind == PRIZE_KIND_WALLET:
        return f"{value:,} تومان"
    return "پوچ"


def dump_prizes(prizes: list[dict[str, Any]]) -> str:
    return json.dumps(prizes, ensure_ascii=False)


def pick_prize(prizes: list[dict[str, Any]]) -> int:
    """Weighted draw; returns the winning sector index."""
    weights = [max(1, int(p.get("weight") or 1)) for p in prizes]
    return random.choices(range(len(prizes)), weights=weights, k=1)[0]


def _font(size: int):
    assert ImageFont is not None
    try:
        return ImageFont.load_default(size=size)
    except Exception:  # older Pillow: no sized default font
        return ImageFont.load_default()


def _frame(prizes: list[dict[str, Any]], rotation: float, size: int = 360):
    """One wheel frame, ``rotation`` degrees clockwise from the resting pose."""
    assert Image is not None and ImageDraw is not None
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    pad = 14
    box = (pad, pad, size - pad, size - pad)
    cx = cy = size / 2
    radius = (size / 2) - pad
    step = 360 / len(prizes)
    font = _font(max(11, int(size / 26)))

    for index, _prize in enumerate(prizes):
        start = -90 + rotation + index * step
        draw.pieslice(
            box, start, start + step,
            fill=_SECTOR_COLORS[index % len(_SECTOR_COLORS)],
            outline=(255, 255, 255), width=2,
        )
        mid = math.radians(start + step / 2)
        draw.text(
            (cx + 0.63 * radius * math.cos(mid), cy + 0.63 * radius * math.sin(mid)),
            str(index + 1), fill=(15, 20, 28), anchor="mm", font=font,
        )

    # Hub, so the sectors read as one wheel instead of a pinwheel.
    hub = size * 0.10
    draw.ellipse(
        (cx - hub, cy - hub, cx + hub, cy + hub),
        fill=(24, 32, 44), outline=(255, 255, 255), width=2,
    )
    # Pointer at the top: the winner is the sector that stops under it.
    draw.polygon(
        [(cx - size * 0.045, pad - 10), (cx + size * 0.045, pad - 10), (cx, pad + size * 0.10)],
        fill=(255, 255, 255), outline=(20, 24, 32),
    )
    return img


def final_rotation(winner: int, count: int, turns: int = 3) -> float:
    """Rotation that parks the winning sector under the pointer."""
    step = 360 / count
    return 360 * turns - (winner + 0.5) * step


def wheel_image(prizes: list[dict[str, Any]], winner: int, size: int = 360):
    """Static PNG of the landed wheel (``None`` when Pillow is unavailable)."""
    if not PIL_AVAILABLE:
        return None
    buf = io.BytesIO()
    _frame(prizes, final_rotation(winner, len(prizes)), size=size).save(buf, format="PNG")
    buf.seek(0)
    buf.name = "wheel.png"
    return buf


def wheel_animation(prizes: list[dict[str, Any]], winner: int, frames: int = 12, size: int = 320):
    """Spinning GIF that settles on ``winner`` (``None`` without Pillow)."""
    if not PIL_AVAILABLE:
        return None
    target = final_rotation(winner, len(prizes))
    shots = []
    for index in range(frames):
        progress = index / max(1, frames - 1)
        eased = 1 - (1 - progress) ** 3          # ease-out: fast start, soft landing
        shots.append(_frame(prizes, target * eased, size=size))
    buf = io.BytesIO()
    shots[0].save(
        buf, format="GIF", save_all=True, append_images=shots[1:],
        duration=95, loop=0, disposal=2,
    )
    buf.seek(0)
    buf.name = "wheel.gif"
    return buf


def prize_description(prize: dict[str, Any]) -> str:
    """User-facing sentence for a landed sector."""
    kind = str(prize.get("kind") or PRIZE_KIND_NONE)
    value = int(prize.get("value") or 0)
    if kind == PRIZE_KIND_WALLET:
        return f"💰 {value:,} تومان شارژ کیف پول"
    if kind == PRIZE_KIND_COUPON:
        return f"🎟 کد تخفیف {value}٪ اختصاصی"
    return "😅 این بار پوچ بود"


def sector_table(prizes: list[dict[str, Any]]) -> str:
    """Numbered sector list, so the image labels mean something in the caption."""
    lines = []
    for index, prize in enumerate(prizes, start=1):
        chance = ""
        total = sum(max(1, int(p.get("weight") or 1)) for p in prizes)
        if total:
            chance = f" ({max(1, int(prize.get('weight') or 1)) * 100 / total:.0f}٪)"
        lines.append(f"{index}. {prize['label']}{chance}")
    return "\n".join(lines)


def parse_limit(raw: Any, default: int, low: int, high: int) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return min(max(value, low), high)


def is_available() -> bool:
    return PIL_AVAILABLE


def optional_int(value: Optional[Any], default: int = 0) -> int:
    try:
        return int(value) if value is not None else default
    except (TypeError, ValueError):
        return default