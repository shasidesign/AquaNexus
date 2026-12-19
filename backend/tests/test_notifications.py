import json
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

from app.db import SessionLocal
from app.models import (Alert, AlertEscalation, Farm, InAppNotification, NotificationOutbox,
                       NotificationDeferral, NotificationPolicy, Organization, OrganizationMembership, Pond, PushToken,
                       AlertEvent, PondRiskEvent, User)
from app.notification_worker import NotificationWorker
from app.notification_worker import _retry
from app.services.notification_providers import DeliveryResult, ExpoPushProvider, SMTPProvider
from app.services.notifications import _quiet_until, notify_recommendation, notify_recovery, orchestrate_alert


ADMIN = {"email": "notify-admin@farm.test", "password": "correct-horse-battery"}
OPERATOR = {"email": "notify-op@farm.test", "password": "operator-pass-123"}
ROUTING = {
    "rules": [{"minimum_priority": "informational", "roles": ["operator"], "channels": ["in_app"]}],
    "retry": {"max_attempts": 4, "base_seconds": 2, "max_seconds": 30},
    "escalations": [{"delay_seconds": 60, "target_role": "admin", "channels": ["in_app"]}],
}


def _login(client, credentials):
    response = client.post("/auth/login", data={"username": credentials["email"],
                                                 "password": credentials["password"]})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _setup(client):
    assert client.post("/auth/register", json=ADMIN).status_code == 201
    admin = _login(client, ADMIN)
    assert client.post("/auth/register", json={**OPERATOR, "role": "operator"},
                       headers=admin).status_code == 201
    operator = _login(client, OPERATOR)
    farm = client.post("/farms", json={"name": "Notification Farm"}, headers=admin).json()
    pond = client.post("/ponds", json={"farm_id": farm["id"], "name": "Notification Pond"},
                       headers=admin).json()
    return admin, operator, farm, pond


def _policy(client, admin, config=ROUTING):
    response = client.post("/notifications/policies", headers=admin,
                           json={"name": "Operations routing", "config": config})
    assert response.status_code == 201, response.text
    policy = response.json()
    activated = client.post(f"/notifications/policies/{policy['id']}/activate", headers=admin)
    assert activated.status_code == 200, activated.text
    return policy


def _alert(pond_id, severity="warning", kind="water", status="open"):
    with SessionLocal() as db:
        alert = Alert(pond_id=pond_id, kind=kind, severity=severity, status=status,
                      start_ts=datetime.now(timezone.utc),
                      end_ts=datetime.now(timezone.utc), source="test",
                      explanation="[]")
        db.add(alert)
        db.commit()
        return alert.id


def test_policy_literal_routes_and_invalid_values(client):
    admin, operator, _, _ = _setup(client)
    assert client.get("/notifications/policies", headers=admin).status_code == 200
    assert client.get("/notifications/preferences", headers=operator).status_code == 200
    assert client.post("/notifications/policies", headers=operator,
        json={"name": "Unauthorized policy", "config": ROUTING}).status_code == 403
    response = client.post("/notifications/policies", headers=admin, json={
        "name": "Bad retries", "config": {"rules": [{"roles": ["operator"],
        "channels": ["in_app"]}], "retry": {"max_attempts": "oops"}}})
    assert response.status_code == 422
    secret_response = client.post("/notifications/policies", headers=admin, json={
        "name": "Secret config", "config": {"rules": [{"roles": ["operator"],
        "channels": ["in_app"]}], "smtp_password": "must-not-persist-or-echo"}})
    assert secret_response.status_code == 422
    assert "must-not-persist-or-echo" not in secret_response.text


def test_alert_scheduling_in_app_delivery_and_repeated_analysis_are_idempotent(client):
    admin, _, farm, pond = _setup(client)
    policy = _policy(client, admin)
    alert_id = _alert(pond["id"])
    with SessionLocal() as db:
        alert = db.get(Alert, alert_id)
        org_id = db.get(Farm, farm["id"]).organization_id
        orchestrate_alert(db, alert, org_id, now=datetime.now(timezone.utc))
        db.commit()
        outbox = db.query(NotificationOutbox).filter_by(alert_id=alert.id).all()
        assert len(outbox) == 1 and outbox[0].status == "pending"
        assert outbox[0].priority == "high"
        assert db.query(AlertEscalation).filter_by(alert_id=alert.id).count() == 1

    with SessionLocal() as db:
        alert = db.get(Alert, alert.id)
        orchestrate_alert(db, alert, org_id, now=datetime.now(timezone.utc))
        db.commit()
        assert db.query(NotificationOutbox).filter_by(alert_id=alert.id).count() == 1

    worker = NotificationWorker()
    now = datetime.now(timezone.utc)
    claimed = worker.claim_outbox(now)
    assert len(claimed) == 1
    assert worker.process_outbox(claimed[0], now)
    with SessionLocal() as db:
        assert db.query(InAppNotification).filter_by(alert_id=alert.id).count() == 1
        row = db.query(NotificationOutbox).filter_by(alert_id=alert.id).one()
        assert row.status == "delivered" and row.policy_id == policy["id"]
    history = client.get(f"/alerts/{alert.id}/delivery-history", headers=admin)
    assert history.status_code == 200 and history.json()["items"][0]["policy_version"] == 1


def test_overlapping_rules_and_pond_priority_route_once_and_explain_decision(client):
    admin, _, farm, pond = _setup(client)
    set_priority = client.put(f"/ponds/{pond['id']}/operational-priority", headers=admin,
                              json={"operational_priority": "critical"})
    assert set_priority.status_code == 200
    config = {"rules": [
        {"minimum_priority": "informational", "roles": ["operator"], "channels": ["in_app"]},
        {"minimum_priority": "high", "roles": ["operator"], "channels": ["in_app"]}],
        "retry": ROUTING["retry"]}
    _policy(client, admin, config)
    alert_id = _alert(pond["id"], severity="info")
    with SessionLocal() as db:
        alert = db.get(Alert, alert_id)
        org_id = db.get(Farm, farm["id"]).organization_id
        orchestrate_alert(db, alert, org_id, now=datetime.now(timezone.utc))
        db.commit()
        factors = json.loads(alert.priority_factors)
        assert alert.priority == "critical"
        assert any(factor["rule"] == "pond_operational_priority_floor" for factor in factors)
        assert db.query(NotificationOutbox).filter_by(alert_id=alert_id).count() == 1


def test_forecast_reliability_and_configured_repeated_incident_are_explainable(client):
    admin, _, farm, pond = _setup(client)
    _policy(client, admin, {**ROUTING, "priority": {
        "repeated_incident": {"threshold": 1, "lookback_hours": 24, "step": 1}}})
    first_id = _alert(pond["id"], severity="warning")
    repeat_id = _alert(pond["id"], severity="warning")
    stale_id = _alert(pond["id"], severity="critical", kind="sensor")
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        org_id = db.get(Farm, farm["id"]).organization_id
        first = db.get(Alert, first_id)
        orchestrate_alert(db, first, org_id, now=now)
        repeat = db.get(Alert, repeat_id)
        orchestrate_alert(db, repeat, org_id, now=now)
        assert repeat.priority == "critical"
        assert "repeated_incident_escalation" in [x["rule"] for x in json.loads(repeat.priority_factors)]
        stale_forecast = db.get(Alert, stale_id)
        orchestrate_alert(db, stale_forecast, org_id, risk_event_type="forecast_risk",
                          risk_reliability="unreliable", now=now)
        factors = json.loads(stale_forecast.priority_factors)
        assert stale_forecast.priority == "medium"
        assert "forecast_priority_reduced_for_evidence_reliability" in [x["rule"] for x in factors]
        db.commit()


def test_recommendation_availability_uses_linked_risk_alert_and_is_idempotent(client):
    admin, _, farm, pond = _setup(client)
    _policy(client, admin)
    alert_id = _alert(pond["id"], severity="warning")
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        org_id = db.get(Farm, farm["id"]).organization_id
        event = PondRiskEvent(organization_id=org_id, pond_id=pond["id"], event_type="current_risk",
            severity="warning", status="active", active_key=f"recommendation-event-{pond['id']}",
            alert_id=alert_id, first_observed_at=now, last_observed_at=now, evidence="{}")
        db.add(event); db.commit()
        notify_recommendation(db, org_id, pond["id"], recommendation_id=42,
                              code="increase_monitoring", priority="high", now=now)
        db.commit()
        notify_recommendation(db, org_id, pond["id"], recommendation_id=42,
                              code="increase_monitoring", priority="high", now=now)
        db.commit()
        item = db.query(NotificationOutbox).filter_by(alert_id=alert_id, stage="rec-42").one()
        assert item.title == "New pond recommendation available"
        assert db.query(AlertEvent).filter_by(alert_id=alert_id, action="recommendation_available").count() == 1


def test_recovery_uses_the_incident_policy_version_after_policy_changes(client):
    admin, _, farm, pond = _setup(client)
    original_config = {**ROUTING, "recovery_notifications": True, "recovery_channels": ["in_app"]}
    first_policy = _policy(client, admin, original_config)
    alert_id = _alert(pond["id"], severity="critical")
    with SessionLocal() as db:
        alert = db.get(Alert, alert_id)
        org_id = db.get(Farm, farm["id"]).organization_id
        orchestrate_alert(db, alert, org_id)
        db.commit()
    second_config = {"rules": [{"minimum_priority": "informational", "roles": ["admin"],
                                "channels": ["in_app"]}], "retry": ROUTING["retry"]}
    second = client.post("/notifications/policies", headers=admin,
        json={"name": "New policy revision", "config": second_config})
    assert second.status_code == 201
    assert client.post(f"/notifications/policies/{second.json()['id']}/activate", headers=admin).status_code == 200
    with SessionLocal() as db:
        alert = db.get(Alert, alert_id)
        notify_recovery(db, alert, org_id, now=datetime.now(timezone.utc))
        db.commit()
        recovery = db.query(NotificationOutbox).filter_by(alert_id=alert_id, stage="recovery").one()
        assert recovery.policy_id == first_policy["id"]


def test_closed_alert_outbox_items_are_cancelled_before_provider_dispatch(client):
    admin, _, farm, pond = _setup(client)
    _policy(client, admin)
    alert_id = _alert(pond["id"])
    with SessionLocal() as db:
        alert = db.get(Alert, alert_id)
        org_id = db.get(Farm, farm["id"]).organization_id
        orchestrate_alert(db, alert, org_id)
        db.commit()
        outbox_id = db.query(NotificationOutbox).filter_by(alert_id=alert_id).one().id
        alert.status = "resolved"
        db.commit()
    worker = NotificationWorker()
    claimed = worker.claim_outbox(datetime.now(timezone.utc))
    assert claimed == [outbox_id]
    assert not worker.process_outbox(outbox_id)
    with SessionLocal() as db:
        row = db.get(NotificationOutbox, outbox_id)
        assert row.status == "cancelled" and row.failure_code == "resolved"


def test_user_inbox_tenant_ownership_and_acknowledgement(client):
    admin, operator, _, pond = _setup(client)
    alert_id = _alert(pond["id"])
    with SessionLocal() as db:
        user = db.query(User).filter_by(email=OPERATOR["email"]).one()
        org = db.query(Organization).one()
        db.add(InAppNotification(organization_id=org.id, user_id=user.id, alert_id=alert_id,
            idempotency_key="inbox-test-1", title="Review alert", body="Review the alert."))
        db.commit()
        item_id = db.query(InAppNotification).filter_by(idempotency_key="inbox-test-1").one().id
    listed = client.get("/notifications", headers=operator)
    assert listed.status_code == 200 and listed.json()["items"][0]["id"] == item_id
    detail = client.get(f"/notifications/items/{item_id}", headers=operator)
    assert detail.status_code == 200
    ack = client.post(f"/notifications/items/{item_id}/acknowledge", headers=operator,
                      json={"note": "Operator is investigating"})
    assert ack.status_code == 200 and ack.json()["status"] == "acknowledged"
    repeated = client.post(f"/notifications/items/{item_id}/acknowledge", headers=operator)
    assert repeated.status_code == 200
    assert client.post(f"/alerts/{alert_id}/resolve", headers=operator,
                       json={"reason": "done"}).status_code == 403
    resolved = client.post(f"/alerts/{alert_id}/resolve", headers=admin,
                           json={"reason": "Water restored"})
    assert resolved.status_code == 200 and resolved.json()["resolution_reason"] == "Water restored"
    timeline = client.get(f"/alerts/{alert_id}/timeline", headers=admin)
    assert timeline.status_code == 200
    assert [item["action"] for item in timeline.json()["items"]].count("acknowledged") == 1
    acknowledged_event = next(item for item in timeline.json()["items"] if item["action"] == "acknowledged")
    assert acknowledged_event["note"] == "Operator is investigating"
    resolved_event = next(item for item in timeline.json()["items"] if item["action"] == "resolved")
    assert resolved_event["note"] == "Water restored"


def test_routing_excludes_other_tenant_and_disabled_accounts(client):
    admin, _, farm, pond = _setup(client)
    _policy(client, admin)
    alert_id = _alert(pond["id"])
    with SessionLocal() as db:
        org_id = db.get(Farm, farm["id"]).organization_id
        operator = db.query(User).filter_by(email=OPERATOR["email"]).one()
        other_org = Organization(name="Other notification tenant")
        other_user = User(email="other-tenant-operator@farm.test", password_hash="unused", role="operator")
        db.add_all([other_org, other_user]); db.flush()
        db.add(OrganizationMembership(organization_id=other_org.id, user_id=other_user.id, role="operator"))
        orchestrate_alert(db, db.get(Alert, alert_id), org_id)
        db.commit()
        recipients = {row.recipient_user_id for row in db.query(NotificationOutbox).filter_by(alert_id=alert_id)}
        assert recipients == {operator.id}
        db.query(NotificationOutbox).filter_by(alert_id=alert_id).delete()
        operator.is_active = False
        db.commit()
        orchestrate_alert(db, db.get(Alert, alert_id), org_id)
        db.commit()
        assert db.query(NotificationOutbox).filter_by(alert_id=alert_id).count() == 0


def test_priority_preserves_critical_severity_and_closed_alerts_are_not_scheduled(client):
    admin, _, farm, pond = _setup(client)
    _policy(client, admin, {**ROUTING, "priority": {"mapping": {"water": {"critical": "low"}}}})
    critical_id = _alert(pond["id"], severity="critical")
    with SessionLocal() as db:
        org_id = db.get(Farm, farm["id"]).organization_id
        critical = db.get(Alert, critical_id)
        orchestrate_alert(db, critical, org_id)
        assert critical.priority == "critical"
        db.commit()
    closed_id = _alert(pond["id"], severity="critical", status="resolved")
    with SessionLocal() as db:
        closed = db.get(Alert, closed_id)
        orchestrate_alert(db, closed, org_id)
        db.commit()
        assert db.query(NotificationOutbox).filter_by(alert_id=closed.id).count() == 0


def test_quiet_hours_respect_local_timezone_and_dst_transition():
    config = {"quiet_hours": {"timezone": "America/New_York", "start": "01:30",
                              "end": "03:30", "days": [6]}}
    # 2026-03-08 is the spring-forward Sunday: local 01:45 EST, end is 03:30 EDT.
    now = datetime(2026, 3, 8, 6, 45, tzinfo=timezone.utc)
    assert _quiet_until(now, config) == datetime(2026, 3, 8, 7, 30, tzinfo=timezone.utc)


def test_quiet_hours_handle_fall_back_overlap_and_nonexistent_spring_wall_time():
    fallback = {"quiet_hours": {"timezone": "America/New_York", "start": "01:00",
                                "end": "01:30", "days": [6]}}
    # The second 01:15 occurrence remains quiet through the second 01:30.
    assert _quiet_until(datetime(2026, 11, 1, 6, 15, tzinfo=timezone.utc), fallback) == \
        datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc)
    spring = {"quiet_hours": {"timezone": "America/New_York", "start": "01:00",
                              "end": "02:30", "days": [6]}}
    assert _quiet_until(datetime(2026, 3, 8, 6, 45, tzinfo=timezone.utc), spring) == \
        datetime(2026, 3, 8, 7, 30, tzinfo=timezone.utc)


def test_quiet_hours_create_deferral_and_critical_emergency_bypass(client):
    admin, _, _, pond = _setup(client)
    now = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
    quiet = {"timezone": "UTC", "start": "11:00", "end": "14:00", "days": [now.weekday()]}
    config = {"rules": [{"minimum_priority": "informational", "roles": ["operator"],
                         "channels": ["email"]}], "quiet_hours": quiet,
               "retry": ROUTING["retry"]}
    _policy(client, admin, config)
    warning_id = _alert(pond["id"], severity="warning")
    critical_id = _alert(pond["id"], severity="critical")
    with SessionLocal() as db:
        org_id = db.query(Farm).one().organization_id
        orchestrate_alert(db, db.get(Alert, warning_id), org_id, now=now)
        db.commit()
        deferred = db.query(NotificationOutbox).filter_by(alert_id=warning_id).one()
        assert deferred.status == "deferred" and deferred.next_attempt_at == now.replace(hour=14)
        assert db.query(NotificationDeferral).filter_by(outbox_id=deferred.id, reason="quiet_hours").count() == 1
        orchestrate_alert(db, db.get(Alert, critical_id), org_id, now=now)
        db.commit()
        critical = db.query(NotificationOutbox).filter_by(alert_id=critical_id).one()
        assert critical.status == "deferred"  # bypass must be explicitly configured


def test_critical_emergency_override_bypasses_quiet_hours_and_cooldown(client):
    admin, _, _, pond = _setup(client)
    now = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
    config = {"rules": [{"minimum_priority": "informational", "roles": ["operator"],
                         "channels": ["email"]}],
              "quiet_hours": {"timezone": "UTC", "start": "11:00", "end": "14:00", "days": [now.weekday()]},
              "cooldown_seconds": 3600, "emergency_override": True, "retry": ROUTING["retry"]}
    _policy(client, admin, config)
    first_id = _alert(pond["id"], severity="critical")
    second_id = _alert(pond["id"], severity="critical")
    with SessionLocal() as db:
        org_id = db.query(Farm).one().organization_id
        orchestrate_alert(db, db.get(Alert, first_id), org_id, now=now)
        orchestrate_alert(db, db.get(Alert, second_id), org_id, now=now)
        db.commit()
        rows = db.query(NotificationOutbox).filter(NotificationOutbox.alert_id.in_([first_id, second_id])).all()
        assert len(rows) == 2 and all(row.status == "pending" for row in rows)


def test_notification_cooldown_suppresses_noncritical_but_keeps_incident_record(client):
    admin, _, _, pond = _setup(client)
    config = {"rules": [{"minimum_priority": "informational", "roles": ["operator"],
                         "channels": ["in_app"]}], "cooldown_seconds": 3600,
               "retry": ROUTING["retry"]}
    _policy(client, admin, config)
    first_id = _alert(pond["id"], severity="warning")
    second_id = _alert(pond["id"], severity="warning")
    with SessionLocal() as db:
        org_id = db.query(Farm).one().organization_id
        now = datetime.now(timezone.utc)
        orchestrate_alert(db, db.get(Alert, first_id), org_id, now=now)
        orchestrate_alert(db, db.get(Alert, second_id), org_id, now=now)
        db.commit()
        items = db.query(NotificationOutbox).filter(NotificationOutbox.alert_id.in_([first_id, second_id])).all()
        assert len(items) == 2
        assert sorted(item.status for item in items) == ["cancelled", "pending"]


def test_escalation_runs_only_after_configured_delay_and_is_idempotent(client):
    admin, _, _, pond = _setup(client)
    _policy(client, admin, {**ROUTING, "escalations": [
        {"delay_seconds": 60, "target_role": "admin", "channels": ["in_app"]}]})
    alert_id = _alert(pond["id"], severity="critical")
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        alert = db.get(Alert, alert_id)
        org_id = db.query(Farm).one().organization_id
        orchestrate_alert(db, alert, org_id, now=now)
        db.commit()
        escalation = db.query(AlertEscalation).filter_by(alert_id=alert_id).one()
        assert escalation.due_at == now + timedelta(seconds=60)
    worker = NotificationWorker()
    worker.process_escalations(now + timedelta(seconds=59))
    with SessionLocal() as db:
        assert db.query(AlertEscalation).filter_by(alert_id=alert_id, status="pending").count() == 1
    worker.process_escalations(now + timedelta(seconds=61))
    worker.process_escalations(now + timedelta(seconds=62))
    with SessionLocal() as db:
        assert db.query(AlertEscalation).filter_by(alert_id=alert_id, status="complete").count() == 1
        assert db.query(NotificationOutbox).filter_by(alert_id=alert_id, stage="escalation_0").count() == 1


def test_worker_reclaims_expired_outbox_lease_and_bounds_retry(monkeypatch, client):
    admin, _, farm, pond = _setup(client)
    _policy(client, admin)
    alert_id = _alert(pond["id"])
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        org_id = db.get(Farm, farm["id"]).organization_id
        orchestrate_alert(db, db.get(Alert, alert_id), org_id, now=now)
        db.commit()
        row = db.query(NotificationOutbox).filter_by(alert_id=alert_id).one()
        outbox_id = row.id
    worker = NotificationWorker()
    assert worker.claim_outbox(now) == [outbox_id]
    assert NotificationWorker().claim_outbox(now + timedelta(seconds=121)) == [outbox_id]
    with SessionLocal() as db:
        row = db.get(NotificationOutbox, outbox_id)
        assert row.attempt_count == 2 and row.status == "processing"
        monkeypatch.setattr("app.notification_worker.random.randint", lambda _a, _b: 0)
        assert _retry(db, row, now, "provider_timeout") == "retry"
        assert row.status == "failed_retryable" and row.next_attempt_at == now + timedelta(seconds=4)
        row.attempt_count = row.max_attempts
        assert _retry(db, row, now, "provider_timeout") == "permanent"
        assert row.status == "failed_permanent"


def test_provider_adapters_report_acceptance_and_preserve_tls_and_no_secret_logs(monkeypatch):
    from app.config import Settings
    smtp = Settings(smtp_host="smtp.example.test", smtp_from_address="alerts@example.test",
                   smtp_username="worker", smtp_password="never-log-this")
    fake = Mock()
    fake.send_message.return_value = {}
    monkeypatch.setattr("app.services.notification_providers.smtplib.SMTP", Mock(return_value=fake))
    result = SMTPProvider(smtp).send("user@example.test", "Subject", "Body")
    assert result == DeliveryResult("accepted")
    fake.starttls.assert_called_once()
    fake.login.assert_called_once_with("worker", "never-log-this")

    expo = ExpoPushProvider(Settings())
    monkeypatch.setattr(expo, "_request", lambda _url, _payload: {"data": {"status": "ok", "id": "ticket"}})
    accepted = expo.send("ExpoPushToken[abcdefgh12345678]", "Subject", "Body", 7)
    assert accepted.status == "accepted" and accepted.provider_reference == "ticket"
    assert expo.receipts([]) == {}


def test_smtp_temporary_and_permanent_failures_are_classified(monkeypatch):
    import smtplib
    from app.config import Settings
    provider = SMTPProvider(Settings(smtp_host="smtp.example.test", smtp_from_address="alerts@example.test"))
    transient = Mock()
    transient.send_message.side_effect = smtplib.SMTPResponseException(451, b"temporary")
    monkeypatch.setattr("app.services.notification_providers.smtplib.SMTP", Mock(return_value=transient))
    assert provider.send("user@example.test", "subject", "body").status == "retryable"
    permanent = Mock()
    permanent.send_message.side_effect = smtplib.SMTPResponseException(550, b"rejected")
    monkeypatch.setattr("app.services.notification_providers.smtplib.SMTP", Mock(return_value=permanent))
    assert provider.send("user@example.test", "subject", "body").status == "permanent"
    refused_4xx = Mock()
    refused_4xx.send_message.return_value = {"user@example.test": (450, b"try again")}
    monkeypatch.setattr("app.services.notification_providers.smtplib.SMTP", Mock(return_value=refused_4xx))
    assert provider.send("user@example.test", "subject", "body").status == "retryable"
    refused_5xx = Mock()
    refused_5xx.send_message.side_effect = smtplib.SMTPRecipientsRefused(
        {"user@example.test": (550, b"mailbox rejected")})
    monkeypatch.setattr("app.services.notification_providers.smtplib.SMTP", Mock(return_value=refused_5xx))
    assert provider.send("user@example.test", "subject", "body").status == "permanent"


def test_expo_receipt_marks_invalid_token_and_outbox_permanent(client, monkeypatch):
    admin, operator, farm, pond = _setup(client)
    token_value = "ExpoPushToken[receiptToken12345678]"
    registered = client.post("/notifications/push-tokens", headers=operator, json={"token": token_value})
    assert registered.status_code == 201
    _policy(client, admin, {"rules": [{"minimum_priority": "informational", "roles": ["operator"],
        "channels": ["expo_push"]}], "retry": ROUTING["retry"]})
    alert_id = _alert(pond["id"], severity="critical")
    with SessionLocal() as db:
        alert = db.get(Alert, alert_id)
        org_id = db.get(Farm, farm["id"]).organization_id
        orchestrate_alert(db, alert, org_id)
        db.commit()
    worker = NotificationWorker(expo=Mock())
    worker.expo.send.return_value = DeliveryResult("accepted", provider_reference="expo-ticket")
    claimed = worker.claim_outbox(datetime.now(timezone.utc))
    assert len(claimed) == 1
    assert worker.process_outbox(claimed[0])
    with SessionLocal() as db:
        row = db.get(NotificationOutbox, claimed[0])
        assert row.status == "accepted" and row.provider_reference == "expo-ticket"
    worker.expo.receipts.return_value = {"expo-ticket": {"status": "error",
        "details": {"error": "DeviceNotRegistered"}}}
    worker.process_receipts(datetime.now(timezone.utc) + timedelta(minutes=16))
    with SessionLocal() as db:
        row = db.get(NotificationOutbox, claimed[0])
        token = db.query(PushToken).filter_by(token=token_value).one()
        assert row.status == "failed_permanent" and row.failure_code == "DeviceNotRegistered"
        assert token.active is False


def test_push_registration_is_owned_by_authenticated_user(client):
    admin, operator, _, _ = _setup(client)
    token = "ExpoPushToken[abcdefgh12345678]"
    response = client.post("/notifications/push-tokens", headers=operator,
                           json={"token": token, "device_label": "phone"})
    assert response.status_code == 201
    token_id = response.json()["id"]
    assert client.delete(f"/notifications/push-tokens/{token_id}", headers=admin).status_code == 404
    assert client.delete(f"/notifications/push-tokens/{token_id}", headers=operator).status_code == 204
    with SessionLocal() as db:
        assert db.get(PushToken, token_id).active is False
