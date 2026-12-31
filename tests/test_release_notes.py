# -*- coding: utf-8 -*-
"""Release-notes parsing and one-shot delivery checks."""

from __future__ import annotations

import unittest
from pathlib import Path

from zankode.features import release_notes as rn

SAMPLE = """# Changelog

## Unreleased

### Added
- **Sub link screen** with `QR` support.
  - nested detail that belongs to the bullet above
- Second unreleased feature

### Fixed
- Something broken

## 2.2.1 — 2026-08-18

### Reliability
- **Migration** ordering fixed

## 2.2.0 — 2026-08-17

### Added
- Older feature
"""


class ParseSectionsTests(unittest.TestCase):
    def test_versions_are_keyed_without_dates(self):
        sections = rn.parse_sections(SAMPLE)
        self.assertIn("2.2.1", sections)
        self.assertIn("2.2.0", sections)
        self.assertIn("Unreleased", sections)
        self.assertNotIn("2.2.1 — 2026-08-18", sections)

    def test_groups_and_bullets_are_split(self):
        sections = rn.parse_sections(SAMPLE)
        self.assertEqual(sections["2.2.1"]["Reliability"], ["Migration ordering fixed"])
        self.assertEqual(sections["2.2.0"]["Added"], ["Older feature"])
        self.assertEqual(sections["Unreleased"]["Fixed"], ["Something broken"])

    def test_nested_bullet_folds_into_previous_bullet(self):
        sections = rn.parse_sections(SAMPLE)
        added = sections["Unreleased"]["Added"]
        self.assertEqual(len(added), 2)
        self.assertIn("nested detail", added[0])
        self.assertEqual(added[1], "Second unreleased feature")

    def test_markdown_noise_is_stripped(self):
        sections = rn.parse_sections(SAMPLE)
        self.assertEqual(sections["Unreleased"]["Added"][1], "Second unreleased feature")
        self.assertNotIn("**", sections["Unreleased"]["Added"][0])
        self.assertNotIn("`", sections["Unreleased"]["Added"][0])

    def test_garbage_text_returns_empty(self):
        self.assertEqual(rn.parse_sections(""), {})
        self.assertEqual(rn.parse_sections("not a changelog at all"), {})
        self.assertEqual(rn.notes_for("9.9.9", "nonsense"), [])


class NotesForTests(unittest.TestCase):
    def test_exact_version_wins(self):
        self.assertEqual(rn.notes_for("2.2.0", SAMPLE), ["Older feature"])

    def test_unknown_version_falls_back_to_unreleased(self):
        notes = rn.notes_for("3.0.0", SAMPLE)
        self.assertIn("Something broken", notes)

    def test_missing_changelog_returns_empty_not_raise(self):
        missing = Path("/nonexistent/CHANGELOG.md")
        original = rn.changelog_path
        try:
            rn.changelog_path = lambda: missing
            self.assertEqual(rn.notes_for("2.2.1"), [])
        finally:
            rn.changelog_path = original

    def test_bullets_are_capped(self):
        text = "## 1.0.0\n\n### Added\n" + "\n".join(f"- feature {i}" for i in range(25))
        notes = rn.notes_for("1.0.0", text)
        self.assertEqual(len(notes), rn.MAX_BULLETS)

    def test_long_bullet_is_truncated(self):
        text = "## 1.0.0\n\n### Added\n- " + ("x" * 500)
        notes = rn.notes_for("1.0.0", text)
        self.assertLessEqual(len(notes[0]), rn.MAX_BULLET_CHARS)

    def test_current_version_reads_package_version(self):
        self.assertTrue(rn.current_version().startswith("2."))


class DigestTests(unittest.TestCase):
    def test_digest_lists_bullets(self):
        body, meta = rn.build_digest("2.2.1", SAMPLE)
        self.assertIn("2.2.1", body)
        self.assertIn("Migration ordering fixed", body)
        self.assertEqual(meta["version"], "2.2.1")

    def test_digest_without_notes_still_announces_version(self):
        body, _ = rn.build_digest("9.9.9", "")
        self.assertIn("9.9.9", body)
        self.assertIn("در دسترس نیست", body)

    def test_extra_count_is_reported(self):
        body, _ = rn.build_digest("2.2.1", SAMPLE)
        self.assertNotIn("مورد دیگر", body)


class _ReleaseNotifyTests(unittest.TestCase):
    """notify_release: one digest per version, silent first install, retry on failure."""

    def setUp(self):
        import tempfile
        from pathlib import Path as _Path

        from zankode import storage

        self._tmp = tempfile.TemporaryDirectory()
        self._old_path = storage.DB_PATH
        storage.DB_PATH = _Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        self.storage = storage

    def tearDown(self):
        self.storage.DB_PATH = self._old_path
        self._tmp.cleanup()

    def _run(self, version="2.3.0", changelog=SAMPLE, admins=(900,), raises=False):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import patch

        calls = []

        class _Bot:
            async def send_message(self, uid, text, **kwargs):
                if raises:
                    raise RuntimeError("telegram down")
                calls.append((uid, text, kwargs))

        with patch.object(rn, "current_version", return_value=version), \
             patch.object(rn, "notes_for", return_value=rn.notes_for(version, changelog)), \
             patch("zankode.roles.admin_ids_with", return_value=list(admins)):
            result = asyncio.run(rn.notify_release(SimpleNamespace(bot=_Bot())))
        return result, calls

    def test_first_run_sends_digest_and_records_version(self):
        result, calls = self._run(version="2.3.0")
        self.assertEqual(result, "2.3.0")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], 900)
        self.assertIn("2.3.0", calls[0][1])
        self.assertEqual(self.storage.setting(rn.SETTING_KEY, ""), "2.3.0")

    def test_new_version_sends_digest_and_advances_setting(self):
        self.storage.set_setting(rn.SETTING_KEY, "2.2.1")
        result, calls = self._run(version="2.3.0")
        self.assertEqual(result, "2.3.0")
        self.assertEqual(len(calls), 1)
        self.assertIn("2.3.0", calls[0][1])
        self.assertIn("Something broken", calls[0][1])
        self.assertEqual(self.storage.setting(rn.SETTING_KEY, ""), "2.3.0")

    def test_same_version_is_silent(self):
        self.storage.set_setting(rn.SETTING_KEY, "2.3.0")
        result, calls = self._run(version="2.3.0")
        self.assertEqual(result, "")
        self.assertEqual(calls, [])

    def test_unreachable_admins_keep_old_value_for_retry(self):
        self.storage.set_setting(rn.SETTING_KEY, "2.2.1")
        result, calls = self._run(version="2.3.0", admins=())
        self.assertEqual(result, "")
        self.assertEqual(calls, [])
        self.assertEqual(self.storage.setting(rn.SETTING_KEY, ""), "2.2.1")

    def test_persian_bullets_used_for_a_fa_recipient(self):
        self.storage.set_setting(rn.SETTING_KEY, "2.2.1")
        result, calls = self._run(version="2.2.2")
        self.assertEqual(result, "2.2.2")
        body = calls[0][1]
        self.assertIn("نسخه جدید نصب شد", body)
        self.assertIn("مدیران", body)

    def test_english_recipient_gets_english_digest(self):
        from types import SimpleNamespace

        self.storage.upsert_user(SimpleNamespace(id=905, username="en", full_name="EN"))
        self.storage.set_user_language(905, "en")
        self.storage.set_setting(rn.SETTING_KEY, "2.2.1")
        result, calls = self._run(version="2.2.2", admins=(905,))
        self.assertEqual(result, "2.2.2")
        body = calls[0][1]
        self.assertIn("New version installed", body)
        self.assertNotIn("نسخه جدید نصب شد", body)

    def test_each_admin_gets_their_own_language(self):
        from types import SimpleNamespace

        self.storage.upsert_user(SimpleNamespace(id=905, username="en", full_name="EN"))
        self.storage.set_user_language(905, "en")
        self.storage.upsert_user(SimpleNamespace(id=906, username="fa", full_name="FA"))
        self.storage.set_setting("ui_language", "fa")
        self.storage.set_setting(rn.SETTING_KEY, "2.2.1")
        result, calls = self._run(version="2.2.2", admins=(905, 906))
        self.assertEqual(result, "2.2.2")
        bodies = {uid: text for uid, text, _ in calls}
        self.assertIn("New version installed", bodies[905])
        self.assertIn("نسخه جدید نصب شد", bodies[906])

    def test_send_exception_is_swallowed(self):
        self.storage.set_setting(rn.SETTING_KEY, "2.2.1")
        result, _ = self._run(version="2.3.0", raises=True)
        self.assertEqual(result, "")
        self.assertEqual(self.storage.setting(rn.SETTING_KEY, ""), "2.2.1")

    def test_audit_row_written(self):
        self.storage.set_setting(rn.SETTING_KEY, "2.2.1")
        self._run(version="2.3.0")
        with self.storage.db() as c:
            row = c.execute(
                "SELECT details FROM audit WHERE action='release_notified' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertIn("2.3.0", row["details"])


if __name__ == "__main__":
    unittest.main()
