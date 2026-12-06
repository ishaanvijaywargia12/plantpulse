"""Generate labelled datasets faster than real time, for training and scoring detectors.

The generator runs the same Plant.step() as the live simulator, at the same tick rate, and
samples it the way the collector does (every poll_ms). Values go through the register
encoding and back, so they carry the same quantisation (0.01 units, whole rpm) and the same
None-for-bad-sensor as rows in TimescaleDB.

It skips Modbus, MQTT and the database. Their effect on data (latency of tens of ms) is far
below the detectors' time scale, and the live end-to-end check covers the real path.

    python -m plantsim.offline --hours 24 --seed 2 --fault-interval 1800 --out data/val
writes data/val/telemetry.csv and data/val/ground_truth.jsonl.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
from dataclasses import dataclass
from pathlib import Path

from .faults import GroundTruthLog
from .plant import Plant
from .registers import SENSOR_FAULT, SIGNALS, encode_value

DEFAULT_EPOCH_MS = 1_798_761_600_000  # 2027-01-01T00:00:00Z, an arbitrary fixed start


@dataclass
class Dataset:
    """samples: one row per poll and machine, (ts_ms, machine, {signal: value or None})."""

    samples: list[tuple[int, str, dict[str, float | None]]]
    ground_truth: list[dict]  # GroundTruthLog records ("start" and "end" lines)
    hours: float
    seed: int

    def faults(self) -> list[dict]:
        """One dict per fault (its start record). end_ts_ms is the scheduled end; a fault
        still running when the dataset ends keeps it, and scorers clip to the data."""
        return [{k: v for k, v in r.items() if k not in ("event", "ts_ms")}
                for r in self.ground_truth if r["event"] == "start"]


@dataclass(frozen=True)
class ScheduledFault:
    at_s: float          # seconds after the start of the dataset
    machine: str
    fault_type: str
    duration_s: float
    signal: str | None = None  # sensor faults only; None = random signal


def quantise(value: float | None, scale: float) -> float | None:
    """What the collector decodes after the value went through a u16 register."""
    raw = encode_value(value, scale)
    return None if raw == SENSOR_FAULT else round(raw * scale, 6)


def generate(
    hours: float,
    seed: int,
    mean_fault_interval_s: float | None,
    tick_hz: float = 10.0,
    poll_ms: int = 500,
    epoch_ms: int = DEFAULT_EPOCH_MS,
    inject: tuple[ScheduledFault, ...] = (),
) -> Dataset:
    """inject: faults to start at fixed times (logged as "manual"), e.g. to build one
    labelled scenario per fault type."""
    stream = io.StringIO()
    plant = Plant(GroundTruthLog(stream), seed, mean_fault_interval_s)
    dt = 1.0 / tick_hz
    ticks_per_poll = max(1, round(poll_ms / 1000 * tick_hz))
    n_ticks = int(hours * 3600 * tick_hz)
    samples: list[tuple[int, str, dict[str, float | None]]] = []
    pending = sorted(inject, key=lambda f: f.at_s)
    for i in range(n_ticks):
        ts = epoch_ms + round(i * dt * 1000)
        while pending and i * dt >= pending[0].at_s:
            f = pending.pop(0)
            plant.injector.inject(f.machine, f.fault_type, f.duration_s, ts, f.signal)
        reported = plant.step(ts, i * dt, dt)
        if i % ticks_per_poll == 0:
            for name, values in reported.items():
                samples.append((ts, name, {s.name: quantise(values[s.name], s.scale)
                                           for s in SIGNALS}))
    truth = [json.loads(line) for line in stream.getvalue().splitlines()]
    return Dataset(samples, truth, hours, seed)


def write(ds: Dataset, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    names = [s.name for s in SIGNALS]
    with (out / "telemetry.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["ts_ms", "machine", *names])
        for ts, machine, values in ds.samples:
            w.writerow([ts, machine, *("" if values[n] is None else values[n] for n in names)])
    with (out / "ground_truth.jsonl").open("w") as f:
        for r in ds.ground_truth:
            f.write(json.dumps(r) + "\n")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--hours", type=float, required=True)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--fault-interval", type=float, default=0,
                    help="mean seconds between random faults per machine; 0 = none")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    ds = generate(a.hours, a.seed, a.fault_interval or None)
    write(ds, a.out)
    print(f"{len(ds.samples)} samples, {len(ds.faults())} faults -> {a.out}")


if __name__ == "__main__":
    main()
