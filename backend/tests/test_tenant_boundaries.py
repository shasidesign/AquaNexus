from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.main import app
from app.db import SessionLocal
from app.models import Alert


def _register_root(client):
    response = client.post(
        "/auth/register",
        json={
            "email": "root-boundary@example.test",
            "password": "root-password-123",
            "role": "admin",
        },
    )
    assert response.status_code == 201, response.text

    response = client.post(
        "/auth/login",
        data={
            "username": "root-boundary@example.test",
            "password": "root-password-123",
        },
    )
    assert response.status_code == 200, response.text

    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_cross_tenant_pond_reading_and_alert_access_is_blocked(client):
    root_a = _register_root(client)

    # Create an administrator who belongs only to Organization A.
    response = client.post(
        "/auth/register",
        json={
            "email": "admin-a-only@example.test",
            "password": "admin-a-password-123",
            "role": "admin",
        },
        headers=root_a,
    )
    assert response.status_code == 201, response.text

    response = client.post(
        "/organizations",
        json={"name": "Isolated Organization B"},
        headers=root_a,
    )
    assert response.status_code == 201, response.text
    org_b_id = response.json()["id"]

    # Create Organization B's farm and pond using its own organization context.
    response = client.post(
        f"/auth/select-organization/{org_b_id}",
        headers=root_a,
    )
    assert response.status_code == 200, response.text
    root_b = {"Authorization": f"Bearer {response.json()['access_token']}"}

    response = client.post(
        "/farms",
        json={"name": "Private Farm B"},
        headers=root_b,
    )
    assert response.status_code == 201, response.text
    farm_b_id = response.json()["id"]

    response = client.post(
        "/ponds",
        json={"farm_id": farm_b_id, "name": "Private Pond B"},
        headers=root_b,
    )
    assert response.status_code == 201, response.text
    pond_b_id = response.json()["id"]

    # Seed a real alert belonging to Organization B.
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        alert = Alert(
            pond_id=pond_b_id,
            kind="water",
            severity="critical",
            status="open",
            start_ts=now,
            end_ts=now,
            n_samples=1,
            source="test",
            explanation="[]",
        )
        db.add(alert)
        db.commit()
        db.refresh(alert)
        alert_b_id = alert.id

    # Authenticate as an administrator who belongs only to Organization A.
    response = client.post(
        "/auth/login",
        data={
            "username": "admin-a-only@example.test",
            "password": "admin-a-password-123",
        },
    )
    assert response.status_code == 200, response.text
    admin_a = {"Authorization": f"Bearer {response.json()['access_token']}"}

    # Organization A must not see Organization B's farms or ponds.
    farms = client.get("/farms", headers=admin_a)
    assert farms.status_code == 200
    assert all(farm["id"] != farm_b_id for farm in farms.json())

    ponds = client.get("/ponds", headers=admin_a)
    assert ponds.status_code == 200
    assert all(pond["id"] != pond_b_id for pond in ponds.json())

    # Guessed pond IDs must not reveal data or permit operations.
    assert client.get(f"/ponds/{pond_b_id}", headers=admin_a).status_code == 404
    assert client.get(f"/ponds/{pond_b_id}/readings", headers=admin_a).status_code == 404
    assert client.get(f"/ponds/{pond_b_id}/status", headers=admin_a).status_code == 404
    assert client.get(f"/ponds/{pond_b_id}/baseline", headers=admin_a).status_code == 404
    assert client.post(f"/ponds/{pond_b_id}/retrain", headers=admin_a).status_code == 404

    reading_payload = {
        "readings": [
            {
                "ts": "2026-11-26T00:00:00Z",
                "temperature": 27.0,
                "dissolved_oxygen": 6.0,
                "ph": 7.5,
                "ammonia_tan": 0.1,
            }
        ]
    }
    assert client.post(
        f"/ponds/{pond_b_id}/readings",
        json=reading_payload,
        headers=admin_a,
    ).status_code == 404

    # Organization A must not see or modify Organization B's alert.
    alerts = client.get("/alerts", headers=admin_a)
    assert alerts.status_code == 200
    assert all(alert["id"] != alert_b_id for alert in alerts.json())

    assert client.get(f"/alerts/{alert_b_id}", headers=admin_a).status_code == 404
    assert client.post(f"/alerts/{alert_b_id}/acknowledge", headers=admin_a).status_code == 404
    assert client.post(f"/alerts/{alert_b_id}/resolve", headers=admin_a).status_code == 404
    assert client.post(f"/alerts/{alert_b_id}/false-alarm", headers=admin_a).status_code == 404

    # Organization A's administrator is not an administrator or member of B.
    assert client.get(
        f"/organizations/{org_b_id}/members",
        headers=admin_a,
    ).status_code == 403

    add_member = client.post(
        f"/organizations/{org_b_id}/members",
        json={
            "email": "unauthorized@example.test",
            "password": "unauthorized-password-123",
            "role": "operator",
        },
        headers=admin_a,
    )
    assert add_member.status_code == 403
