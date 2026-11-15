"""Stage 8 check: same fixed-threshold flags, with and without the verification layer."""
import numpy as np
import pandas as pd

from aquasentinel_ml.baseline import static_threshold_flags
from aquasentinel_ml.domain import add_domain_features
from aquasentinel_ml.evaluation import evaluate
from aquasentinel_ml.simulator import simulate_farm
from aquasentinel_ml.verification import VerificationConfig, build_alerts, confirm, sensor_fault_mask

N_PONDS, DAYS, TEST_DAYS = 6, 60, 21
readings, events, _ = simulate_farm(n_ponds=N_PONDS, days=DAYS, seed=0)
t_end = readings["timestamp"].max()
test_start = t_end - pd.Timedelta(days=TEST_DAYS) + pd.Timedelta(minutes=15)


def run(cfg):
    alerts = []
    for _, g in readings.groupby("pond_id"):
        test = add_domain_features(g[g["timestamp"] >= test_start].reset_index(drop=True))
        flags = static_threshold_flags(test)
        fault = sensor_fault_mask(test, cfg)
        alerts.append(build_alerts(test, confirm(flags, fault, test, cfg), fault, cfg))
    return evaluate(pd.concat(alerts, ignore_index=True), events, window=(test_start, t_end), n_ponds=N_PONDS)


print("same fixed-threshold flags | recall | precision | false alarms | per pond-week | fault-caused | missed critical")
for label, cfg in [("no verification", VerificationConfig.off()), ("with verification", VerificationConfig())]:
    m = run(cfg)
    print(f"{label:26s} | {m['recall']:.2f} | {m['precision']:9.2f} | {m['false_alarms']:12d} | {m['fp_per_pond_week']:13.2f} | {m['fault_induced_fp']:12d} | {m['missed_critical']}")