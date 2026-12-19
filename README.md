# AquaNexus

**Smart aquaculture monitoring and water-quality risk detection.**
git add README.md
git commit -m "Add live demo link to README"
git push origin main

AquaSentinel is a multi-tenant aquaculture monitoring platform designed to help fish farmers monitor pond water quality, identify abnormal conditions and respond to potential risks.

The project combines a FastAPI backend, TimescaleDB, machine-learning analysis, a React Native mobile application and a React web operations console.

## Project goals

- Monitor important pond water-quality parameters.
- Detect abnormal readings and potential water-quality risks.
- Generate alerts for critical conditions and sensor faults.
- Provide farmers with pond-level status and historical readings.
- Support multiple organizations with isolated data access.

## V1 features

### Water-quality monitoring

- Water temperature
- Dissolved oxygen (DO)
- pH
- Ammonia

### Backend

- FastAPI REST API.
- PostgreSQL with TimescaleDB.
- SQLAlchemy database models.
- Alembic database migrations.
- JWT authentication.
- Organization-based multi-tenancy.
- Role-based organization membership.
- Tenant-scoped farms, ponds, readings and alerts.
- Audit logging.
- Health endpoint and Docker deployment.

### Machine learning

- Water-quality analysis.
- Baseline-based anomaly detection.
- Risk and abnormal-condition evaluation.
- Sensor fault detection.
- Model evaluation and verification utilities.

### Mobile application

- React Native with Expo.
- Login and session persistence.
- Organization switching.
- Farm and pond views.
- Current pond readings and status.
- Historical reading visualizations.
- Alerts with acknowledgement and resolution actions.

## Architecture

```text
React Native Mobile App
          |
          | HTTPS / REST API
          v
      FastAPI Backend
          |
     +----+-----+
     |          |
     v          v
TimescaleDB   ML Package
     |
     v
Organizations, Farms, Ponds,
Readings, Alerts and Audit Logs
```

Production deployment uses Docker Compose with TimescaleDB, the FastAPI API, Caddy, an EMQX MQTT broker and background workers for MQTT ingestion, sensor health, forecasting, pond risk and notifications.

The current pond-intelligence data flow, safety rule, recovery model, API map,
evaluation results and known limitations are documented in
[Level 2 Pond Intelligence](docs/level2-intelligence.md). Forecasting,
tenant-defined risk profiles, sensor health and alert orchestration are also
described in their focused documents under `docs/`.

PostgreSQL is not exposed through a public host port. Only the required HTTP and HTTPS entry points are publicly accessible.

## Repository structure

```text
aquasentinel/
├── backend/
│   ├── app/
│   ├── migrations/
│   ├── tests/
│   ├── Dockerfile
│   ├── alembic.ini
│   └── requirements.txt
├── ml/
│   ├── aquasentinel_ml/
│   └── tests/
├── mobile/
│   ├── src/
│   └── App.tsx
├── infra/
│   ├── Caddyfile
│   └── db/
├── docs/
│   └── deploy.md
├── .github/
│   └── workflows/
├── docker-compose.yml
└── README.md
```

## Local development

### Requirements

- Python 3.12
- Node.js 22
- Docker Desktop with Docker Compose
- Git

### Backend setup

Create and activate a virtual environment from the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

Install ML and backend dependencies:

```powershell
python -m pip install -e "ml[dev]" -r backend/requirements.txt
```

Run backend tests:

```powershell
python -m pytest -q .\backend
```

### ML tests

```powershell
python -m pytest -q .\ml
```

### Mobile setup

```powershell
cd mobile
npm install
npm run typecheck
```

Configure the mobile API URL in `mobile/.env`:

```dotenv
EXPO_PUBLIC_API_URL=https://YOUR-API-ADDRESS
```

Start Expo:

```powershell
npx expo start -c
```

## Docker deployment

Configure the root `.env` using `.env.example` as a reference.

Use unique production secrets. Keep `.env` out of version control.

Build and start the database:

```bash
docker compose build api
docker compose up -d db
```

Apply database migrations before starting the API:

```bash
docker compose run --rm api alembic upgrade head
```

Start the application:

```bash
docker compose up -d api caddy
docker compose ps
```

Check the API health endpoint:

```bash
curl -fsS http://127.0.0.1:8000/health
```

For the full cloud deployment, administrator provisioning, backup and restore instructions, see [Deployment Runbook](docs/deploy.md).

## Database migrations

Alembic manages application schema changes.

Check the current migration revision:

```bash
docker compose run --rm api alembic current
```

Apply migrations:

```bash
docker compose run --rm api alembic upgrade head
```

Always take a verified backup before applying production migrations.

## Testing and quality checks

Run the main test suites:

```powershell
python -m pytest -q .\ml
python -m pytest -q .\backend
npm --prefix .\mobile run typecheck
npm --prefix .\web ci
npm --prefix .\web test
npm --prefix .\web run typecheck
npm --prefix .\web run lint
npm --prefix .\web run build
npm --prefix .\web run test:e2e
```

The Playwright browser suite requires a running API on an isolated test database, a disposable seeded account/pond (and optional second-organization and warning-alert fixtures), and Chromium. See [web/README.md](web/README.md) for its environment variables and safe setup. Do not run it against production data.

GitHub Actions runs ML and backend tests, mobile TypeScript checks, web tests/typecheck/lint/production build, and a Docker image build.

## Security and data isolation

- JWT-based authentication.
- Organization membership validation.
- Tenant-scoped data access.
- Production secret validation.
- Bootstrap registration disabled in production.
- Database not publicly exposed by Docker Compose.
- Database backups excluded from Git.

Never commit passwords, JWT secrets, private keys, production environment files or database backups.

## Current limitations

- Real sensor hardware integration is not yet complete.
- Login rate limiting is not implemented.
- Physical probe readings cannot be attributed to individual sensor channels because the readings table has no sensor-channel foreign key.
- Deployment currently targets a single server.
- Off-site backup automation is not implemented.
- Cloud disaster recovery has not been tested on a separate server.
- Forecast and risk quality still require representative real-farm validation; the current ML evaluation is not a real-farm performance claim.
- Web reading history is bounded to the latest 500 records because the API does not offer time filters or pagination.

## Development priorities

The immediate priority is a reliable V1:

1. Stable backend and database.
2. Secure organization-based access.
3. Reliable water-quality analysis and alerts.
4. Functional mobile application.
5. Repeatable deployment and backup procedures.

Advanced capabilities will be considered after the base release is stable.

## Documentation

- [Web Console](web/README.md)
- [Web Architecture](docs/web-architecture.md)

- [Deployment Runbook](docs/deploy.md)
- [Multi-tenancy Guide](backend/README_MULTITENANCY.md)

## License

No open-source license has been added yet. All rights remain with the project owner unless a license is explicitly provided.
