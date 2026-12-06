# Copilot eval: baseline (lookup table, no LLM), test split

42 scenarios; status {'ok': 42}

| Metric | Value |
|---|---|
| Root-cause accuracy | 71% (30/42) |
| Affected-signal accuracy | 71% (30/42) |
| Citations valid (final) | 0% (0/42) |
| Citations valid on first try | 0% (0/42) |
| Cites an expected section | 0% (0/42) |
| Tool calls per scenario (mean / p50 / max) | 1.3 / 1 / 2 |
| Model calls per scenario (mean) | 0.0 |
| Seconds per scenario (p50 / p90) | 0.0 / 0.03 |
| Total cost (USD) | 0 |

| Root cause | Accuracy |
|---|---|
| bearing_wear | 50% (6/12) |
| overheat | 50% (6/12) |
| sensor_dropout | 100% (6/6) |
| stuck_value | 100% (6/6) |
| no_fault | 100% (6/6) |

| Question style | Accuracy |
|---|---|
| alarm | 100% (12/12) |
| vague | 100% (12/12) |
| early | 0% (0/12) |
| healthy | 100% (6/6) |

Misdiagnoses:

- `201-pump-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `201-pump-01-overheat-early`: expected overheat, got no_fault (status ok)
- `201-motor-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `201-motor-01-overheat-early`: expected overheat, got no_fault (status ok)
- `201-conveyor-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `201-conveyor-01-overheat-early`: expected overheat, got no_fault (status ok)
- `202-pump-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `202-pump-01-overheat-early`: expected overheat, got no_fault (status ok)
- `202-motor-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `202-motor-01-overheat-early`: expected overheat, got no_fault (status ok)
- `202-conveyor-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `202-conveyor-01-overheat-early`: expected overheat, got no_fault (status ok)
