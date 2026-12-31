# -*- coding: utf-8 -*-
"""QR rendering helper (skipped when the optional qrcode package is missing)."""

from __future__ import annotations

import unittest

from zankode.features import qr

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@unittest.skipUnless(qr.available(), "qrcode package not installed in this image")
class QrRenderTests(unittest.TestCase):
    def test_returns_png_bytes(self):
        blob = qr.qr_png("https://sub.example.com/sub/abc123")
        self.assertTrue(blob.startswith(PNG_MAGIC))
        self.assertGreater(len(blob), 100)

    def test_different_payloads_differ(self):
        a = qr.qr_png("https://sub.example.com/sub/one")
        b = qr.qr_png("https://sub.example.com/sub/two")
        self.assertNotEqual(a, b)

    def test_empty_payload_raises(self):
        with self.assertRaises(ValueError):
            qr.qr_png("")
        with self.assertRaises(ValueError):
            qr.qr_png("   ")

    def test_oversized_payload_raises(self):
        with self.assertRaises(ValueError):
            qr.qr_png("https://x/" + "a" * (qr.MAX_PAYLOAD_CHARS + 5))

    def test_bytes_or_none_never_raises(self):
        self.assertIsNotNone(qr.qr_bytes_or_none("https://sub.example.com/sub/x"))
        self.assertIsNone(qr.qr_bytes_or_none(""))


class QrAvailabilityTests(unittest.TestCase):
    def test_available_is_bool(self):
        self.assertIsInstance(qr.available(), bool)


if __name__ == "__main__":
    unittest.main()
