"""Physics-flavoured models of three rotating machines.

Each tick a machine turns its load (0..1) into motor current, speed, vibration and a
temperature that follows a first-order thermal lag. The numbers are plausible for 50 Hz
induction-motor drives (India's grid is 50 Hz), but thermal time constants are shortened
to minutes so that faults show up during a demo instead of over hours.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field


@dataclass(frozen=True)
class MachineSpec:
    name: str
    port: int
    rated_rpm: float          # synchronous speed minus full-load slip is applied below
    slip_at_full_load: float  # fraction, e.g. 0.02
    current_no_load_a: float
    current_full_load_a: float
    temp_rise_full_load_c: float  # steady-state rise above ambient at full load
    thermal_tau_s: float          # first-order thermal time constant
    vibration_base_mm_s: float    # healthy RMS velocity; ISO 10816 zone A/B
    load_profile: str             # "steady" or "batch"


DEFAULT_MACHINES: tuple[MachineSpec, ...] = (
    # 2-pole centrifugal pump: runs near 2950 rpm, steady load.
    MachineSpec("pump-01", 5020, 3000, 0.017, 7.0, 18.0, 30.0, 180.0, 1.8, "steady"),
    # 4-pole motor driving a fan/compressor: larger current, slower speed.
    MachineSpec("motor-01", 5021, 1500, 0.020, 12.0, 32.0, 40.0, 300.0, 1.4, "steady"),
    # Conveyor drive: load comes and goes as batches of material pass.
    MachineSpec("conveyor-01", 5022, 1500, 0.030, 4.0, 9.5, 25.0, 240.0, 2.2, "batch"),
)


@dataclass
class PhysicsEffects:
    """How active faults change the physics (sensor faults are applied later)."""

    vibration_multiplier: float = 1.0
    extra_heat_c: float = 0.0


@dataclass
class MachineModel:
    spec: MachineSpec
    rng: random.Random
    ambient_c: float = 28.0
    temperature_c: float = field(init=False)
    _load_walk: float = field(init=False, default=0.0)

    def __post_init__(self) -> None:
        # Start at the steady-state temperature for typical load so there is no warm-up ramp
        # that a detector would mistake for an anomaly.
        self.temperature_c = self._steady_state_temp(self._current_for_load(0.75), 0.0)

    def load_at(self, t_s: float) -> float:
        """Machine load 0..1 at time t (seconds since start)."""
        # A slow bounded random walk adds realistic wander on top of the profile.
        self._load_walk = max(-0.05, min(0.05, self._load_walk + self.rng.gauss(0, 0.002)))
        if self.spec.load_profile == "batch":
            # 120 s cycle: material on the belt ~70% of the time, smoothed edges.
            phase = (t_s % 120.0) / 120.0
            on = 0.5 * (1 + math.tanh((0.7 - phase) * 30)) * 0.5 * (1 + math.tanh(phase * 30))
            base = 0.35 + 0.5 * on
        else:
            base = 0.75 + 0.05 * math.sin(2 * math.pi * t_s / 600.0)
        return max(0.0, min(1.0, base + self._load_walk))

    def _current_for_load(self, load: float) -> float:
        s = self.spec
        return s.current_no_load_a + (s.current_full_load_a - s.current_no_load_a) * load

    def _steady_state_temp(self, current_a: float, extra_heat_c: float) -> float:
        # Copper losses scale with I^2, so temperature rise does too.
        ratio = current_a / self.spec.current_full_load_a
        return self.ambient_c + self.spec.temp_rise_full_load_c * ratio * ratio + extra_heat_c

    def step(self, t_s: float, dt_s: float, effects: PhysicsEffects) -> dict[str, float]:
        """Advance the model by dt and return true physical values for this tick."""
        s = self.spec
        load = self.load_at(t_s)

        current = self._current_for_load(load) * (1 + self.rng.gauss(0, 0.005))

        target = self._steady_state_temp(current, effects.extra_heat_c)
        alpha = 1.0 - math.exp(-dt_s / s.thermal_tau_s)  # exact discretisation of the lag
        self.temperature_c += (target - self.temperature_c) * alpha
        temperature = self.temperature_c + self.rng.gauss(0, 0.05)

        rpm = s.rated_rpm * (1 - s.slip_at_full_load * load) + self.rng.gauss(0, 0.8)

        # Vibration grows mildly with load; lognormal noise keeps it positive and skewed.
        vibration = (
            s.vibration_base_mm_s
            * (0.9 + 0.2 * load)
            * effects.vibration_multiplier
            * math.exp(self.rng.gauss(0, 0.04))
        )

        return {
            "temperature_c": temperature,
            "vibration_mm_s": vibration,
            "current_a": current,
            "speed_rpm": rpm,
        }
