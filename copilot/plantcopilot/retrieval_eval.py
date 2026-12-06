"""Score retrieval alone, without the LLM, on labelled queries (eval/retrieval_queries.json).

    python -m plantcopilot.retrieval_eval

* hit@1: the top section is relevant.
* hit@4: some relevant section is in the top 4 (what search_manuals returns).
* recall@4: share of all relevant sections found in the top 4.
* MRR: mean of 1 / rank of the first relevant section.

The queries were written by the same person as the corpus, before running retrieval, and
were not changed afterwards. That makes this an optimistic check of the retriever, not a
benchmark: it catches regressions and shows where lexical matching fails.
"""

from __future__ import annotations

import json
from pathlib import Path

from .retrieval import Bm25Index, load_chunks
from .tools import SEARCH_K

QUERIES = Path(__file__).resolve().parent.parent / "eval" / "retrieval_queries.json"


def evaluate(index: Bm25Index, queries: list[dict], k: int = SEARCH_K) -> dict:
    rows = []
    for q in queries:
        ids = [c.id for c, _ in index.search(q["q"], k)]
        rel = set(q["relevant"])
        first = next((i + 1 for i, cid in enumerate(ids) if cid in rel), None)
        rows.append({"q": q["q"], "top": ids, "first_relevant_rank": first,
                     "recall": len(rel & set(ids)) / len(rel)})
    n = len(rows)
    return {
        "queries": n, "k": k,
        "hit@1": sum(r["first_relevant_rank"] == 1 for r in rows) / n,
        f"hit@{k}": sum(r["first_relevant_rank"] is not None for r in rows) / n,
        f"recall@{k}": sum(r["recall"] for r in rows) / n,
        "mrr": sum(1 / r["first_relevant_rank"] for r in rows if r["first_relevant_rank"]) / n,
        "misses": [r for r in rows if r["first_relevant_rank"] != 1],
    }


def main() -> None:
    res = evaluate(Bm25Index(load_chunks()), json.loads(QUERIES.read_text()))
    print(json.dumps({k: v for k, v in res.items() if k != "misses"}, indent=1))
    for r in res["misses"]:
        print(f"- {r['q']!r}: first relevant at rank {r['first_relevant_rank']}; top {r['top'][:2]}")


if __name__ == "__main__":
    main()
