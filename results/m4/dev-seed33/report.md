Test set: 168 h × 3 machines, 863 faults (bearing_wear 233, overheat 222, sensor_dropout 190, stuck_value 218). Chosen on validation: EWMA half-life 1800 s, z > 5.0; Isolation Forest factor 0.95.

| Detector | Precision | Recall (all) | False alarms / machine-day | Chatter | bearing_wear recall · TTD p50 / p90 s | overheat recall · TTD p50 / p90 s | sensor_dropout recall · TTD p50 / p90 s | stuck_value recall · TTD p50 / p90 s |
|---|---|---|---|---|---|---|---|---|
| rules | 100.0% | 47.3% | 0.00 | 1.00 | 0.0% · – / – | 0.0% · – / – | 100.0% · 1.2 / 1.4 | 100.0% · 5.9 / 13.8 |
| ewma | 100.0% | 49.9% | 0.00 | 1.11 | 100.0% · 100.3 / 141.7 | 89.2% · 29.3 / 58.6 | 0.0% · – / – | 0.0% · – / – |
| iforest | 70.9% | 40.9% | 44.97 | 4.95 | 85.8% · 100.9 / 241.1 | 54.1% · 49.7 / 117.3 | 0.0% · – / – | 15.1% · 42.5 / 89.3 |
| rules+ewma | 100.0% | 96.5% | 0.00 | 1.03 | 100.0% · 100.3 / 141.7 | 89.2% · 29.3 / 58.6 | 98.4% · 1.2 / 1.4 | 98.6% · 5.9 / 13.8 |
| rules+iforest | 74.9% | 83.9% | 44.84 | 2.96 | 85.8% · 100.9 / 241.1 | 54.1% · 49.7 / 117.3 | 98.4% · 1.2 / 1.4 | 99.5% · 5.9 / 13.8 |
