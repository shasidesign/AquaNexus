from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from threading import Barrier
from threading import Thread
from urllib.request import urlopen
from uuid import uuid4

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.device_security import issue_credential
from app.db import SessionLocal
from app.models import (
    Base, Device, Farm, Organization, OrganizationMembership, Pond, Reading, SensorCalibration,
    SensorChannel, SensorHealthConfiguration, SensorHealthEvent, SensorHealthState, User,
)
from app.services.sensor_diagnostics import diagnose_sensor
from app.services.sensor_health import evaluate_sensor_channel
from app.services.mqtt_telemetry import process_mqtt_message
import json
from app.health_worker import HealthHandler, HealthWorker


def _channel(**overrides):
    values = {
        "id": uuid4(), "device_id": uuid4(), "parameter": "dissolved_oxygen",
        "status": "active", "expected_sampling_interval_seconds": 900,
        "stale_threshold_seconds": 1800, "stale_grace_seconds": 300,
        "configuration_version": 1, "calibration_status": "unknown",
        "stuck_min_samples": 8, "stuck_min_duration_seconds": 3600,
        "stuck_consecutive_evaluations": 3, "rate_consecutive_evaluations": 2,
        "noise_min_samples": 12, "noise_min_duration_seconds": 3600, "recovery_sample_count": 3,
    }
    values.update(overrides)
    return SensorChannel(**values)


def test_diagnostics_respect_physical_ranges_staleness_and_irregular_rate():
    now = datetime(2026, 7, 1, 12, tzinfo=timezone.utc)
    channel = _channel(max_rate_per_minute=0.1, measurement_min=1.0, measurement_max=14.0)
    samples = [
        (now - timedelta(minutes=30), 7.0, "ok"),
        (now - timedelta(minutes=29), 15.0, "invalid_range"),
        (now - timedelta(minutes=1), 10.0, "ok"),
    ]

    result = diagnose_sensor(channel, samples, None, now, minimum_samples=2)
    faults = {item.fault_type: item for item in result.results}
    assert "reading_not_received" in faults
    assert "invalid_range" in faults
    assert "stale_readings" not in faults
    assert faults["rate_of_change"].evidence["elapsed_minutes"] == 29.0
    assert faults["rate_of_change"].threshold == 0.1
    assert result.last_received_at == now - timedelta(minutes=1)
    assert result.valid_count == 2
    assert result.valid_ratio == 2 / 3

    invalid_delivery = diagnose_sensor(channel, [
        (now - timedelta(hours=3), 6.0, "ok"),
        (now - timedelta(minutes=1), None, "missing"),
    ], None, now, minimum_samples=2)
    invalid_faults = {item.fault_type for item in invalid_delivery.results}
    assert "stale_valid_measurement" in invalid_faults
    assert "stale_readings" not in invalid_faults
    assert "missing_measurement" not in invalid_faults

    noise_channel = _channel(noise_mad_limit=0.1, noise_min_samples=8, noise_min_duration_seconds=3600)
    noisy = [(now - timedelta(minutes=15 * (7 - index)), float(index % 2 * 10), "ok") for index in range(8)]
    assert "excessive_noise" in {item.fault_type for item in diagnose_sensor(
        noise_channel, noisy, None, now, minimum_samples=8).results}
    closely_spaced = [(now - timedelta(seconds=7 - index), float(index % 2 * 10), "ok") for index in range(8)]
    assert "excessive_noise" not in {item.fault_type for item in diagnose_sensor(
        noise_channel, closely_spaced, None, now, minimum_samples=8).results}


def test_diagnostics_do_not_infer_drift_without_calibration_evidence_and_score_is_explainable():
    now = datetime(2026, 7, 1, 12, tzinfo=timezone.utc)
    channel = _channel()
    stable = [(now - timedelta(minutes=15 * i), 6.0, "ok") for i in reversed(range(8))]

    result = diagnose_sensor(channel, stable, None, now, minimum_samples=8)
    assert result.score == 100.0
    assert result.confidence == 1.0
    assert result.sufficient_data
    assert not {item.fault_type for item in result.results} & {
        "calibration_drift", "stuck_reading", "rate_of_change", "excessive_noise",
    }

    insufficient = diagnose_sensor(channel, stable[:3], None, now, minimum_samples=8)
    assert insufficient.score is None
    assert insufficient.confidence == 0.375
    assert not insufficient.sufficient_data

    channel.calibration_due_date = now + timedelta(days=5)
    channel.calibration_status = "due"
    due = diagnose_sensor(channel, stable, None, now, minimum_samples=8)
    assert "calibration_due" in {item.fault_type for item in due.results}
    assert due.score == 94.0

    channel.calibration_due_date = now - timedelta(days=2)
    channel.calibration_status = "overdue"
    overdue = diagnose_sensor(channel, stable, None, now, minimum_samples=8)
    assert "calibration_overdue" in {item.fault_type for item in overdue.results}
    assert overdue.score == 88.0

    channel.calibration_status = "failed"
    failed = diagnose_sensor(channel, stable, None, now, minimum_samples=8)
    assert "calibration_failed" in {item.fault_type for item in failed.results}
    assert failed.score == 85.0

    channel.calibration_status = "current"
    calibration = SensorCalibration(
        id=uuid4(), sensor_id=channel.id, organization_id=1,
        calibration_date=now, result="fail", reference_value=7.0,
        observed_value=7.5, tolerance=0.2, recorded_by_user_id=1,
    )
    drift = diagnose_sensor(channel, stable, calibration, now, minimum_samples=8)
    drift_result = next(item for item in drift.results if item.fault_type == "calibration_drift")
    assert drift_result.evidence["absolute_difference"] == 0.5
    assert drift_result.threshold == 0.2


def _seed_health_database(engine):
    with Session(engine) as db:
        organization = Organization(name=f"Health Org {uuid4()}")
        user = User(email=f"health-{uuid4()}@example.test", password_hash="test", role="admin")
        db.add_all([organization, user])
        db.flush()
        farm = Farm(organization_id=organization.id, name="Health Farm")
        db.add(farm)
        db.flush()
        pond = Pond(farm_id=farm.id, name="Health Pond")
        db.add(pond)
        db.flush()
        device = Device(organization_id=organization.id, pond_id=pond.id, name="Health gateway",
                        serial_number=f"HEALTH-{uuid4()}", status="active", created_by_user_id=user.id)
        db.add(device)
        db.flush()
        channel = SensorChannel(
            device_id=device.id, parameter="dissolved_oxygen", status="active",
            expected_sampling_interval_seconds=900, stale_threshold_seconds=1800, stale_grace_seconds=300,
            configuration_version=1, calibration_status="unknown", stuck_tolerance=0.001,
            stuck_min_samples=8, stuck_min_duration_seconds=3600, stuck_consecutive_evaluations=3,
            rate_consecutive_evaluations=2, noise_min_samples=12, recovery_sample_count=3,
            noise_min_duration_seconds=3600,
        )
        db.add(channel)
        db.flush()
        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        for index in range(8):
            db.add(Reading(pond_id=pond.id, ts=now - timedelta(minutes=15 * (7 - index)),
                           temperature=25, dissolved_oxygen=6.0, ph=7.5,
                           ammonia_tan=0.2, is_simulated=False, quality="ok"))
        db.commit()
        return organization.id, user.id, pond.id, device.id, channel.id, now


def test_persistent_evaluation_uses_hysteresis_and_repeated_evaluation_is_idempotent(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'sensor-health.sqlite').as_posix()}",
                           connect_args={"timeout": 10})
    Base.metadata.create_all(engine)
    try:
        _, _, _, _, sensor_id, anchor = _seed_health_database(engine)
        with Session(engine) as db:
            for _ in range(2):
                state = evaluate_sensor_channel(db, sensor_id, now=anchor + timedelta(hours=2))
                assert state.status in {"degraded", "healthy"}
                assert db.scalar(select(SensorHealthEvent).where(
                    SensorHealthEvent.sensor_id == sensor_id,
                    SensorHealthEvent.fault_type == "stuck_reading",
                )) is None

        # A distinct, later sample advances the configured consecutive-evaluation
        # requirement; retries at the same timestamp do not advance it.
        for offset in (15, 30):
            with Session(engine) as db:
                channel = db.get(SensorChannel, sensor_id)
                pond = db.get(Pond, db.get(Device, channel.device_id).pond_id)
                db.add(Reading(pond_id=pond.id, ts=anchor + timedelta(minutes=offset),
                               temperature=25, dissolved_oxygen=6.0, ph=7.5,
                               ammonia_tan=0.2, is_simulated=False, quality="ok"))
                db.commit()
                evaluate_sensor_channel(db, sensor_id, now=anchor + timedelta(hours=2))
                evaluate_sensor_channel(db, sensor_id, now=anchor + timedelta(hours=2))
        with Session(engine) as db:
            events = db.scalars(select(SensorHealthEvent).where(
                SensorHealthEvent.sensor_id == sensor_id,
                SensorHealthEvent.fault_type == "stuck_reading",
                SensorHealthEvent.status == "active",
            )).all()
            assert len(events) == 1
            assert events[0].recovery_count == 0
            state = db.get(SensorHealthState, sensor_id)
            assert state.status == "fault_suspected"
        for offset, value in ((45, 6.1), (60, 6.2), (75, 6.3)):
            with Session(engine) as db:
                channel = db.get(SensorChannel, sensor_id)
                pond = db.get(Pond, db.get(Device, channel.device_id).pond_id)
                db.add(Reading(pond_id=pond.id, ts=anchor + timedelta(minutes=offset),
                               temperature=25, dissolved_oxygen=value, ph=7.5,
                               ammonia_tan=0.2, is_simulated=False, quality="ok"))
                db.commit()
                evaluate_sensor_channel(db, sensor_id, now=anchor + timedelta(hours=2))
        with Session(engine) as db:
            history = db.scalars(select(SensorHealthEvent).where(
                SensorHealthEvent.sensor_id == sensor_id,
                SensorHealthEvent.fault_type == "stuck_reading",
            )).all()
            assert len(history) == 1
            assert history[0].status == "resolved"
            assert history[0].recovery_count == 3
    finally:
        engine.dispose()


def test_concurrent_health_evaluations_serialize_and_keep_one_active_event(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'sensor-health-race.sqlite').as_posix()}",
                           connect_args={"timeout": 10})
    Base.metadata.create_all(engine)
    try:
        _, _, _, _, sensor_id, anchor = _seed_health_database(engine)
        with Session(engine) as db:
            channel = db.get(SensorChannel, sensor_id)
            channel.stuck_consecutive_evaluations = 1
            db.commit()
        barrier = Barrier(2)

        def evaluate(_):
            with Session(engine) as db:
                barrier.wait()
                return evaluate_sensor_channel(db, sensor_id, now=anchor + timedelta(hours=2)).status

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(evaluate, range(2)))
        assert all(status in {"degraded", "fault_suspected", "healthy"} for status in statuses)
        with Session(engine) as db:
            events = db.scalars(select(SensorHealthEvent).where(
                SensorHealthEvent.sensor_id == sensor_id,
                SensorHealthEvent.fault_type == "stuck_reading",
                SensorHealthEvent.status == "active",
            )).all()
            assert len(events) <= 1
    finally:
        engine.dispose()


def test_passing_calibration_resolves_calibration_fault_event(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'sensor-calibration-recovery.sqlite').as_posix()}",
                           connect_args={"timeout": 10})
    Base.metadata.create_all(engine)
    try:
        org_id, user_id, _, _, sensor_id, anchor = _seed_health_database(engine)
        with Session(engine) as db:
            channel = db.get(SensorChannel, sensor_id)
            channel.calibration_status = "failed"
            db.add(SensorCalibration(sensor_id=sensor_id, organization_id=org_id,
                calibration_date=anchor - timedelta(days=1), result="fail",
                recorded_by_user_id=user_id, created_at=anchor - timedelta(minutes=1)))
            db.commit()
            evaluate_sensor_channel(db, sensor_id, now=anchor + timedelta(minutes=1))
            event = db.scalar(select(SensorHealthEvent).where(
                SensorHealthEvent.sensor_id == sensor_id,
                SensorHealthEvent.fault_type == "calibration_failed",
                SensorHealthEvent.status == "active",
            ))
            assert event is not None
            event_id = event.id

        with Session(engine) as db:
            channel = db.get(SensorChannel, sensor_id)
            channel.calibration_status = "current"
            channel.calibration_date = anchor + timedelta(minutes=2)
            channel.calibration_due_date = anchor + timedelta(days=30)
            db.add(SensorCalibration(sensor_id=sensor_id, organization_id=org_id,
                calibration_date=anchor + timedelta(minutes=2), due_date=anchor + timedelta(days=30),
                result="pass", recorded_by_user_id=user_id, created_at=anchor + timedelta(minutes=3)))
            db.commit()
            evaluate_sensor_channel(db, sensor_id, now=anchor + timedelta(minutes=4))
            event = db.get(SensorHealthEvent, event_id)
            assert event.status == "resolved"
            assert event.resolved_at == anchor + timedelta(minutes=4)
    finally:
        engine.dispose()


def test_organization_calibration_warning_configuration_is_applied(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'sensor-org-config.sqlite').as_posix()}",
                           connect_args={"timeout": 10})
    Base.metadata.create_all(engine)
    try:
        org_id, _, _, _, sensor_id, anchor = _seed_health_database(engine)
        with Session(engine) as db:
            channel = db.get(SensorChannel, sensor_id)
            channel.calibration_due_date = anchor + timedelta(days=5)
            channel.calibration_status = "current"
            config = SensorHealthConfiguration(organization_id=org_id,
                evaluation_window_hours=24, minimum_samples=8, calibration_due_warning_days=2,
                gateway_sampling_interval_seconds=900, gateway_stale_threshold_seconds=1800,
                gateway_offline_threshold_seconds=3600)
            db.add(config)
            db.commit()
            evaluate_sensor_channel(db, sensor_id, now=anchor)
            channel = db.get(SensorChannel, sensor_id)
            assert channel.calibration_status == "current"
            assert db.scalar(select(SensorHealthEvent).where(
                SensorHealthEvent.sensor_id == sensor_id,
                SensorHealthEvent.fault_type == "calibration_due",
                SensorHealthEvent.status == "active",
            )) is None
            config.calibration_due_warning_days = 7
            db.commit()
            evaluate_sensor_channel(db, sensor_id, now=anchor)
            channel = db.get(SensorChannel, sensor_id)
            assert channel.calibration_status == "due"
            assert db.scalar(select(SensorHealthEvent).where(
                SensorHealthEvent.sensor_id == sensor_id,
                SensorHealthEvent.fault_type == "calibration_due",
                SensorHealthEvent.status == "active",
            )) is not None
    finally:
        engine.dispose()


def test_sensor_health_api_registration_scoping_and_maintenance(client):
    admin_data = {"email": "sensor-admin@example.test", "password": "sensor-admin-password"}
    assert client.post("/auth/register", json=admin_data).status_code == 201
    login = client.post("/auth/login", data={"username": admin_data["email"], "password": admin_data["password"]})
    admin = {"Authorization": f"Bearer {login.json()['access_token']}"}
    operator_data = {"email": "sensor-operator@example.test", "password": "sensor-operator-password"}
    assert client.post("/auth/register", json=operator_data, headers=admin).status_code == 201
    login = client.post("/auth/login", data={"username": operator_data["email"], "password": operator_data["password"]})
    operator = {"Authorization": f"Bearer {login.json()['access_token']}"}
    farm = client.post("/farms", headers=admin, json={"name": "Sensor Farm"}).json()
    pond = client.post("/ponds", headers=admin, json={"farm_id": farm["id"], "name": "Sensor Pond"}).json()
    device_response = client.post("/devices", headers=admin, json={
        "pond_id": pond["id"], "name": "Sensor gateway", "serial_number": "SENSOR-API-1",
    })
    assert device_response.status_code == 201, device_response.text
    device_id = device_response.json()["device"]["id"]
    body = {"device_id": device_id, "parameter": "dissolved_oxygen", "expected_sampling_interval_seconds": 60,
            "stale_threshold_seconds": 120, "stale_grace_seconds": 30}
    created = client.post("/sensors", headers=admin, json=body)
    assert created.status_code == 201, created.text
    sensor_id = created.json()["id"]
    assert client.post("/sensors", headers=admin, json=body).status_code == 409
    assert client.get(f"/sensors/{sensor_id}", headers=operator).status_code == 200
    assert client.patch(f"/sensors/{sensor_id}", headers=operator, json={"stale_threshold_seconds": 300}).status_code == 403
    assert client.patch("/health/config", headers=operator, json={"minimum_samples": 12}).status_code == 403
    updated_config = client.patch("/health/config", headers=admin, json={
        "minimum_samples": 12, "evaluation_window_hours": 48,
        "gateway_sampling_interval_seconds": 60, "gateway_stale_threshold_seconds": 120,
        "gateway_offline_threshold_seconds": 300,
    })
    assert updated_config.status_code == 200, updated_config.text
    assert updated_config.json()["insufficient_data_min_samples"] == 12
    assert updated_config.json()["evaluation_window_hours"] == 48
    assert client.patch("/health/config", headers=admin, json={
        "gateway_sampling_interval_seconds": 600,
    }).status_code == 422
    inherited = client.post("/sensors", headers=admin, json={"device_id": device_id, "parameter": "temperature"})
    assert inherited.status_code == 201, inherited.text
    assert inherited.json()["expected_sampling_interval_seconds"] == 60
    assert inherited.json()["stale_threshold_seconds"] == 120
    calibration_url = f"/sensors/{sensor_id}/calibrations"
    calibration_date = datetime.now(timezone.utc).isoformat()
    assert client.post(calibration_url, headers=admin, json={
        "calibration_date": calibration_date, "result": "pass", "reference_value": 7.0,
    }).status_code == 422
    calibration = client.post(calibration_url, headers=admin, json={
        "calibration_date": calibration_date, "due_date": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
        "result": "pass", "reference_value": 7.0, "observed_value": 7.1, "tolerance": 0.2,
    })
    assert calibration.status_code == 201, calibration.text
    assert client.get(calibration_url, headers=operator).json()[0]["result"] == "pass"
    assert client.post(f"/sensors/{sensor_id}/maintenance", headers=admin).status_code == 200
    assert client.get(f"/sensors/{sensor_id}/health", headers=operator).json()["status"] == "maintenance"
    assert client.post(f"/sensors/{sensor_id}/retire", headers=admin).status_code == 200
    assert client.post(f"/sensors/{sensor_id}/resume", headers=admin).status_code == 409

    second_org = client.post("/organizations", headers=admin, json={"name": "Other Sensor Organization"})
    assert second_org.status_code == 201, second_org.text
    other_token = client.post(f"/auth/select-organization/{second_org.json()['id']}", headers=admin)
    other_headers = {"Authorization": f"Bearer {other_token.json()['access_token']}"}
    assert client.get(f"/sensors/{sensor_id}", headers=other_headers).status_code == 404


def test_https_ingestion_runs_sensor_and_gateway_health_without_suppressing_water_alerts(client):
    admin_data = {"email": "sensor-ingest-admin@example.test", "password": "sensor-ingest-password"}
    assert client.post("/auth/register", json=admin_data).status_code == 201
    login = client.post("/auth/login", data={"username": admin_data["email"], "password": admin_data["password"]})
    admin = {"Authorization": f"Bearer {login.json()['access_token']}"}
    farm = client.post("/farms", headers=admin, json={"name": "Ingest Farm"}).json()
    pond = client.post("/ponds", headers=admin, json={"farm_id": farm["id"], "name": "Ingest Pond"}).json()
    provision = client.post("/devices", headers=admin, json={
        "pond_id": pond["id"], "name": "Ingest Gateway", "serial_number": "SENSOR-INGEST-1",
    }).json()
    device_id = provision["device"]["id"]
    channel = client.post("/sensors", headers=admin, json={
        "device_id": device_id, "parameter": "dissolved_oxygen",
        "expected_sampling_interval_seconds": 900, "stale_threshold_seconds": 1800,
        "stale_grace_seconds": 300,
    })
    assert channel.status_code == 201, channel.text
    start = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(minutes=105)
    readings = [{
        "ts": (start + timedelta(minutes=15 * index)).isoformat(),
        "temperature": 24 + index * 0.01,
        "dissolved_oxygen": 0.8 + index * 0.01,
        "ph": 7.2 + index * 0.01,
        "ammonia_tan": 0.1 + index * 0.001,
    } for index in range(8)]
    response = client.post("/devices/me/readings", headers={
        "Authorization": f"Bearer {provision['credential']}"
    }, json={"readings": readings})
    assert response.status_code == 200, response.text
    assert response.json()["stored"] == 8
    summary = client.get(f"/health/devices/{device_id}", headers=admin)
    assert summary.status_code == 200, summary.text
    assert summary.json()["gateway"]["status"] == "online"
    assert summary.json()["sensors"][0]["health"]["status"] == "healthy"
    with SessionLocal() as db:
        from app.models import Alert
        assert db.scalar(select(Alert).where(Alert.pond_id == pond["id"], Alert.kind == "water")) is not None
        assert db.scalar(select(Reading).where(Reading.pond_id == pond["id"])) is not None


def test_mqtt_ingestion_runs_sensor_health_for_the_same_device_pipeline(client):
    admin_data = {"email": "sensor-mqtt-admin@example.test", "password": "sensor-mqtt-password"}
    assert client.post("/auth/register", json=admin_data).status_code == 201
    login = client.post("/auth/login", data={"username": admin_data["email"], "password": admin_data["password"]})
    admin = {"Authorization": f"Bearer {login.json()['access_token']}"}
    farm = client.post("/farms", headers=admin, json={"name": "MQTT Sensor Farm"}).json()
    pond = client.post("/ponds", headers=admin, json={"farm_id": farm["id"], "name": "MQTT Sensor Pond"}).json()
    provision = client.post("/devices", headers=admin, json={
        "pond_id": pond["id"], "name": "MQTT Sensor Gateway", "serial_number": "SENSOR-MQTT-1",
    }).json()
    device_id = provision["device"]["id"]
    channel = client.post("/sensors", headers=admin, json={
        "device_id": device_id, "parameter": "temperature",
    })
    assert channel.status_code == 201, channel.text
    message_id = str(uuid4())
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    payload = json.dumps({
        "message_id": message_id, "sent_at": datetime.now(timezone.utc).isoformat(),
        "sequence_number": 1,
        "readings": [{
            "ts": (start + timedelta(minutes=15 * index)).isoformat(),
            "temperature": 24 + index * 0.1, "dissolved_oxygen": 6 + index * 0.1,
            "ph": 7.2 + index * 0.01, "ammonia_tan": 0.1 + index * 0.001,
        } for index in range(8)],
    }, separators=(",", ":")).encode()
    with SessionLocal() as db:
        outcome = process_mqtt_message(f"aquanexus/v1/devices/{device_id}/telemetry", payload, db)
        assert outcome.status == "processed"
    health = client.get(f"/health/devices/{device_id}", headers=admin)
    assert health.status_code == 200, health.text
    assert health.json()["gateway"]["status"] == "online"
    sensor_state = client.get(f"/sensors/{channel.json()['id']}/health", headers=admin).json()
    assert sensor_state["last_received_sample_at"] == "2026-01-01T01:45:00Z"
    assert sensor_state["status"] == "degraded"


def test_health_worker_cycle_and_private_health_metrics_endpoints(client):
    worker = HealthWorker()
    worker.run_once()
    assert worker.metrics.ready
    rendered = worker.metrics.render()
    assert "aquanexus_health_sensors_healthy 0" in rendered
    assert "aquanexus_health_sensors_stale 0" in rendered
    assert "aquanexus_health_gateways_offline 0" in rendered
    assert "aquanexus_health_events_active 0" in rendered
    HealthHandler.metrics = worker.metrics
    server = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urlopen(f"http://127.0.0.1:{server.server_port}/health/live", timeout=2) as response:
            assert response.status == 200
        with urlopen(f"http://127.0.0.1:{server.server_port}/health/ready", timeout=2) as response:
            assert response.status == 200
        with urlopen(f"http://127.0.0.1:{server.server_port}/metrics", timeout=2) as response:
            assert response.status == 200
            assert b"aquanexus_health_evaluation_failures_total 0" in response.read()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
