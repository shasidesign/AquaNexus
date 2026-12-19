from datetime import datetime, timedelta, timezone
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.deps import ActiveContext
from app.device_auth import DevicePrincipal, current_device
from app.device_security import issue_credential
from app.models import Alert, AuditLog, Base, Device, DeviceCredential, Farm, Organization, OrganizationMembership, Pond, Reading, User
from app.routers.devices import device_readings, revoke_device, rotate_credential
from app.schemas import CredentialRotateRequest, DeviceReadingsIn, ReadingIn
from fastapi import HTTPException


ADMIN = {"email": "device-admin@example.test", "password": "device-admin-password"}
OPERATOR = {"email": "device-operator@example.test", "password": "device-operator-password"}


def _login(client, credentials):
    response = client.post("/auth/login", data={"username": credentials["email"], "password": credentials["password"]})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _setup(client):
    assert client.post("/auth/register", json=ADMIN).status_code == 201
    admin = _login(client, ADMIN)
    assert client.post("/auth/register", json=OPERATOR, headers=admin).status_code == 201
    operator = _login(client, OPERATOR)
    farm = client.post("/farms", json={"name": "Device Farm"}, headers=admin).json()
    pond = client.post("/ponds", json={"farm_id": farm["id"], "name": "Device Pond"}, headers=admin).json()
    return admin, operator, farm, pond


def _register_device(client, admin, pond_id, serial="GW-001"):
    return client.post("/devices", headers=admin, json={
        "pond_id": pond_id,
        "name": "North gateway",
        "serial_number": serial,
        "manufacturer": "Aqua Devices",
        "hardware_model": "AQ-4",
        "firmware_version": "1.2.3",
    })


def _device_headers(token):
    return {"Authorization": f"Bearer {token}"}


def _missing_readings(start=datetime(2026, 1, 1, tzinfo=timezone.utc)):
    return {"readings": [
        {
            "ts": (start + timedelta(minutes=15 * i)).isoformat(),
            "temperature": None,
            "dissolved_oxygen": None,
            "ph": None,
            "ammonia_tan": None,
        }
        for i in range(8)
    ]}


def test_device_registration_is_one_time_and_secret_is_not_persisted_or_returned(client):
    admin, operator, _, pond = _setup(client)
    response = _register_device(client, admin, pond["id"])
    assert response.status_code == 201, response.text
    data = response.json()
    token = data["credential"]
    assert token.startswith("aqd_") and "." in token
    assert data["device"]["status"] == "active"
    assert data["device"]["pond_id"] == pond["id"]

    with SessionLocal() as db:
        credential = db.scalar(select(DeviceCredential).where(DeviceCredential.device_id == UUID(data["device"]["id"])))
        assert credential is not None
        assert token not in credential.secret_digest
        assert token.split(".", 1)[1] not in credential.secret_digest

    for path in ("/devices", f"/devices/{data['device']['id']}"):
        listed = client.get(path, headers=admin)
        assert listed.status_code == 200
        assert token not in json.dumps(listed.json())
        assert "secret_digest" not in json.dumps(listed.json())
    assert client.post("/devices", headers=operator, json={"pond_id": pond["id"], "name": "x", "serial_number": "x"}).status_code == 403


def test_device_registration_rejects_duplicate_serial_invalid_pond_and_second_gateway(client):
    admin, _, _, pond = _setup(client)
    assert _register_device(client, admin, pond["id"]).status_code == 201
    assert _register_device(client, admin, pond["id"], "GW-001").status_code == 409
    assert _register_device(client, admin, 999999, "GW-002").status_code == 404
    assert _register_device(client, admin, pond["id"], "GW-002").status_code == 409


def test_concurrent_provisioning_is_guarded_by_serial_and_active_pond_constraints(tmp_path):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'device-provisioning-races.sqlite').as_posix()}",
        connect_args={"timeout": 10},
    )
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            organization = Organization(name="Provisioning Race Organization")
            user = User(email="race-admin@example.test", password_hash="test", role="admin")
            db.add_all([organization, user])
            db.flush()
            farm = Farm(organization_id=organization.id, name="Race Farm")
            db.add(farm)
            db.flush()
            ponds = [Pond(farm_id=farm.id, name=f"Race Pond {n}") for n in range(3)]
            db.add_all(ponds)
            db.commit()
            organization_id, user_id = organization.id, user.id
            pond_ids = [pond.id for pond in ponds]

        def compete(assignments):
            barrier = Barrier(2)

            def insert(serial, pond_id):
                with Session(engine) as db:
                    barrier.wait()
                    db.add(Device(
                        organization_id=organization_id, pond_id=pond_id,
                        name="Race gateway", serial_number=serial,
                        status="active", created_by_user_id=user_id,
                    ))
                    try:
                        db.commit()
                        return "created"
                    except IntegrityError:
                        db.rollback()
                        return "conflict"

            with ThreadPoolExecutor(max_workers=2) as pool:
                return list(pool.map(lambda args: insert(*args), assignments))

        # Different serials still cannot claim the same active pond.
        gateway_results = compete([("RACE-A", pond_ids[0]), ("RACE-B", pond_ids[0])])
        assert sorted(gateway_results) == ["conflict", "created"]
        # The same organization cannot reuse a serial on a different pond.
        serial_results = compete([("RACE-C", pond_ids[1]), ("RACE-C", pond_ids[2])])
        assert sorted(serial_results) == ["conflict", "created"]
    finally:
        engine.dispose()


def _seed_concurrency_device(engine, serial="CONCURRENT-GW"):
    with Session(engine) as db:
        organization = Organization(name=f"Concurrency Organization {serial}")
        user = User(email=f"concurrency-{serial.lower()}@example.test", password_hash="test", role="admin")
        db.add_all([organization, user])
        db.flush()
        membership = OrganizationMembership(organization_id=organization.id, user_id=user.id, role="admin")
        db.add(membership)
        farm = Farm(organization_id=organization.id, name="Concurrency Farm")
        db.add(farm)
        db.flush()
        pond = Pond(farm_id=farm.id, name="Concurrency Pond")
        db.add(pond)
        db.flush()
        device = Device(
            organization_id=organization.id, pond_id=pond.id, name="Concurrency Gateway",
            serial_number=serial, status="active", created_by_user_id=user.id,
        )
        db.add(device)
        db.flush()
        credential, plaintext = issue_credential(device.id)
        db.add(credential)
        db.commit()
        return organization.id, user.id, membership.id, pond.id, device.id, credential.id, plaintext


def test_concurrent_credential_rotations_serialize_on_separate_sqlite_connections(tmp_path):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'device-rotation-races.sqlite').as_posix()}",
        connect_args={"timeout": 10},
    )
    Base.metadata.create_all(engine)
    try:
        organization_id, user_id, membership_id, _, device_id, _, _ = _seed_concurrency_device(engine, "ROTATE-GW")
        barrier = Barrier(2)

        def rotate(_):
            with Session(engine) as db:
                user = db.get(User, user_id)
                organization = db.get(Organization, organization_id)
                membership = db.get(OrganizationMembership, membership_id)
                ctx = ActiveContext(user, organization, membership)
                barrier.wait()
                result = rotate_credential(
                    device_id, CredentialRotateRequest(grace_minutes=5), ctx, db, user, organization_id,
                )
                return result.credential

        with ThreadPoolExecutor(max_workers=2) as pool:
            issued = list(pool.map(rotate, range(2)))
        assert len(set(issued)) == 2
        with Session(engine) as db:
            credentials = db.scalars(select(DeviceCredential).where(DeviceCredential.device_id == device_id)).all()
            current = [credential for credential in credentials if credential.expires_at is None]
            assert len(credentials) == 3
            assert len(current) == 1
            assert all(credential.status == "active" for credential in credentials)
    finally:
        engine.dispose()


def test_concurrent_device_authentication_and_revocation_rejects_followup_requests(tmp_path):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'device-auth-revoke-races.sqlite').as_posix()}",
        connect_args={"timeout": 10},
    )
    Base.metadata.create_all(engine)
    try:
        organization_id, user_id, membership_id, _, device_id, _, token = _seed_concurrency_device(engine, "AUTH-REVOKE-GW")
        barrier = Barrier(2)

        def authenticate(_):
            with Session(engine) as db:
                barrier.wait()
                try:
                    principal = current_device(f"Bearer {token}", db)
                    db.commit()
                    return principal.device.id
                except HTTPException:
                    db.rollback()
                    return None

        def revoke(_):
            with Session(engine) as db:
                user = db.get(User, user_id)
                organization = db.get(Organization, organization_id)
                membership = db.get(OrganizationMembership, membership_id)
                ctx = ActiveContext(user, organization, membership)
                barrier.wait()
                revoke_device(device_id, ctx, db, user, organization_id)
                return True

        with ThreadPoolExecutor(max_workers=2) as pool:
            auth_future = pool.submit(authenticate, 1)
            revoke_future = pool.submit(revoke, 2)
            assert revoke_future.result() is True
            assert auth_future.result() in (None, device_id)
        with Session(engine) as db:
            with pytest.raises(HTTPException) as error:
                current_device(f"Bearer {token}", db)
            assert error.value.status_code == 401
    finally:
        engine.dispose()


def test_concurrent_device_telemetry_deduplicates_readings_and_merges_alerts(tmp_path):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'device-telemetry-races.sqlite').as_posix()}",
        connect_args={"timeout": 10},
    )
    Base.metadata.create_all(engine)
    try:
        _, _, _, pond_id, device_id, credential_id, _ = _seed_concurrency_device(engine, "TELEMETRY-GW")
        body = DeviceReadingsIn(readings=[
            ReadingIn(ts=datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=15 * i))
            for i in range(8)
        ])
        barrier = Barrier(2)

        def submit(_):
            with Session(engine) as db:
                device = db.get(Device, device_id)
                credential = db.get(DeviceCredential, credential_id)
                principal = DevicePrincipal(device=device, credential=credential)
                barrier.wait()
                return device_readings(body, principal, db)

        from app.services.engines import registry
        registry.clear()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, range(2)))
        assert sum(result.stored for result in results) == 8
        assert sum(result.duplicates for result in results) == 8
        assert sum(result.alerts_created for result in results) == 1
        assert sum(result.alerts_updated for result in results) == 1
        with Session(engine) as db:
            assert db.scalar(select(func.count()).select_from(Reading).where(Reading.pond_id == pond_id)) == 8
            assert db.scalar(select(func.count()).select_from(Alert).where(Alert.pond_id == pond_id)) == 1
    finally:
        from app.services.engines import registry
        registry.clear()
        engine.dispose()


def test_device_update_reassignment_and_gateway_assignment_guard(client):
    admin, _, farm, pond = _setup(client)
    other_pond = client.post("/ponds", headers=admin, json={"farm_id": farm["id"], "name": "Other Pond"}).json()
    first = _register_device(client, admin, pond["id"], "GW-A").json()["device"]
    second = _register_device(client, admin, other_pond["id"], "GW-B").json()["device"]

    metadata = client.patch(f"/devices/{first['id']}", headers=admin, json={"firmware_version": "2.0"})
    assert metadata.status_code == 200
    assert metadata.json()["firmware_version"] == "2.0"
    assert client.patch(f"/devices/{first['id']}", headers=admin, json={"pond_id": other_pond["id"]}).status_code == 409

    assert client.patch(f"/devices/{second['id']}", headers=admin, json={"status": "suspended"}).status_code == 200
    moved = client.patch(f"/devices/{first['id']}", headers=admin, json={"pond_id": other_pond["id"]})
    assert moved.status_code == 200
    assert moved.json()["pond_id"] == other_pond["id"]
    assert client.patch(f"/devices/{second['id']}", headers=admin, json={"status": "active"}).status_code == 409


def test_device_management_is_organization_scoped(client):
    admin_a, operator_a, _, pond_a = _setup(client)
    device_a = _register_device(client, admin_a, pond_a["id"], "ORG-A").json()["device"]
    org_b = client.post("/organizations", headers=admin_a, json={"name": "Organization B"}).json()
    token_b = client.post(f"/auth/select-organization/{org_b['id']}", headers=admin_a).json()["access_token"]
    admin_b = _device_headers(token_b)
    farm_b = client.post("/farms", headers=admin_b, json={"name": "Private Farm"}).json()
    pond_b = client.post("/ponds", headers=admin_b, json={"farm_id": farm_b["id"], "name": "Private Pond"}).json()
    device_b_response = _register_device(client, admin_b, pond_b["id"], "ORG-B")
    assert device_b_response.status_code == 201, device_b_response.text
    device_b = device_b_response.json()["device"]

    assert client.get(f"/devices/{device_b['id']}", headers=operator_a).status_code == 404
    assert client.patch(f"/devices/{device_b['id']}", headers=admin_a, json={"name": "stolen"}).status_code == 404
    assert client.post(f"/devices/{device_b['id']}/revoke", headers=admin_a).status_code == 404
    listed_a = client.get("/devices", headers=admin_a).json()
    assert all(item["id"] != device_b["id"] for item in listed_a["items"])
    assert client.post("/devices", headers=admin_a, json={
        "pond_id": pond_b["id"], "name": "spoof", "serial_number": "SPOOF",
    }).status_code == 404
    with SessionLocal() as db:
        assert db.scalar(select(Device).where(Device.id == UUID(device_a["id"]))) is not None


def test_device_authentication_is_separate_and_rejects_bad_or_user_credentials(client):
    admin, _, _, pond = _setup(client)
    token = _register_device(client, admin, pond["id"]).json()["credential"]
    user_jwt = admin["Authorization"].split(" ", 1)[1]

    assert client.post("/devices/me/heartbeat", headers=_device_headers(token)).status_code == 200
    assert client.post("/devices/me/heartbeat", headers=_device_headers(user_jwt)).status_code == 401
    assert client.post("/devices/me/heartbeat", headers=_device_headers("not-a-device-token")).status_code == 401
    credential_id, _ = token[4:].split(".", 1)
    random_token = f"aqd_{credential_id}." + "A" * 43
    assert client.post("/devices/me/heartbeat", headers=_device_headers(random_token)).status_code == 401
    assert client.get("/ponds", headers=_device_headers(token)).status_code == 401


def test_device_telemetry_uses_assigned_pond_reuses_ingestion_and_tracks_success(client):
    admin, _, _, pond = _setup(client)
    provision = _register_device(client, admin, pond["id"]).json()
    token, device_id = provision["credential"], provision["device"]["id"]
    headers = _device_headers(token)
    body = _missing_readings()

    first = client.post("/devices/me/readings", headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert first.json()["stored"] == 8
    assert first.json()["alerts_created"] == 1
    second = client.post("/devices/me/readings", headers=headers, json=body)
    assert second.status_code == 200, second.text
    assert second.json()["stored"] == 0
    assert second.json()["duplicates"] == 8
    assert second.json()["alerts_updated"] == 1

    with SessionLocal() as db:
        rows = db.scalars(select(Reading).where(Reading.pond_id == pond["id"])).all()
        device = db.get(Device, UUID(device_id))
        assert len(rows) == 8
        assert all(not row.is_simulated for row in rows)
        assert device.last_successful_ingestion_at is not None
    heartbeat = client.post("/devices/me/heartbeat", headers=headers)
    assert heartbeat.status_code == 200
    with SessionLocal() as db:
        device = db.get(Device, UUID(device_id))
        credential = db.scalar(select(DeviceCredential).where(DeviceCredential.device_id == device.id))
        assert device.last_seen_at is not None
        assert credential.last_used_at is not None


def test_device_telemetry_rejects_spoofing_invalid_and_future_requests(client):
    admin, _, _, pond = _setup(client)
    token = _register_device(client, admin, pond["id"]).json()["credential"]
    headers = _device_headers(token)
    body = _missing_readings()
    body["pond_id"] = 99999
    assert client.post("/devices/me/readings", headers=headers, json=body).status_code == 422
    body = _missing_readings()
    body["organization_id"] = 99999
    assert client.post("/devices/me/readings", headers=headers, json=body).status_code == 422
    assert client.post("/devices/me/readings", headers=headers, json={}).status_code == 422

    future = datetime.now(timezone.utc) + timedelta(minutes=10)
    invalid = {"readings": [{
        "ts": future.isoformat(), "temperature": 28, "dissolved_oxygen": -3,
        "ph": 7.8, "ammonia_tan": 0.4,
    }]}
    assert client.post("/devices/me/readings", headers=headers, json=invalid).status_code == 422
    out_of_range = {"readings": [{
        "ts": "2026-02-01T00:00:00Z", "temperature": 28, "dissolved_oxygen": -3,
        "ph": 7.8, "ammonia_tan": 0.4,
    }]}
    response = client.post("/devices/me/readings", headers=headers, json=out_of_range)
    assert response.status_code == 200
    assert response.json()["invalid"] == 1


def test_device_rotation_grace_expiry_and_individual_revocation(client):
    admin, _, _, pond = _setup(client)
    original = _register_device(client, admin, pond["id"]).json()
    old_token = original["credential"]
    rotated = client.post(f"/devices/{original['device']['id']}/credentials/rotate", headers=admin, json={"grace_minutes": 5})
    assert rotated.status_code == 200, rotated.text
    new_token = rotated.json()["credential"]
    assert new_token != old_token
    assert client.post("/devices/me/heartbeat", headers=_device_headers(old_token)).status_code == 200
    assert client.post("/devices/me/heartbeat", headers=_device_headers(new_token)).status_code == 200

    with SessionLocal() as db:
        old_credential_id = rotated.json()["credential_id"]
        credentials = db.scalars(select(DeviceCredential).where(
            DeviceCredential.device_id == UUID(original["device"]["id"]))).all()
        previous = next(credential for credential in credentials if str(credential.id) != old_credential_id)
        previous_credential_id = previous.id
        previous.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()

    assert client.post("/devices/me/heartbeat", headers=_device_headers(old_token)).status_code == 401
    assert client.post(f"/devices/{original['device']['id']}/credentials/{previous_credential_id}/revoke", headers=admin).status_code == 200
    assert client.post(f"/devices/{original['device']['id']}/credentials/{previous_credential_id}/revoke", headers=admin).status_code == 200
    assert client.post(f"/devices/{original['device']['id']}/credentials/{old_credential_id}/revoke", headers=admin).status_code == 200
    assert client.post("/devices/me/heartbeat", headers=_device_headers(new_token)).status_code == 401


def test_device_suspension_revocation_and_repeated_revocation(client):
    admin, _, _, pond = _setup(client)
    provision = _register_device(client, admin, pond["id"]).json()
    path = f"/devices/{provision['device']['id']}"
    assert client.patch(path, headers=admin, json={"status": "suspended"}).status_code == 200
    assert client.post("/devices/me/heartbeat", headers=_device_headers(provision["credential"])).status_code == 401
    assert client.patch(path, headers=admin, json={"status": "active"}).status_code == 200
    assert client.post(f"{path}/revoke", headers=admin).status_code == 200
    assert client.post(f"{path}/revoke", headers=admin).status_code == 200
    assert client.post("/devices/me/heartbeat", headers=_device_headers(provision["credential"])).status_code == 401
    detail = client.get(path, headers=admin).json()
    assert detail["status"] == "revoked"
    assert all(credential["status"] == "revoked" for credential in detail["credentials"])


def test_device_audit_records_lifecycle_without_credentials(client):
    admin, _, _, pond = _setup(client)
    provision = _register_device(client, admin, pond["id"]).json()
    rotated = client.post(f"/devices/{provision['device']['id']}/credentials/rotate", headers=admin, json={}).json()
    client.post(f"/devices/{provision['device']['id']}/revoke", headers=admin)
    token = provision["credential"]
    secret = token.split(".", 1)[1]
    with SessionLocal() as db:
        logs = db.scalars(select(AuditLog).where(AuditLog.action.like("device.%"))).all()
        actions = {log.action for log in logs}
        details = " ".join(log.detail for log in logs)
    assert {"device.register", "device.credential.rotate", "device.revoke"} <= actions
    assert token not in details and secret not in details and rotated["credential"] not in details


@pytest.mark.parametrize(
    ("pepper", "expected_message"),
    [
        ("", "DEVICE_TOKEN_PEPPER"),
        ("short", "DEVICE_TOKEN_PEPPER"),
        ("a-distinct-long-device-token-pepper-0123456789", "JWT_SECRET"),
    ],
)
def test_production_requires_a_strong_separate_device_pepper(pepper, expected_message):
    from app.config import Settings
    from app.main import validate_production_settings

    settings = Settings(
        environment="production",
        jwt_secret="a-long-jwt-secret-that-is-not-the-device-pepper-987654321",
        device_token_pepper=pepper,
        allow_bootstrap_admin=False,
    )
    if expected_message == "JWT_SECRET":
        settings.device_token_pepper = settings.jwt_secret
    with pytest.raises(RuntimeError, match=expected_message):
        validate_production_settings(settings)


def test_production_settings_accept_independent_strong_secrets():
    from app.config import Settings
    from app.main import validate_production_settings

    settings = Settings(
        environment="production",
        jwt_secret="a-long-jwt-secret-that-is-not-the-device-pepper-987654321",
        device_token_pepper="a-long-device-pepper-that-is-not-the-jwt-secret-123456",
        mqtt_callback_secret="a-long-mqtt-callback-secret-distinct-from-others-123456",
        mqtt_worker_password="a-long-mqtt-worker-password-distinct-from-others-123456",
        mqtt_management_key="scoped-connections-only-key",
        mqtt_management_secret="a-long-management-secret-distinct-from-all-others-123456",
        allow_bootstrap_admin=False,
    )
    validate_production_settings(settings)
