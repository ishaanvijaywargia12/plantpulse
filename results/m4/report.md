Test set: 168 h × 3 machines, 941 faults (bearing_wear 223, overheat 231, sensor_dropout 258, stuck_value 229). Chosen on validation: EWMA half-life 1800 s, z > 6.0; Isolation Forest factor 0.95.

| Detector | Precision | Recall (all) | False alarms / machine-day | Chatter | bearing_wear recall · TTD p50 / p90 s | overheat recall · TTD p50 / p90 s | sensor_dropout recall · TTD p50 / p90 s | stuck_value recall · TTD p50 / p90 s |
|---|---|---|---|---|---|---|---|---|
| rules | 100.0% | 51.6% | 0.00 | 1.00 | 0.0% · – / – | 0.0% · – / – | 100.0% · 1.2 / 1.4 | 99.6% · 5.8 / 13.7 |
| ewma | 100.0% | 47.2% | 0.00 | 1.17 | 100.0% · 111.8 / 159.1 | 95.7% · 24.7 / 45.3 | 0.0% · – / – | 0.0% · – / – |
| limit | 100.0% | 23.7% | 0.00 | 1.00 | 100.0% · 228.9 / 288.9 | 0.0% · – / – | 0.0% · – / – | 0.0% · – / – |
| iforest | 72.2% | 38.5% | 46.02 | 5.26 | 86.1% · 83.8 / 229.0 | 59.3% · 56.0 / 162.7 | 0.0% · – / – | 14.4% · 23.5 / 70.0 |
| rules+ewma+limit | 100.0% | 98.8% | 0.00 | 1.32 | 100.0% · 111.8 / 159.1 | 95.7% · 24.7 / 45.3 | 100.0% · 1.2 / 1.4 | 99.6% · 5.8 / 13.7 |
| rules+iforest | 76.6% | 86.6% | 46.02 | 2.93 | 86.1% · 83.8 / 229.0 | 59.3% · 56.0 / 162.7 | 100.0% · 1.2 / 1.4 | 99.6% · 5.8 / 13.6 |

Bearing wear by how long it takes to reach 4x vibration: faults detected before that point, and the vibration (times healthy) when the alarm was raised.

| Wear spread over | EWMA alone | Limit alone | Either (deployed) |
|---|---|---|---|
| 0.5 h | 0/9 | 9/9 · 2.0-2.1x | 9/9 · 2.0-2.1x |
| 1 h | 0/9 | 9/9 · 1.9-2.0x | 9/9 · 1.9-2.0x |
| 3 h | 0/9 | 9/9 · 1.9-2.0x | 9/9 · 1.9-2.0x |
| 6 h | 0/9 | 9/9 · 1.9-2.0x | 9/9 · 1.9-2.0x |
| 24 h | 0/9 | 9/9 · 1.9-2.0x | 9/9 · 1.9-2.0x |
