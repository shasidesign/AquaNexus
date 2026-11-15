"""Stage 7 check: both detectors, and why robust trimming matters when training data is not clean."""
import numpy as np

from aquasentinel_ml.detectors import make_detector

rng = np.random.default_rng(0)
normal = rng.normal(size=(600, 6))
anomaly_cloud = lambda n: rng.normal(loc=3.0, size=(n, 6))             # one kind of abnormal behaviour
train = np.vstack([normal[:500], anomaly_cloud(60)])                    # 11% of the training window is abnormal
test_normal = normal[500:]                                              # 100 fresh normal rows
test_bad = anomaly_cloud(20)                                            # 20 new abnormal rows of the same kind

print("detector      trim | false flags on 100 normal | abnormal rows caught (of 20)")
for name in ("iforest", "autoencoder"):
    for trim in (0.0, 0.05, 0.10):
        d = make_detector(name, trim=trim).fit(train)
        print(f"{name:12s} {trim:5.2f} | {int(d.flag(test_normal).sum()):24d} | {int(d.flag(test_bad).sum()):d}")