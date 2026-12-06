import io
import json
import random
import statistics

import pytest

from plantsim.faults import FaultInjector, GroundTruthLog
from plantsim.machines import DEFAULT_MACHINES, MachineModel, PhysicsEffects
from plantsim.registers import SENSOR_FAULT, encode_block, encode_u64, encode_value
from tools.mqtt_probe import percentile

MACHINES = [m.name for m in DEFAULT_MACHINES]


# ---- registers ---------------------------------------------------------------------------

def test_encode_value_scales_rounds_and_clamps():
    assert encode_value(55.237, 0.01) == 5524
    assert encode_value(-3.0, 0.01) == 0
    assert encode_value(1e9, 0.01) == SENSOR_FAULT - 1  # never collides with the sentinel
    assert encode_value(None, 0.01) == SENSOR_FAULT


def test_encode_u64_is_big_endian_word_order():
    ts = 1_733_400_000_123
    words = encode_u64(ts)
    assert len(words) == 4
    assert (words[0] << 48) | (words[1] << 32) | (words[2] << 16) | words[3] == ts


def test_encode_block_layout():
    block = encode_block(1_000, 70_000, {"temperature_c": 50.0, "vibration_mm_s": None,
                                          "current_a": 10.5, "speed_rpm": 2950.4})
    assert block[3] == 1_000
    assert block[4] == 70_000 & 0xFFFF
    assert block[10:14] == [5000, SENSOR_FAULT, 1050, 2950]


# ---- machine physics ---------------------------------------------------------------------

def run_machine(spec, seconds, effects=None, dt=0.1):
    model = MachineModel(spec, random.Random(1))
    out = []
    for i in range(int(seconds / dt)):
        out.append(model.step(i * dt, dt, effects or PhysicsEffects()))
    return out


@pytest.mark.parametrize("spec", DEFAULT_MACHINES, ids=lambda s: s.name)
def test_healthy_signals_are_plausible(spec):
    samples = run_machine(spec, 300)
    temps = [s["temperature_c"] for s in samples]
    vib = [s["vibration_mm_s"] for s in samples]
    rpm = [s["speed_rpm"] for s in samples]
    cur = [s["current_a"] for s in samples]
    assert 25 < min(temps) and max(temps) < 90
    assert 0.5 < statistics.mean(vib) < 4.5        # ISO 10816 zone A/B for these classes
    assert spec.rated_rpm * 0.95 < statistics.mean(rpm) < spec.rated_rpm
    assert spec.current_no_load_a <= statistics.mean(cur) <= spec.current_full_load_a * 1.05


def test_overheat_raises_temperature_through_thermal_lag():
    spec = DEFAULT_MACHINES[0]
    healthy = run_machine(spec, 600)
    hot = run_machine(spec, 600, PhysicsEffects(extra_heat_c=35.0))
    # After ~3 time constants most of the 35 C offset has appeared, but not instantly.
    assert hot[-1]["temperature_c"] - healthy[-1]["temperature_c"] > 25
    assert hot[10]["temperature_c"] - healthy[10]["temperature_c"] < 2


# ---- fault injector ----------------------------------------------------------------------

def make_injector(mean=None, seed=0):
    buf = io.StringIO()
    inj = FaultInjector(MACHINES, GroundTruthLog(buf), random.Random(seed), mean)
    return inj, buf


def read_events(buf):
    return [json.loads(line) for line in buf.getvalue().splitlines()]


def test_manual_fault_writes_start_and_end_ground_truth():
    inj, buf = make_injector()
    fault = inj.inject("pump-01", "overheat", 10, now_ms=1_000)
    assert fault.signal == "temperature_c"
    inj.expire(5_000)
    assert len(inj.active()) == 1
    inj.expire(11_000)
    assert inj.active() == []
    events = read_events(buf)
    assert [e["event"] for e in events] == ["start", "end"]
    assert events[0]["start_ts_ms"] == 1_000 and events[0]["end_ts_ms"] == 11_000
    assert events[0]["machine"] == "pump-01" and events[0]["type"] == "overheat"


def test_one_fault_per_machine_and_input_validation():
    inj, _ = make_injector()
    inj.inject("pump-01", "bearing_wear", 60, now_ms=0)
    with pytest.raises(ValueError):
        inj.inject("pump-01", "overheat", 60, now_ms=0)
    with pytest.raises(ValueError):
        inj.inject("nope", "overheat", 60, now_ms=0)
    with pytest.raises(ValueError):
        inj.inject("motor-01", "melting", 60, now_ms=0)
    with pytest.raises(ValueError):
        inj.inject("motor-01", "sensor_dropout", 60, now_ms=0, signal="pressure")


def test_bearing_wear_grows_monotonically_to_max():
    inj, _ = make_injector()
    inj.inject("motor-01", "bearing_wear", 100, now_ms=0)
    mults = [inj.physics_effects("motor-01", t * 1000).vibration_multiplier for t in range(0, 101, 10)]
    assert mults[0] == pytest.approx(1.0)
    assert mults[-1] == pytest.approx(4.0)
    assert all(b >= a for a, b in zip(mults, mults[1:]))
    assert inj.physics_effects("pump-01", 50_000).vibration_multiplier == 1.0  # other machines untouched


def test_sensor_dropout_and_stuck_value():
    inj, _ = make_injector()
    inj.inject("pump-01", "sensor_dropout", 60, now_ms=0, signal="current_a")
    inj.inject("motor-01", "stuck_value", 60, now_ms=0, signal="temperature_c")
    true_values = {"temperature_c": 50.0, "vibration_mm_s": 1.0, "current_a": 9.0, "speed_rpm": 2950.0}

    assert inj.apply_sensor_faults("pump-01", true_values)["current_a"] is None
    first = inj.apply_sensor_faults("motor-01", true_values)
    later = inj.apply_sensor_faults("motor-01", {**true_values, "temperature_c": 70.0})
    assert first["temperature_c"] == later["temperature_c"] == 50.0
    assert later["current_a"] == 9.0  # only the faulted signal is affected


def test_random_faults_are_reproducible_with_a_seed():
    def run(seed):
        inj, buf = make_injector(mean=60, seed=seed)
        for i in range(3000):  # 300 s at 10 Hz
            now = i * 100
            inj.expire(now)
            inj.maybe_start_random(now, 0.1)
        return [(e["machine"], e["type"], e["start_ts_ms"]) for e in read_events(buf) if e["event"] == "start"]

    a, b = run(7), run(7)
    assert a == b and len(a) >= 3


def test_percentile_nearest_rank():
    xs = list(range(1, 101))
    assert percentile(xs, 50) == 50
    assert percentile(xs, 99) == 99
    assert percentile([5], 99) == 5


# ---- offline dataset generator (M4) ------------------------------------------------------

def test_offline_generator_is_deterministic_and_samples_at_the_poll_rate():
    from plantsim.offline import generate

    a = generate(0.25, seed=5, mean_fault_interval_s=120)
    b = generate(0.25, seed=5, mean_fault_interval_s=120)
    assert a.samples == b.samples and a.ground_truth == b.ground_truth
    pump = [ts for ts, m, _ in a.samples if m == "pump-01"]
    assert len(pump) == 0.25 * 3600 * 2  # 2 Hz
    assert {b2 - b1 for b1, b2 in zip(pump, pump[1:])} == {500}


def test_offline_values_carry_register_quantisation_and_null_for_dropout():
    from plantsim.offline import generate

    ds = generate(0.5, seed=7, mean_fault_interval_s=60)
    for _, _, v in ds.samples[:2000]:
        if v["speed_rpm"] is not None:
            assert v["speed_rpm"] == int(v["speed_rpm"])
        if v["temperature_c"] is not None:
            assert round(v["temperature_c"] * 100) == pytest.approx(v["temperature_c"] * 100)
    drops = [f for f in ds.faults() if f["type"] == "sensor_dropout"]
    assert drops, "seed 7 should produce a dropout in 30 min at a 60 s mean interval"
    f = drops[0]
    inside = [v[f["signal"]] for ts, m, v in ds.samples
              if m == f["machine"] and f["start_ts_ms"] < ts < f["end_ts_ms"]]
    assert inside and all(x is None for x in inside)


def test_random_faults_can_be_switched_on_and_off_at_runtime():
    inj = FaultInjector(MACHINES, GroundTruthLog(io.StringIO()), random.Random(1), None)
    for t in range(1000):
        inj.maybe_start_random(t * 100, 0.1)
    assert inj.active() == []                     # off by default here
    inj.set_mean_interval(1.0)                    # very frequent
    for t in range(1000, 1100):
        inj.maybe_start_random(t * 100, 0.1)
    assert len(inj.active()) == len(MACHINES)
    inj.set_mean_interval(0)                      # 0 switches them off again
    inj.expire(10**12)
    for t in range(2000, 3000):
        inj.maybe_start_random(t * 100, 0.1)
    assert inj.active() == []


def test_offline_generator_injects_scheduled_faults():
    from plantsim.offline import ScheduledFault, generate

    ds = generate(0.1, seed=3, mean_fault_interval_s=None,
                  inject=(ScheduledFault(120.0, "motor-01", "stuck_value", 30.0, "current_a"),))
    (f,) = ds.faults()
    assert (f["machine"], f["type"], f["signal"], f["source"]) == \
        ("motor-01", "stuck_value", "current_a", "manual")
    assert f["start_ts_ms"] - ds.samples[0][0] == 120_000
    inside = {v["current_a"] for ts, m, v in ds.samples
              if m == "motor-01" and f["start_ts_ms"] < ts < f["end_ts_ms"]}
    assert len(inside) == 1  # frozen at one value
