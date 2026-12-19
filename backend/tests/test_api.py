import pandas as pd
import pytest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from aquasentinel_ml.simulator import simulate_farm
ADMIN = {"email": "admin@farm.test", "password": "correct-horse-battery"}
OPERATOR = {"email": "op@farm.test", "password": "operator-pass-123"}


def _login(client, creds):
    r = client.post("/auth/login", data={"username": creds["email"], "password": creds["password"]})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _payload(df, simulated=True):
    rows = [{"ts": t.isoformat(), "temperature": a, "dissolved_oxygen": b, "ph": c, "ammonia_tan": d}
            for t, a, b, c, d in zip(df.timestamp, df.temperature, df.dissolved_oxygen, df.ph, df.ammonia_tan)]
    return {"readings": rows, "is_simulated": simulated}


def _setup(client):
    assert client.post("/auth/register", json=ADMIN).json()["role"] == "admin"  # bootstrap
    admin = _login(client, ADMIN)
    assert client.post("/auth/register", json=OPERATOR).status_code == 403  # no token
    assert client.post("/auth/register", json={**OPERATOR, "role": "operator"}, headers=admin).status_code == 201
    op = _login(client, OPERATOR)
    farm = client.post("/farms", json={"name": "North Farm"}, headers=admin).json()
    return admin, op, farm


def test_web_origin_supports_authorized_api_preflight(client):
    response = client.options("/farms", headers={
        "Origin": "http://localhost:5173",
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization",
    })
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert "authorization" in response.headers["access-control-allow-headers"].lower()


def test_auth_and_roles(client):
    admin, op, farm = _setup(client)
    assert client.get("/ponds").status_code == 401
    assert client.post("/farms", json={"name": "x"}, headers=op).status_code == 403  # operators cannot create
    assert client.post("/ponds", json={"farm_id": farm["id"], "name": "P1"}, headers=op).status_code == 403
    assert client.post("/ponds", json={"farm_id": 999, "name": "P1"}, headers=admin).status_code == 404
    assert client.get("/auth/me", headers=op).json()["role"] == "operator"
    assert client.post("/auth/login", data={"username": ADMIN["email"], "password": "wrong"}).status_code == 401


def test_ingest_validation_and_dedup(client):
    admin, op, farm = _setup(client)
    pond = client.post("/ponds", json={"farm_id": farm["id"], "name": "P1"}, headers=admin).json()
    body = {"readings": [
        {"ts": "2026-01-01T00:00:00Z", "temperature": 28, "dissolved_oxygen": 6, "ph": 7.8, "ammonia_tan": 0.4},
        {"ts": "2026-01-01T00:00:00Z", "temperature": 28, "dissolved_oxygen": 6, "ph": 7.8, "ammonia_tan": 0.4},  # duplicate
        {"ts": "2026-01-01T00:15:00Z", "temperature": 28, "dissolved_oxygen": -4, "ph": 7.8, "ammonia_tan": 0.4},  # impossible
        {"ts": "2026-01-01T00:30:00Z", "temperature": 28, "dissolved_oxygen": None, "ph": 7.8, "ammonia_tan": 0.4},  # missing
    ], "is_simulated": True}
    r = client.post(f"/ponds/{pond['id']}/readings", json=body, headers=op).json()
    assert (r["received"], r["stored"], r["duplicates"], r["invalid"], r["missing"]) == (4, 3, 1, 1, 1)
    again = client.post(f"/ponds/{pond['id']}/readings", json=body, headers=op).json()
    assert again["stored"] == 0 and again["duplicates"] == 4
    rows = client.get(f"/ponds/{pond['id']}/readings", headers=op).json()
    assert len(rows) == 3 and all(x["is_simulated"] for x in rows)


def test_ingest_counts_timestamp_conflict_as_duplicate(client, monkeypatch):
    import app.services.ingest as ingest_service
    from app.models import Reading

    admin, op, farm = _setup(client)
    pond = client.post("/ponds", json={"farm_id": farm["id"], "name": "Concurrent Ingest Pond"}, headers=admin).json()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    body = {
        "readings": [
            {"ts": start.isoformat(), "temperature": 28, "dissolved_oxygen": -4, "ph": 7.8, "ammonia_tan": 0.4},
            {"ts": (start + timedelta(minutes=15)).isoformat(), "temperature": 28, "dissolved_oxygen": 6, "ph": 7.8, "ammonia_tan": 0.4},
        ]
    }
    original_existing_timestamps = ingest_service._existing_timestamps

    def insert_competing_reading_after_precheck(db, pond_id, lo, hi):
        existing = original_existing_timestamps(db, pond_id, lo, hi)
        # Simulate another request winning after our precheck but before INSERT.
        db.add(Reading(
            pond_id=pond_id,
            ts=lo,
            temperature=28,
            dissolved_oxygen=-4,
            ph=7.8,
            ammonia_tan=0.4,
            is_simulated=False,
            quality="invalid_range",
        ))
        db.flush()
        return existing

    monkeypatch.setattr(ingest_service, "_existing_timestamps", insert_competing_reading_after_precheck)
    response = client.post(f"/ponds/{pond['id']}/readings", json=body, headers=op)

    assert response.status_code == 200, response.text
    result = response.json()
    assert (result["received"], result["stored"], result["duplicates"]) == (2, 1, 1)
    # Invalid counts describe rows this request inserted, not a row won by a racer.
    assert result["invalid"] == 0
    rows = client.get(f"/ponds/{pond['id']}/readings", headers=op).json()
    assert len(rows) == 2
    assert len({row["ts"] for row in rows}) == 2


def test_ingest_retry_reanalyzes_persisted_batch_after_analysis_failure(client, monkeypatch):
    import app.services.ingest as ingest_service

    admin, op, farm = _setup(client)
    pond = client.post("/ponds", json={"farm_id": farm["id"], "name": "Retry Pond"}, headers=admin).json()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    body = {
        "readings": [
            {
                "ts": (start + timedelta(minutes=15 * i)).isoformat(),
                "temperature": None,
                "dissolved_oxygen": None,
                "ph": None,
                "ammonia_tan": None,
            }
            for i in range(8)
        ],
        "is_simulated": True,
    }
    original_analysis = ingest_service._cold_start_alerts
    calls = 0

    def fail_once_then_analyze(win):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("simulated analysis failure")
        return original_analysis(win)

    monkeypatch.setattr(ingest_service, "_cold_start_alerts", fail_once_then_analyze)
    endpoint = f"/ponds/{pond['id']}/readings"

    with pytest.raises(RuntimeError, match="simulated analysis failure"):
        client.post(endpoint, json=body, headers=op)

    persisted = client.get(endpoint, headers=op)
    assert persisted.status_code == 200
    assert len(persisted.json()) == 8

    retry = client.post(endpoint, json=body, headers=op)
    assert retry.status_code == 200, retry.text
    result = retry.json()
    assert result["stored"] == 0
    assert result["duplicates"] == 8
    assert result["scoring"] == "cold_start_rule"
    assert result["alerts_created"] == 1
    assert result["alerts_updated"] == 0
    assert calls == 2

    alerts = client.get(f"/alerts?status=open&pond_id={pond['id']}", headers=op)
    assert alerts.status_code == 200
    assert len(alerts.json()) == 1
    assert alerts.json()[0]["kind"] == "sensor"


def test_repeated_ingest_retries_keep_alerts_idempotent(client):
    admin, op, farm = _setup(client)
    pond = client.post("/ponds", json={"farm_id": farm["id"], "name": "Idempotent Retry Pond"}, headers=admin).json()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    body = {
        "readings": [
            {
                "ts": (start + timedelta(minutes=15 * i)).isoformat(),
                "temperature": None,
                "dissolved_oxygen": None,
                "ph": None,
                "ammonia_tan": None,
            }
            for i in range(8)
        ],
        "is_simulated": True,
    }
    endpoint = f"/ponds/{pond['id']}/readings"

    first = client.post(endpoint, json=body, headers=op)
    assert first.status_code == 200, first.text
    assert first.json()["stored"] == 8
    assert first.json()["alerts_created"] == 1

    retry_results = [client.post(endpoint, json=body, headers=op) for _ in range(3)]
    assert all(response.status_code == 200 for response in retry_results)
    assert all(response.json()["stored"] == 0 for response in retry_results)
    assert all(response.json()["duplicates"] == 8 for response in retry_results)
    assert all(response.json()["alerts_created"] == 0 for response in retry_results)
    assert all(response.json()["alerts_updated"] == 1 for response in retry_results)

    readings = client.get(endpoint, headers=op)
    assert readings.status_code == 200
    assert len(readings.json()) == 8
    alerts = client.get(f"/alerts?status=open&pond_id={pond['id']}", headers=op)
    assert alerts.status_code == 200
    assert len(alerts.json()) == 1
    assert alerts.json()[0]["kind"] == "sensor"


def test_cold_start_critical_rule_then_engine_alerts_and_feedback(client):
    from app.services.engines import registry

    admin, op, farm = _setup(client)
    pond = client.post("/ponds", json={"farm_id": farm["id"], "name": "P1"}, headers=admin).json()
    pid = pond["id"]
    df, _, _ = simulate_farm(n_ponds=1, days=8, seed=21, anomaly_rate=0, fault_rate=0)
    hist, new = df[df.timestamp < "2026-01-07"], df[df.timestamp >= "2026-01-07"].copy().reset_index(drop=True)

    r = client.post(f"/ponds/{pid}/readings", json=_payload(hist), headers=op).json()
    assert r["engine_ready"] is False and r["scoring"] == "cold_start_rule" and r["alerts_created"] == 0
    assert client.get(f"/ponds/{pid}/status", headers=op).json()["engine"]["ready"] is True  # refit lazily from stored history

    rt = client.post(f"/ponds/{pid}/retrain", headers=admin).json()
    assert rt["ready"] and rt["trained_on_samples"] == len(hist)
    assert client.post(f"/ponds/{pid}/retrain", headers=op).status_code == 403

    new.loc[40:70, "dissolved_oxygen"] -= 3.5  # inject a DO crash
    r = client.post(f"/ponds/{pid}/readings", json=_payload(new), headers=op).json()
    assert r["scoring"] == "engine" and r["alerts_created"] >= 1

    alerts = client.get("/alerts?status=open", headers=op).json()
    water = [a for a in alerts if a["kind"] == "water"]
    assert water and water[0]["explanation"] and water[0]["explanation"][0]["direction"] == "below"
    status = client.get(f"/ponds/{pid}/status", headers=op).json()
    assert status["health"] in ("warning", "critical") and status["engine"]["ready"]
    assert status["engine"]["critical_do_mg_l"] == 2.0 and status["engine"]["version"] == "pond-engine-v1"
    base = client.get(f"/ponds/{pid}/baseline?channel=dissolved_oxygen", headers=op).json()
    assert base["ready"] and len(base["band"]) == 24 and base["confidence"] > 0.3

    aid = water[0]["id"]
    assert client.post(f"/alerts/{aid}/acknowledge", headers=op).json()["status"] == "acknowledged"
    repeated_ack = client.post(f"/alerts/{aid}/acknowledge", headers=op)
    assert repeated_ack.status_code == 200 and repeated_ack.json()["status"] == "acknowledged"
    gate_before = status["engine"]["gate_threshold"]
    assert client.post(f"/alerts/{aid}/false-alarm", headers=op).json()["status"] == "false_alarm"
    assert client.get(f"/ponds/{pid}/status", headers=op).json()["engine"]["gate_threshold"] > gate_before
    gate_after_feedback = client.get(f"/ponds/{pid}/status", headers=op).json()["engine"]["gate_threshold"]
    registry.clear()
    rebuilt = client.get(f"/ponds/{pid}/status", headers=op).json()["engine"]
    assert rebuilt["ready"] and rebuilt["gate_threshold"] == gate_after_feedback


def test_engine_auto_trains_on_prior_history(client):
    admin, op, farm = _setup(client)
    pid = client.post("/ponds", json={"farm_id": farm["id"], "name": "P2"}, headers=admin).json()["id"]
    df, _, _ = simulate_farm(n_ponds=1, days=6, seed=33, anomaly_rate=0, fault_rate=0)
    hist, new = df[df.timestamp < "2026-01-05"], df[df.timestamp >= "2026-01-05"].copy().reset_index(drop=True)
    client.post(f"/ponds/{pid}/readings", json=_payload(hist), headers=op)
    new.loc[30:60, "dissolved_oxygen"] -= 3.5
    r = client.post(f"/ponds/{pid}/readings", json=_payload(new), headers=op).json()
    assert r["engine_ready"] and r["scoring"] == "engine" and r["alerts_created"] >= 1


def test_health(client):
    assert client.get("/health").json() == {"status": "ok", "db": True}


def test_health_returns_503_when_database_unavailable(client, monkeypatch):
    import app.main as main

    class BrokenSession:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            return False

        def execute(self, statement):
            raise RuntimeError("Database unavailable")

    monkeypatch.setattr(main, "SessionLocal", BrokenSession)

    response = client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "db": False}

def test_engines_come_back_after_a_restart(client):
    from app.services.engines import registry

    admin, op, farm = _setup(client)
    pid = client.post("/ponds", json={"farm_id": farm["id"], "name": "P3"}, headers=admin).json()["id"]
    df, _, _ = simulate_farm(n_ponds=1, days=4, seed=44, anomaly_rate=0, fault_rate=0)
    client.post(f"/ponds/{pid}/readings", json=_payload(df), headers=op)
    assert client.post(f"/ponds/{pid}/retrain", headers=admin).json()["ready"]
    registry.clear()  # what a deploy does: the process restarts and in-memory models are gone
    st = client.get(f"/ponds/{pid}/status", headers=op).json()
    assert st["engine"]["ready"] and st["engine"]["calibration_confidence"] > 0.3
    assert client.get(f"/ponds/{pid}/baseline", headers=op).json()["ready"]


def test_engine_registry_cache_is_bounded_and_uses_lru_order():
    from app.services.engines import EngineRegistry

    registry = EngineRegistry(max_entries=2)
    first, second, third = object(), object(), object()
    registry._remember(1, first)
    registry._remember(2, second)
    assert registry.get(1) is first  # recent use protects this engine
    registry._remember(3, third)
    assert registry.get(2) is None
    assert registry.get(1) is first and registry.get(3) is third


def test_rejects_non_finite_and_future_readings(client):
    admin, op, farm = _setup(client)
    pond = client.post(
        "/ponds",
        json={"farm_id": farm["id"], "name": "Validation Pond"},
        headers=admin,
    ).json()

    endpoint = f"/ponds/{pond['id']}/readings"

    # Send non-standard JSON numeric values directly.
    for value in ["NaN", "Infinity", "-Infinity"]:
        body = (
            '{"readings": [{'
            '"ts": "2026-01-01T00:00:00Z",'
            f'"temperature": {value},'
            '"dissolved_oxygen": 6,'
            '"ph": 7.8,'
            '"ammonia_tan": 0.4'
            '}]}'
        )
        response = client.post(
            endpoint,
            content=body,
            headers={**op, "Content-Type": "application/json"},
        )
        assert response.status_code == 422, response.text

    future = (
        datetime.now(timezone.utc) + timedelta(minutes=10)
    ).isoformat()

    body = {
        "readings": [{
            "ts": future,
            "temperature": 28,
            "dissolved_oxygen": 6,
            "ph": 7.8,
            "ammonia_tan": 0.4,
        }]
    }

    response = client.post(endpoint, json=body, headers=op)
    assert response.status_code == 422, response.text


def test_missing_sensor_readings_create_sensor_alert(client):
    admin, op, farm = _setup(client)

    pond = client.post(
        "/ponds",
        json={"farm_id": farm["id"], "name": "Sensor Test Pond"},
        headers=admin,
    ).json()

    readings = [
        {
            "ts": (datetime(2026, 1, 1, tzinfo=timezone.utc)
                   + timedelta(minutes=15 * i)).isoformat(),
            "temperature": None,
            "dissolved_oxygen": None,
            "ph": None,
            "ammonia_tan": None,
        }
        for i in range(8)
    ]

    response = client.post(
        f"/ponds/{pond['id']}/readings",
        json={"readings": readings, "is_simulated": True},
        headers=op,
    )

    assert response.status_code == 200, response.text

    result = response.json()
    assert result["stored"] == 8
    assert result["alerts_created"] >= 1

    alerts = client.get(
        "/alerts?status=open",
        headers=op,
    )

    assert alerts.status_code == 200

    sensor_alerts = [
        alert for alert in alerts.json()
        if alert["pond_id"] == pond["id"]
        and alert["kind"] == "sensor"
    ]

    assert len(sensor_alerts) == 1
    assert sensor_alerts[0]["status"] == "open"
    assert sensor_alerts[0]["source"] == "cold_start_rule"


def test_sensor_alert_merges_across_ingestion_batches(client):
    admin, op, farm = _setup(client)

    pond = client.post(
        "/ponds",
        json={"farm_id": farm["id"], "name": "Sensor Merge Pond"},
        headers=admin,
    ).json()

    start = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def missing_batch(offset):
        return [
            {
                "ts": (start + timedelta(minutes=15 * i)).isoformat(),
                "temperature": None,
                "dissolved_oxygen": None,
                "ph": None,
                "ammonia_tan": None,
            }
            for i in range(offset, offset + 8)
        ]

    first = client.post(
        f"/ponds/{pond['id']}/readings",
        json={
            "readings": missing_batch(0),
            "is_simulated": True,
        },
        headers=op,
    )

    assert first.status_code == 200, first.text
    assert first.json()["alerts_created"] == 1

    second = client.post(
        f"/ponds/{pond['id']}/readings",
        json={
            "readings": missing_batch(8),
            "is_simulated": True,
        },
        headers=op,
    )

    assert second.status_code == 200, second.text
    assert second.json()["alerts_created"] == 0
    assert second.json()["alerts_updated"] == 1

    alerts = client.get(
        f"/alerts?status=open&pond_id={pond['id']}",
        headers=op,
    )

    assert alerts.status_code == 200
    assert len(alerts.json()) == 1

    alert = alerts.json()[0]
    assert alert["kind"] == "sensor"
    assert alert["n_samples"] == 16


def _run_sensor_alert_upsert(pond_id, intervals):
    from app.db import SessionLocal
    from app.models import Pond
    from app.services.ingest import _upsert

    candidates = pd.DataFrame([
        {"start": pd.Timestamp(start), "end": pd.Timestamp(end), "kind": "sensor"}
        for start, end in intervals
    ])
    win = pd.DataFrame({"timestamp": [candidates.iloc[0]["start"]]})
    with SessionLocal() as db:
        return _upsert(db, Pond(id=pond_id), candidates, win, None, "cold_start_rule")


def test_alert_upsert_merges_overlapping_candidates_in_one_call(client):
    admin, _, farm = _setup(client)
    pond = client.post("/ponds", json={"farm_id": farm["id"], "name": "Overlapping Alert Pond"}, headers=admin).json()

    created, updated = _run_sensor_alert_upsert(pond["id"], [
        ("2026-01-01T00:00:00", "2026-01-01T00:30:00"),
        ("2026-01-01T00:15:00", "2026-01-01T00:45:00"),
    ])

    assert (created, updated) == (1, 1)
    alerts = client.get(f"/alerts?pond_id={pond['id']}", headers=admin).json()
    assert len(alerts) == 1
    assert alerts[0]["start_ts"].startswith("2026-01-01T00:00:00")
    assert alerts[0]["end_ts"].startswith("2026-01-01T00:45:00")


def test_alert_upsert_merges_candidates_within_configured_interval(client):
    admin, _, farm = _setup(client)
    pond = client.post("/ponds", json={"farm_id": farm["id"], "name": "Merge Window Alert Pond"}, headers=admin).json()

    created, updated = _run_sensor_alert_upsert(pond["id"], [
        ("2026-01-01T00:00:00", "2026-01-01T00:15:00"),
        ("2026-01-01T01:30:00", "2026-01-01T01:45:00"),
    ])

    assert (created, updated) == (1, 1)
    alerts = client.get(f"/alerts?pond_id={pond['id']}", headers=admin).json()
    assert len(alerts) == 1
    assert alerts[0]["n_samples"] == 8


def test_alert_upsert_keeps_non_overlapping_events_separate(client):
    admin, _, farm = _setup(client)
    pond = client.post("/ponds", json={"farm_id": farm["id"], "name": "Separate Alert Pond"}, headers=admin).json()

    created, updated = _run_sensor_alert_upsert(pond["id"], [
        ("2026-01-01T00:00:00", "2026-01-01T00:15:00"),
        ("2026-01-01T04:00:00", "2026-01-01T04:15:00"),
    ])

    assert (created, updated) == (2, 0)
    alerts = client.get(f"/alerts?pond_id={pond['id']}", headers=admin).json()
    assert len(alerts) == 2


@pytest.mark.parametrize("status", ["open", "acknowledged"])
def test_alert_upsert_merges_existing_active_alerts(client, status):
    from app.db import SessionLocal
    from app.models import Alert

    admin, _, farm = _setup(client)
    pond = client.post("/ponds", json={"farm_id": farm["id"], "name": f"Existing {status} Pond"}, headers=admin).json()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with SessionLocal() as db:
        existing = Alert(
            pond_id=pond["id"], kind="sensor", severity="info", status=status,
            start_ts=start, end_ts=start + timedelta(minutes=15), n_samples=2,
            source="cold_start_rule", explanation="[]",
        )
        db.add(existing)
        db.commit()
        existing_id = existing.id

    created, updated = _run_sensor_alert_upsert(pond["id"], [
        ("2026-01-01T00:15:00", "2026-01-01T00:30:00"),
    ])

    assert (created, updated) == (0, 1)
    alerts = client.get(f"/alerts?pond_id={pond['id']}", headers=admin).json()
    assert len(alerts) == 1
    assert alerts[0]["id"] == existing_id
    assert alerts[0]["status"] == status
    assert alerts[0]["end_ts"].startswith("2026-01-01T00:30:00")


@pytest.mark.parametrize("status", ["resolved", "false_alarm"])
def test_alert_upsert_does_not_reopen_closed_alerts(client, status):
    from app.db import SessionLocal
    from app.models import Alert

    admin, _, farm = _setup(client)
    pond = client.post("/ponds", json={"farm_id": farm["id"], "name": f"Closed {status} Pond"}, headers=admin).json()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with SessionLocal() as db:
        existing = Alert(
            pond_id=pond["id"], kind="sensor", severity="info", status=status,
            start_ts=start, end_ts=start, n_samples=1,
            source="cold_start_rule", explanation="[]",
        )
        db.add(existing)
        db.commit()
        existing_id = existing.id

    created, updated = _run_sensor_alert_upsert(pond["id"], [
        ("2026-01-01T00:00:00", "2026-01-01T00:00:00"),
    ])

    assert (created, updated) == (1, 0)
    alerts = client.get(f"/alerts?pond_id={pond['id']}", headers=admin).json()
    assert len(alerts) == 2
    old_alert = next(alert for alert in alerts if alert["id"] == existing_id)
    assert old_alert["status"] == status


def test_competing_alert_upserts_serialize_on_pond_row(tmp_path):
    from app.models import Alert, Base, Farm, Organization, Pond
    from app.services.ingest import _upsert

    database_path = tmp_path / "competing-alert-upserts.sqlite"
    engine = create_engine(f"sqlite:///{database_path}", connect_args={"timeout": 10})
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            organization = Organization(name="Concurrency Test Organization")
            db.add(organization)
            db.flush()
            farm = Farm(organization_id=organization.id, name="Concurrency Test Farm")
            db.add(farm)
            db.flush()
            pond = Pond(farm_id=farm.id, name="Concurrency Test Pond")
            db.add(pond)
            db.commit()
            pond_id = pond.id

        start = pd.Timestamp("2026-01-01T00:00:00")
        alerts = pd.DataFrame([{"start": start, "end": start, "kind": "sensor"}])
        win = pd.DataFrame([{"timestamp": start}])
        barrier = Barrier(2)

        def competing_upsert():
            with Session(engine) as db:
                # Use a detached reference so neither request reads the pond
                # before attempting to acquire the coordination lock.
                pond_ref = Pond(id=pond_id)
                barrier.wait()
                return _upsert(db, pond_ref, alerts, win, None, "cold_start_rule")

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: competing_upsert(), range(2)))

        assert sum(created for created, _ in results) == 1
        assert sum(updated for _, updated in results) == 1
        with Session(engine) as db:
            count = db.scalar(select(func.count()).select_from(Alert).where(Alert.pond_id == pond_id))
        assert count == 1
    finally:
        engine.dispose()


def test_postgresql_engine_uses_read_committed_without_connecting():
    from app.db import _make_engine

    engine = _make_engine("postgresql+psycopg2://test-user:test-password@localhost/test-db")
    try:
        assert engine.dialect._on_connect_isolation_level == "READ COMMITTED"
    finally:
        engine.dispose()
