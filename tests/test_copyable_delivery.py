# -*- coding: utf-8 -*-
"""Delivered content must stay copyable and forwardable.

Telegram's ``protect_content`` disables copy and forward on a message. It was
applied to every credential delivery, which broke the two things users actually
need to do: copy their own config, and forward a gift code to its recipient.

``PROTECT_CONTENT`` is the single switch; it defaults to off and these tests pin
both the default and the escape hatch.
"""
import pathlib
import unittest
from types import SimpleNamespace

from zankode import services


class _RecordingBot:
    def __init__(self):
        self.messages = []
        self.documents = []

    async def send_message(self, chat_id, text, **kwargs):
        self.messages.append({"chat_id": chat_id, "text": text, **kwargs})
        return SimpleNamespace()

    async def send_document(self, chat_id, document=None, **kwargs):
        self.documents.append({"chat_id": chat_id, **kwargs})
        return SimpleNamespace()


class CopyableDeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._saved = services.PROTECT_CONTENT

    def tearDown(self):
        services.PROTECT_CONTENT = self._saved

    def test_default_allows_copy_and_forward(self):
        self.assertFalse(
            services.PROTECT_CONTENT,
            "PROTECT_CONTENT must default to off or users cannot copy their config",
        )

    async def test_credential_message_is_not_protected(self):
        bot = _RecordingBot()
        await services.send_protected_credential(
            bot, 4242, "🔐 کانفیگ شما",
            "vless://10a9adab-841b@pay.happypaste.ir:443?type=xhttp", "cfg.txt")
        self.assertEqual(len(bot.messages), 1)
        sent = bot.messages[0]
        self.assertFalse(sent.get("protect_content"))
        self.assertIn("vless://", sent["text"])

    async def test_long_credential_file_is_not_protected(self):
        """The document fallback must be forwardable too."""
        bot = _RecordingBot()
        long_config = "vless://" + "a" * 4000
        await services.send_protected_credential(
            bot, 4242, "🔐 کانفیگ شما", long_config, "cfg.txt")
        self.assertEqual(len(bot.documents), 1)
        self.assertFalse(bot.documents[0].get("protect_content"))

    async def test_flag_can_be_turned_back_on(self):
        services.PROTECT_CONTENT = True
        bot = _RecordingBot()
        await services.send_protected_credential(
            bot, 4242, "🔐 کانفیگ شما", "vless://x@y:443", "cfg.txt")
        self.assertTrue(bot.messages[0].get("protect_content"))


class NoHardcodedProtectionTests(unittest.TestCase):
    """A new send site must not quietly reintroduce a hardcoded True."""

    def test_no_hardcoded_true_in_source(self):
        root = pathlib.Path(__file__).resolve().parents[1] / "zankode"
        offenders = []
        for path in root.rglob("*.py"):
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if "protect_content=True" in line:
                    offenders.append(f"{path.name}:{lineno}")
        self.assertEqual(offenders, [],
                         "use protect_content=PROTECT_CONTENT instead of hardcoding True")


if __name__ == "__main__":
    unittest.main()
