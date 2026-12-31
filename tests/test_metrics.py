# -*- coding: utf-8 -*-
"""Metrics exposition text + the portal /metrics endpoint."""

from __future__ import annotations

import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

from zankode import storage
from zankode.features import observability, portal


class MetricsTextTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = storage.DB_PATH
        storage.DB_PATH = Path(self._tmp.name) / "config_shop.db"
        storage.init_db()
        observability.reset_error_counts()

    def tearDown(self):
        observability.reset_error_counts()
        storage.DB_PATH = self._old
        self._tmp.cleanup()

    def test_contains_core_series(self):
        text = observability.metrics_text()
        self.assertIn("zankode_errors_total", text)
        self.assertIn("zankode_revenue_today_toman", text)
        self.assertIn("zankode_active_services", text)
        self.assertIn("# TYPE zankode_errors_total gauge", text)

    def test_order_status_series_is_emitted(self):
        storage.upsert_user(SimpleNamespace(id=991, username="m", full_name="M"))
        ts = storage.now()
        with storage.db() as c:
            pid = int(c.execute(
                "INSERT INTO plans(title,price,description,duration_days,provision_mode,"
                "xui_inbound_ids,xui_traffic_gb,xui_ip_limit,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("plan-m", 50000, "", 30, "inventory", "", 0, 1, ts, ts),
            ).lastrowid)
        oid = int(storage.create_order(991, storage.get_plan(pid)))
        storage.update_status(oid, storage.COMPLETED, completed=True, approved=True)
        text = observability.metrics_text()
        self.assertIn('zankode_order_status_total{status="completed"}', text)

    def test_error_counts_are_exposed(self):
        observability.record_error(RuntimeError("x"), where="unhandled")
        text = observability.metrics_text()
        self.assertIn("zankode_errors_total 1", text)
        self.assertIn('zankode_errors_by_site_total{site="unhandled"} 1', text)


class MetricsEndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._old = storage.DB_PATH
        storage.DB_PATH = Path(cls._tmp.name) / "config_shop.db"
        storage.init_db()
        cls.base = portal.start_portal_server(host="127.0.0.1", port=0)

    @classmethod
    def tearDownClass(cls):
        portal.stop_portal_server()
        storage.DB_PATH = cls._old
        cls._tmp.cleanup()

    def _get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8"), resp.headers.get("Content-Type", "")

    def test_metrics_endpoint_returns_prometheus_text(self):
        status, body, ctype = self._get("/metrics")
        self.assertEqual(status, 200)
        self.assertIn("text/plain", ctype)
        self.assertIn("zankode_errors_total", body)

    def test_healthz_still_works(self):
        status, body, _ = self._get("/healthz")
        self.assertEqual((status, body), (200, "ok"))

    def test_unknown_path_is_404(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._get("/nope")
        self.assertEqual(ctx.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
