# -*- coding: utf-8 -*-
"""Date/time, formatting, validation, and small utility helpers."""

from .config import *
import asyncio

def iran_now() -> datetime:
    return datetime.now(IRAN_TZ)

def now() -> str:
    return iran_now().strftime("%Y-%m-%d %H:%M:%S")

def parse_db_dt(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=IRAN_TZ)
    except (TypeError, ValueError):
        return None

def db_dt(value: datetime) -> str:
    return value.astimezone(IRAN_TZ).strftime("%Y-%m-%d %H:%M:%S")

def gregorian_to_jalali(gy: int, gm: int, gd: int) -> tuple[int, int, int]:
    gdm = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy2 = gy + 1 if gm > 2 else gy
    days = (
        355666 + 365 * gy + (gy2 + 3) // 4
        - (gy2 + 99) // 100 + (gy2 + 399) // 400
        + gd + gdm[gm - 1]
    )
    jy = -1595 + 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm = 1 + days // 31
        jd = 1 + days % 31
    else:
        jm = 7 + (days - 186) // 30
        jd = 1 + (days - 186) % 30
    return jy, jm, jd

def jalali_to_gregorian(jy: int, jm: int, jd: int) -> tuple[int, int, int]:
    jy += 1595
    days = -355668 + (365 * jy) + ((jy // 33) * 8) + (((jy % 33) + 3) // 4) + jd
    if jm < 7:
        days += (jm - 1) * 31
    else:
        days += ((jm - 7) * 30) + 186
    gy = 400 * (days // 146097)
    days %= 146097
    if days > 36524:
        gy += 100 * ((days - 1) // 36524)
        days = (days - 1) % 36524
        if days >= 365:
            days += 1
    gy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        gy += (days - 1) // 365
        days = (days - 1) % 365
    gd = days + 1
    leap = gy % 4 == 0 and (gy % 100 != 0 or gy % 400 == 0)
    sal_a = [0, 31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    gm = 1
    while gm <= 12 and gd > sal_a[gm]:
        gd -= sal_a[gm]
        gm += 1
    return gy, gm, gd

def jalali_date(value: Optional[str] | datetime) -> str:
    dt = value if isinstance(value, datetime) else parse_db_dt(value)
    if not dt:
        return "—"
    jy, jm, jd = gregorian_to_jalali(dt.year, dt.month, dt.day)
    return f"{jy:04d}/{jm:02d}/{jd:02d}"

def jalali_month_bounds(value: datetime) -> tuple[datetime, datetime, str]:
    jy, jm, _ = gregorian_to_jalali(value.year, value.month, value.day)
    gy, gm, gd = jalali_to_gregorian(jy, jm, 1)
    start = datetime(gy, gm, gd, tzinfo=IRAN_TZ)
    if jm == 12:
        njy, njm = jy + 1, 1
    else:
        njy, njm = jy, jm + 1
    egy, egm, egd = jalali_to_gregorian(njy, njm, 1)
    end = datetime(egy, egm, egd, tzinfo=IRAN_TZ)
    return start, end, f"{jy:04d}-{jm:02d}"

async def time_ir_now() -> tuple[datetime, str]:
    """Return Tehran wall-clock time without an external HTTP dependency.

    Production hosts should keep their system clock synchronized (NTP/systemd-timesyncd).
    The async signature is retained for backward compatibility with existing handlers.
    """
    return iran_now(), "server-tehran"

def ts() -> int:
    return int(time.time())

def esc(v: Any) -> str:
    return html.escape(str(v or ""))

def money(v: int) -> str:
    return f"{int(v):,} تومان"

def normalize_digits(s: str) -> str:
    return s.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))

def to_int(s: str) -> Optional[int]:
    s = normalize_digits(str(s)).replace(",", "").replace("٬", "").replace(" ", "")
    if not re.fullmatch(r"-?\d+", s):
        return None
    try:
        return int(s)
    except ValueError:
        return None

PERSIAN_RE = re.compile(r"[\u0600-\u06FF]")

LRI = "\u2066"   # LEFT-TO-RIGHT ISOLATE
PDI = "\u2069"   # POP DIRECTIONAL ISOLATE


# Runs of characters that the bidi algorithm treats as left-to-right.
# Emoji, Persian letters and Persian digits are deliberately excluded so they
# keep their own direction.
_LTR_RUN = re.compile(
    r"[A-Za-z0-9]"
    r"[A-Za-z0-9 \u00a0.,:/@_#%+=&?()\[\]-]*"
    r"[A-Za-z0-9]"
    r"|[A-Za-z0-9]"
)

# Regions that must never be touched: HTML tags, copyable code, and text that
# is already isolated.
# Order matters: the paired copy-target blocks must win over the generic tag
# pattern, otherwise only the opening tag is skipped and the contents get
# rewritten.
_SKIP = re.compile(
    r"<code[^>]*>.*?</code>"         # copy targets (configs, links)
    r"|<pre[^>]*>.*?</pre>"
    r"|<[^>]+>"                      # any other tag
    r"|\u2066.*?\u2069",             # already isolated
    re.S | re.I,
)


def rtl_safe(text) -> str:
    """Isolate LTR runs so they survive the bidi algorithm inside RTL text.

    Telegram renders each message with the Unicode bidi algorithm. A label like
    "حجم: 500 MB" splits into "MB 500" without an isolate because the number and
    the Latin unit form their own run. Wrapping every LTR run in LRI...PDI keeps
    it contiguous and in reading order.

    HTML tags and ``<code>``/``<pre>`` contents are left untouched: tags would
    break, and users copy configs and links out of code blocks, where an
    invisible U+2066 would corrupt the value. The function is idempotent.
    """
    s = str(text if text is not None else "")
    if not s:
        return s
    if not PERSIAN_RE.search(s):
        return s

    out = []
    last = 0
    for m in _SKIP.finditer(s):
        out.append(_isolate_runs(s[last:m.start()]))
        out.append(m.group(0))
        last = m.end()
    out.append(_isolate_runs(s[last:]))
    return "".join(out)


def _isolate_runs(chunk: str) -> str:
    """Wrap each LTR run in `chunk` with LRI...PDI, trimming edge spaces."""
    if not chunk:
        return chunk

    def repl(m):
        run = m.group(0)
        core = run.strip()
        if not core:
            return run
        lead = run[: len(run) - len(run.lstrip())]
        trail = run[len(run.rstrip()):]
        return f"{lead}{LRI}{core}{PDI}{trail}"

    return _LTR_RUN.sub(repl, chunk)


def ltr(text) -> str:
    """Wrap a mixed-direction fragment so it renders in order inside RTL text.

    Persian text is RTL, but "500 MB" / "12:30" / IPs are LTR. Without an
    isolate the bidi algorithm reorders them against the surrounding words and
    a label like "(500 MB • 12 ساعت)" displays as garbage. Telegram renders the
    isolate correctly and it is invisible in plain text.
    """
    return f"{LRI}{text}{PDI}"


def to_float(s) -> Optional[float]:
    """Parse a decimal number, tolerating Persian digits, commas and spaces.

    Used for quotas and durations that may be fractional (0.5 GB, 0.5 days).
    """
    s = normalize_digits(str(s))
    s = s.replace(",", "").replace("٬", "").replace(" ", "").strip()
    if not s:
        return None
    if not re.fullmatch(r"-?\d+(\.\d+)?", s):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_size_gb(text) -> Optional[float]:
    """Parse a quota into GB, accepting unit suffixes.

    "500M"/"500MB" -> 0.4883 GB (so it reads back as 500 MB)
    "0.5G"/"0.5"/"2" -> GB as given. 0 means unlimited.
    Binary units are used throughout (1 GB = 1024 MB), matching the panel.
    """
    raw = normalize_digits(str(text or "")).replace(",", "").replace("٬", "").replace(" ", "").strip().lower()
    if not raw:
        return None
    mult = 1.0
    for suffix, factor in (("mb", 1 / 1024), ("gb", 1.0), ("m", 1 / 1024), ("g", 1.0), ("t", 1024.0)):
        if raw.endswith(suffix):
            raw = raw[: -len(suffix)]
            mult = factor
            break
    value = to_float(raw)
    if value is None or value < 0:
        return None
    return value * mult


def parse_days(text) -> Optional[float]:
    """Parse a duration into days, accepting hour suffixes.

    "12h" -> 0.5, "30m" -> 0.0208, "0.5" -> 0.5, "2" -> 2.
    """
    raw = normalize_digits(str(text or "")).replace(" ", "").strip().lower()
    if not raw:
        return None
    mult = 1.0
    for suffix, factor in (("days", 1.0), ("day", 1.0), ("d", 1.0), ("hours", 1 / 24), ("hour", 1 / 24), ("h", 1 / 24), ("m", 1 / 1440)):
        if raw.endswith(suffix):
            raw = raw[: -len(suffix)]
            mult = factor
            break
    value = to_float(raw)
    if value is None or value < 0:
        return None
    return value * mult


def fmt_gb(gb) -> str:
    """Human-readable size: 0.5 GB -> '500 MB', 2 -> '2 GB', 0 -> unlimited."""
    try:
        value = float(gb or 0)
    except (TypeError, ValueError):
        value = 0.0
    if value <= 0:
        return "نامحدود"
    if value < 1:
        return f"{int(round(value * 1024))} MB"
    if value == int(value):
        return f"{int(value)} GB"
    return f"{value:g} GB"


def fmt_days(days) -> str:
    """Human-readable duration: 0.5 -> '12 ساعت', 1 -> '1 روز', 1.5 -> '1.5 روز'."""
    try:
        value = float(days or 0)
    except (TypeError, ValueError):
        value = 0.0
    if value <= 0:
        return "—"
    if value < 1:
        hours = value * 24
        return f"{int(round(hours))} ساعت"
    if value == int(value):
        return f"{int(value)} روز"
    return f"{value:g} روز"


def brand() -> str:
    """Shop name for user-facing text; falls back to the upstream default."""
    try:
        from .storage import setting
        return (setting("shop_name", "") or "").strip() or "Zankode VPN"
    except Exception:
        return "Zankode VPN"


def is_admin(uid: Optional[int]) -> bool:
    """True for any granted role: owner, admin or support.

    Backed by ``storage.role_of`` (imported lazily: storage imports this module),
    so a revoke takes effect on the next call instead of at restart.
    """
    if not uid:
        return False
    try:
        from .roles import role_of
        return role_of(uid) is not None
    except Exception:
        # Fail closed: a broken role lookup must never widen access.
        return bool(ADMIN_USER_ID and int(uid) == int(ADMIN_USER_ID))

def validate_config():
    if not BOT_TOKEN.strip():
        raise RuntimeError("BOT_TOKEN خالی است.")
    if not isinstance(ADMIN_USER_ID, int) or ADMIN_USER_ID <= 0:
        raise RuntimeError("ADMIN_USER_ID باید آیدی عددی ادمین باشد.")

def divider() -> str:
    return "━━━━━━━━━━━━━━━━━━"

def username_text(username: Optional[str]) -> str:
    return f"@{username}" if username else "ندارد"



def human_bytes(value: int) -> str:
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = 0
    if n < 0:
        return "نامحدود"
    units = ["B", "KB", "MB", "GB", "TB", "PB"]
    size = float(max(0, n))
    for unit in units:
        if size < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.2f} {unit}"
        size /= 1024
    return f"{size:.2f} PB"


async def run_in_thread(fn, *args, **kwargs):
    """Run a blocking call (SQLite/Postgres query, report, file build) off the event loop.

    Storage helpers are synchronous; calling them straight from a handler blocks
    Telegram update processing for the whole query. Heavy operations route
    through this helper instead.
    """
    return await asyncio.to_thread(fn, *args, **kwargs)
