"""Deterministic, parameter-aware diagnostics for physical sensor channels.

Thresholds for probe stuckness, rate-of-change and noise are deliberately
disabled until an operator supplies probe-specific tolerances. Their units and
limits depend on hardware and installation conditions.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
from statistics import median
from typing import Iterable
from uuid import UUID

from aquasentinel_ml.config import VALID_RANGE

from ..models import SensorCalibration, SensorChannel

READING_FIELD = {
    "dissolved_oxygen": "dissolved_oxygen",
    "ph": "ph",
    "temperature": "temperature",
    "ammonia": "ammonia_tan",
}


@dataclass(frozen=True)
class DiagnosticResult:
    sensor_id: UUID
    fault_type: str
    severity: str
    evidence: dict
    observed_value: float | None
    threshold: float | int | str | None
    evaluated_at: datetime
    confidence: float
    requires_operator_action: bool
    consecutive_required: int = 1


@dataclass(frozen=True)
class SensorAnalysis:
    results: tuple[DiagnosticResult, ...]
    last_received_at: datetime | None
    last_valid_at: datetime | None
    consecutive_missing: int
    valid_count: int
    total_count: int
    valid_ratio: float | None
    confidence: float
    score: float | None
    sufficient_data: bool


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _value_is_valid(channel: SensorChannel, value: float | None) -> bool:
    if value is None or not math.isfinite(float(value)):
        return False
    low, high = VALID_RANGE[READING_FIELD[channel.parameter]]
    if float(value) < low or float(value) > high:
        return False
    if channel.measurement_min is not None and float(value) < channel.measurement_min:
        return False
    if channel.measurement_max is not None and float(value) > channel.measurement_max:
        return False
    return True


def diagnose_sensor(
    channel: SensorChannel,
    samples: Iterable[tuple[datetime, float | None, str]],
    calibration: SensorCalibration | None,
    now: datetime,
    *,
    minimum_samples: int = 8,
    calibration_due_warning_days: int = 14,
) -> SensorAnalysis:
    """Analyze one bounded, time-ordered window of (timestamp, value, row quality)."""
    now = _utc(now)
    ordered = sorted(((_utc(ts), value, quality) for ts, value, quality in samples), key=lambda item: item[0])
    values = [(ts, float(value)) for ts, value, _ in ordered if _value_is_valid(channel, value)]
    last_received = ordered[-1][0] if ordered else None
    last_valid = values[-1][0] if values else None
    valid_ratio = len(values) / len(ordered) if ordered else None
    sufficient = len(values) >= minimum_samples
    confidence = min(1.0, len(values) / max(minimum_samples, 1)) * (valid_ratio or 0.0)
    results: list[DiagnosticResult] = []

    def add(fault_type: str, severity: str, evidence: dict, observed=None, threshold=None,
            confidence_value=0.75, action=True, consecutive=1):
        results.append(DiagnosticResult(channel.id, fault_type, severity, evidence, observed,
                                        threshold, now, min(1.0, max(0.0, confidence_value)), action, consecutive))

    raw_age = (now - last_received).total_seconds() if last_received else None
    stale_after = channel.stale_threshold_seconds + channel.stale_grace_seconds
    if raw_age is None or raw_age > stale_after:
        add("stale_readings", "warning", {
            "last_received_at": last_received.isoformat() if last_received else None,
            "age_seconds": round(raw_age, 1) if raw_age is not None else None,
            "sampling_interval_seconds": channel.expected_sampling_interval_seconds,
            "grace_seconds": channel.stale_grace_seconds,
        }, observed=raw_age, threshold=stale_after, confidence_value=0.95 if last_received else 0.25)
    valid_age = (now - last_valid).total_seconds() if last_valid else None
    if last_received is not None and (valid_age is None or valid_age > stale_after):
        add("stale_valid_measurement", "warning", {
            "last_received_at": last_received.isoformat(),
            "last_valid_sample_at": last_valid.isoformat() if last_valid else None,
            "valid_sample_age_seconds": round(valid_age, 1) if valid_age is not None else None,
            "stale_threshold_seconds": stale_after,
            "note": "Telemetry is arriving but no fresh valid measurement is available.",
        }, observed=valid_age, threshold=stale_after,
            confidence_value=0.9 if last_valid else 0.65)

    missing_streak = 0
    for _ts, value, _quality in reversed(ordered):
        if value is None:
            missing_streak += 1
        else:
            break
    if missing_streak >= 2:
        add("missing_measurement", "warning", {
            "consecutive_null_samples": missing_streak,
            "last_received_at": last_received.isoformat() if last_received else None,
        }, observed=missing_streak, threshold=2, confidence_value=min(0.95, 0.55 + missing_streak * 0.08))

    if len(ordered) >= 2:
        previous_at, latest_at = ordered[-2][0], ordered[-1][0]
        latest_gap = (latest_at - previous_at).total_seconds()
        allowed_gap = channel.expected_sampling_interval_seconds + channel.stale_grace_seconds
        if latest_gap > allowed_gap:
            absent = max(1, int((latest_gap - channel.stale_grace_seconds) // channel.expected_sampling_interval_seconds) - 1)
            add("reading_not_received", "warning", {
                "previous_sample_at": previous_at.isoformat(), "latest_sample_at": latest_at.isoformat(),
                "gap_seconds": round(latest_gap, 1), "estimated_missing_intervals": absent,
                "sampling_interval_seconds": channel.expected_sampling_interval_seconds,
            }, observed=latest_gap, threshold=allowed_gap, confidence_value=0.85)

    invalid_samples = [(ts, float(value)) for ts, value, _quality in ordered
                       if value is not None and not _value_is_valid(channel, value)]
    if invalid_samples:
        ts, observed = invalid_samples[-1]
        low, high = VALID_RANGE[READING_FIELD[channel.parameter]]
        allowed_min = max(low, channel.measurement_min) if channel.measurement_min is not None else low
        allowed_max = min(high, channel.measurement_max) if channel.measurement_max is not None else high
        add("invalid_range", "warning", {
            "sample_at": ts.isoformat(), "allowed_min": allowed_min, "allowed_max": allowed_max,
            "stored_quality": next((q for t, v, q in ordered if t == ts and v == observed), "unknown"),
        }, observed=observed, threshold=f"[{allowed_min}, {allowed_max}]", confidence_value=0.98)

    if (channel.stuck_tolerance is not None and len(values) >= channel.stuck_min_samples
            and (values[-1][0] - values[-channel.stuck_min_samples][0]).total_seconds() >= channel.stuck_min_duration_seconds):
        window = values[-channel.stuck_min_samples:]
        spread = max(value for _, value in window) - min(value for _, value in window)
        if spread <= channel.stuck_tolerance:
            add("stuck_reading", "warning", {
                "sample_count": len(window), "duration_seconds": round((window[-1][0] - window[0][0]).total_seconds(), 1),
                "range": round(spread, 8), "tolerance": channel.stuck_tolerance,
                "note": "Stable pond conditions can resemble a stuck probe; operator confirmation is required.",
            }, observed=spread, threshold=channel.stuck_tolerance, confidence_value=0.65,
                consecutive=channel.stuck_consecutive_evaluations)

    if channel.max_rate_per_minute is not None and len(values) >= 2:
        (t0, v0), (t1, v1) = values[-2:]
        elapsed_minutes = (t1 - t0).total_seconds() / 60.0
        if elapsed_minutes > 0:
            rate = abs(v1 - v0) / elapsed_minutes
            if rate > channel.max_rate_per_minute:
                add("rate_of_change", "warning", {
                    "from_at": t0.isoformat(), "to_at": t1.isoformat(), "elapsed_minutes": round(elapsed_minutes, 4),
                    "from_value": v0, "to_value": v1, "absolute_rate_per_minute": rate,
                    "note": "Possible sensor spike; original measurement is retained and water-quality rules still run.",
                }, observed=rate, threshold=channel.max_rate_per_minute, confidence_value=0.7,
                    consecutive=channel.rate_consecutive_evaluations)

    if (channel.noise_mad_limit is not None and len(values) >= channel.noise_min_samples
            and (values[-1][0] - values[-channel.noise_min_samples][0]).total_seconds() >= channel.noise_min_duration_seconds):
        noise_values = [value for _, value in values[-channel.noise_min_samples:]]
        center = median(noise_values)
        mad = median([abs(value - center) for value in noise_values])
        if mad > channel.noise_mad_limit:
            add("excessive_noise", "warning", {
                "sample_count": len(noise_values), "median": center, "median_absolute_deviation": mad,
                "duration_seconds": round((values[-1][0] - values[-channel.noise_min_samples][0]).total_seconds(), 1),
                "note": "Robust rolling spread exceeded the channel-specific configured limit.",
            }, observed=mad, threshold=channel.noise_mad_limit, confidence_value=0.7)

    due = channel.calibration_due_date
    if channel.calibration_status == "failed":
        add("calibration_failed", "warning", {"calibration_date": channel.calibration_date.isoformat() if channel.calibration_date else None}, confidence_value=1.0)
    elif due is not None:
        days_remaining = (due.date() - now.date()).days
        if due <= now:
            add("calibration_overdue", "warning", {"due_date": due.isoformat(), "days_overdue": abs(days_remaining)},
                observed=days_remaining, threshold=0, confidence_value=1.0)
        elif days_remaining <= calibration_due_warning_days:
            add("calibration_due", "info", {"due_date": due.isoformat(), "days_remaining": days_remaining},
                observed=days_remaining, threshold=calibration_due_warning_days, confidence_value=1.0, action=False)

    if calibration and calibration.reference_value is not None and calibration.observed_value is not None and calibration.tolerance is not None:
        difference = abs(calibration.observed_value - calibration.reference_value)
        if difference > calibration.tolerance:
            add("calibration_drift", "warning", {
                "calibration_id": str(calibration.id), "reference_value": calibration.reference_value,
                "observed_value": calibration.observed_value, "absolute_difference": difference,
                "tolerance": calibration.tolerance,
            }, observed=difference, threshold=calibration.tolerance, confidence_value=1.0)

    # Penalties are bounded. Correlated stuck/rate/noise indications share one
    # anomaly penalty, rather than being summed three times.
    freshness_penalty = 0.0
    if valid_age is None:
        freshness_penalty = 25.0
    elif valid_age > stale_after:
        freshness_penalty = min(25.0, 25.0 * (valid_age - stale_after) / max(channel.stale_threshold_seconds, 1))
    valid_penalty = 30.0 * (1.0 - valid_ratio) if valid_ratio is not None else 30.0
    missing_penalty = min(15.0, 5.0 * missing_streak)
    anomaly_penalty = 15.0 if any(r.fault_type in {"stuck_reading", "rate_of_change", "excessive_noise"} for r in results) else 0.0
    calibration_penalty = 15.0 if channel.calibration_status == "failed" else 12.0 if any(r.fault_type == "calibration_overdue" for r in results) else 6.0 if any(r.fault_type == "calibration_due" for r in results) else 0.0
    score = round(max(0.0, min(100.0, 100.0 - freshness_penalty - valid_penalty - missing_penalty - anomaly_penalty - calibration_penalty)), 1) if sufficient else None
    return SensorAnalysis(tuple(results), last_received, last_valid, missing_streak, len(values), len(ordered),
                          valid_ratio, round(confidence, 3), score, sufficient)


def diagnostic_payload(result: DiagnosticResult) -> dict:
    return {
        "sensor_id": str(result.sensor_id), "fault_type": result.fault_type,
        "severity": result.severity, "evidence": result.evidence,
        "observed_value": result.observed_value, "threshold": result.threshold,
        "evaluation_timestamp": result.evaluated_at.isoformat(),
        "confidence": result.confidence, "operator_action_required": result.requires_operator_action,
    }
