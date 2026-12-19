# AquaSentinel deployment runbook

Single-VM deployment using Docker Compose:
- TimescaleDB
- FastAPI backend
- Caddy reverse proxy with automatic HTTPS
- EMQX MQTT 5 broker with TLS
- Durable MQTT consumer worker
- Sensor-health evaluator worker
- Predictive forecast worker with private artifact volume

Public ports are 80 and 443 for HTTPS and 8883 for MQTT over TLS. Do not expose PostgreSQL, the broker dashboard/API (18083), worker metrics, or the API callbacks. PostgreSQL has no public port.

Status: Core application and database deployment have been tested locally. The MQTT broker configuration and full Azure VM procedure have not yet been integration-tested.

## 1. Create the server

Azure for Students is one possible option. Check the current regional offer and costs before provisioning.

1. Create an Ubuntu Server 24.04 LTS VM.
2. Prefer at least 2 GiB RAM.
3. Use SSH key authentication.
4. Configure a static public IP.
5. Allow inbound ports 22, 80, 443 and 8883 only.
6. Configure a budget alert before starting the VM.

## 2. Connect and prepare

From Windows PowerShell:

```powershell
icacls key.pem /inheritance:r /grant:r "$($env:USERNAME):R"
ssh -i key.pem azureuser@YOUR-IP
```

On the Ubuntu server:

```bash
sudo apt-get update
sudo apt-get install -y git curl
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
sudo fallocate -l 2G /swapfile
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
exit
```

Reconnect so the Docker group membership applies.

## 3. Get the source code

Push the reviewed project to GitHub first.

```bash
sudo mkdir -p /opt/aquasentinel
sudo chown "$USER":"$USER" /opt/aquasentinel
git clone https://github.com/YOUR-USER/YOUR-REPO.git /opt/aquasentinel
cd /opt/aquasentinel
cp .env.example .env
```

Configure `.env` with strong, unique secrets:

```bash
openssl rand -hex 32
```

Use separate generated values for `JWT_SECRET`, `DEVICE_TOKEN_PEPPER`, `MQTT_CALLBACK_SECRET`, `MQTT_WORKER_PASSWORD`, and `MQTT_NODE_COOKIE`. Set a separate strong `POSTGRES_PASSWORD`. Do not reuse a secret for multiple purposes.

This deployment uses the pinned self-hosted `emqx/emqx-enterprise:6.3.3` image and pinned `paho-mqtt==2.2.0`. EMQX 6.3.3 includes a single-node Community License suitable for local development and testing; no trial file is needed for that use. Hosting AquaNexus MQTT for third-party customers requires a commercial license. Keep the license and API-key bootstrap file outside Git. Create the bootstrap file at the path in `EMQX_API_KEYS_FILE` with one line in this format:

```text
<MQTT_MANAGEMENT_KEY>:<MQTT_MANAGEMENT_SECRET>:administrator:connections
```

Protect both files with restrictive host permissions. The API key grants only the `connections` scope required to disconnect revoked device sessions.

Set `SITE_ADDRESS` to your real DNS name or supported IP-based hostname. Configure DNS to point to the VM where applicable.

Set `MQTT_PUBLIC_HOSTNAME` to a DNS name pointing to the same VM. Place a trusted CA certificate chain at `secrets/mqtt/server.crt` and its matching private key at `secrets/mqtt/server.key`; the certificate must cover `MQTT_PUBLIC_HOSTNAME`. The directory is mounted read-only into EMQX and is ignored by Git. For a hosted deployment, set `EMQX_LICENSE_FILE` to the commercial license file and add `COMPOSE_FILE=docker-compose.yml:docker-compose.production.yml` to `.env`. This production override mounts and configures the license; the default Compose file uses the image's built-in single-node Community License for development and testing.

Keep these production settings:

```dotenv
ENVIRONMENT=production
ALLOW_BOOTSTRAP_ADMIN=false
WEB_ALLOWED_ORIGINS=["https://your-console.example.com"]
```

`WEB_ALLOWED_ORIGINS` is the exact browser CORS allowlist. Replace the example with the public HTTPS origin serving the web console. Do not leave a localhost origin in the production allowlist.

Never commit `.env` or share its secrets.

For a private repository, configure a dedicated read-only deploy key. Do not reuse personal SSH keys.

## 4. Build, migrate and start

Run these commands from `/opt/aquasentinel`:

```bash
docker compose build api mqtt-worker health-worker forecast-worker
docker compose up -d db broker
docker compose run --rm --no-deps api alembic upgrade head
docker compose up -d api mqtt-worker health-worker forecast-worker caddy
docker compose ps
```

Only Caddy publishes ports 80/443; the broker publishes 8883. EMQX's management interface is available only on the private Compose network. The API rejects callback requests without `MQTT_CALLBACK_SECRET`, and Caddy returns 404 for `/internal/mqtt/*`.

Check health:

```bash
curl -fsS http://127.0.0.1:8000/health
curl -fsS https://YOUR-SITE-ADDRESS/health
```

Expected response:

```json
{"status":"ok","db":true}
```

The migration must complete successfully before starting the API. Alembic manages schema changes; application startup does not replace migrations.

Forecast artifacts are stored in the private `forecast_models` Compose volume and are not exposed by the API. Back up that volume alongside the database to preserve the active model registry's artifacts. The worker exposes liveness/readiness and metrics only on the internal backend network at `forecast-worker:9103/health/live`, `/health/ready`, and `/metrics`.

## 5. Create the initial administrator

Do not use public registration to provision the first production administrator.

Run this interactively on the server:

```bash
cd /opt/aquasentinel
docker compose run --rm -it api python -m app.cli create-admin
```

Follow the prompts to create the administrator account.

Keep `ALLOW_BOOTSTRAP_ADMIN=false`. Subsequent users should be added through organization administration.

Optional simulated demo data, if the seed script is configured for the deployed API:

```bash
python backend/scripts/seed_demo.py --url https://YOUR-SITE-ADDRESS --email YOUR-ADMIN-EMAIL --password 'YOUR-ADMIN-PASSWORD'
```

Only use simulated data when you intentionally want a demo environment.

## 6. Automatic deployment from GitHub

Configure these repository Actions secrets:

- `VM_HOST`: server public IP or hostname
- `VM_USER`: SSH username
- `VM_SSH_KEY`: private SSH key contents

The deployment workflow should run only after CI succeeds. It must build the API, start the database, apply Alembic migrations, then restart the API and Caddy.

Review the workflow and server logs after the first deployment.

## 7. Mobile app

Set the mobile environment variable:

```dotenv
EXPO_PUBLIC_API_URL=https://YOUR-SITE-ADDRESS
```

Then run locally:

```powershell
cd mobile
npx expo start -c
```

Use the deployed HTTPS API address. Do not put server secrets in the mobile app.

## 8. MQTT devices and gateway reference client

The device broker endpoint is `mqtts://$MQTT_PUBLIC_HOSTNAME:8883`. Device username is `aqd_<credential-id>`, password is the one-time private secret, and client ID is `aquanexus-device-<device-uuid>`. Devices may publish QoS 1 only to:

```text
aquanexus/v1/devices/<device-uuid>/telemetry
```

The worker subscribes to that topic family through the private Docker network. Device subscriptions and retained publishes are denied. Authorization is checked against current device/credential status for each operation.

For local development, generate a short-lived self-signed certificate with a SAN for `localhost`, then set `MQTT_PUBLIC_HOSTNAME=localhost` and `MQTT_CERT_DIR=./secrets/mqtt`. Use the generated certificate as the gateway's CA file. Gateway TLS validation remains enabled; do not set an insecure TLS mode.

Example certificate generation from the repository root:

```bash
mkdir -p secrets/mqtt secrets/emqx
openssl req -x509 -newkey rsa:3072 -sha256 -nodes -days 30 \
  -keyout secrets/mqtt/server.key -out secrets/mqtt/server.crt \
  -subj "/CN=localhost" \
  -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"
```

Configure the reference client on a gateway host using `AQUANEXUS_DEVICE_ID`, `AQUANEXUS_DEVICE_CREDENTIAL`, `AQUANEXUS_MQTT_HOST`, `AQUANEXUS_MQTT_PORT`, `AQUANEXUS_MQTT_CA_FILE`, and `AQUANEXUS_MQTT_OUTBOX`. Credentials must be supplied securely through the host environment or secret store, not committed. The SQLite outbox keeps each message ID and payload until the broker confirms QoS 1 publication; replayed messages are deduplicated by the backend inbox.

For a marked local simulator, run from `backend` after registering a test device and provisioning its credential:

```bash
python -m scripts.simulated_mqtt_publisher --count 8 --interval 1
```

The simulator sets `simulated=true`, which is preserved by the existing ingestion service.

## 9. MQTT certificate renewal and operations

Renew the external MQTT certificate before expiration, atomically replace `server.crt` and `server.key` in the mounted directory, verify the key/certificate pair, and restart the single broker to load the new files:

```bash
openssl x509 -noout -dates -in secrets/mqtt/server.crt
docker compose restart broker
docker compose ps broker
```

The broker restart interrupts live MQTT connections; persistent sessions and gateway outboxes support reconnection and replay. Confirm a new TLS connection with the expected hostname after restart. Worker liveness/readiness and Prometheus-format metrics are available on the private network at `mqtt-worker:9101/health/live`, `/health/ready`, and `/metrics`; do not publish that port.

Check broker and worker logs without printing environment variables or secrets:

```bash
docker compose logs --tail 100 broker
docker compose logs --tail 100 mqtt-worker
```

The worker acknowledges QoS 1 only after processing succeeds or a permanent rejection has been committed to the inbox. Transient failures remain unacknowledged and are retried with capped exponential reconnect delay. Device revocation also attempts to disconnect its current broker client; even if that request fails, uncached database-backed authorization denies later publishes.

## 10. Operations

View service status:

```bash
docker compose ps
```

View API logs:

```bash
docker compose logs --tail 100 api
```

View database logs:

```bash
docker compose logs --tail 100 db
```

### Database backup

Run on the server from the project directory:

```bash
docker compose exec -T db pg_dump -Fc -U aqua aquasentinel > aquasentinel_$(date +%F).dump
```

Copy backups to secure off-server storage. Keep them out of Git and protect them because they contain application data.

### Database restore

Restore only after taking a fresh backup of the current database. Restore into an empty or deliberately prepared database using a compatible PostgreSQL and TimescaleDB environment.

For a TimescaleDB restore, run the pre-restore function, restore the custom-format archive, and then run the post-restore function:

```bash
docker compose exec -T db psql -U aqua -d aquasentinel -c "SELECT timescaledb_pre_restore();"
docker compose exec -T db pg_restore -U aqua -d aquasentinel --exit-on-error < aquasentinel_backup.dump
docker compose exec -T db psql -U aqua -d aquasentinel -c "SELECT timescaledb_post_restore();"
```

Do not run this against a database containing data you need to preserve. Validate the restored tables, readings, hypertable and Alembic revision before using the restored environment.

### Roll back application code

A code rollback does not automatically reverse database migrations. Before rolling back, check whether the older application version is compatible with the current schema.

```bash
git log --oneline
```

Check out the intended release commit and rebuild only after verifying schema compatibility.

### Rotate the JWT secret

Change `JWT_SECRET` in `.env`, then restart the API:

```bash
docker compose up -d api
```

Existing sessions will need to authenticate again.

### Troubleshooting health failures

```bash
docker compose ps
docker compose logs --tail 200 api
docker compose logs --tail 200 db
```

Check `.env`, database connectivity, migration status and service health. A missing or weak production JWT secret intentionally prevents API startup.

## Known gaps

- Login rate limiting is not implemented.
- Per-device API keys are not implemented.
- Deployment currently uses a single server.
- Off-site backup automation is not implemented.
- Cloud disaster recovery has not been tested.
- Monitoring and alerting for infrastructure failures need further work.
- Production Azure deployment procedure still needs an end-to-end verification.
