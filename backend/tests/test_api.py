import pandas as pd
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
    assert client.get(f"/ponds/{pid}/status", headers=op).json()["engine"]["ready"] is False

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
