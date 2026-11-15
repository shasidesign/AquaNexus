"""Stage 6 check: watch the baseline move from the generic prior to this pond's own normal."""
import pandas as pd

from aquasentinel_ml.calibration import PondCalibrator
from aquasentinel_ml.domain import add_domain_features
from aquasentinel_ml.simulator import simulate_farm

df, _, _ = simulate_farm(n_ponds=1, days=40, seed=0, anomaly_rate=0, fault_rate=0)  # clean data
df = add_domain_features(df)
t0 = df["timestamp"].min()
holdout = df[df["timestamp"] >= t0 + pd.Timedelta(days=30)]  # last 10 days, never used for fitting

print("days of history | confidence | DO sigma (mg/L) | typical |error| in DO baseline (mg/L)")
for d in (0, 1, 3, 7, 14, 30):
    cal = PondCalibrator()
    if d:
        cal.fit(df[df["timestamp"] < t0 + pd.Timedelta(days=d)])
    err = (holdout["dissolved_oxygen"].to_numpy() - cal.mu_["dissolved_oxygen"][holdout["timestamp"].dt.hour.to_numpy()])
    print(f"{d:15d} | {cal.confidence():10.2f} | {cal.sigma_['dissolved_oxygen'].mean():15.2f} | {abs(pd.Series(err)).median():.2f}")