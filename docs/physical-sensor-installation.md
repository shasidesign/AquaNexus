# Physical Sensor & Gateway Readiness Specification

AquaNexus defines a software/telemetry interface contract rather than certifying specific commercial probe models. No vendor prices or unverified hardware certifications are claimed.

## 1. Sensor Channel Specification Matrix
| Channel (`parameter`) | Stored Field | Unit | Valid Physical Range | Default Sampling | Interface Expectation | Failure Behavior |
|---|---|---|---|---|---|---|
| `dissolved_oxygen` | `dissolved_oxygen` | `mg/L` | `0–25` | `900s` (15 min) | Submerged optical/galvanic DO probe via edge gateway (RS-485/Modbus, 4–20 mA, or ADC) | Invalid/missing values flagged; **critical override (`DO < CRITICAL_DO_MG_L`, default `2.0 mg/L`) fires independently of other probe faults** |
| `temperature` | `temperature` | `degC` | `0–50` | `900s` (15 min) | Waterproof thermistor/RTD probe | Out-of-range stored as `invalid_range` and excluded from training |
| `ph` | `ph` | `pH` | `0–14` | `900s` (15 min) | Glass/ISFET immersion pH probe | Fault never suppresses a valid critical DO alert |
| `ammonia` | `ammonia_tan` | `mg/L` | `0–20` | `900s` (15 min) | Direct aqueous **TAN** analyzer/ISE only | **Do not substitute gas-sensor proxies** (see Udanor et al. 2022 limits); unionized `NH3` is derived in ML only from valid aqueous TAN, pH, and temperature |

**Traceability Constraint**: `readings` stores one value per pond/parameter/timestamp without a `sensor_id` foreign key; register only one active/maintenance channel per parameter per gateway.

## 2. Gateway Requirements ([`backend/app/gateway_client.py`](../backend/app/gateway_client.py))
- **Protocol**: MQTT 5 over TLS 1.2/1.3 (`8883`), `ssl.CERT_REQUIRED`, `check_hostname=True`.
- **Identity & Auth**: `client_id = aquanexus-device-<device_uuid>`, one-time `aqd_<credential_id>.<secret>`, topic `aquanexus/v1/devices/<device_uuid>/telemetry` (`QoS 1`, `retain=false`).
- **Offline Buffering**: WAL-mode `SQLiteOutbox` bounded to `AQUANEXUS_MQTT_MAX_OUTBOX_ROWS` (default `10,000`), FIFO eviction (`created_at ASC, rowid ASC`), max `32` in-flight publishes on reconnect.
- **Time Sync**: NTP-synchronized UTC required; `sent_at > +5 min` future or `> 7d` stale rejected.

## 3. Calibration, Maintenance & Troubleshooting
- **Initial & Periodic Calibration**: Compare against calibrated handheld reference instruments and record via `POST /sensors/{id}/calibrations` (`calibration_date`, `result="pass"|"fail"`, `reference_value`, `observed_value`, `tolerance`).
- **Maintenance**: Mark channel `maintenance` via `POST /sensors/{id}/maintenance` before cleaning/replacing probes; resume via `/resume` or retire via `/retire`.
- **Status**: Hardware procurement, wiring, bench calibration, and live field testing are **NOT VERIFIED** (no physical probes/gateway available locally).
