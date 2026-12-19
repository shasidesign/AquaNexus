# Production Architecture

- **Public ingress**: Caddy (`80`/`443`, automatic HTTPS, HSTS, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`) reverse-proxying to `api:8000` and blocking `/internal/mqtt/*` and `/metrics` with `404`. EMQX TLS listener on `8883` (`tlsv1.2`/`tlsv1.3`).
- **Private backend network (`aquasentinel_backend`, `internal: true`)**: TimescaleDB (`pg16`, unpublished), FastAPI (`api`, non-root `app` user, `--workers 1` for in-process `PondEngine` LRU), EMQX internal listener (`1884`), and 5 workers (`mqtt-worker` `:9101`, `health-worker` `:9102`, `forecast-worker` `:9103`, `risk-worker` `:9104`, `notification-worker` `:9105`).
- **Security controls**: `no-new-privileges:true`, CPU/memory limits on all Compose services, `WEB_ALLOWED_ORIGINS` CORS allowlist, `jti`/`iss`/`aud` JWTs + `revoked_tokens`, auth/API rate limiting, `2 MiB` body limit, `X-Request-ID` correlation, and stale-message MQTT replay rejection (`7d`).
- **Hosted EMQX licensing**: Use `COMPOSE_FILE=docker-compose.yml:docker-compose.production.yml` with a commercial license file mounted at `EMQX_LICENSE_FILE`.
