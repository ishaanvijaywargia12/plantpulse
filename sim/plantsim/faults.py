"""Fault injector with ground-truth logging.

Two kinds of fault:

* Physical faults change what the machine actually does:
    - bearing_wear: vibration grows exponentially over the fault window (run-to-failure
      shape), with a little extra friction heat.
    - overheat: cooling failure; a heat offset is added and temperature climbs through
      the machine's thermal lag.
* Sensor faults change only what the PLC reports:
    - sensor_dropout: one signal reads as the 0xFFFF sentinel.
    - stuck_value: one signal freezes at the value it had when the fault started.

Every fault writes a "start" and an "end" line to a JSONL ground-truth file. That file is
the only place fault state is recorded; it never enters the telemetry path.
"""

from __future__ import annotations

import itertools
import json
import math
import random
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TextIO

from .machines import PhysicsEffects
from .registers import SIGNAL_NAMES

FAULT_TYPES = ("bearing_wear", "overheat", "sensor_dropout", "stuck_value")
SENSOR_FAULTS = {"sensor_dropout", "stuck_value"}

# Which signal a physical fault mainly shows up in (used for scoring later).
PRIMARY_SIGNAL = {"bearing_wear": "vibration_mm_s", "overheat": "temperature_c"}

# Random fault durations in seconds (min, max).
DEFAULT_DURATIONS = {
    "bearing_wear": (180.0, 420.0),
    "overheat": (120.0, 300.0),
    "sensor_dropout": (15.0, 60.0),
    "stuck_value": (30.0, 120.0),
}

BEARING_MAX_MULTIPLIER = 4.0  # ~1.8 mm/s -> ~7 mm/s, i.e. into ISO 10816 zone C/D
BEARING_GROWTH = 3.0          # curvature of the exponential growth
BEARING_EXTRA_HEAT_C = 6.0
OVERHEAT_EXTRA_HEAT_C = 35.0


@dataclass
class Fault:
    fault_id: int
    machine: str
    type: str
    signal: str
    start_ts_ms: int
    end_ts_ms: int
    source: str  # "random" or "manual"
    stuck_value: float | None = field(default=None, repr=False)

    def progress(self, now_ms: int) -> float:
        span = max(1, self.end_ts_ms - self.start_ts_ms)
        return min(1.0, max(0.0, (now_ms - self.start_ts_ms) / span))


class GroundTruthLog:
    """Append-only JSONL writer. Flushes every line so a crash loses nothing."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream

    @classmethod
    def open(cls, path: Path) -> "GroundTruthLog":
        path.parent.mkdir(parents=True, exist_ok=True)
        return cls(path.open("a", encoding="utf-8"))

    def write(self, event: str, fault: Fault, now_ms: int) -> None:
        record = {k: v for k, v in asdict(fault).items() if k != "stuck_value"}
        record.update(event=event, ts_ms=now_ms)
        self._stream.write(json.dumps(record) + "\n")
        self._stream.flush()


class FaultInjector:
    """Starts, applies and ends faults. Thread-safe: the HTTP API calls inject()."""

    def __init__(
        self,
        machines: list[str],
        log: GroundTruthLog,
        rng: random.Random,
        mean_interval_s: float | None = None,
    ) -> None:
        self._machines = list(machines)
        self._log = log
        self._rng = rng
        self._mean_interval_s = mean_interval_s  # None disables random faults
        self._active: dict[str, Fault] = {}  # at most one fault per machine
        self._ids = itertools.count(1)
        self._lock = threading.Lock()

    # ---- starting faults -------------------------------------------------------------

    def inject(
        self,
        machine: str,
        fault_type: str,
        duration_s: float,
        now_ms: int,
        signal: str | None = None,
        source: str = "manual",
    ) -> Fault:
        if machine not in self._machines:
            raise ValueError(f"unknown machine {machine!r}")
        if fault_type not in FAULT_TYPES:
            raise ValueError(f"unknown fault type {fault_type!r}")
        if duration_s <= 0:
            raise ValueError("duration_s must be positive")
        if fault_type in SENSOR_FAULTS:
            signal = signal or self._rng.choice(SIGNAL_NAMES)
            if signal not in SIGNAL_NAMES:
                raise ValueError(f"unknown signal {signal!r}")
        else:
            signal = PRIMARY_SIGNAL[fault_type]

        with self._lock:
            if machine in self._active:
                raise ValueError(f"{machine} already has an active fault")
            fault = Fault(
                fault_id=next(self._ids),
                machine=machine,
                type=fault_type,
                signal=signal,
                start_ts_ms=now_ms,
                end_ts_ms=now_ms + int(duration_s * 1000),
                source=source,
            )
            self._active[machine] = fault
            self._log.write("start", fault, now_ms)
            return fault

    def maybe_start_random(self, now_ms: int, dt_s: float) -> None:
        """Poisson arrivals: each idle machine starts a fault with probability dt/mean."""
        if not self._mean_interval_s:
            return
        p = 1.0 - math.exp(-dt_s / self._mean_interval_s)
        for machine in self._machines:
            if machine in self._active or self._rng.random() >= p:
                continue
            fault_type = self._rng.choice(FAULT_TYPES)
            duration = self._rng.uniform(*DEFAULT_DURATIONS[fault_type])
            try:
                self.inject(machine, fault_type, duration, now_ms, source="random")
            except ValueError:
                pass  # a manual fault started on this machine in the meantime

    def set_mean_interval(self, mean_interval_s: float | None) -> None:
        """Turn random faults on (mean seconds between faults per idle machine) or off."""
        if mean_interval_s is not None and mean_interval_s <= 0:
            mean_interval_s = None
        with self._lock:
            self._mean_interval_s = mean_interval_s

    # ---- applying faults -------------------------------------------------------------

    def expire(self, now_ms: int) -> None:
        with self._lock:
            for machine, fault in list(self._active.items()):
                if now_ms >= fault.end_ts_ms:
                    del self._active[machine]
                    self._log.write("end", fault, now_ms)

    def physics_effects(self, machine: str, now_ms: int) -> PhysicsEffects:
        with self._lock:
            fault = self._active.get(machine)
        effects = PhysicsEffects()
        if fault is None:
            return effects
        if fault.type == "bearing_wear":
            p = fault.progress(now_ms)
            growth = (math.exp(BEARING_GROWTH * p) - 1) / (math.exp(BEARING_GROWTH) - 1)
            effects.vibration_multiplier = 1.0 + (BEARING_MAX_MULTIPLIER - 1.0) * growth
            effects.extra_heat_c = BEARING_EXTRA_HEAT_C * p
        elif fault.type == "overheat":
            effects.extra_heat_c = OVERHEAT_EXTRA_HEAT_C
        return effects

    def apply_sensor_faults(
        self, machine: str, signals: dict[str, float]
    ) -> dict[str, float | None]:
        """Return what the PLC would report, given the true values."""
        reported: dict[str, float | None] = dict(signals)
        with self._lock:
            fault = self._active.get(machine)
            if fault is None or fault.type not in SENSOR_FAULTS:
                return reported
            if fault.type == "sensor_dropout":
                reported[fault.signal] = None
            else:  # stuck_value: remember the first value and keep reporting it
                if fault.stuck_value is None:
                    fault.stuck_value = signals[fault.signal]
                reported[fault.signal] = fault.stuck_value
        return reported

    def active(self) -> list[dict]:
        with self._lock:
            return [
                {k: v for k, v in asdict(f).items() if k != "stuck_value"}
                for f in self._active.values()
            ]
