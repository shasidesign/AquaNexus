# AquaNexus Security, Reliability & Operations Guide

## 1. Security Architecture & Threat Model

| Risk Area | Threat | Implemented Control |
|---|---|---|
| **Authentication & Brute Force** | Credential stuffing, weak passwords, stolen JWT reuse | NIST-aligned password policy (`schemas.py`/`security.py`), sliding-window auth rate limiting (`rate_limit.py`), `jti`/`iss`/`aud` JWT claims, `POST /auth/logout` revocation (`revoked_tokens`), `is_active` enforcement (`deps.py`). |
| **Cross-Tenant Isolation** | Accessing another organization's farms, ponds, readings, alerts, or devices | Organization-scoped JWT (`org` claim), membership checks in `deps.py`, farm/organization joins on all resource queries. |
| **API Abuse & Payload DoS** | Oversized payloads, stack-trace leaks, clickjacking/MIME sniffing | `max_request_body_bytes` (2 MiB, HTTP 413), global unhandled exception handler with `X-Request-ID`, security headers in FastAPI and `infra/Caddyfile`. |
| **MQTT & Device Security** | Spoofed devices, topic hijacking, replay attacks, public callback exposure | TLS 1.2/1.3 on port `8883`, keyed device credential verification, per-device topic authorization (`aquanexus/v1/devices/<id>/telemetry`), `mqtt_inbox` idempotency + `stale_message` replay window (`7d`), Caddy `404` block on `/internal/mqtt/*` and `/metrics`. |
| **Infrastructure & DB** | Public DB exposure, container privilege escalation, resource exhaustion | `backend` network marked `internal: true`, `no-new-privileges:true` and CPU/memory limits in `docker-compose.yml`, non-root `app` user in `backend/Dockerfile`, TimescaleDB not published to host. |

## 2. Backup & Recovery (RPO / RTO)

- **Target RPO**: <= 24 hours (daily automated `pg_dump -Fc` with SHA-256 checksum; WAL/volume snapshots if configured).
- **Target RTO**: <= 30 minutes for single-VM restore.
- **Automated Backup & Restore Verification**:
  Run from the repository root:
  ```powershell
  .\infra\db\backup-and-verify.ps1 -VerifyRestore
  ```
  This creates a compressed custom-format dump with a `.sha256` manifest and verifies `pg_restore` into a disposable database before dropping the test database.

## 3. Operational Monitoring & Incident Response

- **Health & Readiness**:
  - API: `GET http://127.0.0.1:8000/health` (or `https://localhost/health`)
  - Workers (internal `backend` network only): `:9101` (`mqtt-worker`), `:9102` (`health-worker`), `:9103` (`forecast-worker`), `:9104` (`risk-worker`), `:9105` (`notification-worker`)
- **Metrics**: `GET /metrics` on `api` (blocked externally by Caddy) and `/metrics` on each worker.
- **Correlation**: Every API response includes `X-Request-ID`; match it against `docker compose logs api` (`req=<id>`).
- **Incident Response**:
  1. Revoke compromised user sessions via `POST /auth/logout` or set `users.is_active = false`.
  2. Revoke compromised devices/credentials via `POST /devices/{id}/revoke` (triggers EMQX client disconnection).
  3. Rotate secrets in `.env` and recreate affected services (`docker compose up -d`).

## 4. Known Limitations

- Rate limiting is in-memory per API process (single-worker by design for `PondEngine` LRU cache).
- Physical hardware MQTT-over-TLS, external SMTP/Expo Push delivery, and cloud VM deployment require live environment validation outside local Docker tests.
