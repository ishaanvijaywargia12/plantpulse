"""A no-LLM baseline: map the first alarm to a cause with a lookup table.

    no alarm on the machine          -> no_fault
    rules alarm, signal has NULLs    -> sensor_dropout
    rules alarm, no NULLs            -> stuck_value
    ewma alarm on temperature        -> overheat
    any other ewma or limit alarm    -> bearing_wear

It answers the question the LLM eval must face: does the copilot diagnose better than a
lookup table on the same scenarios? (It cites nothing and recommends nothing, which is the
other half of what the copilot is for.) It also runs the whole eval pipeline without an API
key, which is how the harness itself is tested.
"""

from __future__ import annotations

import re
import time

from .agent import Run, ToolCall
from .backend import MACHINES
from .tools import Toolbox

LOOKBACK_MIN = 30


def answer(question: str, toolbox: Toolbox) -> Run:
    t0 = time.monotonic()
    run = Run()
    m = re.search("|".join(map(re.escape, MACHINES)), question)
    machine = m.group(0) if m else MACHINES[0]
    alarms = toolbox.get_alarms(machine, LOOKBACK_MIN)["alarms"]
    run.tool_calls.append(ToolCall("get_alarms", {"machine": machine}, False, 0))
    if not alarms:
        cause, signal = "no_fault", "none"
    else:
        first = alarms[0]  # oldest raised first
        signal = first["signal"]
        if first["detector"] == "rules":
            tel = toolbox.query_telemetry(machine, 5)
            run.tool_calls.append(ToolCall("query_telemetry", {"machine": machine}, False, 0))
            bad = tel.get("signals", {}).get(signal, {}).get("bad_quality_samples", 0)
            cause = "sensor_dropout" if bad else "stuck_value"
        else:
            cause = "overheat" if signal == "temperature_c" else "bearing_wear"
    run.diagnosis = {"machine": machine, "root_cause": cause, "affected_signal": signal,
                     "confidence": "medium", "summary": "lookup-table baseline",
                     "actions": [], "citations": []}
    run.status = "ok"
    run.seconds = time.monotonic() - t0
    return run
