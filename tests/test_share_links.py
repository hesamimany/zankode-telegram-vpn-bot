# -*- coding: utf-8 -*-
"""Share-sheet links: referral button kept intact, campaign promos shareable."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import quote

from zankode import storage, ui
from zankode.features import campaigns


class ShareUrlTests(unittest.TestCase):
    def test_share_url_quotes_both_parts(self):
        url = ui.share_url("https://t.me/bot?start=camp_abc", "سلام دنیا")
        self.assertTrue(url.startswith("https://t.me/share/url?url="))
        self.assertIn(quote("https://t.me/bot?start=camp_abc", safe=""), url)
        self.assertIn(quote("سلام دنیا", safe=""), url)

    def test_campaign_links(self):
        self.assertEqual(
            campaigns.campaign_link("zankode_bot", "nowruz"),
            "https://t.me/zankode_bot?start=camp_nowruz",
        )
        self.assertEqual(campaigns.campaign_link("", "nowruz"), "")
        share = campaigns.campaign_share_url("zankode_bot", "nowruz", "Zankode", 15)
        self.assertIn(quote("start=camp_nowruz", safe=""), share)
        self.assertIn("15", share)

    def test_campaign_share_without_username_is_blank(self):
        self.assertEqual(campaigns.campaign_share_url("", "nowruz"), "")


class CampaignScreenTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def test_referral_keyboard_still_carries_the_ref_link(self):
        kb = ui.referral_kb(4242, "zankode_bot")
        url = kb.inline_keyboard[0][0].url
        self.assertIn(quote("start=ref_4242", safe=""), url)

    def test_campaign_list_has_a_share_button(self):
        import asyncio

        from zankode.handlers import admin_panels

        campaigns.create_campaign("nowruz", "جشنواره", 15, 100)
        edit_mock = AsyncMock()
        context = SimpleNamespace(bot=SimpleNamespace(username="zankode_bot"))
        with patch.object(admin_panels, "edit", edit_mock), \
             patch.object(admin_panels, "run_in_thread", AsyncMock(side_effect=lambda fn, *a, **k: fn(*a, **k))):
            asyncio.run(admin_panels.render_campaigns(SimpleNamespace(), context))
        kb = edit_mock.await_args.args[2]
        urls = [b.url for row in kb.inline_keyboard for b in row if getattr(b, "url", None)]
        self.assertTrue(
            any(quote("start=camp_nowruz", safe="") in (u or "") for u in urls), urls
        )


if __name__ == "__main__":
    unittest.main()
