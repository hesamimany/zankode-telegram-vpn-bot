# -*- coding: utf-8 -*-
"""Tests for the forced channel-join gate."""

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from telegram.error import BadRequest

from zankode import forcejoin
from zankode.storage import set_setting


class ParseChannelTests(unittest.TestCase):
    def test_accepts_common_forms(self):
        cases = {
            "@mychan": "@mychan",
            "mychan": "@mychan",
            "t.me/mychan": "@mychan",
            "https://t.me/mychan": "@mychan",
            "http://t.me/mychan": "@mychan",
            "https://t.me/mychan?start=ref": "@mychan",
            "https://t.me/mychan/123": "@mychan",
            "  @mychan  ": "@mychan",
            "-1001234567890": "-1001234567890",
            "": "",
            "   ": "",
        }
        for raw, expected in cases.items():
            self.assertEqual(forcejoin.parse_channel(raw), expected, raw)

    def test_join_url_empty_for_private_channel(self):
        with patch.object(forcejoin, "force_join_channel", return_value="-1001234567890"):
            self.assertEqual(forcejoin.join_url(), "")

    def test_join_url_for_public_channel(self):
        with patch.object(forcejoin, "force_join_channel", return_value="@mychan"):
            self.assertEqual(forcejoin.join_url(), "https://t.me/mychan")


class IsMemberTests(unittest.TestCase):
    def setUp(self):
        forcejoin.invalidate()

    def _bot(self, status=None, raises=None):
        bot = MagicMock()
        if raises is not None:
            bot.get_chat_member = AsyncMock(side_effect=raises)
        else:
            member = MagicMock()
            member.status = status
            bot.get_chat_member = AsyncMock(return_value=member)
        return bot

    def test_no_channel_configured_allows(self):
        with patch.object(forcejoin, "force_join_channel", return_value=""):
            import asyncio
            self.assertTrue(asyncio.run(forcejoin.is_member(self._bot("member"), 1)))

    def test_member_states(self):
        import asyncio
        for status, expected in (
            ("creator", True), ("administrator", True), ("member", True),
            ("left", False), ("kicked", False), ("restricted", False),
        ):
            forcejoin.invalidate()
            with patch.object(forcejoin, "force_join_channel", return_value="@c"):
                got = asyncio.run(forcejoin.is_member(self._bot(status), 7))
            self.assertEqual(got, expected, status)

    def test_fails_open_on_telegram_error(self):
        """A bot that lost channel-admin rights must not lock every customer out."""
        import asyncio
        bot = self._bot(raises=BadRequest("chat not found"))
        with patch.object(forcejoin, "force_join_channel", return_value="@c"):
            self.assertTrue(asyncio.run(forcejoin.is_member(bot, 7)))

    def test_result_is_cached_until_invalidated(self):
        import asyncio
        bot = self._bot("left")
        with patch.object(forcejoin, "force_join_channel", return_value="@c"):
            self.assertFalse(asyncio.run(forcejoin.is_member(bot, 9)))
            self.assertFalse(asyncio.run(forcejoin.is_member(bot, 9)))
            self.assertEqual(bot.get_chat_member.await_count, 1, "second call must hit cache")

            forcejoin.invalidate(9)
            self.assertFalse(asyncio.run(forcejoin.is_member(bot, 9)))
            self.assertEqual(bot.get_chat_member.await_count, 2, "invalidate must force a recheck")

    def test_use_cache_false_bypasses_cache(self):
        import asyncio
        bot = self._bot("left")
        with patch.object(forcejoin, "force_join_channel", return_value="@c"):
            asyncio.run(forcejoin.is_member(bot, 11))
            asyncio.run(forcejoin.is_member(bot, 11, use_cache=False))
            self.assertEqual(bot.get_chat_member.await_count, 2)


class RequireJoinTests(unittest.TestCase):
    def setUp(self):
        forcejoin.invalidate()

    def test_disabled_setting_allows_without_api_call(self):
        import asyncio
        bot = MagicMock()
        bot.get_chat_member = AsyncMock()
        with patch.object(forcejoin, "force_join_enabled", return_value=False):
            self.assertTrue(asyncio.run(forcejoin.require_join(bot, 3)))
        bot.get_chat_member.assert_not_awaited()

    def test_admin_bypasses_gate(self):
        import asyncio
        bot = MagicMock()
        bot.get_chat_member = AsyncMock()
        with patch.object(forcejoin, "force_join_enabled", return_value=True), \
             patch.object(forcejoin, "is_admin", return_value=True):
            self.assertTrue(asyncio.run(forcejoin.require_join(bot, 3)))
        bot.get_chat_member.assert_not_awaited()

    def test_non_member_gets_prompt(self):
        import asyncio
        bot = MagicMock()
        reply = MagicMock()
        reply.reply_text = AsyncMock()
        with patch.object(forcejoin, "force_join_enabled", return_value=True), \
             patch.object(forcejoin, "force_join_channel", return_value="@mychan"), \
             patch.object(forcejoin, "is_admin", return_value=False), \
             patch.object(forcejoin, "is_member", AsyncMock(return_value=False)):
            self.assertFalse(asyncio.run(forcejoin.require_join(bot, 3, reply=reply)))
        reply.reply_text.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
