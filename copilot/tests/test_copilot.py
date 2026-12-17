"""Unit tests: retrieval, tools, the fixture backend and the agent loop (with a scripted
fake model, so no network and no API key)."""

from __future__ import annotations

import json

import pytest

from plantcopilot import agent, baseline
from plantcopilot.backend import AlarmRow, FixtureBackend
from plantcopilot.retrieval import Bm25Index, load_chunks, tokenize
from plantcopilot.tools import TOOL_DEFS, ToolError, Toolbox, longest_identical_run, \
    summarise_signal

T0 = 1_798_761_600_000


@pytest.fixture(scope="module")
def index():
    return Bm25Index(load_chunks())


def healthy_rows(n=1200, start=T0):
    return [(start + i * 500, {"temperature_c": 49.5 + (i % 7) * 0.05,
                               "vibration_mm_s": 1.9 + (i % 5) * 0.02,
                               "current_a": 15.0 + (i % 3) * 0.3,
                               "speed_rpm": 2960.0 + (i % 4)}) for i in range(n)]


def fixture(now_ms=None, alarms=()):
    rows = {"pump-01": healthy_rows(), "motor-01": healthy_rows(), "conveyor-01": healthy_rows()}
    return FixtureBackend(now_ms or T0 + 599_500, rows, list(alarms))


# ---- retrieval ---------------------------------------------------------------------------

def test_tokenize_keeps_machine_names_and_splits_them():
    toks = tokenize("pump-01 Bearings at 4.5 mm/s")
    assert "pump-01" in toks and "pump" in toks and "bearing" in toks and "4.5" in toks


def test_chunks_have_stable_citable_ids(index):
    ids = [c.id for c in index.chunks]
    assert len(ids) == len(set(ids))
    assert "manual-pump-01#overheating" in ids
    assert "guide-instrumentation#stuck-or-frozen-readings" in ids


def test_search_ranks_the_right_machine_section_first(index):
    assert index.search("pump-01 overheating", 4)[0][0].id == "manual-pump-01#overheating"
    assert index.search("motor-01 overheating", 4)[0][0].id == "manual-motor-01#overheating"
    assert index.search("xyzzy", 4) == []  # nothing matches: nothing returned


# ---- tools -------------------------------------------------------------------------------

def test_signal_summary_counts_bad_quality_and_frozen_runs():
    vals = [1.0, 1.1, None, None, 2.0, 2.0, 2.0, 2.0, 1.2, 1.3]
    s = summarise_signal(vals, [1.0, 1.2])
    assert s["bad_quality_samples"] == 2
    assert s["longest_identical_run"] == {"samples": 4, "seconds": 2.0}
    assert len(s["trend_mean"]) == 10 and s["trend_bad_quality"].count(1) == 2
    assert s["latest"] == 1.3 and s["previous_window"]["mean"] == 1.1
    assert longest_identical_run([None, None]) == 0


def test_tool_inputs_are_checked(index):
    tb = Toolbox(fixture(), index)
    with pytest.raises(ToolError):
        tb.run("query_telemetry", {"machine": "pump-01", "minutes": 0})
    with pytest.raises(ToolError):
        tb.run("query_telemetry", {"machine": "pump-99", "minutes": 5})
    with pytest.raises(ToolError):
        tb.run("drop_tables", {})


def test_telemetry_tool_summarises_window(index):
    tb = Toolbox(fixture(), index)
    out = json.loads(tb.run("query_telemetry", {"machine": "pump-01", "minutes": 5}))
    assert out["samples"] == 600 and out["window_minutes"] == 5
    assert set(out["signals"]) == {"temperature_c", "vibration_mm_s", "current_a", "speed_rpm"}
    assert len(json.dumps(out)) < 4000  # a summary, not raw rows


def test_search_tool_records_what_was_retrieved(index):
    tb = Toolbox(fixture(), index)
    out = json.loads(tb.run("search_manuals", {"query": "stuck sensor frozen value"}))
    assert {r["id"] for r in out["results"]} == tb.retrieved
    assert "guide-instrumentation#stuck-or-frozen-readings" in tb.retrieved


def test_tool_schemas_are_strict():
    for t in TOOL_DEFS:
        s = t["input_schema"]
        assert t["strict"] and s["additionalProperties"] is False
        assert set(s["required"]) == set(s["properties"])


def test_fixture_hides_the_future():
    now = T0 + 300_000
    a_past = AlarmRow("pump-01", "ewma", "temperature_c", T0, T0 + 1000, T0 + 500_000, 7.0)
    a_future = AlarmRow("pump-01", "rules", "current_a", T0 + 400_000, T0 + 401_000, None, None)
    fx = fixture(now, [a_past, a_future])
    assert max(ts for ts, _ in fx.telemetry("pump-01", 0, 10**15)) <= now
    (a,) = fx.alarms(None, 0)
    assert a.detector == "ewma" and a.ended_ms is None  # ends after "now": still open


# ---- agent loop --------------------------------------------------------------------------

def tool_use(i, name, args):
    return {"type": "tool_use", "id": f"tu{i}", "name": name, "input": args}


def reply(content, stop="tool_use"):
    return {"content": content, "stop_reason": stop, "model": "fake",
            "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 0,
                      "cache_creation_input_tokens": 0}}


class ScriptedLLM:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def create(self, system, tools, messages):
        self.calls.append([dict(m) for m in messages])
        return self.replies.pop(0)


def diagnosis(cites):
    return {"machine": "pump-01", "root_cause": "overheat", "affected_signal": "temperature_c",
            "confidence": "high", "summary": "s", "actions": ["a"], "citations": cites}


def test_loop_runs_tools_and_accepts_a_grounded_diagnosis(index):
    thinking = {"type": "thinking", "thinking": "", "signature": "sig"}
    llm = ScriptedLLM([
        reply([thinking, tool_use(1, "get_alarms", {"machine": "pump-01", "minutes": 30}),
               tool_use(2, "search_manuals", {"query": "pump-01 overheating"})]),
        reply([tool_use(3, "submit_diagnosis", diagnosis(["manual-pump-01#overheating"]))]),
    ])
    run = agent.answer("why?", llm, Toolbox(fixture(), index))
    assert run.status == "ok" and run.diagnosis["root_cause"] == "overheat"
    assert run.llm_calls == 2 and run.citation_rejections == 0
    second = llm.calls[1]
    assert second[1]["content"][0] is thinking            # assistant content passed back intact
    results = second[2]["content"]                         # both results in ONE user message
    assert [r["tool_use_id"] for r in results] == ["tu1", "tu2"]
    assert run.usage["input_tokens"] == 20


def test_loop_refuses_citations_that_were_never_retrieved(index):
    llm = ScriptedLLM([
        reply([tool_use(1, "submit_diagnosis", diagnosis(["manual-pump-01#overheating"]))]),
        reply([tool_use(2, "search_manuals", {"query": "pump-01 overheating"})]),
        reply([tool_use(3, "submit_diagnosis", diagnosis(["manual-pump-01#overheating"]))]),
    ])
    run = agent.answer("why?", llm, Toolbox(fixture(), index))
    assert run.status == "ok" and run.citation_rejections == 1
    rejected = llm.calls[1][-1]["content"][0]
    assert rejected["is_error"] and "not returned by search_manuals" in rejected["content"]


def test_loop_gives_up_after_two_citation_refusals(index):
    bad = diagnosis(["made-up#section"])
    llm = ScriptedLLM([reply([tool_use(i, "submit_diagnosis", bad)]) for i in range(3)])
    run = agent.answer("why?", llm, Toolbox(fixture(), index))
    assert run.status == "ok" and run.citation_rejections == 2  # accepted, counted by the eval


def test_loop_reports_tool_errors_to_the_model(index):
    llm = ScriptedLLM([
        reply([tool_use(1, "query_telemetry", {"machine": "pump-01", "minutes": 999})]),
        reply([tool_use(2, "search_manuals", {"query": "pump"}),]),
        reply([tool_use(3, "submit_diagnosis", diagnosis(["manual-pump-01#overview"]))]),
    ])
    run = agent.answer("why?", llm, Toolbox(fixture(), index))
    err = llm.calls[1][-1]["content"][0]
    assert err["is_error"] and "minutes must be" in err["content"]
    assert run.status == "ok"


def test_loop_reminds_once_then_stops_without_a_diagnosis(index):
    text = {"type": "text", "text": "It is probably fine."}
    llm = ScriptedLLM([reply([text], "end_turn"), reply([text], "end_turn")])
    run = agent.answer("why?", llm, Toolbox(fixture(), index))
    assert run.status == "no_diagnosis" and run.llm_calls == 2
    assert llm.calls[1][-1] == {"role": "user", "content": agent.REMINDER}


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
def test_loop_stops_on_refusal_and_truncation(index, stop):
    run = agent.answer("why?", ScriptedLLM([reply([], stop)]), Toolbox(fixture(), index))
    assert run.status == stop and run.diagnosis is None


def test_loop_has_a_turn_limit(index):
    llm = ScriptedLLM([reply([tool_use(i, "get_alarms", {"machine": "all", "minutes": 5})])
                       for i in range(5)])
    run = agent.answer("why?", llm, Toolbox(fixture(), index), max_turns=5)
    assert run.status == "turn_limit" and run.llm_calls == 5


# ---- baseline ----------------------------------------------------------------------------

def test_baseline_maps_alarms_to_causes(index):
    now = T0 + 599_500
    a = AlarmRow("pump-01", "ewma", "temperature_c", now - 60_000, now - 58_000, None, 9.0)
    assert baseline.answer("pump-01?", Toolbox(fixture(now, [a]), index)) \
        .diagnosis["root_cause"] == "overheat"
    assert baseline.answer("pump-01?", Toolbox(fixture(now), index)) \
        .diagnosis["root_cause"] == "no_fault"


# ---- argument validation and the local-model adapter ------------------------------------

def test_tool_arguments_are_validated_against_the_schema(index):
    from plantcopilot.tools import validate_args

    tb = Toolbox(fixture(), index)
    for bad in ({"machine": "pump-01"},                                  # missing
                {"machine": "pump-01", "minutes": 5, "extra": 1},        # unexpected
                {"machine": "pump-01", "minutes": "5"},                  # wrong type
                {"machine": "pump-01", "minutes": True}):                # bool is not int
        with pytest.raises(ToolError):
            tb.run("query_telemetry", bad)
    with pytest.raises(ToolError):
        validate_args("submit_diagnosis", dict(diagnosis([]), root_cause="gremlins"))


def test_malformed_final_answer_is_refused(index):
    llm = ScriptedLLM([
        reply([tool_use(1, "submit_diagnosis", {"machine": "pump-01"})]),
        reply([tool_use(2, "search_manuals", {"query": "pump-01 overheating"})]),
        reply([tool_use(3, "submit_diagnosis", diagnosis(["manual-pump-01#overheating"]))]),
    ])
    run = agent.answer("why?", llm, Toolbox(fixture(), index))
    assert run.status == "ok" and llm.calls[1][-1]["content"][0]["is_error"]


def test_ollama_adapter_translates_history_and_replies():
    from plantcopilot.llm_ollama import OllamaLLM, to_ollama

    history = [
        {"role": "user", "content": "why?"},
        {"role": "assistant", "content": [{"type": "text", "text": "checking"},
                                          tool_use(1, "get_alarms", {"machine": "all", "minutes": 5})]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu1",
                                      "content": "{}", "is_error": False}]},
    ]
    msgs = to_ollama(history)
    assert msgs[1] == {"role": "assistant", "content": "checking", "tool_calls": [
        {"function": {"name": "get_alarms", "arguments": {"machine": "all", "minutes": 5}}}]}
    assert msgs[2] == {"role": "tool", "tool_name": "get_alarms", "content": "{}"}

    llm = OllamaLLM(url="http://unused")
    r = llm._from_ollama({"model": "qwen3:8b", "done_reason": "stop", "prompt_eval_count": 900,
                          "eval_count": 50, "message": {"role": "assistant", "content": "",
                          "tool_calls": [{"function": {"name": "search_manuals",
                                                       "arguments": '{"query": "pump"}'}}]}})
    assert r["stop_reason"] == "tool_use"
    assert r["content"][0]["input"] == {"query": "pump"} and r["usage"]["input_tokens"] == 900
    r = llm._from_ollama({"done_reason": "length", "message": {"content": "partial"}})
    assert r["stop_reason"] == "max_tokens"


def test_alarm_reason_says_why_the_detector_fired():
    from plantcopilot.tools import alarm_reason

    assert alarm_reason("rules", None).startswith("bad quality")
    assert alarm_reason("rules", float("inf")).startswith("bad quality")
    assert alarm_reason("rules", 40.0).startswith("frozen value: the same reading 40 samples")
    assert alarm_reason("ewma", 7.25).startswith("deviation: up to 7.2")
    assert alarm_reason("limit", 4.62).startswith("level: 60 s mean vibration up to 4.6 mm/s")
