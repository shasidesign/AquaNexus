from fastapi.testclient import TestClient
from app.main import app


def _register_bootstrap(client):
    r = client.post("/auth/register", json={"email": "root@example.test", "password": "root-password-123", "role": "admin"})
    assert r.status_code == 201, r.text
    r = client.post("/auth/login", data={"username": "root@example.test", "password": "root-password-123"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_organization_data_isolation(client):
    org_a_token = _register_bootstrap(client)
    farm_a = client.post("/farms", json={"name": "Farm A"}, headers=org_a_token)
    assert farm_a.status_code == 201, farm_a.text

    org_b = client.post("/organizations", json={"name": "Organization B"}, headers=org_a_token)
    assert org_b.status_code == 201, org_b.text
    org_b_id = org_b.json()["id"]
    selected = client.post(f"/auth/select-organization/{org_b_id}", headers=org_a_token)
    assert selected.status_code == 200, selected.text
    org_b_token = {"Authorization": f"Bearer {selected.json()['access_token']}"}

    farm_b = client.post("/farms", json={"name": "Farm B"}, headers=org_b_token)
    assert farm_b.status_code == 201, farm_b.text
    assert [f["name"] for f in client.get("/farms", headers=org_b_token).json()] == ["Farm B"]

    selected_a = client.post("/auth/select-organization/1", headers=org_b_token)
    assert selected_a.status_code == 200, selected_a.text
    org_a_again = {"Authorization": f"Bearer {selected_a.json()['access_token']}"}
    assert [f["name"] for f in client.get("/farms", headers=org_a_again).json()] == ["Farm A"]
    assert client.get(f"/farms/{farm_b.json()['id']}", headers=org_a_again).status_code == 404


def test_membership_role_is_scoped_to_active_organization(client):
    admin_a = _register_bootstrap(client)
    created = client.post("/auth/register", json={
        "email": "worker@example.test", "password": "worker-password-123", "role": "operator"
    }, headers=admin_a)
    assert created.status_code == 201, created.text
    org_b = client.post("/organizations", json={"name": "Second Org"}, headers=admin_a).json()
    add = client.post(f"/organizations/{org_b['id']}/members", json={
        "email": "worker@example.test", "role": "admin"
    }, headers=admin_a)
    assert add.status_code == 201, add.text

    login = client.post("/auth/login", data={"username": "worker@example.test", "password": "worker-password-123"})
    assert login.status_code == 200, login.text
    worker_a = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert client.post("/farms", json={"name": "Denied"}, headers=worker_a).status_code == 403

    switch = client.post(f"/auth/select-organization/{org_b['id']}", headers=worker_a)
    assert switch.status_code == 200, switch.text
    worker_b = {"Authorization": f"Bearer {switch.json()['access_token']}"}
    assert client.post("/farms", json={"name": "Allowed"}, headers=worker_b).status_code == 201
