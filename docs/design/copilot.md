# Design note: maintenance copilot (M5)

## Job

When an alarm fires, or an operator has a hunch, answer "what is wrong with this machine
and what should we do?". The answer must:
- rest on the plant's own data, not on the model's general knowledge;
- cite the manual sections it relies on;
- be gradeable by code against ground truth.

```
question ──► agent loop (agent.py) ──► Claude (Messages API, tools)
                 │   ▲
                 ▼   │ tool results (JSON summaries)
             tools.py: get_alarms ─────────► anomalies table   (M4 detectors)
                       query_telemetry ────► telemetry table   (M1-M3 pipeline)
                       search_manuals ─────► BM25 over copilot/corpus/*.md
                       get_maintenance_log ► copilot/corpus/maintenance_log.json
                       submit_diagnosis ───► final answer: enum root cause + citations
```

The same tools run on two backends (`backend.py`): TimescaleDB for live questions
(`make ask`), and in-memory simulated scenarios for the eval. The prompt, tools and loop
are identical in both.

## The loop (`agent.py`), written by hand

Each turn sends the conversation to the model. It ends in one of four ways:
- **Tool calls:** run them all, and send all their results back in one message.
- **`submit_diagnosis`:** check the citations, then stop.
- **Plain text:** remind the model once to submit, then stop as `no_diagnosis`.
- **`max_tokens` or `refusal`:** stop and record why.

There is also a hard limit of 12 turns. The assistant's content, including thinking blocks,
is passed back unchanged.

Why not the SDK's tool runner? The loop is where the engineering decisions are. These are
each a few readable lines here, and would be hooks or callbacks in a runner:
- when to stop;
- what a failed tool returns;
- refusing an ungrounded answer.

**Grounded citations are enforced, not requested.** `submit_diagnosis` is refused if it
cites nothing, or cites an id that `search_manuals` did not return in this conversation. The
model is told which ids are invalid and can fix them. After two refusals the answer is
accepted, so a stubborn model cannot loop forever, and the eval counts its invalid
citations. The eval also reports how often answers were valid on the first try, so the
guard cannot hide a model that cites from memory.

**The final answer is a tool call with an enum.** Root cause is one of `bearing_wear`,
`overheat`, `sensor_dropout`, `stuck_value` or `no_fault`, and the affected signal is one
of the four signals or `none`. The eval grades these exactly, with no LLM judge. The tool
schemas are `strict`, so arguments always match the schema; the tools still check ranges
and turn bad input into an error result the model can correct.

## Tools return summaries, not rows

Thirty minutes of one machine is 3600 samples. `query_telemetry` returns, per signal:
- latest value, mean, standard deviation, min and max;
- the number of bad-quality (NULL) samples;
- the longest run of identical consecutive values;
- a 10-bucket trend of means and maxima;
- the mean and standard deviation of the preceding window.

That is about 2 KB. Each field answers a question a maintenance engineer would ask:
- *Is it missing?* bad-quality samples (dropout).
- *Is it frozen?* longest identical run (stuck sensor).
- *Is it moving?* the trend.
- *Compared with what?* the previous window.

The model can ask for a short window (1–2 minutes) to see recent changes in detail.

## Retrieval (`retrieval.py`)

The corpus is written for this repo, so there are no licence questions: three machine
manuals, an instrumentation guide, a vibration guide and an alarm-response procedure. It is
split into 29 chunks, one per `##` section. A chunk is cited by id, such as
`manual-pump-01#overheating`. Normal operating ranges in the manuals were measured from
the simulator's healthy data, so the manuals agree with the plant.

Ranking is BM25, written by hand (about 40 lines). The reasons:
- A small corpus full of exact terms: machine names, "0xFFFF", "zone D".
- It needs no model or service, so it can be tested and scored offline.
- Anthropic has no embedding endpoint, and adding one would add another vendor.

Retrieval is scored separately (`make retrieval-eval`, 24 labelled queries). The misses are
paraphrases ("running hot" against a section titled "Overheating"), the known weakness of
lexical search. That is where a dense or hybrid retriever would earn its place.

## Evaluation (`scenarios.py`, `evaluate.py`)

**Scenarios come from the simulator.** Each one is:
- 50 minutes of the whole plant (all three machines);
- one injected fault, or none;
- the alarms the deployed M4 detectors raise on that data;
- a "now", after which the fixture hides all data, so the model cannot see the future.

Labels come from the injection. There are 42 scenarios:

| Style | n | What it tests |
|---|---|---|
| alarm | 12 | alarm-list entry (machine, detector, signal, time), asked 60 s after the alarm |
| vague | 12 | "something is up with X": the model must find the alarm |
| early | 12 | a physical fault started, no alarm yet (halfway to the first alarm), neutral question |
| healthy | 6 | the same neutral question, no fault: catches a copilot that finds faults everywhere |

**The baseline finding shaped the eval.** A lookup table from the first alarm to a cause
(`baseline.py`) scored 100% on the alarm and vague scenarios, because the alarm already
says what is wrong. An eval made only of those scenarios could never show that the LLM
diagnoses better. The early scenarios are where reading the telemetry could beat the table.
The table scores 0% on them, because no alarm means "no fault". The healthy controls use
the same words, so a model that answers "fault" to every hunch is caught.

The early scenarios are deliberately hard:
- **Timing:** faults are 15–70 s old and below the detectors' threshold.
- **Bearing wear:** vibration about 1.1× normal, visible mostly in the last trend bucket.
- **Overheat:** a temperature rise of 1–2 °C, the size of a healthy machine's normal wander.

A careful engineer might reasonably answer "nothing conclusive yet, recheck in a few
minutes". The labels still say fault, because the fault is real.

**Metrics** (all computed by code):
- root-cause accuracy, by type and by style;
- affected-signal accuracy;
- citation validity, final and on the first try;
- citation relevance: cites one of the sections describing that fault on that machine;
- tool calls, model calls, tokens, cost and latency per scenario.

**Not measured:**
- whether the recommended actions are good, beyond being grounded in cited sections;
- faults the simulator cannot produce;
- answers on real plant data.

The scenario set is small (42) and comes from the same simulator the manuals describe.

## Protocol and what it found

**Splits:**
- **dev** (seeds 101/102): failures were read and the tools changed.
- **test** (seeds 201/202): generated after the code was frozen, scored once.

**Two changes came from the dev split's error analysis.** Both are generic tool design:
1. `get_alarms` gives each alarm's reason, as an alarm list would: bad quality, frozen for N
   samples, or z sigma from normal. Without it, the 8B model read "rules flagged speed" as
   "speed out of range" and called stuck sensors healthy.
2. The schema defines each root-cause value. With the reasons, the model correctly said
   "frozen reading, instrument fault", then picked `sensor_dropout` as if it meant "any
   sensor fault".

Held-out result for qwen3:8b: 67% root-cause accuracy, against 71% for the lookup table.
- **After an alarm:** 22/24 for the copilot, 24/24 for the table.
- **Healthy:** 6/6 for both.
- **Early:** 0/12 for both.
- **Citations:** 98% of answers cite only retrieved sections.

So on these scenarios the LLM's value is the grounded explanation, actions and citations,
not a better root cause. Neither the model nor the table sees a fault the detectors have
not yet seen. Full table: RESULTS.md, M5.

## Two LLM backends, one loop

The loop needs one method, `create(system, tools, messages)`, which returns content blocks,
a stop reason and token usage. Two classes provide it:

| | `llm_ollama.py` (default) | `llm.py` |
|---|---|---|
| Model | `qwen3:8b`, open weights (Apache-2.0), 4-bit, ~5.2 GB | `claude-opus-5-5` |
| Runs | the native Ollama app on this Mac (GPU); free, offline | Claude API; billed per token |
| Tool schemas | not enforced: `validate_args` turns bad arguments into error results | `strict`: enforced by the API |
| Context | 16k tokens (`num_ctx`); the eval records the largest prompt | 1M |

**Why local by default.** Running the scored eval costs nothing, and no plant data leaves the
machine, which matters to a real plant. Ollama runs natively rather than in Docker: Docker
on macOS has no GPU, and the model does not fit in Docker's memory alongside other
containers. The container reaches the app at `host.docker.internal:11434`.

**The adapter** translates the loop's history into Ollama's chat format on every call
(assistant `tool_calls`, `role: tool` results) and translates the reply back into blocks.
The agent loop, tools and eval are therefore the same code for both models.

**Thinking** is on: Qwen3 reasons before answering. Earlier turns' reasoning is not sent
back; the model's chat template drops it.

## Claude settings (`llm.py`)

- **Model:** `claude-opus-5-5`; `COPILOT_MODEL` overrides it.
- **Thinking:** adaptive. It is always on for this model, and `effort` (default medium) sets
  how much it thinks.
- **Prompt caching:** automatic. The system prompt and tools are fixed, and the system
  prompt contains no timestamp ("now" is in the tool results), so every turn after the
  first reads the prefix from cache.
- **Refusal fallback:** the server-side fallback (beta) is on, and the model that answered
  each call is recorded.

## Safety and credentials

- **The database role is read-only.** The copilot connects as `copilot`, with SELECT on
  `telemetry` and `anomalies`, `default_transaction_read_only = on`, and a 10 s statement
  timeout. A misused tool cannot write; this was checked by trying a DELETE, which failed
  with `ReadOnlySqlTransaction`.
- **There is no free-form query tool.** Tools take enums and bounded integers; the model
  never writes SQL.
- **Tool results are data.** The corpus is this repo's own text, and telemetry is numbers.
  Nothing a tool returns is treated as an instruction to the loop. Only the model's tool
  calls act, and only through the five tools.
- **Credentials:** the API key is read from `ANTHROPIC_API_KEY` at run time (from the shell
  or the git-ignored `.env`). It is never written into an image, a log or a result file.

## Known limits

- The corpus is small and was written alongside the simulator. Real manuals are longer,
  inconsistent and PDF-shaped, and retrieval would need chunking by layout, plus hybrid
  ranking.
- One question, one answer: there is no conversation memory across questions.
- Cost and latency are those of a frontier model with thinking. For the alarm and vague
  styles, a lookup table is as accurate; the copilot's value there is the explanation,
  actions and citations, not the root cause.
