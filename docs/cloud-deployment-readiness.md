# Cloud & Staging Deployment Readiness

## 1. Resource Sizing (Derived from [`docker-compose.yml`](../docker-compose.yml))
Sum of configured container limits across application services (excluding `db` and `broker` headroom):
- `api`: `1.0` CPU, `1g` RAM
- `forecast-worker`: `1.0` CPU, `1g` RAM
- `risk-worker`: `1.0` CPU, `768m` RAM
- `mqtt-worker`: `0.75` CPU, `512m` RAM
- `health-worker`: `0.75` CPU, `512m` RAM
- `notification-worker`: `0.75` CPU, `512m` RAM
- `caddy`: `0.5` CPU, `256m` RAM
- **Subtotal (app + workers + proxy)**: `5.75` vCPU limits, `~4.6 GiB` RAM limits (plus TimescaleDB `pg16` & EMQX `6.3.3`).
- **Recommended VM**:
  - **Staging / pilot**: `2+` vCPU, `4 GiB` RAM + `2 GiB` swap, `40+ GiB` SSD (burstable limits).
  - **Production**: `4+` vCPU, `8 GiB` RAM, `80+ GiB` SSD with daily off-host backup storage.

## 2. Firewall & Exposure Matrix
- **Allow inbound**: `22/tcp` (SSH key only), `80/tcp` & `443/tcp` (Caddy HTTPS), `8883/tcp` (EMQX MQTT TLS).
- **Keep private (`aquasentinel_backend`, `internal: true`)**: PostgreSQL `5432`, EMQX dashboard/API `18083`, EMQX internal `1884`, worker metrics `9101–9105`, API `/metrics` and `/internal/mqtt/*` (blocked with `404` by Caddy).

## 3. Verified Production Build Finding
- Running `npm --prefix web run build` **without** `VITE_API_URL` embeds the fallback `http://localhost:8000` in `web/dist/assets/index-BGqygObF.js`. **No backend secrets** were found in the bundle.
- **Mandatory production build command**: Set `VITE_API_URL=https://<SITE_ADDRESS>` before building the production web bundle.

## 4. Staging → Production Gate Checklist
- [x] `docker compose config --quiet`, `no-new-privileges:true`, resource limits, and Caddy `404` blocks verified.
- [x] Pre-deploy `pg_dump -Fc` backup integrated into [`.github/workflows/deploy.yml`](../.github/workflows/deploy.yml) and verified with TimescaleDB restore hooks.
- [ ] Authorized staging/production VM, DNS (`SITE_ADDRESS`, `MQTT_PUBLIC_HOSTNAME`), and trusted CA certs provisioned.
- [ ] Commercial EMQX license attached via [`docker-compose.production.yml`](../docker-compose.production.yml) (`EMQX_LICENSE_FILE`).
- [ ] Production web bundle rebuilt with `VITE_API_URL=https://<SITE_ADDRESS>`.
- [ ] External SMTP / Expo Push credentials configured if external delivery is enabled.
