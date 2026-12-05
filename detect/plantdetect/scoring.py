"""Score alarm events against fault ground truth. Event-based, per fault type.

Definitions (these decide every number in RESULTS.md):

* Effect window of a fault: [start, end + after_s]. After a physical fault ends, the machine
  takes a while to recover (temperature relaxes over about 3 thermal time constants), so an
  alarm in that tail is explained by the fault, not false. Sensor faults end instantly, so
  they get only a short allowance.
* A fault is detected if an alarm on its machine is raised during [start, end]. Raised, not
  merely still open: an alarm left over from earlier does not count as noticing this fault.
* Time to detect (TTD) = raise_ts - start of the first such alarm.
* An alarm is a true positive if it was raised inside some fault's effect window on the same
  machine, and a false alarm otherwise.
* Precision = true-positive alarms / all alarms. Recall = detected faults / faults.
* False alarms per machine-day = false alarms / healthy machine-days, where healthy time is
  the scored span minus the union of effect windows.
* Chatter = true-positive alarms per detected fault (1.0 is ideal).

Faults that start before `scored_from_ms` (the detectors' warm-up) are excluded, and so are
alarms raised before it.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from .events import Alarm


@dataclass
class Fault:
    machine: str
    type: str
    signal: str
    start_ts: int
    end_ts: int


def _effect_end(f: Fault, after_s: dict[tuple[str, str], float]) -> int:
    return f.end_ts + int(after_s.get((f.machine, f.type), 0.0) * 1000)


def score(
    alarms: list[Alarm],
    faults: list[Fault],
    spans: dict[str, tuple[int, int]],
    scored_from_ms: dict[str, int],
    after_s: dict[tuple[str, str], float],
) -> dict:
    """spans: per machine (first, last) sample time; scored_from_ms: per machine start."""
    faults = [f for f in faults if f.machine in spans
              and f.start_ts >= scored_from_ms[f.machine] and f.start_ts <= spans[f.machine][1]]
    alarms = [a for a in alarms if a.raise_ts >= scored_from_ms.get(a.machine, 0)]

    by_machine: dict[str, list[Alarm]] = defaultdict(list)
    for a in alarms:
        by_machine[a.machine].append(a)
    for lst in by_machine.values():
        lst.sort(key=lambda a: a.raise_ts)

    # Fault side: detected? how fast? which signal was blamed?
    per_type: dict[str, dict] = defaultdict(lambda: {"faults": 0, "detected": 0, "ttd_s": [],
                                                     "signal_correct": 0, "progress": []})
    for f in faults:
        t = per_type[f.type]
        t["faults"] += 1
        end = min(f.end_ts, spans[f.machine][1])
        hit = next((a for a in by_machine[f.machine] if f.start_ts <= a.raise_ts <= end), None)
        if hit is None:
            continue
        t["detected"] += 1
        t["ttd_s"].append((hit.raise_ts - f.start_ts) / 1000)
        t["progress"].append((hit.raise_ts - f.start_ts) / max(1, f.end_ts - f.start_ts))
        t["signal_correct"] += int(hit.signal == f.signal)

    # Alarm side: explained by a fault (true positive) or not.
    windows: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for f in faults:
        windows[f.machine].append((f.start_ts, _effect_end(f, after_s)))
    tp = fp = 0
    for a in alarms:
        if any(s <= a.raise_ts <= e for s, e in windows[a.machine]):
            tp += 1
        else:
            fp += 1

    healthy_ms = 0
    for m, (t0, t1) in spans.items():
        t0 = max(t0, scored_from_ms[m])
        covered = 0
        cur_s = cur_e = None
        for s, e in sorted((max(s, t0), min(e, t1)) for s, e in windows[m]):
            if s >= e:
                continue
            if cur_e is None or s > cur_e:
                if cur_e is not None:
                    covered += cur_e - cur_s
                cur_s, cur_e = s, e
            else:
                cur_e = max(cur_e, e)
        if cur_e is not None:
            covered += cur_e - cur_s
        healthy_ms += max(0, (t1 - t0) - covered)

    n_faults = sum(t["faults"] for t in per_type.values())
    n_detected = sum(t["detected"] for t in per_type.values())
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = n_detected / n_faults if n_faults else 0.0
    out = {
        "alarms": tp + fp, "true_alarms": tp, "false_alarms": fp,
        "precision": precision, "recall": recall,
        "f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0,
        "false_alarms_per_machine_day": fp / (healthy_ms / 86_400_000) if healthy_ms else None,
        "chatter": tp / n_detected if n_detected else None,
        "by_type": {},
    }
    for name, t in sorted(per_type.items()):
        ttd = np.array(t["ttd_s"])
        out["by_type"][name] = {
            "faults": t["faults"], "detected": t["detected"],
            "recall": t["detected"] / t["faults"] if t["faults"] else 0.0,
            "ttd_median_s": float(np.median(ttd)) if len(ttd) else None,
            "ttd_p90_s": float(np.percentile(ttd, 90)) if len(ttd) else None,
            "progress_median": float(np.median(t["progress"])) if t["progress"] else None,
            "signal_correct": t["signal_correct"] / t["detected"] if t["detected"] else None,
        }
    return out


def recall_of(result: dict, types: tuple[str, ...]) -> float:
    f = sum(result["by_type"].get(t, {}).get("faults", 0) for t in types)
    d = sum(result["by_type"].get(t, {}).get("detected", 0) for t in types)
    return d / f if f else 0.0
