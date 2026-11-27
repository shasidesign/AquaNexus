import json
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..db import get_db
from ..deps import active_organization_id, current_user
from ..models import Alert, Farm, Pond, User
from ..schemas import AlertOut
from ..services.audit import audit
from ..services.engines import load_df, registry

router = APIRouter(prefix="/alerts", tags=["alerts"])


def _out(a: Alert) -> AlertOut:
    return AlertOut(id=a.id, pond_id=a.pond_id, kind=a.kind, severity=a.severity, status=a.status,
        start_ts=a.start_ts, end_ts=a.end_ts, n_samples=a.n_samples, source=a.source,
        explanation=json.loads(a.explanation or "[]"), created_at=a.created_at, updated_at=a.updated_at)


def _get(db: Session, alert_id: int, org_id: int) -> Alert:
    a = db.scalar(select(Alert).join(Pond, Alert.pond_id == Pond.id).join(Farm, Pond.farm_id == Farm.id)
        .where(Alert.id == alert_id, Farm.organization_id == org_id))
    if a is None:
        raise HTTPException(404, "Alert not found")
    return a


def _transition(db: Session, a: Alert, user: User, new: str, allowed: set[str], org_id: int) -> Alert:
    if a.status not in allowed:
        raise HTTPException(409, f"Cannot move alert from '{a.status}' to '{new}'")
    a.status, a.handled_by = new, user.id
    audit(db, user, f"alert.{new}", str(a.id), org_id)
    db.commit()
    return a


@router.get("", response_model=list[AlertOut])
def list_alerts(status: str | None = None, pond_id: int | None = None, db: Session = Depends(get_db),
                _: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    q = select(Alert).join(Pond, Alert.pond_id == Pond.id).join(Farm, Pond.farm_id == Farm.id)
    q = q.where(Farm.organization_id == org_id).order_by(Alert.start_ts.desc()).limit(200)
    if status: q = q.where(Alert.status == status)
    if pond_id is not None: q = q.where(Alert.pond_id == pond_id)
    return [_out(a) for a in db.scalars(q)]


@router.get("/{alert_id}", response_model=AlertOut)
def get_alert(alert_id: int, db: Session = Depends(get_db), _: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    return _out(_get(db, alert_id, org_id))


@router.post("/{alert_id}/acknowledge", response_model=AlertOut)
def acknowledge(alert_id: int, db: Session = Depends(get_db), user: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    return _out(_transition(db, _get(db, alert_id, org_id), user, "acknowledged", {"open"}, org_id))


@router.post("/{alert_id}/resolve", response_model=AlertOut)
def resolve(alert_id: int, db: Session = Depends(get_db), user: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    return _out(_transition(db, _get(db, alert_id, org_id), user, "resolved", {"open", "acknowledged"}, org_id))


@router.post("/{alert_id}/false-alarm", response_model=AlertOut)
def false_alarm(alert_id: int, db: Session = Depends(get_db), user: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    a = _transition(db, _get(db, alert_id, org_id), user, "false_alarm", {"open", "acknowledged", "resolved"}, org_id)
    eng = registry.get_or_fit(db, a.pond_id)
    if eng is not None and a.kind == "water":
        eng.tune_false_alarm(load_df(db, a.pond_id, since=a.start_ts, until=a.end_ts))
    return _out(a)
