# Pond risk assessment (Task 8)

Risk profiles contain tenant supplied operating limits. There are no seeded
species thresholds or default risk numbers. A profile is `draft` until its
parameter coverage, explicit units and monotonic lower/upper limits validate;
an organization administrator then activates it. Profile rows retain author,
approver, source, scope, species, life stage, operating conditions, effective
dates and version. Updating an active profile is not exposed; create and approve
a new version. Pond life stage is optional; a stage-specific profile only
matches a pond with the same stage.

Supported stored parameter keys and units are `dissolved_oxygen` (`mg/L`),
`ph` (`pH`), `temperature` (`degC`) and `ammonia` (`mg/L as configured`, mapped
to `Reading.ammonia_tan`). The source field and unit must describe the user's
validated operating plan. Profiles outside this contract need conversion before
they can be activated. If any parameter thresholds, profile, matching species
or fresh reading is unavailable, the corresponding condition is unknown. A
configured critical parameter remains critical regardless of other readings.
Recent worsening across the bounded history adds a descriptive watch factor;
it does not claim cause.

No multi-parameter toxicity equation or temperature/oxygen interaction is
applied. The available fields do not encode the validated water-chemistry
assumptions needed to estimate unionized ammonia, and observational
co-occurrence is not causation. When multiple configured parameters are
abnormal, the assessment records co-occurrence as context only. No numeric score
is emitted (`risk_score` is null) because no calibrated, validated weighting
method exists.

Forecast risk is separate from present risk. Only fresh `model_forecast` and
`baseline_forecast` records with both prediction bounds contribute. A bound
intersecting a configured band is a potential risk, not a certain outcome.
Validation-failed, insufficient, sensor-unhealthy, stale or unbounded forecasts
are excluded and recorded as evidence. Forecast status is unknown if accepted
coverage is incomplete; accepted normal coverage across all four parameters is
needed for a normal forecast classification.

Sensor reliability is also independent. Sensor channel state, calibration,
gateway state, missing readings and age can lower measurement reliability; a
degraded channel does not erase a valid water-risk observation. `readings` has
no sensor-channel foreign key, so the engine cannot attribute a particular
sample to a redundant probe. Freshness uses a 30-minute operational limit in
Task 8, in addition to reading quality and Task 6 channel diagnostics.

Each changed input fingerprint creates an immutable assessment and factors.
Identical source inputs return the same assessment. Pond-row locking
(`SELECT FOR UPDATE` on PostgreSQL and a SQLite writer lock) serializes
assessment/event/alert transitions. Active current and forecast warning events
link to the existing `alerts` table (`source=risk_engine`); acknowledged,
resolved and false-alarm alert states are never reopened. Risk events recover
after three distinct changed-input assessments without that risk. Recovery
does not automatically close an operator alert. This prevents one good sample
from clearing a critical event while retaining operator control of alerts.

Recommendations are deterministic review prompts, not treatment advice or
equipment commands. The bounded worker scans a limited number of least-recently
assessed ponds, deduplicates durable per-pond jobs, retries failures at most
five times, and exposes readiness/metrics only on its private backend network
at port 9104.

## API

- `GET /risk/profiles` — tenant profile history.
- `POST /risk/profiles` — admin creates a draft.
- `POST /risk/profiles/{id}/validate` and `/activate` — admin validates and activates.
- `GET /risk/ponds/{id}/summary` — latest tenant-scoped assessment.
- `GET /risk/ponds/{id}/assessments` and `.../{assessment_id}` — history, factors and recommendations.
- `GET /risk/ponds/{id}/events` and `/recommendations` — bounded histories.
- `POST /risk/ponds/{id}/reassess` — admin enqueues a durable job; evaluation remains in the worker.

## Local operation

Apply migrations through the normal deployment migration workflow:

```powershell
cd backend
python -m alembic upgrade head
```

The worker is added to Compose as `risk-worker`; it depends on the healthy
database, has CPU/memory bounds, and is not published to the host. In production,
use an independently backed-up PostgreSQL/TimescaleDB database and review the
profile provenance and freshness settings before activation.
