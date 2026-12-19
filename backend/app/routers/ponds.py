from fastapi import APIRouter, Depends, HTTPException, Query
from aquasentinel_ml.calibration import BASELINE_VERSION, PondCalibrator
from aquasentinel_ml.engine import ENGINE_VERSION
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from ..db import get_db
from ..config import get_settings
from ..deps import active_organization_id, current_user, require_admin
from ..models import Alert, Farm, Pond, Reading, User
from ..schemas import IngestResult, PondCreate, PondOperationalPriorityUpdate, PondOut, ReadingOut, ReadingsIn
from ..services.audit import audit
from ..services.engines import registry
from ..services.ingest import ingest

router = APIRouter(prefix="/ponds", tags=["ponds"])
CHANNELS = {"temperature", "dissolved_oxygen", "ph", "ammonia_tan", "nh3_unionized", "do_sat_pct"}


def _pond(db: Session, pond_id: int, org_id: int) -> Pond:
    pond = db.scalar(select(Pond).join(Farm, Pond.farm_id == Farm.id).where(
        Pond.id == pond_id, Farm.organization_id == org_id))
    if pond is None:
        raise HTTPException(404, "Pond not found")
    return pond


@router.post("", response_model=PondOut, status_code=201)
def create_pond(body: PondCreate, db: Session = Depends(get_db), admin: User = Depends(require_admin), org_id: int = Depends(active_organization_id)):
    farm = db.scalar(select(Farm).where(Farm.id == body.farm_id, Farm.organization_id == org_id))
    if farm is None:
        raise HTTPException(404, "Farm not found")
    pond = Pond(farm_id=body.farm_id, name=body.name, species=body.species, life_stage=body.life_stage,
                operational_priority=body.operational_priority)
    db.add(pond); db.flush()
    audit(db, admin, "pond.create", f"{pond.id}:{pond.name}", org_id)
    db.commit()
    return pond


@router.put("/{pond_id}/operational-priority", response_model=PondOut)
def set_operational_priority(pond_id: int, body: PondOperationalPriorityUpdate,
                             db: Session = Depends(get_db), admin: User = Depends(require_admin),
                             org_id: int = Depends(active_organization_id)):
    pond = _pond(db, pond_id, org_id)
    prior = pond.operational_priority
    pond.operational_priority = body.operational_priority
    audit(db, admin, "pond.operational_priority", f"{pond_id}:{prior}->{pond.operational_priority}", org_id)
    db.commit()
    db.refresh(pond)
    return pond


@router.get("", response_model=list[PondOut])
def list_ponds(farm_id: int | None = None, db: Session = Depends(get_db), _: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    q = select(Pond).join(Farm, Pond.farm_id == Farm.id).where(Farm.organization_id == org_id).order_by(Pond.id)
    if farm_id is not None:
        q = q.where(Pond.farm_id == farm_id)
    return db.scalars(q).all()


@router.get("/{pond_id}", response_model=PondOut)
def get_pond(pond_id: int, db: Session = Depends(get_db), _: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    return _pond(db, pond_id, org_id)


@router.post("/{pond_id}/readings", response_model=IngestResult)
def post_readings(pond_id: int, body: ReadingsIn, db: Session = Depends(get_db), _: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    return ingest(db, _pond(db, pond_id, org_id), body)


@router.get("/{pond_id}/readings", response_model=list[ReadingOut])
def get_readings(pond_id: int, limit: int = Query(192, ge=1, le=5000), db: Session = Depends(get_db), _: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    _pond(db, pond_id, org_id)
    rows = db.scalars(select(Reading).where(Reading.pond_id == pond_id).order_by(Reading.ts.desc()).limit(limit)).all()
    return list(reversed(rows))


@router.get("/{pond_id}/status")
def status(pond_id: int, db: Session = Depends(get_db), _: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    pond = _pond(db, pond_id, org_id)
    latest = db.scalars(select(Reading).where(Reading.pond_id == pond_id).order_by(Reading.ts.desc()).limit(1)).first()
    open_q = select(func.count()).select_from(Alert).where(Alert.pond_id == pond_id, Alert.kind == "water", Alert.status.in_(["open", "acknowledged"]))
    open_n = db.scalar(open_q)
    crit_n = db.scalar(open_q.where(Alert.severity == "critical"))
    eng = registry.get_or_fit(db, pond_id)
    health = "no_data" if latest is None else "critical" if crit_n else "warning" if open_n else "ok"
    return {"pond_id": pond_id, "name": pond.name, "health": health, "open_alerts": open_n, "critical_open": crit_n,
            "latest": None if latest is None else ReadingOut.model_validate(latest).model_dump(mode="json"),
            "engine": {"ready": eng is not None, "version": ENGINE_VERSION,
                       "critical_do_mg_l": eng.vcfg.do_critical if eng else get_settings().critical_do_mg_l,
                       "detector": eng.detector.name if eng else None,
                       "calibration_confidence": round(eng.calibrator.confidence(), 3) if eng else 0.0,
                       "trained_on_samples": eng.n_fit_ if eng else 0, "gate_threshold": eng.gate_threshold if eng else None}}


@router.get("/{pond_id}/baseline")
def baseline(pond_id: int, channel: str = "dissolved_oxygen", db: Session = Depends(get_db), _: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    _pond(db, pond_id, org_id)
    if channel not in CHANNELS:
        raise HTTPException(422, f"channel must be one of {sorted(CHANNELS)}")
    eng = registry.get_or_fit(db, pond_id)
    cal = eng.calibrator if eng else PondCalibrator()
    return {"channel": channel, "ready": eng is not None, "version": BASELINE_VERSION,
            "confidence": round(cal.confidence(), 3),
            "band": cal.band(channel).round(3).to_dict(orient="records")}


@router.post("/{pond_id}/retrain")
def retrain(pond_id: int, db: Session = Depends(get_db), admin: User = Depends(require_admin), org_id: int = Depends(active_organization_id)):
    eng = registry.fit_from_db(db, _pond(db, pond_id, org_id))
    if eng is None:
        raise HTTPException(409, "Not enough history yet to train (need at least one day of valid readings)")
    audit(db, admin, "pond.retrain", str(pond_id), org_id)
    db.commit()
    return {"ready": True, "trained_on_samples": eng.n_fit_, "calibration_confidence": round(eng.calibrator.confidence(), 3)}
