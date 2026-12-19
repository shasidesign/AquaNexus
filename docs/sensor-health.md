# Sensor health monitoring

## Data flow

Sensor channels are registered against the pond's active gateway. AquaNexus currently stores one value per parameter and timestamp in `readings`, so a gateway may register only one active or maintenance channel per parameter. Retired channels remain in history and can be replaced. The channel's `ammonia` parameter maps to `readings.ammonia_tan`.

Device HTTPS and MQTT both pass accepted batches through `services.ingest.ingest`. The existing reading write and water-quality alert transaction commits first. When a source device is present, sensor diagnostics run afterward from the persisted pond readings. A failed health evaluation can therefore be retried by repeating HTTPS ingestion or MQTT inbox delivery without duplicating readings. The periodic health worker separately reevaluates bounded recent windows, stale channels, gateway connectivity, calibration status, and rejected MQTT envelopes.

Water-quality alerts, sensor health events, and gateway connectivity are separate records. Sensor-health failures do not suppress the existing water-quality alert path.

## Defaults and configuration

An organization can read and update its settings at `GET/PATCH /health/config` (PATCH is administrator-only). Defaults are a 24-hour evaluation window, eight minimum valid samples, a 14-day calibration warning, a 15-minute gateway sampling interval, 30-minute stale threshold, and 60-minute offline threshold. New sensor channels inherit the organization's gateway sample/stale intervals unless explicitly supplied. Per-channel stale, grace, hardware bounds, stuckness, rate-of-change, noise, and recovery settings remain independently configurable through the sensor registry APIs.

Stuckness, rate-of-change, and noise checks are disabled until sensor-specific thresholds are configured. Their units and safe bounds depend on the installed probe and water conditions. The rate diagnostic uses the last two valid samples and their actual timestamp interval. Noise uses median absolute deviation over the configured valid-sample window and requires both a minimum sample count and minimum observation duration. Calibration drift is emitted only when the latest calibration record contains reference value, observed value, and documented tolerance. Partial comparison tuples are rejected.

## Score and confidence

Scores are deterministic and bounded from 0 to 100, and remain `null` until the organization minimum sample count is met. The documented penalty budget is: freshness up to 25 points, invalid/missing ratio up to 30, missing streak up to 15, configured stuck/rate/noise anomalies sharing one 15-point penalty, and calibration up to 15 (failed), 12 (overdue), or 6 (due). The grouped anomaly deduction avoids summing correlated indications. Confidence is reported separately as `min(1, valid_count / minimum_samples) * valid_ratio`. A healthy status is not assigned with insufficient data.

## Events, recovery, and gateway state

Each active sensor fault or gateway fault has a deterministic unique active key. Evaluation locks its sensor or gateway row, updates the associated state and event in one transaction, and clears the key when resolving an event so a later incident can create a new historical row. Sample-driven diagnostics advance their configured streak only when the latest reading timestamp changes, so an ingestion retry cannot count the same sample repeatedly. Recovery requires distinct newer valid sample timestamps; a passing calibration can resolve calibration events. Maintenance and retired channel states are not overwritten by automatic evaluation.

Gateway connectivity uses device message/ingestion timestamps plus durable MQTT inbox receipt time. Gateway recovery requires two distinct new messages after stale/offline state. A stale channel alone does not set the gateway offline.

## APIs and worker

- `POST/GET /sensors`, `GET /sensors/{sensor_id}`, `PATCH /sensors/{sensor_id}`
- `POST /sensors/{sensor_id}/maintenance`, `/resume`, `/retire`
- `POST/GET /sensors/{sensor_id}/calibrations`
- `GET /sensors/{sensor_id}/health`, `/events`
- `GET /health/events`, `/health/devices/{device_id}`, `/health/ponds/{pond_id}`, `/health/config`
- `PATCH /health/config` (organization administrator)

All user-facing registry, summary, calibration, and event queries are scoped to the active organization. The private Compose `health-worker` process runs bounded round-robin batches and exposes private liveness, readiness, and Prometheus metrics on container port 9102; it is not published to the host.

Run the worker locally from `backend` with `python -m app.health_worker`. Set `DATABASE_URL` to a migrated database and configure `SENSOR_HEALTH_WORKER_INTERVAL_SECONDS` and `SENSOR_HEALTH_WORKER_BATCH_SIZE` as needed. Do not point development experiments at a production or shared database.
