"""Labeled water-quality simulator.

Three classes of behaviour, kept apart on purpose:
  * true anomalies  -> label_anomaly / anomaly_type  (must raise a WATER alert)
  * sensor faults   -> label_fault / fault_type      (must raise a SENSOR alert, never a water alert)
  * tricky normals  -> unlabeled: daily cycles, feeding bumps, aerator steps, cloudy days
                       (must NOT alert; this is where false-alarm claims are earned)
Every row carries is_simulated=True.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd
from scipy.signal import lfilter

from .config import RAW_CHANNELS, SAMPLE_MINUTES, SAMPLES_PER_DAY, SpeciesProfile

ANOMALY_TYPES = ["do_crash", "ph_swing", "ammonia_spike", "temp_shock", "compound"]
CRITICAL_TYPES = {"do_crash", "compound"}
FAULT_TYPES = ["stuck", "spike", "dropout", "drift"]

_DURATION = {  # samples (15 min each)
    "do_crash": (12, 33),
    "ph_swing": (16, 41),
    "ammonia_spike": (16, 41),
    "temp_shock": (16, 33),
    "compound": (16, 41),
}
_SPIKE = {"temperature": 8.0, "dissolved_oxygen": 5.0, "ph": 2.0, "ammonia_tan": 3.0}
_DRIFT = {"temperature": 3.0, "dissolved_oxygen": 2.0, "ph": 0.8, "ammonia_tan": 0.6}
EVENT_COLUMNS = ["event_id", "pond_id", "kind", "type", "channel", "start", "end", "critical"]


@dataclass
class PondProfile:
    pond_id: str
    temp_mean: float
    temp_amp: float
    do_mean: float
    do_amp: float
    ph_mean: float
    ph_amp: float
    tan_mean: float
    has_aerator: bool
    phase_shift_h: float


def random_profile(pond_id: str, rng: np.random.Generator) -> PondProfile:
    """Every pond gets its own 'normal' - that is what makes fixed thresholds fail."""
    return PondProfile(
        pond_id=pond_id,
        temp_mean=float(rng.normal(28.0, 1.2)),
        temp_amp=float(rng.uniform(1.5, 3.0)),
        do_mean=float(rng.normal(6.0, 0.7)),
        do_amp=float(rng.uniform(1.2, 2.2)),
        ph_mean=float(rng.normal(7.8, 0.25)),
        ph_amp=float(rng.uniform(0.25, 0.55)),
        tan_mean=float(rng.uniform(0.25, 0.7)),
        has_aerator=bool(rng.random() < 0.5),
        phase_shift_h=float(rng.uniform(-1.0, 1.0)),
    )


def _ar1(rng, n, phi, sigma):
    eps = rng.normal(0.0, sigma * np.sqrt(1 - phi**2), n)
    return lfilter([1.0], [1.0, -phi], eps)


def _envelope(length):
    up = max(1, int(length * 0.25))
    i = np.arange(length)
    return np.minimum(1.0, np.minimum(i + 1, length - i) / up)


def _baseline(profile, ts, rng, days):
    n = len(ts)
    hours = (ts.hour.to_numpy() + ts.minute.to_numpy() / 60.0).astype(float)
    day_idx = np.arange(n) // SAMPLES_PER_DAY
    h = hours - profile.phase_shift_h
    cloudy = rng.random(days + 1) < 0.12  # cloudy day: weaker daily swing (tricky normal)
    damp = np.where(cloudy[day_idx], 0.6, 1.0)
    drift = np.clip(np.cumsum(rng.normal(0, 0.01, n)), -1.5, 1.5)

    temp = profile.temp_mean + profile.temp_amp * np.sin(2 * np.pi * (h - 9.5) / 24) + drift + _ar1(rng, n, 0.9, 0.15)
    do = (
        profile.do_mean
        + damp * profile.do_amp * np.sin(2 * np.pi * (h - 10.5) / 24)
        - 0.2 * (temp - profile.temp_mean)
        + _ar1(rng, n, 0.9, 0.18)
    )
    ph = profile.ph_mean + damp * profile.ph_amp * np.sin(2 * np.pi * (h - 10.5) / 24) + _ar1(rng, n, 0.9, 0.03)
    tan = profile.tan_mean + _ar1(rng, n, 0.95, 0.03)

    for feed_h in (8.0, 17.0):  # feeding bumps (tricky normal)
        dt = (hours - feed_h) % 24.0
        tan = tan + 0.10 * np.exp(-dt / 2.0)
        do = do - 0.25 * np.exp(-dt / 1.5)
    if profile.has_aerator:  # night aerator step (tricky normal, harmless direction)
        do = do + np.where((hours >= 1.0) & (hours < 4.0), 0.6, 0.0)

    return {
        "temperature": temp,
        "dissolved_oxygen": np.clip(do, 0.2, None),
        "ph": ph,
        "ammonia_tan": np.clip(tan, 0.02, None),
    }


def _free(occupied, s, dur, margin=24):
    return not occupied[max(0, s - margin) : min(len(occupied), s + dur + margin)].any()


def simulate_pond(profile, days, start, rng, anomaly_rate=0.2, fault_rate=0.2, anomaly_types=None):
    """Returns (readings_df, events_df). Rates are events per pond-day."""
    anomaly_types = list(anomaly_types or ANOMALY_TYPES)
    n = days * SAMPLES_PER_DAY
    ts = pd.date_range(pd.Timestamp(start), periods=n, freq=f"{SAMPLE_MINUTES}min")
    vals = _baseline(profile, ts, rng, days)

    anomaly_type = np.full(n, "", dtype=object)
    fault_type = np.full(n, "", dtype=object)
    occupied = np.zeros(n, dtype=bool)
    events = []

    # ---- true anomalies -------------------------------------------------
    for i in range(int(rng.poisson(anomaly_rate * days))):
        typ = str(rng.choice(anomaly_types))
        dur = int(rng.integers(*_DURATION[typ]))
        s = None
        for _ in range(20):
            cand = int(rng.integers(0, n - dur))
            if _free(occupied, cand, dur):
                s = cand
                break
        if s is None:
            continue
        sl, env = slice(s, s + dur), _envelope(dur)
        if typ == "do_crash":
            vals["dissolved_oxygen"][sl] -= rng.uniform(2.5, 4.0) * env
        elif typ == "ph_swing":
            vals["ph"][sl] += rng.choice([-1, 1]) * rng.uniform(0.9, 1.5) * env
        elif typ == "ammonia_spike":
            vals["ammonia_tan"][sl] += rng.uniform(1.0, 2.5) * env
        elif typ == "temp_shock":
            vals["temperature"][sl] -= rng.uniform(4.0, 6.0) * env
        elif typ == "compound":
            vals["dissolved_oxygen"][sl] -= rng.uniform(1.5, 2.5) * env
            vals["temperature"][sl] += rng.uniform(2.0, 3.0) * env
            vals["ammonia_tan"][sl] += rng.uniform(0.8, 1.5) * env
        occupied[s : s + dur] = True
        anomaly_type[sl] = typ
        events.append(
            dict(event_id=f"{profile.pond_id}-A{i:03d}", pond_id=profile.pond_id, kind="anomaly", type=typ,
                 channel="", start=ts[s], end=ts[s + dur - 1],
                 critical=typ in CRITICAL_TYPES and float(np.min(vals["dissolved_oxygen"][sl])) < SpeciesProfile().do_critical)
        )
    vals["dissolved_oxygen"] = np.clip(vals["dissolved_oxygen"], 0.1, None)

    # ---- sensor faults (applied to the measured values) ------------------
    for i in range(int(rng.poisson(fault_rate * days))):
        typ = str(rng.choice(FAULT_TYPES))
        ch = str(rng.choice(RAW_CHANNELS))
        dur = {"stuck": (8, 26), "spike": (1, 3), "dropout": (4, 14), "drift": (96, 289)}[typ]
        dur = int(rng.integers(*dur))
        s = None
        for _ in range(20):
            cand = int(rng.integers(0, n - dur))
            if _free(occupied, cand, dur, margin=8):
                s = cand
                break
        if s is None:
            continue
        sl = slice(s, s + dur)
        if typ == "stuck":
            vals[ch][sl] = vals[ch][s]
        elif typ == "spike":
            vals[ch][sl] += rng.choice([-1, 1]) * _SPIKE[ch]
        elif typ == "dropout":
            for c in RAW_CHANNELS:
                vals[c][sl] = np.nan
        elif typ == "drift":
            vals[ch][sl] += rng.choice([-1, 1]) * _DRIFT[ch] * np.linspace(0, 1, dur)
        occupied[s : s + dur] = True
        fault_type[sl] = typ
        events.append(
            dict(event_id=f"{profile.pond_id}-F{i:03d}", pond_id=profile.pond_id, kind="fault", type=typ,
                 channel="all" if typ == "dropout" else ch, start=ts[s], end=ts[s + dur - 1], critical=False)
        )

    df = pd.DataFrame(
        {
            "timestamp": ts,
            "pond_id": profile.pond_id,
            **vals,
            "label_anomaly": (anomaly_type != "").astype(np.int8),
            "anomaly_type": anomaly_type,
            "label_fault": (fault_type != "").astype(np.int8),
            "fault_type": fault_type,
            "is_simulated": True,
        }
    )
    return df, pd.DataFrame(events, columns=EVENT_COLUMNS)


def simulate_farm(n_ponds=6, days=60, seed=0, start="2026-01-01", anomaly_rate=0.2, fault_rate=0.2, anomaly_types=None):
    """Returns (readings, events, profiles). Reproducible from `seed`."""
    frames, evs, profiles = [], [], []
    for i, child in enumerate(np.random.SeedSequence(seed).spawn(n_ponds)):
        rng = np.random.default_rng(child)
        prof = random_profile(f"pond-{i + 1:02d}", rng)
        df, ev = simulate_pond(prof, days, start, rng, anomaly_rate, fault_rate, anomaly_types)
        frames.append(df)
        evs.append(ev)
        profiles.append(prof)
    events = pd.concat(evs, ignore_index=True).sort_values(["pond_id", "start"]).reset_index(drop=True)
    return pd.concat(frames, ignore_index=True), events, pd.DataFrame([asdict(p) for p in profiles])
