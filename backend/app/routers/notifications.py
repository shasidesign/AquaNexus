from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update, func
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import active_organization_id, current_user, require_admin
from ..models import (Farm, InAppNotification, NotificationPolicy, NotificationPreference,
                      AlertEscalation, NotificationOutbox, NotificationWorkerState,
                      Organization, OrganizationMembership, Pond, PondOperatorAssignment,
                      PushToken, User)
from ..services.audit import audit
from ..services.notifications import PRIORITIES, VALID_CHANNELS

router = APIRouter(prefix="/notifications", tags=["notifications"])
EXPO_TOKEN_RE = re.compile(r"^(Expo|Exponent)PushToken\[[A-Za-z0-9_-]{8,200}\]$")
SENSITIVE_KEYS = {"password", "smtp_password", "authorization", "access_token", "secret", "credential"}


class PolicyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=3, max_length=120)
    farm_id: int | None = None
    config: dict[str, Any]


class PushTokenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=20, max_length=255)
    device_label: str | None = Field(default=None, max_length=120)


class PreferenceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channels: list[str] = Field(min_length=1, max_length=3)
    timezone: str = Field(min_length=1, max_length=80)
    quiet_hours: dict[str, Any] = Field(default_factory=dict)


class AssignmentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: int


class NotificationAckBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str | None = Field(default=None, max_length=500)


def _lock_policy_scope(db: Session, org_id: int):
    if db.get_bind().dialect.name == "postgresql":
        db.execute(select(Organization.id).where(Organization.id == org_id).with_for_update()).scalar_one()
    elif db.get_bind().dialect.name == "sqlite":
        db.execute(update(Organization).where(Organization.id == org_id).values(id=Organization.id))
    else:
        raise RuntimeError("Notification policy locking is unsupported for this database")


def _validate_config(config: dict) -> list[str]:
    errors = []
    def integer(value, default):
        try:
            if isinstance(value, bool):
                return None
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return None
    def secret_keys(value):
        if isinstance(value, dict):
            for key, nested in value.items():
                if any(s in key.lower() for s in SENSITIVE_KEYS):
                    errors.append("provider credentials must use environment configuration")
                secret_keys(nested)
        elif isinstance(value, list):
            for nested in value:
                secret_keys(nested)
    secret_keys(config)
    rules = config.get("rules")
    if not isinstance(rules, list) or not rules or len(rules) > 50:
        errors.append("at least one explicit routing rule is required")
        rules = []
    for ix, rule in enumerate(rules):
        if not isinstance(rule, dict):
            errors.append(f"rules[{ix}] must be an object")
            continue
        if rule.get("minimum_priority", "informational") not in PRIORITIES:
            errors.append(f"rules[{ix}].minimum_priority is invalid")
        channels = rule.get("channels")
        if (not isinstance(channels, list) or not channels or len(channels) > 3
                or any(not isinstance(channel, str) or channel not in VALID_CHANNELS for channel in channels)
                or len(set(channel for channel in channels if isinstance(channel, str))) != len(channels)):
            errors.append(f"rules[{ix}].channels must contain supported delivery channels")
        roles = rule.get("roles", [])
        ids = rule.get("user_ids", [])
        if not isinstance(roles, list) or any(not isinstance(role, str) or role not in {"admin", "operator"} for role in roles):
            errors.append(f"rules[{ix}].roles may contain admin/operator only")
        if not isinstance(ids, list) or len(ids) > 500 or any(not isinstance(item, int) or isinstance(item, bool) or item <= 0 for item in ids):
            errors.append(f"rules[{ix}].user_ids must contain positive IDs")
        if not roles and not ids and rule.get("pond_operators") is not True:
            errors.append(f"rules[{ix}] must name a role, user or pond operator target")
        if not isinstance(rule.get("incident_types", []), list) or any(
                not isinstance(item, str) or item not in {"current_risk", "forecast_risk", "data_unavailable", "sensor", "water"}
                for item in rule.get("incident_types", [])):
            errors.append(f"rules[{ix}].incident_types must be a list")
    retry = config.get("retry", {})
    if not isinstance(retry, dict):
        errors.append("retry must be an object")
        retry = {}
    attempts = integer(retry.get("max_attempts", 5), 5)
    base = integer(retry.get("base_seconds", 10), 10)
    maximum = integer(retry.get("max_seconds", 900), 900)
    if attempts is None or not 1 <= attempts <= 20:
        errors.append("retry.max_attempts must be 1..20")
    if base is None or maximum is None or base <= 0 or maximum < base or maximum > 604800:
        errors.append("retry base/max seconds are invalid")
    cooldown = integer(config.get("cooldown_seconds", 0), 0)
    if cooldown is None or cooldown < 0:
        errors.append("cooldown_seconds cannot be negative")
    priority = config.get("priority", {})
    if not isinstance(priority, dict):
        errors.append("priority must be an object")
    else:
        mapping = priority.get("mapping", {})
        if not isinstance(mapping, dict):
            errors.append("priority.mapping must be an object")
        else:
            for incident, severities in mapping.items():
                if incident not in {"water", "sensor", "risk", "forecast"} or not isinstance(severities, dict):
                    errors.append("priority.mapping must map supported incident types to severity priorities")
                    continue
                for severity, value in severities.items():
                    if severity not in {"info", "warning", "critical"} or value not in PRIORITIES:
                        errors.append("priority.mapping contains an invalid severity or priority")
        duration = priority.get("duration_escalation_seconds")
        if duration is not None and (integer(duration, 0) is None or integer(duration, 0) < 0):
            errors.append("priority.duration_escalation_seconds must be non-negative")
        repeated = priority.get("repeated_incident", {})
        if not isinstance(repeated, dict):
            errors.append("priority.repeated_incident must be an object")
        elif repeated:
            repeat_threshold = integer(repeated.get("threshold", 2), 2)
            repeat_window = integer(repeated.get("lookback_hours", 24), 24)
            repeat_step = integer(repeated.get("step", 1), 1)
            if repeat_threshold is None or not 1 <= repeat_threshold <= 1000:
                errors.append("priority.repeated_incident.threshold must be 1..1000")
            if repeat_window is None or not 1 <= repeat_window <= 8760:
                errors.append("priority.repeated_incident.lookback_hours must be 1..8760")
            if repeat_step is None or not 1 <= repeat_step <= 4:
                errors.append("priority.repeated_incident.step must be 1..4")
    quiet = config.get("quiet_hours")
    if quiet:
        try:
            ZoneInfo(quiet["timezone"])
            datetime.strptime(quiet["start"], "%H:%M")
            datetime.strptime(quiet["end"], "%H:%M")
            if not isinstance(quiet["days"], list) or any(day not in range(7) for day in quiet["days"]):
                raise ValueError("days")
        except (KeyError, TypeError, ValueError, ZoneInfoNotFoundError):
            errors.append("quiet_hours needs an IANA timezone, HH:MM start/end and weekday indexes 0..6")
        if isinstance(quiet, dict) and "bypass_priorities" in quiet and (
            not isinstance(quiet["bypass_priorities"], list)
            or any(priority not in PRIORITIES for priority in quiet["bypass_priorities"])
        ):
            errors.append("quiet_hours.bypass_priorities must contain supported priorities")
    if config.get("escalations") is not None:
        if not isinstance(config["escalations"], list):
            errors.append("escalations must be a list")
        else:
            for ix, step in enumerate(config["escalations"]):
                delay = integer(step.get("delay_seconds", -1), -1) if isinstance(step, dict) else None
                if not isinstance(step, dict) or delay is None or delay < 0:
                    errors.append(f"escalations[{ix}] must have non-negative delay_seconds")
                    continue
                target_role = step.get("target_role")
                if target_role is not None and (not isinstance(target_role, str) or target_role not in {"admin", "operator"}):
                    errors.append(f"escalations[{ix}].target_role is invalid")
                target_user = step.get("target_user_id")
                if target_user is not None and (not isinstance(target_user, int) or isinstance(target_user, bool) or target_user <= 0):
                    errors.append(f"escalations[{ix}].target_user_id must be a positive member ID")
                if target_role is None and not target_user:
                    errors.append(f"escalations[{ix}] needs an explicit user or role")
                step_channels = step.get("channels", ["in_app"])
                if not isinstance(step_channels, list) or not step_channels or any(
                        not isinstance(channel, str) or channel not in VALID_CHANNELS for channel in step_channels):
                    errors.append(f"escalations[{ix}].channels contains an unsupported channel")
    return errors


def _owned_policy(db, org_id: int, policy_id: int):
    policy = db.scalar(select(NotificationPolicy).where(
        NotificationPolicy.id == policy_id, NotificationPolicy.organization_id == org_id))
    if policy is None:
        raise HTTPException(404, "Notification policy not found")
    return policy


@router.get("")
def list_notifications(db: Session = Depends(get_db), user: User = Depends(current_user),
                       org_id: int = Depends(active_organization_id), unread: bool | None = None,
                       limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
    query = select(InAppNotification).where(InAppNotification.organization_id == org_id,
                                             InAppNotification.user_id == user.id)
    if unread is True:
        query = query.where(InAppNotification.read_at.is_(None))
    elif unread is False:
        query = query.where(InAppNotification.read_at.is_not(None))
    rows = db.scalars(query.order_by(InAppNotification.created_at.desc()).offset(offset).limit(limit)).all()
    return {"items": [{"id": n.id, "alert_id": n.alert_id, "title": n.title, "body": n.body,
        "read_at": n.read_at, "created_at": n.created_at, "path": f"/alerts/{n.alert_id}"} for n in rows],
        "limit": limit, "offset": offset}


@router.get("/items/{notification_id}")
def notification_detail(notification_id: int, db: Session = Depends(get_db), user: User = Depends(current_user),
                        org_id: int = Depends(active_organization_id)):
    item = db.scalar(select(InAppNotification).where(InAppNotification.id == notification_id,
        InAppNotification.organization_id == org_id, InAppNotification.user_id == user.id))
    if item is None:
        raise HTTPException(404, "Notification not found")
    return {"id": item.id, "alert_id": item.alert_id, "title": item.title, "body": item.body,
            "read_at": item.read_at, "created_at": item.created_at, "path": f"/alerts/{item.alert_id}"}


@router.post("/items/{notification_id}/read")
def mark_read(notification_id: int, db: Session = Depends(get_db), user: User = Depends(current_user),
              org_id: int = Depends(active_organization_id)):
    item = db.scalar(select(InAppNotification).where(InAppNotification.id == notification_id,
        InAppNotification.organization_id == org_id, InAppNotification.user_id == user.id))
    if item is None:
        raise HTTPException(404, "Notification not found")
    if item.read_at is None:
        item.read_at = datetime.now(timezone.utc)
        db.commit()
    return {"id": item.id, "read_at": item.read_at}


@router.post("/items/{notification_id}/acknowledge")
def acknowledge_from_notification(notification_id: int, body: NotificationAckBody | None = None,
                                  db: Session = Depends(get_db), user: User = Depends(current_user),
                                  org_id: int = Depends(active_organization_id)):
    item = db.scalar(select(InAppNotification).where(InAppNotification.id == notification_id,
        InAppNotification.organization_id == org_id, InAppNotification.user_id == user.id))
    if item is None:
        raise HTTPException(404, "Notification not found")
    from .alerts import NoteBody, acknowledge
    result = acknowledge(item.alert_id, NoteBody(note=body.note if body else None), db, user, org_id)
    if item.read_at is None:
        item.read_at = datetime.now(timezone.utc)
        db.commit()
    return result


@router.post("/push-tokens", status_code=201)
def register_push_token(body: PushTokenIn, db: Session = Depends(get_db), user: User = Depends(current_user),
                        org_id: int = Depends(active_organization_id)):
    if not EXPO_TOKEN_RE.fullmatch(body.token):
        raise HTTPException(422, "Invalid Expo push token")
    membership = db.scalar(select(OrganizationMembership.id).where(
        OrganizationMembership.organization_id == org_id, OrganizationMembership.user_id == user.id))
    if not membership or not user.is_active:
        raise HTTPException(403, "Active organization membership required")
    token = db.scalar(select(PushToken).where(PushToken.token == body.token))
    if token and (token.user_id != user.id or token.organization_id != org_id):
        raise HTTPException(409, "Push token is registered to another account")
    if token is None:
        token = PushToken(organization_id=org_id, user_id=user.id, token=body.token,
                          device_label=body.device_label, active=True)
        db.add(token)
    else:
        token.active = True
        token.device_label = body.device_label
        token.last_seen_at = datetime.now(timezone.utc)
    db.commit()
    return {"id": token.id, "active": token.active, "device_label": token.device_label}


@router.delete("/push-tokens/{token_id}", status_code=204)
def revoke_push_token(token_id: int, db: Session = Depends(get_db), user: User = Depends(current_user),
                      org_id: int = Depends(active_organization_id)):
    token = db.scalar(select(PushToken).where(PushToken.id == token_id,
        PushToken.organization_id == org_id, PushToken.user_id == user.id))
    if token is None:
        raise HTTPException(404, "Push token not found")
    token.active = False
    db.commit()


@router.get("/preferences")
def get_preferences(db: Session = Depends(get_db), user: User = Depends(current_user),
                    org_id: int = Depends(active_organization_id)):
    pref = db.scalar(select(NotificationPreference).where(NotificationPreference.organization_id == org_id,
        NotificationPreference.user_id == user.id))
    if not pref:
        return {"channels": ["in_app"], "timezone": "UTC", "quiet_hours": {}}
    return {"channels": json.loads(pref.channels), "timezone": pref.timezone,
            "quiet_hours": json.loads(pref.quiet_hours), "updated_at": pref.updated_at}


@router.put("/preferences")
def set_preferences(body: PreferenceIn, db: Session = Depends(get_db), user: User = Depends(current_user),
                    org_id: int = Depends(active_organization_id)):
    if any(channel not in VALID_CHANNELS for channel in body.channels):
        raise HTTPException(422, "Unsupported notification channel")
    try:
        ZoneInfo(body.timezone)
    except ZoneInfoNotFoundError as exc:
        raise HTTPException(422, "timezone must be an IANA timezone") from exc
    quiet = {**body.quiet_hours, "timezone": body.timezone} if body.quiet_hours else {}
    policy_errors = _validate_config({"rules": [{"channels": ["in_app"], "roles": ["operator"]}],
        "quiet_hours": quiet} if quiet else {"rules": [{"channels": ["in_app"], "roles": ["operator"]}]})
    if policy_errors:
        raise HTTPException(422, policy_errors)
    pref = db.scalar(select(NotificationPreference).where(NotificationPreference.organization_id == org_id,
        NotificationPreference.user_id == user.id))
    if pref is None:
        pref = NotificationPreference(organization_id=org_id, user_id=user.id)
        db.add(pref)
    pref.channels = json.dumps(list(dict.fromkeys(body.channels)))
    pref.timezone = body.timezone
    pref.quiet_hours = json.dumps(quiet, sort_keys=True)
    db.commit()
    return get_preferences(db, user, org_id)


@router.get("/policies")
def list_policies(db: Session = Depends(get_db), _: User = Depends(current_user),
                  org_id: int = Depends(active_organization_id), limit: int = Query(100, ge=1, le=500),
                  offset: int = Query(0, ge=0)):
    rows = db.scalars(select(NotificationPolicy).where(NotificationPolicy.organization_id == org_id)
        .order_by(NotificationPolicy.created_at.desc()).offset(offset).limit(limit)).all()
    return {"items": [{"id": p.id, "farm_id": p.farm_id, "version": p.version, "name": p.name,
        "status": p.status, "config": json.loads(p.config), "created_at": p.created_at,
        "activated_at": p.activated_at} for p in rows], "limit": limit, "offset": offset}


@router.post("/policies", status_code=201)
def create_policy(body: PolicyCreate, db: Session = Depends(get_db), admin: User = Depends(require_admin),
                  org_id: int = Depends(active_organization_id)):
    errors = _validate_config(body.config)
    if errors:
        raise HTTPException(422, errors)
    if body.farm_id is not None and db.scalar(select(Farm.id).where(
        Farm.id == body.farm_id, Farm.organization_id == org_id)) is None:
        raise HTTPException(404, "Farm not found")
    _lock_policy_scope(db, org_id)
    version = (db.scalar(select(func.max(NotificationPolicy.version)).where(
        NotificationPolicy.organization_id == org_id, NotificationPolicy.farm_id == body.farm_id)) or 0) + 1
    policy = NotificationPolicy(organization_id=org_id, farm_id=body.farm_id, version=version,
        status="draft", name=body.name.strip(), config=json.dumps(body.config, sort_keys=True),
        created_by_user_id=admin.id)
    db.add(policy)
    audit(db, admin, "notification_policy.create", f"{body.farm_id or 'org'}:v{version}", org_id)
    db.commit(); db.refresh(policy)
    return {"id": policy.id, "farm_id": policy.farm_id, "version": policy.version,
        "name": policy.name, "status": policy.status, "config": json.loads(policy.config)}


@router.post("/policies/{policy_id}/activate")
def activate_policy(policy_id: int, db: Session = Depends(get_db), admin: User = Depends(require_admin),
                    org_id: int = Depends(active_organization_id)):
    policy = _owned_policy(db, org_id, policy_id)
    if policy.status != "draft":
        raise HTTPException(409, "Only draft policies may be activated")
    config = json.loads(policy.config)
    errors = _validate_config(config)
    for rule in config.get("rules", []):
        for user_id in rule.get("user_ids", []):
            valid = db.scalar(select(OrganizationMembership.id).join(User,
                OrganizationMembership.user_id == User.id).where(
                OrganizationMembership.organization_id == org_id,
                OrganizationMembership.user_id == user_id, User.is_active.is_(True)))
            if not valid: errors.append(f"recipient {user_id} is not an active organization member")
    for step in config.get("escalations", []):
        if step.get("target_user_id"):
            valid = db.scalar(select(OrganizationMembership.id).join(User,
                OrganizationMembership.user_id == User.id).where(
                OrganizationMembership.organization_id == org_id,
                OrganizationMembership.user_id == step["target_user_id"], User.is_active.is_(True)))
            if not valid: errors.append(f"escalation recipient {step['target_user_id']} is not an active organization member")
    if errors:
        raise HTTPException(422, errors)
    _lock_policy_scope(db, org_id)
    active = db.scalars(select(NotificationPolicy).where(NotificationPolicy.organization_id == org_id,
        NotificationPolicy.farm_id == policy.farm_id, NotificationPolicy.status == "active")).all()
    for prior in active: prior.status = "retired"
    policy.status = "active"
    policy.activated_by_user_id = admin.id
    policy.activated_at = datetime.now(timezone.utc)
    audit(db, admin, "notification_policy.activate", f"{policy.id}:v{policy.version}", org_id)
    db.commit()
    return {"id": policy.id, "version": policy.version, "status": policy.status,
            "activated_at": policy.activated_at}


@router.post("/ponds/{pond_id}/operators", status_code=201)
def assign_pond_operator(pond_id: int, body: AssignmentIn, db: Session = Depends(get_db),
                         admin: User = Depends(require_admin), org_id: int = Depends(active_organization_id)):
    pond = db.scalar(select(Pond).join(Farm, Farm.id == Pond.farm_id).where(
        Pond.id == pond_id, Farm.organization_id == org_id))
    if pond is None:
        raise HTTPException(404, "Pond not found")
    membership = db.scalar(select(OrganizationMembership.id).join(User,
        OrganizationMembership.user_id == User.id).where(OrganizationMembership.organization_id == org_id,
        OrganizationMembership.user_id == body.user_id, User.is_active.is_(True)))
    if membership is None:
        raise HTTPException(422, "Responsible operator must be an active organization member")
    assignment = db.scalar(select(PondOperatorAssignment).where(
        PondOperatorAssignment.pond_id == pond_id, PondOperatorAssignment.user_id == body.user_id))
    if assignment is None:
        assignment = PondOperatorAssignment(organization_id=org_id, pond_id=pond_id,
            user_id=body.user_id, assigned_by_user_id=admin.id, active=True)
        db.add(assignment)
    else:
        assignment.active = True
        assignment.assigned_by_user_id = admin.id
    audit(db, admin, "pond_operator.assign", f"{pond_id}:{body.user_id}", org_id)
    db.commit()
    return {"pond_id": pond_id, "user_id": body.user_id, "active": True}


@router.delete("/ponds/{pond_id}/operators/{user_id}", status_code=204)
def unassign_pond_operator(pond_id: int, user_id: int, db: Session = Depends(get_db),
                           admin: User = Depends(require_admin), org_id: int = Depends(active_organization_id)):
    assignment = db.scalar(select(PondOperatorAssignment).join(Pond, Pond.id == PondOperatorAssignment.pond_id)
        .join(Farm, Farm.id == Pond.farm_id).where(PondOperatorAssignment.pond_id == pond_id,
        PondOperatorAssignment.user_id == user_id, Farm.organization_id == org_id))
    if assignment is None:
        raise HTTPException(404, "Pond operator assignment not found")
    assignment.active = False
    audit(db, admin, "pond_operator.unassign", f"{pond_id}:{user_id}", org_id)
    db.commit()


@router.get("/worker-status")
def worker_status(db: Session = Depends(get_db), _: User = Depends(require_admin),
                  org_id: int = Depends(active_organization_id)):
    state = db.get(NotificationWorkerState, "notification")
    outbox = db.scalar(select(func.count()).select_from(NotificationOutbox).where(
        NotificationOutbox.organization_id == org_id,
        NotificationOutbox.status.in_(["pending", "processing", "deferred", "failed_retryable"]))) or 0
    escalations = db.scalar(select(func.count()).select_from(AlertEscalation).where(
        AlertEscalation.organization_id == org_id, AlertEscalation.status.in_("pending", "processing", "retry"))) or 0
    return {"ready": bool(state and state.last_success_at),
            "last_started_at": state.last_started_at if state else None,
            "last_success_at": state.last_success_at if state else None,
            "last_error_code": state.last_error_code if state else None,
            "outbox_backlog": outbox, "escalation_backlog": escalations}
