# Alert orchestration and notifications

Alert orchestration extends the existing `Alert` rows and Task 8 risk events. Risk evaluation and reading ingestion call the priority and routing service inside their existing database transaction. Alert, event timeline, notification outbox, and escalation rows therefore commit together. The notification worker dispatches the outbox after commit.

## Priorities and pond importance

Alert severity remains the underlying risk classification. Notification priority is stored separately with JSON explanation factors. Current critical water alerts remain critical. Forecast incidents use a separate priority mapping and can be reduced when risk evidence reliability is degraded, unreliable, or unknown. Sensor health alerts remain their own incident kind. Operators can set a pond's operational priority through `PUT /ponds/{pond_id}/operational-priority`; this is audited and applies a minimum notification priority of high or critical.

Tenants can configure duration escalation and repeat-incident escalation in a routing policy. Repeat escalation is opt-in; for example:

```json
{
  "priority": {
    "duration_escalation_seconds": 1800,
    "repeated_incident": {
      "threshold": 2,
      "lookback_hours": 24,
      "step": 1
    }
  }
}
```

Each decision stores its inputs and applied rules in `alerts.priority_factors` and in the incident event timeline.

## Policies and routing

Create a draft policy with `POST /notifications/policies`, then activate its version with `POST /notifications/policies/{id}/activate`. Policy changes are administrator-only; active versions are retired rather than overwritten. A farm policy overrides the organization policy for that farm. Routing rules must explicitly name organization roles, user IDs, or assigned pond operators and channels. Recipient IDs are checked against active organization memberships at activation and resolved again before scheduling or delivery. No policy means no external notification is sent.

Example policy:

```json
{
  "rules": [
    {
      "minimum_priority": "high",
      "roles": ["operator"],
      "channels": ["in_app", "email"],
      "pond_operators": true
    }
  ],
  "retry": {"max_attempts": 5, "base_seconds": 10, "max_seconds": 900},
  "cooldown_seconds": 300,
  "quiet_hours": {
    "timezone": "Asia/Kolkata",
    "start": "22:00",
    "end": "06:00",
    "days": [0, 1, 2, 3, 4, 5, 6],
    "bypass_priorities": ["critical"]
  },
  "emergency_override": true,
  "escalations": [
    {"delay_seconds": 900, "target_role": "admin", "channels": ["in_app", "email"]}
  ],
  "recovery_notifications": true,
  "recovery_channels": ["in_app"]
}
```

Quiet-hour weekday numbers are Monday `0` through Sunday `6`. Quiet hours are evaluated in the configured IANA timezone with explicit handling for daylight-saving gaps and overlaps. Critical delivery bypass requires an active policy's `emergency_override` or its `bypass_priorities` setting. A deferral is recorded separately; it does not change the alert's lifecycle state.

## Providers and worker

`in_app` delivery is always local and durable. Email requires `SMTP_HOST` and `SMTP_FROM_ADDRESS` plus STARTTLS (default) or implicit TLS (`SMTP_SSL=true`). Plain SMTP is rejected. Provider acceptance is recorded as accepted; it is not proof of delivery or reading.

Expo push requires an authenticated user's Expo token registered at `POST /notifications/push-tokens`. The payload contains only the alert ID and application path. Expo acceptance remains `accepted` until its receipt API confirms delivery; invalid device tokens are deactivated. `EXPO_ACCESS_TOKEN` is optional for public Expo access and must be supplied through environment configuration when required by the account. The SMS adapter is intentionally unavailable until a real provider is configured.

Set `DATABASE_URL` and the `NOTIFICATION_WORKER_*` settings for `python -m app.notification_worker`, or use the `notification-worker` Compose service. Its `/health/live`, `/health/ready`, and `/metrics` endpoints are reachable only inside the private backend network. The admin API `GET /notifications/worker-status` reports tenant backlog and last successful processing.

Run `alembic upgrade head` before starting the worker on an existing deployment. The Task 9 migration is `0007_alert_orchestration`; downgrade removes Task 9 tables and fields while preserving legacy alerts, ponds, users, readings, and risk history.
