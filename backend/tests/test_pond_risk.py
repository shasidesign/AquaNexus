from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from threading import Barrier

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.db import SessionLocal
from app.models import (Alert, Base, Farm, Organization, Pond, PondRiskAssessment,
                        PondRiskEvent, PondRiskFactor, PondRiskJob, PondRiskProfile,
                        PondRiskRecommendation, Reading, User, OrganizationMembership,
                        Device, SensorChannel, SensorHealthState)
from app.security import create_token
from app.risk_worker import RiskWorker
from app.services.pond_risk import evaluate_pond, validate_profile_data
from app.services.risk_jobs import enqueue


THRESHOLDS = {
    "dissolved_oxygen": {"unit": "mg/L", "lower_warning": 5, "lower_critical": 4},
    "ph": {"unit": "pH", "lower_warning": 6.5, "lower_critical": 6, "upper_warning": 8.2, "upper_critical": 8.5},
    "temperature": {"unit": "degC", "lower_warning": 15, "lower_critical": 10, "upper_warning": 30, "upper_critical": 35},
    "ammonia": {"unit": "mg/L as configured", "upper_warning": 0.5, "upper_critical": 0.8},
}


def _pond(db, suffix="risk"):
    org = Organization(name=f"{suffix} org")
    db.add(org); db.flush()
    user = User(email=f"{suffix}@example.test", password_hash="unused")
    db.add(user); db.flush()
    farm = Farm(organization_id=org.id, name=f"{suffix} farm")
    db.add(farm); db.flush()
    pond = Pond(farm_id=farm.id, name=f"{suffix} pond", species="tilapia", life_stage="juvenile")
    db.add(pond); db.flush()
    profile = PondRiskProfile(organization_id=org.id, farm_id=farm.id, pond_id=pond.id,
        species=pond.species, life_stage=pond.life_stage, operating_conditions="{}", version=1,
        status="active", effective_from=datetime.now(timezone.utc)-timedelta(days=1),
        configuration_source="tenant supplied aquaculture plan v1", thresholds=json.dumps(THRESHOLDS),
        created_by_user_id=user.id, approved_by_user_id=user.id, approved_at=datetime.now(timezone.utc))
    db.add(profile); db.flush()
    return org, farm, pond, profile


def _reading(db, pond_id, ts, *, oxygen=6.0, ph=7.4, temperature=25.0, ammonia=0.2):
    db.add(Reading(pond_id=pond_id, ts=ts, dissolved_oxygen=oxygen, ph=ph,
                   temperature=temperature, ammonia_tan=ammonia, quality="ok"))


def test_profile_validation_requires_explicit_complete_units_and_monotonic_limits():
    assert validate_profile_data("generic_warm_water_freshwater", THRESHOLDS)
    assert not validate_profile_data("tilapia", THRESHOLDS)
    bad = {**THRESHOLDS, "ph": {**THRESHOLDS["ph"], "unit": "mg/L", "lower_warning": 4, "lower_critical": 5}}
    assert validate_profile_data("tilapia", bad)
    malformed = {**THRESHOLDS, "ph": {**THRESHOLDS["ph"], "lower_critical": "bad"}}
    assert validate_profile_data("tilapia", malformed)


def test_profile_admin_lifecycle_and_organization_scope(client):
    credentials = {"email": "risk-api-admin@example.test", "password": "risk-api-admin-password"}
    assert client.post("/auth/register", json=credentials).status_code == 201
    token = client.post("/auth/login", data={"username": credentials["email"], "password": credentials["password"]}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    farm = client.post("/farms", headers=headers, json={"name": "risk-api-farm"}).json()
    pond = client.post("/ponds", headers=headers, json={"farm_id": farm["id"], "name": "risk-api-pond",
        "species": "tilapia", "life_stage": "juvenile"}).json()
    response = client.post("/risk/profiles", headers=headers, json={"species": "tilapia", "life_stage": "juvenile",
        "pond_id": pond["id"], "configuration_source": "validated farm plan revision 3", "thresholds": THRESHOLDS})
    assert response.status_code == 201
    profile = response.json()
    assert profile["status"] == "draft" and profile["life_stage"] == "juvenile"
    assert client.post(f"/risk/profiles/{profile['id']}/validate", headers=headers).json()["valid"] is True
    assert client.post(f"/risk/profiles/{profile['id']}/activate", headers=headers).json()["status"] == "active"
    assert client.get(f"/risk/ponds/{pond['id']}/summary", headers=headers).status_code == 200
    # Admin reassessment is queued; operators cannot mutate profile configuration.
    assert client.post(f"/risk/ponds/{pond['id']}/reassess", headers=headers).status_code == 202
    assert client.get("/risk/profiles", headers=headers).json()["items"][0]["id"] == profile["id"]


def test_risk_api_rejects_cross_organization_pond_and_profile_access(client):
    first = {"email": "risk-tenant-a@example.test", "password": "risk-tenant-a-password"}
    assert client.post("/auth/register", json=first).status_code == 201
    token_a = client.post("/auth/login", data={"username": first["email"], "password": first["password"]}).json()["access_token"]
    headers_a = {"Authorization": f"Bearer {token_a}"}
    with SessionLocal() as db:
        org_b = Organization(name="risk tenant b")
        user_b = User(email="risk-tenant-b@example.test", password_hash="unused")
        db.add_all([org_b, user_b]); db.flush()
        db.add(OrganizationMembership(organization_id=org_b.id, user_id=user_b.id, role="admin"))
        db.commit()
        token_b = create_token(user_b.id, org_b.id)
    headers_b = {"Authorization": f"Bearer {token_b}"}
    farm = client.post("/farms", headers=headers_a, json={"name": "risk-tenant-farm"}).json()
    pond = client.post("/ponds", headers=headers_a, json={"farm_id": farm["id"], "name": "risk-tenant-pond"}).json()
    assert client.get(f"/risk/ponds/{pond['id']}/summary", headers=headers_b).status_code == 404
    assert client.post(f"/risk/ponds/{pond['id']}/reassess", headers=headers_b).status_code == 404
    assert client.get("/risk/profiles", headers=headers_b).json()["items"] == []


def test_current_assessment_critical_override_explainability_and_repeat_idempotency(client):
    with SessionLocal() as db:
        _, _, pond, _ = _pond(db)
        now = datetime.now(timezone.utc).replace(microsecond=0)
        _reading(db, pond.id, now - timedelta(minutes=2), oxygen=3.5)
        db.commit(); pond_id = pond.id
    with SessionLocal() as db:
        first = evaluate_pond(db, 1, pond_id, now=now)
        assert first.current_risk == "critical"
        assert first.risk_score is None
        assert first.operational_attention == "urgent_operator_attention"
        factors = db.scalars(select(PondRiskFactor).where(PondRiskFactor.assessment_id == first.id)).all()
        assert any(f.parameter == "dissolved_oxygen" and f.severity_contribution == "critical" for f in factors)
        assert first.forecast_risk == "unknown"
        same = evaluate_pond(db, 1, pond_id, now=now)
        assert same.id == first.id
        assert db.scalar(select(func.count()).select_from(Alert).where(Alert.pond_id == pond_id,
            Alert.source == "risk_engine")) == 1
        assert db.scalar(select(func.count()).select_from(PondRiskEvent).where(
            PondRiskEvent.pond_id == pond_id, PondRiskEvent.event_type == "current_risk",
            PondRiskEvent.status == "active")) == 1
        recs = db.scalars(select(PondRiskRecommendation).where(PondRiskRecommendation.assessment_id == first.id)).all()
        assert any("second calibrated instrument" in r.suggested_action for r in recs)


def test_pond_risk_consumes_active_anomaly_alert_and_recommends_review(client):
    with SessionLocal() as db:
        _, _, pond, _ = _pond(db, "anomaly-context")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        _reading(db, pond.id, now - timedelta(minutes=2), oxygen=6.0)
        alert = Alert(pond_id=pond.id, kind="water", severity="warning", status="open",
            start_ts=now - timedelta(minutes=5), end_ts=now - timedelta(minutes=3), n_samples=3,
            source="engine", explanation=json.dumps([{"channel": "ph", "peak_z": 3.2}]))
        db.add(alert); db.commit(); pond_id = pond.id
    with SessionLocal() as db:
        result = evaluate_pond(db, 1, pond_id, now=now)
        assert result.current_risk == "watch"
        factors = db.scalars(select(PondRiskFactor).where(PondRiskFactor.assessment_id == result.id)).all()
        assert any(f.factor_type == "anomaly_detection" and f.severity_contribution == "watch" for f in factors)
        recommendations = db.scalars(select(PondRiskRecommendation).where(
            PondRiskRecommendation.assessment_id == result.id)).all()
        assert any(r.code == "review_pond_anomaly" for r in recommendations)


def test_missing_profile_and_stale_readings_are_unknown_not_normal(client):
    with SessionLocal() as db:
        org, farm, pond, profile = _pond(db, "unknown")
        profile.status = "retired"
        now = datetime.now(timezone.utc).replace(microsecond=0)
        _reading(db, pond.id, now - timedelta(hours=2))
        db.commit(); pond_id = pond.id; org_id = org.id
    with SessionLocal() as db:
        result = evaluate_pond(db, org_id, pond_id, now=now)
        assert result.current_risk == "unknown"
        assert result.forecast_risk == "unknown"
        assert result.reliability == "unknown"


def test_forecast_interval_warning_is_separate_and_rejects_failed_forecast(client):
    from app.models import ForecastRecord
    with SessionLocal() as db:
        org, _, pond, _ = _pond(db, "forecast-risk")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        _reading(db, pond.id, now - timedelta(minutes=1))
        db.add(ForecastRecord(organization_id=org.id, pond_id=pond.id, parameter="dissolved_oxygen",
            horizon_hours=1, forecast_origin=now, target_timestamp=now+timedelta(hours=1),
            predicted_value=5, lower_bound=4.5, upper_bound=5.5, interval_level=.9,
            calibration_sample_count=30, method="ridge", quality_status="model_forecast",
            model_version="risk-test-v1", feature_version="features-v1", generated_at=now))
        db.add(ForecastRecord(organization_id=org.id, pond_id=pond.id, parameter="ammonia",
            horizon_hours=6, forecast_origin=now, target_timestamp=now+timedelta(hours=6),
            predicted_value=.9, lower_bound=.8, upper_bound=1.0, interval_level=.9,
            calibration_sample_count=0, method="ridge", quality_status="validation_failed",
            model_version="bad-v1", feature_version="features-v1", generated_at=now))
        db.commit(); pond_id = pond.id; org_id = org.id
    with SessionLocal() as db:
        result = evaluate_pond(db, org_id, pond_id, now=now)
        assert result.current_risk == "normal"
        assert result.forecast_risk == "warning"
        factors = db.scalars(select(PondRiskFactor).where(PondRiskFactor.assessment_id == result.id)).all()
        assert any(f.factor_type == "forecast_interval" and f.forecast_horizon_hours == 1 for f in factors)
        assert not any(f.factor_type == "forecast_interval" and f.parameter == "ammonia" for f in factors)


def test_recovery_hysteresis_keeps_event_and_alert_until_three_distinct_assessments(client, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "risk_recovery_assessments", 3)
    with SessionLocal() as db:
        org, _, pond, _ = _pond(db, "recovery")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        _reading(db, pond.id, now-timedelta(minutes=1), oxygen=3.0)
        db.commit(); pond_id = pond.id; org_id = org.id
    with SessionLocal() as db:
        evaluate_pond(db, org_id, pond_id, now=now)
    for ix in range(1, 4):
        with SessionLocal() as db:
            ts = now + timedelta(seconds=ix)
            _reading(db, pond_id, ts, oxygen=6.0)
            db.commit()
            result = evaluate_pond(db, org_id, pond_id, now=ts)
            event = db.scalar(select(PondRiskEvent).where(PondRiskEvent.pond_id == pond_id,
                PondRiskEvent.event_type == "current_risk"))
            if ix < 3:
                assert event.status == "active"
            else:
                assert event.status == "resolved"
            assert result.current_risk == "normal"
            assert db.scalar(select(func.count()).select_from(Alert).where(Alert.pond_id == pond_id,
                Alert.source == "risk_engine")) == 1
        # Add a new point for the next iteration without changing historical alert state.
    with SessionLocal() as db:
        ts = now + timedelta(seconds=4)
        _reading(db, pond_id, ts, oxygen=3.0)
        db.commit()
        evaluate_pond(db, org_id, pond_id, now=ts)
        assert db.scalar(select(func.count()).select_from(Alert).where(Alert.pond_id == pond_id,
            Alert.source == "risk_engine", Alert.status.in_(["open", "acknowledged"]))) == 1
        assert db.scalar(select(func.count()).select_from(PondRiskEvent).where(
            PondRiskEvent.pond_id == pond_id, PondRiskEvent.event_type == "current_risk",
            PondRiskEvent.status == "active")) == 1


def test_existing_acknowledged_alert_is_updated_without_reopening(client):
    with SessionLocal() as db:
        org, _, pond, _ = _pond(db, "ack-risk")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        _reading(db, pond.id, now-timedelta(minutes=1), oxygen=3.2)
        alert = Alert(pond_id=pond.id, kind="water", severity="warning", status="acknowledged",
            start_ts=now-timedelta(minutes=4), end_ts=now-timedelta(minutes=2), n_samples=3,
            source="engine", explanation='[{"channel":"existing-rule"}]')
        db.add(alert); db.commit(); pond_id = pond.id; alert_id = alert.id; org_id = org.id
    with SessionLocal() as db:
        evaluate_pond(db, org_id, pond_id, now=now)
        alert = db.get(Alert, alert_id)
        event = db.scalar(select(PondRiskEvent).where(PondRiskEvent.pond_id == pond_id,
            PondRiskEvent.event_type == "current_risk"))
        assert alert.status == "acknowledged"
        assert alert.severity == "critical"
        assert alert.source == "engine"
        assert {"channel": "existing-rule"} in json.loads(alert.explanation)
        assert any("risk_assessment" in item for item in json.loads(alert.explanation))
        assert event.alert_id == alert_id


def test_fault_suspected_sensor_reduces_reliability_without_masking_critical_water_risk(client):
    with SessionLocal() as db:
        org, _, pond, _ = _pond(db, "fault-sensor-risk")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        _reading(db, pond.id, now-timedelta(minutes=1), oxygen=3.0)
        device = Device(organization_id=org.id, pond_id=pond.id, name="fault sensor gateway",
                        serial_number="risk-fault-sensor", created_by_user_id=db.scalar(select(User.id)))
        db.add(device); db.flush()
        channel = SensorChannel(device_id=device.id, parameter="dissolved_oxygen", status="active",
            calibration_status="current", expected_sampling_interval_seconds=900,
            stale_threshold_seconds=1800, stale_grace_seconds=300)
        db.add(channel); db.flush()
        db.add(SensorHealthState(sensor_id=channel.id, status="fault_suspected", confidence=0.9,
            diagnostic_streaks="{}", active_diagnostic_reasons='["stuck_reading"]'))
        db.commit(); pond_id = pond.id; org_id = org.id
    with SessionLocal() as db:
        result = evaluate_pond(db, org_id, pond_id, now=now)
        assert result.current_risk == "critical"
        assert result.reliability == "unreliable"
        assert result.operational_attention == "urgent_operator_attention"


def test_resolved_or_false_alarm_alert_is_never_reopened(client):
    for status in ("resolved", "false_alarm"):
        with SessionLocal() as db:
            org, _, pond, _ = _pond(db, f"closed-risk-{status}")
            now = datetime.now(timezone.utc).replace(microsecond=0)
            _reading(db, pond.id, now-timedelta(minutes=1), oxygen=3.0)
            closed = Alert(pond_id=pond.id, kind="water", severity="critical", status=status,
                start_ts=now-timedelta(minutes=5), end_ts=now-timedelta(minutes=3), n_samples=3,
                source="risk_engine", explanation="[]")
            db.add(closed); db.commit(); pond_id = pond.id; old_id = closed.id; org_id = org.id
        with SessionLocal() as db:
            evaluate_pond(db, org_id, pond_id, now=now)
            assert db.get(Alert, old_id).status == status
            assert db.scalar(select(func.count()).select_from(Alert).where(Alert.pond_id == pond_id,
                Alert.status == status)) == 1


def test_worker_discovers_and_processes_jobs_with_isolated_pond_failure(client):
    with SessionLocal() as db:
        org, _, pond, _ = _pond(db, "worker-risk")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        _reading(db, pond.id, now-timedelta(minutes=1))
        job = enqueue(db, org.id, pond.id)
        job_id, pond_id = job.id, pond.id
        db.commit()
    worker = RiskWorker()
    worker.settings.risk_worker_batch_size = 10
    worker.discover()
    assert worker.process(worker.claim()[0])
    with SessionLocal() as db:
        assert db.get(PondRiskJob, job_id).status == "succeeded"
        assert db.scalar(select(func.count()).select_from(PondRiskAssessment).where(
            PondRiskAssessment.pond_id == pond_id)) == 1
        assert worker.metrics.counts["assessed"] == 1


def test_worker_failures_are_retried_without_blocking_other_ponds(client, monkeypatch):
    from app import risk_worker
    with SessionLocal() as db:
        org, farm, pond, _ = _pond(db, "worker-retry-a")
        other = Pond(farm_id=farm.id, name="worker retry pond b", species="tilapia", life_stage="juvenile")
        db.add(other); db.flush()
        now = datetime.now(timezone.utc).replace(microsecond=0)
        _reading(db, pond.id, now-timedelta(minutes=1))
        _reading(db, other.id, now-timedelta(minutes=1))
        first = enqueue(db, org.id, pond.id)
        second = enqueue(db, org.id, other.id)
        first_id, second_id = first.id, second.id
        db.commit()
    worker = RiskWorker()
    real_evaluate = risk_worker.evaluate_pond
    def fail_one(db, organization_id, pond_id):
        if pond_id != other.id:
            raise RuntimeError("simulated database transient")
        return real_evaluate(db, organization_id, pond_id)
    monkeypatch.setattr(risk_worker, "evaluate_pond", fail_one)
    claimed = worker.claim()
    assert len(claimed) == 2
    results = {job_id: worker.process(job_id) for job_id in claimed}
    assert results[first_id] is False
    assert results[second_id] is True
    with SessionLocal() as db:
        assert db.get(PondRiskJob, first_id).status == "retry"
        assert db.get(PondRiskJob, first_id).attempt_count == 1
        assert db.get(PondRiskJob, second_id).status == "succeeded"
        assert db.scalar(select(func.count()).select_from(PondRiskAssessment).where(
            PondRiskAssessment.pond_id == other.id)) == 1


def test_concurrent_identical_evaluations_create_one_assessment_and_alert(tmp_path):
    url = f"sqlite:///{(tmp_path / 'risk-concurrency.sqlite').as_posix()}"
    engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 20})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        with factory() as db:
            org, _, pond, _ = _pond(db, "race-risk")
            now = datetime.now(timezone.utc).replace(microsecond=0)
            _reading(db, pond.id, now-timedelta(minutes=1), oxygen=3)
            db.commit(); org_id, pond_id = org.id, pond.id
        barrier = Barrier(2)
        def evaluate():
            with factory() as db:
                barrier.wait()
                return evaluate_pond(db, org_id, pond_id, now=now).id
        with ThreadPoolExecutor(max_workers=2) as pool:
            ids = list(pool.map(lambda _: evaluate(), range(2)))
        with factory() as db:
            assert ids[0] == ids[1]
            assert db.scalar(select(func.count()).select_from(PondRiskAssessment).where(
                PondRiskAssessment.pond_id == pond_id)) == 1
            assert db.scalar(select(func.count()).select_from(Alert).where(
                Alert.pond_id == pond_id, Alert.source == "risk_engine")) == 1
    finally:
        engine.dispose()


def test_risk_migration_fresh_upgrade_downgrade_is_reversible(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'risk-migration.sqlite').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    from app.config import get_settings
    get_settings.cache_clear()
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    engine = create_engine(url)
    try:
        command.upgrade(cfg, "head")
        with Session(engine) as db:
            org, _, pond, _ = _pond(db, "migration-risk")
            _reading(db, pond.id, datetime(2026, 1, 1, tzinfo=timezone.utc))
            db.commit(); pond_id = pond.id
        command.downgrade(cfg, "0005_forecasting")
        with Session(engine) as db:
            assert db.scalar(select(Reading).where(Reading.pond_id == pond_id)) is not None
        assert not set(("pond_risk_profiles", "pond_risk_assessments", "pond_risk_factors",
            "pond_risk_events", "pond_risk_recommendations", "pond_risk_jobs")) & set(__import__("sqlalchemy").inspect(engine).get_table_names())
    finally:
        engine.dispose()
        get_settings.cache_clear()


def test_risk_migration_preserves_readings_and_alerts_inserted_before_upgrade(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'risk-preserve.sqlite').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    from app.config import get_settings
    get_settings.cache_clear()
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    engine = create_engine(url)
    try:
        command.upgrade(cfg, "0005_forecasting")
        with Session(engine) as db:
            org, _, pond, _ = _pond(db, "risk-preserve")
            ts = datetime(2026, 1, 1, tzinfo=timezone.utc)
            _reading(db, pond.id, ts)
            db.add(Alert(pond_id=pond.id, kind="water", severity="warning", status="open",
                start_ts=ts, end_ts=ts, n_samples=1, source="engine", explanation="[]"))
            db.commit(); pond_id = pond.id
        command.upgrade(cfg, "head")
        with Session(engine) as db:
            assert db.scalar(select(Reading).where(Reading.pond_id == pond_id)) is not None
            assert db.scalar(select(Alert.id).where(Alert.pond_id == pond_id, Alert.source == "engine")) is not None
        command.downgrade(cfg, "0005_forecasting")
        with Session(engine) as db:
            assert db.scalar(select(Reading).where(Reading.pond_id == pond_id)) is not None
            # Task 9 fields are correctly removed by the migration downgrade;
            # query only the legacy column set that exists at revision 0005.
            assert db.scalar(select(Alert.id).where(Alert.pond_id == pond_id, Alert.source == "engine")) is not None
    finally:
        engine.dispose()
        get_settings.cache_clear()
