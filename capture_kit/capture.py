"""The capture loop: poll each source on its cadence, store what comes back.

Sequential and blocking by design. A capture box's job is predictability;
the retry ladder already bounds how long one source can stall the loop
(attempts x timeout), and the scorecard shows exactly what that cost. If
you need more throughput, run more processes with disjoint source lists
rather than reaching for async.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone

from .http import RestClient
from .store import CaptureStore


@dataclass(frozen=True)
class Source:
    """One thing to poll: a name, a URL, a symbol label, and a cadence."""

    name: str
    url: str
    symbol: str
    cadence_s: int


def run_capture(
    sources: list[Source],
    store: CaptureStore,
    client: RestClient,
    duration_s: float,
    now_fn=None,
    sleep_fn=None,
    on_tick=None,
) -> dict[str, int]:
    """Poll every source on its cadence for ``duration_s`` seconds.

    Returns counts of captures and misses per source name. ``now_fn`` and
    ``sleep_fn`` are injectable for tests.
    """
    now_fn = now_fn or time.monotonic
    sleep_fn = sleep_fn or time.sleep
    counts: dict[str, int] = {}
    started = now_fn()
    next_due = {s.name: started for s in sources}

    while True:
        current = now_fn()
        if current - started >= duration_s:
            break

        due = [s for s in sources if current >= next_due[s.name]]
        if not due:
            soonest = min(next_due.values())
            sleep_fn(max(0.05, min(soonest - current, 1.0)))
            continue

        for source in due:
            ts = datetime.now(timezone.utc)
            result = client.get(source.url)
            if result.ok and result.body is not None:
                store.record_capture(ts, source.name, source.symbol,
                                     result.body.decode("utf-8", errors="replace"))
                counts[source.name] = counts.get(source.name, 0) + 1
            else:
                store.record_miss(ts, source.name, source.symbol,
                                  result.error or f"HTTP {result.status}")
            if on_tick:
                on_tick(source, result)
            # Schedule from the slot grid, not from completion time, so a
            # slow fetch does not drift every later slot.
            next_due[source.name] += source.cadence_s
            if next_due[source.name] < now_fn():
                next_due[source.name] = now_fn() + source.cadence_s

    return counts
