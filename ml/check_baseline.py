"""Stage 5 check: score the fixed-threshold baseline with the evaluation harness."""
import numpy as np
import pandas as pd

from aquasentinel_ml.baseline import static_threshold_flags
from aquasentinel_ml.domain import add_domain_features
from aquasentinel_ml.evaluation import evaluate
from aquasentinel_ml.simulator import simulate_farm

N_PONDS, DAYS, TEST_DAYS = 6, 60, 21
readings, events, _ = simulate_farm(n_ponds=N_PONDS, days=DAYS, seed=0)
t_end = readings["timestamp"].max()
test_start = t_end - pd.Timedelta(days=TEST_DAYS) + pd.Timedelta(minutes=15)


def flags_to_alerts(df, flags):
    """Merge adjacent flagged samples into one alert each (no verification yet)."""
    runs, start, prev = [], None, None
    for i in np.flatnonzero(flags):
        if start is None:
            start = prev = i
        elif i - prev > 1:
            runs.append((start, prev))
            start = prev = i
        else:
            prev = i
    if start is not None:
        runs.append((start, prev))
    pond = df["pond_id"].iloc[0]
    rows = [(pond, "water", df["timestamp"].iloc[s], df["timestamp"].iloc[e], e - s + 1) for s, e in runs]
    return pd.DataFrame(rows, columns=["pond_id", "kind", "start", "end", "n_flagged"])


alerts = []
for pond, g in readings.groupby("pond_id"):
    test = add_domain_features(g[g["timestamp"] >= test_start].reset_index(drop=True))
    alerts.append(flags_to_alerts(test, static_threshold_flags(test)))
alerts = pd.concat(alerts, ignore_index=True)

m = evaluate(alerts, events, window=(test_start, t_end), n_ponds=N_PONDS)
print("FIXED-THRESHOLD BASELINE (simulated data, seed 0, last 21 days)")
for k in ["n_events", "detected", "recall", "precision", "false_alarms", "fp_per_pond_week",
            "fault_induced_fp", "n_critical", "missed_critical", "median_delay_min"]:
    v = m[k]
    print(f"  {k:18s} {v:.3f}" if isinstance(v, float) else f"  {k:18s} {v}")