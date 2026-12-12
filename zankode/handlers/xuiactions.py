# -*- coding: utf-8 -*-
"""Admin callbacks for the 3x-ui management screens.

Kept separate from handlers/admin.py so the big dispatcher stays readable.
Callback data has a 64-byte limit, so client emails are addressed through a
short token held in memory (`_sel`), not embedded in the callback.
"""

import hashlib

from ..config import *
from ..utils import *
from ..services import edit
from ..ui import premium_html
from ..xuimanage import (
    PAGE_SIZE,
    client_detail_text,
    client_line,
    fetch_clients,
    reset_client_traffic,
    set_client_enabled,
    set_client_expiry_days,
    set_client_quota,
)
from ..xui import XUIClient, XUIError

# token -> email. One admin, short-lived; a lost token only costs a re-list.
_sel: dict[str, str] = {}


def token_for(email: str) -> str:
    tok = hashlib.sha1(email.encode("utf-8")).hexdigest()[:10]
    _sel[tok] = email
    return tok


def email_for(tok: str) -> str | None:
    return _sel.get(tok)


async def render_clients_list(q, context, page: int = 1):
    xui = XUIClient()
    try:
        rows, has_more = await fetch_clients(xui, page)
    except Exception as exc:
        await edit(
            q,
            f"👥 <b>کلاینت‌های 3X-UI</b>\n\n⛔ خطا:\n<code>{esc(str(exc)[:200])}</code>",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 مرکز 3X-UI", callback_data="a:xui")]]),
        )
        return

    if not rows:
        await edit(
            q,
            "👥 <b>کلاینت‌های 3X-UI</b>\n\nهیچ کلاینتی روی پنل نیست.",
            InlineKeyboardMarkup([
                [InlineKeyboardButton("➕ کلاینت جدید", callback_data="a:xuinew")],
                [InlineKeyboardButton("🔙 مرکز 3X-UI", callback_data="a:xui")],
            ]),
        )
        return

    body = "\n\n".join(client_line(r) for r in rows)
    buttons = []
    for r in rows:
        tok = token_for(r["email"])
        buttons.append([InlineKeyboardButton(
            f"{'🟢' if r['enable'] else '🔴'} {r['email'][:32]}",
            callback_data=f"a:xuiv:{tok}",
        )])
    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton("⬅️ قبلی", callback_data=f"a:xuic:{page-1}"))
    if has_more:
        nav.append(InlineKeyboardButton("بعدی ➡️", callback_data=f"a:xuic:{page+1}"))
    if nav:
        buttons.append(nav)
    buttons.append([InlineKeyboardButton("➕ کلاینت جدید", callback_data="a:xuinew")])
    buttons.append([InlineKeyboardButton("🔙 مرکز 3X-UI", callback_data="a:xui")])

    await edit(
        q,
        f"👥 <b>کلاینت‌های 3X-UI</b> — صفحه {page}\n\n{body}",
        InlineKeyboardMarkup(buttons),
    )


async def render_client_detail(q, tok: str):
    email = email_for(tok)
    if not email:
        await edit(q, "⌛️ این انتخاب منقضی شده. لیست را دوباره باز کن.",
                   InlineKeyboardMarkup([[InlineKeyboardButton("👥 لیست", callback_data="a:xuic:1")]]))
        return
    xui = XUIClient()
    try:
        current = await xui.get_client(email)
        client = dict(current.get("client") or {})
    except Exception as exc:
        await edit(q, f"⛔ خطا در خواندن کلاینت:\n<code>{esc(str(exc)[:200])}</code>",
                   InlineKeyboardMarkup([[InlineKeyboardButton("👥 لیست", callback_data="a:xuic:1")]]))
        return

    from ..xuimanage import client_row_summary
    row = client_row_summary(client)
    toggle = "⛔ غیرفعال کردن" if row["enable"] else "✅ فعال کردن"
    await edit(
        q,
        client_detail_text(row),
        InlineKeyboardMarkup([
            [InlineKeyboardButton(toggle, callback_data=f"a:xuitog:{tok}")],
            [InlineKeyboardButton("📊 تغییر حجم", callback_data=f"a:xuiq:{tok}"),
             InlineKeyboardButton("📅 تمدید (روز)", callback_data=f"a:xuid:{tok}")],
            [InlineKeyboardButton("🔄 صفر کردن مصرف", callback_data=f"a:xuir:{tok}")],
            [InlineKeyboardButton("🗑 حذف", callback_data=f"a:xuidel:{tok}")],
            [InlineKeyboardButton("👥 لیست", callback_data=f"a:xuic:1")],
        ]),
    )
