"""Score the copilot on the labelled scenarios.

    python -m plantcopilot.evaluate --agent claude   --out /out/m5     # needs API credentials
    python -m plantcopilot.evaluate --agent baseline --out /out/m5-baseline

Every metric is computed by code from the scenario labels, with no LLM judge:
* root-cause accuracy: submitted root_cause == injected fault type (or no_fault);
* signal accuracy: affected_signal == the signal the fault acted on ("none" when healthy);
* citation validity: the answer cites at least one section, and every cited id was
  returned by search_manuals in that run (the loop refuses invalid answers twice, so the
  number of refusals is reported too: "valid on first try");
* citation relevance: at least one cited id is in the scenario's expected set (the sections
  that describe that fault on that machine, see scenarios.expected_citations);
* cost: tool calls, model calls, tokens, USD, wall-clock seconds per scenario.

What this does not measure: whether the recommended actions are good beyond being grounded
in the cited sections, and how the copilot does on faults the simulator cannot produce.
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import agent, baseline
from .retrieval import Bm25Index, load_chunks
from .scenarios import Scenario, build, write_labels
from .tools import FINAL_TOOL, ROOT_CAUSES, Toolbox


def grade(sc: Scenario, run: agent.Run, model: str | None) -> dict:
    d = run.diagnosis or {}
    cites = list(d.get("citations") or [])
    usage = dict(run.usage)
    from .llm import cost_usd

    return {
        "id": sc.id, "style": sc.style,
        "status": run.status,
        "expected_root_cause": sc.expected_root_cause, "root_cause": d.get("root_cause"),
        "root_cause_ok": d.get("root_cause") == sc.expected_root_cause,
        "machine_ok": d.get("machine") == sc.machine,
        "expected_signal": sc.expected_signal, "signal": d.get("affected_signal"),
        "signal_ok": d.get("affected_signal") == sc.expected_signal,
        "alarm_raised": sc.alarm_raised,
        "citations": cites,
        "citations_valid": bool(cites) and all(c in run.retrieved for c in cites),
        "citation_rejections": run.citation_rejections,
        "citation_relevant": any(c in sc.expected_citations for c in cites),
        "tool_calls": sum(1 for c in run.tool_calls if c.name != FINAL_TOOL),
        "tool_errors": sum(1 for c in run.tool_calls if c.is_error and c.name != FINAL_TOOL),
        "tools_used": [c.name for c in run.tool_calls],
        "llm_calls": run.llm_calls, "models": sorted(set(run.models)),
        "usage": usage, "cost_usd": cost_usd(model, usage) if model and run.llm_calls else 0.0,
        "seconds": round(run.seconds, 2),
        "diagnosis": d, "text": run.text,
    }


def _rate(rows: list[dict], key: str) -> dict:
    n = len(rows)
    k = sum(1 for r in rows if r[key])
    return {"n": n, "ok": k, "rate": k / n if n else None}


def _pct(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, round(p / 100 * len(xs)) - 1))]


def summarise(rows: list[dict]) -> dict:
    by_cause = {c: _rate([r for r in rows if r["expected_root_cause"] == c], "root_cause_ok")
                for c in ROOT_CAUSES}
    by_style = {s: _rate([r for r in rows if r["style"] == s], "root_cause_ok")
                for s in ("alarm", "vague", "early", "healthy")}
    confusion = Counter((r["expected_root_cause"], r["root_cause"] or "none") for r in rows)
    first_try = [dict(r, ft=r["citations_valid"] and r["citation_rejections"] == 0)
                 for r in rows]
    tot = {k: sum(r["usage"][k] for r in rows) for k in rows[0]["usage"]} if rows else {}
    return {
        "scenarios": len(rows),
        "status": dict(Counter(r["status"] for r in rows)),
        "root_cause_accuracy": _rate(rows, "root_cause_ok"),
        "root_cause_by_type": by_cause, "root_cause_by_style": by_style,
        "signal_accuracy": _rate(rows, "signal_ok"),
        "machine_accuracy": _rate(rows, "machine_ok"),
        "citations_valid": _rate(rows, "citations_valid"),
        "citations_valid_first_try": _rate(first_try, "ft"),
        "citation_relevant": _rate(rows, "citation_relevant"),
        "tool_calls": {"mean": statistics.fmean(r["tool_calls"] for r in rows),
                       "p50": _pct([r["tool_calls"] for r in rows], 50),
                       "max": max(r["tool_calls"] for r in rows)},
        "tool_errors": sum(r["tool_errors"] for r in rows),
        "llm_calls_mean": statistics.fmean(r["llm_calls"] for r in rows),
        "tokens_total": tot,
        "cost_usd_total": round(sum(r["cost_usd"] or 0 for r in rows), 4),
        "seconds": {"p50": _pct([r["seconds"] for r in rows], 50),
                    "p90": _pct([r["seconds"] for r in rows], 90)},
        "confusion": [{"expected": e, "predicted": p, "n": n}
                      for (e, p), n in sorted(confusion.items())],
    }


def markdown(name: str, s: dict, rows: list[dict]) -> str:
    def pct(r):
        return "–" if r["rate"] is None else f"{100 * r['rate']:.0f}% ({r['ok']}/{r['n']})"

    lines = [f"# Copilot eval: {name}, {s.get('split', '?')} split", "",
             f"{s['scenarios']} scenarios; status {s['status']}", "",
             "| Metric | Value |", "|---|---|",
             f"| Root-cause accuracy | {pct(s['root_cause_accuracy'])} |",
             f"| Affected-signal accuracy | {pct(s['signal_accuracy'])} |",
             f"| Citations valid (final) | {pct(s['citations_valid'])} |",
             f"| Citations valid on first try | {pct(s['citations_valid_first_try'])} |",
             f"| Cites an expected section | {pct(s['citation_relevant'])} |",
             f"| Tool calls per scenario (mean / p50 / max) | {s['tool_calls']['mean']:.1f} / "
             f"{s['tool_calls']['p50']} / {s['tool_calls']['max']} |",
             f"| Model calls per scenario (mean) | {s['llm_calls_mean']:.1f} |",
             f"| Seconds per scenario (p50 / p90) | {s['seconds']['p50']} / {s['seconds']['p90']} |",
             f"| Total cost (USD) | {s['cost_usd_total']} |", "",
             "| Root cause | Accuracy |", "|---|---|"]
    lines += [f"| {c} | {pct(r)} |" for c, r in s["root_cause_by_type"].items()]
    lines += ["", "| Question style | Accuracy |", "|---|---|"]
    lines += [f"| {k} | {pct(r)} |" for k, r in s["root_cause_by_style"].items()]
    lines += ["", "Misdiagnoses:", ""]
    lines += [f"- `{r['id']}`: expected {r['expected_root_cause']}, got {r['root_cause']}"
              f" (status {r['status']})" for r in rows if not r["root_cause_ok"]] or ["- none"]
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description="score the copilot on labelled scenarios")
    ap.add_argument("--agent", choices=("claude", "ollama", "baseline"), required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--split", choices=("dev", "test"), default="test",
                    help="dev: used for error analysis; test: held out, the reported numbers")
    ap.add_argument("--only", nargs="*", help="scenario ids to run (default: all)")
    ap.add_argument("--effort", default="medium")
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()

    print("building scenarios (simulator + detectors)...", flush=True)
    scenarios = build(a.split)
    if a.only:
        scenarios = [(s, b) for s, b in scenarios if s.id in a.only]
    write_labels([s for s, _ in scenarios], a.out / "scenarios.json")
    index = Bm25Index(load_chunks())
    llm = model = None
    if a.agent == "claude":
        from .llm import AnthropicLLM

        llm = AnthropicLLM(effort=a.effort)
        model = llm.model
    elif a.agent == "ollama":
        from .llm_ollama import OllamaLLM

        llm = OllamaLLM()
        model = llm.model

    def one(pair):
        sc, backend = pair
        tb = Toolbox(backend, index)
        run = (agent.answer(sc.question, llm, tb) if llm else baseline.answer(sc.question, tb))
        row = grade(sc, run, model)
        print(f"{sc.id:34s} {row['status']:10s} {str(row['root_cause']):15s} "
              f"{'ok ' if row['root_cause_ok'] else 'BAD'} tools={row['tool_calls']} "
              f"{row['seconds']}s", flush=True)
        return row

    # A local model serves one request at a time; parallel requests would only queue.
    workers = a.workers if a.agent == "claude" else 1
    with ThreadPoolExecutor(max_workers=workers) as pool:
        rows = list(pool.map(one, scenarios))
    summary = summarise(rows)
    name = {"claude": f"claude ({model}, effort {a.effort})",
            "ollama": f"ollama ({model}, local, thinking on)",
            "baseline": "baseline (lookup table, no LLM)"}[a.agent]
    summary["agent"] = name
    summary["split"] = a.split
    if a.agent == "ollama":
        summary["max_prompt_tokens"] = llm.max_prompt_tokens
        summary["num_ctx"] = llm.num_ctx
    with (a.out / "runs.jsonl").open("w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    (a.out / "report.json").write_text(json.dumps(summary, indent=1) + "\n")
    (a.out / "report.md").write_text(markdown(name, summary, rows))
    print(markdown(name, summary, rows))


if __name__ == "__main__":
    main()
