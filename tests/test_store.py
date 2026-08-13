"""Store tests: rotation, idempotence, snapshots, env-var pathing."""

import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from capture_kit.store import ENV_DATA_DIR, CaptureStore


def ts(day, hour=12):
    return datetime(2026, 1, day, hour, 0, 0, tzinfo=timezone.utc)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = CaptureStore(self._tmp.name)

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def test_roundtrip(self):
        self.store.record_capture(ts(2), "venue:A", "BTC", '{"px": 1}')
        rows = self.store.captures_for_day("2026-01-02")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].payload, '{"px": 1}')
        self.assertEqual(rows[0].status, "ok")
        self.assertEqual(rows[0].ts_utc, "2026-01-02T12:00:00Z")

    def test_utc_day_rotation_creates_separate_files(self):
        self.store.record_capture(ts(2), "venue:A", "BTC", "{}")
        self.store.record_capture(ts(3), "venue:A", "BTC", "{}")
        day2 = self.store.path_for_day("2026-01-02")
        day3 = self.store.path_for_day("2026-01-03")
        self.assertTrue(day2.exists())
        self.assertTrue(day3.exists())
        self.assertEqual(len(self.store.captures_for_day("2026-01-02")), 1)
        self.assertEqual(len(self.store.captures_for_day("2026-01-03")), 1)

    def test_duplicate_slot_write_is_idempotent(self):
        self.store.record_capture(ts(2), "venue:A", "BTC", '{"v": 1}')
        self.store.record_capture(ts(2), "venue:A", "BTC", '{"v": 2}')
        rows = self.store.captures_for_day("2026-01-02")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].payload, '{"v": 2}')

    def test_misses_are_recorded_separately(self):
        self.store.record_miss(ts(2), "venue:A", "BTC", "TimeoutError: read")
        misses = self.store.misses_for_day("2026-01-02")
        self.assertEqual(len(misses), 1)
        self.assertEqual(misses[0][3], "TimeoutError: read")
        self.assertEqual(self.store.captures_for_day("2026-01-02"), [])

    def test_missing_day_reads_as_empty_not_error(self):
        self.assertEqual(self.store.captures_for_day("2025-06-01"), [])
        self.assertEqual(self.store.misses_for_day("2025-06-01"), [])

    def test_snapshot_is_openable_and_complete(self):
        self.store.record_capture(ts(2), "venue:A", "BTC", "{}")
        self.store.record_capture(ts(2), "venue:A", "ETH", "{}")
        dest = Path(self._tmp.name) / "snap.db"
        self.store.snapshot("2026-01-02", dest)
        conn = sqlite3.connect(dest)
        try:
            count = conn.execute("SELECT COUNT(*) FROM captures").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count, 2)

    def test_data_dir_from_environment(self):
        with tempfile.TemporaryDirectory() as env_dir:
            old = os.environ.get(ENV_DATA_DIR)
            os.environ[ENV_DATA_DIR] = env_dir
            try:
                store = CaptureStore()
                store.record_capture(ts(2), "venue:A", "BTC", "{}")
                store.close()
                self.assertTrue(store.path_for_day("2026-01-02").is_relative_to(env_dir))
            finally:
                if old is None:
                    del os.environ[ENV_DATA_DIR]
                else:
                    os.environ[ENV_DATA_DIR] = old


if __name__ == "__main__":
    unittest.main()
