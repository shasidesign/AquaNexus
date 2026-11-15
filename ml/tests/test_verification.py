import numpy as np
import pandas as pd

from aquasentinel_ml.verification import VerificationConfig, build_alerts, confirm, merge_runs, sensor_fault_mask


def _df(n=40):
    ts = pd.date_range("2026-01-01", periods=n, freq="15min")
    rng = np.random.default_rng(0)
    return pd.DataFrame({"timestamp": ts, "pond_id": "p1", "temperature": 28 + rng.normal(0, .1, n),
                         "dissolved_oxygen": 6 + rng.normal(0, .1, n), "ph": 7.8 + rng.normal(0, .02, n),
                         "ammonia_tan": 0.4 + rng.normal(0, .01, n)})


def test_persistence_suppresses_single_spike():
    df, cfg = _df(), VerificationConfig()
    flags = np.zeros(40, bool); flags[10] = True
    assert not confirm(flags, np.zeros(40, bool), df, cfg).any()


def test_persistence_keeps_sustained_event():
    df, cfg = _df(), VerificationConfig()
    flags = np.zeros(40, bool); flags[10:18] = True
    assert confirm(flags, np.zeros(40, bool), df, cfg).any()


def test_critical_override_alerts_immediately():
    df, cfg = _df(), VerificationConfig()
    df.loc[20, "dissolved_oxygen"] = 1.0
    c = confirm(np.zeros(40, bool), np.zeros(40, bool), df, cfg)
    assert c[20] and c.sum() == 1


def test_stuck_and_missing_are_faults_not_water_alerts():
    df, cfg = _df(), VerificationConfig()
    df.loc[10:20, "ph"] = 7.8           # stuck
    df.loc[30:32, "dissolved_oxygen"] = np.nan
    fault = sensor_fault_mask(df, cfg)
    assert fault[19] and fault[31] and not fault[2]
    confirmed = confirm(np.ones(40, bool), fault, df, cfg)
    assert not (confirmed & fault).any()
    kinds = set(build_alerts(df, confirmed, fault, cfg)["kind"])
    assert "sensor" in kinds


def test_dedup_merges_nearby_runs():
    m = np.zeros(60, bool); m[5:8] = True; m[12:15] = True; m[40:42] = True
    assert merge_runs(m, 8) == [(5, 14), (40, 41)]
    assert len(merge_runs(m, 1)) == 3


def test_off_config_is_passthrough():
    df, cfg = _df(), VerificationConfig.off()
    flags = np.zeros(40, bool); flags[10] = True
    assert confirm(flags, sensor_fault_mask(df, cfg), df, cfg)[10]