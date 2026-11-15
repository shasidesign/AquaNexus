import numpy as np

from aquasentinel_ml.simulator import simulate_farm


def test_reproducible():
    a, ea, _ = simulate_farm(n_ponds=2, days=10, seed=5)
    b, eb, _ = simulate_farm(n_ponds=2, days=10, seed=5)
    assert a.equals(b) and ea.equals(eb)


def test_labels_and_simulated_flag():
    df, ev, prof = simulate_farm(n_ponds=3, days=40, seed=1)
    assert df["is_simulated"].all()
    assert len(prof) == 3 and df["pond_id"].nunique() == 3
    assert set(ev["kind"]) <= {"anomaly", "fault"}
    assert (df["label_anomaly"] == 1).any() and (df["label_fault"] == 1).any()
    # anomalies and faults never overlap (clean label semantics)
    assert not ((df["label_anomaly"] == 1) & (df["label_fault"] == 1)).any()


def test_ponds_have_different_normals():
    df, _, _ = simulate_farm(n_ponds=6, days=14, seed=2, anomaly_rate=0, fault_rate=0)
    means = df.groupby("pond_id")["dissolved_oxygen"].mean()
    assert means.max() - means.min() > 0.3


def test_dropout_faults_are_nan():
    df, ev, _ = simulate_farm(n_ponds=6, days=60, seed=3, anomaly_rate=0, fault_rate=0.5)
    if (ev["type"] == "dropout").any():
        assert df["dissolved_oxygen"].isna().any()