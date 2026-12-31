# -*- coding: utf-8 -*-
"""Structured logging (LOG_FORMAT=json) and the handled-error counter."""

from __future__ import annotations

import io
import json
import logging
import unittest

from zankode import config
from zankode.features import observability


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.stream = io.StringIO()

    def emit(self, record):
        self.stream.write(self.format(record) + "\n")


class SetupLoggingTests(unittest.TestCase):
    def tearDown(self):
        config.setup_logging("text")

    def test_text_format_is_the_default(self):
        self.assertEqual(config.setup_logging("text"), "text")
        self.assertIsInstance(logging.getLogger().handlers[0].formatter, logging.Formatter)
        self.assertNotIsInstance(
            logging.getLogger().handlers[0].formatter, config._JsonLogFormatter
        )

    def test_json_format_is_installed_for_json(self):
        self.assertEqual(config.setup_logging("json"), "json")
        self.assertIsInstance(
            logging.getLogger().handlers[0].formatter, config._JsonLogFormatter
        )

    def test_unknown_format_falls_back_to_text(self):
        self.assertEqual(config.setup_logging("xml"), "text")

    def test_env_var_drives_the_format(self):
        import os
        from unittest.mock import patch

        with patch.dict(os.environ, {"LOG_FORMAT": "json"}):
            self.assertEqual(config.setup_logging(), "json")

    def test_filters_stay_attached(self):
        config.setup_logging("json")
        handler = logging.getLogger().handlers[0]
        names = {type(f).__name__ for f in handler.filters}
        self.assertIn("_CorrelationFilter", names)
        self.assertIn("_SecretRedactionFilter", names)


class JsonFormatterTests(unittest.TestCase):
    def _format(self, msg="hello", corr="cb7", exc_info=None):
        rec = logging.LogRecord("zankode-vpn", logging.INFO, __file__, 1, msg, (), exc_info)
        rec.corr = corr
        return json.loads(config._JsonLogFormatter().format(rec))

    def test_fields(self):
        data = self._format()
        self.assertEqual(data["level"], "INFO")
        self.assertEqual(data["logger"], "zankode-vpn")
        self.assertEqual(data["cid"], "cb7")
        self.assertEqual(data["msg"], "hello")
        self.assertIn("ts", data)

    def test_exception_is_included(self):
        try:
            raise ValueError("boom")
        except ValueError:
            import sys

            data = self._format("failed", exc_info=sys.exc_info())
        self.assertIn("boom", data["exc"])

    def test_missing_corr_defaults_to_dash(self):
        self.assertEqual(self._format(corr="-")["cid"], "-")

    def test_unserialisable_args_do_not_raise(self):
        rec = logging.LogRecord("x", logging.INFO, __file__, 1, "%s", (object(),), None)
        rec.corr = "-"
        out = config._JsonLogFormatter().format(rec)
        self.assertIsInstance(out, str)


class SecretRedactionWithJsonTests(unittest.TestCase):
    def test_token_is_redacted_in_json_output(self):
        from unittest.mock import patch

        config.setup_logging("json")
        handler = logging.getLogger().handlers[0]
        capture = _Capture()
        capture.setFormatter(handler.formatter)
        for f in handler.filters:
            capture.addFilter(f)
        logger = logging.getLogger("zankode-test-redact")
        logger.propagate = False
        logger.addHandler(capture)
        try:
            with patch.object(config, "BOT_TOKEN", "123456:SUPERSECRET"):
                logger.info("url is https://api.telegram.org/bot123456:SUPERSECRET/getMe")
            line = capture.stream.getvalue().strip().splitlines()[-1]
            self.assertNotIn("SUPERSECRET", line)
            self.assertIn("REDACTED", line)
            self.assertIsInstance(json.loads(line), dict)
        finally:
            logger.removeHandler(capture)
            config.setup_logging("text")


class ErrorCounterTests(unittest.TestCase):
    def setUp(self):
        observability.reset_error_counts()

    def tearDown(self):
        observability.reset_error_counts()

    def test_counts_by_where(self):
        self.assertEqual(observability.record_error(ValueError("x"), where="unhandled"), 1)
        self.assertEqual(observability.record_error(ValueError("x"), where="unhandled"), 2)
        self.assertEqual(observability.record_error(TimeoutError("y"), where="panel"), 3)
        counts = observability.error_counts()
        self.assertEqual(counts["total"], 3)
        self.assertEqual(counts["unhandled"], 2)
        self.assertEqual(counts["panel"], 1)

    def test_falls_back_to_exception_name(self):
        observability.record_error(KeyError("k"))
        self.assertEqual(observability.error_counts()["KeyError"], 1)

    def test_no_exception_still_counts(self):
        observability.record_error(None, where="release_notify")
        self.assertEqual(observability.error_counts()["release_notify"], 1)

    def test_reset_clears_everything(self):
        observability.record_error(RuntimeError("z"), where="x")
        observability.reset_error_counts()
        self.assertEqual(observability.error_counts(), {"total": 0})


if __name__ == "__main__":
    unittest.main()
