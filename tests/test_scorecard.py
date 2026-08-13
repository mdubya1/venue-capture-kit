"""Scorer edge cases: the places where a completeness number quietly lies."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from capture_kit.scorecard import SourceSpec, Window, render, score_day, score_source
from capture_kit.store import CaptureStore

DAY = "2026-01-02"
HOUR = 3600


def ts(hour, minute=0, second=0, day=2):
    return datetime(2026, 1, day, hour, minute, second, tzinfo=timezone.utc)


class ScorecardTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = CaptureStore(self._tmp.name)

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def spec(self, **kwargs):
        return SourceSpec(name="venue:TEST", cadence_s=HOUR, **kwargs)

    def capture_hours(self, hours):
        for h in hours:
            self.store.record_capture(ts(h, 0, 5), "venue:TEST", "TEST", "{}")

    def test_full_clean_day(self):
        self.capture_hours(range(24))
        score = score_source(self.store, DAY, self.spec())
        self.assertEqual((score.expected, score.captured, score.unexcused), (24, 24, 0))
        self.assertTrue(score.healthy)
        self.assertAlmostEqual(score.pct, 100.0)

    def test_missing_slots_are_unexcused_by_default(self):
        self.capture_hours(h for h in range(24) if h not in (3, 17))
        score = score_source(self.store, DAY, self.spec())
        self.assertEqual(score.unexcused, 2)
        self.assertFalse(score.healthy)
        self.assertEqual([s.hour for s in score.unexcused_slots], [3, 17])

    def test_declared_window_excuses_misses(self):
        self.capture_hours(h for h in range(24) if h not in (3, 4))
        window = Window(start=ts(3), end=ts(5))
        score = score_source(self.store, DAY, self.spec(windows=(window,)))
        self.assertEqual((score.excused, score.unexcused), (2, 0))
        self.assertTrue(score.healthy)
        self.assertAlmostEqual(score.pct, 100.0)  # 22 captured of 22 scoreable

    def test_window_end_is_exclusive(self):
        self.capture_hours(h for h in range(24) if h != 5)
        window = Window(start=ts(3), end=ts(5))  # covers slots 3 and 4 only
        score = score_source(self.store, DAY, self.spec(windows=(window,)))
        self.assertEqual(score.unexcused, 1)  # hour 5 is not covered

    def test_active_from_excuses_the_time_before_go_live(self):
        # Capture went live at noon; the morning is not a data gap.
        self.capture_hours(range(12, 24))
        score = score_source(self.store, DAY, self.spec(active_from=ts(12)))
        self.assertEqual((score.expected, score.captured, score.excused, score.unexcused),
                         (24, 12, 12, 0))
        self.assertTrue(score.healthy)

    def test_duplicates_in_one_slot_count_once(self):
        self.store.record_capture(ts(12, 0, 5), "venue:TEST", "TEST", "{}")
        self.store.record_capture(ts(12, 59, 59), "venue:TEST", "TEST", "{}")
        score = score_source(self.store, DAY, self.spec())
        self.assertEqual(score.captured, 1)

    def test_next_day_capture_does_not_leak_back(self):
        self.capture_hours(range(24))
        self.store.record_capture(ts(0, 0, 1, day=3), "venue:TEST", "TEST", "{}")
        score = score_source(self.store, DAY, self.spec())
        self.assertEqual(score.captured, 24)

    def test_live_day_judges_only_elapsed_slots(self):
        # At 12:30 the 12:00 slot is still in progress: 12 judged slots.
        self.capture_hours(range(12))
        score = score_source(self.store, DAY, self.spec(), now=ts(12, 30))
        self.assertEqual(score.expected, 12)
        self.assertEqual(score.unexcused, 0)

    def test_excusable_miss_reason_excuses_the_slot(self):
        self.capture_hours(h for h in range(24) if h not in (3, 17))
        self.store.record_miss(ts(3, 0, 5), "venue:TEST", "TEST", "maintenance")
        self.store.record_miss(ts(17, 0, 5), "venue:TEST", "TEST", "TimeoutError: read")
        score = score_source(self.store, DAY, self.spec())
        self.assertEqual(score.excused, 1)   # maintenance
        self.assertEqual(score.unexcused, 1)  # a timeout is not an excuse

    def test_empty_day_is_all_unexcused(self):
        score = score_source(self.store, DAY, self.spec())
        self.assertEqual((score.captured, score.unexcused), (0, 24))
        self.assertAlmostEqual(score.pct, 0.0)

    def test_render_lists_every_source_even_when_green(self):
        self.capture_hours(range(24))
        specs = [self.spec(), SourceSpec(name="venue:EMPTY", cadence_s=HOUR)]
        text = render(DAY, score_day(self.store, DAY, specs))
        self.assertIn("venue:TEST", text)
        self.assertIn("venue:EMPTY", text)
        self.assertIn("OK", text)
        self.assertIn("GAPS", text)
        self.assertIn("ATTENTION", text)

    def test_render_all_green_says_so_explicitly(self):
        self.capture_hours(range(24))
        text = render(DAY, score_day(self.store, DAY, [self.spec()]))
        self.assertIn("all sources complete", text)


if __name__ == "__main__":
    unittest.main()
