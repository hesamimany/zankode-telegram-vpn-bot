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
        with patch.object(forcejoin, "force_join_channels", return_value=["-1001234567890"]):
            self.assertEqual(forcejoin.join_url(), "")

    def test_join_url_for_public_channel(self):
        with patch.object(forcejoin, "force_join_channels", return_value=["@mychan"]):
            self.assertEqual(forcejoin.join_url(), "https://t.me/mychan")


class MultiChannelParsingTests(unittest.TestCase):
    def _channels(self, raw):
        with patch.object(forcejoin, "setting", return_value=raw):
            return forcejoin.force_join_channels()

    def test_comma_separated(self):
        self.assertEqual(self._channels("@a, @b"), ["@a", "@b"])

    def test_semicolon_and_newline(self):
        self.assertEqual(self._channels("@a; b\nhttps://t.me/c"), ["@a", "@b", "@c"])

    def test_deduplicates_preserving_order(self):
        self.assertEqual(self._channels("@a, t.me/a, @b"), ["@a", "@b"])

    def test_empty(self):
        self.assertEqual(self._channels(""), [])
        self.assertEqual(self._channels("  ,  ;  "), [])

    def test_mixed_public_and_private(self):
        self.assertEqual(
            self._channels("@pub, -1001234567890"),
            ["@pub", "-1001234567890"],
        )

    def test_capped_at_ten(self):
        raw = ", ".join(f"@c{i}" for i in range(15))
        self.assertEqual(len(self._channels(raw)), 10)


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
        with patch.object(forcejoin, "force_join_channels", return_value=[]):
            import asyncio
            self.assertTrue(asyncio.run(forcejoin.is_member(self._bot("member"), 1)))

    def test_member_states(self):
        import asyncio
        for status, expected in (
            ("creator", True), ("administrator", True), ("member", True),
            ("left", False), ("kicked", False), ("restricted", False),
        ):
            forcejoin.invalidate()
            with patch.object(forcejoin, "force_join_channels", return_value=["@c"]):
                got = asyncio.run(forcejoin.is_member(self._bot(status), 7))
            self.assertEqual(got, expected, status)

    def test_fails_open_on_telegram_error(self):
        """A bot that lost channel-admin rights must not lock every customer out."""
        import asyncio
        bot = self._bot(raises=BadRequest("chat not found"))
        with patch.object(forcejoin, "force_join_channels", return_value=["@c"]):
            self.assertTrue(asyncio.run(forcejoin.is_member(bot, 7)))

    def test_result_is_cached_until_invalidated(self):
        import asyncio
        bot = self._bot("left")
        with patch.object(forcejoin, "force_join_channels", return_value=["@c"]):
            self.assertFalse(asyncio.run(forcejoin.is_member(bot, 9)))
            self.assertFalse(asyncio.run(forcejoin.is_member(bot, 9)))
            self.assertEqual(bot.get_chat_member.await_count, 1, "second call must hit cache")

            forcejoin.invalidate(9)
            self.assertFalse(asyncio.run(forcejoin.is_member(bot, 9)))
            self.assertEqual(bot.get_chat_member.await_count, 2, "invalidate must force a recheck")

    def test_use_cache_false_bypasses_cache(self):
        import asyncio
        bot = self._bot("left")
        with patch.object(forcejoin, "force_join_channels", return_value=["@c"]):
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
             patch.object(forcejoin, "force_join_channels", return_value=["@mychan"]), \
             patch.object(forcejoin, "is_admin", return_value=False), \
             patch.object(forcejoin, "is_member", AsyncMock(return_value=False)), \
             patch.object(forcejoin, "missing_channels", AsyncMock(return_value=["@mychan"])):
            self.assertFalse(asyncio.run(forcejoin.require_join(bot, 3, reply=reply)))
        reply.reply_text.assert_awaited_once()


class AllChannelsRequiredTests(unittest.TestCase):
    """is_member must require membership of EVERY channel, not any."""

    def setUp(self):
        forcejoin.invalidate()

    def _bot(self, statuses):
        """statuses: {channel: status} — unknown channels raise."""
        bot = MagicMock()

        async def get_chat_member(chat_id, user_id):
            if chat_id not in statuses:
                raise BadRequest("chat not found")
            m = MagicMock()
            m.status = statuses[chat_id]
            return m

        bot.get_chat_member = get_chat_member
        return bot

    def test_member_of_only_one_channel_is_rejected(self):
        import asyncio
        bot = self._bot({"@a": "member", "@b": "left"})
        with patch.object(forcejoin, "force_join_channels", return_value=["@a", "@b"]):
            self.assertFalse(asyncio.run(forcejoin.is_member(bot, 5)))

    def test_member_of_all_channels_passes(self):
        import asyncio
        bot = self._bot({"@a": "member", "@b": "administrator"})
        with patch.object(forcejoin, "force_join_channels", return_value=["@a", "@b"]):
            self.assertTrue(asyncio.run(forcejoin.is_member(bot, 5)))

    def test_missing_channels_lists_only_the_missing(self):
        import asyncio
        bot = self._bot({"@a": "member", "@b": "left", "@c": "kicked"})
        with patch.object(forcejoin, "force_join_channels", return_value=["@a", "@b", "@c"]):
            self.assertEqual(
                asyncio.run(forcejoin.missing_channels(bot, 5)), ["@b", "@c"]
            )

    def test_unknown_channel_fails_open(self):
        """A channel the bot cannot inspect must not block the user."""
        import asyncio
        bot = self._bot({"@a": "member"})
        with patch.object(forcejoin, "force_join_channels", return_value=["@a", "@unknown"]):
            self.assertTrue(asyncio.run(forcejoin.is_member(bot, 5)))


class ValidateChannelsTests(unittest.TestCase):
    def _bot(self, me_id=999, chat_error=None, member_status="administrator"):
        bot = MagicMock()
        me = MagicMock()
        me.id = me_id
        bot.get_me = AsyncMock(return_value=me)

        if chat_error is not None:
            bot.get_chat = AsyncMock(side_effect=chat_error)
        else:
            chat = MagicMock()
            chat.title = "My Channel"
            chat.username = "mychan"
            bot.get_chat = AsyncMock(return_value=chat)

        member = MagicMock()
        member.status = member_status
        bot.get_chat_member = AsyncMock(return_value=member)
        return bot

    def test_reports_admin_ok(self):
        import asyncio
        bot = self._bot(member_status="administrator")
        with patch.object(forcejoin, "force_join_channels", return_value=["@mychan"]):
            rows = asyncio.run(forcejoin.validate_channels(bot))
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["found"])
        self.assertTrue(rows[0]["is_admin"])
        self.assertEqual(rows[0]["title"], "My Channel")

    def test_reports_not_admin(self):
        import asyncio
        bot = self._bot(member_status="member")
        with patch.object(forcejoin, "force_join_channels", return_value=["@mychan"]):
            rows = asyncio.run(forcejoin.validate_channels(bot))
        self.assertFalse(rows[0]["is_admin"])
        self.assertEqual(rows[0]["bot_status"], "member")

    def test_reports_unreachable_channel(self):
        import asyncio
        bot = self._bot(chat_error=BadRequest("chat not found"))
        with patch.object(forcejoin, "force_join_channels", return_value=["@nope"]):
            rows = asyncio.run(forcejoin.validate_channels(bot))
        self.assertFalse(rows[0]["found"])
        self.assertIn("chat not found", rows[0]["error"])

    def test_report_renders_failure(self):
        rows = [{"channel": "@x", "title": "", "url": "", "found": False,
                 "bot_status": "", "is_admin": False, "error": "chat not found"}]
        text = forcejoin.validate_report(rows)
        self.assertIn("@x", text)
        self.assertIn("پیدا نشد", text)

    def test_report_renders_success(self):
        rows = [{"channel": "@x", "title": "Chan", "url": "https://t.me/x",
                 "found": True, "bot_status": "administrator", "is_admin": True, "error": ""}]
        text = forcejoin.validate_report(rows)
        self.assertIn("ادمین است", text)

    def test_report_empty(self):
        self.assertIn("تنظیم نشده", forcejoin.validate_report([]))


class ChatMemberUpdateTests(unittest.TestCase):
    """Telegram pushes join/leave events; the cache must drop the user at once."""

    def setUp(self):
        forcejoin.invalidate()

    def _update(self, chat_username, chat_id, user_id):
        cmu = MagicMock()
        chat = MagicMock()
        chat.username = chat_username
        chat.id = chat_id
        cmu.chat = chat
        new_member = MagicMock()
        new_member.user.id = user_id
        cmu.new_chat_member = new_member
        up = MagicMock()
        up.chat_member = cmu
        return up

    def test_leave_clears_cache_immediately(self):
        import asyncio
        forcejoin._member_cache[42] = (True, 1e12)      # pretend cached as member
        up = self._update("fum_v2ray", -1001931522450, 42)
        with patch.object(forcejoin, "force_join_channels", return_value=["@Fum_V2Ray"]):
            asyncio.run(forcejoin.on_chat_member_update(up, MagicMock()))
        self.assertNotIn(42, forcejoin._member_cache)

    def test_ignores_unrelated_chat(self):
        import asyncio
        forcejoin._member_cache[43] = (True, 1e12)
        up = self._update("someotherchannel", -100999, 43)
        with patch.object(forcejoin, "force_join_channels", return_value=["@Fum_V2Ray"]):
            asyncio.run(forcejoin.on_chat_member_update(up, MagicMock()))
        self.assertIn(43, forcejoin._member_cache, "unrelated channel must not invalidate")

    def test_matches_by_numeric_id(self):
        import asyncio
        forcejoin._member_cache[44] = (True, 1e12)
        up = self._update(None, -1001931522450, 44)
        with patch.object(forcejoin, "force_join_channels", return_value=["-1001931522450"]):
            asyncio.run(forcejoin.on_chat_member_update(up, MagicMock()))
        self.assertNotIn(44, forcejoin._member_cache)

    def test_noop_without_chat_member(self):
        import asyncio
        up = MagicMock()
        up.chat_member = None
        asyncio.run(forcejoin.on_chat_member_update(up, MagicMock()))


class BrandTests(unittest.TestCase):
    def test_brand_uses_shop_name(self):
        from zankode.utils import brand
        with patch("zankode.storage.setting", return_value="HappyGig VPN"):
            self.assertEqual(brand(), "HappyGig VPN")

    def test_brand_falls_back_when_empty(self):
        from zankode.utils import brand
        with patch("zankode.storage.setting", return_value=""):
            self.assertEqual(brand(), "Zankode VPN")


if __name__ == "__main__":
    unittest.main()
