# Copilot eval: ollama (qwen3:8b, local, thinking on)

42 scenarios; status {'ok': 41, 'no_diagnosis': 1}

| Metric | Value |
|---|---|
| Root-cause accuracy | 57% (24/42) |
| Affected-signal accuracy | 76% (32/42) |
| Citations valid (final) | 98% (41/42) |
| Citations valid on first try | 90% (38/42) |
| Cites an expected section | 71% (30/42) |
| Tool calls per scenario (mean / p50 / max) | 3.1 / 3 / 4 |
| Model calls per scenario (mean) | 3.5 |
| Seconds per scenario (p50 / p90) | 80.69 / 101.42 |
| Total cost (USD) | 0 |

| Root cause | Accuracy |
|---|---|
| bearing_wear | 50% (6/12) |
| overheat | 42% (5/12) |
| sensor_dropout | 83% (5/6) |
| stuck_value | 33% (2/6) |
| no_fault | 100% (6/6) |

| Question style | Accuracy |
|---|---|
| alarm | 58% (7/12) |
| vague | 92% (11/12) |
| early | 0% (0/12) |
| healthy | 100% (6/6) |

Misdiagnoses:

- `101-pump-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `101-pump-01-overheat-early`: expected overheat, got no_fault (status ok)
- `101-pump-01-stuck_value`: expected stuck_value, got no_fault (status ok)
- `101-motor-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `101-motor-01-overheat`: expected overheat, got bearing_wear (status ok)
- `101-motor-01-overheat-early`: expected overheat, got no_fault (status ok)
- `101-motor-01-stuck_value`: expected stuck_value, got no_fault (status ok)
- `101-conveyor-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `101-conveyor-01-overheat-early`: expected overheat, got no_fault (status ok)
- `101-conveyor-01-sensor_dropout`: expected sensor_dropout, got no_fault (status ok)
- `101-conveyor-01-stuck_value`: expected stuck_value, got bearing_wear (status ok)
- `102-pump-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `102-pump-01-overheat-early`: expected overheat, got no_fault (status ok)
- `102-motor-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `102-motor-01-overheat-early`: expected overheat, got no_fault (status ok)
- `102-conveyor-01-bearing_wear-early`: expected bearing_wear, got no_fault (status ok)
- `102-conveyor-01-overheat-early`: expected overheat, got None (status no_diagnosis)
- `102-conveyor-01-stuck_value`: expected stuck_value, got no_fault (status ok)
