from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import active_organization_id, current_user, require_admin
from ..models import (Farm, Pond, PondRiskAssessment, PondRiskEvent, PondRiskFactor,
                      PondRiskProfile, PondRiskRecommendation, User)
from ..services.pond_risk import PARAMETERS, evaluate_pond, validate_profile_data
from ..services.risk_jobs import enqueue

router = APIRouter(prefix="/risk", tags=["pond-risk"])


class ProfileCreate(BaseModel):
    species: str = Field(min_length=1, max_length=80)
    life_stage: str | None = Field(default=None, max_length=80)
    farm_id: int | None = None
    pond_id: int | None = None
    operating_conditions: dict[str, Any] = Field(default_factory=dict)
    effective_from: datetime | None = None
    effective_until: datetime | None = None
    configuration_source: str = Field(min_length=4, max_length=240)
    thresholds: dict[str, dict[str, Any]] = Field(default_factory=dict)


def _pond(db: Session, org_id: int, pond_id: int) -> Pond:
    pond = db.scalar(select(Pond).join(Farm, Farm.id == Pond.farm_id).where(
        Pond.id == pond_id, Farm.organization_id == org_id))
    if pond is None:
        raise HTTPException(404, "Pond not found")
    return pond


def _profile_out(p: PondRiskProfile):
    return {"id": p.id, "organization_id": p.organization_id, "farm_id": p.farm_id,
            "pond_id": p.pond_id, "species": p.species, "life_stage": p.life_stage,
            "operating_conditions": json.loads(p.operating_conditions), "version": p.version,
            "status": p.status, "effective_from": p.effective_from, "effective_until": p.effective_until,
            "configuration_source": p.configuration_source, "thresholds": json.loads(p.thresholds),
            "created_by_user_id": p.created_by_user_id, "approved_by_user_id": p.approved_by_user_id,
            "approved_at": p.approved_at}


def _assessment_out(a: PondRiskAssessment):
    return {"id": a.id, "organization_id": a.organization_id, "pond_id": a.pond_id,
            "profile_id": a.profile_id, "evaluated_at": a.evaluated_at, "current_risk": a.current_risk,
            "forecast_risk": a.forecast_risk, "reliability": a.reliability,
            "operational_attention": a.operational_attention, "risk_score": a.risk_score,
            "rule_version": a.rule_version, "profile_version": a.profile_version,
            "reading_watermark": a.reading_watermark, "forecast_watermark": a.forecast_watermark,
            "evidence_summary": json.loads(a.evidence_summary)}


def _latest(db: Session, org_id: int, pond_id: int):
    return db.scalar(select(PondRiskAssessment).where(
        PondRiskAssessment.organization_id == org_id, PondRiskAssessment.pond_id == pond_id
    ).order_by(PondRiskAssessment.evaluated_at.desc(), PondRiskAssessment.id.desc()).limit(1))


@router.get("/profiles")
def list_profiles(db: Session = Depends(get_db), _: User = Depends(current_user),
                  org_id: int = Depends(active_organization_id),
                  limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    rows = db.scalars(select(PondRiskProfile).where(PondRiskProfile.organization_id == org_id)
                      .order_by(PondRiskProfile.created_at.desc()).offset(offset).limit(limit)).all()
    return {"items": [_profile_out(p) for p in rows], "limit": limit, "offset": offset}


@router.post("/profiles", status_code=201)
def create_profile(body: ProfileCreate, db: Session = Depends(get_db), admin: User = Depends(require_admin),
                   org_id: int = Depends(active_organization_id)):
    if body.pond_id is not None:
        pond = _pond(db, org_id, body.pond_id)
        farm_id = pond.farm_id
        if body.farm_id is not None and body.farm_id != farm_id:
            raise HTTPException(422, "pond_id does not belong to farm_id")
    else:
        farm_id = body.farm_id
        if farm_id is not None and db.scalar(select(Farm.id).where(Farm.id == farm_id, Farm.organization_id == org_id)) is None:
            raise HTTPException(404, "Farm not found")
    start = body.effective_from or datetime.now(timezone.utc)
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    end = body.effective_until
    if end is not None and end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    if end and end <= start:
        raise HTTPException(422, "effective_until must be after effective_from")
    exact = select(func.max(PondRiskProfile.version)).where(
        PondRiskProfile.organization_id == org_id, PondRiskProfile.farm_id == farm_id,
        PondRiskProfile.pond_id == body.pond_id, PondRiskProfile.species == body.species,
        PondRiskProfile.life_stage == body.life_stage)
    version = (db.scalar(exact) or 0) + 1
    profile = PondRiskProfile(organization_id=org_id, farm_id=farm_id, pond_id=body.pond_id,
        species=body.species.strip(), life_stage=body.life_stage, operating_conditions=json.dumps(body.operating_conditions, sort_keys=True),
        version=version, status="draft", effective_from=start, effective_until=end,
        configuration_source=body.configuration_source.strip(), thresholds=json.dumps(body.thresholds, sort_keys=True),
        created_by_user_id=admin.id)
    db.add(profile)
    db.commit()
    db.refresh(profile)
    return _profile_out(profile)


@router.post("/profiles/{profile_id}/validate")
def validate_profile(profile_id: int, db: Session = Depends(get_db), admin: User = Depends(require_admin),
                     org_id: int = Depends(active_organization_id)):
    profile = db.scalar(select(PondRiskProfile).where(PondRiskProfile.id == profile_id,
        PondRiskProfile.organization_id == org_id))
    if profile is None:
        raise HTTPException(404, "Risk profile not found")
    if profile.status not in {"draft", "validated"}:
        raise HTTPException(409, "Only draft profiles can be validated")
    errors = validate_profile_data(profile.species, json.loads(profile.thresholds))
    if profile.effective_until and profile.effective_until <= profile.effective_from:
        errors.append("effective_until must be after effective_from")
    if errors:
        return {"valid": False, "errors": errors}
    profile.status = "validated"
    db.commit()
    return {"valid": True, "errors": [], "profile": _profile_out(profile)}


@router.post("/profiles/{profile_id}/activate")
def activate_profile(profile_id: int, db: Session = Depends(get_db), admin: User = Depends(require_admin),
                     org_id: int = Depends(active_organization_id)):
    profile = db.scalar(select(PondRiskProfile).where(PondRiskProfile.id == profile_id,
        PondRiskProfile.organization_id == org_id))
    if profile is None:
        raise HTTPException(404, "Risk profile not found")
    if profile.status != "validated":
        raise HTTPException(409, "Profile must pass validation before activation")
    rows = db.scalars(select(PondRiskProfile).where(PondRiskProfile.organization_id == org_id,
        PondRiskProfile.farm_id == profile.farm_id, PondRiskProfile.pond_id == profile.pond_id,
        PondRiskProfile.species == profile.species, PondRiskProfile.life_stage == profile.life_stage,
        PondRiskProfile.status == "active")).all()
    for prior in rows:
        prior.status = "retired"
    profile.status = "active"
    profile.approved_by_user_id = admin.id
    profile.approved_at = datetime.now(timezone.utc)
    db.commit()
    return _profile_out(profile)


@router.get("/ponds/{pond_id}/summary")
def summary(pond_id: int, db: Session = Depends(get_db), _: User = Depends(current_user),
            org_id: int = Depends(active_organization_id)):
    _pond(db, org_id, pond_id)
    assessment = _latest(db, org_id, pond_id)
    if assessment is None:
        return {"pond_id": pond_id, "status": "not_assessed"}
    return _assessment_out(assessment)


@router.post("/ponds/{pond_id}/reassess", status_code=202)
def request_reassessment(pond_id: int, db: Session = Depends(get_db), _: User = Depends(require_admin),
                         org_id: int = Depends(active_organization_id)):
    _pond(db, org_id, pond_id)
    job = enqueue(db, org_id, pond_id)
    db.commit()
    return {"job_id": str(job.id) if job else None, "status": job.status if job else "already_pending"}


@router.get("/ponds/{pond_id}/assessments")
def assessments(pond_id: int, db: Session = Depends(get_db), _: User = Depends(current_user),
                org_id: int = Depends(active_organization_id), limit: int = Query(50, ge=1, le=500),
                offset: int = Query(0, ge=0), since: datetime | None = None, until: datetime | None = None):
    _pond(db, org_id, pond_id)
    if since and until and since > until:
        raise HTTPException(422, "since must not be after until")
    query = select(PondRiskAssessment).where(PondRiskAssessment.organization_id == org_id,
        PondRiskAssessment.pond_id == pond_id)
    if since:
        query = query.where(PondRiskAssessment.evaluated_at >= since)
    if until:
        query = query.where(PondRiskAssessment.evaluated_at <= until)
    rows = db.scalars(query.order_by(PondRiskAssessment.evaluated_at.desc())
        .offset(offset).limit(limit)).all()
    return {"items": [_assessment_out(a) for a in rows], "limit": limit, "offset": offset}


@router.get("/ponds/{pond_id}/assessments/{assessment_id}")
def assessment_detail(pond_id: int, assessment_id: int, db: Session = Depends(get_db),
                      _: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    _pond(db, org_id, pond_id)
    a = db.scalar(select(PondRiskAssessment).where(PondRiskAssessment.id == assessment_id,
        PondRiskAssessment.organization_id == org_id, PondRiskAssessment.pond_id == pond_id))
    if a is None:
        raise HTTPException(404, "Assessment not found")
    factors = db.scalars(select(PondRiskFactor).where(PondRiskFactor.assessment_id == a.id)
                         .order_by(PondRiskFactor.id)).all()
    recs = db.scalars(select(PondRiskRecommendation).where(PondRiskRecommendation.assessment_id == a.id)
                      .order_by(PondRiskRecommendation.id)).all()
    return {**_assessment_out(a), "factors": [{"id": f.id, "type": f.factor_type,
        "parameter": f.parameter, "observed_value": f.observed_value, "unit": f.unit,
        "source_timestamp": f.source_timestamp, "forecast_horizon_hours": f.forecast_horizon_hours,
        "forecast_lower": f.forecast_lower, "forecast_upper": f.forecast_upper,
        "sensor_status": f.sensor_status, "severity_contribution": f.severity_contribution,
        "evidence_quality": f.evidence_quality, "explanation": f.explanation,
        "evidence": json.loads(f.evidence)} for f in factors],
        "recommendations": [{"id": r.id, "code": r.code, "priority": r.priority,
        "applicability": r.applicability, "confidence": r.confidence, "reason": r.reason,
        "suggested_action": r.suggested_action, "evidence": json.loads(r.evidence),
        "created_at": r.created_at} for r in recs]}


@router.get("/ponds/{pond_id}/events")
def events(pond_id: int, db: Session = Depends(get_db), _: User = Depends(current_user),
           org_id: int = Depends(active_organization_id), limit: int = Query(100, ge=1, le=500),
           offset: int = Query(0, ge=0), status: str | None = None,
           since: datetime | None = None, until: datetime | None = None):
    _pond(db, org_id, pond_id)
    query = select(PondRiskEvent).where(PondRiskEvent.organization_id == org_id, PondRiskEvent.pond_id == pond_id)
    if status:
        if status not in {"active", "resolved"}:
            raise HTTPException(422, "status must be active or resolved")
        query = query.where(PondRiskEvent.status == status)
    if since and until and since > until:
        raise HTTPException(422, "since must not be after until")
    if since:
        query = query.where(PondRiskEvent.first_observed_at >= since)
    if until:
        query = query.where(PondRiskEvent.first_observed_at <= until)
    rows = db.scalars(query.order_by(PondRiskEvent.first_observed_at.desc()).offset(offset).limit(limit)).all()
    return {"items": [{"id": e.id, "event_type": e.event_type, "severity": e.severity,
        "status": e.status, "alert_id": e.alert_id, "first_observed_at": e.first_observed_at,
        "last_observed_at": e.last_observed_at, "resolved_at": e.resolved_at,
        "evidence": json.loads(e.evidence)} for e in rows], "limit": limit, "offset": offset}


@router.get("/ponds/{pond_id}/recommendations")
def recommendations(pond_id: int, db: Session = Depends(get_db), _: User = Depends(current_user),
                    org_id: int = Depends(active_organization_id), limit: int = Query(100, ge=1, le=500),
                    offset: int = Query(0, ge=0), since: datetime | None = None,
                    until: datetime | None = None):
    _pond(db, org_id, pond_id)
    query = select(PondRiskRecommendation, PondRiskAssessment).join(
        PondRiskAssessment, PondRiskRecommendation.assessment_id == PondRiskAssessment.id).where(
        PondRiskAssessment.organization_id == org_id, PondRiskAssessment.pond_id == pond_id)
    if since and until and since > until:
        raise HTTPException(422, "since must not be after until")
    if since:
        query = query.where(PondRiskRecommendation.created_at >= since)
    if until:
        query = query.where(PondRiskRecommendation.created_at <= until)
    rows = db.execute(query.order_by(PondRiskRecommendation.created_at.desc()).offset(offset).limit(limit)).all()
    return {"items": [{"id": r.id, "assessment_id": a.id, "code": r.code, "priority": r.priority,
        "applicability": r.applicability, "confidence": r.confidence, "reason": r.reason,
        "suggested_action": r.suggested_action, "evidence": json.loads(r.evidence), "created_at": r.created_at}
        for r, a in rows], "limit": limit, "offset": offset}


@router.get("/ponds/{pond_id}/factors")
def current_factors(pond_id: int, db: Session = Depends(get_db), _: User = Depends(current_user),
                    org_id: int = Depends(active_organization_id)):
    _pond(db, org_id, pond_id)
    assessment = _latest(db, org_id, pond_id)
    if assessment is None:
        return {"pond_id": pond_id, "assessment_id": None, "items": []}
    return assessment_detail(pond_id, assessment.id, db, _, org_id)["factors"]


@router.get("/ponds/{pond_id}/forecast-risk")
def forecast_risk(pond_id: int, db: Session = Depends(get_db), _: User = Depends(current_user),
                  org_id: int = Depends(active_organization_id), parameter: str | None = None,
                  horizon_hours: int | None = Query(None, ge=1, le=24)):
    if parameter is not None and parameter not in PARAMETERS:
        raise HTTPException(422, "unsupported risk parameter")
    if horizon_hours is not None and horizon_hours not in {1, 6, 24}:
        raise HTTPException(422, "horizon_hours must be 1, 6, or 24")
    _pond(db, org_id, pond_id)
    assessment = _latest(db, org_id, pond_id)
    if assessment is None:
        return {"pond_id": pond_id, "forecast_risk": "unknown", "items": []}
    query = select(PondRiskFactor).where(PondRiskFactor.assessment_id == assessment.id,
        PondRiskFactor.factor_type.in_(["forecast_interval", "forecast_availability"]))
    if parameter:
        query = query.where(PondRiskFactor.parameter == parameter)
    if horizon_hours:
        query = query.where(PondRiskFactor.forecast_horizon_hours == horizon_hours)
    rows = db.scalars(query.order_by(PondRiskFactor.forecast_horizon_hours, PondRiskFactor.parameter)).all()
    return {"pond_id": pond_id, "assessment_id": assessment.id, "forecast_risk": assessment.forecast_risk,
        "items": [{"parameter": r.parameter, "horizon_hours": r.forecast_horizon_hours,
                   "lower_bound": r.forecast_lower, "upper_bound": r.forecast_upper,
                   "classification": r.severity_contribution, "evidence_quality": r.evidence_quality,
                   "explanation": r.explanation, "evidence": json.loads(r.evidence)} for r in rows]}
