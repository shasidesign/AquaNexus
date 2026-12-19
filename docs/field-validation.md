# AquaNexus Field Validation & Hardware Integration Protocol

## 1. Supported Sensor Interfaces & Measurement Contract

AquaNexus ingests four core water-quality channels per pond at a nominal 15-minute cadence (irregular timestamps are preserved without synthetic resampling):

| Channel Key | Stored Field | Unit | Valid Physical Range | Notes |
|---|---|---|---|---|
| `temperature` | `temperature` | `degC` | `0` to `50` | Water temperature |
| `dissolved_oxygen` | `dissolved_oxygen` | `mg/L` | `0` to `25` | Critical safety override channel (`CRITICAL_DO_MG_L`, default `2.0 mg/L`) |
| `ph` | `ph` | `pH` | `0` to `14` | Acidity/alkalinity |
| `ammonia` | `ammonia_tan` | `mg/L` | `0` to `20` | Total Ammonia Nitrogen (TAN) |

**Hardware Limitation Note**: Because `readings` stores one value per pond/parameter/timestamp without a `sensor_id` foreign key, a gateway may have only one active or maintenance sensor channel per parameter.

## 2. Gateway & MQTT Connection Requirements

- **Protocol**: MQTT 5 over TLS 1.2/1.3 on port `8883` (`ssl.CERT_REQUIRED`, `check_hostname=True`).
- **Topic**: `aquanexus/v1/devices/<device_uuid>/telemetry` (`QoS 1`, `retain=false`).
- **Client ID**: `aquanexus-device-<device_uuid>`.
- **Credentials**: One-time `aqd_<credential_id>.<secret>` issued by `POST /devices` or `POST /devices/{id}/credentials/rotate`.
- **Offline Buffering**: [`backend/app/gateway_client.py`](file:///c:/Projects/aquasentinel/backend/app/gateway_client.py) uses a WAL-mode `SQLiteOutbox` bounded to `AQUANEXUS_MQTT_MAX_OUTBOX_ROWS` (default `10,000` messages) and max `32` in-flight QoS 1 publishes on reconnect.
- **Replay Window**: Messages with `sent_at` older than `MQTT_MAX_MESSAGE_AGE_SECONDS` (default `7d`) are rejected as `stale_message`; duplicate `message_id` payloads are idempotent (`duplicate`).

## 3. Repeatable Real-Farm Installation & Validation Checklist

1. **Provision Organization, Farm & Pond**: Create via `POST /organizations`, `POST /farms`, `POST /ponds` (set `species`, `life_stage`, `operational_priority`).
2. **Provision Gateway**: `POST /devices` -> securely store the one-time `aqd_...` credential on the gateway host (`AQUANEXUS_DEVICE_ID`, `AQUANEXUS_DEVICE_CREDENTIAL`, `AQUANEXUS_MQTT_HOST`, `AQUANEXUS_MQTT_CA_FILE`).
3. **Register Sensor Channels & Calibrate**: `POST /sensors` for each probe, configure hardware/stuck/rate/noise thresholds (`PATCH /sensors/{id}`), and record initial calibration (`POST /sensors/{id}/calibrations`).
4. **Verify Live Telemetry**: Confirm gateway `last_seen_at` updates, readings appear in `GET /ponds/{id}/readings` (`is_simulated=false`), and sensor health leaves `unknown` once `min_samples` is reached.
5. **Verify Faults & Safety**:
   - Disconnect one probe or inject out-of-range value -> confirm `quality="invalid"` and sensor health alert without suppressing `CRITICAL_DO_MG_L` water alerts.
   - Disconnect gateway WAN for 30+ min -> confirm `SQLiteOutbox` buffers locally and drains cleanly on reconnect without duplicate alerts.
6. **Verify Operator Loop**: Acknowledge/resolve/mark false alarm in Web or Mobile app and verify `alerts` + `audit_logs` + `notifications`.

## 4. Troubleshooting & Recovery

- **Broker rejects device (`Not authorized`)**: Verify `client_id == aquanexus-device-<device_uuid>`, active credential, and exact topic `aquanexus/v1/devices/<device_uuid>/telemetry`.
- **TLS handshake failure**: Ensure `secrets/mqtt/server.crt` covers `MQTT_PUBLIC_HOSTNAME` SAN and gateway trusts the CA chain.
- **Stale/offline gateway**: Inspect `GET /health/devices/{device_id}` and `docker compose logs mqtt-worker broker`.

## 5. Current Validation Status

- **Software & Public Benchmark CSV**: Verified via automated tests (`test_level6_validation.py`, `run_real.py` on Udanor et al. 2022 `IoTpond*.csv`).
- **Physical Farm & Hardware**: **NOT VERIFIED** — no physical farm gateway or live water-quality probes were attached during this validation pass.
