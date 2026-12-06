"""Command line.

    python -m plantcopilot ask "Why did pump-01 alarm?"   # live: TimescaleDB + local model
    python -m plantcopilot ask --llm claude "..."         # same with Claude (API key)
    python -m plantcopilot eval --agent claude --out /out  # scenario eval (evaluate.py)
    python -m plantcopilot retrieval-eval                  # retrieval only, no LLM
"""

from __future__ import annotations

import argparse
import json
import os
import sys


def ask(question: str, effort: str, llm_name: str) -> int:
    from .agent import answer
    from .backend import DbBackend
    from .llm import AnthropicLLM, cost_usd
    from .retrieval import Bm25Index, load_chunks
    from .tools import Toolbox

    e = os.environ.get
    backend = DbBackend(f"host={e('DB_HOST', 'timescaledb')} port={e('DB_PORT', '5432')} "
                        f"dbname={e('DB_NAME', 'plantpulse')} user={e('DB_USER', 'copilot')} "
                        f"password={e('DB_PASSWORD', '')}")
    toolbox = Toolbox(backend, Bm25Index(load_chunks()))
    if llm_name == "ollama":
        from .llm_ollama import OllamaLLM

        llm = OllamaLLM()
        run = answer(question, llm, toolbox)
        return _print_run(run, None)
    import anthropic

    llm = AnthropicLLM(effort=effort)
    try:
        run = answer(question, llm, toolbox)
    except anthropic.AuthenticationError:
        print("No valid Claude API credentials: set ANTHROPIC_API_KEY.", file=sys.stderr)
        return 2
    except anthropic.RateLimitError:
        print("Rate limited by the Claude API, even after retries. Try again later.",
              file=sys.stderr)
        return 2
    except anthropic.APIStatusError as ex:
        print(f"Claude API error {ex.status_code}: {ex.message}", file=sys.stderr)
        return 2
    except anthropic.APIConnectionError:
        print("Could not reach the Claude API (network).", file=sys.stderr)
        return 2
    return _print_run(run, cost_usd(llm.model, run.usage))


def _print_run(run, cost: float | None) -> int:
    for c in run.tool_calls:
        print(f"  [tool] {c.name} {json.dumps(c.input)}" + ("  -> error" if c.is_error else ""))
    if run.text.strip():
        print("\n" + run.text.strip())
    d = run.diagnosis
    if d is None:
        print(f"\nNo diagnosis (status: {run.status}).")
        return 1
    print(f"\nDiagnosis: {d['machine']} - {d['root_cause']} "
          f"(signal: {d['affected_signal']}, confidence: {d['confidence']})")
    print(d["summary"])
    print("Actions:")
    for i, a in enumerate(d["actions"], 1):
        print(f"  {i}. {a}")
    print("Sources: " + ", ".join(d["citations"]))
    print(f"\n{run.llm_calls} model calls, {len(run.tool_calls)} tool calls, "
          f"{run.seconds:.1f} s" + (f", ${cost:.3f}" if cost is not None else ""))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="plantcopilot", description="PlantPulse maintenance copilot")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("ask", help="ask about the live plant")
    p.add_argument("question")
    p.add_argument("--effort", default="medium", help="Claude only")
    p.add_argument("--llm", choices=("ollama", "claude"), default="ollama",
                   help="ollama: free local model (default); claude: Claude API, costs money")
    sub.add_parser("eval", help="score on labelled scenarios (see evaluate.py --help)",
                   add_help=False)
    sub.add_parser("retrieval-eval", help="score retrieval alone")
    a, rest = ap.parse_known_args()
    if a.cmd == "ask":
        return ask(a.question, a.effort, a.llm)
    if a.cmd == "eval":
        from . import evaluate

        sys.argv = ["plantcopilot eval", *rest]
        evaluate.main()
        return 0
    from . import retrieval_eval

    retrieval_eval.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
