"""The plant as a whole: machine models plus the fault injector, advanced one tick at a time.

Both the live Modbus server (server.py) and the offline dataset generator (offline.py) call
Plant.step(), so the data used to evaluate detectors comes from exactly the code the live
plant runs.
"""

from __future__ import annotations

import random

from .faults import FaultInjector, GroundTruthLog
from .machines import DEFAULT_MACHINES, MachineModel, MachineSpec


class Plant:
    def __init__(
        self,
        log: GroundTruthLog,
        seed: int,
        mean_fault_interval_s: float | None = None,
        specs: tuple[MachineSpec, ...] = DEFAULT_MACHINES,
    ) -> None:
        rng = random.Random(seed)
        self.models = [MachineModel(spec, random.Random(rng.random())) for spec in specs]
        self.injector = FaultInjector(
            [m.spec.name for m in self.models], log, rng, mean_fault_interval_s
        )

    def step(self, ts_ms: int, t_s: float, dt_s: float) -> dict[str, dict[str, float | None]]:
        """Advance every machine by one tick; return what each PLC reports (None = bad)."""
        self.injector.expire(ts_ms)
        self.injector.maybe_start_random(ts_ms, dt_s)
        reported = {}
        for m in self.models:
            name = m.spec.name
            true_values = m.step(t_s, dt_s, self.injector.physics_effects(name, ts_ms))
            reported[name] = self.injector.apply_sensor_faults(name, true_values)
        return reported
