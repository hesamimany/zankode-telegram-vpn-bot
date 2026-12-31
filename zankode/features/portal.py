# -*- coding: utf-8 -*-
"""Signed, expiring config portal links.

Each completed order with a text config can mint a short-lived link
``<base>/p/<token>?s=<sig>``. The token lives in ``portal_tokens`` with an
expiry; the HMAC signature binds token + order + expiry to a server secret
(``PORTAL_SECRET``, falling back to ``BOT_TOKEN``). Opening the link renders a
small read-only page with the config and remaining validity.

The tiny stdlib HTTP server is opt-in (``PORTAL_ENABLED=1`` or
``PORTAL_AUTOSTART=1``) so it never opens a port unless the operator asked for
it. A reverse proxy / Dokploy port mapping can expose it.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import os
import secrets
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import parse_qs, urlparse

from ..config import *  # noqa: F401,F403
from ..settings_schema import setting_int
from ..storage import COMPLETED, db, get_order, now, setting
from ..utils import db_dt, esc, gregorian_to_jalali, iran_now, jalali_date, parse_db_dt

_SERVER: Optional[ThreadingHTTPServer] = None
_THREAD: Optional[threading.Thread] = None


def _secret() -> str:
    return (
        os.getenv("PORTAL_SECRET", "").strip()
        or str(BOT_TOKEN or "").strip()
        or "zankode-portal-dev-secret"
    )


def _sign(token: str, order_id: int, expires_at: str) -> str:
    msg = f"{token}:{int(order_id)}:{expires_at}".encode("utf-8")
    return hmac.new(_secret().encode("utf-8"), msg, hashlib.sha256).hexdigest()[:40]


def public_base_url() -> str:
    base = (
        os.getenv("PORTAL_PUBLIC_URL", "").strip()
        or setting("portal_base_url", "").strip()
    )
    if base:
        return base.rstrip("/")
    host = os.getenv("PORTAL_LISTEN_HOST", "0.0.0.0").strip() or "0.0.0.0"
    port = os.getenv("PORTAL_LISTEN_PORT", "8088").strip() or "8088"
    return f"http://{host}:{port}"


def portal_url(token: str, order_id: int, expires_at: str) -> str:
    return f"{public_base_url()}/p/{token}?s={_sign(token, order_id, expires_at)}"


def create_portal_token(uid: int, oid: int, ttl_hours: Optional[int] = None) -> Optional[dict]:
    o = get_order(int(oid))
    if not o or int(o["user_id"]) != int(uid):
        return None
    if str(o["status"]) != COMPLETED or int(o["is_gift"] or 0):
        return None
    cfg = str(o["delivered_config"] or "")
    if not cfg:
        return None
    hours = int(ttl_hours or setting_int("portal_token_ttl_hours", 24))
    hours = max(1, min(hours, 24 * 30))
    token = secrets.token_urlsafe(24)
    exp_dt = iran_now() + timedelta(hours=hours)
    expires_at = db_dt(exp_dt)
    n = now()
    with db() as c:
        c.execute(
            "INSERT INTO portal_tokens(token,order_id,user_id,expires_at,created_at) "
            "VALUES(?,?,?,?,?)",
            (token, int(o["id"]), int(uid), expires_at, n),
        )
    return {
        "token": token,
        "order_id": int(o["id"]),
        "expires_at": expires_at,
        "url": portal_url(token, int(o["id"]), expires_at),
        "hours": hours,
    }


def verify_portal_token(token: str, sig: str = ""):
    """Return the token row when signature/expiry are valid, else None."""
    if not token or not sig:
        return None
    with db() as c:
        row = c.execute(
            "SELECT * FROM portal_tokens WHERE token=?", (str(token),)
        ).fetchone()
    if not row:
        return None
    expected = _sign(str(row["token"]), int(row["order_id"]), str(row["expires_at"]))
    if not hmac.compare_digest(expected, str(sig)):
        return None
    exp = parse_db_dt(str(row["expires_at"]))
    if not exp or exp <= iran_now():
        return None
    return row


def touch_portal_token(token: str) -> None:
    try:
        with db() as c:
            c.execute(
                "UPDATE portal_tokens SET last_viewed_at=? WHERE token=?", (now(), token)
            )
    except Exception:
        pass


def portal_page_html(row, order_row) -> str:
    title = html.escape(str(order_row["plan_title"] or "سرویس"))
    cfg = html.escape(str(order_row["delivered_config"] or ""))
    exp = html.escape(jalali_date(order_row["expires_at"]) if order_row["expires_at"] else "بدون انقضا")
    token_exp = html.escape(jalali_date(row["expires_at"]))
    return f"""<!doctype html>
<html lang="fa" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>
body{{font-family:system-ui,Tahoma,sans-serif;background:#0f172a;color:#e2e8f0;margin:0;padding:24px}}
.card{{max-width:720px;margin:0 auto;background:#1e293b;border-radius:16px;padding:24px}}
h1{{font-size:1.2rem;margin:0 0 12px}}
pre{{background:#0b1220;padding:16px;border-radius:12px;overflow:auto;direction:ltr;text-align:left;white-space:pre-wrap;word-break:break-all}}
button{{background:#22c55e;border:0;color:#052e16;font-weight:700;padding:10px 18px;border-radius:10px;cursor:pointer}}
.meta{{opacity:.8;font-size:.9rem;line-height:1.9}}
</style></head><body><div class="card">
<h1>🔐 {title}</h1>
<p class="meta">📅 پایان اعتبار سرویس: <b>{exp}</b><br>⏳ این لینک تا: <b>{token_exp}</b> معتبر است.</p>
<pre id="cfg">{cfg}</pre>
<button onclick="navigator.clipboard.writeText(document.getElementById('cfg').innerText)">کپی کانفیگ</button>
</div></body></html>"""


class _PortalHandler(BaseHTTPRequestHandler):
    server_version = "ZankodePortal/1.0"

    def log_message(self, format, *args):  # keep access logs quiet/compact
        log.info("portal: " + format % args)

    def _send(self, code: int, body: str, content_type: str = "text/html; charset=utf-8"):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802 - stdlib name
        parsed = urlparse(self.path)
        if parsed.path == "/healthz":
            self._send(200, "ok", "text/plain; charset=utf-8")
            return
        if parsed.path == "/metrics":
            token = os.getenv("PORTAL_METRICS_TOKEN", "").strip()
            if token and (parse_qs(parsed.query).get("token") or [""])[0] != token:
                self._send(403, "forbidden\n", "text/plain; charset=utf-8")
                return
            try:
                from .observability import metrics_text

                body = metrics_text()
            except Exception:
                log.warning("metrics render failed", exc_info=True)
                body = ""
            self._send(200, body, "text/plain; version=0.0.4; charset=utf-8")
            return
        if not parsed.path.startswith("/p/"):
            self._send(404, "<h1>404</h1>")
            return
        token = parsed.path[3:].strip("/")
        sig = (parse_qs(parsed.query).get("s") or [""])[0]
        row = verify_portal_token(token, sig)
        if not row:
            self._send(403, "<h1>لینک نامعتبر یا منقضی شده است.</h1>")
            return
        order = get_order(int(row["order_id"]))
        if not order or str(order["status"]) != COMPLETED or not order["delivered_config"]:
            self._send(404, "<h1>سرویس در دسترس نیست.</h1>")
            return
        touch_portal_token(token)
        self._send(200, portal_page_html(row, order))


def start_portal_server(host: Optional[str] = None, port: Optional[int] = None):
    """Start the portal HTTP server once; returns its base URL or None."""
    global _SERVER, _THREAD
    if _SERVER is not None:
        return f"http://{_SERVER.server_address[0]}:{_SERVER.server_address[1]}"
    host = host or os.getenv("PORTAL_LISTEN_HOST", "0.0.0.0").strip() or "0.0.0.0"
    port = int(port or os.getenv("PORTAL_LISTEN_PORT", "8088") or 8088)
    try:
        server = ThreadingHTTPServer((host, port), _PortalHandler)
    except OSError as exc:
        log.error("portal server could not bind %s:%s: %s", host, port, exc)
        return None
    _SERVER = server
    _THREAD = threading.Thread(target=server.serve_forever, name="portal-http", daemon=True)
    _THREAD.start()
    log.info("config portal listening on http://%s:%s", host, port)
    return f"http://{host}:{port}"


def stop_portal_server() -> None:
    global _SERVER, _THREAD
    server, _SERVER = _SERVER, None
    _THREAD = None
    if server is not None:
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass


def maybe_start_portal_server():
    flag = os.getenv("PORTAL_ENABLED", os.getenv("PORTAL_AUTOSTART", "")).strip().lower()
    if flag in {"1", "true", "yes", "on"}:
        return start_portal_server()
    # Also start when the operator configured a public base URL for it.
    if setting("portal_base_url", "").strip():
        return start_portal_server()
    return None
