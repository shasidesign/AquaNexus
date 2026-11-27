import pandas as pd
from aquasentinel_ml.simulator import simulate_farm
from datetime import datetime, timedelta, timezone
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


def test_cold_start_critical_rule_then_engine_alerts_and_feedback(client):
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
    base = client.get(f"/ponds/{pid}/baseline?channel=dissolved_oxygen", headers=op).json()
    assert base["ready"] and len(base["band"]) == 24 and base["confidence"] > 0.3

    aid = water[0]["id"]
    assert client.post(f"/alerts/{aid}/acknowledge", headers=op).json()["status"] == "acknowledged"
    assert client.post(f"/alerts/{aid}/acknowledge", headers=op).status_code == 409
    gate_before = status["engine"]["gate_threshold"]
    assert client.post(f"/alerts/{aid}/false-alarm", headers=op).json()["status"] == "false_alarm"
    assert client.get(f"/ponds/{pid}/status", headers=op).json()["engine"]["gate_threshold"] > gate_before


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
