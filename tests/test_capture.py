"""Capture loop tests with a fake clock, plus config loading."""

import json
import tempfile
import unittest
from pathlib import Path

from capture_kit.capture import Source, run_capture
from capture_kit.config import load_config
from capture_kit.http import RestClient, RetryPolicy
from capture_kit.store import CaptureStore


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


class FakeResponse:
    def __init__(self, body=b'{"ok": true}'):
        self._body = body
        self.status = 200
        self.headers = {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class CaptureLoopTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = CaptureStore(self._tmp.name)
        self.clock = FakeClock()

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def run_loop(self, urlopen, sources, duration):
        client = RestClient(
            policy=RetryPolicy(attempts=2, base_delay=0.01, jitter=0.0),
            urlopen_fn=urlopen,
            sleep_fn=self.clock.sleep,
        )
        return run_capture(
            sources, self.store, client,
            duration_s=duration, now_fn=self.clock.now, sleep_fn=self.clock.sleep,
        )

    def test_each_source_ticks_on_its_cadence(self):
        sources = [
            Source("venue:A", "https://example.invalid/a", "A", cadence_s=10),
            Source("venue:B", "https://example.invalid/b", "B", cadence_s=20),
        ]
        counts = self.run_loop(lambda req, timeout=None: FakeResponse(), sources, duration=40)
        # 40s window: A due at t=0,10,20,30; B due at t=0,20.
        self.assertEqual(counts["venue:A"], 4)
        self.assertEqual(counts["venue:B"], 2)

    def test_failed_fetch_records_a_miss_not_a_capture(self):
        def always_timeout(request, timeout=None):
            raise TimeoutError("read timed out")

        sources = [Source("venue:A", "https://example.invalid/a", "A", cadence_s=10)]
        counts = self.run_loop(always_timeout, sources, duration=10)
        self.assertEqual(counts, {})
        day = None
        for path in Path(self._tmp.name).glob("captures_*.db"):
            day = path
        self.assertIsNotNone(day)


class ConfigTests(unittest.TestCase):
    def test_load_config_maps_sources_and_windows(self):
        raw = {
            "sources": [
                {"name": "venue:BTC", "url": "https://example.invalid/btc",
                 "symbol": "BTC", "cadence_s": 60},
            ],
            "windows": [
                {"source": "venue:BTC", "start": "2026-01-02T03:00:00Z",
                 "end": "2026-01-02T04:00:00Z"},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.json"
            path.write_text(json.dumps(raw), encoding="utf-8")
            sources, specs = load_config(path)
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0].cadence_s, 60)
        self.assertEqual(len(specs[0].windows), 1)
        self.assertEqual(specs[0].windows[0].start.hour, 3)


if __name__ == "__main__":
    unittest.main()
