#!/usr/bin/env python3
"""Minimal payment-gateway storefront + checkout API (decoy).

Serves a plausible Iranian hosted-checkout product. No data is stored or logged.
"""
import json
import os
import random
import re
import time
import uuid
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = "0.0.0.0"
PORT = int(os.environ.get("PORT", "8080"))
PANEL_PATH = os.environ.get("PANEL_PATH", "").rstrip("/")   # e.g. /merchant/console
BRAND = "HappyPay"
BRAND_FA = "هپی‌پی"

# ---- merchant console gate (forwardAuth) -------------------------------------
GATE_SECRET = os.environ.get("GATE_SECRET", "").encode()
GATE_USER = os.environ.get("GATE_USER", "merchant")
GATE_PASS = os.environ.get("GATE_PASS", "")
GATE_COOKIE = "mp_sess"
GATE_TTL = 12 * 3600


def gate_token(user):
    exp = int(time.time()) + GATE_TTL
    payload = f"{user}:{exp}"
    sig = hmac.new(GATE_SECRET, payload.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{payload}:{sig}"


def gate_valid(token):
    if not token or not GATE_SECRET:
        return False
    parts = token.split(":")
    if len(parts) != 3:
        return False
    user, exp, sig = parts
    if not exp.isdigit() or int(exp) < time.time():
        return False
    expected = hmac.new(GATE_SECRET, f"{user}:{exp}".encode(), hashlib.sha256).hexdigest()[:32]
    return hmac.compare_digest(sig, expected) and user == GATE_USER


def cookie_value(header, name):
    for part in (header or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == name:
            return v
    return ""


GIF_1PX = (b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!"
           b"\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;")

CSS = """
:root{--ink:#101828;--mut:#667085;--line:#e4e7ec;--acc:#0f766e;--bg:#fcfcfd}
*{box-sizing:border-box}
body{margin:0;font-family:Vazirmatn,Tahoma,-apple-system,Segoe UI,sans-serif;background:var(--bg);color:var(--ink);line-height:1.7}
header{border-bottom:1px solid var(--line);background:#fff}
.wrap{max-width:1080px;margin:0 auto;padding:0 24px}
nav{display:flex;align-items:center;gap:28px;height:68px}
.logo{font-weight:700;font-size:19px;letter-spacing:-.3px}
.logo span{color:var(--acc)}
nav a{color:var(--mut);text-decoration:none;font-size:14px}
nav a:hover{color:var(--ink)}
.btn{display:inline-block;background:var(--acc);color:#fff;padding:10px 20px;border-radius:8px;text-decoration:none;font-size:14px;border:0;cursor:pointer}
.btn.ghost{background:#fff;color:var(--ink);border:1px solid var(--line)}
main{padding:56px 0}
h1{font-size:34px;line-height:1.35;margin:0 0 14px;letter-spacing:-.6px}
h2{font-size:22px;margin:36px 0 12px}
p.lead{color:var(--mut);font-size:16px;max-width:640px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:18px;margin-top:34px}
.card{background:#fff;border:1px solid var(--line);border-radius:12px;padding:20px}
.card h3{margin:0 0 6px;font-size:15px}
.card p{margin:0;color:var(--mut);font-size:13.5px}
footer{border-top:1px solid var(--line);margin-top:64px;padding:26px 0;color:var(--mut);font-size:13px;background:#fff}
footer .wrap{display:flex;flex-wrap:wrap;gap:18px;justify-content:space-between}
code{background:#f2f4f7;padding:2px 6px;border-radius:5px;font-size:13px;direction:ltr;display:inline-block}
pre{background:#101828;color:#e4e7ec;padding:16px;border-radius:10px;overflow:auto;direction:ltr;text-align:left;font-size:13px}
table{width:100%;border-collapse:collapse;font-size:14px;background:#fff;border:1px solid var(--line);border-radius:10px}
th,td{padding:10px 14px;border-bottom:1px solid var(--line);text-align:right}
th{color:var(--mut);font-weight:500;font-size:13px}
.form{max-width:440px;background:#fff;border:1px solid var(--line);border-radius:12px;padding:24px}
.form label{display:block;font-size:13px;color:var(--mut);margin:14px 0 6px}
.form input{width:100%;padding:11px 13px;border:1px solid var(--line);border-radius:8px;font-size:14px;direction:ltr;text-align:left;font-family:inherit}
.amt{font-size:26px;font-weight:700;margin:0 0 4px}
.ok{color:#067647}.bad{color:#b42318}
.tag{display:inline-block;font-size:12px;padding:3px 9px;border-radius:99px;background:#ecfdf3;color:#067647;border:1px solid #abefc6}
"""


def page(title, body, code=200):
    return code, "text/html; charset=utf-8", f"""<!doctype html>
<html lang="fa" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} — {BRAND}</title>
<meta name="description" content="درگاه پرداخت اینترنتی {BRAND} — پذیرش پرداخت آنلاین برای کسب‌وکارها">
<link rel="icon" href="/assets/favicon.svg" type="image/svg+xml">
<style>{CSS}</style></head><body>
<header><div class="wrap"><nav>
<div class="logo">{BRAND}<span>.</span></div>
<a href="/">خانه</a><a href="/pricing">تعرفه‌ها</a><a href="/docs/api">مستندات API</a><a href="/status">وضعیت سرویس</a>
<div style="flex:1"></div>
<a class="btn ghost" href="/merchant">ورود پذیرندگان</a>
</nav></div></header>
<main><div class="wrap">{body}</div></main>
<footer><div class="wrap">
<div>{BRAND} — سامانه پرداخت اینترنتی<br><span style="font-size:12px">© ۱۴۰۵ تمامی حقوق محفوظ است</span></div>
<div><a href="/docs/api">API</a> · <a href="/status">Status</a> · <a href="mailto:support@happypaste.ir">پشتیبانی</a></div>
</div></footer></body></html>"""


HOME = f"""
<h1>پذیرش پرداخت آنلاین، بدون پیچیدگی</h1>
<p class="lead">{BRAND_FA} یک درگاه پرداخت اینترنتی برای کسب‌وکارهای آنلاین است. یک لینک پرداخت بسازید،
مشتری را به صفحه‌ی امن هدایت کنید و تسویه را در همان روز کاری دریافت کنید.</p>
<a class="btn" href="/checkout/demo">مشاهده‌ی صفحه‌ی پرداخت نمونه</a>
<div class="grid">
<div class="card"><h3>درگاه میزبانی‌شده</h3><p>صفحه‌ی پرداخت آماده با پشتیبانی از ۳D Secure، بدون نیاز به طراحی.</p></div>
<div class="card"><h3>API ساده</h3><p>ساخت نشست پرداخت با یک درخواست POST و دریافت وضعیت با GET.</p></div>
<div class="card"><h3>تسویه‌ی روزانه</h3><p>واریز خودکار به حساب بانکی، با گزارش تسویه‌ی قابل دانلود.</p></div>
<div class="card"><h3>گواهی PCI</h3><p>اطلاعات کارت هرگز روی سرورهای فروشنده ذخیره نمی‌شود.</p></div>
</div>
<h2>شروع سریع</h2>
<pre>curl -X POST https://pay.happypaste.ir/api/v1/payments \\
  -H 'content-type: application/json' \\
  -d '{{"amount": 250000, "currency": "IRR", "card": "4242424242424242"}}'</pre>
"""

PRICING = """
<h1>تعرفه‌ها</h1>
<p class="lead">کارمزد بر اساس حجم تراکنش ماهانه محاسبه می‌شود. بدون هزینه‌ی راه‌اندازی.</p>
<table><tr><th>پلن</th><th>تراکنش ماهانه</th><th>کارمزد</th></tr>
<tr><td>شروع</td><td>تا ۱٬۰۰۰</td><td>۰٫۹٪</td></tr>
<tr><td>رشد</td><td>تا ۱۰٬۰۰۰</td><td>۰٫۷٪</td></tr>
<tr><td>سازمانی</td><td>بیش از ۱۰٬۰۰۰</td><td>تماس بگیرید</td></tr></table>
"""

DOCS = """
<h1>مستندات API</h1>
<p class="lead">نسخه‌ی ۲ — پایه‌ی مسیر: <code>https://pay.happypaste.ir/api/v2</code></p>
<h2>احراز هویت</h2>
<p>هر درخواست باید هدر <code>Authorization: Bearer &lt;merchant_key&gt;</code> داشته باشد.</p>
<h2>ساخت نشست پرداخت</h2>
<pre>POST /api/v1/payments
{"amount":250000,"currency":"IRR","callback_url":"https://shop.example/cb"}</pre>
<h2>دریافت وضعیت</h2>
<pre>GET /api/v1/sessions/{session_id}</pre>
<h2>کدهای خطا</h2>
<table><tr><th>کد</th><th>معنی</th></tr>
<tr><td>400</td><td>درخواست نامعتبر</td></tr>
<tr><td>402</td><td>پرداخت رد شد</td></tr>
<tr><td>429</td><td>تعداد درخواست بیش از حد</td></tr></table>
"""


def merchant_page(logged_in=False, error=""):
    """Merchant console sign-in. Posts to /merchant/_auth, which sets the gate cookie."""
    console = (PANEL_PATH + "/") if PANEL_PATH else "/"
    if logged_in:
        body = f"""<h1>کنسول پذیرنده</h1>
<p class="lead">نشست فعال است.</p>
<div class="form">
<a class="btn" style="display:block;text-align:center" href="{console}">ورود به کنسول</a>
<a class="btn ghost" style="display:block;text-align:center;margin-top:10px" href="/merchant/_logout">خروج</a>
</div>"""
        return body
    msg = f'<p style="font-size:13px;margin-bottom:0;color:#b42318">{error}</p>' if error else \
          '<p style="font-size:13px;margin-bottom:0;color:#667085">با شناسه‌ی پذیرنده وارد شوید.</p>'
    return f"""<h1>ورود پذیرندگان</h1>
<p class="lead">برای مدیریت تراکنش‌ها، تسویه‌ها و کلیدهای API وارد کنسول پذیرنده شوید.</p>
<form class="form" method="post" action="/merchant/_auth">
<label>شناسه‌ی پذیرنده</label><input name="username" id="mid" placeholder="MID-000000" autocomplete="username" required>
<label>گذرواژه</label><input name="password" id="pw" type="password" autocomplete="current-password" required>
<button class="btn" style="margin-top:20px;width:100%">ورود به کنسول</button>
{msg}
</form>"""


def status_page():
    rows = "".join(
        f"<tr><td>{n}</td><td><span class='tag'>عملیاتی</span></td><td>{v}</td></tr>"
        for n, v in [
            ("درگاه پرداخت", "۹۹٫۹۸٪"),
            ("API", "۹۹٫۹۹٪"),
            ("صفحه‌ی پرداخت", "۹۹٫۹۷٪"),
            ("وب‌هوک", "۹۹٫۹۵٪"),
        ]
    )
    return f"""<h1>وضعیت سرویس</h1>
<p class="lead">۹۰ روز گذشته — آخرین به‌روزرسانی: امروز</p>
<table><tr><th>سرویس</th><th>وضعیت</th><th>دسترس‌پذیری</th></tr>{rows}</table>"""


def checkout(sid):
    amount = random.choice([250_000, 1_200_000, 4_900_000, 89_000])
    return f"""<h1>صفحه‌ی پرداخت</h1>
<p class="lead">پذیرنده: فروشگاه نمونه — شناسه‌ی نشست: <code>{sid}</code></p>
<div class="form">
<p class="amt">{amount:,} ریال</p>
<p style="color:#667085;font-size:13px;margin-top:0">مبلغ قابل پرداخت</p>
<label>شماره کارت</label><input id="card" placeholder="0000 0000 0000 0000" inputmode="numeric" maxlength="19">
<label>CVV2</label><input id="cvv" placeholder="***" maxlength="4">
<label>تاریخ انقضا</label><input id="exp" placeholder="MM/YY" maxlength="5">
<button class="btn" style="margin-top:20px;width:100%" onclick="pay()">پرداخت</button>
<p id="msg" style="font-size:13px;margin-bottom:0"></p>
</div>
<script>
function pay(){{
  var c=document.getElementById('card').value.replace(/\\D/g,'');
  var m=document.getElementById('msg');
  m.textContent='در حال اتصال به درگاه بانک…';m.className='';
  fetch('/api/v1/payments',{{method:'POST',headers:{{'content-type':'application/json'}},
    body:JSON.stringify({{card:c,amount:{amount},session:'{sid}'}})}})
   .then(function(r){{return r.json().then(function(j){{return [r.status,j]}})}})
   .then(function(a){{
     if(a[0]===200){{m.textContent='پرداخت با موفقیت انجام شد. کد پیگیری: '+a[1].reference;m.className='ok';}}
     else{{m.textContent=(a[1].message||'پرداخت انجام نشد.')+' (کد '+a[1].code+')';m.className='bad';}}
   }}).catch(function(){{m.textContent='خطا در ارتباط با درگاه.';m.className='bad';}});
}}
</script>"""


def luhn(number):
    if not number.isdigit() or not 12 <= len(number) <= 19:
        return False
    total = 0
    for i, ch in enumerate(reversed(number)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def gateway_response(body):
    card = re.sub(r"\D", "", str(body.get("card", "")))
    if not card:
        return 400, {"code": "invalid_request", "message": "شماره کارت ارسال نشده است."}
    if not luhn(card):
        return 400, {"code": "invalid_card", "message": "شماره کارت نامعتبر است."}
    if card.startswith(("5022", "6037", "6104")):
        return 402, {"code": "do_not_honor", "message": "تراکنش از سوی بانک صادرکننده رد شد."}
    if card.startswith(("4000", "4001")):
        return 402, {"code": "insufficient_funds", "message": "موجودی کافی نیست."}
    if card.startswith("4111"):
        return 402, {"code": "expired_card", "message": "کارت منقضی شده است."}
    return 200, {
        "status": "captured",
        "reference": "".join(random.choices("0123456789", k=12)),
        "amount": body.get("amount"),
        "currency": "IRR",
        "redirect_url": "/pay/%s/3ds" % uuid.uuid4().hex[:12],
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "happypay"
    sys_version = ""

    def log_message(self, fmt, *args):  # no body, no card data
        pass

    def _send(self, code, ctype, body, extra=None):
        raw = body.encode() if isinstance(body, str) else body
        headers = {
            "content-type": ctype,
            "content-length": str(len(raw)),
            "cache-control": "no-store" if "/api/" in self.path else "public, max-age=60",
            "x-content-type-options": "nosniff",
            "x-frame-options": "SAMEORIGIN",
            "referrer-policy": "strict-origin-when-cross-origin",
            "strict-transport-security": "max-age=15552000",
        }
        for k, v in (extra or {}).items():
            headers[k.lower()] = v
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        if raw:
            self.wfile.write(raw)

    def _json(self, code, obj):
        self._send(code, "application/json; charset=utf-8", json.dumps(obj, ensure_ascii=False))

    def do_GET(self):
        p = self.path.split("?")[0]
        time.sleep(random.uniform(0.08, 0.22))
        if p == "/health":
            return self._send(200, "text/plain", "ok")
        # Analytics beacon used by the interstitial page (keeps the panel path plausible).
        if p == "/_an/p.gif":
            return self._send(200, "image/gif", GIF_1PX, {"cache-control": "no-store"})
        if p == "/robots.txt":
            return self._send(200, "text/plain", "User-agent: *\nDisallow: /api/\nDisallow: /pay/\nAllow: /\n")
        if p == "/.well-known/security.txt":
            return self._send(200, "text/plain",
                              "Contact: mailto:security@happypaste.ir\nExpires: 2027-12-31T00:00:00Z\nPreferred-Languages: fa, en\n")
        if p == "/assets/favicon.svg":
            return self._send(200, "image/svg+xml",
                              '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
                              '<rect width="32" height="32" rx="8" fill="#0f766e"/>'
                              '<path d="M9 22V10h7a4 4 0 0 1 0 8h-4v4z" fill="#fff"/></svg>')
        if p == "/":
            return self._send(*page("درگاه پرداخت", HOME))
        if p == "/merchant":
            ok = gate_valid(cookie_value(self.headers.get("Cookie"), GATE_COOKIE))
            return self._send(*page("ورود پذیرندگان", merchant_page(logged_in=ok)))
        if p == "/merchant/_logout":
            return self._send(302, "text/plain", "", {
                "location": "/merchant",
                "set-cookie": f"{GATE_COOKIE}=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Lax",
            })
        if p == "/_gate":
            # Traefik forwardAuth endpoint. Only meaningful when called by the proxy.
            if not self.headers.get("X-Forwarded-Uri"):
                return self._send(404, "text/plain", "not found")
            ok = gate_valid(cookie_value(self.headers.get("Cookie"), GATE_COOKIE))
            if ok:
                return self._send(200, "text/plain", "", {
                    "x-gate-user": GATE_USER,
                    "cache-control": "no-store",
                })
            body = page("ورود پذیرندگان", merchant_page())
            return self._send(401, body[1], body[2], {
                "www-authenticate": 'FormBased realm="merchant console"',
                "x-gate-login": "/merchant",
                "cache-control": "no-store",
            })
        if p == "/pricing":
            return self._send(*page("تعرفه‌ها", PRICING))
        if p == "/docs/api":
            return self._send(*page("مستندات", DOCS))
        if p == "/status":
            return self._send(*page("وضعیت سرویس", status_page()))
        if p.startswith("/checkout/"):
            return self._send(*page("پرداخت", checkout(p.rsplit("/", 1)[-1])))
        if p.startswith("/pay/") and p.endswith("/3ds"):
            time.sleep(random.uniform(1.5, 3.0))
            return self._send(*page("تأیید ۳D Secure",
                                    "<h1>در حال تأیید با بانک</h1><p class='lead'>اتصال به سرور بانک صادرکننده… "
                                    "این صفحه به‌طور خودکار بسته می‌شود.</p>"))
        m = re.fullmatch(r"/api/v1/sessions/([A-Za-z0-9_-]{4,40})", p)
        if m:
            sid = m.group(1)
            return self._json(200, {
                "id": sid, "status": random.choice(["open", "captured", "expired"]),
                "amount": random.choice([250000, 1200000]), "currency": "IRR",
                "merchant": "shop-demo", "created_at": "2026-12-12T08:14:02Z",
                "expires_at": "2026-12-12T08:29:02Z",
            })
        if p.startswith("/api/"):
            return self._json(404, {"code": "not_found", "message": "مسیر مورد نظر یافت نشد."})
        return self._send(*page("صفحه یافت نشد",
                                "<h1>۴۰۴</h1><p class='lead'>صفحه‌ای که دنبال آن بودید وجود ندارد.</p>", 404))

    def do_POST(self):
        p = self.path.split("?")[0]
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length) if length else b""
        if p == "/merchant/_auth":
            return self._gate_auth(raw)
        if p == "/api/v1/payments":
            try:
                body = json.loads(raw or b"{}")
            except Exception:
                return self._json(400, {"code": "invalid_request", "message": "بدنه‌ی درخواست JSON نیست."})
            code, obj = gateway_response(body)
            return self._json(code, obj)
        if p.startswith("/api/"):
            return self._json(404, {"code": "not_found", "message": "مسیر مورد نظر یافت نشد."})
        return self._send(*page("روش مجاز نیست",
                                "<h1>۴۰۵</h1><p class='lead'>این متد برای این مسیر مجاز نیست.</p>", 405))

    def _gate_auth(self, raw):
        """Validate merchant credentials, then issue the signed gate cookie."""
        ctype = (self.headers.get("content-type") or "").lower()
        user = pw = ""
        if "json" in ctype:
            try:
                body = json.loads(raw or b"{}")
                user = str(body.get("username", ""))
                pw = str(body.get("password", ""))
            except Exception:
                pass
        else:
            from urllib.parse import parse_qs
            form = parse_qs(raw.decode(errors="replace"))
            user = (form.get("username") or [""])[0]
            pw = (form.get("password") or [""])[0]

        time.sleep(random.uniform(0.25, 0.6))          # same shape as a real login

        if not GATE_PASS or not (
            hmac.compare_digest(user, GATE_USER) and hmac.compare_digest(pw, GATE_PASS)
        ):
            body = page("ورود پذیرندگان",
                        merchant_page(error="شناسه یا گذرواژه نادرست است."))
            return self._send(body[0], body[1], body[2],
                              {"cache-control": "no-store"})

        token = gate_token(user)
        return self._send(302, "text/plain", "", {
            "location": (PANEL_PATH + "/") if PANEL_PATH else "/",
            "set-cookie": (f"{GATE_COOKIE}={token}; Path=/; Max-Age={GATE_TTL}; "
                           "Secure; HttpOnly; SameSite=Lax"),
            "cache-control": "no-store",
        })

    def do_HEAD(self):
        self.do_GET()


if __name__ == "__main__":
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
