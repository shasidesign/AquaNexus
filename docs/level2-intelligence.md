# Level 2 pond intelligence

## Data path

Device HTTPS and MQTT ingestion converge on `services.ingest.ingest`. Ingestion
normalizes timestamps to UTC, validates physical ranges, de-duplicates by pond
and timestamp, stores raw readings, and then runs either the fitted pond engine
or the cold-start safety rules. Sensor-health evaluation runs from persisted
readings in its own service path. Durable forecast and risk jobs are processed
by separate workers. Risk reuses active persisted anomaly/safety alerts rather
than computing a second anomaly score. Alert events and notification outbox
records are stored in the database.

## Pond baseline and anomaly detection

`PondCalibrator` estimates robust hourly medians and MAD-based spreads. A wide
species prior shrinks sparse hourly samples; pond observations gain weight as
history accumulates. Confidence is reported separately from alert severity.
The Isolation Forest is the backend default; an autoencoder is available by
configuration. Calibrated features include pond-relative channel residuals,
hour-of-day patterns, oxygen saturation, unionized-ammonia estimate and
one-hour oxygen/temperature changes. Harm-direction gating rejects deviations
in directions that are not configured as harmful. `pond-engine-v1` and
`hourly-robust-shrunk-mad-v1` identify the implementation and baseline exposed
by the pond status/baseline APIs.

Verification applies a 3-of-4 persistence rule, a row-level sensor-fault
filter, critical DO override, then merges nearby samples into one alert. The
critical override uses valid DO independently of unrelated pH, temperature or
TAN faults. Invalid or missing DO is unknown and never treated as safe. The
backend `CRITICAL_DO_MG_L` setting defaults to 2.0 mg/L and is exposed in pond
status. It must be finite and in `(0, 25]`. The simulator labels an event as
critical only when its observed DO actually crosses the configured default
floor; event type alone is not a critical-DO label.

False-alarm decisions are durable `Alert` state. On engine rebuild, the
registry excludes persisted water-alert false-alarm windows from retraining,
then replays those feedback windows in timestamp order. This prevents the same
samples from being included once in the training set and again as feedback.
Feedback only nudges the baseline from finite in-range readings whose DO is
above the critical floor; a false-alarm action cannot teach critical or invalid
readings as normal. Engine weights are rebuilt from the remaining valid
readings, so recovery is deterministic for the same readings, feedback
history, code version and configuration. Changes in the engine implementation
require a new version identifier and evaluation.

## Domain and quality assumptions

Stored units are temperature `degC`, DO `mg/L`, pH, and TAN `mg/L`. Physical
input ranges are temperature 0–50, DO 0–25, pH 0–14, and TAN 0–20. Invalid
values are retained with a quality classification for audit and excluded from
training. Missing and duplicate values are not silently filled. Backend API
timestamps are normalized to UTC; the public ThingSpeak adapter preserves
wall-clock time for local daily-cycle analysis and its output is evaluation
data, not ingestion data.

The ML feature code estimates freshwater oxygen saturation at sea level; it
does not correct for altitude or salinity. The Emerson ammonia fraction uses
TAN, pH and temperature; it is only an estimate when the input is genuine TAN
and units match. The Udanor benchmark's ammonia gas-sensor proxy is not valid
water TAN and is excluded from training when outside the physical range.
Pond-risk profiles deliberately do not derive ammonia toxicity because the
required chemistry and species assumptions are not part of the profile
contract. No missing environmental input is fabricated.

The current reading schema stores one value per pond/parameter/timestamp and
has no physical sensor-channel foreign key. Sensor-health registry events are
channel-specific, but historical pond readings cannot safely be attributed to
one physical probe or reconciled across redundant probes.

## Forecasts, risk and recommendations

Forecasts are separately versioned by pond, parameter and horizon (1, 6 and
24 hours by default). Rolling-origin validation compares Ridge with
persistence/seasonal-naive baselines; the selected baseline is retained unless
Ridge improves by the configured margin. Artifacts are JSON with checksums,
not executable pickle. Unreliable, stale, under-covered and insufficient-data
predictions carry explicit quality states. Run `python -m app.forecast_worker`
from `backend` after migrations.

Risk profiles are tenant supplied and versioned. Risk reports current
threshold classification, descriptive trend, forecast interval risk,
measurement reliability and active anomaly evidence as separate factors. It
does not publish a numeric score because no validated weights are available.
Recommendations are operator-review prompts tied to evidence, not treatment
instructions or device commands. Run `python -m app.risk_worker` after
migrations.

## Persistence and APIs

Reading, alert, sensor-health, forecast, risk, recommendation, MQTT inbox,
notification and audit history are database-backed. Migrations `0001`–`0007`
are applied with Alembic. The HTTP API exposes readings, pond baselines/status,
alerts, sensors/health, forecasts, risk summaries/recommendations, and device
ingestion. All user-facing records are tenant-scoped. MQTT uses device
credentials, a durable inbox and retryable worker processing. Automated tests
exercise the message path and worker recovery; no hosted broker or physical
farm gateway was available for this audit, so those deployment integrations
remain unverified.

Main API surfaces (full schemas are published through FastAPI OpenAPI at
`/docs`):

- Readings and baseline: `POST/GET /ponds/{pond_id}/readings`,
  `GET /ponds/{pond_id}/status`, `GET /ponds/{pond_id}/baseline`, admin-only
  `POST /ponds/{pond_id}/retrain`.
- Alerts and feedback: `GET /alerts`, `POST /alerts/{id}/acknowledge`,
  `/resolve`, and `/false-alarm`, plus `/timeline`, `/delivery-history`, and
  `/escalations`.
- Devices: admin-managed `/devices` registration/credential lifecycle and
  authenticated device `POST /devices/me/readings` ingestion.
- Sensor health: `/sensors`, `/sensors/{id}/health`, `/sensors/{id}/events`,
  `/health/ponds/{pond_id}`, and organization health configuration.
- Forecasts: `/forecasts/ponds/{pond_id}/latest`, `/history`, `/models`,
  `/metrics`, and admin retraining jobs.
- Pond risk: `/risk/ponds/{pond_id}/summary`, `/assessments`, `/events`,
  `/recommendations`, and tenant-administered `/risk/profiles`.
- Notifications: `/notifications`, `/preferences`, `/policies`, and
  `/worker-status`.

## Reproducible evaluation

Run tests from the repository root:

```powershell
python -m pytest -q .\ml
python -m pytest -q .\backend
```

The synthetic event harness is `ml/aquasentinel_ml/experiment.py`; it compares
fixed thresholds, calibrated Isolation Forest and calibrated autoencoder with
fixed random seeds. The real-data harness is `ml/run_real.py`. Run it from
`ml` with `--files "..\data\archive\IoT*csv" --histories 1 3 7 --test-days
14 --max-days 40 --out <temporary-output-directory>`. Table A counts alerts on
unlabelled source readings. Table B injects known synthetic events into the
real backgrounds and measures sensitivity only. Neither establishes farm
accuracy. `docs/real-data.md` records the current run and data limitations.

## Operational limits

- The current anomaly engine is reconstructed into a 256-entry LRU per-process
  cache from the latest 50,000 valid stored readings by default; it is not a
  shared online model service. Database history and alert feedback are the
  recovery source.
- The Level 2 sensor-fault mask aggregates a pond row because the legacy ML
  input has no per-channel sensor identity. The richer sensor registry handles
  configured health diagnostics, but it cannot retroactively attribute every
  reading fault to a physical probe.
- Forecasts and risk have durable workers and database state, but their
  production throughput and failure recovery have only been tested with local
  database-backed suites.
- Real benchmark records are sparse, sometimes malformed, and lack incident
  labels. Daily samples are refused by the 15-minute anomaly adapter.
- Field validation across species, seasons, pond types and calibrated probes
  remains necessary before operational claims are made.
