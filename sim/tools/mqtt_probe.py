"""MQTT probe: subscribe to collector telemetry, validate it, and report measured numbers.

Used as the M1 end-to-end smoke test and as the first latency/throughput measurement.

    python -m tools.mqtt_probe --host mosquitto --seconds 30 --expect pump-01,motor-01,conveyor-01

Latency here is "PLC sample time (from registers) -> probe receive time". It includes up to
one simulator tick and one poll interval of waiting by design: that is the real data age a
consumer sees. The collector's own share (collected_ts_ms - sample_ts_ms) is reported too.
All clocks are the same host clock (containers share the Docker VM's clock).
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
from collections import defaultdict

import paho.mqtt.client as mqtt

REQUIRED_KEYS = {"schema", "site", "machine", "boot_id", "seq", "sample_ts_ms",
                 "sample_counter", "collected_ts_ms", "signals"}
SIGNALS = {"temperature_c", "vibration_mm_s", "current_a", "speed_rpm"}


def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile; fine for the sample sizes here."""
    if not values:
        return float("nan")
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, math.ceil(p / 100 * len(ordered)) - 1))
    return ordered[k]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--topic", default="plantpulse/+/+/telemetry")
    ap.add_argument("--seconds", type=float, default=20)
    ap.add_argument("--expect", default="", help="comma-separated machines that must appear")
    ap.add_argument("--client-id", default="plantpulse-probe")
    ap.add_argument("--persistent", action="store_true",
                    help="clean_session=false: the broker keeps our subscription and queues "
                         "messages for us while we are disconnected (outage test)")
    ap.add_argument("--max-gaps", type=int, default=0, help="fail if more seq gaps than this")
    args = ap.parse_args()

    received: list[tuple[int, dict]] = []
    errors: list[str] = []

    def on_message(_c, _u, msg):
        recv_ms = time.time_ns() // 1_000_000
        try:
            payload = json.loads(msg.payload)
        except json.JSONDecodeError as exc:
            errors.append(f"bad json on {msg.topic}: {exc}")
            return
        missing = REQUIRED_KEYS - payload.keys()
        if missing:
            errors.append(f"{msg.topic}: missing keys {sorted(missing)}")
            return
        if set(payload["signals"]) != SIGNALS:
            errors.append(f"{msg.topic}: unexpected signals {sorted(payload['signals'])}")
            return
        if not msg.topic.endswith(f"/{payload['machine']}/telemetry"):
            errors.append(f"{msg.topic}: topic does not match machine {payload['machine']}")
            return
        received.append((recv_ms, payload))

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=args.client_id,
                         clean_session=not args.persistent)
    client.reconnect_delay_set(min_delay=1, max_delay=2)  # come back quickly after an outage
    client.on_message = on_message
    client.on_connect = lambda c, *_: c.subscribe(args.topic, qos=1)
    client.connect(args.host, args.port)
    client.loop_start()
    time.sleep(args.seconds)
    client.loop_stop()
    client.disconnect()

    by_machine: dict[str, list[dict]] = defaultdict(list)
    for _, p in received:
        by_machine[p["machine"]].append(p)

    machines = {}
    total_gaps = 0
    for name, msgs in sorted(by_machine.items()):
        # seq restarts on every collector run, so continuity is checked per (machine, boot_id).
        runs: dict[int, list[int]] = defaultdict(list)
        for m in msgs:
            runs[m["boot_id"]].append(m["seq"])
        gaps = duplicates = 0
        run_ranges = {str(boot): {"min_seq": min(seqs), "max_seq": max(seqs), "count": len(seqs)}
                      for boot, seqs in sorted(runs.items())}
        for seqs in runs.values():
            unique = set(seqs)
            gaps += (max(unique) - min(unique) + 1) - len(unique)
            duplicates += len(seqs) - len(unique)
        total_gaps += gaps
        nulls = sum(v is None for m in msgs for v in m["signals"].values())
        machines[name] = {"messages": len(msgs), "seq_gaps": gaps, "duplicates": duplicates,
                          "collector_runs": len(runs), "runs": run_ranges,
                          "null_signal_values": nulls}

    age = [recv - p["sample_ts_ms"] for recv, p in received]
    collector_share = [p["collected_ts_ms"] - p["sample_ts_ms"] for _, p in received]
    transport = [recv - p["collected_ts_ms"] for recv, p in received]

    def summary(xs: list[float]) -> dict:
        return {"p50_ms": percentile(xs, 50), "p99_ms": percentile(xs, 99),
                "max_ms": max(xs) if xs else None,
                "mean_ms": round(statistics.fmean(xs), 2) if xs else None}

    report = {
        "seconds": args.seconds,
        "messages": len(received),
        "msgs_per_s": round(len(received) / args.seconds, 2),
        "machines": machines,
        "latency_sample_to_receive": summary(age),
        "latency_sample_to_collected": summary(collector_share),
        "latency_collected_to_receive": summary(transport),
        "errors": errors[:10],
        "error_count": len(errors),
    }
    print(json.dumps(report, indent=2))

    expected = {m for m in args.expect.split(",") if m}
    ok = bool(received) and not errors and expected <= machines.keys() and total_gaps <= args.max_gaps
    if not ok:
        print(f"PROBE FAILED: expected {sorted(expected)}, got {sorted(machines)}, "
              f"{len(errors)} errors, {total_gaps} seq gaps", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
