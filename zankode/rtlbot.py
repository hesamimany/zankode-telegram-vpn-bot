# -*- coding: utf-8 -*-
"""A Bot that makes outgoing text safe for RTL rendering.

Telegram renders every message with the Unicode bidi algorithm, which splits
Latin/numeric fragments out of Persian sentences ("حجم: 500 MB" shows as
"MB 500"). Fixing that at each call site means ~200 places and a new bug every
time someone writes a message, so it is applied once, here, on the way out.

Only message text and captions are rewritten. Inline keyboards, callback data,
file paths and parse modes are untouched, and ``<code>``/``<pre>`` contents are
preserved verbatim because users copy configs and links out of them.
"""
from telegram import Bot

from .utils import rtl_safe


def _safe(text):
    return rtl_safe(text) if isinstance(text, str) else text


class RTLBot(Bot):
    """Bot whose text and caption arguments are RTL-hardened before sending."""

    async def send_message(self, *args, **kwargs):
        if "text" in kwargs:
            kwargs["text"] = _safe(kwargs["text"])
        return await super().send_message(*args, **kwargs)

    async def edit_message_text(self, *args, **kwargs):
        if "text" in kwargs:
            kwargs["text"] = _safe(kwargs["text"])
        return await super().edit_message_text(*args, **kwargs)

    async def send_photo(self, *args, **kwargs):
        if "caption" in kwargs:
            kwargs["caption"] = _safe(kwargs["caption"])
        return await super().send_photo(*args, **kwargs)

    async def send_video(self, *args, **kwargs):
        if "caption" in kwargs:
            kwargs["caption"] = _safe(kwargs["caption"])
        return await super().send_video(*args, **kwargs)

    async def send_document(self, *args, **kwargs):
        if "caption" in kwargs:
            kwargs["caption"] = _safe(kwargs["caption"])
        return await super().send_document(*args, **kwargs)

    async def send_animation(self, *args, **kwargs):
        if "caption" in kwargs:
            kwargs["caption"] = _safe(kwargs["caption"])
        return await super().send_animation(*args, **kwargs)

    async def edit_message_caption(self, *args, **kwargs):
        if "caption" in kwargs:
            kwargs["caption"] = _safe(kwargs["caption"])
        return await super().edit_message_caption(*args, **kwargs)

    async def send_invoice(self, *args, **kwargs):
        for key in ("title", "description"):
            if key in kwargs:
                kwargs[key] = _safe(kwargs[key])
        return await super().send_invoice(*args, **kwargs)
