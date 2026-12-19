# External Integrations Status & Configuration

- **SMTP Email ([`backend/app/services/notification_providers.py`](../backend/app/services/notification_providers.py))**:
  - Strict TLS enforced (`SMTP_SSL` or `STARTTLS`; plaintext rejected with `smtp_tls_required`).
  - Missing `SMTP_HOST` / `SMTP_FROM_ADDRESS` fails safely (`provider_not_configured`).
  - Passwords held in `SecretStr`, never logged; `4xx` responses retry, `5xx`/auth failures mark permanent.
  - Local tests: **VERIFIED** (`test_external_integrations.py`). Live SMTP delivery: **NOT VERIFIED** (credentials required).
- **Expo Push ([`backend/app/services/notification_providers.py`](../backend/app/services/notification_providers.py))**:
  - HTTPS enforced by `Settings` validator; bounded `1 MiB` response read.
  - `DeviceNotRegistered` marks `invalid_destination=True`; `MessageRateExceeded` / `429` / `5xx` retry cleanly.
  - Local tests: **VERIFIED** (`test_external_integrations.py`). Live push receipt: **NOT VERIFIED** (Expo token & physical device required).
- **SMS (`SMSProvider`)**: Extension stub only (`sms_provider_not_configured`).
- **EMQX Enterprise 6.3.3 ([`backend/app/services/mqtt_management.py`](../backend/app/services/mqtt_management.py))**:
  - Best-effort private client disconnect uses URL-encoded `client_id` and `3.0s` timeout; authz callback remains authoritative for revocation.
  - Local single-node Community License active; TLS 1.3 (`8883`) handshake verified.
  - Hosted multi-tenant commercial deployment requires a commercial license via [`docker-compose.production.yml`](../docker-compose.production.yml) (`EMQX_LICENSE_FILE`): **PENDING**.
