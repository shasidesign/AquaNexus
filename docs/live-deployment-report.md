# Live Deployment Report

- **Live cloud deployment**: **NOT VERIFIED / BLOCKED** — no authorized cloud VM, domain, DNS access, or commercial EMQX license was provided.
- **Local Docker deployment**: **VERIFIED** — all 9 Compose services (`db`, `broker`, `api`, `mqtt-worker`, `health-worker`, `forecast-worker`, `risk-worker`, `notification-worker`, `caddy`) running healthy on isolated `aquasentinel_backend` (`internal: true`) + `aquasentinel_web_ingress` + `aquasentinel_mqtt_ingress`.
- **Deployment automation**: [`.github/workflows/deploy.yml`](../.github/workflows/deploy.yml) updated with pre-deploy `pg_dump -Fc` backup, full 6-image build, `alembic upgrade head`, and 9-service startup.
- **Next step when host is provisioned**: Follow [`docs/production-deployment.md`](production-deployment.md).
