from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import secrets
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from paho.mqtt.client import MQTTMessage
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal
from app.gateway_client import GatewayClient, GatewayConfig, SQLiteOutbox
from app.models import Alert, Base, Device, DeviceCredential, Farm, MqttInbox, Organization, OrganizationMembership, Pond, Reading, User
from app.mqtt_worker import MqttWorker
from app.services import mqtt_telemetry
from app.services.mqtt_telemetry import MAX_MQTT_PAYLOAD_BYTES, process_mqtt_message


def _auth_headers():
    return {"Authorization": f"Bearer {get_settings().mqtt_callback_secret}"}


def _register(client, serial="MQTT-001"):
    creds = {"email": f"{serial.lower()}@example.test", "password": "mqtt-device-admin-password"}
    assert client.post("/auth/register", json=creds).status_code == 201
    login = client.post("/auth/login", data={"username": creds["email"], "password": creds["password"]})
    admin = {"Authorization": f"Bearer {login.json()['access_token']}"}
    farm = client.post("/farms", headers=admin, json={"name": f"Farm {serial}"}).json()
    pond = client.post("/ponds", headers=admin, json={"farm_id": farm["id"], "name": f"Pond {serial}"}).json()
    result = client.post("/devices", headers=admin, json={
        "pond_id": pond["id"], "name": "MQTT Gateway", "serial_number": serial,
    })
    assert result.status_code == 201, result.text
    return admin, pond, result.json()


def _topic(device_id):
    return f"aquanexus/v1/devices/{device_id}/telemetry"


def _payload(message_id=None, *, sequence=1, temperature=None):
    message_id = message_id or uuid4()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    readings = []
    for index in range(8):
        readings.append({
            "ts": (start + timedelta(minutes=15 * index)).isoformat(),
            "temperature": temperature,
            "dissolved_oxygen": None,
            "ph": None,
            "ammonia_tan": None,
        })
    return json.dumps({
        "message_id": str(message_id),
        "sent_at": datetime.now(timezone.utc).isoformat(),
        "sequence_number": sequence,
        "readings": readings,
    }, separators=(",", ":")).encode(), message_id


def test_mqtt_authentication_reuses_device_credentials_and_binds_client_id(client):
    _admin, _pond, provision = _register(client)
    token = provision["credential"]
    credential_id, secret = token[4:].split(".", 1)
    body = {
        "username": f"aqd_{credential_id}",
        "password": secret,
        "clientid": f"aquanexus-device-{provision['device']['id']}",
    }
    response = client.post("/internal/mqtt/authenticate", headers=_auth_headers(), json=body)
    assert response.status_code == 200 and response.json() == {"result": "allow", "is_superuser": False}
    assert client.post("/internal/mqtt/authenticate", headers=_auth_headers(), json={**body, "password": "x" * 43}).json()["result"] == "deny"
    assert client.post("/internal/mqtt/authenticate", headers=_auth_headers(), json={**body, "clientid": "wrong-client"}).json()["result"] == "deny"
    assert client.post("/internal/mqtt/authenticate", json=body).status_code == 403
    assert client.post("/internal/mqtt/authenticate", headers={"Authorization": "Bearer wrong"}, json=body).status_code == 403


def test_mqtt_authorization_allows_only_exact_device_publish_and_worker_subscribe(client):
    admin, _pond, provision = _register(client)
    token = provision["credential"]
    credential_id = token[4:].split(".", 1)[0]
    identity = {
        "username": f"aqd_{credential_id}",
        "clientid": f"aquanexus-device-{provision['device']['id']}",
        "qos": "1", "retain": "false",
    }
    allow = client.post("/internal/mqtt/authorize", headers=_auth_headers(), json={
        **identity, "topic": _topic(provision["device"]["id"]), "action": "publish",
    })
    assert allow.status_code == 200 and allow.json()["result"] == "allow"
    for topic, action, retain in (
        (_topic(uuid4()), "publish", False),
        ("aquanexus/v2/devices/x/telemetry", "publish", False),
        (_topic(provision["device"]["id"]), "subscribe", False),
        (_topic(provision["device"]["id"]), "publish", True),
    ):
        result = client.post("/internal/mqtt/authorize", headers=_auth_headers(), json={
            **identity, "topic": topic, "action": action, "retain": retain,
        })
        assert result.status_code == 200 and result.json()["result"] == "deny"

    worker = {
        "username": get_settings().mqtt_worker_username,
        "clientid": get_settings().mqtt_worker_client_id,
        "topic": "aquanexus/v1/devices/+/telemetry", "action": "subscribe", "qos": 1,
    }
    assert client.post("/internal/mqtt/authorize", headers=_auth_headers(), json=worker).json()["result"] == "allow"
    assert client.post("/internal/mqtt/authorize", headers=_auth_headers(), json={**worker, "action": "publish"}).json()["result"] == "deny"

    assert client.post(f"/devices/{provision['device']['id']}/revoke", headers=admin).status_code == 200
    revoked = client.post("/internal/mqtt/authorize", headers=_auth_headers(), json={
        **identity, "topic": _topic(provision["device"]["id"]), "action": "publish",
    })
    assert revoked.json()["result"] == "deny"


def test_worker_authentication_uses_a_separate_service_identity(client):
    settings = get_settings()
    response = client.post("/internal/mqtt/authenticate", headers=_auth_headers(), json={
        "username": settings.mqtt_worker_username,
        "password": settings.mqtt_worker_password,
        "clientid": settings.mqtt_worker_client_id,
    })
    assert response.status_code == 200 and response.json()["result"] == "allow"
    denied = client.post("/internal/mqtt/authenticate", headers=_auth_headers(), json={
        "username": settings.mqtt_worker_username,
        "password": "wrong",
        "clientid": settings.mqtt_worker_client_id,
    })
    assert denied.json()["result"] == "deny"


def test_mqtt_inbox_processes_then_deduplicates_and_rejects_changed_payload(client):
    _admin, pond, provision = _register(client)
    topic = _topic(provision["device"]["id"])
    raw, message_id = _payload()
    with SessionLocal() as db:
        first = process_mqtt_message(topic, raw, db)
    assert first.status == "processed" and first.acknowledge
    with SessionLocal() as db:
        repeated = process_mqtt_message(topic, raw, db)
    assert repeated.status == "duplicate" and repeated.acknowledge
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Reading).where(Reading.pond_id == pond["id"])) == 8
        assert db.scalar(select(func.count()).select_from(Alert).where(Alert.pond_id == pond["id"])) == 1

    changed, _ = _payload(message_id, sequence=2)
    with SessionLocal() as db:
        conflict = process_mqtt_message(topic, changed, db)
        inbox = db.scalar(select(MqttInbox).where(MqttInbox.device_id == UUID(provision["device"]["id"]), MqttInbox.message_id == message_id))
    assert conflict.status == "rejected" and conflict.acknowledge
    assert inbox.status == "processed" and inbox.failure_code == "message_id_payload_conflict"
    assert inbox.conflict_payload_sha256 is not None


def test_retry_after_ingest_commit_reprocesses_alert_analysis_without_duplicate_readings(client, monkeypatch):
    _admin, pond, provision = _register(client)
    topic = _topic(provision["device"]["id"])
    raw, message_id = _payload()
    real_ingest = mqtt_telemetry.ingest

    def fail_after_ingest(*args, **kwargs):
        result = real_ingest(*args, **kwargs)
        raise RuntimeError("simulated post-commit analysis failure")

    monkeypatch.setattr(mqtt_telemetry, "ingest", fail_after_ingest)
    with SessionLocal() as db:
        first = process_mqtt_message(topic, raw, db)
    assert first.status == "retry" and not first.acknowledge
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Reading).where(Reading.pond_id == pond["id"])) == 8
        inbox = db.scalar(select(MqttInbox).where(MqttInbox.message_id == message_id))
        assert inbox.status == "retry" and inbox.processed_at is None
        # Respect the production retry backoff while making the row eligible in
        # this deterministic test; the failure above already proved it persisted.
        inbox.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()

    monkeypatch.setattr(mqtt_telemetry, "ingest", real_ingest)
    with SessionLocal() as db:
        retried = process_mqtt_message(topic, raw, db)
    assert retried.status == "processed" and retried.acknowledge
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Reading).where(Reading.pond_id == pond["id"])) == 8
        assert db.scalar(select(func.count()).select_from(Alert).where(Alert.pond_id == pond["id"])) == 1
        alert = db.scalar(select(Alert).where(Alert.pond_id == pond["id"]))
        assert alert.n_samples == 8


@pytest.mark.parametrize("raw,code", [
    (b"not-json", "invalid_json"),
    (b"{}", "invalid_envelope"),
    (b"x" * (MAX_MQTT_PAYLOAD_BYTES + 1), "payload_too_large"),
])
def test_permanent_mqtt_rejections_are_durable_and_safe_to_ack(client, raw, code):
    _admin, _pond, provision = _register(client)
    topic = _topic(provision["device"]["id"])
    with SessionLocal() as db:
        result = process_mqtt_message(topic, raw, db)
    assert result.status == "rejected" and result.acknowledge and result.failure_code == code
    with SessionLocal() as db:
        row = db.scalar(select(MqttInbox).where(MqttInbox.device_id == UUID(provision["device"]["id"])))
        assert row.status == "rejected" and row.payload_sha256 is not None
        assert raw.decode("utf-8", errors="ignore")[:100] not in (row.failure_code or "")


def test_concurrent_mqtt_duplicate_delivery_is_safe_with_separate_sqlite_sessions(tmp_path):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'mqtt-inbox-race.sqlite').as_posix()}",
        connect_args={"timeout": 10},
    )
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            org = Organization(name="MQTT Race Organization")
            user = User(email="mqtt-race@example.test", password_hash="test", role="admin")
            db.add_all([org, user])
            db.flush()
            farm = Farm(organization_id=org.id, name="MQTT Race Farm")
            db.add(farm)
            db.flush()
            pond = Pond(farm_id=farm.id, name="MQTT Race Pond")
            db.add(pond)
            db.flush()
            device = Device(organization_id=org.id, pond_id=pond.id, name="MQTT Race", serial_number="MQTT-RACE", created_by_user_id=user.id)
            db.add(device)
            db.commit()
            device_id, pond_id = device.id, pond.id

        topic = _topic(device_id)
        raw, _ = _payload()
        barrier = Barrier(2)

        def deliver(_):
            with Session(engine) as db:
                barrier.wait()
                return process_mqtt_message(topic, raw, db).status

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(deliver, range(2)))
        assert "processed" in results
        assert all(value in {"processed", "retry", "duplicate"} for value in results)
        with Session(engine) as db:
            assert db.scalar(select(func.count()).select_from(Reading).where(Reading.pond_id == pond_id)) == 8
            assert db.scalar(select(func.count()).select_from(Alert).where(Alert.pond_id == pond_id)) == 1
            inbox = db.scalar(select(MqttInbox).where(MqttInbox.device_id == device_id))
            assert inbox.status == "processed"
    finally:
        engine.dispose()


def test_gateway_outbox_persists_stable_ids_and_tls_verification(tmp_path):
    device_id = uuid4()
    token = f"aqd_{uuid4()}.{secrets.token_urlsafe(32)}"
    outbox_path = tmp_path / "gateway.sqlite"
    config = GatewayConfig(device_id, token, "mqtt.example.test", 8883, "", str(outbox_path))
    gateway = GatewayClient(config)
    message_id = gateway.enqueue_readings([{
        "ts": "2026-01-01T00:00:00Z", "temperature": 28, "dissolved_oxygen": 6,
        "ph": 7.7, "ammonia_tan": 0.4,
    }], sequence_number=0, simulated=True)
    context = gateway.client._ssl_context
    assert context.verify_mode == 2 and context.check_hostname is True
    gateway.close()

    restored = SQLiteOutbox(str(outbox_path))
    pending = restored.pending()
    assert len(pending) == 1 and pending[0][0] == str(message_id)
    envelope = json.loads(pending[0][2])
    assert envelope["message_id"] == str(message_id) and envelope["simulated"] is True
    restored.acknowledge(str(message_id))
    assert restored.pending() == []
    restored.close()


def test_worker_only_acknowledges_terminal_outcomes(monkeypatch):
    import app.mqtt_worker as worker_module
    from app.services.mqtt_telemetry import MqttOutcome

    class FakeClient:
        def __init__(self):
            self.acked = []
            self.disconnected = False
        def ack(self, mid, qos):
            self.acked.append((mid, qos))
            return 0
        def disconnect(self):
            self.disconnected = True

    class Message:
        topic = "aquanexus/v1/devices/id/telemetry"
        payload = b"{}"
        mid = 7
        qos = 1
        dup = False

    monkeypatch.setattr(worker_module, "process_mqtt_message", lambda *_a, **_k: MqttOutcome("retry"))
    worker = MqttWorker()
    fake = FakeClient()
    worker._on_message(fake, None, Message())
    assert fake.acked == [] and fake.disconnected

    monkeypatch.setattr(worker_module, "process_mqtt_message", lambda *_a, **_k: MqttOutcome("processed"))
    fake = FakeClient()
    worker._on_message(fake, None, Message())
    assert fake.acked == [(7, 1)] and not fake.disconnected
    worker.stop_event.set()
