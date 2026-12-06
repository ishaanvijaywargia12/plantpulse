# First copilot run (dev split, before error analysis)

qwen3:8b via the native Ollama app, seeds 101/102 (now the "dev" split), run on 2026-12-06
before any change was made in response to results. Root-cause accuracy 57% (24/42); the
lookup-table baseline scored 71% on the same scenarios (`../m5-baseline-dev/`).

What the error analysis found:
- On sensor faults the model compared the reading with the normal range and ignored the
  signal-quality fields in the same tool result (longest identical run, bad-quality count),
  so a stuck value at a normal level was called "no fault" or a false alarm.
- "rules flagged X" was read as "X is out of range".

The one change made in response: get_alarms now gives each alarm's reason, derived from what
the detector stored (bad quality / frozen for N samples / deviation of z sigma), as an
operator's alarm list would. These scenarios were then re-run (`../m5-ollama-dev-v2/`) and
fresh held-out scenarios (seeds 201/202) were scored once (`../m5-ollama/`).

This folder's report says "seeds 101/102" implicitly: it predates the --split flag.
