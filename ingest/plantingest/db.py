"""Batched, idempotent writes to TimescaleDB."""

from __future__ import annotations

import psycopg

from .model import SIGNALS, Row

# One statement per batch: each column is sent as one array and unnest() turns the arrays
# back into rows server-side. That is one round trip for thousands of rows (vs one per row),
# and unlike COPY it allows ON CONFLICT, which makes redelivered messages harmless.
_TYPES = ("timestamptz", "text", "text", "bigint", "bigint", "integer",
          *("double precision" for _ in SIGNALS), "timestamptz")
INSERT_SQL = (
    f"INSERT INTO telemetry ({', '.join(Row.COLUMNS)}) "
    f"SELECT * FROM unnest({', '.join(f'%s::{t}[]' for t in _TYPES)}) "
    "ON CONFLICT DO NOTHING"
)


class TelemetryWriter:
    """Owns one connection; reconnects lazily after a failure."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._conn: psycopg.Connection | None = None

    def _connection(self) -> psycopg.Connection:
        if self._conn is None or self._conn.closed:
            self._conn = psycopg.connect(self._dsn, connect_timeout=5)
        return self._conn

    def write(self, rows: list[Row]) -> int:
        """Insert rows in one transaction; returns how many were new (not duplicates).

        Raises psycopg.Error on failure; the caller keeps the batch and retries later.
        """
        if not rows:
            return 0
        columns = list(zip(*(r.values() for r in rows)))  # row-major -> column-major
        conn = self._connection()
        try:
            with conn.cursor() as cur:
                cur.execute(INSERT_SQL, [list(c) for c in columns])
                inserted = cur.rowcount
            conn.commit()
            return inserted
        except psycopg.DataError:
            conn.rollback()  # the connection is fine; a row is not
            raise
        except psycopg.Error:
            # Drop the connection: after e.g. a server restart it is unusable, and a fresh
            # one on the next attempt is the simplest correct recovery.
            try:
                conn.close()
            finally:
                self._conn = None
            raise

    def write_valid(self, rows: list[Row]) -> tuple[int, list[Row]]:
        """Like write(), but rows the database refuses are returned instead of blocking the
        rest. Halving the batch finds each bad row in about log2(n) extra writes."""
        try:
            return self.write(rows), []
        except psycopg.DataError:
            if len(rows) == 1:
                return 0, rows
        half = len(rows) // 2
        first, bad_first = self.write_valid(rows[:half])
        second, bad_second = self.write_valid(rows[half:])
        return first + second, bad_first + bad_second

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
