# Real-Farm Pilot Plan

## Objectives
Validate AquaNexus under real aquaculture pond conditions separately from synthetic or public benchmark (`IoTpond*.csv`) results.

## Pilot Protocol
1. **Onboarding (Day 0)**: Create pilot org/farm/pond, provision gateway (`POST /devices`), register probes (`POST /sensors`), record reference calibration (`POST /sensors/{id}/calibrations`).
2. **Baseline Collection (Days 1–14)**: Stream 15-minute `is_simulated=false` readings; track missing-data rate, sensor uptime, telemetry latency, and reference-instrument drift checks (Day 1, Day 7, Day 14).
3. **Operational Evaluation (Days 15–30)**: Measure forecast MAE/RMSE/coverage on chronological splits, record operator-labelled true vs. false alerts, verify critical DO override latency, and gather operator feedback on recommendations and notification usefulness.
4. **Resilience Drill**: Simulate a 30–60 min WAN disconnect and gateway reboot; verify `SQLiteOutbox` drain with zero duplicate alerts.
5. **Sign-off**: Report actual measured pilot metrics; keep public/synthetic benchmarks strictly separate.
