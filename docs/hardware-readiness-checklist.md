# Hardware Readiness Checklist

- [x] Channel contract documented (`dissolved_oxygen` `0–25 mg/L`, `temperature` `0–50 degC`, `ph` `0–14`, `ammonia_tan` `0–20 mg/L`).
- [x] Gateway reference client (`backend/app/gateway_client.py`) enforces MQTT 5 + TLS 1.2/1.3 (`ssl.CERT_REQUIRED`, `check_hostname=True`).
- [x] Bounded WAL-mode `SQLiteOutbox` (`AQUANEXUS_MQTT_MAX_OUTBOX_ROWS=10000`, FIFO `created_at ASC, rowid ASC`).
- [x] One-time `aqd_...` credential lifecycle, per-device topic ACLs, and `7d` `stale_message` replay check verified.
- [ ] Physical DO, temperature, pH, and TAN probes procured and wired.
- [ ] Edge gateway host provisioned with `AQUANEXUS_*` environment variables and trusted CA certificate.
- [ ] Bench calibration against handheld reference instruments recorded (`POST /sensors/{id}/calibrations`).
- [ ] 30+ minute physical WAN outage and power-cycle test completed on real hardware.
