# Production Environment Variables

See [`.env.production.example`](../.env.production.example) for the complete placeholder template. Never commit `.env` or secret files.

- **Database**: `POSTGRES_USER`, `POSTGRES_PASSWORD` (alphanumeric only), `POSTGRES_DB`.
- **Secrets (distinct `>=32` bytes)**: `JWT_SECRET`, `DEVICE_TOKEN_PEPPER`, `MQTT_CALLBACK_SECRET`, `MQTT_WORKER_PASSWORD`, `MQTT_MANAGEMENT_KEY`, `MQTT_MANAGEMENT_SECRET`, `MQTT_NODE_COOKIE`.
- **TLS & EMQX**: `MQTT_PUBLIC_HOSTNAME`, `MQTT_CERT_DIR`, `EMQX_API_KEYS_FILE`, `EMQX_LICENSE_FILE` (with `COMPOSE_FILE=docker-compose.yml:docker-compose.production.yml`).
- **Web & API**: `ENVIRONMENT=production`, `ALLOW_BOOTSTRAP_ADMIN=false`, `SITE_ADDRESS`, `WEB_ALLOWED_ORIGINS` (exact HTTPS JSON array), `VITE_API_URL` (public build-time web URL only; no secrets).
- **Safety & Limits**: `CRITICAL_DO_MG_L` (default `2.0`), `AUTH_RATE_LIMIT_MAX_REQUESTS`, `API_RATE_LIMIT_MAX_REQUESTS`, `MAX_REQUEST_BODY_BYTES`, `MQTT_MAX_MESSAGE_AGE_SECONDS`.
- **Optional Providers**: `SMTP_*` (STARTTLS or SSL), `EXPO_PUSH_URL`, `EXPO_RECEIPT_URL`, `EXPO_ACCESS_TOKEN`.
