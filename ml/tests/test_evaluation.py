import numpy as np
import pandas as pd

from aquasentinel_ml.evaluation import evaluate

T = pd.Timestamp


def _events():
    return pd.DataFrame([
        dict(event_id="a", pond_id="p1", kind="anomaly", type="do_crash", channel="", start=T("2026-02-01 03:00"), end=T("2026-02-01 07:00"), critical=True),
        dict(event_id="b", pond_id="p1", kind="anomaly", type="ph_swing", channel="", start=T("2026-02-03 10:00"), end=T("2026-02-03 14:00"), critical=False),
        dict(event_id="f", pond_id="p1", kind="fault", type="stuck", channel="ph", start=T("2026-02-05 00:00"), end=T("2026-02-05 04:00"), critical=False),
    ])


def _alerts(rows):
    return pd.DataFrame(rows, columns=["pond_id", "kind", "start", "end", "n_flagged"])


def test_counts_delay_and_fault_induced_fp():
    al = _alerts([
        ("p1", "water", T("2026-02-01 03:45"), T("2026-02-01 05:00"), 4),   # TP, 45 min delay
        ("p1", "water", T("2026-02-05 01:00"), T("2026-02-05 02:00"), 4),   # FP caused by fault
        ("p1", "water", T("2026-02-04 12:00"), T("2026-02-04 13:00"), 4),   # FP other
        ("p1", "sensor", T("2026-02-05 00:30"), T("2026-02-05 03:00"), 9),  # ignored for water metrics
    ])
    m = evaluate(al, _events(), window=(T("2026-02-01"), T("2026-02-08")), n_ponds=1)
    assert m["n_events"] == 2 and m["detected"] == 1 and m["recall"] == 0.5
    assert m["false_alarms"] == 2 and m["fault_induced_fp"] == 1
    assert m["missed_critical"] == 0 and m["n_critical"] == 1
    assert abs(m["mean_delay_min"] - 45) < 1e-6
    assert abs(m["fp_per_pond_week"] - 2.0) < 1e-6


def test_missed_critical_counted():
    m = evaluate(_alerts([]), _events(), window=(T("2026-02-01"), T("2026-02-08")), n_ponds=1)
    assert m["missed_critical"] == 1 and m["recall"] == 0.0 and m["f1"] == 0.0