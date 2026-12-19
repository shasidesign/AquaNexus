# Production Deployment Guide

1. Copy [`.env.production.example`](../.env.production.example) to `.env` on the target host and populate unique `>=32`-byte secrets (`ENVIRONMENT=production`, `ALLOW_BOOTSTRAP_ADMIN=false`, exact HTTPS `WEB_ALLOWED_ORIGINS`, `SITE_ADDRESS`, `MQTT_PUBLIC_HOSTNAME`).
2. Place trusted TLS certificates in `secrets/mqtt/server.crt` and `server.key`, EMQX API key bootstrap file at `EMQX_API_KEYS_FILE`, and commercial license at `EMQX_LICENSE_FILE`.
3. Validate Compose config: `docker compose config --quiet`.
4. Build and start:
   ```bash
   docker compose build api mqtt-worker health-worker forecast-worker risk-worker notification-worker
   docker compose up -d db broker
   # Back up existing DB before migrating:
   docker compose exec -T db pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc > backups/pre_deploy.dump
   docker compose run --rm --no-deps api alembic upgrade head
   docker compose up -d api mqtt-worker health-worker forecast-worker risk-worker notification-worker caddy
   ```
5. Verify `https://<SITE_ADDRESS>/health` returns `{"status":"ok","db":true}` and `/metrics` + `/internal/mqtt/authenticate` return `404`.
6. Deploy the web console (`npm --prefix web run build` with `VITE_API_URL=https://<SITE_ADDRESS>`) to static HTTPS hosting.
