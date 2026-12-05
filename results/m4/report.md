Test set: 168 h × 3 machines, 904 faults (bearing_wear 239, overheat 222, sensor_dropout 214, stuck_value 229). Chosen on validation: EWMA half-life 1800 s, z > 6.0; Isolation Forest factor 0.95.

| Detector | Precision | Recall (all) | False alarms / machine-day | Chatter | bearing_wear recall · TTD p50 / p90 s | overheat recall · TTD p50 / p90 s | sensor_dropout recall · TTD p50 / p90 s | stuck_value recall · TTD p50 / p90 s |
|---|---|---|---|---|---|---|---|---|
| rules | 100.0% | 49.0% | 0.00 | 1.00 | 0.0% · – / – | 0.0% · – / – | 100.0% · 1.2 / 1.4 | 100.0% · 5.8 / 13.7 |
| ewma | 100.0% | 49.2% | 0.00 | 1.14 | 100.0% · 107.1 / 150.2 | 92.8% · 25.2 / 44.1 | 0.0% · – / – | 0.0% · – / – |
| iforest | 69.6% | 39.7% | 48.37 | 4.87 | 81.2% · 87.8 / 247.6 | 55.0% · 45.7 / 140.6 | 0.0% · – / – | 18.8% · 36.7 / 80.4 |
| rules+ewma | 100.0% | 98.2% | 0.00 | 1.07 | 100.0% · 107.1 / 150.2 | 92.8% · 25.2 / 44.1 | 100.0% · 1.2 / 1.4 | 100.0% · 5.8 / 13.7 |
| rules+iforest | 74.1% | 84.0% | 48.37 | 2.89 | 81.2% · 87.8 / 247.6 | 55.0% · 45.7 / 140.6 | 100.0% · 1.2 / 1.4 | 100.0% · 5.8 / 13.7 |
