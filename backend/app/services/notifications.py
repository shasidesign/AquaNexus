"""Tenant-scoped alert priority, routing, quiet-hours and outbox scheduling."""
from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import (Alert, AlertEscalation, AlertEvent, Farm, InAppNotification, NotificationPreference,
    NotificationDeferral, NotificationOutbox, NotificationPolicy, Pond, PondRiskAssessment, PondRiskEvent,
    PondOperatorAssignment, PushToken, OrganizationMembership, User)

PRIORITIES = ("informational", "low", "medium", "high", "critical")
PRIORITY_SCORE = {value: index for index, value in enumerate(PRIORITIES)}
SEVERITY_SCORE = {"info": 0, "warning": 2, "critical": 4}
VALID_CHANNELS = {"in_app", "email", "expo_push"}
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def _event(db: Session, organization_id: int, alert_id: int, action: str, *, actor_id=None,
           from_status=None, to_status=None, note=None, details=None):
    db.add(AlertEvent(organization_id=organization_id, alert_id=alert_id, actor_user_id=actor_id,
        action=action, from_status=from_status, to_status=to_status, note=note,
        details=json.dumps(details or {}, sort_keys=True, default=str)))


def _policy(db: Session, organization_id: int, farm_id: int) -> NotificationPolicy | None:
    return db.scalar(select(NotificationPolicy).where(
        NotificationPolicy.organization_id == organization_id,
        NotificationPolicy.status == "active",
        ((NotificationPolicy.farm_id == farm_id) | NotificationPolicy.farm_id.is_(None)),
    ).order_by(NotificationPolicy.farm_id.is_not(None).desc(), NotificationPolicy.version.desc()).limit(1))


def _priority(alert: Alert, config: dict, risk_event_type: str | None, now: datetime, *,
              db: Session, pond: Pond, risk_reliability: str | None):
    factors = []
    if risk_event_type == "forecast_risk":
        priority = "high" if alert.severity == "critical" else "medium"
        factors.append({"rule": "forecast_uncertainty_separate_priority", "severity": alert.severity})
    elif alert.severity == "critical":
        priority = "critical"
        factors.append({"rule": "critical_severity_override", "severity": alert.severity})
    elif alert.kind == "sensor":
        priority = "medium" if alert.severity == "warning" else "low"
        factors.append({"rule": "sensor_reliability_is_separate_incident_class", "severity": alert.severity})
    elif alert.severity == "warning":
        priority = "high"
        factors.append({"rule": "configured_water_warning_mapping", "severity": alert.severity})
    else:
        priority = "informational" if alert.severity == "info" else "low"
        factors.append({"rule": "informational_or_low_default", "severity": alert.severity})
    if risk_reliability:
        factors.append({"rule": "risk_evidence_reliability", "reliability": risk_reliability,
                        "effect": "context_only_for_current_critical_water_risk" if alert.severity == "critical"
                        and risk_event_type != "forecast_risk" else "considered_in_forecast_priority"})
        if risk_event_type == "forecast_risk" and risk_reliability in {"degraded", "unreliable", "unknown"}:
            prior_priority = priority
            priority = PRIORITIES[max(PRIORITY_SCORE["medium"], PRIORITY_SCORE[priority] - 1)]
            factors.append({"rule": "forecast_priority_reduced_for_evidence_reliability",
                            "from": prior_priority, "to": priority, "reliability": risk_reliability})
    configured = config.get("priority", {}).get("mapping", {})
    incident = "forecast" if risk_event_type == "forecast_risk" else alert.kind
    override = configured.get(incident, {}).get(alert.severity) if isinstance(configured.get(incident, {}), dict) else None
    if override in PRIORITY_SCORE and not (alert.severity == "critical" and risk_event_type != "forecast_risk"
                                           and PRIORITY_SCORE[override] < PRIORITY_SCORE["critical"]):
        if override != priority:
            factors.append({"rule": "tenant_priority_mapping", "from": priority, "to": override})
        priority = override
    duration_seconds = max(0, int((now - alert.start_ts).total_seconds()))
    threshold = config.get("priority", {}).get("duration_escalation_seconds")
    if threshold is not None and duration_seconds >= int(threshold) and priority != "critical":
        priority = PRIORITIES[min(PRIORITY_SCORE[priority] + 1, PRIORITY_SCORE["critical"])]
        factors.append({"rule": "configured_duration_escalation", "duration_seconds": duration_seconds,
                        "threshold_seconds": int(threshold)})
    pond_floor = {"normal": None, "high": "high", "critical": "critical"}.get(pond.operational_priority)
    if pond_floor and PRIORITY_SCORE[priority] < PRIORITY_SCORE[pond_floor]:
        prior_priority = priority
        priority = pond_floor
        factors.append({"rule": "pond_operational_priority_floor", "pond_priority": pond.operational_priority,
                        "from": prior_priority, "to": priority})
    repeated = config.get("priority", {}).get("repeated_incident", {})
    if isinstance(repeated, dict) and repeated:
        repeat_window = int(repeated.get("lookback_hours", 24))
        repeat_threshold = int(repeated.get("threshold", 2))
        repeat_step = int(repeated.get("step", 1))
        since = now - timedelta(hours=repeat_window)
        count = db.scalar(select(func.count(Alert.id)).where(Alert.pond_id == alert.pond_id,
            Alert.kind == alert.kind, Alert.id != alert.id, Alert.start_ts >= since,
            Alert.start_ts <= now)) or 0
        if count >= repeat_threshold and priority != "critical":
            prior_priority = priority
            priority = PRIORITIES[min(PRIORITY_SCORE[priority] + repeat_step, PRIORITY_SCORE["critical"])]
            factors.append({"rule": "repeated_incident_escalation", "recent_incidents": int(count),
                            "threshold": repeat_threshold, "lookback_hours": repeat_window,
                            "from": prior_priority, "to": priority})
    # A current critical severity cannot be lowered by policy or other evidence.
    return priority, factors


def _quiet_until(now: datetime, config: dict) -> datetime | None:
    quiet = config.get("quiet_hours")
    if not quiet:
        return None
    try:
        zone = ZoneInfo(quiet["timezone"])
        start = time.fromisoformat(quiet["start"])
        end = time.fromisoformat(quiet["end"])
        days = set(int(day) for day in quiet["days"])
    except (KeyError, TypeError, ValueError, ZoneInfoNotFoundError):
        return None
    local_now = now.astimezone(zone)
    def boundary(day: date, clock: time, *, end_boundary: bool) -> datetime:
        wall_time = datetime.combine(day, clock)
        first = wall_time.replace(tzinfo=zone, fold=0)
        second = wall_time.replace(tzinfo=zone, fold=1)
        first_local = first.astimezone(timezone.utc).astimezone(zone)
        second_local = second.astimezone(timezone.utc).astimezone(zone)
        if first_local.replace(tzinfo=None) == wall_time and second_local.replace(tzinfo=None) == wall_time:
            # During a fall-back overlap, start at the first occurrence and
            # keep quiet hours through the second occurrence of the end time.
            candidate = second if end_boundary and first.utcoffset() != second.utcoffset() else first
        elif first_local.replace(tzinfo=None) >= wall_time:
            # A spring-forward gap makes the configured wall time nonexistent;
            # move the boundary to the first real local time after that gap.
            candidate = first
        else:
            candidate = second
        return candidate.astimezone(timezone.utc)
    for offset in (-1, 0, 1):
        start_date = local_now.date() + timedelta(days=offset)
        if start_date.weekday() not in days:
            continue
        end_date = start_date + timedelta(days=1) if end <= start else start_date
        quiet_start = boundary(start_date, start, end_boundary=False)
        quiet_end = boundary(end_date, end, end_boundary=True)
        if quiet_start <= now < quiet_end:
            return quiet_end
    return None


def _recipients(db: Session, organization_id: int, pond_id: int, rule: dict) -> list[User]:
    selectors: set[tuple[str, int]] = set()
    roles = rule.get("roles", [])
    if not isinstance(roles, list) or any(role not in {"admin", "operator"} for role in roles):
        roles = []
    if roles:
        members = db.execute(select(User, OrganizationMembership).join(
            OrganizationMembership, OrganizationMembership.user_id == User.id).where(
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.role.in_(roles), User.is_active.is_(True))).all()
        selectors.update(("user", user.id) for user, _ in members)
    user_ids = rule.get("user_ids", [])
    if isinstance(user_ids, list) and user_ids:
        members = db.scalars(select(User).join(OrganizationMembership,
            OrganizationMembership.user_id == User.id).where(
            OrganizationMembership.organization_id == organization_id,
            User.id.in_(user_ids), User.is_active.is_(True))).all()
        selectors.update(("user", user.id) for user in members)
    if rule.get("pond_operators") is True:
        assigned = db.scalars(select(User).join(PondOperatorAssignment,
            PondOperatorAssignment.user_id == User.id).where(
            PondOperatorAssignment.organization_id == organization_id,
            PondOperatorAssignment.pond_id == pond_id, PondOperatorAssignment.active.is_(True),
            User.is_active.is_(True))).all()
        selectors.update(("user", user.id) for user in assigned)
    ids = [ident for _, ident in selectors]
    return db.scalars(select(User).where(User.id.in_(ids), User.is_active.is_(True))).all() if ids else []


def _channels_for_user(db: Session, org_id: int, user: User, channels: list[str]):
    preference = db.scalar(select(NotificationPreference).where(
        NotificationPreference.organization_id == org_id, NotificationPreference.user_id == user.id))
    if preference:
        try:
            allowed = set(json.loads(preference.channels))
            channels = [channel for channel in channels if channel in allowed]
        except (TypeError, ValueError):
            channels = [channel for channel in channels if channel == "in_app"]
    output = []
    for channel in channels:
        if channel == "in_app":
            output.append((channel, None))
        elif channel == "email" and EMAIL_RE.match(user.email or ""):
            output.append((channel, None))
        elif channel == "expo_push":
            tokens = db.scalars(select(PushToken).where(PushToken.organization_id == org_id,
                PushToken.user_id == user.id, PushToken.active.is_(True))).all()
            output.extend((channel, token) for token in tokens)
    return output


def _idempotency(alert: Alert, policy: NotificationPolicy, user: User, channel: str,
                 stage: str, priority: str, token: PushToken | None = None):
    return f"a{alert.id}:p{policy.id}v{policy.version}:u{user.id}:{channel}:{stage}:{priority}:t{token.id if token else 0}"


def _schedule_one(db: Session, *, alert: Alert, organization_id: int, policy: NotificationPolicy,
                  user: User, channel: str, token: PushToken | None, priority: str,
                  stage: str, config: dict, now: datetime, bypass_quiet: bool = False):
    key = _idempotency(alert, policy, user, channel, stage, priority, token)
    if db.scalar(select(NotificationOutbox.id).where(NotificationOutbox.idempotency_key == key)):
        return
    if stage == "recovery":
        title = "AquaNexus alert recovery update"
        body = "AquaNexus detected sustained recovery. Review the linked incident before resolving it."
    elif stage.startswith("rec-"):
        title = "New pond recommendation available"
        body = "A new risk recommendation is ready for review with the linked incident."
    else:
        title = "AquaNexus alert requires review"
        body = f"A {priority} alert needs review. Open AquaNexus to view the incident."
    retry = config.get("retry", {})
    item = NotificationOutbox(organization_id=organization_id, alert_id=alert.id,
        recipient_user_id=user.id, push_token_id=token.id if token else None,
        policy_id=policy.id, channel=channel, priority=priority,
        idempotency_key=key, stage=stage, status="pending", title=title, body=body,
        max_attempts=int(retry.get("max_attempts", 5)),
        base_retry_seconds=int(retry.get("base_seconds", 10)),
        max_retry_seconds=int(retry.get("max_seconds", 900)), next_attempt_at=now)
    quiet_until = _quiet_until(now, config) if channel in {"email", "expo_push"} and not bypass_quiet else None
    bypass_priorities = config.get("quiet_hours", {}).get("bypass_priorities", [])
    if quiet_until and priority not in bypass_priorities:
        item.status = "deferred"
        item.next_attempt_at = quiet_until
        db.add(item)
        db.flush()
        db.add(NotificationDeferral(outbox_id=item.id, reason="quiet_hours", deferred_at=now, resume_at=quiet_until))
        return
    cooldown = int(config.get("cooldown_seconds", 0))
    critical_bypass = bool(config.get("emergency_override")) and priority == "critical"
    if cooldown and not critical_bypass:
        recent = db.scalar(select(NotificationOutbox.id).join(Alert, Alert.id == NotificationOutbox.alert_id).where(
            NotificationOutbox.organization_id == organization_id,
            NotificationOutbox.recipient_user_id == user.id, NotificationOutbox.channel == channel,
            Alert.pond_id == alert.pond_id,
            NotificationOutbox.created_at >= now - timedelta(seconds=cooldown),
            NotificationOutbox.status.in_(["pending", "processing", "accepted", "delivered"])).limit(1))
        if recent:
            item.status = "cancelled"
            item.failure_code = "cooldown_suppressed"
    db.add(item)
    db.flush()


def orchestrate_alert(db: Session, alert: Alert, organization_id: int, *,
                      risk_event_type: str | None = None, stage: str = "initial",
                      risk_reliability: str | None = None,
                      now: datetime | None = None) -> NotificationPolicy | None:
    """Classify and schedule alerts in the caller's transaction (outbox is atomic)."""
    now = now or datetime.now(timezone.utc)
    pond = db.scalar(select(Pond).join(Farm, Farm.id == Pond.farm_id).where(
        Pond.id == alert.pond_id, Farm.organization_id == organization_id))
    if pond is None:
        return None
    farm = db.get(Farm, pond.farm_id)
    policy = _policy(db, organization_id, farm.id)
    config = json.loads(policy.config) if policy else {}
    old_priority = alert.priority
    old_factors = json.loads(alert.priority_factors or "[]")
    priority, factors = _priority(alert, config, risk_event_type, now,
                                  db=db, pond=pond, risk_reliability=risk_reliability)
    if alert.severity == "critical" and alert.priority == "critical" and priority != "critical":
        priority = "critical"
        factors.append({"rule": "preserve_existing_current_critical_priority"})
    alert.priority = priority
    alert.priority_factors = json.dumps(factors, sort_keys=True)
    if old_priority != priority or old_factors != factors:
        _event(db, organization_id, alert.id, "priority_classified", details={
            "from": old_priority, "to": priority, "prior_factors": old_factors, "factors": factors})
    if policy is None or alert.status not in {"open", "acknowledged"}:
        return policy
    rank = PRIORITY_SCORE[priority]
    rules = config.get("rules", [])
    scheduled_users: set[int] = set()
    for rule in rules if isinstance(rules, list) else []:
        if not isinstance(rule, dict):
            continue
        minimum = rule.get("minimum_priority", "informational")
        if minimum not in PRIORITY_SCORE or rank < PRIORITY_SCORE[minimum]:
            continue
        if risk_event_type and rule.get("incident_types") and risk_event_type not in rule["incident_types"]:
            continue
        channels = [channel for channel in rule.get("channels", []) if channel in VALID_CHANNELS]
        users = _recipients(db, organization_id, pond.id, rule)
        for user in users:
            preference = db.scalar(select(NotificationPreference).where(
                NotificationPreference.organization_id == organization_id, NotificationPreference.user_id == user.id))
            user_config = config
            if preference and preference.quiet_hours != "{}":
                user_config = {**config, "quiet_hours": {**json.loads(preference.quiet_hours),
                                                           "timezone": preference.timezone}}
            for channel, token in _channels_for_user(db, organization_id, user, channels):
                _schedule_one(db, alert=alert, organization_id=organization_id, policy=policy,
                    user=user, channel=channel, token=token, priority=priority, stage=stage,
                    config=user_config, now=now,
                    bypass_quiet=bool(config.get("emergency_override")) and priority == "critical")
                scheduled_users.add(user.id)
        # Distinct critical events bypass cooldown only with this explicit policy flag.
        if priority == "critical" and config.get("emergency_override"):
            # already scheduled above; `_schedule_one` uses that policy flag for bypass.
            pass
    if alert.status == "open":
        _schedule_escalations(db, alert, organization_id, policy, config, now)
    _event(db, organization_id, alert.id, "notifications_scheduled", details={
        "policy_version": policy.version, "recipient_count": len(scheduled_users),
        "priority": priority})
    db.flush()
    return policy


def _schedule_escalations(db: Session, alert: Alert, org_id: int, policy: NotificationPolicy,
                          config: dict, now: datetime):
    for index, step in enumerate(config.get("escalations", [])):
        if not isinstance(step, dict):
            continue
        delay = int(step.get("delay_seconds", 0))
        role = step.get("target_role")
        user_id = step.get("target_user_id")
        if delay < 0 or (role not in {None, "admin", "operator"}) or (role is None and not user_id):
            continue
        key = f"alert:{alert.id}:policy:{policy.id}:v{policy.version}:step:{index}"
        if db.scalar(select(AlertEscalation.id).where(AlertEscalation.idempotency_key == key)):
            continue
        db.add(AlertEscalation(organization_id=org_id, alert_id=alert.id, policy_id=policy.id,
            step_index=index, target_role=role, target_user_id=user_id,
            channels=json.dumps([c for c in step.get("channels", ["in_app"]) if c in VALID_CHANNELS]),
            due_at=now + timedelta(seconds=delay), idempotency_key=key))


def stop_escalations(db: Session, alert_id: int, organization_id: int, *, reason: str):
    steps = db.scalars(select(AlertEscalation).where(AlertEscalation.alert_id == alert_id,
        AlertEscalation.organization_id == organization_id,
        AlertEscalation.status.in_(["pending", "retry", "processing"]))).all()
    for step in steps:
        step.status = "cancelled"
        step.failure_code = reason
    rows = db.scalars(select(NotificationOutbox).where(NotificationOutbox.alert_id == alert_id,
        NotificationOutbox.organization_id == organization_id, NotificationOutbox.stage.like("escalation%"),
        NotificationOutbox.status.in_(["pending", "deferred", "failed_retryable"]))).all()
    for row in rows:
        row.status = "cancelled"
        row.failure_code = reason


def notify_recovery(db: Session, alert: Alert, organization_id: int, *, now: datetime | None = None):
    now = now or datetime.now(timezone.utc)
    routes = db.execute(select(NotificationOutbox.policy_id, NotificationOutbox.recipient_user_id).where(
        NotificationOutbox.organization_id == organization_id,
        NotificationOutbox.alert_id == alert.id, NotificationOutbox.stage == "initial").distinct()).all()
    for policy_id, user_id in routes:
        policy = db.get(NotificationPolicy, policy_id)
        if policy is None:
            continue
        config = json.loads(policy.config)
        if config.get("recovery_notifications") is not True:
            continue
        user = db.get(User, user_id)
        if not user or not user.is_active:
            continue
        channels = [channel for channel in config.get("recovery_channels", ["in_app"]) if channel in VALID_CHANNELS]
        for channel, token in _channels_for_user(db, organization_id, user, channels):
            _schedule_one(db, alert=alert, organization_id=organization_id, policy=policy,
                user=user, channel=channel, token=token, priority=alert.priority, stage="recovery",
                config=config, now=now, bypass_quiet=False)


def notify_recommendation(db: Session, organization_id: int, pond_id: int, *,
                          recommendation_id: int, code: str, priority: str,
                          now: datetime | None = None):
    """Attach a new recommendation notice to its active risk event's Alert."""
    now = now or datetime.now(timezone.utc)
    linked = db.execute(select(PondRiskEvent, Alert).join(Alert, Alert.id == PondRiskEvent.alert_id).where(
        PondRiskEvent.organization_id == organization_id, PondRiskEvent.pond_id == pond_id,
        PondRiskEvent.status == "active", Alert.status.in_(["open", "acknowledged"])
    ).order_by(PondRiskEvent.first_observed_at)).first()
    if linked is None:
        return
    event, alert = linked
    recorded = db.scalars(select(AlertEvent).where(AlertEvent.organization_id == organization_id,
        AlertEvent.alert_id == alert.id, AlertEvent.action == "recommendation_available")).all()
    if not any(json.loads(item.details or "{}").get("recommendation_id") == recommendation_id for item in recorded):
        _event(db, organization_id, alert.id, "recommendation_available", details={
            "risk_event_id": event.id, "recommendation_id": recommendation_id,
            "recommendation_code": code, "recommendation_priority": priority})
    assessment_id = json.loads(event.evidence or "{}").get("assessment_id")
    assessment = db.get(PondRiskAssessment, assessment_id) if assessment_id is not None else None
    orchestrate_alert(db, alert, organization_id, risk_event_type=event.event_type,
        risk_reliability=assessment.reliability if assessment else None,
        stage=f"rec-{recommendation_id}", now=now)


def schedule_escalation_recipients(db: Session, step: AlertEscalation, alert: Alert,
                                   policy: NotificationPolicy, *, now: datetime):
    if alert.status != "open":
        step.status = "cancelled"
        step.failure_code = "alert_acknowledged_or_closed"
        step.lease_until = None
        return
    pond = db.scalar(select(Pond).join(Farm, Farm.id == Pond.farm_id).where(
        Pond.id == alert.pond_id, Farm.organization_id == step.organization_id))
    if pond is None:
        step.status = "failed"
        step.failure_code = "pond_missing"
        step.lease_until = None
        return
    if step.target_user_id:
        rule = {"user_ids": [step.target_user_id]}
    else:
        rule = {"roles": [step.target_role]}
    users = _recipients(db, step.organization_id, pond.id, rule)
    channels = json.loads(step.channels)
    config = json.loads(policy.config)
    for user in users:
        for channel, token in _channels_for_user(db, step.organization_id, user, channels):
            _schedule_one(db, alert=alert, organization_id=step.organization_id,
                policy=policy, user=user, channel=channel, token=token,
                priority=alert.priority, stage=f"escalation_{step.step_index}", config=config, now=now,
                bypass_quiet=bool(config.get("emergency_override")) and alert.priority == "critical")
    step.status = "complete"
    step.lease_until = None
