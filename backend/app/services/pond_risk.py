"""Deterministic pond risk evaluation from configured limits and bounded evidence.

No universal biological thresholds or numeric risk score are supplied. Combined
parameter observations are reported as co-occurrence only; they do not imply
causation. TAN/pH unionized-ammonia toxicity is intentionally not calculated
because required water chemistry assumptions and validated species constants
are not part of the available data contract.
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import (Alert, Device, Farm, ForecastRecord, GatewayHealthState, Pond,
                      PondRiskAssessment, PondRiskEvent, PondRiskFactor,
                      PondRiskProfile, PondRiskRecommendation, Reading,
                      SensorChannel, SensorHealthEvent, SensorHealthState)

RULE_VERSION = "risk-2"
PARAMETERS = {
    "dissolved_oxygen": (Reading.dissolved_oxygen, "mg/L"),
    "ph": (Reading.ph, "pH"),
    "temperature": (Reading.temperature, "degC"),
    "ammonia": (Reading.ammonia_tan, "mg/L as configured"),
}
ORDER = {"normal": 0, "watch": 1, "warning": 2, "critical": 3, "unknown": -1}
ACCEPTED_FORECASTS = {"model_forecast", "baseline_forecast"}


def _utc(v: datetime) -> datetime:
    return v.replace(tzinfo=timezone.utc) if v.tzinfo is None else v.astimezone(timezone.utc)


def lock_pond(db: Session, pond_id: int) -> None:
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        db.execute(select(Pond.id).where(Pond.id == pond_id).with_for_update()).scalar_one()
    elif dialect == "sqlite":
        db.execute(update(Pond).where(Pond.id == pond_id).values(id=Pond.id))
    else:
        raise RuntimeError(f"Pond risk coordination unsupported for {dialect}")


def _scope(db: Session, organization_id: int, pond_id: int):
    return db.execute(select(Pond, Farm).join(Farm, Farm.id == Pond.farm_id).where(
        Pond.id == pond_id, Farm.organization_id == organization_id)).first()


def _profile(db: Session, organization_id: int, pond: Pond, farm: Farm, now: datetime):
    rows = db.scalars(select(PondRiskProfile).where(
        PondRiskProfile.organization_id == organization_id,
        PondRiskProfile.status == "active", PondRiskProfile.species == pond.species,
        ((PondRiskProfile.life_stage == pond.life_stage) | PondRiskProfile.life_stage.is_(None)),
        PondRiskProfile.effective_from <= now,
        (PondRiskProfile.effective_until.is_(None) | (PondRiskProfile.effective_until > now)),
        ((PondRiskProfile.pond_id == pond.id) |
         ((PondRiskProfile.pond_id.is_(None)) & (PondRiskProfile.farm_id == farm.id)) |
         ((PondRiskProfile.pond_id.is_(None)) & (PondRiskProfile.farm_id.is_(None)))),
    ).order_by(PondRiskProfile.pond_id.is_not(None).desc(),
               PondRiskProfile.life_stage.is_not(None).desc(),
               PondRiskProfile.farm_id.is_not(None).desc(), PondRiskProfile.version.desc())).all()
    for profile in rows:
        try:
            thresholds = json.loads(profile.thresholds or "{}")
        except (TypeError, ValueError):
            continue
        if all(p in thresholds and thresholds[p].get("unit") and any(
                thresholds[p].get(k) is not None for k in
                ("lower_warning", "lower_critical", "upper_warning", "upper_critical"))
               for p in PARAMETERS):
            return profile
    return None


def validate_profile_data(species: str, thresholds: dict) -> list[str]:
    errors = []
    if not species.strip() or species.strip().lower() in {"generic", "unknown", "generic_warm_water_freshwater"}:
        errors.append("species must be explicit and configured")
    if set(thresholds) != set(PARAMETERS):
        errors.append("thresholds must configure all four supported parameters")
    for parameter, item in thresholds.items():
        if parameter not in PARAMETERS or not isinstance(item, dict):
            errors.append(f"unsupported or malformed parameter: {parameter}")
            continue
        if not isinstance(item.get("unit"), str) or not item["unit"].strip():
            errors.append(f"{parameter}: unit is required")
        elif item["unit"].strip() != PARAMETERS[parameter][1]:
            errors.append(f"{parameter}: unit must be {PARAMETERS[parameter][1]}")
        for key in ("lower_warning", "lower_critical", "upper_warning", "upper_critical"):
            val = item.get(key)
            if val is not None and (isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val)):
                errors.append(f"{parameter}: {key} must be a finite number")
        lw, lc = item.get("lower_warning"), item.get("lower_critical")
        uw, uc = item.get("upper_warning"), item.get("upper_critical")
        numeric = lambda value: isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        if numeric(lc) and numeric(lw) and lc > lw:
            errors.append(f"{parameter}: lower critical must be <= lower warning")
        if numeric(uw) and numeric(uc) and uw > uc:
            errors.append(f"{parameter}: upper warning must be <= upper critical")
        if numeric(lc) and numeric(uc) and lc > uc:
            errors.append(f"{parameter}: lower critical must not exceed upper critical")
    return errors


def _classify(value: float, limits: dict) -> str:
    if limits.get("lower_critical") is not None and value <= limits["lower_critical"]:
        return "critical"
    if limits.get("upper_critical") is not None and value >= limits["upper_critical"]:
        return "critical"
    if limits.get("lower_warning") is not None and value < limits["lower_warning"]:
        return "warning"
    if limits.get("upper_warning") is not None and value > limits["upper_warning"]:
        return "warning"
    return "normal"


def _recommendations(factors: list[dict], current: str, forecast: str, reliability: str):
    output = []
    water = [f for f in factors if f["factor_type"] == "current_parameter" and f["severity_contribution"] in {"warning", "critical"}]
    if water:
        params = sorted({f["parameter"] for f in water if f.get("parameter")})
        if params:
            output.append({"code": "verify_measurement", "priority": "urgent" if current == "critical" else "high",
                           "applicability": "operator_review", "confidence": "high",
                           "reason": "Configured limits indicate an abnormal measurement for " + ", ".join(params),
                           "suggested_action": "Verify the reading with a second calibrated instrument and inspect relevant pond equipment; follow site operating procedures.",
                           "evidence": {"parameters": params, "triggering_factors": [
                               {"parameter": f.get("parameter"), "value": f.get("observed_value"),
                                "unit": f.get("unit"), "timestamp": f.get("source_timestamp"),
                                "severity": f.get("severity_contribution")}
                               for f in water]}})
    anomalies = [f for f in factors if f["factor_type"] == "anomaly_detection"]
    if anomalies:
        output.append({"code": "review_pond_anomaly", "priority": "urgent" if any(
                           f["severity_contribution"] == "critical" for f in anomalies) else "normal",
                       "applicability": "operator_review", "confidence": "medium",
                       "reason": "The pond-specific anomaly pipeline recorded an active water-quality event.",
                       "suggested_action": "Review the anomaly evidence and confirm current readings with the farm operator.",
                       "evidence": {"alerts": [f.get("evidence", {}) for f in anomalies]}})
    if reliability in {"degraded", "unreliable", "unknown"}:
        output.append({"code": "check_measurement_reliability", "priority": "high" if reliability == "unreliable" else "normal",
                       "applicability": "operator_review", "confidence": "medium",
                       "reason": "Sensor health or fresh measurement evidence is limited.",
                       "suggested_action": "Inspect sensor calibration and connectivity, then recheck pond measurements.",
                       "evidence": {"reliability": reliability}})
    if forecast in {"warning", "critical"}:
        output.append({"code": "increase_monitoring", "priority": "high" if forecast == "critical" else "normal",
                       "applicability": "operator_review", "confidence": "medium",
                       "reason": "An accepted forecast interval overlaps configured risk limits.",
                       "suggested_action": "Increase monitoring and review the forecast evidence with the responsible farm operator.",
                       "evidence": {"forecast_risk": forecast}})
    return output


def _event_updates(db: Session, organization_id: int, pond: Pond, assessment: PondRiskAssessment,
                   factor_data: list[dict], now: datetime):
    desired = {}
    for key, severity in (("current_risk", assessment.current_risk), ("forecast_risk", assessment.forecast_risk)):
        if severity in {"warning", "critical"}:
            desired[key] = severity
    if assessment.current_risk == "unknown" or assessment.reliability == "unknown":
        desired["data_unavailable"] = "info"
    events = db.scalars(select(PondRiskEvent).where(
        PondRiskEvent.organization_id == organization_id, PondRiskEvent.pond_id == pond.id,
        PondRiskEvent.status == "active")).all()
    for kind, severity in desired.items():
        event = next((e for e in events if e.event_type == kind), None)
        key = f"pond:{pond.id}:risk:{kind}"
        risk_evidence = {"assessment_id": assessment.id,
                         "factors": [f.get("explanation") for f in factor_data if f.get("severity_contribution") == severity]}
        explanation = json.dumps(risk_evidence, sort_keys=True)
        if event is None and kind != "data_unavailable":
            merge_gap = timedelta(minutes=get_settings().alert_merge_minutes)
            alert = db.scalar(select(Alert).where(Alert.pond_id == pond.id, Alert.kind == "water",
                Alert.status.in_(["open", "acknowledged"]), Alert.end_ts >= now - merge_gap,
                Alert.start_ts <= now + merge_gap)
                .order_by(Alert.updated_at.desc()).limit(1))
            if alert is None:
                alert = Alert(pond_id=pond.id, kind="water", severity=severity, status="open",
                              start_ts=now, end_ts=now, n_samples=1, source="risk_engine",
                              explanation=json.dumps([{"risk_assessment": risk_evidence}], sort_keys=True))
                db.add(alert)
            else:
                alert.start_ts = min(alert.start_ts, now)
                alert.end_ts = max(alert.end_ts, now)
                if severity == "critical" and alert.severity != "critical":
                    alert.severity = severity
                alert.explanation = _merge_risk_alert_explanation(alert.explanation, risk_evidence)
            db.flush()
            event = PondRiskEvent(organization_id=organization_id, pond_id=pond.id, event_type=kind,
                                  severity=severity, status="active", active_key=key,
                                  alert_id=alert.id, first_observed_at=now, last_observed_at=now,
                                  evidence=explanation)
            db.add(event)
            from .notifications import orchestrate_alert
            orchestrate_alert(db, alert, organization_id, risk_event_type=kind,
                              risk_reliability=assessment.reliability, now=now)
        elif event is None:
            event = PondRiskEvent(organization_id=organization_id, pond_id=pond.id, event_type=kind,
                                  severity=severity, status="active", active_key=key,
                                  first_observed_at=now, last_observed_at=now,
                                  evidence=explanation)
            db.add(event)
        else:
            event.last_observed_at = now
            event.recovery_count = 0
            event.severity = severity
            event.evidence = explanation
            alert = db.get(Alert, event.alert_id) if event.alert_id else None
            if alert and alert.status in {"open", "acknowledged"}:
                if severity == "critical" and alert.severity != "critical":
                    alert.severity = severity
                alert.end_ts = now
                alert.explanation = _merge_risk_alert_explanation(alert.explanation, risk_evidence)
                from .notifications import orchestrate_alert
                orchestrate_alert(db, alert, organization_id, risk_event_type=kind,
                                  risk_reliability=assessment.reliability, now=now)
    for event in events:
        if event.event_type in desired:
            continue
        event.recovery_count += 1
        event.last_observed_at = now
        if event.recovery_count >= get_settings().risk_recovery_assessments:
            event.status = "resolved"
            event.active_key = None
            event.resolved_at = now
            if event.alert_id:
                alert = db.get(Alert, event.alert_id)
                if alert:
                    from .notifications import notify_recovery, stop_escalations
                    stop_escalations(db, alert.id, organization_id, reason="risk_recovered")
                    notify_recovery(db, alert, organization_id, now=now)
                    from .notifications import _event
                    _event(db, organization_id, alert.id, "risk_recovered", details={"event_id": event.id})
    db.flush()


def _merge_risk_alert_explanation(raw: str, risk_evidence: dict) -> str:
    try:
        items = json.loads(raw or "[]")
    except (TypeError, ValueError):
        items = []
    if not isinstance(items, list):
        items = [{"existing_explanation": items}]
    items = [item for item in items if not isinstance(item, dict) or "risk_assessment" not in item]
    items.append({"risk_assessment": risk_evidence})
    return json.dumps(items, sort_keys=True)


def evaluate_pond(db: Session, organization_id: int, pond_id: int, *, now: datetime | None = None) -> PondRiskAssessment:
    now = _utc(now or datetime.now(timezone.utc))
    scope = _scope(db, organization_id, pond_id)
    if scope is None:
        raise LookupError("Pond not found")
    pond, farm = scope
    lock_pond(db, pond_id)
    # Re-read after lock to serialize assessment/event/alert transitions.
    pond, farm = _scope(db, organization_id, pond_id)
    settings = get_settings()
    profile = _profile(db, organization_id, pond, farm, now)
    limits = json.loads(profile.thresholds) if profile else {}
    since = now - timedelta(hours=settings.risk_history_hours)
    channels = db.scalars(select(SensorChannel).join(Device, Device.id == SensorChannel.device_id).where(
        Device.organization_id == organization_id, Device.pond_id == pond_id)).all()
    reading_data = {}
    factors: list[dict] = []
    latest_times = []
    stale_parameters = set()
    default_max_age = timedelta(minutes=30)
    for parameter, (column, default_unit) in PARAMETERS.items():
        rows = db.execute(select(Reading.ts, column, Reading.quality).where(
            Reading.pond_id == pond_id, Reading.ts >= since, Reading.ts <= now,
            column.is_not(None), Reading.quality == "ok").order_by(Reading.ts.desc()).limit(
                min(settings.risk_history_max_rows, 10000))).all()
        row = rows[0] if rows else None
        reading_data[parameter] = row
        if row:
            latest_times.append(row.ts)
        configured = limits.get(parameter)
        if not configured or not row:
            factors.append({"factor_type": "current_parameter", "parameter": parameter,
                            "observed_value": row[1] if row else None,
                            "unit": configured.get("unit") if configured else default_unit,
                            "source_timestamp": row.ts if row else None,
                            "severity_contribution": "unknown", "evidence_quality": "unknown",
                            "explanation": "No active validated profile or fresh quality-approved observation is available."})
            continue
        channel_limits = [c.stale_threshold_seconds + c.stale_grace_seconds for c in channels
                          if c.parameter == parameter and c.status != "retired"]
        max_age = timedelta(seconds=max(channel_limits)) if channel_limits else default_max_age
        age = now - _utc(row.ts)
        if age > max_age:
            stale_parameters.add(parameter)
        severity = "unknown" if age > max_age else _classify(float(row[1]), configured)
        factors.append({"factor_type": "current_parameter", "parameter": parameter,
                        "observed_value": float(row[1]), "unit": configured.get("unit", default_unit),
                        "source_timestamp": row.ts, "severity_contribution": severity,
                        "evidence_quality": "medium" if age <= max_age else "unknown",
                        "explanation": (f"{parameter}={row[1]} {configured.get('unit', default_unit)}; configured classification {severity}; "
                                       f"observation at {_utc(row.ts).isoformat()}.")})
        good_earliest = rows[min(len(rows)-1, max(0, len(rows)//2))] if len(rows) >= 4 else None
        if good_earliest and severity in {"normal", "warning", "critical"}:
            prior = _classify(float(good_earliest[1]), configured)
            if ORDER.get(severity, -1) > ORDER.get(prior, -1):
                factors.append({"factor_type": "trend", "parameter": parameter, "observed_value": float(row[1]),
                                "unit": configured.get("unit", default_unit), "source_timestamp": row.ts,
                                "severity_contribution": "watch", "evidence_quality": "medium",
                                "explanation": "Recent observations worsened in configured classifications; this trend is descriptive, not causal."})
    # Reuse persisted outputs from the pond-specific anomaly/safety pipeline;
    # do not independently recompute a second anomaly score in the risk worker.
    anomaly_alerts = db.scalars(select(Alert).where(
        Alert.pond_id == pond_id, Alert.kind == "water", Alert.source.in_(["engine", "cold_start_rule"]),
        Alert.status.in_(["open", "acknowledged"]), Alert.end_ts >= since, Alert.start_ts <= now,
    ).order_by(Alert.start_ts, Alert.id)).all()
    for alert in anomaly_alerts:
        try:
            alert_evidence = json.loads(alert.explanation or "[]")
        except (TypeError, ValueError):
            alert_evidence = []
        factors.append({"factor_type": "anomaly_detection", "parameter": None,
                        "observed_value": None, "unit": None, "source_timestamp": alert.end_ts,
                        "severity_contribution": "critical" if alert.severity == "critical" else "watch",
                        "evidence_quality": "medium",
                        "explanation": "Active pond-specific anomaly or critical safety alert retained from the intelligence pipeline.",
                        "evidence": {"alert_id": alert.id, "source": alert.source,
                                     "severity": alert.severity, "alert_status": alert.status,
                                     "alert_explanation": alert_evidence}})
    known = [f["severity_contribution"] for f in factors if f["factor_type"] == "current_parameter" and f["severity_contribution"] != "unknown"]
    current = max(known, key=lambda x: ORDER[x]) if known else "unknown"
    if not profile:
        current = "unknown"
    elif any(f["severity_contribution"] == "unknown" for f in factors if f["factor_type"] == "current_parameter") and current == "normal":
        current = "unknown"
    elif current == "normal" and any(f["factor_type"] == "trend" for f in factors):
        current = "watch"
    if any(f["severity_contribution"] == "critical" for f in factors if f["factor_type"] == "anomaly_detection"):
        current = "critical"
    elif profile and current == "normal" and anomaly_alerts:
        current = "watch"

    # Reliability is independent of water risk. Reading rows have no sensor FK,
    # so channel health is pond/parameter evidence only.
    state_by_sensor = {s.sensor_id: s for s in db.scalars(select(SensorHealthState).where(
        SensorHealthState.sensor_id.in_([c.id for c in channels]) if channels else False)).all()}
    reliability = "reliable" if latest_times and len(latest_times) == len(PARAMETERS) else "unknown"
    bad = []
    active_parameters = {channel.parameter for channel in channels if channel.status != "retired"}
    if channels and set(PARAMETERS) - active_parameters:
        bad.append("missing_sensor_channel")
    for channel in channels:
        if channel.status == "retired" and channel.parameter in active_parameters:
            continue
        state = state_by_sensor.get(channel.id)
        health = state.status if state else "unknown"
        if channel.status in {"maintenance", "retired"} or channel.calibration_status in {"due", "overdue", "failed"} or health in {"degraded", "fault_suspected", "maintenance", "retired"}:
            bad.append(health if health != "unknown" else channel.calibration_status)
        if channel.parameter in reading_data and reading_data[channel.parameter] is None:
            bad.append("missing_measurement")
    gateway_states = db.scalars(select(GatewayHealthState).join(Device, Device.id == GatewayHealthState.device_id).where(
        Device.organization_id == organization_id, Device.pond_id == pond_id)).all()
    if any(g.status in {"offline", "stale"} for g in gateway_states):
        bad.append("gateway_unavailable")
    if bad:
        reliability = "unreliable" if any(v in {"fault_suspected", "failed", "retired", "offline"} for v in bad) else "degraded"
    elif stale_parameters:
        reliability = "degraded"
    elif not channels:
        reliability = "unknown"
    elif reliability == "unknown":
        reliability = "degraded"
    for channel in channels:
        state = state_by_sensor.get(channel.id)
        factors.append({"factor_type": "sensor_reliability", "parameter": channel.parameter,
                        "sensor_status": state.status if state else "unknown", "severity_contribution": "unknown",
                        "evidence_quality": "low" if bad else "medium",
                        "explanation": f"Sensor channel {channel.parameter} status={state.status if state else 'unknown'}, calibration={channel.calibration_status}. This affects evidence reliability, not water risk."})

    forecast_rows = db.scalars(select(ForecastRecord).where(
        ForecastRecord.organization_id == organization_id, ForecastRecord.pond_id == pond_id,
        ForecastRecord.target_timestamp > now).order_by(ForecastRecord.target_timestamp).limit(96)).all()
    forecast_levels = []
    forecast_times = []
    forecast_covered = set()
    forecast_unavailable = set()
    for record in forecast_rows:
        if record.quality_status not in ACCEPTED_FORECASTS:
            forecast_unavailable.add(record.parameter)
            factors.append({"factor_type": "forecast_availability", "parameter": record.parameter,
                            "forecast_horizon_hours": record.horizon_hours, "source_timestamp": record.target_timestamp,
                            "severity_contribution": "unknown", "evidence_quality": "low",
                            "explanation": f"Forecast excluded from actionable risk because quality_status={record.quality_status}.",
                            "evidence": {"quality_status": record.quality_status, "model_version": record.model_version}})
            continue
        if record.lower_bound is None or record.upper_bound is None:
            forecast_unavailable.add(record.parameter)
            factors.append({"factor_type": "forecast_availability", "parameter": record.parameter,
                            "forecast_horizon_hours": record.horizon_hours, "source_timestamp": record.target_timestamp,
                            "severity_contribution": "unknown", "evidence_quality": "low",
                            "explanation": "Forecast excluded because prediction interval bounds are missing."})
            continue
        if now - _utc(record.generated_at) > timedelta(hours=settings.risk_forecast_max_age_hours):
            forecast_unavailable.add(record.parameter)
            factors.append({"factor_type": "forecast_availability", "parameter": record.parameter,
                            "forecast_horizon_hours": record.horizon_hours, "source_timestamp": record.target_timestamp,
                            "severity_contribution": "unknown", "evidence_quality": "low",
                            "explanation": "Forecast excluded because it is stale."})
            continue
        configured = limits.get(record.parameter)
        if not configured or record.lower_bound is None:
            continue
        forecast_covered.add(record.parameter)
        bounds = [record.lower_bound, record.upper_bound]
        level = "normal"
        for bound in bounds:
            classification = _classify(float(bound), configured)
            if ORDER[classification] > ORDER[level]:
                level = classification
        if level != "normal":
            forecast_levels.append(level)
            forecast_times.append(record.generated_at)
            factors.append({"factor_type": "forecast_interval", "parameter": record.parameter,
                            "forecast_horizon_hours": record.horizon_hours, "forecast_lower": record.lower_bound,
                            "forecast_upper": record.upper_bound, "source_timestamp": record.target_timestamp,
                            "severity_contribution": level, "evidence_quality": "medium",
                            "explanation": f"Accepted {record.quality_status} interval overlaps a configured {level} region at the {record.horizon_hours}h horizon; this is a potential outcome, not certainty.",
                            "evidence": {"model_version": record.model_version, "interval_level": record.interval_level,
                                         "calibration_sample_count": record.calibration_sample_count}})
    forecast = max(forecast_levels, key=lambda x: ORDER[x]) if forecast_levels else (
        "normal" if profile and forecast_covered == set(PARAMETERS) and not forecast_unavailable else "unknown")
    # Simultaneous abnormalities are context only; no interaction score is added.
    abnormal = sorted({f["parameter"] for f in factors if f["factor_type"] == "current_parameter" and f["severity_contribution"] in {"warning", "critical"}})
    if len(abnormal) > 1:
        factors.append({"factor_type": "co_occurrence", "severity_contribution": "watch", "evidence_quality": "medium",
                        "explanation": "Multiple parameters are simultaneously outside configured ranges. Co-occurrence does not establish causation or add a numeric score.",
                        "evidence": {"parameters": abnormal}})
    if current == "critical":
        attention = "urgent_operator_attention"
    elif current == "warning":
        attention = "investigation"
    elif forecast in {"critical", "warning"} or reliability in {"degraded", "unreliable", "unknown"} or current == "unknown":
        attention = "additional_observation"
    else:
        attention = "routine_monitoring"
    watermark = max(latest_times, key=_utc) if latest_times else None
    forecast_watermark = max(forecast_times, key=_utc) if forecast_times else None
    input_obj = {"rule": RULE_VERSION, "profile": profile.id if profile else None,
                 "profile_version": profile.version if profile else None, "current": current,
                 "forecast": forecast, "reliability": reliability,
                 "readings": {p: [str(r.ts), r[1], r.quality] if r else None for p, r in reading_data.items()},
                 "forecasts": [(str(r.id), r.quality_status, r.lower_bound, r.upper_bound, str(r.generated_at)) for r in forecast_rows],
                 "anomaly_alerts": [(a.id, a.status, a.severity, str(a.updated_at)) for a in anomaly_alerts],
                 "sensors": sorted((str(c.id), c.status, c.calibration_status, state_by_sensor[c.id].status if c.id in state_by_sensor else "unknown") for c in channels)}
    fingerprint = hashlib.sha256(json.dumps(input_obj, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()
    existing = db.scalar(select(PondRiskAssessment).where(PondRiskAssessment.organization_id == organization_id,
        PondRiskAssessment.pond_id == pond_id, PondRiskAssessment.input_fingerprint == fingerprint))
    if existing:
        return existing
    assessment = PondRiskAssessment(organization_id=organization_id, pond_id=pond_id,
        profile_id=profile.id if profile else None, evaluated_at=now, current_risk=current,
        forecast_risk=forecast, reliability=reliability, operational_attention=attention,
        risk_score=None, rule_version=RULE_VERSION, profile_version=profile.version if profile else None,
        reading_watermark=watermark, forecast_watermark=forecast_watermark,
        input_fingerprint=fingerprint, evidence_summary=json.dumps(input_obj, sort_keys=True, default=str))
    db.add(assessment)
    db.flush()
    for factor in factors:
        db.add(PondRiskFactor(assessment_id=assessment.id, factor_type=factor["factor_type"],
            parameter=factor.get("parameter"), observed_value=factor.get("observed_value"),
            unit=factor.get("unit"), source_timestamp=factor.get("source_timestamp"),
            forecast_horizon_hours=factor.get("forecast_horizon_hours"), forecast_lower=factor.get("forecast_lower"),
            forecast_upper=factor.get("forecast_upper"), sensor_status=factor.get("sensor_status"),
            severity_contribution=factor["severity_contribution"], evidence_quality=factor["evidence_quality"],
            explanation=factor["explanation"], evidence=json.dumps(factor.get("evidence", {}), sort_keys=True)))
    new_recommendations = []
    for rec in _recommendations(factors, current, forecast, reliability):
        recommendation = dict(rec)
        recommendation["evidence"] = json.dumps(recommendation["evidence"], sort_keys=True, default=str)
        row = PondRiskRecommendation(assessment_id=assessment.id, **recommendation)
        db.add(row)
        db.flush()
        new_recommendations.append(row)
    _event_updates(db, organization_id, pond, assessment, factors, now)
    if new_recommendations:
        from .notifications import notify_recommendation
        for recommendation in new_recommendations:
            notify_recommendation(db, organization_id, pond_id,
                recommendation_id=recommendation.id, code=recommendation.code,
                priority=recommendation.priority, now=now)
    db.commit()
    db.refresh(assessment)
    return assessment
