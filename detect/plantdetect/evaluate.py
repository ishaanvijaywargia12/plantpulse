"""Offline evaluation: train on healthy data, tune on validation, report once on test.

    train       24 h, no faults, seed 11   -> flatline lengths, Isolation Forest models
    validation  72 h, faults, seed 22      -> choose EWMA (half-life, z) and IF factor
    test        168 h, faults, seed 55     -> the reported numbers; never used for choices
    slow wear   bearing faults of 0.5-24 h -> is gradual wear seen, and how late?

(Seeds 33 and 44 were earlier test splits. The detectors were changed after each was scored, so
neither is unseen data any more; see results/m4/dev-seed33/ and dev-seed44/.)

Random faults arrive per machine as a Poisson process (mean 30 min between faults on an
idle machine), with type and duration drawn as in the live simulator. Thresholds are chosen
by event-level F1 on validation, where recall counts the physical faults (bearing wear,
overheat), the faults these detectors exist for. Sensor faults belong to the rules.

    python -m plantdetect.evaluate --out results/m4 --config config/detectors.json
"""

from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path

import numpy as np

from plantsim import faults as simfaults
from plantsim.machines import DEFAULT_MACHINES
from plantsim.offline import ScheduledFault, generate

from .events import Alarm, run_offline
from .ewma import Ewma
from .iforest import IForestDetector
from .limits import VIBRATION, VibrationLimit
from .rules import Rules
from .scoring import Fault, score
from .series import Decisions, Series
from .train import Models, by_machine, generate_training_data, train

VAL = dict(hours=72, seed=22, mean_fault_interval_s=1800)
TEST = dict(hours=168, seed=55, mean_fault_interval_s=1800)
HISTORY_S = 600                      # the live service replays this much at start
K, CLEAR_S = 3, 30.0                 # debounce and hold (events.py)
PHYSICAL = ("bearing_wear", "overheat")
SLOW_WEAR_HOURS = (0.5, 1, 3, 6, 24)
SLOW_WEAR_SEEDS = (201, 202, 203)
EWMA_GRID = [(hl, z) for hl in (300.0, 1800.0) for z in (3.0, 4.0, 5.0, 6.0, 8.0, 10.0)]
IF_GRID = (0.9, 0.95, 1.0, 1.05, 1.1, 1.2, 1.3, 1.5)


def after_effect_s() -> dict[tuple[str, str], float]:
    """Effect window tails: 3 thermal time constants for physical faults (temperature is
    then within 5% of where it is going), 10 s for sensor faults."""
    out = {}
    for spec in DEFAULT_MACHINES:
        for t in simfaults.FAULT_TYPES:
            out[(spec.name, t)] = 3 * spec.thermal_tau_s if t in PHYSICAL else 10.0
    return out


class Split:
    def __init__(self, hours: float, seed: int, mean_fault_interval_s: float) -> None:
        ds = generate(hours, seed, mean_fault_interval_s)
        self.series = by_machine(ds.samples)
        self.faults = [Fault(f["machine"], f["type"], f["signal"], f["start_ts_ms"],
                             f["end_ts_ms"]) for f in ds.faults()]
        self.spans = {m: (int(s.ts_ms[0]), int(s.ts_ms[-1])) for m, s in self.series.items()}
        self.scored_from = {m: t0 for m, (t0, _) in self.spans.items()}

    def score(self, alarms: list[Alarm]) -> dict:
        return score(alarms, self.faults, self.spans, self.scored_from, after_effect_s())


def alarms_for(detector: str, decisions: dict[str, Decisions], split: Split) -> list[Alarm]:
    out: list[Alarm] = []
    for m, d in decisions.items():
        out += run_offline(m, detector, split.series[m], d, K, CLEAR_S)
    return out


def combined(*alarm_lists: list[Alarm]) -> list[Alarm]:
    """Detectors are combined as a plain union. Each detector's alarms are distinct alarm
    types ("current: bad sensor" vs "current: high"), as on a real alarm list, so they are not
    merged: merging folded a new bad-sensor alarm into an open value alarm and lost it."""
    return sorted((a for lst in alarm_lists for a in lst), key=lambda a: a.raise_ts)


def run_rules(models: Models, split: Split) -> list[Alarm]:
    return alarms_for("rules", {m: Rules(models.flatline_len[m]).update(s)
                                for m, s in split.series.items()}, split)


def run_ewma(models: Models, hl: float, z: float, split: Split) -> list[Alarm]:
    return alarms_for("ewma", {m: Ewma(hl, z, baseline=models.baseline[m]).update(s)
                               for m, s in split.series.items()}, split)


def run_limit(models: Models, split: Split) -> list[Alarm]:
    return alarms_for("limit", {m: VibrationLimit(models.baseline[m][0][VIBRATION]).update(s)
                                for m, s in split.series.items()}, split)


def slow_wear(models: Models, hl: float, z: float) -> list[dict]:
    """One bearing fault per machine and seed, growing to 4x vibration over `hours`. Records the
    vibration multiplier at which each detector first alarmed, None if it never did."""
    rows = []
    for hours in SLOW_WEAR_HOURS:
        for seed in SLOW_WEAR_SEEDS:
            ds = generate(hours + 0.5, seed, None, inject=tuple(
                ScheduledFault(600, spec.name, "bearing_wear", hours * 3600)
                for spec in DEFAULT_MACHINES))
            for m, s in by_machine(ds.samples).items():
                start = int(s.ts_ms[0]) + 600_000
                end = start + int(hours * 3_600_000)
                row = {"hours": hours, "seed": seed, "machine": m}
                for name, det in (("ewma", Ewma(hl, z, baseline=models.baseline[m])),
                                  ("limit", VibrationLimit(models.baseline[m][0][VIBRATION]))):
                    raised = [a.raise_ts for a in run_offline(m, name, s, det.update(s), K, CLEAR_S)
                              if start <= a.raise_ts <= end]
                    row[name] = (bearing_multiplier((raised[0] - start) / (end - start))
                                 if raised else None)
                rows.append(row)
    return rows


def if_scores(models: Models, split: Split) -> dict[str, Decisions]:
    """Score once with factor 1; thresholds for other factors are applied to the scores."""
    return {m: IForestDetector(models.iforest[m], 1.0).update(s) for m, s in split.series.items()}


def run_iforest(models: Models, cached: dict[str, Decisions], factor: float,
                split: Split) -> list[Alarm]:
    dec = {}
    for m, d in cached.items():
        thr = factor * models.iforest[m].train_score_max
        hit = np.where(d.hit < 0, -1, (d.score > thr).astype(np.int8)).astype(np.int8)
        dec[m] = Decisions(hit, d.signal, d.score)
    return alarms_for("iforest", dec, split)


def tune_key(r: dict) -> float:
    """Event F1 with recall over physical faults only."""
    p = r["precision"]
    rec = sum(r["by_type"].get(t, {}).get("detected", 0) for t in PHYSICAL) / max(
        1, sum(r["by_type"].get(t, {}).get("faults", 0) for t in PHYSICAL))
    return 2 * p * rec / (p + rec) if p + rec else 0.0


def bearing_multiplier(progress: float) -> float:
    """Vibration multiplier the simulator applies at a given fault progress (its formula)."""
    g = simfaults.BEARING_GROWTH
    growth = (math.exp(g * progress) - 1) / (math.exp(g) - 1)
    return 1 + (simfaults.BEARING_MAX_MULTIPLIER - 1) * growth


def summarise(name: str, r: dict) -> dict:
    keep = {k: r[k] for k in ("alarms", "false_alarms", "precision", "recall", "f1",
                              "false_alarms_per_machine_day", "chatter")}
    keep["by_type"] = r["by_type"]
    bw = r["by_type"].get("bearing_wear", {})
    if bw.get("progress_median") is not None:
        keep["bearing_vibration_multiplier_at_median_detection"] = bearing_multiplier(
            bw["progress_median"])
    return {"detector": name, **keep}


def markdown(results: list[dict], chosen: dict, counts: dict) -> str:
    def pct(x):
        return "–" if x is None else f"{100 * x:.1f}%"

    def sec(x):
        return "–" if x is None else f"{x:.1f}"

    types = ["bearing_wear", "overheat", "sensor_dropout", "stuck_value"]
    lines = [
        f"Test set: {counts['hours']} h × 3 machines, {counts['faults']} faults "
        f"({', '.join(f'{t} {counts[t]}' for t in types)}). Chosen on validation: "
        f"EWMA half-life {chosen['ewma_half_life_s']:.0f} s, z > {chosen['ewma_z']}; "
        f"Isolation Forest factor {chosen['iforest_factor']}.",
        "",
        "| Detector | Precision | Recall (all) | False alarms / machine-day | Chatter | "
        + " | ".join(f"{t} recall · TTD p50 / p90 s" for t in types) + " |",
        "|" + "---|" * (5 + len(types)),
    ]
    for r in results:
        cells = []
        for t in types:
            b = r["by_type"].get(t, {})
            cells.append(f"{pct(b.get('recall'))} · {sec(b.get('ttd_median_s'))} / "
                         f"{sec(b.get('ttd_p90_s'))}")
        fa = r["false_alarms_per_machine_day"]
        lines.append(f"| {r['detector']} | {pct(r['precision'])} | {pct(r['recall'])} | "
                     f"{'–' if fa is None else f'{fa:.2f}'} | "
                     f"{'–' if r['chatter'] is None else f'{r['chatter']:.2f}'} | "
                     + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def slow_wear_markdown(rows: list[dict]) -> str:
    def cell(found: list[float | None]) -> str:
        seen = [x for x in found if x is not None]
        return f"{len(seen)}/{len(found)}" + (
            f" · {min(seen):.1f}-{max(seen):.1f}x" if seen else "")

    lines = ["Bearing wear by how long it takes to reach 4x vibration: faults detected before that "
             "point, and the vibration (times healthy) when the alarm was raised.", "",
             "| Wear spread over | EWMA alone | Limit alone | Either (deployed) |",
             "|---|---|---|---|"]
    for hours in SLOW_WEAR_HOURS:
        sel = [r for r in rows if r["hours"] == hours]
        either = [min((x for x in (r["ewma"], r["limit"]) if x is not None), default=None)
                  for r in sel]
        lines.append(f"| {hours:g} h | {cell([r['ewma'] for r in sel])} | "
                     f"{cell([r['limit'] for r in sel])} | {cell(either)} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description="offline detector evaluation")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--config", type=Path, required=True, help="where to write chosen params")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    t_start = time.time()

    models = train(generate_training_data())
    print("trained; flatline lengths:", models.flatline_len, flush=True)

    val = Split(**VAL)
    tuning = {"ewma": [], "iforest": []}
    for hl, z in EWMA_GRID:
        r = val.score(run_ewma(models, hl, z, val))
        tuning["ewma"].append({"half_life_s": hl, "z": z, "key": tune_key(r),
                               "precision": r["precision"], "physical_recall":
                               sum(r["by_type"].get(t, {}).get("detected", 0) for t in PHYSICAL)})
        print("val ewma", hl, z, round(tune_key(r), 4), flush=True)
    cached = if_scores(models, val)
    for f in IF_GRID:
        r = val.score(run_iforest(models, cached, f, val))
        tuning["iforest"].append({"factor": f, "key": tune_key(r), "precision": r["precision"]})
        print("val iforest", f, round(tune_key(r), 4), flush=True)
    best_e = max(tuning["ewma"], key=lambda x: x["key"])
    best_i = max(tuning["iforest"], key=lambda x: x["key"])
    chosen = {"ewma_half_life_s": best_e["half_life_s"], "ewma_z": best_e["z"],
              "iforest_factor": best_i["factor"], "debounce_k": K, "clear_s": CLEAR_S,
              "warmup_s": HISTORY_S}

    test = Split(**TEST)
    rules = run_rules(models, test)
    ewma = run_ewma(models, chosen["ewma_half_life_s"], chosen["ewma_z"], test)
    limit = run_limit(models, test)
    iforest = run_iforest(models, if_scores(models, test), chosen["iforest_factor"], test)
    results = [summarise(n, test.score(al)) for n, al in [
        ("rules", rules), ("ewma", ewma), ("limit", limit), ("iforest", iforest),
        ("rules+ewma+limit", combined(rules, ewma, limit)),
        ("rules+iforest", combined(rules, iforest)),
    ]]
    scored = [f for f in test.faults if f.start_ts >= test.scored_from[f.machine]]
    counts = {"hours": TEST["hours"], "faults": len(scored),
              **{t: sum(f.type == t for f in scored) for t in simfaults.FAULT_TYPES}}

    wear = slow_wear(models, chosen["ewma_half_life_s"], chosen["ewma_z"])
    report = {"splits": {"val": VAL, "test": TEST}, "chosen": chosen, "tuning": tuning,
              "flatline_len": models.flatline_len, "test_counts": counts, "test": results, "slow_wear": wear,
              "runtime_s": round(time.time() - t_start, 1)}
    (a.out / "report.json").write_text(json.dumps(report, indent=2))
    text = markdown(results, chosen, counts) + "\n" + slow_wear_markdown(wear)
    (a.out / "report.md").write_text(text)
    a.config.parent.mkdir(parents=True, exist_ok=True)
    a.config.write_text(json.dumps(chosen, indent=2) + "\n")
    print(text)
    print(f"done in {report['runtime_s']} s")


if __name__ == "__main__":
    main()
