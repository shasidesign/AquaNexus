"""Event-level evaluation. Point-wise F1 is not used: it misrepresents event detection on time series.

A true event is DETECTED if a water alert overlaps [event.start, event.end + tolerance].
A water alert is a TRUE POSITIVE if it overlaps a true event, otherwise a FALSE ALARM
(split into 'fault-induced' when it overlaps a sensor-fault event).
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def _overlap(a0, a1, b0, b1) -> bool:
    return a0 <= b1 and a1 >= b0


def evaluate(alerts: pd.DataFrame, events: pd.DataFrame, *, window, n_ponds: int, tolerance="1h") -> dict:
    w0, w1 = pd.Timestamp(window[0]), pd.Timestamp(window[1])
    tol = pd.Timedelta(tolerance)
    water = alerts[alerts["kind"] == "water"] if len(alerts) else alerts
    anom = events[(events["kind"] == "anomaly") & (events["end"] >= w0) & (events["start"] <= w1)]
    fault = events[(events["kind"] == "fault") & (events["end"] >= w0) & (events["start"] <= w1)]

    detected, delays, missed_critical, n_critical = 0, [], 0, 0
    for ev in anom.itertuples():
        s = max(ev.start, w0)
        hits = water[(water["pond_id"] == ev.pond_id)] if len(water) else water
        hits = [a for a in hits.itertuples() if _overlap(a.start, a.end, s, ev.end + tol)]
        n_critical += int(ev.critical)
        if hits:
            detected += 1
            delays.append(max(0.0, (min(a.start for a in hits) - s).total_seconds() / 60.0))
        elif ev.critical:
            missed_critical += 1

    tp = fp = fault_fp = 0
    for a in water.itertuples():
        m = anom[anom["pond_id"] == a.pond_id]
        if any(_overlap(a.start, a.end, max(e.start, w0), e.end + tol) for e in m.itertuples()):
            tp += 1
        else:
            fp += 1
            f = fault[fault["pond_id"] == a.pond_id]
            fault_fp += int(any(_overlap(a.start, a.end, e.start, e.end + tol) for e in f.itertuples()))

    n_alerts = tp + fp
    n_events = len(anom)
    recall = detected / n_events if n_events else np.nan
    precision = tp / n_alerts if n_alerts else np.nan
    f1 = 0.0 if not n_alerts or not detected else 2 * precision * recall / (precision + recall)
    pond_weeks = n_ponds * (w1 - w0).total_seconds() / (7 * 86400)
    return {
        "n_events": n_events, "detected": detected, "recall": recall,
        "n_alerts": n_alerts, "true_alerts": tp, "false_alarms": fp, "precision": precision, "f1": f1,
        "fp_per_pond_week": fp / pond_weeks if pond_weeks else np.nan,
        "fault_induced_fp": fault_fp,
        "n_critical": n_critical, "missed_critical": missed_critical,
        "mean_delay_min": float(np.mean(delays)) if delays else np.nan,
        "median_delay_min": float(np.median(delays)) if delays else np.nan,
    }