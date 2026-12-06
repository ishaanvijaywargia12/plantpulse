"""Retrieval over the plant's manuals: section chunks ranked with BM25, written by hand.

Why BM25 and not embeddings:
* The corpus is small (a few dozen sections) and full of exact terms that matter: machine
  names ("pump-01"), signal names, "0xFFFF", "zone D". Lexical matching finds those exactly.
* It needs no model, no API key and no index service, so retrieval can be unit-tested and
  scored offline (eval/retrieval_queries.json) independently of the LLM.
* Anthropic's API has no embedding endpoint, so embeddings would add another vendor and
  another moving part. If the retrieval eval showed lexical misses (synonyms, paraphrases),
  that is when a dense retriever would be worth adding.

Chunking: one chunk per `## ` section of each markdown file. Sections were written to be
self-contained, so a chunk is a natural unit to cite. The chunk id is "<file>#<section-slug>",
e.g. "manual-pump-01#overheating"; the copilot cites these ids.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

CORPUS_DIR = Path(__file__).resolve().parent.parent / "corpus"

STOPWORDS = frozenset("""a an and are as at be by for from has have how if in into is it its
of on or so that the their then there these this to too was what when where which while who
why will with without not no do does can than should""".split())


@dataclass(frozen=True)
class Chunk:
    id: str
    doc_title: str
    section: str
    text: str


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def tokenize(text: str) -> list[str]:
    """Lower-case words. A hyphenated name ("pump-01") is kept whole and also split, so both
    "pump-01" and "pump" match. A trailing plural "s" is dropped (bearings -> bearing)."""
    out: list[str] = []
    for word in re.findall(r"[a-z0-9]+(?:[-.][a-z0-9]+)*", text.lower()):
        parts = [word] + (re.split(r"[-.]", word) if ("-" in word or "." in word) else [])
        for t in parts:
            if t in STOPWORDS or len(t) < 2:
                continue
            if len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
                t = t[:-1]
            out.append(t)
    return out


def load_chunks(corpus_dir: Path = CORPUS_DIR) -> list[Chunk]:
    chunks: list[Chunk] = []
    for path in sorted(corpus_dir.glob("*.md")):
        title, section, lines = path.stem, None, []

        def flush() -> None:
            if section is not None and any(l.strip() for l in lines):
                chunks.append(Chunk(f"{path.stem}#{slug(section)}", title, section,
                                    "\n".join(lines).strip()))

        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
            elif line.startswith("## "):
                flush()
                section, lines = line[3:].strip(), []
            elif section is not None:
                lines.append(line)
        flush()
    return chunks


class Bm25Index:
    """Okapi BM25 (k1=1.5, b=0.75). The document title and section heading are indexed
    with the body, and counted twice: a heading says what a section is about."""

    def __init__(self, chunks: list[Chunk], k1: float = 1.5, b: float = 0.75) -> None:
        self.chunks = chunks
        self.k1, self.b = k1, b
        self.tf: list[Counter] = []
        for c in chunks:
            head = tokenize(f"{c.doc_title} {c.section}")
            self.tf.append(Counter(head * 2 + tokenize(c.text)))
        self.len = [sum(tf.values()) for tf in self.tf]
        self.avg_len = sum(self.len) / max(1, len(self.len))
        df = Counter(t for tf in self.tf for t in tf)
        n = len(chunks)
        # The "+1" form of IDF never goes negative, even for terms in most chunks.
        self.idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}

    def search(self, query: str, k: int = 4) -> list[tuple[Chunk, float]]:
        terms = tokenize(query)
        scored = []
        for i, tf in enumerate(self.tf):
            s = 0.0
            norm = self.k1 * (1 - self.b + self.b * self.len[i] / self.avg_len)
            for t in terms:
                f = tf.get(t, 0)
                if f:
                    s += self.idf[t] * f * (self.k1 + 1) / (f + norm)
            if s > 0:
                scored.append((s, i))
        scored.sort(key=lambda x: (-x[0], x[1]))  # ties broken by corpus order: deterministic
        return [(self.chunks[i], s) for s, i in scored[:k]]
