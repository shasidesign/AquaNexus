# Virtual Sensor & MQTT Testing

## Simulator
[`backend/scripts/virtual_sensor_simulator.py`](../backend/scripts/virtual_sensor_simulator.py) reuses the existing `GatewayClient`, `SQLiteOutbox`, and `process_mqtt_message` pipeline without creating a parallel MQTT architecture. All emitted envelopes carry `simulated=True`, monotonic `sequence_number`, and UUID `message_id`.

## Dry-Run Local Verification (Isolated SQLite)
```powershell
.\.venv\Scripts\python.exe backend\scripts\virtual_sensor_simulator.py --dry-run-local
```
Verified scenarios:
- `valid` → `processed`
- `duplicate` → first `processed`, second `duplicate`
- `missing` (`dissolved_oxygen=None`) → `processed` (never treated as healthy)
- `stale` (`sent_at` > 7d old) → `rejected` (`stale_message`)
- `critical_do_with_ph_fault` (`DO=1.3 mg/L`, `pH=99.0`) → `processed`, raised `critical_water_alerts: 1`

## Live MQTT 5 over TLS Mode
Set `AQUANEXUS_DEVICE_ID`, `AQUANEXUS_DEVICE_CREDENTIAL`, `AQUANEXUS_MQTT_HOST`, `AQUANEXUS_MQTT_PORT=8883`, and `AQUANEXUS_MQTT_CA_FILE`, then run without `--dry-run-local`. Never point virtual test traffic at production organizations.
