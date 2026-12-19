"""Persistent, tenant-aware sensor and gateway health evaluation."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import (
    Device, DeviceCredential, Farm, GatewayHealthState, MqttInbox, Pond, SensorHealthConfiguration,
    Reading, SensorCalibration, SensorChannel, SensorHealthEvent, SensorHealthState,
)
from .sensor_diagnostics import DiagnosticResult, SensorAnalysis, diagnose_sensor, diagnostic_payload

log = logging.getLogger(__name__)
READING_COLUMNS = {
    "dissolved_oxygen": Reading.dissolved_oxygen,
    "ph": Reading.ph,
    "temperature": Reading.temperature,
    "ammonia": Reading.ammonia_tan,
}
FAULT_SUSPECTED = {"stuck_reading", "rate_of_change", "excessive_noise", "invalid_range", "calibration_failed", "calibration_drift"}


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _lock_sensor(db: Session, sensor_id: UUID) -> None:
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        db.execute(select(SensorChannel.id).where(SensorChannel.id == sensor_id).with_for_update()).scalar_one()
    elif dialect == "sqlite":
        db.execute(update(SensorChannel).where(SensorChannel.id == sensor_id).values(id=SensorChannel.id))
    else:
        raise RuntimeError(f"Sensor health locking is unsupported for {dialect}")


def _lock_device(db: Session, device_id: UUID) -> None:
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        db.execute(select(Device.id).where(Device.id == device_id).with_for_update()).scalar_one()
    elif dialect == "sqlite":
        db.execute(update(Device).where(Device.id == device_id).values(id=Device.id))
    else:
        raise RuntimeError(f"Gateway health locking is unsupported for {dialect}")


def _event_key(sensor_id: UUID | None, device_id: UUID, fault_type: str) -> str:
    return f"sensor:{sensor_id}:{fault_type}" if sensor_id else f"device:{device_id}:{fault_type}"


def _upsert_event(db: Session, *, organization_id: int, device_id: UUID, pond_id: int,
                  sensor_id: UUID | None, result: DiagnosticResult, configuration_version: int,
                  last_valid_sample_at: datetime | None = None) -> SensorHealthEvent:
    key = _event_key(sensor_id, device_id, result.fault_type)
    event = db.scalar(select(SensorHealthEvent).where(
        SensorHealthEvent.active_key == key, SensorHealthEvent.status == "active"))
    evidence = json.dumps(diagnostic_payload(result), separators=(",", ":"), sort_keys=True)
    if event is None:
        event = SensorHealthEvent(
            organization_id=organization_id, device_id=device_id, sensor_id=sensor_id, pond_id=pond_id,
            fault_type=result.fault_type, severity=result.severity, status="active",
            first_detected_at=result.evaluated_at, last_observed_at=result.evaluated_at,
            evidence=evidence, configuration_version=configuration_version, active_key=key,
            last_recovery_sample_at=last_valid_sample_at,
        )
        db.add(event)
    else:
        event.last_observed_at = result.evaluated_at
        event.severity = result.severity
        event.evidence = evidence
        event.configuration_version = configuration_version
        event.recovery_count = 0
    db.flush()
    return event


def _resolve_event(event: SensorHealthEvent, now: datetime, information: str) -> None:
    event.status = "resolved"
    event.resolved_at = now
    event.last_observed_at = now
    event.active_key = None
    event.resolution_information = information[:500]


def _update_event_lifecycle(db: Session, channel: SensorChannel, state: SensorHealthState,
                            device: Device, pond: Pond, analysis: SensorAnalysis,
                            diagnostics: list[DiagnosticResult], now: datetime,
                            new_sample: bool, calibration: SensorCalibration | None) -> set[str]:
    streaks = json.loads(state.diagnostic_streaks or "{}")
    present = {result.fault_type: result for result in diagnostics}
    active_types: set[str] = set()
    for fault_type, result in present.items():
        # Time-driven conditions (staleness/calibration) do not need multiple
        # identical evaluations. Sample-driven conditions advance only when a
        # new timestamp arrives, so ingestion retries cannot fake persistence.
        sample_driven = fault_type in {"reading_not_received", "missing_measurement", "invalid_range", "stuck_reading", "rate_of_change", "excessive_noise"}
        if sample_driven:
            streaks[fault_type] = int(streaks.get(fault_type, 0)) + (1 if new_sample else 0)
        else:
            streaks[fault_type] = max(int(streaks.get(fault_type, 0)), result.consecutive_required)
        if int(streaks[fault_type]) >= result.consecutive_required:
            _upsert_event(db, organization_id=device.organization_id, device_id=device.id, pond_id=pond.id,
                          sensor_id=channel.id, result=result, configuration_version=channel.configuration_version,
                          last_valid_sample_at=analysis.last_valid_at)
            active_types.add(fault_type)
    for fault_type in list(streaks):
        if fault_type not in present:
            streaks[fault_type] = 0

    events = db.scalars(select(SensorHealthEvent).where(
        SensorHealthEvent.sensor_id == channel.id, SensorHealthEvent.status == "active")).all()
    for event in events:
        if event.fault_type in present and event.fault_type in active_types:
            continue
        if event.fault_type in {"calibration_due", "calibration_failed", "calibration_drift", "calibration_overdue"}:
            if calibration is not None and calibration.result == "pass" and calibration.created_at > event.first_detected_at:
                _resolve_event(event, now, "Resolved by a recorded passing calibration.")
            continue
        if analysis.last_valid_at is not None and (event.last_recovery_sample_at is None or analysis.last_valid_at > event.last_recovery_sample_at):
            event.last_recovery_sample_at = analysis.last_valid_at
            event.recovery_count += 1
            if event.recovery_count >= channel.recovery_sample_count:
                _resolve_event(event, now, f"Resolved after {event.recovery_count} fresh valid recovery samples.")
        elif not new_sample:
            event.recovery_count = event.recovery_count

    state.diagnostic_streaks = json.dumps(streaks, separators=(",", ":"), sort_keys=True)
    return {event.fault_type for event in events if event.status == "active"}


def _score_state(analysis: SensorAnalysis, active_faults: set[str], channel: SensorChannel) -> str:
    if channel.status == "maintenance":
        return "maintenance"
    if channel.status == "retired":
        return "retired"
    if not analysis.sufficient_data:
        return "unknown"
    if active_faults & FAULT_SUSPECTED:
        return "fault_suspected"
    if active_faults or analysis.score is None or analysis.score < 80:
        return "degraded"
    return "healthy"


def evaluate_sensor_channel(db: Session, sensor_id: UUID, now: datetime | None = None,
                            reading_window: tuple[datetime, datetime] | None = None) -> SensorHealthState:
    now = _utc(now or datetime.now(timezone.utc))
    _lock_sensor(db, sensor_id)
    channel = db.get(SensorChannel, sensor_id)
    if channel is None:
        raise LookupError("Sensor channel not found")
    device = db.get(Device, channel.device_id)
    pond = db.get(Pond, device.pond_id) if device else None
    if device is None or pond is None:
        raise LookupError("Sensor channel has no active device/pond relationship")
    state = db.get(SensorHealthState, sensor_id)
    if state is None:
        state = SensorHealthState(sensor_id=sensor_id, configuration_version=channel.configuration_version)
        db.add(state)
        db.flush()
    if channel.status in {"maintenance", "retired"}:
        state.status = channel.status
        state.last_evaluated_at = now
        state.configuration_version = channel.configuration_version
        db.commit()
        return state

    cfg = get_settings()
    org_config = db.get(SensorHealthConfiguration, device.organization_id)
    window_hours = org_config.evaluation_window_hours if org_config else cfg.sensor_health_window_hours
    minimum_samples = org_config.minimum_samples if org_config else cfg.sensor_health_min_samples
    calibration_warning_days = org_config.calibration_due_warning_days if org_config else cfg.sensor_health_calibration_due_warning_days
    since = now - timedelta(hours=window_hours)
    column = READING_COLUMNS[channel.parameter]
    time_filter = and_(Reading.ts >= since, Reading.ts <= now)
    if reading_window is not None:
        submitted_lo, submitted_hi = map(_utc, reading_window)
        time_filter = or_(time_filter, and_(Reading.ts >= submitted_lo, Reading.ts <= submitted_hi))
    readings = db.execute(select(Reading.ts, column, Reading.quality).where(
        Reading.pond_id == device.pond_id, time_filter
    ).order_by(Reading.ts.desc()).limit(1000)).all()
    samples = [(row[0], row[1], row[2]) for row in reversed(readings)]
    calibration = db.scalar(select(SensorCalibration).where(
        SensorCalibration.sensor_id == channel.id).order_by(SensorCalibration.calibration_date.desc(), SensorCalibration.created_at.desc()).limit(1))
    if channel.calibration_status != "failed":
        if channel.calibration_due_date is None:
            channel.calibration_status = "current" if channel.calibration_date is not None else "unknown"
        elif _utc(channel.calibration_due_date) <= now:
            channel.calibration_status = "overdue"
        elif (_utc(channel.calibration_due_date) - now).days <= calibration_warning_days:
            channel.calibration_status = "due"
        else:
            channel.calibration_status = "current"
    analysis = diagnose_sensor(channel, samples, calibration, now,
                               minimum_samples=minimum_samples,
                               calibration_due_warning_days=calibration_warning_days)
    prior_last_sample = state.last_received_sample_at
    new_sample = analysis.last_received_at is not None and analysis.last_received_at != prior_last_sample
    active_faults = _update_event_lifecycle(db, channel, state, device, pond, analysis,
                                            list(analysis.results), now, new_sample, calibration)
    state.status = _score_state(analysis, active_faults, channel)
    state.health_score = analysis.score
    state.confidence = analysis.confidence
    state.valid_ratio = analysis.valid_ratio
    state.last_evaluated_at = now
    state.last_valid_sample_at = analysis.last_valid_at
    state.last_received_sample_at = analysis.last_received_at
    state.consecutive_missing_samples = analysis.consecutive_missing
    state.consecutive_diagnostic_failures = max((int(value) for value in json.loads(state.diagnostic_streaks).values()), default=0)
    state.active_diagnostic_reasons = json.dumps(sorted(active_faults), separators=(",", ":"))
    state.configuration_version = channel.configuration_version
    db.commit()
    return state


def _upsert_gateway_event(db: Session, device: Device, fault_type: str, severity: str,
                          evidence: dict, now: datetime) -> None:
    key = _event_key(None, device.id, fault_type)
    event = db.scalar(select(SensorHealthEvent).where(SensorHealthEvent.active_key == key))
    if event is None:
        event = SensorHealthEvent(
            organization_id=device.organization_id, device_id=device.id, pond_id=device.pond_id,
            sensor_id=None, fault_type=fault_type, severity=severity, status="active",
            first_detected_at=now, last_observed_at=now,
            evidence=json.dumps({"fault_type": fault_type, "severity": severity, "evidence": evidence,
                                 "evaluation_timestamp": now.isoformat(), "confidence": 0.95,
                                 "operator_action_required": True}, separators=(",", ":"), sort_keys=True),
            configuration_version=1, active_key=key,
        )
        db.add(event)
    else:
        event.last_observed_at = now
        event.evidence = json.dumps({"fault_type": fault_type, "severity": severity, "evidence": evidence,
                                     "evaluation_timestamp": now.isoformat(), "confidence": 0.95,
                                     "operator_action_required": True}, separators=(",", ":"), sort_keys=True)


def evaluate_gateway(db: Session, device_id: UUID, now: datetime | None = None) -> GatewayHealthState:
    now = _utc(now or datetime.now(timezone.utc))
    _lock_device(db, device_id)
    device = db.get(Device, device_id)
    if device is None:
        raise LookupError("Gateway device not found")
    state = db.get(GatewayHealthState, device_id)
    org_config = db.get(SensorHealthConfiguration, device.organization_id)
    if state is None:
        state = GatewayHealthState(
            device_id=device_id,
            expected_sampling_interval_seconds=org_config.gateway_sampling_interval_seconds if org_config else 900,
            stale_threshold_seconds=org_config.gateway_stale_threshold_seconds if org_config else 1800,
            offline_threshold_seconds=org_config.gateway_offline_threshold_seconds if org_config else 3600,
        )
        db.add(state)
        db.flush()
    elif org_config is not None:
        state.expected_sampling_interval_seconds = org_config.gateway_sampling_interval_seconds
        state.stale_threshold_seconds = org_config.gateway_stale_threshold_seconds
        state.offline_threshold_seconds = org_config.gateway_offline_threshold_seconds
    mqtt_received = db.scalar(select(func.max(MqttInbox.received_at)).where(MqttInbox.device_id == device.id))
    observed_message = max((value for value in (device.last_seen_at, device.last_successful_ingestion_at, mqtt_received) if value is not None), default=None)
    last_message = observed_message
    previous_message = state.last_message_at
    previous_status = state.status
    state.last_message_at = last_message
    state.last_evaluated_at = now
    age = (now - _utc(last_message)).total_seconds() if last_message else None
    if age is None:
        state.status = "unknown"
    elif age <= state.stale_threshold_seconds:
        if previous_status in {"stale", "offline"}:
            if last_message != state.last_recovery_message_at and last_message != previous_message:
                state.consecutive_recovery_messages += 1
                state.last_recovery_message_at = last_message
            state.status = "online" if state.consecutive_recovery_messages >= 2 else "stale"
            if state.status == "online":
                state.consecutive_recovery_messages = 0
        else:
            state.status = "online"
            state.consecutive_recovery_messages = 0
    elif age <= state.offline_threshold_seconds:
        state.status = "stale"
        state.consecutive_recovery_messages = 0
    else:
        state.status = "offline"
        state.consecutive_recovery_messages = 0

    active = db.scalars(select(SensorHealthEvent).where(
        SensorHealthEvent.device_id == device.id, SensorHealthEvent.sensor_id.is_(None),
        SensorHealthEvent.fault_type.in_(["gateway_stale", "gateway_offline"]),
        SensorHealthEvent.status == "active")).all()
    if state.status == "online":
        for event in active:
            _resolve_event(event, now, "Gateway communication resumed or entered a different connectivity state.")
    elif state.status in {"stale", "offline"}:
        existing = active[0] if active else None
        wanted = existing.fault_type if previous_status in {"stale", "offline"} and existing else (
            "gateway_offline" if state.status == "offline" else "gateway_stale")
        if existing is not None:
            existing.fault_type = wanted
            existing.active_key = _event_key(None, device.id, wanted)
            existing.severity = "warning" if state.status == "stale" else "critical"
            existing.last_observed_at = now
            existing.evidence = json.dumps({"fault_type": wanted, "severity": existing.severity,
                "evidence": {"last_message_at": last_message.isoformat(), "age_seconds": round(age, 1)},
                "evaluation_timestamp": now.isoformat(), "confidence": 0.95,
                "operator_action_required": True}, separators=(",", ":"), sort_keys=True)
        else:
            _upsert_gateway_event(db, device, wanted, "warning" if state.status == "stale" else "critical",
                              {"last_message_at": last_message.isoformat(), "age_seconds": round(age, 1),
                               "threshold_seconds": state.stale_threshold_seconds if state.status == "stale" else state.offline_threshold_seconds}, now)

    malformed_window_hours = org_config.evaluation_window_hours if org_config else cfg_hours()
    malformed_since = now - timedelta(hours=malformed_window_hours)
    malformed = db.scalar(select(func.count()).select_from(MqttInbox).where(
        MqttInbox.device_id == device.id, MqttInbox.status == "rejected",
        MqttInbox.failure_code.in_(["invalid_json", "invalid_envelope", "payload_too_large"]),
        MqttInbox.received_at >= malformed_since)) or 0
    malformed_key = _event_key(None, device.id, "malformed_telemetry")
    malformed_event = db.scalar(select(SensorHealthEvent).where(SensorHealthEvent.active_key == malformed_key))
    if malformed >= 3:
        _upsert_gateway_event(db, device, "malformed_telemetry", "warning",
                              {"rejected_envelopes_in_window": malformed, "window_hours": malformed_window_hours}, now)
    elif malformed_event is not None:
        _resolve_event(malformed_event, now, "Malformed telemetry rate returned below the configured incident threshold.")
    db.commit()
    return state


def cfg_hours() -> int:
    return get_settings().sensor_health_window_hours


def evaluate_device_health(db: Session, device_id: UUID, now: datetime | None = None,
                           reading_window: tuple[datetime, datetime] | None = None) -> list[SensorHealthState]:
    now = _utc(now or datetime.now(timezone.utc))
    states = []
    sensor_ids = db.scalars(select(SensorChannel.id).where(
        SensorChannel.device_id == device_id, SensorChannel.status != "retired").order_by(SensorChannel.id)).all()
    for sensor_id in sensor_ids:
        states.append(evaluate_sensor_channel(db, sensor_id, now, reading_window))
    evaluate_gateway(db, device_id, now)
    return states


def evaluate_ingested_device(db: Session, device_id: UUID, now: datetime | None = None,
                             reading_window: tuple[datetime, datetime] | None = None) -> None:
    """Run after reading and water-alert commits; safe to repeat on ingestion retries."""
    evaluate_device_health(db, device_id, now, reading_window)


def evaluate_batch(limit: int = 200, sensor_cursor: UUID | None = None,
                   device_cursor: UUID | None = None, now: datetime | None = None) -> tuple[UUID | None, UUID | None, int, int]:
    """Bounded round-robin batch for the health worker; never scans all history."""
    now = _utc(now or datetime.now(timezone.utc))
    if limit < 1 or limit > 2000:
        raise ValueError("health batch limit must be between 1 and 2000")
    from ..db import SessionLocal
    processed = failures = 0
    with SessionLocal() as db:
        sensor_query = select(SensorChannel.id).where(SensorChannel.status != "retired")
        if sensor_cursor is not None:
            sensor_query = sensor_query.where(SensorChannel.id > sensor_cursor)
        sensor_ids = db.scalars(sensor_query.order_by(SensorChannel.id).limit(limit)).all()
        if not sensor_ids and sensor_cursor is not None:
            sensor_ids = db.scalars(select(SensorChannel.id).where(SensorChannel.status != "retired").order_by(SensorChannel.id).limit(limit)).all()
        next_sensor = sensor_ids[-1] if sensor_ids else None
    for sensor_id in sensor_ids:
        try:
            with SessionLocal() as db:
                evaluate_sensor_channel(db, sensor_id, now)
            processed += 1
        except Exception:
            log.exception("Sensor health evaluation failed (sensor_id=%s)", sensor_id)
            failures += 1
    with SessionLocal() as db:
        device_query = select(Device.id).where(Device.status != "revoked")
        if device_cursor is not None:
            device_query = device_query.where(Device.id > device_cursor)
        device_ids = db.scalars(device_query.order_by(Device.id).limit(limit)).all()
        if not device_ids and device_cursor is not None:
            device_ids = db.scalars(select(Device.id).where(Device.status != "revoked").order_by(Device.id).limit(limit)).all()
        next_device = device_ids[-1] if device_ids else None
    for device_id in device_ids:
        try:
            with SessionLocal() as db:
                evaluate_gateway(db, device_id, now)
            processed += 1
        except Exception:
            log.exception("Gateway health evaluation failed (device_id=%s)", device_id)
            failures += 1
    return next_sensor, next_device, processed, failures


def health_counts(db: Session) -> dict[str, int | float]:
    counts: dict[str, int | float] = {}
    for status in ("unknown", "healthy", "degraded", "fault_suspected", "maintenance", "retired"):
        counts[f"sensors_{status}"] = db.scalar(select(func.count()).select_from(SensorHealthState).where(SensorHealthState.status == status)) or 0
    for status in ("online", "stale", "offline", "unknown"):
        counts[f"gateways_{status}"] = db.scalar(select(func.count()).select_from(GatewayHealthState).where(GatewayHealthState.status == status)) or 0
    counts["sensors_stale"] = db.scalar(select(func.count(func.distinct(SensorHealthEvent.sensor_id))).where(
        SensorHealthEvent.sensor_id.is_not(None), SensorHealthEvent.status == "active",
        SensorHealthEvent.fault_type.in_(["stale_readings", "stale_valid_measurement"]))) or 0
    counts["events_active"] = db.scalar(select(func.count()).select_from(SensorHealthEvent).where(
        SensorHealthEvent.sensor_id.is_not(None), SensorHealthEvent.status == "active")) or 0
    counts["events_resolved"] = db.scalar(select(func.count()).select_from(SensorHealthEvent).where(
        SensorHealthEvent.sensor_id.is_not(None), SensorHealthEvent.status == "resolved")) or 0
    latest = db.scalar(select(func.max(SensorHealthState.last_evaluated_at)))
    counts["last_success_timestamp_seconds"] = latest.timestamp() if latest else 0
    return counts
