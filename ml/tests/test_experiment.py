from aquasentinel_ml.experiment import run_learning_curve
from aquasentinel_ml.simulator import simulate_farm


def test_learning_curve_smoke():
    readings, events, _ = simulate_farm(n_ponds=2, days=20, seed=4)
    methods = {"static_threshold": None, "cal_iforest+verify": dict(engine=dict(detector="iforest"), verify=True)}
    out = run_learning_curve(readings, events, histories=(2, 6), test_days=8, methods=methods)
    assert set(out["method"]) == set(methods) and set(out["history_days"]) == {2, 6}
    assert {"recall", "fp_per_pond_week", "missed_critical", "mean_delay_min"} <= set(out.columns)