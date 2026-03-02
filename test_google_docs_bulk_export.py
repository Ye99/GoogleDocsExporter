import types
import unittest

import google_docs_bulk_export as exporter


class FakeHttpError(Exception):
    def __init__(self, status, payload):
        super().__init__("fake")
        self.resp = types.SimpleNamespace(status=status)
        self.content = payload


class ErrorClassificationTests(unittest.TestCase):
    def test_export_size_limit_marked_too_large_not_retryable(self):
        err = FakeHttpError(
            403,
            b'{"error":{"errors":[{"reason":"exportSizeLimitExceeded"}]}}',
        )

        details = exporter.classify_http_error(err)

        self.assertEqual(details["reason"], "exportSizeLimitExceeded")
        self.assertTrue(details["too_large"])
        self.assertFalse(details["retryable"])

    def test_rate_limit_403_retryable(self):
        err = FakeHttpError(
            403,
            b'{"error":{"errors":[{"reason":"userRateLimitExceeded"}]}}',
        )

        details = exporter.classify_http_error(err)

        self.assertTrue(details["retryable"])
        self.assertFalse(details["too_large"])

    def test_access_denied_403_not_retryable(self):
        err = FakeHttpError(
            403,
            b'{"error":{"errors":[{"reason":"accessDenied"}]}}',
        )

        details = exporter.classify_http_error(err)

        self.assertFalse(details["retryable"])
        self.assertFalse(details["too_large"])

    def test_429_retryable(self):
        err = FakeHttpError(429, b"{}")

        details = exporter.classify_http_error(err)

        self.assertTrue(details["retryable"])


if __name__ == "__main__":
    unittest.main()
