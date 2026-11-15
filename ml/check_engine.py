"""Stage 9 check: train on clean history, inject problems, see what the engine says."""
import pandas as pd

from aquasentinel_ml.engine import PondEngine
from aquasentinel_ml.simulator import simulate_farm

df, _, _ = simulate_farm(n_ponds=1, days=16, seed=11, anomaly_rate=0, fault_rate=0)  # clean pond
train = df[df["timestamp"] < "2026-01-11"]
fresh = df[df["timestamp"] >= "2026-01-12"].reset_index(drop=True)

crash = fresh.copy()
crash.loc[40:70, "dissolved_oxygen"] -= 3.5     # oxygen crash lasting about 8 hours
high = fresh.copy()
high.loc[40:70, "dissolved_oxygen"] += 3.5      # unusually HIGH oxygen (not dangerous)

for name in ("iforest", "autoencoder"):
    eng = PondEngine(detector=name).fit(train)
    print(f"--- {name}: trained on {eng.n_fit_} readings ---")
    for label, data in [("normal days", fresh), ("oxygen crash", crash), ("oxygen too high", high)]:
        res = eng.process(data)
        water = res.alerts[res.alerts["kind"] == "water"]
        print(f"{label:16s} water alerts: {len(water)}")
        if label == "oxygen crash" and len(water):
            print("   first alert starts", water["start"].iloc[0], "| why:", eng.explain(crash.iloc[40:71])[:2])