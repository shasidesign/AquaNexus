"""Explainable short-horizon forecasting with chronological qualification.

The implementation deliberately serializes linear coefficients as JSON rather
than using pickle/joblib. Artifacts therefore contain data, not executable code.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import math
from typing import Any

import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge
from sklearn.preprocessing import StandardScaler

from .config import VALID_RANGE

FEATURE_VERSION = "aqn-water-features-v2"
FORECAST_MODEL_VERSION = "aqn-ridge-v1"
DEFAULT_HORIZONS_HOURS = (1, 6, 24)
PARAMETER_COLUMNS = {
    "dissolved_oxygen": "dissolved_oxygen",
    "ph": "ph",
    "temperature": "temperature",
    "ammonia": "ammonia_tan",
}
FEATURE_NAMES = (
    "lag_1", "lag_2", "lag_4", "mean_4", "median_4", "std_4",
    "mean_12", "median_12", "std_12", "min_12", "max_12", "trend_per_hour",
    "hour_sin", "hour_cos", "weekday_sin", "weekday_cos", "gap_ratio",
    "coverage_12",
)


@dataclass(frozen=True)
class ForecastDataset:
    x: np.ndarray
    y: np.ndarray
    origins: pd.DatetimeIndex
    target_times: pd.DatetimeIndex
    persistence: np.ndarray
    seasonal: np.ndarray
    cadence_seconds: float
    source_samples: int
    target_samples: int
    valid_coverage: float
    horizon_hours: int


def _utc_timestamps(values) -> pd.DatetimeIndex:
    return pd.DatetimeIndex(pd.to_datetime(values, utc=True, errors="coerce"))


def infer_sampling_interval(timestamps, *, default_seconds: float | None = None) -> float | None:
    """Return median normal cadence, excluding multi-cadence gaps and duplicates."""
    ts = _utc_timestamps(timestamps).dropna().sort_values().unique()
    encoded = ts.as_unit("ns").asi8 if hasattr(ts, "as_unit") else ts.asi8
    deltas = np.diff(encoded) / 1e9
    deltas = deltas[np.isfinite(deltas) & (deltas > 0)]
    if not len(deltas):
        return default_seconds
    median = float(np.median(deltas))
    normal = deltas[deltas <= max(median * 4.0, median + 1.0)]
    if not len(normal):
        return default_seconds
    return float(np.median(normal))


def preprocess_history(
    frame: pd.DataFrame,
    parameter: str,
    *,
    excluded_intervals: list[tuple[Any, Any]] | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Normalize and filter one pond/parameter without modifying stored readings.

    Missing and invalid samples are dropped, never forward-filled. Fault intervals
    are removed inclusively. Duplicate timestamps keep the last source row.
    """
    if parameter not in PARAMETER_COLUMNS:
        raise ValueError(f"unsupported forecast parameter: {parameter}")
    column = PARAMETER_COLUMNS[parameter]
    if "timestamp" not in frame or column not in frame:
        raise ValueError(f"history requires timestamp and {column}")
    data = pd.DataFrame({"timestamp": _utc_timestamps(frame["timestamp"]),
                         "value": pd.to_numeric(frame[column], errors="coerce")})
    if "quality" in frame:
        data["quality"] = frame["quality"].astype("string")
    else:
        data["quality"] = "ok"
    data = data.dropna(subset=["timestamp"]).sort_values("timestamp")
    duplicates = int(data.duplicated("timestamp", keep="last").sum())
    data = data.drop_duplicates("timestamp", keep="last").reset_index(drop=True)
    lo, hi = VALID_RANGE[column]
    valid = data["value"].notna() & np.isfinite(data["value"].astype(float))
    valid &= data["value"].between(lo, hi, inclusive="both") & data["quality"].eq("ok")
    before = len(data)
    data = data.loc[valid].copy()
    for start, end in excluded_intervals or []:
        start, end = pd.Timestamp(start), pd.Timestamp(end)
        start = start.tz_localize("UTC") if start.tzinfo is None else start.tz_convert("UTC")
        end = end.tz_localize("UTC") if end.tzinfo is None else end.tz_convert("UTC")
        data = data.loc[~data["timestamp"].between(start, end, inclusive="both")]
    data = data.reset_index(drop=True)
    cadence = infer_sampling_interval(data["timestamp"])
    expected = max(before, 1)
    quality = {
        "source_rows": before,
        "valid_rows": len(data),
        "duplicate_rows": duplicates,
        "invalid_or_missing_rows": before - int(valid.sum()),
        "excluded_fault_interval_rows": int(valid.sum()) - len(data),
        "valid_coverage": len(data) / expected,
        "sampling_interval_seconds": cadence,
    }
    return data, quality


def _features(values: np.ndarray, timestamps: pd.DatetimeIndex, cadence: float, index: int) -> np.ndarray:
    end = index + 1
    hist = values[max(0, end - 12):end]
    ts = timestamps[index]
    recent4 = hist[-4:]
    feature_ts = timestamps[max(0, end - len(hist)):end]
    encoded = feature_ts.as_unit("ns").asi8 if hasattr(feature_ts, "as_unit") else feature_ts.asi8
    xhours = encoded / 3.6e12
    trend = float(np.polyfit(xhours, hist, 1)[0]) if len(hist) >= 3 and np.ptp(xhours) > 0 else 0.0
    previous_gap = ((timestamps[index] - timestamps[index - 1]).total_seconds()
                    if index > 0 else cadence)
    hour = ts.hour + ts.minute / 60 + ts.second / 3600
    weekday = ts.day_of_week + hour / 24
    weekly_supported = (ts - timestamps[0]).total_seconds() >= 14 * 86400
    features = [values[index], values[index - 1], values[index - 3],
        float(np.mean(recent4)), float(np.median(recent4)), float(np.std(recent4, ddof=1)) if len(recent4) > 1 else 0.0,
        float(np.mean(hist)), float(np.median(hist)), float(np.std(hist, ddof=1)) if len(hist) > 1 else 0.0,
        float(np.min(hist)), float(np.max(hist)), trend,
        math.sin(2 * math.pi * hour / 24), math.cos(2 * math.pi * hour / 24),
        math.sin(2 * math.pi * weekday / 7) if weekly_supported else 0.0,
        math.cos(2 * math.pi * weekday / 7) if weekly_supported else 0.0,
        min(previous_gap / max(cadence, 1.0), 100.0),
        min(len(hist) / max(1.0, (timestamps[index] - timestamps[max(0, end - len(hist))]).total_seconds() / max(cadence, 1.0) + 1.0), 1.0)]
    return np.asarray(features, dtype=np.float64)


def build_forecast_dataset(
    clean: pd.DataFrame,
    horizon_hours: int,
    *,
    cadence_seconds: float | None = None,
) -> ForecastDataset | None:
    if horizon_hours not in DEFAULT_HORIZONS_HOURS:
        raise ValueError(f"unsupported forecast horizon: {horizon_hours}")
    ts = _utc_timestamps(clean["timestamp"])
    values = clean["value"].to_numpy(dtype=np.float64)
    cadence = cadence_seconds or infer_sampling_interval(ts)
    if cadence is None or not len(values) or horizon_hours * 3600 < 2 * cadence:
        return None
    target_delta = pd.Timedelta(hours=horizon_hours)
    tolerance = pd.Timedelta(seconds=min(cadence * 0.5, horizon_hours * 3600 * 0.2))
    x_rows, ys, origins, targets, persistence, seasonal = [], [], [], [], [], []
    for i in range(3, len(values) - 1):
        target = ts[i] + target_delta
        j = int(ts.searchsorted(target))
        candidates = [candidate for candidate in (j - 1, j) if 0 <= candidate < len(ts)]
        if not candidates:
            continue
        nearest = min(candidates, key=lambda k: abs((ts[k] - target).total_seconds()))
        if abs(ts[nearest] - target) > tolerance:
            continue
        x_rows.append(_features(values, ts, cadence, i))
        ys.append(values[nearest])
        origins.append(ts[i]); targets.append(ts[nearest]); persistence.append(values[i])
        seasonal_time = target - pd.Timedelta(hours=24)
        sj = int(ts.searchsorted(seasonal_time))
        season_candidates = [candidate for candidate in (sj - 1, sj) if 0 <= candidate < len(ts)]
        season_index = min(season_candidates, key=lambda k: abs(ts[k] - seasonal_time)) if season_candidates else None
        if season_index is not None and abs(ts[season_index] - seasonal_time) <= pd.Timedelta(seconds=cadence * 0.5):
            seasonal.append(values[season_index])
        else:
            seasonal.append(np.nan)
    if not x_rows:
        return None
    span_seconds = (ts[-1] - ts[0]).total_seconds() if len(ts) > 1 else 0.0
    valid_coverage = min(1.0, len(ts) / max(span_seconds / cadence + 1, 1.0))
    return ForecastDataset(np.vstack(x_rows), np.asarray(ys), pd.DatetimeIndex(origins),
        pd.DatetimeIndex(targets), np.asarray(persistence), np.asarray(seasonal),
        cadence, len(clean), len(ys), valid_coverage, horizon_hours)


def _metrics(actual: np.ndarray, predicted: np.ndarray) -> dict[str, float | int]:
    errors = np.asarray(predicted, dtype=float) - np.asarray(actual, dtype=float)
    mae = float(np.mean(np.abs(errors)))
    rmse = float(np.sqrt(np.mean(errors ** 2)))
    scale = float(np.quantile(actual, 0.95) - np.quantile(actual, 0.05)) if len(actual) else 0.0
    normalized = mae / max(scale, abs(float(np.median(actual))) * 0.01, 1e-6)
    return {"mae": mae, "rmse": rmse, "normalized_mae": float(normalized), "sample_count": len(actual)}


def _ridge_fit(x: np.ndarray, y: np.ndarray, alpha: float = 1.0) -> dict[str, Any]:
    scaler = StandardScaler().fit(x)
    transformed = scaler.transform(x)
    model = Ridge(alpha=alpha).fit(transformed, y)
    return {"algorithm": "ridge", "model_version": FORECAST_MODEL_VERSION,
        "feature_version": FEATURE_VERSION, "alpha": alpha,
        "scale_mean": scaler.mean_.tolist(), "scale_scale": scaler.scale_.tolist(),
        "coefficients": model.coef_.tolist(), "intercept": float(model.intercept_),
        "feature_names": list(FEATURE_NAMES)}


def predict_artifact(artifact: dict[str, Any], x: np.ndarray) -> np.ndarray:
    if artifact.get("algorithm") != "ridge" or artifact.get("feature_version") != FEATURE_VERSION:
        raise ValueError("unsupported or incompatible forecast artifact")
    mean = np.asarray(artifact["scale_mean"], dtype=float)
    scale = np.asarray(artifact["scale_scale"], dtype=float)
    coef = np.asarray(artifact["coefficients"], dtype=float)
    if x.shape[-1] != len(FEATURE_NAMES) or mean.shape != coef.shape or scale.shape != coef.shape:
        raise ValueError("forecast artifact shape is invalid")
    return ((np.asarray(x, dtype=float) - mean) / scale) @ coef + float(artifact["intercept"])


def _rolling_splits(times: pd.DatetimeIndex, start: int, end: int, horizon: pd.Timedelta, folds: int = 3):
    region = np.arange(start, end)
    if len(region) < folds * 3:
        return []
    blocks = np.array_split(region, folds)
    return [(block[0], block[-1] + 1) for block in blocks if len(block)]


def train_qualify(
    dataset: ForecastDataset,
    *,
    min_samples: int = 96,
    min_improvement: float = 0.05,
    interval_level: float = 0.9,
    minimum_cv_folds: int = 3,
) -> dict[str, Any]:
    """Select persistence or Ridge using expanding-window CV and a later holdout.

    The final 20% is held out from all selection and conformal calibration. The
    preceding 15% calibrates residual intervals; rolling CV is contained in the
    first 65%. Horizons are excluded from training at each origin to prevent
    temporal leakage.
    """
    n = len(dataset.y)
    split_train = int(n * 0.55)
    split_cal = int(n * 0.75)
    split_test = int(n * 0.80)
    horizon = pd.Timedelta(hours=dataset.horizon_hours)
    if n < max(min_samples, 20) or split_train < 15 or split_cal - split_train < 5 or n - split_test < 5:
        return {"status": "insufficient_data", "reason": "not_enough_temporal_samples",
                "sample_count": n, "minimum_samples": min_samples, "algorithm": None,
                "validation_metrics": {}, "test_metrics": {}, "interval": {"level": interval_level,
                "calibration_samples": 0, "radius": None, "coverage": None}}

    cv_splits = _rolling_splits(dataset.origins, max(12, split_train // 3), split_train, horizon, minimum_cv_folds)
    persistence_errors, seasonal_errors, ridge_errors = [], [], []
    fold_metrics = []
    for start, stop in cv_splits:
        train_cutoff = dataset.origins[start]
        train_idx = np.flatnonzero(dataset.target_times[:start] <= train_cutoff)
        test_idx = np.arange(start, stop)
        if len(train_idx) < max(12, min_samples // 3):
            continue
        baseline_metrics = _metrics(dataset.y[test_idx], dataset.persistence[test_idx])
        persistence_errors.extend(np.abs(dataset.y[test_idx] - dataset.persistence[test_idx]).tolist())
        seasonal_mask = np.isfinite(dataset.seasonal[test_idx])
        if seasonal_mask.any():
            seasonal_errors.extend(np.abs(dataset.y[test_idx][seasonal_mask] - dataset.seasonal[test_idx][seasonal_mask]).tolist())
        artifact = _ridge_fit(dataset.x[train_idx], dataset.y[train_idx])
        predictions = predict_artifact(artifact, dataset.x[test_idx])
        ridge_metrics = _metrics(dataset.y[test_idx], predictions)
        ridge_errors.extend(np.abs(dataset.y[test_idx] - predictions).tolist())
        fold_metrics.append({"persistence": baseline_metrics, "ridge": ridge_metrics,
                             "train_count": len(train_idx), "test_count": len(test_idx),
                             "max_training_origin": dataset.origins[train_idx].max().isoformat(),
                             "max_training_target": dataset.target_times[train_idx].max().isoformat(),
                             "first_test_origin": dataset.origins[test_idx[0]].isoformat()})
    if len(fold_metrics) < minimum_cv_folds:
        return {"status": "validation_failed", "reason": "insufficient_expanding_window_folds",
                "sample_count": n, "minimum_samples": min_samples, "algorithm": "persistence",
                "validation_metrics": {"fold_count": len(fold_metrics)}, "test_metrics": {},
                "interval": {"level": interval_level, "calibration_samples": 0, "radius": None, "coverage": None}}

    seasonal_supported = (len(dataset.origins) and
                          (dataset.origins[-1] - dataset.origins[0]).total_seconds() >= 3 * 86400 and
                          len(seasonal_errors) >= len(persistence_errors) * 0.5)
    baseline_algorithm = "seasonal_naive" if seasonal_supported and np.mean(seasonal_errors) < np.mean(persistence_errors) else "persistence"
    validation_baseline = float(np.mean(seasonal_errors) if baseline_algorithm == "seasonal_naive" else np.mean(persistence_errors))
    validation_ridge = float(np.mean(ridge_errors))
    ridge_improvement = ((validation_baseline - validation_ridge) / validation_baseline
                         if validation_baseline > 1e-9 else 0.0)
    ridge_qualified = (validation_baseline > 1e-9 and validation_ridge < validation_baseline
                       and ridge_improvement >= min_improvement)
    algorithm = "ridge" if ridge_qualified else baseline_algorithm
    fit_idx = np.arange(split_train)
    test_idx = np.arange(split_test, n)
    calibration_idx = np.arange(split_train, split_cal)
    fit_idx = fit_idx[dataset.target_times[fit_idx] <= dataset.origins[split_train]]
    calibration_idx = calibration_idx[
        dataset.target_times[calibration_idx] <= dataset.origins[test_idx[0]]
    ]
    if len(fit_idx) < max(12, min_samples // 3):
        return {"status": "validation_failed", "reason": "temporal_gap_left_too_few_training_samples",
                "sample_count": n, "minimum_samples": min_samples, "algorithm": "persistence",
                "validation_metrics": {}, "test_metrics": {},
                "interval": {"level": interval_level, "calibration_samples": 0, "radius": None, "coverage": None}}
    if len(calibration_idx) < 5:
        return {"status": "validation_failed", "reason": "temporal_gap_left_too_few_calibration_samples",
                "sample_count": n, "minimum_samples": min_samples, "algorithm": "persistence",
                "validation_metrics": {}, "test_metrics": {},
                "interval": {"level": interval_level, "calibration_samples": len(calibration_idx), "radius": None, "coverage": None}}
    artifact = _ridge_fit(dataset.x[fit_idx], dataset.y[fit_idx]) if algorithm == "ridge" else {
        "algorithm": algorithm, "model_version": f"{algorithm}-v1", "feature_version": FEATURE_VERSION,
        "feature_names": list(FEATURE_NAMES)}
    if algorithm == "ridge":
        calibrate_pred = predict_artifact(artifact, dataset.x[calibration_idx])
        test_pred = predict_artifact(artifact, dataset.x[test_idx])
    elif algorithm == "seasonal_naive":
        calibrate_pred = dataset.seasonal[calibration_idx]
        test_pred = dataset.seasonal[test_idx]
        cal_ok, test_ok = np.isfinite(calibrate_pred), np.isfinite(test_pred)
        if not cal_ok.all() or not test_ok.all():
            algorithm = "persistence"
            artifact = {"algorithm": "persistence", "model_version": "persistence-v1",
                        "feature_version": FEATURE_VERSION, "feature_names": list(FEATURE_NAMES)}
            calibrate_pred, test_pred = dataset.persistence[calibration_idx], dataset.persistence[test_idx]
    else:
        calibrate_pred = dataset.persistence[calibration_idx]
        test_pred = dataset.persistence[test_idx]
    residuals = np.abs(dataset.y[calibration_idx] - calibrate_pred)
    # Finite-sample split-conformal absolute residual quantile.
    q = min(1.0, math.ceil((len(residuals) + 1) * interval_level) / len(residuals))
    radius = float(np.quantile(residuals, q, method="higher"))
    test_metrics = _metrics(dataset.y[test_idx], test_pred)
    lower = test_pred - radius
    upper = test_pred + radius
    coverage = float(np.mean((dataset.y[test_idx] >= lower) & (dataset.y[test_idx] <= upper)))
    # Refit the selected model on all observed supervised samples for current forecasts.
    if algorithm == "ridge":
        artifact = _ridge_fit(dataset.x, dataset.y)
    artifact.update({"horizon_hours": dataset.horizon_hours,
                     "calibration_radius": radius, "interval_level": interval_level,
                     "calibration_samples": len(residuals)})
    return {"status": "qualified" if ridge_qualified else "baseline", "algorithm": algorithm,
        "reason": None if ridge_qualified else "ridge_did_not_beat_persistence_threshold",
        "sample_count": n, "training_sample_count": len(dataset.y), "fit_sample_count": len(fit_idx),
        "validation_metrics": {"fold_count": len(fold_metrics),
            "selected_baseline": baseline_algorithm,
            "persistence_mae": float(np.mean(persistence_errors)),
            "seasonal_naive_mae": float(np.mean(seasonal_errors)) if seasonal_errors else None,
            "selected_baseline_mae": validation_baseline, "ridge_mae": validation_ridge,
            "ridge_improvement": ridge_improvement,
            "folds": fold_metrics},
        "test_metrics": {**test_metrics, "baseline_mae": _metrics(dataset.y[test_idx],
                         dataset.seasonal[test_idx] if algorithm == "seasonal_naive" else dataset.persistence[test_idx])["mae"],
                         "interval_coverage": coverage, "interval_level": interval_level},
        "interval": {"level": interval_level, "calibration_samples": len(residuals),
                     "radius": radius, "coverage": coverage,
                     "last_calibration_origin": dataset.origins[calibration_idx[-1]].isoformat(),
                     "last_calibration_target": dataset.target_times[calibration_idx[-1]].isoformat(),
                     "first_test_origin": dataset.origins[test_idx[0]].isoformat(),
                     "temporal_gap_hours": dataset.horizon_hours},
        "artifact": artifact}


def predict_values(artifact: dict[str, Any], x: np.ndarray, last_value: float,
                  *, seasonal_value: float | None = None) -> np.ndarray:
    if artifact.get("algorithm") == "persistence":
        return np.full(len(x), float(last_value), dtype=float)
    if artifact.get("algorithm") == "seasonal_naive":
        if seasonal_value is None:
            raise ValueError("seasonal-naive prediction requires the aligned previous-day observation")
        return np.full(len(x), float(seasonal_value), dtype=float)
    return predict_artifact(artifact, x)


def latest_feature_row(clean: pd.DataFrame, cadence_seconds: float) -> np.ndarray:
    if len(clean) < 4:
        raise ValueError("at least four valid observations are required for forecast features")
    ts = _utc_timestamps(clean["timestamp"])
    values = clean["value"].to_numpy(dtype=np.float64)
    return _features(values, ts, cadence_seconds, len(values) - 1).reshape(1, -1)


def seasonal_naive_value(clean: pd.DataFrame, target_timestamp, cadence_seconds: float) -> float | None:
    """Return the previous-day observation only when it is within half a cadence."""
    if len(clean) < 3 or (pd.Timestamp(clean["timestamp"].iloc[-1]) - pd.Timestamp(clean["timestamp"].iloc[0])).total_seconds() < 3 * 86400:
        return None
    ts = _utc_timestamps(clean["timestamp"])
    target = pd.Timestamp(target_timestamp)
    target = target.tz_localize("UTC") if target.tzinfo is None else target.tz_convert("UTC")
    wanted = target - pd.Timedelta(hours=24)
    index = int(ts.searchsorted(wanted))
    candidates = [candidate for candidate in (index - 1, index) if 0 <= candidate < len(ts)]
    if not candidates:
        return None
    nearest = min(candidates, key=lambda candidate: abs(ts[candidate] - wanted))
    if abs(ts[nearest] - wanted) > pd.Timedelta(seconds=cadence_seconds * 0.5):
        return None
    return float(clean["value"].iloc[nearest])
