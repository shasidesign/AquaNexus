# Operations Runbook

- **Check service health**: `docker compose ps -a` and `curl -fsS http://127.0.0.1:8000/health` (or `https://<SITE_ADDRESS>/health`).
- **Trace a request**: Match the response `X-Request-ID` header against `docker compose logs api | grep <id>`.
- **Check worker readiness**: Query `/health/ready` inside `health-worker` (`:9102`), `forecast-worker` (`:9103`), `risk-worker` (`:9104`), `notification-worker` (`:9105`), and `/metrics` inside `mqtt-worker` (`:9101`) for `aquanexus_mqtt_worker_connected 1`.
- **Database outage**: Confirm `aquasentinel-db-1` is healthy, inspect `docker compose logs --tail 50 db`, restore from latest SHA-256-verified dump via `disaster-recovery.md` if corrupted.
- **MQTT / Gateway outage**: Check `docker compose logs --tail 50 broker mqtt-worker` and `GET /health/devices/{id}`; verify TLS cert SAN and `aqd_...` credential status.
- **Compromised session or device**: Call `POST /auth/logout` or set `users.is_active = false`; revoke devices via `POST /devices/{id}/revoke`.
