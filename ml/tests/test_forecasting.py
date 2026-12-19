import json

import numpy as np
import pandas as pd

from aquasentinel_ml.forecasting import (
    DEFAULT_HORIZONS_HOURS,
    ForecastDataset,
    build_forecast_dataset,
    infer_sampling_interval,
    latest_feature_row,
    predict_artifact,
    predict_values,
    preprocess_history,
    train_qualify,
)


def _history(periods=2400):
    ts = pd.date_range("2026-01-01", periods=periods, freq="15min", tz="UTC")
    x = np.arange(periods)
    values = 6.5 + 0.8 * np.sin(2 * np.pi * x / 96) + 0.15 * np.sin(2 * np.pi * x / (96 * 7)) + 0.0001 * x
    return pd.DataFrame({"timestamp": ts, "dissolved_oxygen": values, "quality": "ok"})


def test_preprocessing_deduplicates_filters_invalid_and_fault_intervals_without_filling():
    source = pd.DataFrame({
        "timestamp": ["2026-01-01T00:00:00Z", "2026-01-01T00:15:00Z", "2026-01-01T00:15:00Z",
                      "2026-01-01T00:30:00Z", "2026-01-01T00:45:00Z"],
        "dissolved_oxygen": [6.0, 7.0, 8.0, 30.0, None],
        "quality": ["ok", "ok", "ok", "invalid_range", "missing"],
    })
    clean, summary = preprocess_history(source, "dissolved_oxygen")
    assert clean["value"].tolist() == [6.0, 8.0]
    assert summary["duplicate_rows"] == 1
    assert summary["invalid_or_missing_rows"] == 2
    assert summary["sampling_interval_seconds"] == 900
    assert len(clean) == 2  # no synthetic forward-filled row is created

    excluded, summary = preprocess_history(source, "dissolved_oxygen", excluded_intervals=[
        (pd.Timestamp("2026-01-01T00:15:00Z"), pd.Timestamp("2026-01-01T00:15:00Z")),
    ])
    assert excluded["value"].tolist() == [6.0]
    assert summary["excluded_fault_interval_rows"] == 1


def test_cadence_and_horizon_support_are_based_on_observed_sampling():
    ts = pd.date_range("2026-01-01", periods=200, freq="15min", tz="UTC")
    frame = pd.DataFrame({"timestamp": ts, "value": np.linspace(6, 7, len(ts))})
    assert infer_sampling_interval(ts) == 900
    assert build_forecast_dataset(frame, 1) is not None
    assert build_forecast_dataset(frame, 6) is not None
    assert build_forecast_dataset(frame, 24) is not None

    hourly = frame.iloc[::4].reset_index(drop=True)
    assert build_forecast_dataset(hourly, 1) is None
    assert build_forecast_dataset(hourly, 6) is not None
    assert DEFAULT_HORIZONS_HOURS == (1, 6, 24)


def test_features_use_only_observations_available_at_the_origin():
    clean, _ = preprocess_history(_history(100), "dissolved_oxygen")
    origin_row = latest_feature_row(clean.iloc[:80].reset_index(drop=True), 900)
    changed_future = clean.iloc[:100].copy()
    changed_future.loc[80:, "value"] = 22.0
    same_origin = latest_feature_row(changed_future.iloc[:80].reset_index(drop=True), 900)
    np.testing.assert_allclose(origin_row, same_origin)
    assert origin_row.shape[1] == 18


def test_expanding_window_qualification_and_json_artifact_are_deterministic():
    clean, _ = preprocess_history(_history(), "dissolved_oxygen")
    dataset = build_forecast_dataset(clean, 6)
    assert dataset is not None
    first = train_qualify(dataset, min_samples=96, min_improvement=0.03, interval_level=0.9)
    second = train_qualify(dataset, min_samples=96, min_improvement=0.03, interval_level=0.9)
    assert first["status"] in {"qualified", "baseline"}
    assert first["algorithm"] in {"ridge", "persistence", "seasonal_naive"}
    assert first["validation_metrics"]["fold_count"] >= 3
    for fold in first["validation_metrics"]["folds"]:
        assert pd.Timestamp(fold["max_training_origin"]) <= (
            pd.Timestamp(fold["first_test_origin"]) - pd.Timedelta(hours=6))
        assert pd.Timestamp(fold["max_training_target"]) <= pd.Timestamp(fold["first_test_origin"])
    assert 0 <= first["interval"]["coverage"] <= 1
    assert first["interval"]["calibration_samples"] > 0
    assert pd.Timestamp(first["interval"]["last_calibration_origin"]) <= (
        pd.Timestamp(first["interval"]["first_test_origin"]) - pd.Timedelta(hours=6))
    assert pd.Timestamp(first["interval"]["last_calibration_target"]) <= pd.Timestamp(
        first["interval"]["first_test_origin"])
    assert first["test_metrics"]["sample_count"] > 0
    assert first["algorithm"] == second["algorithm"]
    assert first["test_metrics"]["mae"] == second["test_metrics"]["mae"]
    artifact = first["artifact"]
    assert json.loads(json.dumps(artifact, allow_nan=False))["feature_version"] == "aqn-water-features-v2"
    if artifact["algorithm"] == "ridge":
        prediction = predict_artifact(artifact, dataset.x[-1:].copy())
        assert prediction.shape == (1,)


def test_weekly_features_wait_for_two_weeks_of_history():
    short, _ = preprocess_history(_history(100), "dissolved_oxygen")
    short_features = latest_feature_row(short, 900)[0]
    assert short_features[14:16].tolist() == [0.0, 0.0]

    long, _ = preprocess_history(_history(15 * 96 + 1), "dissolved_oxygen")
    long_features = latest_feature_row(long, 900)[0]
    assert any(value != 0.0 for value in long_features[14:16])


def test_seasonal_naive_uses_the_aligned_previous_day_value():
    artifact = {"algorithm": "seasonal_naive"}
    prediction = predict_values(artifact, np.zeros((1, 18)), last_value=6.0, seasonal_value=7.2)
    assert prediction.tolist() == [7.2]


def test_ridge_does_not_replace_a_zero_error_baseline_on_a_tie():
    origins = pd.date_range("2026-01-01", periods=240, freq="15min", tz="UTC")
    values = np.full(240, 6.5)
    dataset = ForecastDataset(
        x=np.zeros((240, 18)), y=values.copy(), origins=origins,
        target_times=origins + pd.Timedelta(hours=1), persistence=values.copy(),
        seasonal=values.copy(), cadence_seconds=900, source_samples=240,
        target_samples=240, valid_coverage=1.0, horizon_hours=1,
    )
    result = train_qualify(dataset, min_samples=48)
    assert result["status"] == "baseline"
    assert result["algorithm"] == "persistence"
    assert result["validation_metrics"]["ridge_improvement"] == 0.0


def test_insufficient_data_does_not_return_a_model_or_prediction_interval():
    clean, _ = preprocess_history(_history(200), "dissolved_oxygen")
    dataset = build_forecast_dataset(clean, 24)
    assert dataset is not None
    result = train_qualify(dataset, min_samples=150)
    assert result["status"] == "insufficient_data"
    assert "artifact" not in result
    assert result["interval"]["radius"] is None
