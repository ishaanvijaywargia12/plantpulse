"""The copilot's agent loop, written by hand on the Messages API.

    question ──► model ──► tool calls? ──yes──► run tools ──► results back to model ──┐
                   ▲                                                                   │
                   └───────────────────────────────────────────────────────────────────┘
                 submit_diagnosis called ──► check citations ──► done

Why a hand-written loop rather than the SDK's tool runner: the loop is the part worth
understanding and controlling here. It decides when to stop, enforces a turn limit, turns
tool failures into error results the model can recover from, and refuses a final answer
that cites a section the model never retrieved. Each of those is a few lines below.

Rules the loop follows:
* The assistant's full content (including thinking blocks) is appended unchanged every
  turn; the API needs thinking blocks passed back intact.
* All tool results of one assistant turn go back in one user message.
* stop_reason decides what happens: tool_use -> run tools; end_turn without a diagnosis ->
  one reminder, then give up; max_tokens or refusal -> stop and record why.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

from .tools import FINAL_TOOL, TOOL_DEFS, ToolError, Toolbox, validate_args

SYSTEM_PROMPT = """You are the maintenance copilot for a small plant with three machines: \
pump-01 (cooling-water pump), motor-01 (air compressor motor) and conveyor-01 (belt conveyor). \
Each reports temperature, vibration, current and speed twice a second. Anomaly detectors raise \
alarms on this telemetry.

When asked about a machine, find out what is actually happening before answering: look at its \
alarms and telemetry, compare with the normal ranges and troubleshooting guidance in the \
manuals, and check the maintenance log when it is relevant. Distinguish a problem with the \
machine from a problem with an instrument, and say there is no fault when the data shows none.

Finish by calling submit_diagnosis once. Base every claim on data you retrieved, and cite the \
manual sections (ids from search_manuals) that support your diagnosis and actions."""

REMINDER = "Please finish by calling submit_diagnosis with your diagnosis."


@dataclass
class ToolCall:
    name: str
    input: dict
    is_error: bool
    result_chars: int


@dataclass
class Run:
    """Everything the eval and the CLI need about one question."""

    status: str = "running"  # ok | no_diagnosis | turn_limit | max_tokens | refusal
    diagnosis: dict | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    retrieved: list[str] = field(default_factory=list)
    citation_rejections: int = 0     # final answers refused for citing unretrieved sections
    llm_calls: int = 0
    models: list[str] = field(default_factory=list)  # model that answered each call
    usage: dict = field(default_factory=lambda: dict(
        input_tokens=0, output_tokens=0, cache_read_input_tokens=0,
        cache_creation_input_tokens=0))
    seconds: float = 0.0
    text: str = ""                   # any prose the model wrote (shown by the CLI)


def _get(block, key):
    """Content blocks are SDK objects from the API and plain dicts from the test fake."""
    return block[key] if isinstance(block, dict) else getattr(block, key)


def _add_usage(run: Run, usage) -> None:
    for k in run.usage:
        run.usage[k] += (_get(usage, k) or 0) if usage is not None else 0


def answer(question: str, llm, toolbox: Toolbox, max_turns: int = 12) -> Run:
    run = Run()
    t0 = time.monotonic()
    messages: list[dict] = [{"role": "user", "content": question}]
    reminded = False
    try:
        for _ in range(max_turns):
            resp = llm.create(SYSTEM_PROMPT, TOOL_DEFS, messages)
            run.llm_calls += 1
            run.models.append(_get(resp, "model"))
            _add_usage(run, _get(resp, "usage"))
            content = _get(resp, "content")
            messages.append({"role": "assistant", "content": content})
            run.text += "".join(_get(b, "text") for b in content if _get(b, "type") == "text")

            stop = _get(resp, "stop_reason")
            if stop in ("max_tokens", "refusal"):
                run.status = stop
                return run
            calls = [b for b in content if _get(b, "type") == "tool_use"]
            if not calls:
                if reminded:
                    run.status = "no_diagnosis"
                    return run
                reminded = True
                messages.append({"role": "user", "content": REMINDER})
                continue

            results = []
            for call in calls:
                name, args = _get(call, "name"), _get(call, "input")
                if name == FINAL_TOOL:
                    content_str, is_error = _check_final(args, toolbox, run)
                    if not is_error:
                        run.diagnosis = args
                else:
                    try:
                        content_str, is_error = toolbox.run(name, args), False
                    except ToolError as e:
                        content_str, is_error = f"Error: {e}", True
                run.tool_calls.append(ToolCall(name, args, is_error, len(content_str)))
                results.append({"type": "tool_result", "tool_use_id": _get(call, "id"),
                                "content": content_str, "is_error": is_error})
            if run.diagnosis is not None:
                run.status = "ok"
                return run
            messages.append({"role": "user", "content": results})
        run.status = "turn_limit"
        return run
    finally:
        run.seconds = time.monotonic() - t0
        run.retrieved = sorted(toolbox.retrieved)


def _check_final(args: dict, toolbox: Toolbox, run: Run) -> tuple[str, bool]:
    """Accept the diagnosis only if it cites something, and only sections it retrieved.
    After two refusals accept it anyway, so a stubborn model cannot loop forever; the eval
    then counts the invalid citations."""
    try:
        validate_args(FINAL_TOOL, args)
    except ToolError as e:  # malformed answers are never accepted (local models make these)
        return f"Error: {e}", True
    cited = args.get("citations") or []
    unknown = [c for c in cited if c not in toolbox.retrieved]
    if (unknown or not cited) and run.citation_rejections < 2:
        run.citation_rejections += 1
        if not cited:
            return "Error: cite at least one manual section returned by search_manuals.", True
        return ("Error: these ids were not returned by search_manuals in this conversation: "
                f"{json.dumps(unknown)}. Search for them, or cite only sections you "
                "retrieved, then call submit_diagnosis again."), True
    return "Diagnosis recorded.", False
