# Decision log

Format: date, decision, reason.

- Day 1: Scope limited to what proves the claim; forecasting, multi-farm analytics and escalation are deferred because the project sheet does not require them.
- Day 1: Three label classes (true anomaly, sensor fault, tricky normal) so false-alarm claims are measurable.
- Stage 7: Detectors use a pond-specific threshold (99.5th percentile of training scores) and robust trimming (drop top 5% of training scores, refit). Check on 11%-contaminated synthetic data: untrimmed Isolation Forest caught 2/20 new abnormal rows, trim 0.05 caught 6/20, trim 0.10 caught 13/20, no false flags. The autoencoder caught more with trimming but also flagged more normal rows (2 to 14 of 100), so it relies on the gate and verification layers.