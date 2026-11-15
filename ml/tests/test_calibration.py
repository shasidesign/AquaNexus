import numpy as np

from aquasentinel_ml.calibration import PondCalibrator
from aquasentinel_ml.domain import add_domain_features
from aquasentinel_ml.simulator import simulate_farm


def _pond(days, seed=0):
    df, _, _ = simulate_farm(n_ponds=1, days=days, seed=seed, anomaly_rate=0, fault_rate=0)
    return add_domain_features(df)


def test_confidence_grows_with_history():
    full = _pond(30)
    conf = []
    for d in (1, 7, 30):
        cal = PondCalibrator().fit(full[full["timestamp"] < full["timestamp"].min() + np.timedelta64(d, "D")])
        conf.append(cal.confidence())
    assert conf[0] < conf[1] < conf[2]
    assert PondCalibrator().confidence() == 0.0


def test_residuals_are_centred_after_calibration():
    full = _pond(30)
    cal = PondCalibrator().fit(full)
    z = cal.transform(full)
    assert abs(z["z_dissolved_oxygen"].median()) < 0.2
    assert z["z_dissolved_oxygen"].abs().quantile(0.99) < 6


def test_empirical_sigma_replaces_wide_prior():
    full = _pond(30)
    cold = PondCalibrator()
    warm = PondCalibrator().fit(full)
    assert warm.sigma_["dissolved_oxygen"].mean() < cold.sigma_["dissolved_oxygen"].mean()


def test_partial_update_moves_baseline():
    full = _pond(7)
    cal = PondCalibrator().fit(full)
    before = cal.mu_["dissolved_oxygen"].copy()
    shifted = full.copy()
    shifted["dissolved_oxygen"] += 1.0
    cal.partial_update(shifted, alpha=0.1)
    assert (cal.mu_["dissolved_oxygen"] > before).all()