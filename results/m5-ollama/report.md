# Copilot eval: ollama (qwen3:8b, local, thinking on), test split

42 scenarios; status {'ok': 41, 'no_diagnosis': 1}

| Metric | Value |
|---|---|
| Root-cause accuracy | 67% (28/42) |
| Affected-signal accuracy | 71% (30/42) |
| Citations valid (final) | 98% (41/42) |
| Citations valid on first try | 90% (38/42) |
| Cites an expected section | 64% (27/42) |
| Tool calls per scenario (mean / p50 / max) | 3.2 / 3 / 4 |
| Model calls per scenario (mean) | 3.9 |
| Seconds per scenario (p50 / p90) | 71.55 / 120.42 |
| Total cost (USD) | 0 |

| Root cause | Accuracy |
|---|---|
| bearing_wear | 50% (6/12) |
| overheat | 42% (5/12) |
| sensor_dropout | 100% (6/6) |
| stuck_value | 83% (5/6) |
| no_fault | 100% (6/6) |

| Question style | Accuracy |
|---|---|
| alarm | 92% (11/12) |
| vague | 92% (11/12) |
| early | 0% (0/12) |
| healthy | 100% (6/6) |

Misdiagnoses:

- `201-pump-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `201-pump-01-overheat-early`: expected overheat, got no_fault (status ok)
- `201-pump-01-stuck_value`: expected stuck_value, got sensor_dropout (status ok)
- `201-motor-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `201-motor-01-overheat-early`: expected overheat, got None (status no_diagnosis)
- `201-conveyor-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `201-conveyor-01-overheat-early`: expected overheat, got no_fault (status ok)
- `202-pump-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `202-pump-01-overheat-early`: expected overheat, got no_fault (status ok)
- `202-motor-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `202-motor-01-overheat`: expected overheat, got sensor_dropout (status ok)
- `202-motor-01-overheat-early`: expected overheat, got no_fault (status ok)
- `202-conveyor-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `202-conveyor-01-overheat-early`: expected overheat, got no_fault (status ok)
