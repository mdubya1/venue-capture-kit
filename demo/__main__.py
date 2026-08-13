"""Demo: capture live public market data for a minute, then score it.

    python -m demo                # live: public Kraken REST endpoints
    python -m demo --offline      # no network: synthetic random-walk source
    python -m demo --duration 30  # shorter run

Data lands in CAPTURE_KIT_DATA_DIR (default ./data), one SQLite file per
UTC day. The run ends by printing the day's completeness scorecard.

The offline source deliberately fails a fraction of its requests with a
read timeout so you can watch the retry ladder absorb them: those ticks
report attempts > 1 and still capture.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

from capture_kit import (
    CaptureStore,
    RestClient,
    RetryPolicy,
    Source,
    SourceSpec,
    load_config,
    render,
    run_capture,
    score_day,
)
from capture_kit.store import day_of, utc_now


class _SyntheticResponse:
    def __init__(self, body: bytes):
        self._body = body
        self.status = 200
        self.headers = {}

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class SyntheticVenue:
    """A stand-in venue: random-walk prices, occasional read timeouts."""

    def __init__(self, fail_rate: float = 0.15, seed: int | None = None):
        self.prices: dict[str, float] = {}
        self.fail_rate = fail_rate
        self.rng = random.Random(seed)

    def urlopen(self, request, timeout=None):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        if self.rng.random() < self.fail_rate:
            raise TimeoutError("synthetic read timeout")
        price = self.prices.get(url, 100.0)
        price *= 1.0 + self.rng.uniform(-0.001, 0.001)
        self.prices[url] = price
        body = json.dumps(
            {"ts": utc_now().isoformat(), "price": round(price, 4)}
        ).encode("utf-8")
        return _SyntheticResponse(body)


def offline_sources() -> list[Source]:
    return [
        Source(name=f"offline:{sym}", url=f"synthetic://{sym}", symbol=sym, cadence_s=10)
        for sym in ("BTC", "ETH", "SOL")
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m demo", description=__doc__)
    parser.add_argument("--offline", action="store_true",
                        help="use the synthetic venue instead of the network")
    parser.add_argument("--duration", type=float, default=60.0,
                        help="capture run length in seconds (default 60)")
    parser.add_argument("--data-dir", default=None,
                        help="where the SQLite day files go "
                             "(default: CAPTURE_KIT_DATA_DIR or ./data)")
    parser.add_argument("--config", default=None,
                        help="sources JSON (default: the bundled demo config)")
    args = parser.parse_args(argv)

    if args.offline:
        sources = offline_sources()
        client = RestClient(
            urlopen_fn=SyntheticVenue().urlopen,
            policy=RetryPolicy(attempts=4, base_delay=0.1, max_delay=0.5),
        )
    else:
        config_path = Path(args.config) if args.config else Path(__file__).parent / "sources.json"
        sources, _specs = load_config(config_path)
        client = RestClient(timeout=10.0)

    run_start = utc_now()
    print(f"capturing {len(sources)} source(s) for {args.duration:.0f}s "
          f"({'offline synthetic' if args.offline else 'live public REST'})")

    def on_tick(source: Source, result) -> None:
        mark = "ok " if result.ok else "MISS"
        extra = f" attempts={result.attempts}" if result.attempts > 1 else ""
        print(f"  {mark} {source.name:<16} {result.elapsed:5.2f}s{extra}"
              + (f" [{result.error}]" if not result.ok else ""))

    with CaptureStore(args.data_dir) as store:
        run_capture(sources, store, client, duration_s=args.duration, on_tick=on_tick)

        day = day_of(run_start)
        specs = [
            SourceSpec(name=s.name, cadence_s=s.cadence_s, active_from=run_start)
            for s in sources
        ]
        scores = score_day(store, day, specs, now=utc_now())
        print()
        print(render(day, scores))
        print("(slots before this run started are excused via active_from: "
              "a capture that went live at noon did not miss the morning)")
        print(f"\ndata: {store.path_for_day(day)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
