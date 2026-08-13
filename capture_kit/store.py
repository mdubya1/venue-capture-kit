"""SQLite envelope storage with per-day files.

The envelope is deliberately dumb: (ts_utc, source, symbol, status, payload).
Parsing the payload is a research-time problem; capture time is for not
losing data. A capture service that parses at write time turns every venue
schema change into a data gap.

Rotation model: one database file per UTC day. Retention becomes file-level
deletion of old days, so the hot database is never pruned in place, and a
copy job that grabs yesterday's file can never race the writer. Misses are
recorded in the same day file so the scorecard can classify them later.

Paths come from the ``CAPTURE_KIT_DATA_DIR`` environment variable (or an
explicit argument); nothing is hardcoded.
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

ENV_DATA_DIR = "CAPTURE_KIT_DATA_DIR"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS captures (
    ts_utc  TEXT NOT NULL,
    source  TEXT NOT NULL,
    symbol  TEXT NOT NULL,
    status  TEXT NOT NULL,
    payload TEXT,
    PRIMARY KEY (ts_utc, source, symbol)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS misses (
    ts_utc  TEXT NOT NULL,
    source  TEXT NOT NULL,
    symbol  TEXT NOT NULL,
    reason  TEXT NOT NULL,
    PRIMARY KEY (ts_utc, source, symbol)
) WITHOUT ROWID;
"""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def day_of(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).strftime("%Y-%m-%d")


def iso_utc(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class CaptureRow:
    ts_utc: str
    source: str
    symbol: str
    status: str
    payload: str | None


class CaptureStore:
    """Writes captures and misses into one SQLite file per UTC day."""

    def __init__(self, data_dir: str | os.PathLike | None = None):
        root = data_dir or os.environ.get(ENV_DATA_DIR) or "data"
        self.data_dir = Path(root)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._conns: dict[str, sqlite3.Connection] = {}

    # -- connection management -------------------------------------------

    def path_for_day(self, day: str) -> Path:
        return self.data_dir / f"captures_{day.replace('-', '')}.db"

    def _conn_for_day(self, day: str) -> sqlite3.Connection:
        conn = self._conns.get(day)
        if conn is None:
            conn = sqlite3.connect(self.path_for_day(day))
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.executescript(_SCHEMA)
            conn.commit()
            self._conns[day] = conn
        return conn

    def close(self) -> None:
        for conn in self._conns.values():
            conn.commit()
            conn.close()
        self._conns.clear()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- writes -----------------------------------------------------------

    def record_capture(self, ts: datetime, source: str, symbol: str, payload: str,
                       status: str = "ok") -> None:
        day = day_of(ts)
        conn = self._conn_for_day(day)
        # INSERT OR REPLACE keeps re-runs and overlapping ticks idempotent:
        # the same (ts, source, symbol) slot can never double-count.
        conn.execute(
            "INSERT OR REPLACE INTO captures (ts_utc, source, symbol, status, payload) "
            "VALUES (?, ?, ?, ?, ?)",
            (iso_utc(ts), source, symbol, status, payload),
        )
        conn.commit()

    def record_miss(self, ts: datetime, source: str, symbol: str, reason: str) -> None:
        day = day_of(ts)
        conn = self._conn_for_day(day)
        conn.execute(
            "INSERT OR REPLACE INTO misses (ts_utc, source, symbol, reason) "
            "VALUES (?, ?, ?, ?)",
            (iso_utc(ts), source, symbol, reason),
        )
        conn.commit()

    # -- reads ------------------------------------------------------------

    def captures_for_day(self, day: str, source: str | None = None) -> list[CaptureRow]:
        path = self.path_for_day(day)
        if not path.exists():
            return []
        conn = self._conn_for_day(day)
        sql = "SELECT ts_utc, source, symbol, status, payload FROM captures"
        args: tuple = ()
        if source is not None:
            sql += " WHERE source = ?"
            args = (source,)
        sql += " ORDER BY ts_utc, source, symbol"
        return [CaptureRow(*row) for row in conn.execute(sql, args)]

    def misses_for_day(self, day: str, source: str | None = None) -> list[tuple[str, str, str, str]]:
        path = self.path_for_day(day)
        if not path.exists():
            return []
        conn = self._conn_for_day(day)
        sql = "SELECT ts_utc, source, symbol, reason FROM misses"
        args: tuple = ()
        if source is not None:
            sql += " WHERE source = ?"
            args = (source,)
        sql += " ORDER BY ts_utc, source, symbol"
        return list(conn.execute(sql, args))

    # -- maintenance ------------------------------------------------------

    def snapshot(self, day: str, dest: str | os.PathLike) -> Path:
        """Consistent copy of a day file while it may still be written.

        VACUUM INTO produces a coherent snapshot without stopping the writer;
        copying the raw file of a live WAL database does not.
        """
        dest = Path(dest)
        if dest.exists():
            dest.unlink()  # VACUUM INTO refuses to overwrite
        conn = self._conn_for_day(day)
        conn.execute("VACUUM INTO ?", (str(dest),))
        return dest
