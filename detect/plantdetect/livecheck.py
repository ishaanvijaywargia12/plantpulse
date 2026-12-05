"""Score the live service's alarms (the `anomalies` table) against the simulator's ground
truth, with exactly the scoring code used offline. Run by scripts/live_detect_check.sh.

    python -m plantdetect.livecheck --ground-truth gt.jsonl --from-ms ... --to-ms ... --out dir
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import psycopg

from .evaluate import after_effect_s, combined, summarise
from .events import Alarm
from .scoring import Fault, score

QUERY = """
SELECT machine, detector, signal, (extract(epoch FROM started_at) * 1000)::bigint,
       (extract(epoch FROM raised_at) * 1000)::bigint,
       (extract(epoch FROM coalesce(ended_at, updated_at)) * 1000)::bigint, peak_score
FROM anomalies
WHERE raised_at >= to_timestamp(%s / 1000.0) AND raised_at <= to_timestamp(%s / 1000.0)
"""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ground-truth", type=Path, required=True)
    ap.add_argument("--from-ms", type=int, required=True)
    ap.add_argument("--to-ms", type=int, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()

    e = os.environ.get
    dsn = (f"host={e('DB_HOST', 'timescaledb')} dbname={e('DB_NAME', 'plantpulse')} "
           f"user={e('DB_USER', 'detect')} password={e('DB_PASSWORD', '')}")
    with psycopg.connect(dsn) as conn:
        rows = conn.execute(QUERY, (a.from_ms, a.to_ms)).fetchall()
    alarms = {"rules": [], "ewma": []}
    for m, det, sig, start, raised, end, peak in rows:
        alarms.setdefault(det, []).append(Alarm(m, det, sig, start, raised, end,
                                                peak if peak is not None else 0.0, True))

    faults = []
    for line in a.ground_truth.read_text().splitlines():
        r = json.loads(line)
        if r["event"] == "start" and a.from_ms <= r["start_ts_ms"] <= a.to_ms:
            faults.append(Fault(r["machine"], r["type"], r["signal"], r["start_ts_ms"],
                                r["end_ts_ms"]))
    machines = ("pump-01", "motor-01", "conveyor-01")
    spans = {m: (a.from_ms, a.to_ms) for m in machines}
    start = {m: a.from_ms for m in machines}

    def sc(al):
        return score(al, faults, spans, start, after_effect_s())

    results = [summarise("rules", sc(alarms["rules"])), summarise("ewma", sc(alarms["ewma"])),
               summarise("rules+ewma", sc(combined(alarms["rules"], alarms["ewma"])))]
    counts = {t: sum(f.type == t for f in faults)
              for t in ("bearing_wear", "overheat", "sensor_dropout", "stuck_value")}
    out = {"window_ms": [a.from_ms, a.to_ms], "minutes": round((a.to_ms - a.from_ms) / 60000, 1),
           "faults": len(faults), "fault_counts": counts, "results": results,
           "alarms": [vars(x) for lst in alarms.values() for x in lst],
           "fault_list": [vars(f) for f in faults]}
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "summary.json").write_text(json.dumps(out, indent=2))
    for r in results:
        print(f"{r['detector']:<11} precision {r['precision']:.3f} recall {r['recall']:.3f} "
              f"false alarms {r['false_alarms']} " + " ".join(
                  f"{t}={v['detected']}/{v['faults']}(ttd {v['ttd_median_s']})"
                  for t, v in r["by_type"].items()))
    print(json.dumps({"faults": len(faults), **counts}))


if __name__ == "__main__":
    main()
