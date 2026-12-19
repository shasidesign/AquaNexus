"""Level 6 real-sensor integration, gateway bounding, fault-vs-DO-override, and real-CSV validation tests."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest

from app.db import SessionLocal
from app.gateway_client import SQLiteOutbox
from app.services.mqtt_telemetry import process_mqtt_message


def _setup_pond_and_device(client, suffix: str):
    email = f"l6-{suffix}@example.test"
    password = "StrongFieldPass-2026!"
    assert client.post("/auth/register", json={"email": email, "password": password, "role": "admin"}).status_code == 201
    token = client.post("/auth/login", data={"username": email, "password": password}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    farm = client.post("/farms", headers=headers, json={"name": f"L6 Farm {suffix}"}).json()
    pond = client.post("/ponds", headers=headers, json={
        "farm_id": farm["id"],
        "name": f"L6 Pond {suffix}",
        "species": "nile_tilapia",
        "operational_priority": "high",
    }).json()
    device = client.post("/devices", headers=headers, json={
        "pond_id": pond["id"],
        "name": f"Gateway {suffix}",
        "serial_number": f"GW-{suffix}",
    }).json()
    return headers, farm, pond, device


def test_gateway_sqlite_outbox_bounds_offline_backlog(tmp_path):
    outbox = SQLiteOutbox(str(tmp_path / "outbox.sqlite3"), max_rows=3)
    try:
        ids = [uuid4() for _ in range(5)]
        for idx, mid in enumerate(ids):
            outbox.enqueue(mid, "aquanexus/v1/devices/test/telemetry", f'{{"seq":{idx}}}'.encode("utf-8"))

        pending = outbox.pending(limit=10)
        assert len(pending) == 3
        assert [row[0] for row in pending] == [str(mid) for mid in ids[2:]]

        outbox.acknowledge(str(ids[2]))
        assert len(outbox.pending(limit=10)) == 2
    finally:
        outbox.close()


def test_mqtt_pipeline_handles_valid_duplicate_delayed_invalid_and_unknown_device(client):
    headers, _farm, pond, device = _setup_pond_and_device(client, "pipeline")
    device_id = device["device"]["id"]
    topic = f"aquanexus/v1/devices/{device_id}/telemetry"
    now = datetime.now(timezone.utc)

    # 1. Valid non-simulated telemetry
    msg_id = str(uuid4())
    valid_payload = json.dumps({
        "message_id": msg_id,
        "sent_at": now.isoformat(),
        "sequence_number": 1,
        "readings": [{
            "ts": (now - timedelta(minutes=15)).isoformat(),
            "temperature": 27.5,
            "dissolved_oxygen": 6.4,
            "ph": 7.4,
            "ammonia_tan": 0.25,
        }],
        "simulated": False,
    }).encode("utf-8")

    with SessionLocal() as db:
        out1 = process_mqtt_message(topic, valid_payload, db)
        assert out1.status == "processed"
        # 2. Duplicate message_id
        out_dup = process_mqtt_message(topic, valid_payload, db)
        assert out_dup.status == "duplicate"

    # 3. Delayed / out-of-order reading (older timestamp within 7d window)
    delayed_payload = json.dumps({
        "message_id": str(uuid4()),
        "sent_at": (now - timedelta(hours=2)).isoformat(),
        "sequence_number": 2,
        "readings": [{
            "ts": (now - timedelta(hours=2)).isoformat(),
            "temperature": 26.8,
            "dissolved_oxygen": 6.1,
            "ph": 7.3,
            "ammonia_tan": 0.2,
        }],
        "simulated": False,
    }).encode("utf-8")

    with SessionLocal() as db:
        out_del = process_mqtt_message(topic, delayed_payload, db)
        assert out_del.status == "processed"

    # 4. Invalid out-of-range reading retained for audit
    invalid_payload = json.dumps({
        "message_id": str(uuid4()),
        "sent_at": now.isoformat(),
        "sequence_number": 3,
        "readings": [{
            "ts": now.isoformat(),
            "temperature": 120.0,
            "dissolved_oxygen": 6.0,
            "ph": 7.2,
            "ammonia_tan": 0.2,
        }],
        "simulated": False,
    }).encode("utf-8")

    with SessionLocal() as db:
        out_inv = process_mqtt_message(topic, invalid_payload, db)
        assert out_inv.status == "processed"

    readings = client.get(f"/ponds/{pond['id']}/readings", headers=headers).json()
    assert len(readings) == 3
    assert any(r["quality"] == "invalid_range" for r in readings)
    assert all(r["is_simulated"] is False for r in readings)

    # 5. Unknown device rejected
    with SessionLocal() as db:
        out_unk = process_mqtt_message(f"aquanexus/v1/devices/{uuid4()}/telemetry", valid_payload, db)
        assert out_unk.status == "rejected"
        assert out_unk.failure_code == "unknown_or_inactive_device"


def test_critical_do_override_fires_despite_unrelated_ph_sensor_fault(client):
    headers, _farm, pond, device = _setup_pond_and_device(client, "do-override")
    device_id = device["device"]["id"]
    topic = f"aquanexus/v1/devices/{device_id}/telemetry"
    now = datetime.now(timezone.utc)

    # pH=99.0 is physically invalid (sensor fault), while DO=1.2 mg/L is critical hypoxia
    payload = json.dumps({
        "message_id": str(uuid4()),
        "sent_at": now.isoformat(),
        "sequence_number": 10,
        "readings": [{
            "ts": now.isoformat(),
            "temperature": 28.0,
            "dissolved_oxygen": 1.2,
            "ph": 99.0,
            "ammonia_tan": 0.3,
        }],
        "simulated": False,
    }).encode("utf-8")

    with SessionLocal() as db:
        outcome = process_mqtt_message(topic, payload, db)
        assert outcome.status == "processed"

    alerts = client.get(f"/alerts?pond_id={pond['id']}", headers=headers).json()
    water_critical = [a for a in alerts if a["kind"] == "water" and a["severity"] == "critical"]
    assert len(water_critical) >= 1


def test_sensor_calibration_and_missing_data_never_marked_healthy(client):
    headers, _farm, pond, device = _setup_pond_and_device(client, "sensor-cal")
    device_id = device["device"]["id"]

    sensor = client.post("/sensors", headers=headers, json={
        "device_id": device_id,
        "parameter": "dissolved_oxygen",
        "channel_code": "do-probe-1",
        "unit": "mg/L",
        "min_valid_value": 0.0,
        "max_valid_value": 25.0,
        "calibration_interval_days": 30,
    })
    assert sensor.status_code == 201, sensor.text
    sensor_id = sensor.json()["id"]

    # Missing DO reading must never yield a healthy sensor score
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        process_mqtt_message(
            f"aquanexus/v1/devices/{device_id}/telemetry",
            json.dumps({
                "message_id": str(uuid4()),
                "sent_at": now.isoformat(),
                "sequence_number": 1,
                "readings": [{
                    "ts": now.isoformat(),
                    "temperature": 27.0,
                    "dissolved_oxygen": None,
                    "ph": 7.4,
                    "ammonia_tan": 0.2,
                }],
                "simulated": False,
            }).encode("utf-8"),
            db,
        )

    health = client.get(f"/sensors/{sensor_id}/health", headers=headers).json()
    assert health["status"] != "healthy"

    # Record a passing calibration
    cal = client.post(f"/sensors/{sensor_id}/calibrations", headers=headers, json={
        "calibration_date": now.isoformat(),
        "result": "pass",
        "reference_value": 8.20,
        "observed_value": 8.15,
        "tolerance": 0.20,
        "performed_by": "field-tech",
        "notes": "Two-point air-saturated water calibration",
    })
    assert cal.status_code == 201, cal.text
    assert cal.json()["result"] == "pass"


def test_real_public_sensor_csv_ingests_with_fault_masking(client):
    csv_path = Path(__file__).resolve().parents[2] / "data" / "archive" / "IoTpond1.csv"
    if not csv_path.exists():
        pytest.skip("Public Udanor et al. dataset (data/archive/IoTpond1.csv) not present")

    from aquasentinel_ml.realdata import load_sensor_csv, quality_report

    df = load_sensor_csv(csv_path, pond_id="IoTpond1", max_days=3.0)
    assert len(df) > 0
    report = quality_report(df)
    assert not report.empty

    headers, _farm, pond, device = _setup_pond_and_device(client, "real-csv")
    sample_rows = []
    for _, row in df.head(48).iterrows():
        sample_rows.append({
            "ts": row["timestamp"].isoformat(),
            "temperature": None if row["temperature"] != row["temperature"] else float(row["temperature"]),
            "dissolved_oxygen": None if row["dissolved_oxygen"] != row["dissolved_oxygen"] else float(row["dissolved_oxygen"]),
            "ph": None if row["ph"] != row["ph"] else float(row["ph"]),
            "ammonia_tan": None if row["ammonia_tan"] != row["ammonia_tan"] else float(row["ammonia_tan"]),
        })

    with SessionLocal() as db:
        outcome = process_mqtt_message(
            f"aquanexus/v1/devices/{device['device']['id']}/telemetry",
            json.dumps({
                "message_id": str(uuid4()),
                "sent_at": datetime.now(timezone.utc).isoformat(),
                "sequence_number": 1,
                "readings": sample_rows,
                "simulated": False,
            }).encode("utf-8"),
            db,
        )
        assert outcome.status == "processed"

    stored = client.get(f"/ponds/{pond['id']}/readings?limit=100", headers=headers).json()
    assert len(stored) > 0
