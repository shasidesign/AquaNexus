# Evaluation protocol

Question: does the false-alarm rate fall as the system sees more of a pond's history, without missed critical events?

1. Simulate N ponds for D days. Each pond has its own normal.
2. Hold out the final 21 days as the test window.
3. Calibrate each pond on its first H days (H = 1, 3, 7, 14, 30). Same test window for every H.
4. Compare: fixed thresholds, raw detector, calibrated detector, calibrated detector with verification.
5. Metrics are event-level: event recall, alert precision, false alarms per pond-week, missed critical events, detection delay.
6. Average over seeds. Develop on seeds 0 to 2. Report on fresh seeds.
7. Never change the simulator or thresholds to improve a plot. If something looks wrong, find the cause and write it in decisions.md.
8. Report simulated and real-data results in separate tables.

## Current reproducible rerun (2026-12-18)

The current implementation was measured on SIMULATED data with 3 fixed seeds
(2026, 2027, 2028), 4 ponds per seed, 45 days, a shared final 21-day test
window, and 1/3/7/14 days of calibration. Reproduce it from `ml` with:

```powershell
$outDir = Join-Path $env:TEMP 'aqn-level2-synthetic-evaluation'
python .\run_level2_evaluation.py --seeds 2026 2027 2028 --ponds 4 --days 45 --histories 1 3 7 14 --test-days 21 --out $outDir
```

The run compared fixed thresholds,
calibrated Isolation Forest plus verification, and calibrated autoencoder
plus verification. Values below are means over the three seed runs:

| History | Method | Event recall | Alert precision | False alarms / pond-week | Missed critical DO | Mean delay (min) | Median delay (min) |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 day | Fixed thresholds | 0.827 | 0.161 | 8.866 | 0.0 | 50.474 | 10.0 |
| 1 day | Calibrated IF | 0.653 | 0.738 | 0.500 | 0.0 | 80.577 | 65.0 |
| 1 day | Calibrated AE | 0.811 | 0.598 | 1.084 | 0.0 | 80.753 | 70.0 |
| 3 days | Fixed thresholds | 0.827 | 0.161 | 8.866 | 0.0 | 50.474 | 10.0 |
| 3 days | Calibrated IF | 0.705 | 0.833 | 0.250 | 0.0 | 86.442 | 70.0 |
| 3 days | Calibrated AE | 0.947 | 0.840 | 0.306 | 0.0 | 84.132 | 72.5 |
| 7 days | Fixed thresholds | 0.827 | 0.161 | 8.866 | 0.0 | 50.474 | 10.0 |
| 7 days | Calibrated IF | 0.728 | 0.873 | 0.195 | 0.0 | 70.652 | 65.0 |
| 7 days | Calibrated AE | 0.963 | 0.818 | 0.389 | 0.0 | 71.612 | 70.0 |
| 14 days | Fixed thresholds | 0.827 | 0.161 | 8.866 | 0.0 | 50.474 | 10.0 |
| 14 days | Calibrated IF | 0.748 | 0.787 | 0.361 | 0.0 | 88.854 | 62.5 |
| 14 days | Calibrated AE | 0.955 | 0.769 | 0.500 | 0.0 | 62.677 | 60.0 |

At 14 days, calibrated AE + verification met all four stated synthetic targets
in this run: recall >=0.90, at least 5x fewer false alarms, zero missed
critical DO events, and median delay of 60 minutes (exactly the limit). The
62.677-minute value is the **mean**, not the target metric. Mean exceeds median
because some detected events have a longer delay tail. Each seed's median was
60 minutes; the pooled comparison is therefore at the limit, not comfortably
under it. The simulator ramps events over part of their duration and the
engine requires 3-of-4 persistence, which is consistent with delayed detection
on gradual events; the available aggregate output does not attribute the long
tail to a specific anomaly type. These results are synthetic, not field
performance. Raw metrics, summary CSV, run config and optional chart are
written to the selected output directory.
