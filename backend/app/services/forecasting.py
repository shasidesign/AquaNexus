"""Tenant-scoped historical extraction, model lifecycle, and forecast persistence."""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import tempfile
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pandas as pd
from sqlalchemy import func, select, update, or_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from aquasentinel_ml.config import VALID_RANGE
from aquasentinel_ml.forecasting import (
    DEFAULT_HORIZONS_HOURS, PARAMETER_COLUMNS, build_forecast_dataset,
    infer_sampling_interval, latest_feature_row, predict_artifact, predict_values,
    preprocess_history, seasonal_naive_value, train_qualify,
)

from ..config import get_settings
from ..models import (
    Device, Farm, ForecastModel, ForecastRecord, ForecastTrainingJob, Pond, Reading,
    SensorChannel, SensorHealthEvent, SensorHealthState,
)

log = logging.getLogger("aquasentinel.forecasting")
FAULT_EVENTS = {"stuck_reading", "invalid_range", "calibration_failed", "calibration_drift",
                "excessive_noise", "rate_of_change", "missing_measurement", "reading_not_received",
                "stale_readings", "stale_valid_measurement", "calibration_due", "calibration_overdue"}
PHYSICAL_FAULTS = {"stuck_reading", "invalid_range", "calibration_failed", "calibration_drift",
                   "excessive_noise", "rate_of_change"}
CALIBRATION_FAULTS = {"calibration_due", "calibration_overdue", "calibration_failed", "calibration_drift"}


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _lock_pond(db: Session, pond_id: int) -> None:
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        db.execute(select(Pond.id).where(Pond.id == pond_id).with_for_update()).scalar_one()
    elif dialect == "sqlite":
        db.execute(update(Pond).where(Pond.id == pond_id).values(id=Pond.id))
    else:
        raise RuntimeError(f"Forecast model coordination is unsupported for {dialect}")


def _artifact_root(root: str | Path | None = None) -> Path:
    configured = Path(root or get_settings().forecast_artifact_dir).expanduser()
    directory = configured.resolve()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        directory.chmod(0o700)
    except OSError:
        log.warning("Could not enforce forecast artifact directory permissions")
    return directory


def _artifact_path(model_id: UUID, root: str | Path | None = None) -> Path:
    return _artifact_root(root) / f"{model_id}.json"


def write_artifact(model_id: UUID, artifact: dict, root: str | Path | None = None) -> tuple[str, str]:
    """Write JSON-only model data with an atomic replace and restrictive mode."""
    content = json.dumps(artifact, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    digest = hashlib.sha256(content).hexdigest()
    destination = _artifact_path(model_id, root)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{model_id}.", suffix=".tmp", dir=destination.parent)
    try:
        os.chmod(temporary_name, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, destination)
        try:
            destination.chmod(0o600)
        except OSError:
            log.warning("Could not enforce forecast artifact file permissions")
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)
    return str(model_id), digest


def read_artifact(model: ForecastModel, root: str | Path | None = None) -> dict:
    if not model.artifact_ref or model.artifact_ref != str(model.id) or not model.artifact_checksum:
        raise ValueError("forecast artifact reference is invalid")
    path = _artifact_path(model.id, root)
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != model.artifact_checksum:
        raise ValueError("forecast artifact integrity check failed")
    artifact = json.loads(content)
    if (not isinstance(artifact, dict) or artifact.get("algorithm") != model.algorithm
            or artifact.get("model_version") != model.model_version
            or artifact.get("feature_version") != model.feature_version
            or artifact.get("horizon_hours") != model.horizon_hours):
        raise ValueError("forecast artifact metadata does not match the registry")
    return artifact


def _scoped_pond(db: Session, organization_id: int, pond_id: int) -> Pond | None:
    return db.scalar(select(Pond).join(Farm, Pond.farm_id == Farm.id).where(
        Pond.id == pond_id, Farm.organization_id == organization_id))


def extract_parameter_history(db: Session, organization_id: int, pond_id: int, parameter: str,
                              *, now: datetime | None = None) -> dict:
    """Extract bounded, tenant-scoped readings and sensor-health evidence."""
    if parameter not in PARAMETER_COLUMNS:
        raise ValueError(f"unsupported forecast parameter: {parameter}")
    pond = _scoped_pond(db, organization_id, pond_id)
    if pond is None:
        raise LookupError("Pond not found")
    now = _utc(now or datetime.now(timezone.utc))
    settings = get_settings()
    since = now - timedelta(days=settings.forecast_history_days)
    column = getattr(Reading, PARAMETER_COLUMNS[parameter])
    rows = db.execute(select(Reading.ts, column, Reading.quality).where(
        Reading.pond_id == pond.id, Reading.ts >= since, Reading.ts <= now
    ).order_by(Reading.ts.desc()).limit(settings.forecast_history_max_rows)).all()
    rows = list(reversed(rows))
    raw = pd.DataFrame({"timestamp": [row[0] for row in rows], PARAMETER_COLUMNS[parameter]: [row[1] for row in rows],
                        "quality": [row[2] for row in rows]})

    channels = db.scalars(select(SensorChannel).join(Device, SensorChannel.device_id == Device.id).where(
        Device.organization_id == organization_id, Device.pond_id == pond.id,
        SensorChannel.parameter == parameter).order_by(SensorChannel.created_at.desc())).all()
    channel = next((candidate for candidate in channels if candidate.status != "retired"), channels[0] if channels else None)
    channel_ids = [candidate.id for candidate in channels]
    states = db.scalars(select(SensorHealthState).where(
        SensorHealthState.sensor_id.in_(channel_ids))).all() if channel_ids else []
    states_by_channel = {state.sensor_id: state for state in states}
    state = states_by_channel.get(channel.id) if channel else None
    events = db.scalars(select(SensorHealthEvent).where(
        SensorHealthEvent.organization_id == organization_id,
        SensorHealthEvent.pond_id == pond.id,
        SensorHealthEvent.sensor_id.in_(channel_ids) if channel_ids else False,
        SensorHealthEvent.fault_type.in_(FAULT_EVENTS),
        SensorHealthEvent.first_detected_at <= now,
    ).order_by(SensorHealthEvent.first_detected_at)).all() if channel else []
    exclusions = [(event.first_detected_at, event.resolved_at or event.last_observed_at) for event in events]
    clean, quality = preprocess_history(raw, parameter, excluded_intervals=exclusions)
    active_faults = {event.fault_type for event in events if event.status == "active"}
    state_status = state.status if state else "unknown"
    calibration_status = channel.calibration_status if channel else "unknown"
    blocked = any(candidate.status in {"maintenance", "retired"}
                  or candidate.calibration_status in {"due", "overdue", "failed"}
                  for candidate in channels)
    blocked |= any(health.status in {"degraded", "fault_suspected", "maintenance", "retired"}
                   for health in states)
    blocked |= bool(active_faults & PHYSICAL_FAULTS)
    cadence = infer_sampling_interval(clean["timestamp"], default_seconds=(channel.expected_sampling_interval_seconds if channel else None))
    latest_raw = _utc(raw["timestamp"].max().to_pydatetime()) if len(raw) else None
    latest_valid = _utc(clean["timestamp"].max().to_pydatetime()) if len(clean) else None
    stale_seconds = (channel.stale_threshold_seconds + channel.stale_grace_seconds) if channel else max((cadence or 900) * 2, 1800)
    stale = latest_valid is not None and (now - latest_valid).total_seconds() > stale_seconds
    stale |= bool(active_faults & {"stale_readings", "stale_valid_measurement", "reading_not_received"})
    blocked |= bool(active_faults & CALIBRATION_FAULTS)
    return {
        "pond": pond, "raw": raw, "clean": clean, "quality": quality, "cadence_seconds": cadence,
        "channel": channel, "sensor_state": state_status, "active_faults": sorted(active_faults),
        "calibration_status": calibration_status,
        "channel_count": len(channels),
        "channel_statuses": sorted({candidate.status for candidate in channels}),
        "channel_calibration_statuses": sorted({candidate.calibration_status for candidate in channels}),
        "sensor_blocked": bool(blocked), "stale": stale, "latest_raw": latest_raw,
        "latest_valid": latest_valid, "watermark": latest_raw,
        "excluded_fault_intervals": len(exclusions),
    }


def _store_result(db: Session, pond: Pond, organization_id: int, parameter: str, horizon: int,
                  history: dict, result: dict, artifact_root: str | Path | None = None) -> ForecastModel:
    _lock_pond(db, pond.id)
    max_revision = db.scalar(select(func.max(ForecastModel.revision)).where(
        ForecastModel.pond_id == pond.id, ForecastModel.parameter == parameter,
        ForecastModel.horizon_hours == horizon)) or 0
    model_id = uuid4()
    artifact = result.get("artifact")
    artifact_ref = checksum = None
    if artifact:
        artifact["horizon_hours"] = horizon
        artifact_ref, checksum = write_artifact(model_id, artifact, artifact_root)
    promotable = result["status"] in {"qualified", "baseline"} and artifact is not None
    if promotable:
        current = db.scalars(select(ForecastModel).where(
            ForecastModel.pond_id == pond.id, ForecastModel.parameter == parameter,
            ForecastModel.horizon_hours == horizon, ForecastModel.status == "active").with_for_update()).all()
        for old in current:
            old.status = "retired"
    clean = history["clean"]
    start = _utc(clean["timestamp"].iloc[0].to_pydatetime()) if len(clean) else datetime.now(timezone.utc)
    end = _utc(clean["timestamp"].iloc[-1].to_pydatetime()) if len(clean) else start
    new_model = ForecastModel(
        id=model_id, organization_id=organization_id, pond_id=pond.id, parameter=parameter,
        horizon_hours=horizon, revision=max_revision + 1,
        algorithm=artifact.get("algorithm", "persistence") if artifact else "persistence",
        model_version=artifact.get("model_version", "untrained") if artifact else "untrained",
        feature_version=artifact.get("feature_version", "aqn-water-features-v2") if artifact else "aqn-water-features-v2",
        training_start=start, training_end=end, training_sample_count=int(result.get("training_sample_count", result.get("sample_count", 0))),
        validation_metrics=json.dumps(result.get("validation_metrics", {}), sort_keys=True, separators=(",", ":"), allow_nan=False),
        test_metrics=json.dumps(result.get("test_metrics", {}), sort_keys=True, separators=(",", ":"), allow_nan=False),
        interval_calibration=json.dumps(result.get("interval", {}), sort_keys=True, separators=(",", ":"), allow_nan=False),
        selection_status=result["status"], status="active" if promotable else "failed",
        artifact_ref=artifact_ref, artifact_checksum=checksum,
        promoted_at=datetime.now(timezone.utc) if promotable else None,
        promotion_reason=("Ridge met configured rolling-origin improvement" if result["status"] == "qualified"
                         else "Persistence/seasonal baseline selected by rolling-origin results") if promotable else result.get("reason"),
    )
    db.add(new_model)
    db.commit()
    db.refresh(new_model)
    return new_model


def train_pond_forecasts(db: Session, organization_id: int, pond_id: int,
                         artifact_root: str | Path | None = None, now: datetime | None = None) -> dict:
    pond = _scoped_pond(db, organization_id, pond_id)
    if pond is None:
        raise LookupError("Pond not found")
    settings = get_settings()
    now = _utc(now or datetime.now(timezone.utc))
    completed = {}
    for parameter in PARAMETER_COLUMNS:
        history = extract_parameter_history(db, organization_id, pond_id, parameter, now=now)
        for horizon in settings.forecast_horizons_hours:
            dataset = build_forecast_dataset(history["clean"], horizon, cadence_seconds=history["cadence_seconds"])
            if history["sensor_blocked"]:
                result = {"status": "validation_failed", "reason": "sensor_health_blocks_training",
                          "sample_count": 0, "training_sample_count": 0, "algorithm": None,
                          "validation_metrics": {}, "test_metrics": {}, "interval": {"level": settings.forecast_interval_level, "calibration_samples": 0, "radius": None, "coverage": None}}
            elif dataset is None:
                result = {"status": "insufficient_data", "reason": "unsupported_horizon_or_insufficient_history",
                          "sample_count": 0, "training_sample_count": 0, "algorithm": None,
                          "validation_metrics": {}, "test_metrics": {}, "interval": {"level": settings.forecast_interval_level, "calibration_samples": 0, "radius": None, "coverage": None}}
            else:
                result = train_qualify(dataset, min_samples=settings.forecast_min_samples,
                    min_improvement=settings.forecast_min_ridge_improvement,
                    interval_level=settings.forecast_interval_level)
            model = _store_result(db, pond, organization_id, parameter, horizon, history, result, artifact_root)
            completed[f"{parameter}:{horizon}"] = {
                "model_id": str(model.id), "status": model.status,
                "selection_status": model.selection_status, "algorithm": model.algorithm,
            }
    return {"pond_id": pond.id, "models": completed}


def _insert_forecast(db: Session, values: dict) -> None:
    dialect = db.get_bind().dialect.name
    insert = pg_insert if dialect == "postgresql" else sqlite_insert if dialect == "sqlite" else None
    if insert is None:
        raise RuntimeError(f"Forecast upsert is unsupported for {dialect}")
    key = [ForecastRecord.organization_id, ForecastRecord.pond_id, ForecastRecord.parameter,
           ForecastRecord.horizon_hours, ForecastRecord.forecast_origin, ForecastRecord.target_timestamp]
    base = insert(ForecastRecord).values(**values)
    immutable = {"id", "organization_id", "pond_id", "parameter", "horizon_hours", "forecast_origin", "target_timestamp"}
    update_fields = {field: getattr(base.excluded, field) for field in values if field not in immutable}
    db.execute(base.on_conflict_do_update(index_elements=key, set_=update_fields))


def _latest_model(db: Session, organization_id: int, pond_id: int, parameter: str, horizon: int):
    return db.scalar(select(ForecastModel).where(
        ForecastModel.organization_id == organization_id, ForecastModel.pond_id == pond_id,
        ForecastModel.parameter == parameter, ForecastModel.horizon_hours == horizon,
        ForecastModel.status == "active"))


def _latest_failed_status(db: Session, pond_id: int, parameter: str, horizon: int) -> str | None:
    model = db.scalar(select(ForecastModel).where(
        ForecastModel.pond_id == pond_id, ForecastModel.parameter == parameter,
        ForecastModel.horizon_hours == horizon).order_by(ForecastModel.revision.desc()).limit(1))
    if model is None:
        return None
    if model.selection_status == "validation_failed":
        return "validation_failed"
    return "insufficient_data"


def _forecast_origin(history: dict, now: datetime) -> datetime:
    if history["latest_valid"] is not None:
        return history["latest_valid"]
    cadence = max(history["cadence_seconds"] or 900, 60)
    seconds = int(_utc(now).timestamp())
    return datetime.fromtimestamp(seconds - seconds % int(cadence), timezone.utc)


def generate_pond_forecasts(db: Session, organization_id: int, pond_id: int,
                            artifact_root: str | Path | None = None,
                            now: datetime | None = None) -> int:
    pond = _scoped_pond(db, organization_id, pond_id)
    if pond is None:
        raise LookupError("Pond not found")
    settings = get_settings()
    now = _utc(now or datetime.now(timezone.utc))
    created = 0
    histories = {}
    for parameter in PARAMETER_COLUMNS:
        history = extract_parameter_history(db, organization_id, pond_id, parameter, now=now)
        histories[parameter] = history
        clean = history["clean"]
        cadence = history["cadence_seconds"]
        span_seconds = ((clean["timestamp"].iloc[-1] - clean["timestamp"].iloc[0]).total_seconds()
                        if len(clean) > 1 else 0)
        expected = (span_seconds / cadence + 1) if cadence else max(len(clean), 1)
        time_coverage = min(1.0, len(clean) / max(expected, 1.0))
        for horizon in settings.forecast_horizons_hours:
            model = _latest_model(db, organization_id, pond_id, parameter, horizon)
            origin = _forecast_origin(history, now)
            target = origin + timedelta(hours=horizon)
            values = {
                "id": uuid4(), "organization_id": organization_id, "pond_id": pond_id,
                "model_id": model.id if model else None, "parameter": parameter,
                "horizon_hours": horizon, "forecast_origin": origin, "target_timestamp": target,
                "predicted_value": None, "lower_bound": None, "upper_bound": None,
                "interval_level": None, "calibration_sample_count": 0,
                "method": model.algorithm if model else "unavailable",
                "quality_status": "insufficient_data", "quality_evidence": "{}",
                "data_watermark": history["watermark"],
                "model_version": model.model_version if model else None,
                "feature_version": model.feature_version if model else None,
                "generated_at": now,
            }
            evidence = {
                "source_rows": history["quality"]["source_rows"],
                "valid_rows": history["quality"]["valid_rows"],
                "invalid_or_missing_rows": history["quality"]["invalid_or_missing_rows"],
                "duplicate_rows": history["quality"]["duplicate_rows"],
                "excluded_fault_interval_rows": history["quality"]["excluded_fault_interval_rows"],
                "excluded_fault_intervals": history["excluded_fault_intervals"],
                "sampling_interval_seconds": cadence,
                "temporal_coverage": round(time_coverage, 4),
                "sensor_health_status": history["sensor_state"],
                "sensor_calibration_status": history["calibration_status"],
                "sensor_channel_count": history["channel_count"],
                "sensor_channel_statuses": history["channel_statuses"],
                "sensor_calibration_statuses": history["channel_calibration_statuses"],
                "active_sensor_faults": history["active_faults"],
                "out_of_domain": False,
            }
            if history["sensor_blocked"]:
                values["quality_status"] = "sensor_unhealthy"
                evidence["reason"] = "sensor channel is fault-suspected, under maintenance, retired, outside calibration, or has an active physical fault"
            elif history["stale"]:
                values["quality_status"] = "stale_data"
                evidence["reason"] = "last valid observation exceeds the configured freshness threshold"
            elif history["sensor_state"] == "degraded":
                values["quality_status"] = "sensor_unhealthy"
                evidence["reason"] = "sensor-health state is degraded"
            elif model is None:
                values["quality_status"] = _latest_failed_status(db, pond_id, parameter, horizon) or "insufficient_data"
                evidence["reason"] = "no active model is available"
            elif len(clean) < 4 or cadence is None:
                values["quality_status"] = "insufficient_data"
                evidence["reason"] = "not enough recent valid observations to construct causal features"
            elif horizon * 3600 < 2 * cadence:
                values["quality_status"] = "insufficient_data"
                evidence["reason"] = "forecast horizon is too short for the observed sampling cadence"
            elif time_coverage < 0.5:
                values["quality_status"] = "validation_failed"
                evidence["reason"] = "valid observation coverage is below 50 percent of the inferred cadence"
            else:
                try:
                    artifact = read_artifact(model, artifact_root)
                    feature = latest_feature_row(clean, cadence)
                    last_value = float(clean["value"].iloc[-1])
                    if model.algorithm == "seasonal_naive":
                        seasonal_value = seasonal_naive_value(clean, target, cadence)
                        if seasonal_value is None:
                            seasonal_value = last_value
                            values["method"] = "persistence_fallback"
                            values["quality_status"] = "baseline_forecast"
                            evidence["seasonal_baseline_fallback"] = True
                        prediction = float(predict_values(artifact, feature, last_value,
                                                          seasonal_value=seasonal_value)[0])
                    else:
                        prediction = float(predict_values(artifact, feature, last_value)[0])
                    interval = artifact.get("calibration_radius")
                    interval_coverage = json.loads(model.test_metrics or "{}").get("interval_coverage")
                    values.update({"predicted_value": prediction,
                        "lower_bound": prediction - interval if interval is not None else None,
                        "upper_bound": prediction + interval if interval is not None else None,
                        "interval_level": artifact.get("interval_level"),
                        "calibration_sample_count": int(artifact.get("calibration_samples", 0)),
                        "quality_status": "validation_failed"
                            if interval_coverage is None or interval_coverage < settings.forecast_min_interval_coverage
                            else values["quality_status"] if values["quality_status"] == "baseline_forecast"
                            else "model_forecast" if model.algorithm == "ridge" else "baseline_forecast"})
                    low, high = VALID_RANGE[PARAMETER_COLUMNS[parameter]]
                    evidence["out_of_domain"] = not low <= prediction <= high
                    evidence["supported_measurement_range"] = [low, high]
                    evidence["interval_coverage"] = interval_coverage
                    evidence["minimum_training_samples"] = settings.forecast_min_samples
                    evidence["minimum_interval_coverage"] = settings.forecast_min_interval_coverage
                    if interval_coverage is None or interval_coverage < settings.forecast_min_interval_coverage:
                        evidence["reason"] = "held-out prediction-interval coverage is below the configured minimum"
                except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
                    values["quality_status"] = "validation_failed"
                    values["predicted_value"] = values["lower_bound"] = values["upper_bound"] = None
                    values["interval_level"] = None
                    values["calibration_sample_count"] = 0
                    evidence["reason"] = "model artifact could not be verified or evaluated"
                    log.warning("Forecast artifact validation failed (model_id=%s)", model.id)
            values["quality_evidence"] = json.dumps(evidence, sort_keys=True, separators=(",", ":"), allow_nan=False)
            _insert_forecast(db, values)
            created += 1
    db.commit()
    return created


def enqueue_training_job(db: Session, organization_id: int, pond_id: int,
                        requested_by_user_id: int | None = None) -> ForecastTrainingJob:
    pond = _scoped_pond(db, organization_id, pond_id)
    if pond is None:
        raise LookupError("Pond not found")
    values = {"id": uuid4(), "organization_id": organization_id, "pond_id": pond_id,
              "requested_by_user_id": requested_by_user_id, "status": "queued",
              "attempt_count": 0, "requested_at": datetime.now(timezone.utc),
              "available_at": datetime.now(timezone.utc)}
    dialect = db.get_bind().dialect.name
    insert = pg_insert if dialect == "postgresql" else sqlite_insert if dialect == "sqlite" else None
    if insert is None:
        raise RuntimeError(f"Forecast job coordination is unsupported for {dialect}")
    db.execute(insert(ForecastTrainingJob).values(**values).on_conflict_do_nothing())
    db.commit()
    job = db.scalar(select(ForecastTrainingJob).where(
        ForecastTrainingJob.pond_id == pond_id,
        ForecastTrainingJob.status.in_(["queued", "running", "retry"]),
    ).order_by(ForecastTrainingJob.requested_at.desc()).limit(1))
    if job is None:
        raise RuntimeError("Forecast training job could not be enqueued")
    return job


def discover_due_training_jobs(limit: int | None = None, now: datetime | None = None) -> int:
    """Schedule ponds that have no registry or whose most recent training is old."""
    from ..db import SessionLocal
    settings = get_settings()
    now = _utc(now or datetime.now(timezone.utc))
    batch = limit or settings.forecast_worker_batch_size * 4
    inserted = 0
    cutoff = now - timedelta(hours=settings.forecast_model_retrain_after_hours)
    latest_training = select(func.max(ForecastModel.trained_at)).where(
        ForecastModel.pond_id == Pond.id).correlate(Pond).scalar_subquery()
    active_job = select(ForecastTrainingJob.id).where(
        ForecastTrainingJob.pond_id == Pond.id,
        ForecastTrainingJob.status.in_(["queued", "running", "retry"]),
    ).exists()
    with SessionLocal() as db:
        ponds = db.execute(select(Pond.id, Farm.organization_id).join(Farm, Pond.farm_id == Farm.id)
            .where(or_(latest_training.is_(None), latest_training <= cutoff), ~active_job)
            .order_by(Pond.id).limit(batch)).all()
    for pond_id, organization_id in ponds:
        with SessionLocal() as db:
            try:
                enqueue_training_job(db, organization_id, pond_id)
                inserted += 1
            except Exception:
                db.rollback()
                log.exception("Forecast training job discovery failed (pond_id=%s)", pond_id)
    return inserted


def claim_training_jobs(limit: int | None = None, now: datetime | None = None) -> list[UUID]:
    from ..db import SessionLocal
    settings = get_settings()
    now = _utc(now or datetime.now(timezone.utc))
    limit = limit or settings.forecast_worker_batch_size
    with SessionLocal() as db:
        # Reclaim work abandoned by a crashed process. The lease is bounded so
        # duplicate workers cannot train the same pond concurrently.
        db.execute(update(ForecastTrainingJob).where(
            ForecastTrainingJob.status == "running", ForecastTrainingJob.lease_until < now
        ).values(status="retry", available_at=now, lease_until=None, error_code="worker_lease_expired"))
        query = select(ForecastTrainingJob).where(
            ForecastTrainingJob.status.in_(["queued", "retry"]), ForecastTrainingJob.available_at <= now
        ).order_by(ForecastTrainingJob.requested_at, ForecastTrainingJob.id).limit(limit)
        if db.get_bind().dialect.name == "postgresql":
            query = query.with_for_update(skip_locked=True)
        jobs = db.scalars(query).all()
        claimed = []
        for job in jobs:
            job.status = "running"
            job.attempt_count += 1
            job.lease_until = now + timedelta(minutes=30)
            job.started_at = job.started_at or now
            job.error_code = None
            claimed.append(job.id)
        db.commit()
        return claimed


def _finish_job(job_id: UUID, *, error: str | None = None) -> None:
    from ..db import SessionLocal
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        job = db.get(ForecastTrainingJob, job_id)
        if job is None:
            return
        if error is None:
            job.status = "succeeded"
            job.finished_at = now
            job.lease_until = None
            job.error_code = None
        elif job.attempt_count < 5:
            job.status = "retry"
            job.available_at = now + timedelta(seconds=min(300, 5 * (2 ** max(job.attempt_count - 1, 0))))
            job.lease_until = None
            job.error_code = error[:80]
        else:
            job.status = "failed"
            job.finished_at = now
            job.lease_until = None
            job.error_code = error[:80]
        db.commit()


def process_training_job(job_id: UUID, artifact_root: str | Path | None = None) -> bool:
    """Process a claimed job; failures are isolated and scheduled for retry."""
    from ..db import SessionLocal
    try:
        with SessionLocal() as db:
            job = db.get(ForecastTrainingJob, job_id)
            if job is None or job.status != "running":
                return False
            organization_id, pond_id = job.organization_id, job.pond_id
            train_pond_forecasts(db, organization_id, pond_id, artifact_root)
        with SessionLocal() as db:
            generate_pond_forecasts(db, organization_id, pond_id, artifact_root)
        _finish_job(job_id)
        return True
    except Exception as exc:
        error_code = type(exc).__name__
        log.warning("Forecast training job failed (job_id=%s, error_type=%s)", job_id, error_code)
        try:
            _finish_job(job_id, error=error_code)
        except Exception:
            log.exception("Forecast job retry scheduling failed (job_id=%s)", job_id)
        return False


def generate_active_forecasts(limit_ponds: int | None = None) -> tuple[int, int]:
    from ..db import SessionLocal
    settings = get_settings()
    limit_ponds = limit_ponds or settings.forecast_worker_batch_size * 4
    active_pairs = select(ForecastModel.organization_id.label("organization_id"),
                          ForecastModel.pond_id.label("pond_id")).where(
        ForecastModel.status == "active").distinct().subquery()
    latest_forecasts = select(ForecastRecord.pond_id.label("pond_id"),
                              func.max(ForecastRecord.generated_at).label("last_generated_at")
    ).group_by(ForecastRecord.pond_id).subquery()
    with SessionLocal() as db:
        ponds = db.execute(select(active_pairs.c.organization_id, active_pairs.c.pond_id)
            .outerjoin(latest_forecasts, latest_forecasts.c.pond_id == active_pairs.c.pond_id)
            .order_by(latest_forecasts.c.last_generated_at.asc().nulls_first(), active_pairs.c.pond_id)
            .limit(limit_ponds)).all()
    succeeded = failures = 0
    for organization_id, pond_id in ponds:
        try:
            with SessionLocal() as db:
                generate_pond_forecasts(db, organization_id, pond_id)
            succeeded += 1
        except Exception as exc:
            log.warning("Forecast generation failed (pond_id=%s, error_type=%s)", pond_id, type(exc).__name__)
            failures += 1
    return succeeded, failures
