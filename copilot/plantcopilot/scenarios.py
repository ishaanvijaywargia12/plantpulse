"""Labelled scenarios for the copilot eval, generated from the simulator.

Each scenario is 50 simulated minutes of the whole plant (all three machines, so the model
can look at the wrong one): 40 healthy minutes, then one injected fault on one machine, or
no fault at all. The deployed detectors (rules + EWMA, detect/config/detectors.json) run on
it offline, exactly as in the M4 evaluation, to produce the alarm list. The question is asked
60 s after the first alarm on the faulty machine, as if an engineer clicked it; the fixture
hides everything after that moment.

Labels come from the injection, never from a model: the root cause is the injected fault
type (or no_fault), the affected signal is the one the fault acts on.

Four styles of scenario:
* "alarm" (first seed of a split): the question names machine, detector, signal and time, like an
  alarm-list entry, asked 60 s after the alarm.
* "vague" (second seed): the question names only the machine; the model must find the alarm.
* "early": a physical fault has started but no detector has alarmed yet (asked halfway
  between fault start and the first alarm), and an operator asks a neutral question.
* "healthy": the same neutral question about a machine with no fault.
Why "early" exists: on alarm and vague scenarios a lookup table from alarm to cause
(baseline.py) scores 100%, because the alarm already says what is wrong. The early
scenarios are where reading the telemetry could beat the table; the healthy controls,
asked in the same words, catch a copilot that "finds" faults everywhere.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from plantdetect.events import Alarm, run_offline
from plantdetect.ewma import Ewma
from plantdetect.rules import Rules
from plantdetect.train import Models, by_machine, generate_training_data, train
from plantsim.offline import ScheduledFault, generate

from .backend import MACHINES, SIGNALS, AlarmRow, FixtureBackend

DETECT_CONFIG = Path(os.environ.get(
    "DETECT_CONFIG", Path(__file__).resolve().parents[2] / "detect/config/detectors.json"))
FAULT_TYPES = ("bearing_wear", "overheat", "sensor_dropout", "stuck_value")
DURATION_S = {"bearing_wear": 360.0, "overheat": 240.0, "sensor_dropout": 45.0,
              "stuck_value": 90.0}
HOURS = 50 / 60
FAULT_AT_S = 40 * 60
ASK_AFTER_ALARM_S = 60
# Two splits of the same design. "dev" scenarios were used to look at failures and change the
# tools; "test" scenarios were generated afterwards and scored once (as in M4).
SPLITS = {"dev": {101: "alarm", 102: "vague"}, "test": {201: "alarm", 202: "vague"}}
# Neutral on purpose: the same words are asked when a fault is starting ("early") and when
# the machine is healthy, so the question cannot give the answer away.
HUNCH_QUESTIONS = (
    "The operator on {m} thinks something is off with it. Is anything wrong?",
    "Is {m} running normally right now?",
)


def expected_citations(machine: str, root_cause: str) -> list[str]:
    """Sections that support each diagnosis; citing any one of them counts as relevant."""
    return {
        "bearing_wear": [f"manual-{machine}#high-vibration-and-bearing-wear",
                         "guide-vibration#how-bearing-wear-develops",
                         "guide-vibration#response-to-rising-vibration",
                         "guide-vibration#severity-zones"],
        "overheat": [f"manual-{machine}#overheating"],
        "sensor_dropout": ["guide-instrumentation#sensor-dropout-bad-quality-readings",
                           f"manual-{machine}#instrument-faults"],
        "stuck_value": ["guide-instrumentation#stuck-or-frozen-readings",
                        f"manual-{machine}#instrument-faults"],
        "no_fault": ["procedure-alarm-response#when-no-fault-is-found",
                     f"manual-{machine}#normal-operating-ranges"],
    }[root_cause]


@dataclass
class Scenario:
    id: str
    seed: int
    style: str                       # alarm | vague | early | healthy
    machine: str
    fault_type: str | None
    fault_signal: str | None
    question: str
    now_ms: int
    alarm_raised: bool               # did the detectors alarm on this machine before "now"?
    fault_age_s: float | None        # seconds from fault start to "now" (None if healthy)
    expected_root_cause: str
    expected_signal: str
    expected_citations: list[str]


def _hms(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%H:%M:%S")


def detector_models() -> Models:
    """The detect image's trained models if present (built into the image), else train."""
    path = os.environ.get("DETECT_MODELS")
    if path and Path(path).exists():
        import joblib

        return joblib.load(path)
    return train(generate_training_data())


def run_detectors(series: dict, models: Models, cfg: dict) -> list[AlarmRow]:
    alarms: list[Alarm] = []
    for m, s in series.items():
        rules = Rules(models.flatline_len[m]).update(s)
        ewma = Ewma(cfg["ewma_half_life_s"], cfg["ewma_z"],
                    warmup=int(cfg["warmup_s"] * 2)).update(s)
        alarms += run_offline(m, "rules", s, rules, cfg["debounce_k"], cfg["clear_s"])
        alarms += run_offline(m, "ewma", s, ewma, cfg["debounce_k"], cfg["clear_s"])
    return [AlarmRow(a.machine, a.detector, a.signal, a.start_ts, a.raise_ts, a.end_ts,
                     a.peak_score) for a in sorted(alarms, key=lambda a: a.raise_ts)]


def _alarm_question(machine: str, alarm: AlarmRow) -> str:
    return (f"Alarm on {machine}: the {alarm.detector} detector flagged {alarm.signal} at "
            f"{_hms(alarm.raised_ms)} UTC. What is wrong, and what should we do?")


def _vague_question(machine: str) -> str:
    return (f"Something is up with {machine}; an alarm went off a minute ago. "
            "What's going on, and what should we do?")


def build(split: str = "test",
          models: Models | None = None) -> list[tuple[Scenario, FixtureBackend]]:
    models = models or detector_models()
    cfg = json.loads(DETECT_CONFIG.read_text())
    out: list[tuple[Scenario, FixtureBackend]] = []

    def add(style, seed, machine, fault_type, signal, question, now, alarms, rows, start=None):
        cause = fault_type or "no_fault"
        sc = Scenario(
            id=f"{seed}-{machine}-{cause}" + ("-early" if style == "early" else ""),
            seed=seed, style=style, machine=machine, fault_type=fault_type,
            fault_signal=signal, question=question, now_ms=now,
            alarm_raised=any(a.machine == machine and a.raised_ms <= now for a in alarms),
            fault_age_s=None if start is None else (now - start) / 1000,
            expected_root_cause=cause, expected_signal=signal if fault_type else "none",
            expected_citations=expected_citations(machine, cause))
        out.append((sc, FixtureBackend(now, rows, alarms)))

    for seed_i, (seed, alarm_style) in enumerate(SPLITS[split].items()):
        for mi, machine in enumerate(MACHINES):
            hunch = HUNCH_QUESTIONS[(mi + seed_i) % len(HUNCH_QUESTIONS)].format(m=machine)
            for ti, fault_type in [*enumerate(FAULT_TYPES), (9, None)]:
                signal = None
                if fault_type in ("sensor_dropout", "stuck_value"):
                    signal = SIGNALS[(mi + ti + 2 * seed_i) % len(SIGNALS)]
                inject = () if fault_type is None else (ScheduledFault(
                    FAULT_AT_S, machine, fault_type, DURATION_S[fault_type], signal),)
                ds = generate(HOURS, seed * 100 + mi * 10 + ti, None, inject=inject)
                rows: dict = {m: [] for m in MACHINES}
                for ts, m, v in ds.samples:
                    rows[m].append((ts, v))
                alarms = run_detectors(by_machine(ds.samples), models, cfg)

                if fault_type is None:  # healthy control: the operator's hunch is wrong
                    now = ds.samples[0][0] + int(HOURS * 3600 * 1000) - 1000
                    add("healthy", seed, machine, None, None, hunch, now, alarms, rows)
                    continue

                fault = ds.faults()[0]
                start, signal = fault["start_ts_ms"], fault["signal"]
                first = next((a for a in alarms
                              if a.machine == machine and a.raised_ms >= start), None)
                # After the alarm: asked a minute after it was raised.
                now = first.raised_ms + ASK_AFTER_ALARM_S * 1000 if first else start + 180_000
                q = (_alarm_question(machine, first) if first and alarm_style == "alarm"
                     else _vague_question(machine))
                add(alarm_style, seed, machine, fault_type, signal, q, now, alarms, rows, start)

                # Before the alarm (physical faults only): the same hunch question as the
                # healthy control, asked halfway between fault start and the first alarm.
                if fault_type in ("bearing_wear", "overheat"):
                    early = start + ((first.raised_ms - start) // 2 if first else 60_000)
                    add("early", seed, machine, fault_type, signal, hunch, early, alarms, rows, start)
    return out


def write_labels(scenarios: list[Scenario], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([asdict(s) for s in scenarios], indent=1) + "\n")
