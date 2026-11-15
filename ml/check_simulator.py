import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from aquasentinel_ml.simulator import simulate_farm

df, ev, prof = simulate_farm(n_ponds=2, days=21, seed=1)
print(df.shape, df.is_simulated.all(), ev.kind.value_counts().to_dict())

g = df[df.pond_id == "pond-01"]
fig, ax = plt.subplots(figsize=(12, 3.5))
ax.plot(g.timestamp, g.dissolved_oxygen, lw=1)
bad = g[g.label_anomaly == 1]
ax.scatter(bad.timestamp, bad.dissolved_oxygen, s=6, c="red", label="true anomaly")
ax.set_ylabel("Dissolved oxygen (mg/L)")
ax.legend()
fig.tight_layout()
fig.savefig("../results/pond_check.png", dpi=120)
print("saved ../results/pond_check.png")