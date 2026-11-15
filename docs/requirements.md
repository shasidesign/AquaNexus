# AquaSentinel AI: Requirements

## Problem
Fish ponds crash when water quality drops unnoticed. Fixed-threshold alerts fire on normal daily swings, so staff ignore them.

## Claim to prove
Compared with fixed-threshold alerts, a self-calibrating, water-quality-specific method gives fewer false alarms as it sees more of a pond's data, without missing critical events.

## Users
- Admin: creates farms, ponds and accounts; retrains models.
- Operator: receives alerts; acknowledges, resolves, or marks a false alarm.

## In scope
Data ingestion, validation, per-pond learning, anomaly detection, false-alarm verification, alerts with reasons, operator feedback loop, roles, audit log, mobile app, containers, CI/CD, cloud deployment.

## Out of scope (not in the project sheet)
Forecasting, multi-farm analytics, escalation workflows.

## Data contract
| Channel | Unit | Valid range | Notes |
|---|---|---|---|
| temperature | C | 0 to 50 | sampled every 15 minutes |
| dissolved_oxygen | mg/L | 0 to 25 | the critical channel |
| ph | none | 0 to 14 | |
| ammonia_tan | mg/L | 0 to 20 | total ammonia nitrogen |

Every row has a timestamp (UTC), a pond id, and an is_simulated flag. Simulated data is always labelled.

## Label classes
1. True anomaly: must raise a WATER alert.
2. Sensor fault (missing, impossible, stuck, spike, drift): must raise a SENSOR alert, never a water alert.
3. Tricky normal (daily cycles, feeding bumps, aerator steps, cloudy days): must not alert.

## Success targets (measured on the held-out test window)
| Metric | Target |
|---|---|
| False alarms per pond-week | at least 5x lower than fixed thresholds |
| Event recall | at least 0.90 |
| Missed critical events (oxygen crash, compound) | 0 after 14 days of history |
| Median detection delay | 60 minutes or less |
| Duplicate alerts | repeated flags merge into one alert |

Targets are goals, not results. Real data may miss them; report what you measure.

## Rules
- Every claim in the README must trace to a number from the evaluation harness.
- Simulated and real-data results are reported separately.
- Keep a critical safety rule: dissolved oxygen below 2.0 mg/L always alerts immediately.