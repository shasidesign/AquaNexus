import numpy as np
import pandas as pd
import pytest

from aquasentinel_ml.evaluation import evaluate
from aquasentinel_ml.realdata import inject_events, load_sensor_csv, quality_report
from aquasentinel_ml.simulator import simulate_farm

HEADER = ["created_at", "entry_id", "Temperature(C)", "Turbidity(NTU)", "Dissolved Oxygen(mg/l)", "pH",
          "Ammonia (mg/l)", "Nitrate(mg/l)", "Length(cm)", "Weight(g)"]


def _write_csv(path, minutes=1, days=6, tz=" CET"):
    """Fake ThingSpeak-style file built from the simulator (ONLY for testing the loader)."""
    sim, _, _ = simulate_farm(n_ponds=1, days=days, seed=2, anomaly_rate=0, fault_rate=0)
    if minutes >= 15:
        sim = sim.iloc[:: minutes // 15].reset_index(drop=True)
    else:
        sim = sim.loc[sim.index.repeat(15 // minutes)].reset_index(drop=True)
    ts = pd.date_range("2026-03-01 00:00:05", periods=len(sim), freq=f"{minutes}min")
    out = pd.DataFrame({"created_at": ts.strftime("%Y-%m-%d %H:%M:%S") + tz, "entry_id": range(len(sim)),
                        "Temperature(C)": sim["temperature"], "Turbidity(NTU)": 3.0,
                        "Dissolved Oxygen(mg/l)": sim["dissolved_oxygen"], "pH": sim["ph"],
                        "Ammonia (mg/l)": sim["ammonia_tan"], "Nitrate(mg/l)": 5.0, "Length(cm)": np.nan, "Weight(g)": np.nan})
    out.to_csv(path, index=False)
    return sim


def test_loader_maps_columns_resamples_and_drops_timezone_suffix(tmp_path):
    p = tmp_path / "IoT_pond7.csv"
    sim = _write_csv(p)
    df = load_sensor_csv(p)
    assert list(df.columns) == ["timestamp", "pond_id", "temperature", "dissolved_oxygen", "ph", "ammonia_tan", "is_simulated"]
    assert df["pond_id"].iloc[0] == "IoT_pond7" and not df["is_simulated"].any()
    assert abs(len(df) - 6 * 96) <= 1
    assert abs(df["dissolved_oxygen"].mean() - sim["dissolved_oxygen"].mean()) < 0.05
    assert df["timestamp"].diff().dropna().eq(pd.Timedelta(minutes=15)).all()


def test_gaps_stay_missing_not_filled(tmp_path):
    p = tmp_path / "gap.csv"
    _write_csv(p)
    raw = pd.read_csv(p)
    raw = raw.drop(index=range(2000, 3000))  # about 16 hours with no readings
    raw.to_csv(p, index=False)
    df = load_sensor_csv(p)
    assert df["dissolved_oxygen"].isna().sum() > 30


def test_coarse_cadence_is_refused(tmp_path):
    p = tmp_path / "hourly.csv"
    _write_csv(p, minutes=60, days=6)
    with pytest.raises(ValueError, match="slower than"):
        load_sensor_csv(p)


def test_max_days_is_anchored_to_first_source_row_not_an_earlier_bad_timestamp(tmp_path):
    p = tmp_path / "bad-early-date.csv"
    _write_csv(p, days=3)
    raw = pd.read_csv(p)
    bad = raw.iloc[[0]].copy()
    bad["created_at"] = "2021-01-11 00:00:00 CET"
    raw = pd.concat([raw, bad], ignore_index=True)
    raw.to_csv(p, index=False)
    df = load_sensor_csv(p, max_days=1)
    assert df["timestamp"].min() >= pd.Timestamp("2026-03-01")
    assert df["timestamp"].max() < pd.Timestamp("2026-03-02")


def test_loader_accepts_known_misspelled_dissolved_oxygen_header(tmp_path):
    p = tmp_path / "misspelled.csv"
    frame = pd.DataFrame({"created_at": ["2026-03-01 00:00:00 UTC"],
        "Temperature(C)": [25], "DISOLVED OXYGEN": [6.5], "pH": [7.5], "Ammonia": [0.2]})
    frame.to_csv(p, index=False)
    df = load_sensor_csv(p)
    assert df["dissolved_oxygen"].iloc[0] == 6.5


def test_missing_column_is_explained(tmp_path):
    p = tmp_path / "bad.csv"
    pd.DataFrame({"created_at": ["2026-03-01 00:00:00"], "pH": [7.5]}).to_csv(p, index=False)
    with pytest.raises(ValueError, match="could not find"):
        load_sensor_csv(p)


def test_quality_report_flags_stuck_and_impossible(tmp_path):
    p = tmp_path / "q.csv"
    _write_csv(p)
    df = load_sensor_csv(p)
    df.loc[10:40, "ph"] = 7.5
    df.loc[50:52, "dissolved_oxygen"] = -3
    q = quality_report(df).set_index("channel")
    assert q.loc["ph", "pct_stuck"] > 3 and q.loc["dissolved_oxygen", "pct_out_of_range"] > 0


def test_injection_stays_in_test_window_and_is_detectable(tmp_path):
    p = tmp_path / "IoT_pond1.csv"
    _write_csv(p, days=12)
    df = load_sensor_csv(p)
    start = df["timestamp"].iloc[6 * 96]
    inj, ev = inject_events(df, start, np.random.default_rng(0))
    assert len(ev) >= 1 and (ev["start"] >= start).all()
    before = df[df["timestamp"] < start]
    assert before.equals(inj[inj["timestamp"] < start])           # history untouched
    assert (inj["dissolved_oxygen"] != df["dissolved_oxygen"]).any() or (inj["ph"] != df["ph"]).any()
    al = pd.DataFrame([(ev.pond_id[0], "water", ev.start[0], ev.end[0], 5)], columns=["pond_id", "kind", "start", "end", "n_flagged"])
    m = evaluate(al, ev, window=(start, df["timestamp"].max()), n_ponds=1)
    assert m["detected"] >= 1


def _clean_df(days, seed=3):
    sim, _, _ = simulate_farm(n_ponds=1, days=days, seed=seed, anomaly_rate=0, fault_rate=0)
    return sim.drop(columns=["label_anomaly", "anomaly_type", "label_fault", "fault_type"])


def test_select_windows_skips_outages():
    from aquasentinel_ml.realdata import select_windows

    df = _clean_df(40)
    df.loc[(df["timestamp"] >= "2026-01-04") & (df["timestamp"] < "2026-01-14"), "dissolved_oxygen"] = np.nan  # 10-day outage
    cal, test, t0, t1 = select_windows(df, history_days=5, test_days=10)
    assert cal["dissolved_oxygen"].notna().sum() == 5 * 96      # exactly 5 valid days of data
    assert cal["timestamp"].max() >= pd.Timestamp("2026-01-14")  # the window jumped over the outage
    assert test["timestamp"].min() > cal["timestamp"].max()
    assert select_windows(df, history_days=30, test_days=20) is None


def test_engine_never_trains_on_impossible_readings():
    from aquasentinel_ml.engine import PondEngine

    df = _clean_df(14)
    rng = np.random.default_rng(0)
    bad = rng.random(len(df)) < 0.12
    df.loc[bad, "ammonia_tan"] = 5e9          # corrupted gas-sensor values, as seen in the real dataset
    df.loc[rng.random(len(df)) < 0.05, "dissolved_oxygen"] = -7
    masked = PondEngine._mask_invalid(df)
    assert masked["ammonia_tan"].isna().sum() >= bad.sum() and (masked["dissolved_oxygen"].dropna() >= 0).all()
    train, test = df[df["timestamp"] < "2026-01-10"], df[df["timestamp"] >= "2026-01-11"].copy().reset_index(drop=True)
    eng = PondEngine().fit(train)
    assert np.isfinite(eng.detector.threshold_) and eng.calibrator.sigma_["ammonia_tan"].max() < 5
    clean_test = _clean_df(14)[lambda d: d["timestamp"] >= "2026-01-11"].reset_index(drop=True)
    clean_test.loc[40:70, "dissolved_oxygen"] -= 3.5
    assert (eng.process(clean_test).alerts["kind"] == "water").any()
