import json
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from ..db import get_db
from ..deps import active_organization_id, current_user, require_admin
from ..models import (Alert, AlertEscalation, AlertEvent, Farm, NotificationOutbox, NotificationPolicy, Pond,
                      PondRiskEvent, User)
from ..schemas import AlertOut
from ..services.audit import audit
from ..services.engines import load_df, registry

router = APIRouter(prefix="/alerts", tags=["alerts"])


class NoteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str | None = Field(default=None, max_length=500)


class ResolveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str | None = Field(default=None, max_length=500)


def _lock(db: Session, alert_id: int, org_id: int) -> None:
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        db.execute(select(Alert.id).join(Pond, Pond.id == Alert.pond_id).join(Farm, Farm.id == Pond.farm_id)
            .where(Alert.id == alert_id, Farm.organization_id == org_id).with_for_update(of=Alert)).scalar_one_or_none()
    elif dialect == "sqlite":
        db.execute(update(Alert).where(Alert.id == alert_id).values(version=Alert.version))
    else:
        raise RuntimeError(f"Alert locking unsupported for {dialect}")


def _out(a: Alert) -> AlertOut:
    return AlertOut(id=a.id, pond_id=a.pond_id, kind=a.kind, severity=a.severity, status=a.status,
        start_ts=a.start_ts, end_ts=a.end_ts, n_samples=a.n_samples, source=a.source,
        explanation=json.loads(a.explanation or "[]"), priority=a.priority,
        priority_factors=json.loads(a.priority_factors or "[]"), handled_by=a.handled_by,
        acknowledged_at=a.acknowledged_at, acknowledgement_note=a.acknowledgement_note,
        resolved_at=a.resolved_at, resolution_reason=a.resolution_reason, version=a.version,
        created_at=a.created_at, updated_at=a.updated_at)


def _get(db: Session, alert_id: int, org_id: int) -> Alert:
    a = db.scalar(select(Alert).join(Pond, Alert.pond_id == Pond.id).join(Farm, Pond.farm_id == Farm.id)
        .where(Alert.id == alert_id, Farm.organization_id == org_id))
    if a is None:
        raise HTTPException(404, "Alert not found")
    return a


def _transition(db: Session, a: Alert, user: User, new: str, allowed: set[str], org_id: int,
                note: str | None = None) -> Alert:
    if a.status == new:
        return a
    if a.status not in allowed:
        raise HTTPException(409, f"Cannot move alert from '{a.status}' to '{new}'")
    old = a.status
    a.status, a.handled_by = new, user.id
    now = datetime.now(timezone.utc)
    if new == "acknowledged":
        a.acknowledged_at = now
    elif new in {"resolved", "false_alarm"}:
        a.resolved_at = now
    audit(db, user, f"alert.{new}", str(a.id), org_id)
    db.add(AlertEvent(organization_id=org_id, alert_id=a.id, actor_user_id=user.id,
        action=new, from_status=old, to_status=new, note=note,
        details=json.dumps({"priority": a.priority}, sort_keys=True)))
    if new in {"acknowledged", "resolved", "false_alarm"}:
        from ..services.notifications import stop_escalations
        stop_escalations(db, a.id, org_id, reason=new)
    if new in {"resolved", "false_alarm"}:
        pending = db.scalars(select(NotificationOutbox).where(NotificationOutbox.alert_id == a.id,
            NotificationOutbox.organization_id == org_id,
            NotificationOutbox.status.in_(["pending", "deferred", "failed_retryable"]))).all()
        for item in pending:
            item.status = "cancelled"
            item.failure_code = new
    db.commit()
    return a


@router.get("", response_model=list[AlertOut])
def list_alerts(status: str | None = None, pond_id: int | None = None, db: Session = Depends(get_db),
                _: User = Depends(current_user), org_id: int = Depends(active_organization_id),
                limit: int = Query(100, ge=1, le=200), offset: int = Query(0, ge=0),
                since: datetime | None = None, until: datetime | None = None):
    q = select(Alert).join(Pond, Alert.pond_id == Pond.id).join(Farm, Pond.farm_id == Farm.id)
    q = q.where(Farm.organization_id == org_id).order_by(Alert.start_ts.desc())
    if status:
        if status not in {"open", "acknowledged", "resolved", "false_alarm"}:
            raise HTTPException(422, "invalid alert status")
        q = q.where(Alert.status == status)
    if pond_id is not None: q = q.where(Alert.pond_id == pond_id)
    if since and until and since > until:
        raise HTTPException(422, "since must not be after until")
    if since: q = q.where(Alert.start_ts >= since)
    if until: q = q.where(Alert.start_ts <= until)
    return [_out(a) for a in db.scalars(q.offset(offset).limit(limit))]


@router.get("/{alert_id}", response_model=AlertOut)
def get_alert(alert_id: int, db: Session = Depends(get_db), _: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    return _out(_get(db, alert_id, org_id))


@router.post("/{alert_id}/acknowledge", response_model=AlertOut)
def acknowledge(alert_id: int, body: NoteBody | None = None, db: Session = Depends(get_db), user: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    _lock(db, alert_id, org_id)
    alert = _get(db, alert_id, org_id)
    if alert.status == "acknowledged":
        return _out(alert)
    alert.acknowledgement_note = body.note.strip() if body and body.note and body.note.strip() else None
    return _out(_transition(db, alert, user, "acknowledged", {"open"}, org_id,
                            note=alert.acknowledgement_note))


@router.post("/{alert_id}/resolve", response_model=AlertOut)
def resolve(alert_id: int, body: ResolveBody | None = None, db: Session = Depends(get_db), user: User = Depends(require_admin), org_id: int = Depends(active_organization_id)):
    _lock(db, alert_id, org_id)
    alert = _get(db, alert_id, org_id)
    if alert.status == "resolved":
        return _out(alert)
    reason = body.reason.strip() if body and body.reason and body.reason.strip() else "Resolved by an authorized administrator; no note supplied."
    alert.resolution_reason = reason
    return _out(_transition(db, alert, user, "resolved", {"open", "acknowledged"}, org_id,
                            note=alert.resolution_reason))


@router.post("/{alert_id}/false-alarm", response_model=AlertOut)
def false_alarm(alert_id: int, db: Session = Depends(get_db), user: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    _lock(db, alert_id, org_id)
    a = _get(db, alert_id, org_id)
    if a.status == "false_alarm": return _out(a)
    a.resolution_reason = "Marked false alarm by organization member."
    a = _transition(db, a, user, "false_alarm", {"open", "acknowledged", "resolved"}, org_id,
                    note=a.resolution_reason)
    eng = registry.get_or_fit(db, a.pond_id)
    if eng is not None and a.kind == "water":
        # `load_df.until` is exclusive. Include the last 15-minute alert sample
        # so immediate feedback and feedback replay after restart use the same
        # reviewed rows.
        eng.tune_false_alarm(load_df(db, a.pond_id, since=a.start_ts,
                                     until=a.end_ts + timedelta(minutes=15)))
    return _out(a)


@router.get("/{alert_id}/timeline")
def timeline(alert_id: int, db: Session = Depends(get_db), _: User = Depends(current_user),
             org_id: int = Depends(active_organization_id)):
    _get(db, alert_id, org_id)
    events = db.scalars(select(AlertEvent).where(AlertEvent.organization_id == org_id,
        AlertEvent.alert_id == alert_id).order_by(AlertEvent.created_at, AlertEvent.id)).all()
    risk_events = db.scalars(select(PondRiskEvent).where(PondRiskEvent.organization_id == org_id,
        PondRiskEvent.alert_id == alert_id).order_by(PondRiskEvent.first_observed_at)).all()
    items = [
        {"id": e.id, "type": "alert", "action": e.action, "actor_user_id": e.actor_user_id,
         "from_status": e.from_status, "to_status": e.to_status, "note": e.note,
         "details": json.loads(e.details), "created_at": e.created_at} for e in events] + [
        {"id": e.id, "type": "risk", "action": e.event_type, "severity": e.severity,
         "status": e.status, "evidence": json.loads(e.evidence), "created_at": e.first_observed_at}
        for e in risk_events]
    items.sort(key=lambda item: (item["created_at"], item["type"], item["id"]))
    return {"alert_id": alert_id, "items": items}


@router.get("/{alert_id}/delivery-history")
def delivery_history(alert_id: int, db: Session = Depends(get_db), _: User = Depends(current_user),
                     org_id: int = Depends(active_organization_id), limit: int = Query(100, ge=1, le=500),
                     offset: int = Query(0, ge=0)):
    _get(db, alert_id, org_id)
    rows = db.execute(select(NotificationOutbox, NotificationPolicy.version).join(
        NotificationPolicy, NotificationPolicy.id == NotificationOutbox.policy_id).where(NotificationOutbox.organization_id == org_id,
        NotificationOutbox.alert_id == alert_id).order_by(NotificationOutbox.created_at.desc())
        .offset(offset).limit(limit)).all()
    return {"items": [{"id": r.id, "recipient_user_id": r.recipient_user_id, "channel": r.channel,
        "policy_version": version, "stage": r.stage, "status": r.status,
        "attempt_count": r.attempt_count, "next_attempt_at": r.next_attempt_at,
        "sent_at": r.sent_at, "provider_reference": r.provider_reference,
        "failure_code": r.failure_code, "created_at": r.created_at} for r, version in rows],
        "limit": limit, "offset": offset}


@router.get("/{alert_id}/escalations")
def escalation_history(alert_id: int, db: Session = Depends(get_db), _: User = Depends(current_user),
                       org_id: int = Depends(active_organization_id), limit: int = Query(100, ge=1, le=500),
                       offset: int = Query(0, ge=0)):
    _get(db, alert_id, org_id)
    rows = db.scalars(select(AlertEscalation).where(AlertEscalation.organization_id == org_id,
        AlertEscalation.alert_id == alert_id).order_by(AlertEscalation.due_at, AlertEscalation.id)
        .offset(offset).limit(limit)).all()
    return {"items": [{"id": e.id, "step_index": e.step_index, "target_role": e.target_role,
        "target_user_id": e.target_user_id, "channels": json.loads(e.channels), "due_at": e.due_at,
        "status": e.status, "attempt_count": e.attempt_count, "failure_code": e.failure_code}
        for e in rows], "limit": limit, "offset": offset}
