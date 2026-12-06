"""Where the copilot's tools get their data: TimescaleDB (live) or an in-memory scenario
(evaluation). Both expose the same three reads, so the tools, the prompt and the agent loop
are identical in the eval and in production.

Time is always "now" from the backend: wall-clock now for the database, the scenario's
"now" for a fixture. Fixtures never show data after their "now", so the model cannot see the
future of the fault it is diagnosing.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .retrieval import CORPUS_DIR

SIGNALS = ("temperature_c", "vibration_mm_s", "current_a", "speed_rpm")
MACHINES = ("pump-01", "motor-01", "conveyor-01")

Row = tuple[int, dict[str, float | None]]  # (ts_ms, {signal: value or None for bad quality})


@dataclass
class AlarmRow:
    machine: str
    detector: str
    signal: str
    started_ms: int
    raised_ms: int
    ended_ms: int | None  # None while open
    peak_score: float | None


class Backend(Protocol):
    def now_ms(self) -> int: ...
    def telemetry(self, machine: str, start_ms: int, end_ms: int) -> list[Row]: ...
    def alarms(self, machine: str | None, since_ms: int) -> list[AlarmRow]: ...


def maintenance_log(machine: str, path: Path = CORPUS_DIR / "maintenance_log.json") -> list[dict]:
    """Maintenance history is a file written for this repo (no live source to query)."""
    entries = json.loads(path.read_text(encoding="utf-8"))
    return sorted((e for e in entries if e["machine"] == machine), key=lambda e: e["date"])


class FixtureBackend:
    """A scenario: telemetry per machine and the alarms the detectors raised on it."""

    def __init__(self, now_ms: int, rows: dict[str, list[Row]], alarms: list[AlarmRow]) -> None:
        self._now = now_ms
        self._rows = {m: [r for r in rs if r[0] <= now_ms] for m, rs in rows.items()}
        # An alarm raised after "now" does not exist yet; one that ended after "now" is open.
        self._alarms = [
            AlarmRow(a.machine, a.detector, a.signal, a.started_ms, a.raised_ms,
                     a.ended_ms if a.ended_ms is not None and a.ended_ms <= now_ms else None,
                     a.peak_score)
            for a in alarms if a.raised_ms <= now_ms]

    def now_ms(self) -> int:
        return self._now

    def telemetry(self, machine: str, start_ms: int, end_ms: int) -> list[Row]:
        return [r for r in self._rows.get(machine, []) if start_ms <= r[0] <= end_ms]

    def alarms(self, machine: str | None, since_ms: int) -> list[AlarmRow]:
        return [a for a in self._alarms
                if (machine is None or a.machine == machine)
                and (a.ended_ms is None or a.ended_ms >= since_ms)]


class DbBackend:
    """Live data. Connects as the read-only `copilot` role."""

    def __init__(self, conninfo: str) -> None:
        import psycopg  # only the live path needs a database driver

        self._conn = psycopg.connect(conninfo, autocommit=True)

    def now_ms(self) -> int:
        return int(self._conn.execute(
            "SELECT (extract(epoch FROM now()) * 1000)::bigint").fetchone()[0])

    def telemetry(self, machine: str, start_ms: int, end_ms: int) -> list[Row]:
        cur = self._conn.execute(
            f"""SELECT (extract(epoch FROM time) * 1000)::bigint, {", ".join(SIGNALS)}
                FROM telemetry
                WHERE machine = %s AND time BETWEEN to_timestamp(%s / 1000.0)
                                                AND to_timestamp(%s / 1000.0)
                ORDER BY time""", (machine, start_ms, end_ms))
        return [(r[0], dict(zip(SIGNALS, r[1:]))) for r in cur]

    def alarms(self, machine: str | None, since_ms: int) -> list[AlarmRow]:
        cur = self._conn.execute(
            """SELECT machine, detector, signal,
                      (extract(epoch FROM started_at) * 1000)::bigint,
                      (extract(epoch FROM raised_at) * 1000)::bigint,
                      (extract(epoch FROM ended_at) * 1000)::bigint, peak_score
               FROM anomalies
               WHERE (%s::text IS NULL OR machine = %s)
                 AND (ended_at IS NULL OR ended_at >= to_timestamp(%s / 1000.0))
               ORDER BY raised_at""", (machine, machine, since_ms))
        return [AlarmRow(*r) for r in cur]
