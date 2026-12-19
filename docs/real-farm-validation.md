# Real-Farm Validation Protocol

1. Provision dedicated org, farm, pond (`species`, `life_stage`, `operational_priority`), gateway (`POST /devices`), and sensor channels (`POST /sensors`).
2. Record initial calibration against handheld reference instruments (`POST /sensors/{id}/calibrations`).
3. Collect at least 14 days of chronological 15-minute readings (`is_simulated=false`).
4. Measure and record: missing-data rate, sensor uptime, telemetry latency, reference-instrument error, forecast MAE/RMSE/coverage, anomaly precision/recall (with operator-labelled ground truth), critical DO alert latency, and false positives.
5. Verify operator feedback loop (acknowledge, resolve, false-alarm) and audit trail.
6. **Current status**: Public benchmark CSV (`IoTpond1.csv`, Udanor et al. 2022) replayed and verified in isolation; **live farm field validation is NOT VERIFIED**.
