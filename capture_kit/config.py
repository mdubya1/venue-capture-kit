"""Load sources and scoring specs from a JSON config file.

JSON because it is in the standard library everywhere this runs. The
config maps directly onto ``capture.Source`` and ``scorecard.SourceSpec``;
there is no clever layering to learn.

Example::

    {
      "sources": [
        {"name": "demo:BTC", "url": "https://...", "symbol": "BTC",
         "cadence_s": 10}
      ],
      "windows": [
        {"source": "demo:BTC", "start": "2026-01-01T02:00:00Z",
         "end": "2026-01-01T02:30:00Z"}
      ]
    }
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from .capture import Source
from .scorecard import SourceSpec, Window


def _parse_ts(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def load_config(path: str | Path) -> tuple[list[Source], list[SourceSpec]]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))

    sources = [
        Source(
            name=item["name"],
            url=item["url"],
            symbol=item["symbol"],
            cadence_s=int(item["cadence_s"]),
        )
        for item in raw.get("sources", [])
    ]

    windows_by_source: dict[str, list[Window]] = {}
    for item in raw.get("windows", []):
        windows_by_source.setdefault(item["source"], []).append(
            Window(start=_parse_ts(item["start"]), end=_parse_ts(item["end"]))
        )

    specs = [
        SourceSpec(
            name=s.name,
            cadence_s=s.cadence_s,
            windows=tuple(windows_by_source.get(s.name, ())),
        )
        for s in sources
    ]
    return sources, specs
