from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import stat
from threading import Barrier

import numpy as np
import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.db import SessionLocal
from app.forecast_worker import ForecastWorker
from app.models import (Base, Device, Farm, ForecastModel, ForecastRecord, ForecastTrainingJob,
                        Organization, Pond, Reading, SensorChannel, SensorHealthEvent,
                        SensorHealthState, User)
from app.security import create_token
from app.services import forecasting
from app.services.forecasting import (
    claim_training_jobs, discover_due_training_jobs, enqueue_training_job, extract_parameter_history,
    generate_active_forecasts, generate_pond_forecasts, read_artifact, train_pond_forecasts,
)


def _create_pond(client, suffix="forecast"):
    admin_data = {"email": f"{suffix}-admin@example.test", "password": f"{suffix}-admin-password"}
    assert client.post("/auth/register", json=admin_data).status_code == 201
    response = client.post("/auth/login", data={"username": admin_data["email"], "password": admin_data["password"]})
    admin = {"Authorization": f"Bearer {response.json()['access_token']}"}
    farm = client.post("/farms", headers=admin, json={"name": f"{suffix} farm"}).json()
    pond = client.post("/ponds", headers=admin, json={"farm_id": farm["id"], "name": f"{suffix} pond"}).json()
    return admin_data, admin, farm, pond


def _seed_synthetic_history(pond_id, count=360):
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    start = now - timedelta(minutes=15 * (count - 1))
    rows = []
    for i in range(count):
        phase = 2 * np.pi * i / 96
        rows.append(Reading(
            pond_id=pond_id, ts=start + timedelta(minutes=15 * i),
            temperature=25.0 + 1.7 * np.sin(phase) + 0.0002 * i,
            dissolved_oxygen=6.3 + 0.7 * np.sin(phase + 0.4) + 0.0001 * i,
            ph=7.5 + 0.18 * np.sin(phase - 0.2),
            ammonia_tan=0.35 + 0.08 * np.sin(phase / 2),
            quality="ok", is_simulated=True,
        ))
    with SessionLocal() as db:
        db.add_all(rows)
        db.commit()
    return now


def test_training_promotes_baseline_or_ridge_persists_artifacts_and_forecasts_idempotently(client, tmp_path, monkeypatch):
    _, admin, _, pond = _create_pond(client)
    get_settings.cache_clear()
    settings = get_settings()
    monkeypatch.setattr(settings, "forecast_horizons_hours", [1, 6, 24])
    monkeypatch.setattr(settings, "forecast_min_samples", 48)
    monkeypatch.setattr(settings, "forecast_history_days", 90)
    monkeypatch.setattr(settings, "forecast_history_max_rows", 50000)
    # Enough history is needed to evaluate the 24-hour horizon with three
    # expanding folds, a temporal embargo, calibration, and a final test window.
    anchor = _seed_synthetic_history(pond["id"], count=1200)
    with SessionLocal() as db:
        result = train_pond_forecasts(db, 1, pond["id"], tmp_path, now=anchor + timedelta(minutes=1))
        assert len(result["models"]) == 12
        active = db.scalars(select(ForecastModel).where(
            ForecastModel.pond_id == pond["id"], ForecastModel.status == "active")).all()
        assert len(active) == 12
        assert {model.algorithm for model in active} <= {"ridge", "persistence", "seasonal_naive"}
        model = active[0]
        artifact = read_artifact(model, tmp_path)
        assert artifact["feature_version"] == model.feature_version
        artifact_path = Path(tmp_path) / f"{model.id}.json"
        assert artifact_path.exists()
        # Windows does not expose POSIX permission bits; production runs in the
        # Linux container where the restrictive mode is enforced and verified.
        if os.name != "nt":
            assert stat.S_IMODE(artifact_path.stat().st_mode) & 0o077 == 0
        assert "artifact_ref" not in client.get(
            f"/forecasts/ponds/{pond['id']}/models", headers=admin).text

        first = generate_pond_forecasts(db, 1, pond["id"], tmp_path, now=anchor + timedelta(minutes=1))
        assert first == 12
        second = generate_pond_forecasts(db, 1, pond["id"], tmp_path, now=anchor + timedelta(minutes=1))
        assert second == 12
        assert db.scalar(select(func.count()).select_from(ForecastRecord).where(
            ForecastRecord.pond_id == pond["id"])) == 12
        good = db.scalars(select(ForecastRecord).where(
            ForecastRecord.pond_id == pond["id"],
            ForecastRecord.quality_status.in_(["model_forecast", "baseline_forecast"]))).all()
        assert 0 < len(good) < 12
        assert all(record.predicted_value is not None and record.lower_bound <= record.predicted_value <= record.upper_bound for record in good)
        assert all(json.loads(record.quality_evidence)["interval_coverage"] >= settings.forecast_min_interval_coverage
                   for record in good)
        withheld = db.scalars(select(ForecastRecord).where(
            ForecastRecord.pond_id == pond["id"], ForecastRecord.quality_status == "validation_failed")).all()
        assert withheld
        assert all(record.predicted_value is not None for record in withheld)

    latest = client.get(f"/forecasts/ponds/{pond['id']}/latest", headers=admin)
    assert latest.status_code == 200, latest.text
    assert latest.json()["total"] == 12
    history = client.get(f"/forecasts/ponds/{pond['id']}/history?horizon_hours=6&limit=1", headers=admin)
    assert history.status_code == 200 and history.json()["total"] == 4, history.text
    assert len(history.json()["items"]) == 1
    assert client.get(f"/forecasts/ponds/{pond['id']}/history?horizon_hours=2", headers=admin).status_code == 422
    assert client.get(f"/forecasts/ponds/{pond['id']}/history?since=2030-01-02T00:00:00Z&until=2020-01-01T00:00:00Z",
                      headers=admin).status_code == 422


def test_fault_history_is_excluded_and_unhealthy_sensor_forecast_is_withheld(client, tmp_path):
    _, _admin, _, pond_data = _create_pond(client, "forecast-fault")
    now = _seed_synthetic_history(pond_data["id"], count=100)
    with SessionLocal() as db:
        organization = db.scalar(select(Organization).where(Organization.id == 1))
        user = db.scalar(select(User).where(User.email == "forecast-fault-admin@example.test"))
        sensor = SensorChannel(
            device_id=__import__("uuid").uuid4(), parameter="dissolved_oxygen", status="maintenance",
            expected_sampling_interval_seconds=900, stale_threshold_seconds=1800,
            stale_grace_seconds=300, configuration_version=1, calibration_status="unknown")
        # Forecast history is pond-scoped. Create the gateway/channel using existing tenant relationships.
        device = Device(organization_id=organization.id, pond_id=pond_data["id"], name="forecast sensor",
            serial_number="FORECAST-FAULT-GW", status="active", created_by_user_id=user.id)
        db.add(device); db.flush()
        sensor.device_id = device.id
        db.add(sensor); db.flush()
        health_state = SensorHealthState(sensor_id=sensor.id, status="maintenance", configuration_version=1)
        db.add(health_state)
        db.commit()
        extracted = extract_parameter_history(db, organization.id, pond_data["id"], "dissolved_oxygen", now=now)
        assert extracted["sensor_blocked"]
        # The previously valid history remains available for audit/training
        # diagnostics; current maintenance status blocks its use for forecasts.
        assert len(extracted["clean"]) == 100
        generate_pond_forecasts(db, organization.id, pond_data["id"], tmp_path, now=now + timedelta(minutes=1))
        records = db.scalars(select(ForecastRecord).where(
            ForecastRecord.pond_id == pond_data["id"], ForecastRecord.parameter == "dissolved_oxygen")).all()
        assert len(records) == 3
        assert {record.quality_status for record in records} == {"sensor_unhealthy"}
        assert all(record.predicted_value is None for record in records)

        # Resolved sensor-fault intervals are removed from pond-scoped history.
        event_start, event_end = now - timedelta(minutes=30), now - timedelta(minutes=15)
        db.add(SensorHealthEvent(organization_id=organization.id, device_id=device.id,
            sensor_id=sensor.id, pond_id=pond_data["id"], fault_type="invalid_range", severity="warning",
            status="resolved", first_detected_at=event_start, last_observed_at=event_end,
            resolved_at=event_end, evidence="{}", configuration_version=1, active_key=None))
        db.commit()
        extracted = extract_parameter_history(db, organization.id, pond_data["id"], "dissolved_oxygen", now=now)
        assert len(extracted["clean"]) == 98
        assert extracted["quality"]["excluded_fault_interval_rows"] == 2

        # An otherwise active channel with overdue calibration is withheld too.
        sensor.status = "active"
        sensor.calibration_status = "overdue"
        health_state.status = "healthy"
        db.commit()
        extracted = extract_parameter_history(db, organization.id, pond_data["id"], "dissolved_oxygen", now=now)
        assert extracted["sensor_blocked"]
        assert extracted["calibration_status"] == "overdue"

        # A newly active channel cannot make pond-level readings from a retired
        # prior channel look reliable when Reading has no sensor foreign key.
        sensor.status = "retired"
        sensor.calibration_status = "current"
        health_state.status = "retired"
        replacement = SensorChannel(device_id=device.id, parameter="dissolved_oxygen", status="active",
            expected_sampling_interval_seconds=900, stale_threshold_seconds=1800,
            stale_grace_seconds=300, configuration_version=1, calibration_status="current")
        db.add(replacement); db.flush()
        db.add(SensorHealthState(sensor_id=replacement.id, status="healthy", configuration_version=1))
        db.commit()
        extracted = extract_parameter_history(db, organization.id, pond_data["id"], "dissolved_oxygen", now=now)
        assert extracted["sensor_blocked"]
        assert "retired" in extracted["channel_statuses"]


def test_retraining_api_is_admin_only_idempotent_and_tenant_scoped(client):
    _, admin, _, pond = _create_pond(client, "forecast-api")
    operator_data = {"email": "forecast-api-operator@example.test", "password": "forecast-api-operator-password"}
    assert client.post("/auth/register", headers=admin, json=operator_data).status_code == 201
    login = client.post("/auth/login", data={"username": operator_data["email"], "password": operator_data["password"]})
    operator = {"Authorization": f"Bearer {login.json()['access_token']}"}
    route = f"/forecasts/ponds/{pond['id']}/retrain"
    assert client.post(route, headers=operator).status_code == 403
    first = client.post(route, headers=admin)
    second = client.post(route, headers=admin)
    assert first.status_code == 202 and second.status_code == 202
    assert first.json()["id"] == second.json()["id"]
    assert first.json()["status"] == "queued"
    assert "artifact" not in first.text and "path" not in first.text
    other = client.post("/organizations", headers=admin, json={"name": "Other forecast tenant"})
    token = client.post(f"/auth/select-organization/{other.json()['id']}", headers=admin).json()["access_token"]
    other_headers = {"Authorization": f"Bearer {token}"}
    assert client.get(f"/forecasts/ponds/{pond['id']}/latest", headers=other_headers).status_code == 404
    assert client.get(f"/forecasts/jobs/{first.json()['id']}", headers=other_headers).status_code == 404


def test_durable_job_claim_and_transient_training_retry(client, monkeypatch):
    _, _, _, pond = _create_pond(client, "forecast-job")
    with SessionLocal() as db:
        job_a = enqueue_training_job(db, 1, pond["id"], None)
        job_b = enqueue_training_job(db, 1, pond["id"], None)
        assert job_a.id == job_b.id
    claimed = claim_training_jobs(limit=1)
    assert claimed == [job_a.id]

    def fail_training(*_args, **_kwargs):
        raise ConnectionError("temporary test database outage")

    monkeypatch.setattr(forecasting, "train_pond_forecasts", fail_training)
    assert forecasting.process_training_job(job_a.id) is False
    with SessionLocal() as db:
        job = db.get(ForecastTrainingJob, job_a.id)
        assert job.status == "retry"
        assert job.attempt_count == 1
        assert job.error_code == "ConnectionError"


def test_due_training_discovery_does_not_starve_ponds_after_the_first_batch(client):
    _, admin, farm, first_pond = _create_pond(client, "forecast-discovery")
    second_pond = client.post("/ponds", headers=admin,
        json={"farm_id": farm["id"], "name": "forecast discovery second pond"}).json()
    now = datetime.now(timezone.utc)
    assert discover_due_training_jobs(limit=1, now=now) == 1
    assert discover_due_training_jobs(limit=1, now=now) == 1
    with SessionLocal() as db:
        scheduled = set(db.scalars(select(ForecastTrainingJob.pond_id).where(
            ForecastTrainingJob.pond_id.in_([first_pond["id"], second_pond["id"]]),
            ForecastTrainingJob.status == "queued")).all())
        assert scheduled == {first_pond["id"], second_pond["id"]}


def test_expired_training_lease_is_reclaimed_after_worker_restart(client):
    _, _, _, pond = _create_pond(client, "forecast-restart")
    with SessionLocal() as db:
        job = enqueue_training_job(db, 1, pond["id"])
    assert claim_training_jobs(limit=1) == [job.id]
    with SessionLocal() as db:
        persisted = db.get(ForecastTrainingJob, job.id)
        persisted.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()

    # A new claim cycle observes durable state, expires the old lease, and
    # reclaims rather than losing the job or issuing a second job record.
    assert claim_training_jobs(limit=1) == [job.id]
    with SessionLocal() as db:
        persisted = db.get(ForecastTrainingJob, job.id)
        assert persisted.status == "running"
        assert persisted.attempt_count == 2
        assert db.scalar(select(func.count()).select_from(ForecastTrainingJob).where(
            ForecastTrainingJob.pond_id == pond["id"])) == 1


def test_concurrent_workers_use_separate_connections_and_claim_a_job_once(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'forecast-workers.sqlite').as_posix()}",
                           connect_args={"timeout": 10})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as db:
        organization = Organization(name="Concurrent forecast workers")
        db.add(organization); db.flush()
        farm = Farm(organization_id=organization.id, name="Concurrent workers farm")
        db.add(farm); db.flush()
        pond = Pond(farm_id=farm.id, name="Concurrent workers pond")
        db.add(pond); db.commit()
        organization_id, pond_id = organization.id, pond.id
    monkeypatch.setattr("app.db.SessionLocal", factory)
    with factory() as db:
        job = enqueue_training_job(db, organization_id, pond_id)

    start = Barrier(2)
    def claim():
        start.wait(timeout=5)
        return claim_training_jobs(limit=1)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _index: claim(), range(2)))
        assert sorted(len(result) for result in results) == [0, 1]
        assert [job.id] == [job_id for result in results for job_id in result]
        with factory() as db:
            persisted = db.get(ForecastTrainingJob, job.id)
            assert persisted.status == "running"
            assert persisted.attempt_count == 1
    finally:
        engine.dispose()


def test_worker_continues_when_one_pond_training_fails(client, monkeypatch):
    _, admin, farm, first_pond = _create_pond(client, "forecast-isolation")
    second_response = client.post("/ponds", headers=admin,
        json={"farm_id": farm["id"], "name": "forecast isolated second pond"})
    assert second_response.status_code == 201, second_response.text
    second_pond = second_response.json()
    original_train = forecasting.train_pond_forecasts

    def fail_one_pond(db, organization_id, pond_id, *args, **kwargs):
        if pond_id == first_pond["id"]:
            raise ConnectionError("isolated synthetic pond failure")
        return original_train(db, organization_id, pond_id, *args, **kwargs)

    monkeypatch.setattr(forecasting, "train_pond_forecasts", fail_one_pond)
    worker = ForecastWorker()
    worker.run_once()
    with SessionLocal() as db:
        jobs = {job.pond_id: job for job in db.scalars(select(ForecastTrainingJob).where(
            ForecastTrainingJob.pond_id.in_([first_pond["id"], second_pond["id"]]))).all()}
        assert jobs[first_pond["id"]].status == "retry"
        assert jobs[second_pond["id"]].status == "succeeded"
    assert worker.metrics.training_failed == 1
    assert worker.metrics.training_succeeded == 1


def test_active_forecast_generation_rotates_across_bounded_pond_batches(client):
    _, admin, farm, first_pond = _create_pond(client, "forecast-rotation")
    second_pond_response = client.post("/ponds", headers=admin,
        json={"farm_id": farm["id"], "name": "forecast rotation second pond"})
    assert second_pond_response.status_code == 201, second_pond_response.text
    second_pond = second_pond_response.json()
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        for pond_data in (first_pond, second_pond):
            db.add(ForecastModel(organization_id=1, pond_id=pond_data["id"], parameter="temperature",
                horizon_hours=1, revision=1, algorithm="persistence", model_version="persistence-v1",
                feature_version="aqn-water-features-v2", training_start=now, training_end=now,
                training_sample_count=0, validation_metrics="{}", test_metrics="{}",
                interval_calibration="{}", selection_status="baseline", status="active"))
        db.commit()

    assert generate_active_forecasts(limit_ponds=1) == (1, 0)
    assert generate_active_forecasts(limit_ponds=1) == (1, 0)
    with SessionLocal() as db:
        pond_counts = dict(db.execute(select(ForecastRecord.pond_id, func.count()).where(
            ForecastRecord.pond_id.in_([first_pond["id"], second_pond["id"]])
        ).group_by(ForecastRecord.pond_id)).all())
        assert pond_counts == {first_pond["id"]: 12, second_pond["id"]: 12}
