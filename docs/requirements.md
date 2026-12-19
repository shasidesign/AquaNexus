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

## Original project-sheet scope

The original Level 1 sheet did not require forecasting, multi-farm analytics or
escalation workflows. The repository has since added forecasting, tenant
scoped pond risk, sensor health and alert orchestration as separately
documented services. Their existence does not make their thresholds or
predictions biologically validated.

## Data contract
| Channel | Unit | Valid range | Notes |
|---|---|---|---|
| temperature | C | 0 to 50 | sampled every 15 minutes |
| dissolved_oxygen | mg/L | 0 to 25 | the critical channel |
| ph | none | 0 to 14 | |
| ammonia_tan | mg/L | 0 to 20 | total ammonia nitrogen |

Backend readings have a timestamp (normalized to UTC), a pond id, and an
`is_simulated` flag. Simulated data is labelled. The legacy reading contract
stores one pond-level value per channel and timestamp; it does not identify
which physical sensor supplied that value.

## Label classes
1. True anomaly: must raise a WATER alert.
2. Sensor fault (missing, impossible, stuck, spike, drift): must raise a SENSOR alert, never a water alert where the quality evidence can distinguish it.
3. Tricky normal (daily cycles, feeding bumps, aerator steps, cloudy days): must not alert.

## Success targets (measured on the held-out test window)
| Metric | Target |
|---|---|
| False alarms per pond-week | at least 5x lower than fixed thresholds |
| Event recall | at least 0.90 |
| Missed critical DO events (observed DO below the configured floor) | 0 after 14 days of history |
| Median detection delay | 60 minutes or less |
| Duplicate alerts | repeated flags merge into one alert |

Targets are goals, not results. Real data may miss them; report what you measure.

## Rules
- Every claim in the README must trace to a number from the evaluation harness.
- Simulated and real-data results are reported separately.
- Keep an independent critical safety rule: valid dissolved oxygen below
  `CRITICAL_DO_MG_L` alerts immediately. The default is 2.0 mg/L; the setting is
  validated in the physical range and documented in `.env.example`. Missing or
  invalid DO is unknown and must be surfaced as a sensor/data-quality issue.

## Current measured status

The implementation and latest reproducible evaluation are summarized in
[`level2-intelligence.md`](level2-intelligence.md) and
[`real-data.md`](real-data.md). Targets above remain goals. The reported
simulator and real-background injected-event metrics are measured evidence,
not farm validation; do not infer that current performance meets every goal.
