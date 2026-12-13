# -*- coding: utf-8 -*-
"""RTL rendering: the bidi algorithm must not split Latin/numeric fragments.

`python-bidi` is a test-only dependency; it provides the real Unicode bidi
implementation used here as ground truth. The class that needs it is skipped
when it is absent, so the default suite still runs.
"""
import re
import unittest

from zankode.utils import LRI, PDI, rtl_safe

try:
    from bidi import get_display
except ImportError:                       # pragma: no cover
    get_display = None


def fragments_intact(rendered, fragments):
    """Every fragment must survive rendering contiguously."""
    plain = rendered.replace(LRI, "").replace(PDI, "")
    return all(f in plain for f in fragments)


CASES = [
    ("size",      "📊 حجم: 500 MB",                          ["500 MB"]),
    ("test-acct", "🧪 اکانت تست (500 MB • 12 ساعت)",          ["500 MB", "12"]),
    ("expiry",    "📅 انقضا: 2026-01-15 14:30",              ["2026-01-15 14:30"]),
    ("speed",     "⚡ سرعت: 1.5 MB/s",                        ["1.5 MB/s"]),
    ("used-of",   "📊 حجم: 1.2 GB از نامحدود",               ["1.2 GB"]),
    ("range",     "حجم مصرفی: 1.2 GB از 2 GB (باقی: 800 MB)",
                  ["1.2 GB", "2 GB", "800 MB"]),
    ("inbound",   "🔌 اینباند: 1, 2, 3",                      ["1, 2, 3"]),
    ("price",     "💰 قیمت: 120,000 تومان",                   ["120,000"]),
    ("uuid",      "🆔 شناسه: 10a9adab-841b",                 ["10a9adab-841b"]),
    ("ip",        "🌐 IP: 13.141.112.17",                     ["13.141.112.17"]),
    ("three",     "📊 حجم: 500 MB • 📱 IP: 1 • 📅 30 روز",    ["500 MB"]),
]


@unittest.skipUnless(get_display, "python-bidi not installed")
class FragmentContiguityTests(unittest.TestCase):
    """Without isolation these fragments are reordered by the bidi algorithm."""

    def test_fragments_stay_contiguous(self):
        for label, msg, frags in CASES:
            with self.subTest(label):
                rendered = get_display(rtl_safe(msg), base_dir="R")
                self.assertTrue(fragments_intact(rendered, frags),
                                f"{label}: {rendered!r}")

    def test_unisolated_text_really_breaks(self):
        """Guards the test itself: the problem exists without the fix."""
        broken = [label for label, msg, frags in CASES
                  if not fragments_intact(get_display(msg, base_dir="R"), frags)]
        self.assertTrue(broken, "expected at least one case to reorder unisolated")


class CopyTargetTests(unittest.TestCase):
    """Isolates must never leak into values users copy out."""

    CFG = ("vless://10a9adab-841b@pay.happypaste.ir:443"
           "?type=xhttp&path=/api#HappyGig")

    def test_code_block_untouched(self):
        out = rtl_safe(f"🔗 کانفیگ شما:\n<code>{self.CFG}</code>")
        self.assertIn(self.CFG, out)
        self.assertNotIn(LRI, out)

    def test_pre_block_untouched(self):
        out = rtl_safe(f"🔗 لینک:\n<pre>{self.CFG}</pre>")
        self.assertIn(self.CFG, out)
        self.assertNotIn(LRI, out)

    def test_subscription_url_untouched(self):
        url = "https://pay.happypaste.ir/api/v2/payments/sessions/3d2e4b888939bbf5"
        out = rtl_safe(f"🔗 لینک اشتراک:\n<code>{url}</code>")
        self.assertIn(url, out)


class HtmlStructureTests(unittest.TestCase):
    """Isolation must not touch tags, attributes or custom emoji."""

    def _tags(self, s):
        return re.findall(r"<[^>]+>", s)

    def test_tags_survive(self):
        for msg in (
            "📊 حجم: <b>500 MB</b>",
            "کد: <code>abc-123</code>",
            '<a href="https://x.ir/a">لینک 500 MB</a>',
            '<tg-emoji emoji-id="123">📊</tg-emoji> حجم: 500 MB',
        ):
            with self.subTest(msg=msg):
                self.assertEqual(self._tags(msg), self._tags(rtl_safe(msg)))


class IdempotenceTests(unittest.TestCase):
    def test_second_pass_is_noop(self):
        once = rtl_safe("📊 حجم: 500 MB • 📱 IP: 1")
        self.assertEqual(once, rtl_safe(once))

    def test_non_persian_untouched(self):
        for msg in ("Speed: 500 MB", "", "سلام دنیا"):
            self.assertEqual(msg, rtl_safe(msg))

    def test_none_is_empty(self):
        self.assertEqual("", rtl_safe(None))
