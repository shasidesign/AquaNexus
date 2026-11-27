# AquaSentinel deployment runbook

Single-VM deployment using Docker Compose:
- TimescaleDB
- FastAPI backend
- Caddy reverse proxy with automatic HTTPS

Only ports 80 and 443 should be publicly accessible. PostgreSQL must not have a public port.

Status: Docker deployment and database restore have been tested locally. The complete Azure VM deployment procedure has not yet been verified on a separate cloud server.

## 1. Create the server

Azure for Students is one possible option. Check the current regional offer and costs before provisioning.

1. Create an Ubuntu Server 24.04 LTS VM.
2. Prefer at least 2 GiB RAM.
3. Use SSH key authentication.
4. Configure a static public IP.
5. Allow inbound ports 22, 80 and 443 only.
6. Configure a budget alert before starting the VM.

## 2. Connect and prepare

From Windows PowerShell:

```powershell
icacls key.pem /inheritance:r /grant:r "$($env:USERNAME):R"
ssh -i key.pem azureuser@YOUR-IP
# AquaSentinel deployment runbook

Single-VM deployment using Docker Compose:
- TimescaleDB
- FastAPI backend
- Caddy reverse proxy with automatic HTTPS

Only ports 80 and 443 should be publicly accessible. PostgreSQL must not have a public port.

Status: Docker deployment and database restore have been tested locally. The complete Azure VM deployment procedure has not yet been verified on a separate cloud server.

## 1. Create the server

Azure for Students is one possible option. Check the current regional offer and costs before provisioning.

1. Create an Ubuntu Server 24.04 LTS VM.
2. Prefer at least 2 GiB RAM.
3. Use SSH key authentication.
4. Configure a static public IP.
5. Allow inbound ports 22, 80 and 443 only.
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

Use the generated value for `JWT_SECRET`. Set a separate strong `POSTGRES_PASSWORD`.

Set `SITE_ADDRESS` to your real DNS name or supported IP-based hostname. Configure DNS to point to the VM where applicable.

Keep these production settings:

```dotenv
ENVIRONMENT=production
ALLOW_BOOTSTRAP_ADMIN=false
```

Never commit `.env` or share its secrets.

For a private repository, configure a dedicated read-only deploy key. Do not reuse personal SSH keys.

## 4. Build, migrate and start

Run these commands from `/opt/aquasentinel`:

```bash
docker compose build api
docker compose up -d db
docker compose run --rm api alembic upgrade head
docker compose up -d api caddy
docker compose ps
```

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

## 8. Operations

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
