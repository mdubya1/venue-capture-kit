"""Retry ladder tests: every failure shape pins its exact attempt count.

The point of asserting attempt counts (rather than just "it eventually
returned") is that retry bugs are silent: a handler that misses an
exception class does not error, it just loses data. Attempt counts make
the ladder's behavior falsifiable.
"""

import email.message
import http.client
import unittest
import urllib.error

from capture_kit.http import RestClient, RetryPolicy


class FakeResponse:
    def __init__(self, body=b'{"ok": true}', status=200):
        self._body = body
        self.status = status
        self.headers = {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(code, retry_after=None):
    headers = email.message.Message()
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    return urllib.error.HTTPError("https://example.invalid/x", code, "err", headers, None)


def scripted_client(script, attempts=4):
    """Client whose urlopen plays through `script` (exceptions raise, responses return)."""
    calls = []
    sleeps = []

    def urlopen(request, timeout=None):
        idx = len(calls)
        calls.append(request.full_url)
        action = script[min(idx, len(script) - 1)]
        if isinstance(action, BaseException):
            raise action
        return action

    client = RestClient(
        policy=RetryPolicy(attempts=attempts, base_delay=0.1, max_delay=1.0, jitter=0.0),
        urlopen_fn=urlopen,
        sleep_fn=sleeps.append,
    )
    return client, calls, sleeps


URL = "https://example.invalid/ticker"


class RetryLadderTests(unittest.TestCase):
    def test_read_timeout_then_success(self):
        # The mid-body read timeout raises TimeoutError directly, not URLError.
        client, calls, sleeps = scripted_client(
            [TimeoutError("read timed out"), TimeoutError("read timed out"), FakeResponse()]
        )
        result = client.get(URL)
        self.assertTrue(result.ok)
        self.assertEqual(result.attempts, 3)
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleeps, [0.1, 0.2])  # exponential, jitter disabled

    def test_persistent_timeout_exhausts_budget(self):
        client, calls, sleeps = scripted_client([TimeoutError("read timed out")])
        result = client.get(URL)
        self.assertFalse(result.ok)
        self.assertEqual(result.attempts, 4)
        self.assertEqual(len(calls), 4)
        self.assertEqual(len(sleeps), 3)  # no sleep after the final failure
        self.assertIn("TimeoutError", result.error)

    def test_connection_reset_is_retried(self):
        client, _, _ = scripted_client(
            [ConnectionResetError("peer reset"), FakeResponse()]
        )
        result = client.get(URL)
        self.assertTrue(result.ok)
        self.assertEqual(result.attempts, 2)

    def test_incomplete_read_is_retried(self):
        # Half-closed body: HTTPException family, not OSError, not URLError.
        client, _, _ = scripted_client(
            [http.client.IncompleteRead(b"partial"), FakeResponse()]
        )
        result = client.get(URL)
        self.assertTrue(result.ok)
        self.assertEqual(result.attempts, 2)

    def test_url_error_is_retried(self):
        client, _, _ = scripted_client(
            [urllib.error.URLError("dns failure"), FakeResponse()]
        )
        result = client.get(URL)
        self.assertTrue(result.ok)
        self.assertEqual(result.attempts, 2)

    def test_http_500_is_retried(self):
        client, _, _ = scripted_client([http_error(500), FakeResponse()])
        result = client.get(URL)
        self.assertTrue(result.ok)
        self.assertEqual(result.attempts, 2)

    def test_http_404_fails_fast(self):
        # A 404 is a config or caller bug; retrying it hides the bug and
        # burns rate limit. One attempt, no sleeps.
        client, calls, sleeps = scripted_client([http_error(404)])
        result = client.get(URL)
        self.assertFalse(result.ok)
        self.assertEqual(result.attempts, 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(sleeps, [])
        self.assertEqual(result.status, 404)

    def test_http_401_fails_fast(self):
        client, _, sleeps = scripted_client([http_error(401)])
        result = client.get(URL)
        self.assertFalse(result.ok)
        self.assertEqual(result.attempts, 1)
        self.assertEqual(sleeps, [])

    def test_retry_after_header_is_honored(self):
        client, _, sleeps = scripted_client([http_error(429, retry_after="0.9"), FakeResponse()])
        result = client.get(URL)
        self.assertTrue(result.ok)
        self.assertEqual(result.attempts, 2)
        self.assertEqual(sleeps, [0.9])  # header wins over the 0.1 backoff

    def test_retry_after_is_capped_at_max_delay(self):
        client, _, sleeps = scripted_client([http_error(429, retry_after="3600"), FakeResponse()])
        result = client.get(URL)
        self.assertTrue(result.ok)
        self.assertEqual(sleeps, [1.0])  # policy.max_delay

    def test_429_without_header_uses_backoff(self):
        client, _, sleeps = scripted_client([http_error(429), FakeResponse()])
        result = client.get(URL)
        self.assertTrue(result.ok)
        self.assertEqual(sleeps, [0.1])

    def test_exhausted_5xx_reports_last_status(self):
        client, _, _ = scripted_client([http_error(503)], attempts=3)
        result = client.get(URL)
        self.assertFalse(result.ok)
        self.assertEqual(result.attempts, 3)
        self.assertEqual(result.status, 503)


if __name__ == "__main__":
    unittest.main()
