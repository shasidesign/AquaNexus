# Predictive water-quality forecasts

## Architecture

The forecast worker reads bounded history for one organization-owned pond at a time. It loads existing `readings` without modifying them, joins the pond to its farm for the tenant check, filters a single stored field (`ammonia` maps to `ammonia_tan`), trains one model per parameter/horizon, and records predictions against the latest valid timestamp. The 1 h, 6 h, and 24 h horizons are configurable; a horizon is withheld when it is less than twice the inferred cadence.

The worker runs separately from FastAPI and does not train during HTTP requests. Training jobs are durable, uniquely limited to one active job per pond, leased to a single worker, retried with capped exponential delay, and bounded by batch size. PostgreSQL uses row locks/`SKIP LOCKED`; SQLite uses writer coordination for tests. Each pond failure is isolated. Model promotion locks the pond, retires the prior active revision only after a new candidate qualifies, and keeps the old active model when training fails.

## Historical data and quality

Extraction defaults to the latest 30 days and 50,000 stored rows. It is tenant-scoped, timestamp-normalized to UTC, chronologically ordered, and duplicate timestamps retain the last row. Missing, non-finite, non-`ok`, and out-of-physical-range values are dropped for the parameter being modeled. Sensor-health event intervals are excluded from supervised training and appear in the forecast's quality evidence. Fault-suspected, maintenance, retired, or actively physically faulty channels do not produce a forecast; due, overdue, or failed calibration also withholds a forecast. These checks consider all matching channels because `readings` has no sensor foreign key and cannot identify which probe supplied a pond-level value. Stale or degraded channels return explicit `stale_data` or `sensor_unhealthy` states.

The pipeline does not resample or forward-fill values. It preserves irregular valid observations, estimates the cadence as the median normal positive gap (discarding gaps above four times that median), reports temporal coverage, and requires observed targets within half a cadence of each requested horizon. This avoids creating synthetic training labels across gaps. Raw measurements remain unchanged.

## Features and leakage controls

Feature logic is versioned as `aqn-water-features-v2`. Each forecast origin uses only measurements available at that timestamp: lags 1/2/4, rolling mean/median/standard deviation over 4 and 12 observations, 12-observation range, timestamp-aware linear trend, daily sine/cosine terms, weekly sine/cosine terms only after two weeks of history, last-gap-to-cadence ratio, and observed rolling coverage. Target labels are paired only after the forecast horizon. The first 55% is used for expanding-window model selection, the next 20% supplies calibration candidates, 5% is reserved before the final period, and the final 20% is never used for selection or interval calibration. Validation and calibration origins are separated from their next evaluation origin by at least the forecast horizon; all training and calibration target labels end no later than the first evaluation origin.

## Models and qualification

Each parameter/horizon evaluates persistence and, where at least three days of daily samples support alignment, a 24-hour seasonal-naive baseline. Standardized Ridge is the only learned candidate. Expanding-window backtests use at least three chronological folds and a horizon-sized temporal gap. Ridge is promoted only when its mean validation MAE improves on the selected baseline by the configured minimum (default 5%). Otherwise the selected baseline is promoted. Insufficient training data or too few valid folds produces `insufficient_data`/`validation_failed` metadata and no successful model artifact. The independent final period records MAE, RMSE, normalized MAE, baseline MAE, sample count, and interval coverage.

Intervals use split-conformal absolute residuals from a temporal calibration block immediately before the independent final test block. The default interval level is 90%. Calibration sample count, radius, and observed final-test coverage are stored. By default, forecasts with held-out interval coverage below 75% are returned as `validation_failed`, with the point estimate and evidence retained for inspection but never labeled successful. Intervals describe prediction error calibration; they are not a probability that the pond is safe. Predictions and intervals are not clipped to physical measurement bounds; out-of-domain values are explicitly flagged.

## Artifacts and database

Model artifacts contain JSON numbers and strings only: Ridge scaler statistics, coefficients, feature/model versions, interval radius and algorithm. The worker never uses pickle or joblib. Files are written atomically with restrictive directory/file permissions; SHA-256 is checked before loading, and the filename is derived from the database model UUID rather than a caller-supplied path. Artifacts are private and are not exposed by the API. A Compose named volume `forecast_models` persists them.

Migration `0005_forecasting` adds `forecast_models`, `forecast_training_jobs`, and `forecast_records`, including tenant foreign keys, active-model/job uniqueness, and logical forecast uniqueness. Alembic applies migrations; application startup does not alter these tables.

## API and operations

- `GET /forecasts/ponds/{pond_id}/latest`
- `GET /forecasts/ponds/{pond_id}/history` (bounded pagination and UTC date filters)
- `GET /forecasts/ponds/{pond_id}/models`
- `GET /forecasts/ponds/{pond_id}/metrics`
- `POST /forecasts/ponds/{pond_id}/retrain` (admin-only; returns a durable job, HTTP 202)
- `GET /forecasts/jobs/{job_id}`

All endpoints scope ponds, models, jobs, and predictions to the active organization. The worker exposes private liveness, readiness, and Prometheus metrics on port 9103; Compose does not publish that port.

Run locally from `backend` after applying migrations and selecting a non-production database:

```powershell
python -m app.forecast_worker
```

Common settings are `FORECAST_HORIZONS_HOURS`, `FORECAST_HISTORY_DAYS`, `FORECAST_HISTORY_MAX_ROWS`, `FORECAST_MIN_SAMPLES`, `FORECAST_MIN_RIDGE_IMPROVEMENT`, `FORECAST_INTERVAL_LEVEL`, `FORECAST_MIN_INTERVAL_COVERAGE`, `FORECAST_WORKER_INTERVAL_SECONDS`, `FORECAST_WORKER_BATCH_SIZE`, `FORECAST_ARTIFACT_DIR`, and `FORECAST_MODEL_RETRAIN_AFTER_HOURS`.

Synthetic tests validate implementation behavior only. They do not establish accuracy for real farms. Production promotion and interval calibration require representative, independently collected real-farm histories across seasons, species, and operational conditions.
