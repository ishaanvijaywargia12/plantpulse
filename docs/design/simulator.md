# Design note: plant simulator

## Job

Stand in for three PLC-connected machines, so the rest of the stack sees realistic Modbus
traffic and realistic faults, with a ground-truth record to score detectors against.

## Machines

| Machine | Port | Speed | Healthy vibration | Load profile |
|---------|------|-------|-------------------|--------------|
| pump-01 | 5020 | ~2950 rpm (2-pole, 50 Hz) | ~1.8 mm/s RMS | steady, slow 10-min wave |
| motor-01 | 5021 | ~1470 rpm (4-pole) | ~1.4 mm/s | steady |
| conveyor-01 | 5022 | ~1470 rpm | ~2.2 mm/s | batches: 120 s cycle, ~70% loaded |

Every 100 ms (`TICK_HZ=10`) each machine turns its load into:

- **current**: linear between no-load and full-load current, plus 0.5% noise.
- **temperature**: first-order lag towards `ambient + rise * (I/I_full)^2`, because copper
  losses scale with I². The lag uses the exact discretisation `1 - exp(-dt/tau)`. Time
  constants are 3–5 minutes, compressed from real motors' 20–40 minutes so faults show up
  during a demo.
- **speed**: rated speed minus slip, which grows with load.
- **vibration**: RMS velocity, rising mildly with load, with lognormal noise (always
  positive, right-skewed). Healthy values sit in ISO 10816 zones A/B.

The simulator outputs summary values (RMS), not waveforms, as a real PLC does.

## Faults

| Type | Kind | Effect | Ground-truth signal |
|------|------|--------|---------------------|
| bearing_wear | physical | Vibration x1 → x4 along an exponential curve over the fault window, plus up to +6 °C | vibration_mm_s |
| overheat | physical | +35 °C heat offset; temperature climbs through the thermal lag | temperature_c |
| sensor_dropout | sensor | One signal reads 0xFFFF (published as `null`) | chosen signal |
| stuck_value | sensor | One signal freezes at its value when the fault started | chosen signal |

Faults start by hand (`POST /faults`, or `make fault M=pump-01 T=overheat D=120`) or at random
(`FAULT_MEAN_INTERVAL_S`; Poisson arrivals, seeded by `FAULT_SEED` for reproducible runs).
Each machine has at most one active fault.

Ground truth goes only to `/data/ground_truth.jsonl`, as a `start` and an `end` line per
fault, flushed per line. Fault state never appears in the registers, so a detector cannot
cheat by reading it.

## Why pymodbus 3.9.2

pymodbus (BSD-3-Clause) is the most widely used Python Modbus stack. Versions 3.10 to 3.16
deprecate the datastore API in favour of a new `SimDevice` API that was still changing, so
the version is pinned at 3.9.2, the last release with the stable datastore API. Each tick
writes a machine's whole register block in one `setValues` call. Because the asyncio server
handles requests on the same event loop, a poll can never see half an update.

## One plant, two drivers (M4)

`Plant.step()` (`plant.py`) advances every machine and the fault injector by one tick. The live
server calls it at 10 Hz and writes registers. `plantsim.offline` calls it as fast as it can
(about 0.3 s per simulated hour), samples it at the collector's 2 Hz, and passes values through
the register encoding, to make labelled train, validation and test sets for the detectors. The
two cannot drift apart because they share the same code.

Random faults can be switched on and off while the server runs (`POST /random_faults
{"mean_interval_s": 300}`), so the live detection check does not need a restart, which would
reset the thermal state and make the collector reconnect.

## Not yet done

- Vibration comes from the model, not from a public bearing dataset. The NASA IMS dataset's
  licence is unclear (see PLAN.md), so it was not used for M4 either.
- OPC UA endpoint (M2b).
