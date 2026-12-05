Development run on the first test split (seed 33), before two fixes. Kept as a record, not
as the reported result: this split was then used to diagnose problems, so it is no longer
unseen data. Final numbers are on a fresh test split (seed 44) in `results/m4/report.md`.

Fixed after this run (details in RESULTS.md, M4):
1. Combining detectors merged alarms on the same signal, so a "bad sensor" alarm inside an
   open "value high" alarm was lost (3 dropouts, 3 stuck values). Detectors are now
   combined as a plain union.
2. EWMA variance creep: the minutes-long thermal tail after a fault fell under the threshold,
   was learned as normal, and inflated the variance until motor-01's overheats (+17–22 °C)
   scored only z 3.1–4.7 and were missed (all 9 genuine misses). The baseline now does not
   learn for 900 s after the last anomalous sample. (Clipping deviations at ±3 sd was tried
   first and did not help.)
