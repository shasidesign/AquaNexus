from __future__ import annotations

import json
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import active_organization_id, current_context, current_user, require_admin
from ..models import Farm, ForecastModel, ForecastRecord, ForecastTrainingJob, Pond, User
from ..schemas import (
    ForecastModelOut, ForecastModelPage, ForecastOut, ForecastPage, ForecastTrainingJobOut,
)
from ..services.audit import audit
from ..services.forecasting import enqueue_training_job

router = APIRouter(prefix="/forecasts", tags=["forecasts"])
SUPPORTED_HORIZONS = {1, 6, 24}


def _validate_horizon(horizon_hours: int | None) -> None:
    if horizon_hours is not None and horizon_hours not in SUPPORTED_HORIZONS:
        raise HTTPException(422, "horizon_hours must be one of 1, 6, or 24")


def _pond(db: Session, organization_id: int, pond_id: int) -> Pond:
    pond = db.scalar(select(Pond).join(Farm, Pond.farm_id == Farm.id).where(
        Pond.id == pond_id, Farm.organization_id == organization_id))
    if pond is None:
        raise HTTPException(404, "Pond not found")
    return pond


def _forecast_out(record: ForecastRecord) -> ForecastOut:
    return ForecastOut(
        id=record.id, organization_id=record.organization_id, pond_id=record.pond_id,
        model_id=record.model_id, parameter=record.parameter, horizon_hours=record.horizon_hours,
        forecast_origin=record.forecast_origin, target_timestamp=record.target_timestamp,
        predicted_value=record.predicted_value, lower_bound=record.lower_bound,
        upper_bound=record.upper_bound, interval_level=record.interval_level,
        calibration_sample_count=record.calibration_sample_count, method=record.method,
        quality_status=record.quality_status, quality_evidence=json.loads(record.quality_evidence or "{}"),
        data_watermark=record.data_watermark, model_version=record.model_version,
        feature_version=record.feature_version, generated_at=record.generated_at,
    )


def _model_out(model: ForecastModel) -> ForecastModelOut:
    return ForecastModelOut(
        id=model.id, pond_id=model.pond_id, parameter=model.parameter,
        horizon_hours=model.horizon_hours, revision=model.revision, algorithm=model.algorithm,
        model_version=model.model_version, feature_version=model.feature_version,
        training_start=model.training_start, training_end=model.training_end,
        training_sample_count=model.training_sample_count,
        validation_metrics=json.loads(model.validation_metrics or "{}"),
        test_metrics=json.loads(model.test_metrics or "{}"),
        interval_calibration=json.loads(model.interval_calibration or "{}"),
        selection_status=model.selection_status, status=model.status,
        artifact_checksum=model.artifact_checksum, trained_at=model.trained_at,
        promoted_at=model.promoted_at, promotion_reason=model.promotion_reason,
    )


def _event_query(organization_id, pond_id, parameter, horizon, since, until):
    query = select(ForecastRecord).where(
        ForecastRecord.organization_id == organization_id, ForecastRecord.pond_id == pond_id)
    if parameter:
        query = query.where(ForecastRecord.parameter == parameter)
    if horizon:
        query = query.where(ForecastRecord.horizon_hours == horizon)
    if since:
        query = query.where(ForecastRecord.forecast_origin >= since)
    if until:
        query = query.where(ForecastRecord.forecast_origin <= until)
    return query


@router.get("/ponds/{pond_id}/latest", response_model=ForecastPage)
def latest_forecasts(pond_id: int,
                     parameter: str | None = Query(default=None, pattern="^(dissolved_oxygen|ph|temperature|ammonia)$"),
                     horizon_hours: int | None = Query(default=None),
                     limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=100000),
                     db: Session = Depends(get_db), _: User = Depends(current_user),
                     organization_id: int = Depends(active_organization_id)):
    _pond(db, organization_id, pond_id)
    _validate_horizon(horizon_hours)
    grouped = select(
        ForecastRecord.parameter.label("parameter"), ForecastRecord.horizon_hours.label("horizon"),
        func.max(ForecastRecord.forecast_origin).label("origin"),
    ).where(ForecastRecord.organization_id == organization_id, ForecastRecord.pond_id == pond_id)
    if parameter:
        grouped = grouped.where(ForecastRecord.parameter == parameter)
    if horizon_hours:
        grouped = grouped.where(ForecastRecord.horizon_hours == horizon_hours)
    grouped = grouped.group_by(ForecastRecord.parameter, ForecastRecord.horizon_hours).subquery()
    query = select(ForecastRecord).join(grouped, (ForecastRecord.parameter == grouped.c.parameter)
        & (ForecastRecord.horizon_hours == grouped.c.horizon)
        & (ForecastRecord.forecast_origin == grouped.c.origin)).where(
            ForecastRecord.organization_id == organization_id, ForecastRecord.pond_id == pond_id)
    total = db.scalar(select(func.count()).select_from(grouped)) or 0
    items = db.scalars(query.order_by(ForecastRecord.parameter, ForecastRecord.horizon_hours)
        .limit(limit).offset(offset)).all()
    return ForecastPage(items=[_forecast_out(record) for record in items], limit=limit, offset=offset, total=total)


@router.get("/ponds/{pond_id}/history", response_model=ForecastPage)
def forecast_history(pond_id: int,
                     parameter: str | None = Query(default=None, pattern="^(dissolved_oxygen|ph|temperature|ammonia)$"),
                     horizon_hours: int | None = Query(default=None),
                     since: datetime | None = None, until: datetime | None = None,
                     limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=100000),
                     db: Session = Depends(get_db), _: User = Depends(current_user),
                     organization_id: int = Depends(active_organization_id)):
    _pond(db, organization_id, pond_id)
    _validate_horizon(horizon_hours)
    if since and until and since > until:
        raise HTTPException(422, "since must be earlier than until")
    query = _event_query(organization_id, pond_id, parameter, horizon_hours, since, until)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    items = db.scalars(query.order_by(ForecastRecord.forecast_origin.desc(), ForecastRecord.parameter,
        ForecastRecord.horizon_hours).limit(limit).offset(offset)).all()
    return ForecastPage(items=[_forecast_out(record) for record in items], limit=limit, offset=offset, total=total)


@router.get("/ponds/{pond_id}/models", response_model=ForecastModelPage)
def forecast_models(pond_id: int,
                    parameter: str | None = Query(default=None, pattern="^(dissolved_oxygen|ph|temperature|ammonia)$"),
                    horizon_hours: int | None = Query(default=None),
                    limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=100000),
                    db: Session = Depends(get_db), _: User = Depends(current_user),
                    organization_id: int = Depends(active_organization_id)):
    _pond(db, organization_id, pond_id)
    _validate_horizon(horizon_hours)
    query = select(ForecastModel).where(ForecastModel.organization_id == organization_id,
                                        ForecastModel.pond_id == pond_id)
    if parameter:
        query = query.where(ForecastModel.parameter == parameter)
    if horizon_hours:
        query = query.where(ForecastModel.horizon_hours == horizon_hours)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    items = db.scalars(query.order_by(ForecastModel.trained_at.desc(), ForecastModel.parameter,
        ForecastModel.horizon_hours).limit(limit).offset(offset)).all()
    return ForecastModelPage(items=[_model_out(model) for model in items], limit=limit, offset=offset, total=total)


@router.get("/ponds/{pond_id}/metrics")
def forecast_metrics(pond_id: int,
                     db: Session = Depends(get_db), _: User = Depends(current_user),
                     organization_id: int = Depends(active_organization_id)):
    _pond(db, organization_id, pond_id)
    models = db.scalars(select(ForecastModel).where(
        ForecastModel.organization_id == organization_id, ForecastModel.pond_id == pond_id
    ).order_by(ForecastModel.trained_at.desc()).limit(500)).all()
    latest = {}
    for model in models:
        latest.setdefault((model.parameter, model.horizon_hours), model)
    return [{"parameter": parameter, "horizon_hours": horizon,
             "status": model.selection_status, "model_status": model.status,
             "algorithm": model.algorithm, "validation_metrics": json.loads(model.validation_metrics or "{}"),
             "test_metrics": json.loads(model.test_metrics or "{}"),
             "interval_calibration": json.loads(model.interval_calibration or "{}")}
            for (parameter, horizon), model in sorted(latest.items())]


@router.post("/ponds/{pond_id}/retrain", response_model=ForecastTrainingJobOut, status_code=202)
def request_retraining(pond_id: int, db: Session = Depends(get_db), ctx=Depends(current_context),
                      admin: User = Depends(require_admin), organization_id: int = Depends(active_organization_id)):
    _pond(db, organization_id, pond_id)
    job = enqueue_training_job(db, organization_id, pond_id, admin.id)
    audit(db, ctx.user, "forecast.retrain.request", f"pond={pond_id};job={job.id}", organization_id)
    db.commit()
    return job


@router.get("/jobs/{job_id}", response_model=ForecastTrainingJobOut)
def training_job_status(job_id: UUID, db: Session = Depends(get_db), _: User = Depends(current_user),
                        organization_id: int = Depends(active_organization_id)):
    job = db.scalar(select(ForecastTrainingJob).where(
        ForecastTrainingJob.id == job_id, ForecastTrainingJob.organization_id == organization_id))
    if job is None:
        raise HTTPException(404, "Forecast training job not found")
    return job
