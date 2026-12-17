"""The copilot's tools: JSON schemas the model sees, and the Python that runs them.

Design rules:
* Tools return summaries, not raw rows. Thirty minutes of one machine is 3600 samples; the
  model gets per-signal statistics and a 10-bucket trend instead (~1 KB), which is what a
  maintenance engineer looks at anyway, and it keeps each turn cheap.
* Everything the model might misread is made explicit: bad quality is counted, frozen
  values are measured as the longest run of identical samples, times are given both as UTC
  and as "seconds ago".
* Inputs are checked here even though the schemas are strict: a bad value becomes an error
  result the model can correct, never an exception that kills the loop.
* The final answer is a tool call (`submit_diagnosis`) with an enum root cause, so the eval
  grades it exactly, with no LLM judge.
"""

from __future__ import annotations

import json
import math
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .backend import MACHINES, SIGNALS, Backend, maintenance_log
from .retrieval import Bm25Index

ROOT_CAUSES = ("bearing_wear", "overheat", "sensor_dropout", "stuck_value", "no_fault")
# The enum names alone were ambiguous: on the dev split the local model correctly reasoned
# "frozen reading, instrument fault" and then chose sensor_dropout, reading it as "any
# sensor fault". Each value is now defined.
ROOT_CAUSE_HELP = (
    "bearing_wear: a mechanical problem, vibration rising (often with a small temperature "
    "rise). overheat: a cooling problem, temperature rising with current normal. "
    "sensor_dropout: an instrument fault where a signal has missing / bad-quality (NULL) "
    "readings. stuck_value: an instrument fault where a signal is frozen, repeating the "
    "same value with no noise. no_fault: the machine and its instruments are healthy.")
MAX_MINUTES = 240
SEARCH_K = 4
TREND_BUCKETS = 10
POLL_S = 0.5


def _schema(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props,
            "required": required if required is not None else list(props),
            "additionalProperties": False}


_MACHINE = {"type": "string", "enum": list(MACHINES)}
_MINUTES = {"type": "integer", "description": f"look-back window in minutes, 1-{MAX_MINUTES}"}

# Fixed order and content: the tool list is part of the cached prompt prefix.
TOOL_DEFS = [
    {"name": "get_alarms", "strict": True,
     "description": "List alarms raised by the anomaly detectors that were open at any time in "
                    "the last `minutes`. Each alarm names the detector (rules = signal quality, "
                    "ewma = statistical deviation, limit = vibration above a fixed "
                    "level), the blamed signal, the reason it was raised, "
                    "when it started, when it was raised and whether it is still open.",
     "input_schema": _schema({"machine": {"type": "string", "enum": [*MACHINES, "all"]},
                              "minutes": _MINUTES})},
    {"name": "query_telemetry", "strict": True,
     "description": "Summarise one machine's four signals over the last `minutes`: latest "
                    "value, mean, standard deviation, min, max, number of bad-quality (missing) "
                    "samples, the longest run of identical consecutive values, a 10-bucket trend "
                    "(oldest first), and the mean and standard deviation of the window before. "
                    "Samples arrive every 0.5 s.",
     "input_schema": _schema({"machine": _MACHINE, "minutes": _MINUTES})},
    {"name": "search_manuals", "strict": True,
     "description": "Search the plant's manuals, guides and procedures. Returns the "
                    f"{SEARCH_K} best-matching sections, each with an id to cite "
                    "(e.g. manual-pump-01#overheating).",
     "input_schema": _schema({"query": {"type": "string"}})},
    {"name": "get_maintenance_log", "strict": True,
     "description": "Maintenance history for one machine, oldest first.",
     "input_schema": _schema({"machine": _MACHINE})},
    {"name": "submit_diagnosis", "strict": True,
     "description": "Submit the final diagnosis. Call exactly once, when done. Every id in "
                    "`citations` must be a section id returned by search_manuals in this "
                    "conversation.",
     "input_schema": _schema({
         "machine": _MACHINE,
         "root_cause": {"type": "string", "enum": list(ROOT_CAUSES),
                        "description": ROOT_CAUSE_HELP},
         "affected_signal": {"type": "string", "enum": [*SIGNALS, "none"]},
         "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
         "summary": {"type": "string",
                     "description": "2-4 sentences: what is wrong and the evidence for it"},
         "actions": {"type": "array", "items": {"type": "string"},
                     "description": "recommended actions, most urgent first"},
         "citations": {"type": "array", "items": {"type": "string"},
                       "description": "section ids supporting the diagnosis and actions"},
     })},
]
FINAL_TOOL = "submit_diagnosis"


class ToolError(ValueError):
    """Bad tool input: reported back to the model as an error result."""


_SCHEMAS = {t["name"]: t["input_schema"] for t in TOOL_DEFS}


def validate_args(name: str, args) -> None:
    """Check tool arguments against our schemas. With Claude, `strict` tools already
    guarantee this; a local model gets no such guarantee, and a missing or misspelt argument
    must become an error result the model can fix, not a crash. Covers the subset of JSON
    Schema the tools use: object, string (with enum), integer, array of strings."""
    schema = _SCHEMAS.get(name)
    if schema is None:
        raise ToolError(f"unknown tool {name!r}")
    if not isinstance(args, dict):
        raise ToolError("arguments must be a JSON object")
    props = schema["properties"]
    missing = [k for k in schema["required"] if k not in args]
    extra = [k for k in args if k not in props]
    if missing or extra:
        raise ToolError(f"missing arguments {missing}, unexpected arguments {extra}")
    for k, v in args.items():
        p = props[k]
        ok = {"string": isinstance(v, str),
              "integer": isinstance(v, int) and not isinstance(v, bool),
              "array": isinstance(v, list) and all(isinstance(x, str) for x in v)}[p["type"]]
        if not ok:
            raise ToolError(f"argument {k!r} must be of type {p['type']}")
        if "enum" in p and v not in p["enum"]:
            raise ToolError(f"argument {k!r} must be one of {p['enum']}")


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _r(x: float | None) -> float | None:
    """Round for display: 3 decimals (vibration 1.893), 1 for large values (speed 2961.7)."""
    if x is None or not math.isfinite(x):
        return None
    return round(x, 3 if abs(x) < 100 else 1)


def _minutes(v) -> int:
    if not isinstance(v, int) or not 1 <= v <= MAX_MINUTES:
        raise ToolError(f"minutes must be an integer from 1 to {MAX_MINUTES}")
    return v


def _machine(v, allow_all: bool = False) -> str | None:
    if allow_all and v == "all":
        return None
    if v not in MACHINES:
        raise ToolError(f"unknown machine {v!r}; machines: {', '.join(MACHINES)}")
    return v


def alarm_reason(detector: str, peak: float | None) -> str:
    """The alarm text an operator's alarm list would show, from what the detector stored:
    rules alarms keep no score for a bad-quality reading (NULL/inf) and the run length for
    a frozen value; EWMA alarms keep the peak |z|. Added after the first dev run, where the
    local model read "rules flagged X" as "X is out of range" and missed stuck sensors."""
    if detector == "rules":
        if peak is None or not math.isfinite(peak):
            return "bad quality: the sensor reported no valid value (NULL)"
        return (f"frozen value: the same reading {int(peak)} samples in a row "
                f"({peak * POLL_S:.0f} s), longer than any healthy run")
    if detector == "ewma" and peak is not None and math.isfinite(peak):
        return f"deviation: up to {peak:.1f} standard deviations from the recent normal level"
    if detector == "limit" and peak is not None:
        return (f"level: 60 s mean vibration up to {peak:.1f} mm/s, above this machine's limit "
                "(twice its healthy level, at most 4.5 mm/s)")
    return f"{detector} alarm"


def longest_identical_run(values: list[float | None]) -> int:
    best = run = 0
    prev = None
    for v in values:
        run = run + 1 if (v is not None and v == prev) else (1 if v is not None else 0)
        prev = v
        best = max(best, run)
    return best


def summarise_signal(values: list[float | None], prev: list[float | None]) -> dict:
    good = [v for v in values if v is not None]
    pgood = [v for v in prev if v is not None]
    n = len(values)
    trend_mean, trend_max, trend_bad = [], [], []
    for b in range(TREND_BUCKETS):
        chunk = values[b * n // TREND_BUCKETS:(b + 1) * n // TREND_BUCKETS]
        cg = [v for v in chunk if v is not None]
        trend_mean.append(_r(statistics.fmean(cg)) if cg else None)
        trend_max.append(_r(max(cg)) if cg else None)
        trend_bad.append(len(chunk) - len(cg))
    run = longest_identical_run(values)
    return {
        "latest": _r(values[-1]) if values else None,
        "mean": _r(statistics.fmean(good)) if good else None,
        "sd": _r(statistics.pstdev(good)) if len(good) > 1 else None,
        "min": _r(min(good)) if good else None,
        "max": _r(max(good)) if good else None,
        "bad_quality_samples": n - len(good),
        "longest_identical_run": {"samples": run, "seconds": run * POLL_S},
        "trend_mean": trend_mean, "trend_max": trend_max, "trend_bad_quality": trend_bad,
        "previous_window": {"mean": _r(statistics.fmean(pgood)) if pgood else None,
                            "sd": _r(statistics.pstdev(pgood)) if len(pgood) > 1 else None},
    }


@dataclass
class Toolbox:
    """Runs tool calls against one backend and remembers which sections were retrieved."""

    backend: Backend
    index: Bm25Index
    retrieved: set[str] = field(default_factory=set)

    def run(self, name: str, args: dict) -> str:
        fn = {"get_alarms": self.get_alarms, "query_telemetry": self.query_telemetry,
              "search_manuals": self.search_manuals,
              "get_maintenance_log": self.get_maintenance_log}.get(name)
        if fn is None:
            raise ToolError(f"unknown tool {name!r}")
        validate_args(name, args)
        return json.dumps(fn(**args), separators=(",", ":"))

    def get_alarms(self, machine: str, minutes: int) -> dict:
        m, mins = _machine(machine, allow_all=True), _minutes(minutes)
        now = self.backend.now_ms()
        alarms = self.backend.alarms(m, now - mins * 60_000)
        return {"now": _iso(now), "alarms": [{
            "machine": a.machine, "detector": a.detector, "signal": a.signal,
            "started": _iso(a.started_ms), "raised": _iso(a.raised_ms),
            "raised_s_ago": round((now - a.raised_ms) / 1000),
            "state": "open" if a.ended_ms is None else "closed",
            "ended_s_ago": None if a.ended_ms is None else round((now - a.ended_ms) / 1000),
            "reason": alarm_reason(a.detector, a.peak_score),
        } for a in alarms]}

    def query_telemetry(self, machine: str, minutes: int) -> dict:
        m, mins = _machine(machine), _minutes(minutes)
        now = self.backend.now_ms()
        span = mins * 60_000
        rows = self.backend.telemetry(m, now - 2 * span, now)
        cur = [r for r in rows if r[0] > now - span]
        prev = [r for r in rows if r[0] <= now - span]
        if not cur:
            return {"machine": m, "now": _iso(now), "samples": 0,
                    "note": "no telemetry in this window"}
        return {"machine": m, "now": _iso(now), "window_minutes": mins, "samples": len(cur),
                "latest_sample_s_ago": round((now - cur[-1][0]) / 1000, 1),
                "signals": {s: summarise_signal([v[s] for _, v in cur], [v[s] for _, v in prev])
                            for s in SIGNALS}}

    def search_manuals(self, query: str) -> dict:
        if not isinstance(query, str) or not query.strip():
            raise ToolError("query must be a non-empty string")
        hits = self.index.search(query, SEARCH_K)
        self.retrieved.update(c.id for c, _ in hits)
        return {"results": [{"id": c.id, "title": f"{c.doc_title} - {c.section}",
                             "text": c.text} for c, _ in hits]}

    def get_maintenance_log(self, machine: str) -> dict:
        return {"machine": _machine(machine), "entries": maintenance_log(machine)}
