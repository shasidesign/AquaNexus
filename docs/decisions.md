# Decision log

Format: date, decision, reason.

- Day 1: Scope limited to what proves the claim; forecasting, multi-farm analytics and escalation are deferred because the project sheet does not require them.
- Day 1: Three label classes (true anomaly, sensor fault, tricky normal) so false-alarm claims are measurable.
- Stage 7: Detectors use a pond-specific threshold (99.5th percentile of training scores) and robust trimming (drop top 5% of training scores, refit). Check on 11%-contaminated synthetic data: untrimmed Isolation Forest caught 2/20 new abnormal rows, trim 0.05 caught 6/20, trim 0.10 caught 13/20, no false flags. The autoencoder caught more with trimming but also flagged more normal rows (2 to 14 of 100), so it relies on the gate and verification layers.
- Stage 8: Verification chain = fault filter, 3-of-4 persistence, critical override (DO < 2.0 mg/L), merge gaps under 2 h. On the fixed-threshold flags (seed 0, 6 ponds, last 21 days) it cut false alarms 110 to 88 with recall 0.96 unchanged and 0 missed critical. Modest alone; the main gain must come from calibrated detection.
- Stage 9: PondEngine = calibrator, detector, harm-direction gate (2.5 sigma; low oxygen and high ammonia matter, high oxygen does not), verification. Operator false-alarm feedback absorbs readings into the baseline and raises the gate by 0.25 (cap 4.0). Check on one clean pond (seed 11): 0 alerts on normal days, oxygen crash caught 30 min after onset and explained as oxygen 5.5 sigma below normal, oxygen-too-high ignored.