# -*- coding: utf-8 -*-
"""Settings search + JSON export/import."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from zankode import storage
from zankode.features import settings_admin as sa


class _DBBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()

    def tearDown(self):
        storage.DB_PATH = self._old
        self._tmp.cleanup()


class SearchTests(_DBBase):
    def test_key_hit(self):
        hits = sa.search("test_xui")
        keys = [k for k, _ in hits]
        self.assertTrue(any(k.startswith("test_xui") for k in keys), keys)

    def test_value_hit(self):
        storage.set_setting("shop_name", "ZankodeVPNTestShop")
        keys = [k for k, _ in sa.search("zankodevpntestshop")]
        self.assertIn("shop_name", keys)

    def test_limit_is_respected(self):
        self.assertLessEqual(len(sa.search("a", limit=3)), 3)

    def test_empty_query_returns_nothing(self):
        self.assertEqual(sa.search("   "), [])


class ExportTests(_DBBase):
    def test_secrets_are_not_exported(self):
        payload = sa.export_payload()
        for key in payload:
            self.assertFalse(sa.is_secret(key), key)

    def test_secret_detection(self):
        for key in ("xui_api_token", "backup_passphrase", "db_dsn", "portal_secret"):
            self.assertTrue(sa.is_secret(key), key)
        self.assertFalse(sa.is_secret("shop_name"))

    def test_export_json_is_parseable_and_complete(self):
        data = json.loads(sa.export_json())
        self.assertEqual(data["shop_name"], storage.setting("shop_name", ""))
        self.assertEqual(len(data), len(sa.export_payload()))


class ImportTests(_DBBase):
    def test_valid_values_are_applied(self):
        applied, errors = sa.import_payload({"shop_name": "NewShop", "test_enabled": True})
        self.assertEqual(sorted(applied), ["shop_name", "test_enabled"])
        self.assertEqual(errors, [])
        self.assertEqual(storage.setting("shop_name", ""), "NewShop")
        self.assertEqual(storage.setting("test_enabled", ""), "1")

    def test_unknown_key_is_reported_not_written(self):
        applied, errors = sa.import_payload({"not_a_real_key": "x"})
        self.assertEqual(applied, [])
        self.assertEqual(len(errors), 1)

    def test_secret_key_is_refused(self):
        applied, errors = sa.import_payload({"xui_api_token": "leak"})
        self.assertEqual(applied, [])
        self.assertEqual(len(errors), 1)

    def test_out_of_range_value_is_refused(self):
        applied, errors = sa.import_payload({"test_xui_traffic_gb": "99999999"})
        self.assertEqual(applied, [])
        self.assertTrue(errors)

    def test_non_object_json_is_reported(self):
        applied, errors = sa.import_json("[1,2,3]")
        self.assertEqual(applied, [])
        self.assertEqual(len(errors), 1)

    def test_invalid_json_is_reported(self):
        applied, errors = sa.import_json("{not json")
        self.assertEqual(applied, [])
        self.assertEqual(len(errors), 1)

    def test_roundtrip_restores_values(self):
        storage.set_setting("shop_name", "RoundTripShop")
        storage.set_setting("low_stock_threshold", "7")
        exported = sa.export_json()
        storage.set_setting("shop_name", "Changed")
        applied, errors = sa.import_json(exported)
        self.assertEqual(errors, [])
        self.assertIn("shop_name", applied)
        self.assertEqual(storage.setting("shop_name", ""), "RoundTripShop")
        self.assertEqual(storage.setting("low_stock_threshold", ""), "7")


if __name__ == "__main__":
    unittest.main()
