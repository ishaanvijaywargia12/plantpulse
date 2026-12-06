# Copilot eval: ollama (qwen3:8b, local, thinking on), dev split

42 scenarios; status {'ok': 40, 'no_diagnosis': 2}

| Metric | Value |
|---|---|
| Root-cause accuracy | 57% (24/42) |
| Affected-signal accuracy | 74% (31/42) |
| Citations valid (final) | 95% (40/42) |
| Citations valid on first try | 90% (38/42) |
| Cites an expected section | 64% (27/42) |
| Tool calls per scenario (mean / p50 / max) | 3.1 / 3 / 4 |
| Model calls per scenario (mean) | 3.6 |
| Seconds per scenario (p50 / p90) | 64.21 / 91.87 |
| Total cost (USD) | 0 |

| Root cause | Accuracy |
|---|---|
| bearing_wear | 50% (6/12) |
| overheat | 50% (6/12) |
| sensor_dropout | 100% (6/6) |
| stuck_value | 17% (1/6) |
| no_fault | 83% (5/6) |

| Question style | Accuracy |
|---|---|
| alarm | 75% (9/12) |
| vague | 83% (10/12) |
| early | 0% (0/12) |
| healthy | 83% (5/6) |

Misdiagnoses:

- `101-pump-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `101-pump-01-overheat-early`: expected overheat, got no_fault (status ok)
- `101-pump-01-stuck_value`: expected stuck_value, got sensor_dropout (status ok)
- `101-motor-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `101-motor-01-overheat-early`: expected overheat, got no_fault (status ok)
- `101-motor-01-stuck_value`: expected stuck_value, got sensor_dropout (status ok)
- `101-motor-01-no_fault`: expected no_fault, got None (status no_diagnosis)
- `101-conveyor-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `101-conveyor-01-overheat-early`: expected overheat, got no_fault (status ok)
- `101-conveyor-01-stuck_value`: expected stuck_value, got sensor_dropout (status ok)
- `102-pump-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `102-pump-01-overheat-early`: expected overheat, got no_fault (status ok)
- `102-pump-01-stuck_value`: expected stuck_value, got sensor_dropout (status ok)
- `102-motor-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `102-motor-01-overheat-early`: expected overheat, got no_fault (status ok)
- `102-motor-01-stuck_value`: expected stuck_value, got sensor_dropout (status ok)
- `102-conveyor-01-bearing_wear-early`: expected bearing_wear, got None (status no_diagnosis)
- `102-conveyor-01-overheat-early`: expected overheat, got no_fault (status ok)
