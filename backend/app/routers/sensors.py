from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..deps import active_organization_id, current_context, current_user, require_admin
from ..models import (
    Device, Farm, GatewayHealthState, Pond, SensorCalibration, SensorHealthConfiguration,
    SensorChannel, SensorHealthEvent, SensorHealthState, User,
)
from ..schemas import (
    GatewayHealthStateOut, HealthSummary, SensorCalibrationCreate, SensorCalibrationOut,
    SensorChannelCreate, SensorChannelOut, SensorChannelUpdate, SensorHealthEventOut,
    SensorHealthConfigurationUpdate, SensorHealthPage, SensorHealthStateOut,
)
from ..services.audit import audit
from ..services.sensor_health import evaluate_sensor_channel

router = APIRouter(tags=["sensor-health"])


def _owned_device(db: Session, device_id: UUID, organization_id: int) -> Device:
    device = db.scalar(select(Device).where(Device.id == device_id, Device.organization_id == organization_id))
    if device is None:
        raise HTTPException(404, "Device not found")
    return device


def _owned_sensor(db: Session, sensor_id: UUID, organization_id: int) -> SensorChannel:
    sensor = db.scalar(select(SensorChannel).join(Device, SensorChannel.device_id == Device.id).where(
        SensorChannel.id == sensor_id, Device.organization_id == organization_id))
    if sensor is None:
        raise HTTPException(404, "Sensor channel not found")
    return sensor


def _state_out(db: Session, channel: SensorChannel) -> SensorHealthStateOut:
    state = db.get(SensorHealthState, channel.id)
    if state is None:
        status = channel.status if channel.status in {"maintenance", "retired"} else "unknown"
        return SensorHealthStateOut(sensor_id=channel.id, status=status, health_score=None, confidence=0.0,
            valid_ratio=None, last_evaluated_at=None, last_valid_sample_at=None, last_received_sample_at=None,
            consecutive_missing_samples=0, consecutive_diagnostic_failures=0, active_diagnostic_reasons=[],
            configuration_version=channel.configuration_version)
    return SensorHealthStateOut(sensor_id=state.sensor_id, status=state.status, health_score=state.health_score,
        confidence=state.confidence, valid_ratio=state.valid_ratio, last_evaluated_at=state.last_evaluated_at,
        last_valid_sample_at=state.last_valid_sample_at, last_received_sample_at=state.last_received_sample_at,
        consecutive_missing_samples=state.consecutive_missing_samples,
        consecutive_diagnostic_failures=state.consecutive_diagnostic_failures,
        active_diagnostic_reasons=json.loads(state.active_diagnostic_reasons or "[]"),
        configuration_version=state.configuration_version)


def _event_out(event: SensorHealthEvent) -> SensorHealthEventOut:
    return SensorHealthEventOut(id=event.id, organization_id=event.organization_id, device_id=event.device_id,
        sensor_id=event.sensor_id, pond_id=event.pond_id, fault_type=event.fault_type, severity=event.severity,
        status=event.status, first_detected_at=event.first_detected_at, last_observed_at=event.last_observed_at,
        resolved_at=event.resolved_at, evidence=json.loads(event.evidence or "{}"),
        configuration_version=event.configuration_version, recovery_count=event.recovery_count,
        resolution_information=event.resolution_information)


def _ensure_bounds(low, high):
    if low is not None and high is not None and low >= high:
        raise HTTPException(422, "measurement_min must be less than measurement_max")


@router.post("/sensors", response_model=SensorChannelOut, status_code=201)
def register_sensor(body: SensorChannelCreate, db: Session = Depends(get_db),
                    ctx=Depends(current_context), admin: User = Depends(require_admin),
                    org_id: int = Depends(active_organization_id)):
    device = _owned_device(db, body.device_id, org_id)
    if device.status == "revoked":
        raise HTTPException(409, "A revoked device cannot receive sensor channels")
    _ensure_bounds(body.measurement_min, body.measurement_max)
    if body.stale_threshold_seconds < body.expected_sampling_interval_seconds:
        raise HTTPException(422, "stale_threshold_seconds must be at least the sampling interval")
    values = body.model_dump(exclude={"device_id", "installed_at"})
    org_config = db.get(SensorHealthConfiguration, org_id)
    if org_config is not None:
        for field in ("expected_sampling_interval_seconds", "stale_threshold_seconds", "stale_grace_seconds"):
            if field not in body.model_fields_set:
                defaults_field = {
                    "expected_sampling_interval_seconds": "gateway_sampling_interval_seconds",
                    "stale_threshold_seconds": "gateway_stale_threshold_seconds",
                }.get(field)
                if defaults_field:
                    values[field] = getattr(org_config, defaults_field)
        if values["stale_threshold_seconds"] < values["expected_sampling_interval_seconds"]:
            raise HTTPException(422, "organization health defaults require stale threshold at least the sampling interval")
    channel = SensorChannel(**values, device_id=device.id,
        installed_at=body.installed_at or datetime.now(timezone.utc))
    try:
        db.add(channel)
        db.flush()
        audit(db, ctx.user, "sensor.register", f"{channel.id}:{channel.parameter}", org_id)
        db.commit()
        db.refresh(channel)
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "A non-retired channel for this parameter already exists on the gateway")
    return channel


@router.get("/sensors", response_model=list[SensorChannelOut])
def list_sensors(device_id: UUID | None = None, parameter: str | None = Query(default=None, pattern="^(dissolved_oxygen|ph|temperature|ammonia)$"),
                 status: str | None = Query(default=None, pattern="^(active|maintenance|retired)$"),
                 limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=100000),
                 db: Session = Depends(get_db), _: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    query = select(SensorChannel).join(Device, SensorChannel.device_id == Device.id).where(Device.organization_id == org_id)
    if device_id is not None:
        query = query.where(SensorChannel.device_id == device_id)
    if parameter is not None:
        query = query.where(SensorChannel.parameter == parameter)
    if status is not None:
        query = query.where(SensorChannel.status == status)
    return db.scalars(query.order_by(SensorChannel.created_at.desc(), SensorChannel.id).limit(limit).offset(offset)).all()


@router.get("/sensors/{sensor_id}")
def get_sensor(sensor_id: UUID, db: Session = Depends(get_db), _: User = Depends(current_user),
               org_id: int = Depends(active_organization_id)):
    channel = _owned_sensor(db, sensor_id, org_id)
    return {"sensor": SensorChannelOut.model_validate(channel).model_dump(mode="json"),
            "health": _state_out(db, channel).model_dump(mode="json")}


@router.patch("/sensors/{sensor_id}", response_model=SensorChannelOut)
def update_sensor(sensor_id: UUID, body: SensorChannelUpdate, db: Session = Depends(get_db),
                  ctx=Depends(current_context), _: User = Depends(require_admin),
                  org_id: int = Depends(active_organization_id)):
    channel = _owned_sensor(db, sensor_id, org_id)
    if channel.status == "retired":
        raise HTTPException(409, "Retired sensor configuration is immutable")
    changes = body.model_dump(exclude_unset=True)
    _ensure_bounds(changes.get("measurement_min", channel.measurement_min),
                   changes.get("measurement_max", channel.measurement_max))
    if "expected_sampling_interval_seconds" in changes and "stale_threshold_seconds" not in changes:
        if changes["expected_sampling_interval_seconds"] > channel.stale_threshold_seconds:
            raise HTTPException(422, "stale_threshold_seconds must be at least the sampling interval")
    if "stale_threshold_seconds" in changes and changes["stale_threshold_seconds"] < changes.get(
            "expected_sampling_interval_seconds", channel.expected_sampling_interval_seconds):
        raise HTTPException(422, "stale_threshold_seconds must be at least the sampling interval")
    if not changes:
        return channel
    for field, value in changes.items():
        setattr(channel, field, value)
    channel.configuration_version += 1
    audit(db, ctx.user, "sensor.configuration.update", f"{channel.id}:v{channel.configuration_version}", org_id)
    try:
        db.commit()
        db.refresh(channel)
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Sensor configuration violates a database constraint")
    return channel


def _set_sensor_status(channel: SensorChannel, new_status: str, db: Session, user: User, org_id: int):
    if channel.status == "retired":
        raise HTTPException(409, "Retired sensor cannot be reactivated")
    if channel.status == new_status:
        return channel
    channel.status = new_status
    channel.configuration_version += 1
    audit(db, user, f"sensor.{new_status}", str(channel.id), org_id)
    db.flush()
    state = db.get(SensorHealthState, channel.id)
    if state is not None:
        state.status = new_status
        state.configuration_version = channel.configuration_version
    db.commit()
    db.refresh(channel)
    return channel


@router.post("/sensors/{sensor_id}/maintenance", response_model=SensorChannelOut)
def set_maintenance(sensor_id: UUID, db: Session = Depends(get_db), ctx=Depends(current_context),
                    admin: User = Depends(require_admin), org_id: int = Depends(active_organization_id)):
    return _set_sensor_status(_owned_sensor(db, sensor_id, org_id), "maintenance", db, ctx.user, org_id)


@router.post("/sensors/{sensor_id}/resume", response_model=SensorChannelOut)
def resume_sensor(sensor_id: UUID, db: Session = Depends(get_db), ctx=Depends(current_context),
                  admin: User = Depends(require_admin), org_id: int = Depends(active_organization_id)):
    return _set_sensor_status(_owned_sensor(db, sensor_id, org_id), "active", db, ctx.user, org_id)


@router.post("/sensors/{sensor_id}/retire", response_model=SensorChannelOut)
def retire_sensor(sensor_id: UUID, db: Session = Depends(get_db), ctx=Depends(current_context),
                  admin: User = Depends(require_admin), org_id: int = Depends(active_organization_id)):
    channel = _owned_sensor(db, sensor_id, org_id)
    if channel.status != "retired":
        channel.status = "retired"
        channel.configuration_version += 1
        audit(db, ctx.user, "sensor.retired", str(channel.id), org_id)
        db.flush()
        state = db.get(SensorHealthState, channel.id)
        if state is not None:
            state.status = "retired"
            state.configuration_version = channel.configuration_version
        db.commit()
        db.refresh(channel)
    return channel


@router.post("/sensors/{sensor_id}/calibrations", response_model=SensorCalibrationOut, status_code=201)
def record_calibration(sensor_id: UUID, body: SensorCalibrationCreate, db: Session = Depends(get_db),
                       ctx=Depends(current_context), admin: User = Depends(require_admin),
                       org_id: int = Depends(active_organization_id)):
    channel = _owned_sensor(db, sensor_id, org_id)
    if channel.status == "retired":
        raise HTTPException(409, "Retired sensors cannot receive calibration records")
    now = datetime.now(timezone.utc)
    calibration_date = body.calibration_date.replace(tzinfo=timezone.utc) if body.calibration_date.tzinfo is None else body.calibration_date.astimezone(timezone.utc)
    due_date = body.due_date.replace(tzinfo=timezone.utc) if body.due_date and body.due_date.tzinfo is None else body.due_date.astimezone(timezone.utc) if body.due_date else None
    if calibration_date > now + timedelta(minutes=5):
        raise HTTPException(422, "calibration_date cannot be in the future")
    if due_date is not None and due_date <= calibration_date:
        raise HTTPException(422, "due_date must be after calibration_date")
    row = SensorCalibration(sensor_id=channel.id, organization_id=org_id,
        calibration_date=calibration_date, due_date=due_date, result=body.result,
        reference_value=body.reference_value, observed_value=body.observed_value,
        tolerance=body.tolerance, notes=body.notes, recorded_by_user_id=ctx.user.id)
    db.add(row)
    channel.calibration_date = calibration_date
    channel.calibration_due_date = due_date
    channel.calibration_status = "failed" if body.result == "fail" else "overdue" if due_date and due_date <= now else "due" if due_date and (due_date - now).days <= 14 else "current"
    channel.configuration_version += 1
    audit(db, ctx.user, "sensor.calibration.record", f"{channel.id}:{row.id}:{body.result}", org_id)
    db.commit()
    db.refresh(row)
    evaluate_sensor_channel(db, channel.id, now)
    return row


@router.get("/sensors/{sensor_id}/calibrations", response_model=list[SensorCalibrationOut])
def list_calibrations(sensor_id: UUID, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=100000),
                      db: Session = Depends(get_db), _: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    _owned_sensor(db, sensor_id, org_id)
    return db.scalars(select(SensorCalibration).where(
        SensorCalibration.sensor_id == sensor_id, SensorCalibration.organization_id == org_id
    ).order_by(SensorCalibration.calibration_date.desc()).limit(limit).offset(offset)).all()


@router.get("/sensors/{sensor_id}/health", response_model=SensorHealthStateOut)
def sensor_health(sensor_id: UUID, db: Session = Depends(get_db), _: User = Depends(current_user),
                  org_id: int = Depends(active_organization_id)):
    return _state_out(db, _owned_sensor(db, sensor_id, org_id))


@router.get("/sensors/{sensor_id}/events", response_model=SensorHealthPage)
def sensor_events(sensor_id: UUID, status: str | None = Query(default=None, pattern="^(active|resolved)$"),
                  limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=100000),
                  since: datetime | None = None, until: datetime | None = None,
                  db: Session = Depends(get_db), _: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    _owned_sensor(db, sensor_id, org_id)
    if since and until and since > until:
        raise HTTPException(422, "since must be earlier than until")
    q = select(SensorHealthEvent).where(SensorHealthEvent.sensor_id == sensor_id,
                                         SensorHealthEvent.organization_id == org_id)
    if status:
        q = q.where(SensorHealthEvent.status == status)
    if since:
        q = q.where(SensorHealthEvent.first_detected_at >= since)
    if until:
        q = q.where(SensorHealthEvent.first_detected_at <= until)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    items = db.scalars(q.order_by(SensorHealthEvent.first_detected_at.desc()).limit(limit).offset(offset)).all()
    return SensorHealthPage(items=[_event_out(event) for event in items], limit=limit, offset=offset, total=total)


@router.get("/health/events", response_model=SensorHealthPage)
def health_events(status: str | None = Query(default=None, pattern="^(active|resolved)$"),
                  device_id: UUID | None = None, pond_id: int | None = None,
                  since: datetime | None = None, until: datetime | None = None,
                  limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=100000),
                  db: Session = Depends(get_db), _: User = Depends(current_user), org_id: int = Depends(active_organization_id)):
    if since and until and since > until:
        raise HTTPException(422, "since must be earlier than until")
    q = select(SensorHealthEvent).where(SensorHealthEvent.organization_id == org_id)
    if status:
        q = q.where(SensorHealthEvent.status == status)
    if device_id:
        q = q.where(SensorHealthEvent.device_id == device_id)
    if pond_id:
        q = q.where(SensorHealthEvent.pond_id == pond_id)
    if since:
        q = q.where(SensorHealthEvent.first_detected_at >= since)
    if until:
        q = q.where(SensorHealthEvent.first_detected_at <= until)
    items = db.scalars(q.order_by(SensorHealthEvent.first_detected_at.desc()).limit(limit).offset(offset)).all()
    total_q = select(func.count()).select_from(SensorHealthEvent).where(SensorHealthEvent.organization_id == org_id)
    if status:
        total_q = total_q.where(SensorHealthEvent.status == status)
    if device_id:
        total_q = total_q.where(SensorHealthEvent.device_id == device_id)
    if pond_id:
        total_q = total_q.where(SensorHealthEvent.pond_id == pond_id)
    if since:
        total_q = total_q.where(SensorHealthEvent.first_detected_at >= since)
    if until:
        total_q = total_q.where(SensorHealthEvent.first_detected_at <= until)
    total = db.scalar(total_q) or 0
    return SensorHealthPage(items=[_event_out(event) for event in items], limit=limit, offset=offset, total=total)


def _gateway_out(db: Session, device: Device) -> GatewayHealthStateOut:
    state = db.get(GatewayHealthState, device.id)
    if state is None:
        config = db.get(SensorHealthConfiguration, device.organization_id)
        return GatewayHealthStateOut(device_id=device.id, status="unknown", last_message_at=device.last_seen_at or device.last_successful_ingestion_at,
            last_evaluated_at=None,
            expected_sampling_interval_seconds=config.gateway_sampling_interval_seconds if config else 900,
            stale_threshold_seconds=config.gateway_stale_threshold_seconds if config else 1800,
            offline_threshold_seconds=config.gateway_offline_threshold_seconds if config else 3600)
    return GatewayHealthStateOut(device_id=state.device_id, status=state.status, last_message_at=state.last_message_at,
        last_evaluated_at=state.last_evaluated_at, expected_sampling_interval_seconds=state.expected_sampling_interval_seconds,
        stale_threshold_seconds=state.stale_threshold_seconds, offline_threshold_seconds=state.offline_threshold_seconds)


@router.get("/health/devices/{device_id}", response_model=HealthSummary)
def device_health(device_id: UUID, db: Session = Depends(get_db), _: User = Depends(current_user),
                  org_id: int = Depends(active_organization_id)):
    device = _owned_device(db, device_id, org_id)
    channels = db.scalars(select(SensorChannel).where(SensorChannel.device_id == device.id).order_by(SensorChannel.parameter)).all()
    active_events = db.scalar(select(func.count()).select_from(SensorHealthEvent).where(
        SensorHealthEvent.device_id == device.id, SensorHealthEvent.status == "active")) or 0
    resolved_events = db.scalar(select(func.count()).select_from(SensorHealthEvent).where(
        SensorHealthEvent.device_id == device.id, SensorHealthEvent.status == "resolved")) or 0
    return HealthSummary(scope_type="device", scope_id=str(device.id), gateway=_gateway_out(db, device),
        sensors=[{"channel": SensorChannelOut.model_validate(channel).model_dump(mode="json"),
                  "health": _state_out(db, channel).model_dump(mode="json")} for channel in channels],
        active_events=active_events, resolved_events=resolved_events)


@router.get("/health/ponds/{pond_id}", response_model=HealthSummary)
def pond_health(pond_id: int, db: Session = Depends(get_db), _: User = Depends(current_user),
                org_id: int = Depends(active_organization_id)):
    pond = db.scalar(select(Pond).join(Farm, Pond.farm_id == Farm.id).where(
        Pond.id == pond_id, Farm.organization_id == org_id))
    if pond is None:
        raise HTTPException(404, "Pond not found")
    devices = db.scalars(select(Device).where(Device.pond_id == pond.id, Device.organization_id == org_id,
                                               Device.status != "revoked").order_by(Device.created_at.desc())).all()
    channels = db.scalars(select(SensorChannel).join(Device).where(
        Device.pond_id == pond.id, Device.organization_id == org_id,
        SensorChannel.status != "retired").order_by(SensorChannel.parameter)).all()
    active_events = db.scalar(select(func.count()).select_from(SensorHealthEvent).where(
        SensorHealthEvent.pond_id == pond.id, SensorHealthEvent.status == "active")) or 0
    resolved_events = db.scalar(select(func.count()).select_from(SensorHealthEvent).where(
        SensorHealthEvent.pond_id == pond.id, SensorHealthEvent.status == "resolved")) or 0
    gateways = [_gateway_out(db, device).model_dump(mode="json") for device in devices]
    return HealthSummary(scope_type="pond", scope_id=str(pond.id),
        gateway=GatewayHealthStateOut.model_validate(gateways[0]) if gateways else None,
        sensors=[{"channel": SensorChannelOut.model_validate(channel).model_dump(mode="json"),
                  "health": _state_out(db, channel).model_dump(mode="json")} for channel in channels],
        active_events=active_events, resolved_events=resolved_events)


@router.get("/health/config")
def health_configuration(db: Session = Depends(get_db), _: User = Depends(current_user),
                         org_id: int = Depends(active_organization_id)):
    config = db.get(SensorHealthConfiguration, org_id)
    defaults = get_settings()
    return {
        "sampling_defaults": {"expected_interval_seconds": config.gateway_sampling_interval_seconds if config else 900,
                              "stale_after_seconds": config.gateway_stale_threshold_seconds if config else 1800,
                              "grace_seconds": 300,
                              "gateway_offline_after_seconds": config.gateway_offline_threshold_seconds if config else 3600},
        "evaluation_window_hours": config.evaluation_window_hours if config else defaults.sensor_health_window_hours,
        "insufficient_data_min_samples": config.minimum_samples if config else defaults.sensor_health_min_samples,
        "health_score": {
            "freshness_max_penalty": 25, "valid_ratio_max_penalty": 30,
            "missing_samples_max_penalty": 15, "anomaly_group_max_penalty": 15,
            "calibration_max_penalty": 15,
            "note": "Probe-specific rate, stuckness, and noise limits are disabled until configured on a channel."
        },
        "calibration_due_warning_days": config.calibration_due_warning_days if config else defaults.sensor_health_calibration_due_warning_days,
        "organization_id": org_id,
    }


@router.patch("/health/config")
def update_health_configuration(body: SensorHealthConfigurationUpdate, db: Session = Depends(get_db),
                                ctx=Depends(current_context), _: User = Depends(require_admin),
                                org_id: int = Depends(active_organization_id)):
    if any(getattr(body, field) is None for field in body.model_fields_set):
        raise HTTPException(422, "Health configuration values cannot be null")
    config = db.get(SensorHealthConfiguration, org_id)
    defaults = get_settings()
    current = {
        "evaluation_window_hours": config.evaluation_window_hours if config else defaults.sensor_health_window_hours,
        "minimum_samples": config.minimum_samples if config else defaults.sensor_health_min_samples,
        "calibration_due_warning_days": config.calibration_due_warning_days if config else defaults.sensor_health_calibration_due_warning_days,
        "gateway_sampling_interval_seconds": config.gateway_sampling_interval_seconds if config else 900,
        "gateway_stale_threshold_seconds": config.gateway_stale_threshold_seconds if config else 1800,
        "gateway_offline_threshold_seconds": config.gateway_offline_threshold_seconds if config else 3600,
    }
    current.update(body.model_dump(exclude_unset=True))
    if current["gateway_stale_threshold_seconds"] < current["gateway_sampling_interval_seconds"]:
        raise HTTPException(422, "gateway stale threshold must be at least the sampling interval")
    if current["gateway_offline_threshold_seconds"] <= current["gateway_stale_threshold_seconds"]:
        raise HTTPException(422, "gateway offline threshold must be greater than the stale threshold")
    if config is None:
        config = SensorHealthConfiguration(organization_id=org_id)
        db.add(config)
    for field, value in current.items():
        setattr(config, field, value)
    audit(db, ctx.user, "sensor_health.configuration.update", json.dumps(current, sort_keys=True), org_id)
    db.commit()
    return health_configuration(db, ctx.user, org_id)
