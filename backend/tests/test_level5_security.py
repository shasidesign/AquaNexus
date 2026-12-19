"""Level 5 security, session revocation, rate-limiting, MQTT replay, and load resilience tests."""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.main import rate_limiter
from app.models import Organization, OrganizationMembership, RevokedToken, User
from app.security import create_token, hash_password
from app.services.mqtt_telemetry import process_mqtt_message


def _register_and_login(client, email: str, password: str = "StrongPass-2026!"):
    reg = client.post("/auth/register", json={"email": email, "password": password, "role": "admin"})
    assert reg.status_code == 201, reg.text
    login = client.post("/auth/login", data={"username": email, "password": password})
    assert login.status_code == 200, login.text
    return login.json()


def test_password_policy_rejects_weak_and_accepts_strong(client):
    _register_and_login(client, "policy-root@example.test")
    login = client.post("/auth/login", data={"username": "policy-root@example.test", "password": "StrongPass-2026!"}).json()
    headers = {"Authorization": f"Bearer {login['access_token']}"}

    for weak in ("password123", "12345678", "abcdefgh", "        ", "weakuser@example.test"):
        r = client.post("/auth/register", headers=headers, json={
            "email": "weakuser@example.test",
            "password": weak,
            "role": "operator",
        })
        assert r.status_code == 422, f"Expected 422 for weak password {weak!r}, got {r.status_code}"

    ok = client.post("/auth/register", headers=headers, json={
        "email": "goodop@example.test",
        "password": "correct-horse-battery",
        "role": "operator",
    })
    assert ok.status_code == 201


def test_logout_revokes_token_and_blocks_reuse(client):
    session = _register_and_login(client, "logout-user@example.test")
    headers = {"Authorization": f"Bearer {session['access_token']}"}

    assert client.get("/auth/me", headers=headers).status_code == 200

    out = client.post("/auth/logout", headers=headers)
    assert out.status_code == 200
    assert out.json() == {"status": "logged_out"}

    reused = client.get("/auth/me", headers=headers)
    assert reused.status_code == 401
    assert reused.json()["detail"] == "Session has been revoked"

    with SessionLocal() as db:
        revoked = db.scalars(select(RevokedToken)).all()
        assert len(revoked) >= 1


def test_inactive_user_blocked_on_login_and_existing_token(client):
    session = _register_and_login(client, "deactivated@example.test")
    headers = {"Authorization": f"Bearer {session['access_token']}"}
    assert client.get("/auth/me", headers=headers).status_code == 200

    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == "deactivated@example.test"))
        assert user is not None
        user.is_active = False
        db.commit()

    assert client.get("/auth/me", headers=headers).status_code == 401
    login = client.post("/auth/login", data={"username": "deactivated@example.test", "password": "StrongPass-2026!"})
    assert login.status_code == 401


def test_jwt_missing_issuer_audience_or_jti_rejected(client):
    _register_and_login(client, "jwt-check@example.test")
    settings = get_settings()
    forged = jwt.encode(
        {"sub": "1", "org": "1", "exp": datetime.now(timezone.utc) + timedelta(minutes=10)},
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


def test_security_headers_correlation_id_and_body_limit(client):
    r = client.get("/health", headers={"X-Request-ID": "trace-req-001"})
    assert r.status_code == 200
    assert r.headers.get("X-Request-ID") == "trace-req-001"
    assert r.headers.get("X-Content-Type-Options") == "nosniff"
    assert r.headers.get("X-Frame-Options") == "DENY"
    assert r.headers.get("Referrer-Policy") == "no-referrer"
    assert r.headers.get("Cache-Control") == "no-store"

    too_big = client.post(
        "/auth/login",
        headers={"Content-Length": str(10 * 1024 * 1024), "Content-Type": "application/x-www-form-urlencoded"},
        content=b"username=a&password=b",
    )
    assert too_big.status_code == 413


def test_auth_rate_limiting_enforced(client, monkeypatch):
    rate_limiter.reset()
    settings = get_settings()
    monkeypatch.setattr(settings, "auth_rate_limit_max_requests", 3)
    monkeypatch.setattr(settings, "auth_rate_limit_window_seconds", 60)

    for _ in range(3):
        r = client.post("/auth/login", data={"username": "nobody@example.test", "password": "wrong-password-1"})
        assert r.status_code == 401

    limited = client.post("/auth/login", data={"username": "nobody@example.test", "password": "wrong-password-1"})
    assert limited.status_code == 429
    assert "Retry-After" in limited.headers
    rate_limiter.reset()


def test_mqtt_stale_message_replay_rejected():
    device_id = uuid4()
    stale_payload = json.dumps({
        "message_id": str(uuid4()),
        "sent_at": (datetime.now(timezone.utc) - timedelta(days=10)).isoformat(),
        "sequence_number": 1,
        "readings": [{"ts": datetime.now(timezone.utc).isoformat(), "temperature": 26.0, "dissolved_oxygen": 6.5, "ph": 7.2, "ammonia_tan": 0.1}],
        "simulated": True,
    }).encode("utf-8")

    with SessionLocal() as db:
        outcome = process_mqtt_message(f"aquanexus/v1/devices/{device_id}/telemetry", stale_payload, db)
        assert outcome.status == "rejected"
        assert outcome.failure_code == "stale_message"


def test_mqtt_internal_callbacks_require_bearer_secret(client):
    r = client.post("/internal/mqtt/authenticate", json={"username": "u", "password": "p", "clientid": "c"})
    assert r.status_code == 403
    r2 = client.post(
        "/internal/mqtt/authorize",
        headers={"Authorization": "Bearer wrong-secret"},
        json={"username": "u", "clientid": "c", "topic": "t", "action": "publish", "qos": 1, "retain": False},
    )
    assert r2.status_code == 403


def test_concurrent_api_health_and_metrics(client):
    def _hit():
        resp = client.get("/health")
        return resp.status_code

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(lambda _: _hit(), range(24)))
    elapsed = time.perf_counter() - started
    assert all(code == 200 for code in statuses)
    assert elapsed < 10.0

    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert "aquanexus_api_requests_total" in metrics.text
