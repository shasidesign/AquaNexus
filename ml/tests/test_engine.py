import numpy as np
import pandas as pd
import pytest

from aquasentinel_ml.engine import PondEngine
from aquasentinel_ml.simulator import simulate_farm


@pytest.fixture(scope="module")
def clean():
    df, _, _ = simulate_farm(n_ponds=1, days=16, seed=11, anomaly_rate=0, fault_rate=0)
    return df


@pytest.mark.parametrize("det", ["iforest", "autoencoder"])
def test_detects_injected_do_crash(clean, det):
    train = clean[clean["timestamp"] < "2026-01-11"]
    test = clean[clean["timestamp"] >= "2026-01-12"].copy().reset_index(drop=True)
    test.loc[40:70, "dissolved_oxygen"] -= 3.5
    eng = PondEngine(detector=det).fit(train)
    res = eng.process(test)
    water = res.alerts[res.alerts["kind"] == "water"]
    assert len(water) >= 1
    assert water["start"].min() <= test.loc[70, "timestamp"]
    info = eng.explain(test.iloc[40:71])
    assert info and info[0]["channel"] in ("dissolved_oxygen", "do_sat_pct") and info[0]["direction"] == "below"


def test_high_oxygen_is_not_an_emergency(clean):
    train = clean[clean["timestamp"] < "2026-01-11"]
    test = clean[clean["timestamp"] >= "2026-01-12"].copy().reset_index(drop=True)
    test.loc[40:70, "dissolved_oxygen"] += 3.5
    res = PondEngine().fit(train).process(test)
    assert res.alerts[res.alerts["kind"] == "water"].empty


def test_tuning_desensitises(clean):
    eng = PondEngine().fit(clean[clean["timestamp"] < "2026-01-11"])
    before = eng.gate_threshold
    eng.tune_false_alarm(clean.iloc[:50])
    assert eng.gate_threshold > before


def test_requires_fit():
    with pytest.raises(RuntimeError):
        PondEngine().process(pd.DataFrame())