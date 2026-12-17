"""Live detection: read new telemetry from TimescaleDB, run the detectors, write alarms.

Every POLL_S seconds the service fetches rows written since its cursor, feeds each machine's
samples through the detectors (the same streaming code the offline evaluation
scores), and upserts alarm events into the `anomalies` table: a row
when an alarm is raised, then the same row updated with ended_at when it clears.

Decisions worth defending:
* Cursor on ingested_at, not time. Rows replayed from the collector's disk buffer after an
  outage carry old sample times but new ingest times; a cursor on `time` would skip them.
  The query stops LAG_S before now(), because a row gets its ingested_at before its
  transaction commits, and a row committed late must not fall behind the cursor.
* Sample times must increase per machine. A row older than the last one processed (rare:
  a late replay) is counted and skipped, because the detectors' state assumes time order.
* Catch up from history. At start the service replays the last WARMUP_S of data without
  writing alarms, so a restart does not cause a burst of alarms.
* The service only reads telemetry and writes anomalies (role `detect`).
"""

from __future__ import annotations

import json
import logging
import os
import signal
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import joblib
import numpy as np
import psycopg
from prometheus_client import Counter, Gauge, start_http_server

from .events import Alarm, EventBuilder
from .ewma import Ewma
from .limits import VIBRATION, VibrationLimit
from .rules import Rules
from .series import SIGNALS, Series
from .train import Models

log = logging.getLogger("plantdetect")

ROWS = Counter("plantdetect_rows_total", "Telemetry rows processed")
OUT_OF_ORDER = Counter("plantdetect_rows_out_of_order_total", "Rows skipped: older than last")
RAISED = Counter("plantdetect_alarms_raised_total", "Alarms raised", ["detector", "machine"])
OPEN = Gauge("plantdetect_alarms_open", "Alarms currently open", ["detector", "machine"])
LAG = Gauge("plantdetect_lag_seconds", "now() minus the newest sample time processed")
DB_ERRORS = Counter("plantdetect_db_errors_total", "Failed DB round trips")

FETCH = f"""
SELECT ingested_at, machine, (extract(epoch FROM time) * 1000)::bigint,
       {", ".join(SIGNALS)}
FROM telemetry
WHERE ingested_at > %s AND ingested_at <= clock_timestamp() - make_interval(secs => %s)
ORDER BY ingested_at
LIMIT 50000
"""
UPSERT = """
INSERT INTO anomalies (machine, detector, signal, started_at, raised_at, ended_at, peak_score)
VALUES (%s, %s, %s, to_timestamp(%s / 1000.0), to_timestamp(%s / 1000.0),
        to_timestamp(%s / 1000.0), %s)
ON CONFLICT (machine, detector, started_at)
DO UPDATE SET ended_at = EXCLUDED.ended_at, peak_score = EXCLUDED.peak_score,
              updated_at = now()
"""


class MachineState:
    def __init__(self, machine: str, models: Models, cfg: dict) -> None:
        self.machine = machine
        self.last_ts = -1
        k, clear = cfg["debounce_k"], cfg["clear_s"]
        baseline = models.baseline[machine]
        # Deployed: rules + EWMA, the best on validation data, plus the limit for slow wear. Isolation
        # Forest is evaluated offline only: on the test week it raised about 48 false alarms
        # per machine-day and caught fewer faults (RESULTS.md, M4).
        self.detectors = {
            "rules": Rules(models.flatline_len[machine]),
            "ewma": Ewma(cfg["ewma_half_life_s"], cfg["ewma_z"], baseline=baseline),
            "limit": VibrationLimit(baseline[0][VIBRATION]),
        }
        self.events = {n: EventBuilder(machine, n, k, clear) for n in self.detectors}

    def feed(self, s: Series) -> list[Alarm]:
        """Returns alarms raised, updated or closed by this chunk (to upsert)."""
        changed: list[Alarm] = []
        for name, det in self.detectors.items():
            raised, closed = self.events[name].update(s, det.update(s))
            changed += raised + closed + list(self.events[name].open.values())
            RAISED.labels(name, self.machine).inc(len(raised))
            OPEN.labels(name, self.machine).set(len(self.events[name].open))
        return changed


class DetectService:
    def __init__(self) -> None:
        e = os.environ.get
        self.dsn = (f"host={e('DB_HOST', 'timescaledb')} port={e('DB_PORT', '5432')} "
                    f"dbname={e('DB_NAME', 'plantpulse')} user={e('DB_USER', 'detect')} "
                    f"password={e('DB_PASSWORD', '')} connect_timeout=5")
        self.poll_s = float(e("POLL_S", "2"))
        self.lag_s = float(e("LAG_S", "2"))
        self.models: Models = joblib.load(e("MODELS_PATH", "/app/models/models.joblib"))
        self.cfg = json.loads(Path(e("CONFIG_PATH", "/app/config/detectors.json")).read_text())
        self.metrics_port = int(e("METRICS_PORT", "9466"))
        self.state = {m: MachineState(m, self.models, self.cfg) for m in self.models.iforest}
        self.cursor = datetime.now(timezone.utc) - timedelta(seconds=self.cfg["warmup_s"] + 60)
        self.warm_until = datetime.now(timezone.utc)
        # Alarm changes not yet written. Detector state has already moved on, so a failed
        # write must be retried, not dropped. Keyed like the table's primary key.
        self.pending: dict[tuple[str, str, int], Alarm] = {}
        self.stop = threading.Event()

    def step(self, conn: psycopg.Connection) -> int:
        rows = conn.execute(FETCH, (self.cursor, self.lag_s)).fetchall()
        if not rows:
            return 0
        self.cursor = rows[-1][0]
        writing = self.cursor > self.warm_until
        per_machine: dict[str, list] = {}
        for r in rows:
            per_machine.setdefault(r[1], []).append(r)
        changed: list[Alarm] = []
        newest = 0
        for machine, mrows in per_machine.items():
            st = self.state.get(machine)
            if st is None:
                continue  # a machine without a trained model
            mrows.sort(key=lambda r: r[2])
            fresh = [r for r in mrows if r[2] > st.last_ts]
            OUT_OF_ORDER.inc(len(mrows) - len(fresh))
            if not fresh:
                continue
            st.last_ts = fresh[-1][2]
            newest = max(newest, st.last_ts)
            s = Series(np.array([r[2] for r in fresh], dtype=np.int64),
                       np.array([[np.nan if v is None else v for v in r[3:]] for r in fresh],
                                dtype=np.float64))
            changed += st.feed(s)
        ROWS.inc(len(rows))
        if newest:
            LAG.set(time.time() - newest / 1000)
        if writing:
            self.pending.update({(a.machine, a.detector, a.start_ts): a for a in changed})
        self.write_pending(conn)
        return len(rows)

    def write_pending(self, conn: psycopg.Connection) -> None:
        if not self.pending:
            return
        with conn.transaction():
            for a in self.pending.values():
                conn.execute(UPSERT, (a.machine, a.detector, a.signal, a.start_ts,
                                      a.raise_ts, a.end_ts if a.closed else None,
                                      a.peak_score if np.isfinite(a.peak_score) else None))
        self.pending.clear()

    def run(self) -> None:
        start_http_server(self.metrics_port)
        log.info("detect started: machines %s, config %s", sorted(self.state), self.cfg)
        conn = None
        while not self.stop.is_set():
            try:
                if conn is None:
                    conn = psycopg.connect(self.dsn, autocommit=True)
                    # Alarms a previous run left open can never be closed by this run's
                    # state; close them where they were last seen.
                    n = conn.execute("UPDATE anomalies SET ended_at = updated_at "
                                     "WHERE ended_at IS NULL").rowcount
                    log.info("connected to database (closed %d stale open alarms)", n)
                if self.step(conn) == 50000:
                    continue  # more to read: no sleep
            except psycopg.Error as exc:
                DB_ERRORS.inc()
                log.warning("db error (retrying): %s", str(exc).strip())
                if conn is not None:
                    conn.close()
                conn = None
            self.stop.wait(self.poll_s)
        if conn is not None:
            conn.close()
        log.info("detect stopped")


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    svc = DetectService()
    signal.signal(signal.SIGTERM, lambda *_: svc.stop.set())
    signal.signal(signal.SIGINT, lambda *_: svc.stop.set())
    svc.run()


if __name__ == "__main__":
    main()
