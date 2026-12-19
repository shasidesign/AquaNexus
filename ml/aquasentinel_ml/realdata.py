"""Adapter for real pond sensor CSVs (e.g. ThingSpeak exports) plus semi-synthetic anomaly injection.

Why injection: real farm data rarely has labelled incidents. We (1) run on the real series as-is and count
alerts (no labels, so no precision), and (2) inject simulator-style anomalies into the real held-out series at
known times to measure recall and delay. The two results are always reported separately.
"""
from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pandas as pd

from .config import RAW_CHANNELS, SAMPLE_MINUTES, SAMPLES_PER_DAY, VALID_RANGE
from .simulator import ANOMALY_TYPES, CRITICAL_TYPES, EVENT_COLUMNS, _DURATION, _envelope


def _norm(name) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


_MATCHERS = {
    "timestamp": lambda n: n in ("createdat", "timestamp", "datetime", "date", "time") or n.startswith("createdat"),
    "temperature": lambda n: n.startswith("temp"),
    # The referenced ThingSpeak exports contain the source typo
    # "DISOLVED OXYGEN" in several files. Treat that header as an alias.
    "dissolved_oxygen": lambda n: n.startswith(("dissolvedo", "disolvedo")) or n == "do",
    "ph": lambda n: n == "ph" or (n.startswith("ph") and not n.startswith("phos")),
    "ammonia_tan": lambda n: n.startswith("ammonia") or n.startswith("nh3") or n.startswith("nh4"),
}


def _pick(columns, kind):
    for c in columns:
        if _MATCHERS[kind](_norm(c)):
            return c
    return None


def load_sensor_csv(path, pond_id: str | None = None, step_minutes: int = SAMPLE_MINUTES, max_days: float | None = None) -> pd.DataFrame:
    """Load one pond's CSV into the engine's format: timestamp, pond_id, 4 channels, is_simulated=False.

    Readings are averaged into step_minutes bins. Bins with no readings stay NaN (never forward-filled:
    filled values would look like a stuck sensor). Wall-clock time is kept (time-zone suffix dropped) because the
    daily cycle is tied to local time.
    """
    raw = pd.read_csv(path, low_memory=False)
    cols = {k: _pick(raw.columns, k) for k in _MATCHERS}
    missing = [k for k, v in cols.items() if v is None]
    if missing:
        raise ValueError(f"{Path(path).name}: could not find column(s) {missing}. Columns present: {list(raw.columns)}")

    text = raw[cols["timestamp"]].astype(str).str.replace(r"\s+[A-Za-z]{2,5}$", "", regex=True)
    try:
        ts = pd.to_datetime(text, errors="coerce", format="mixed")
    except (ValueError, TypeError):
        ts = pd.to_datetime(text, errors="coerce")
    if getattr(ts.dt, "tz", None) is not None:
        ts = ts.dt.tz_localize(None)
    ok = ts.notna().to_numpy()
    if not ok.any():
        raise ValueError(f"{Path(path).name}: no readable timestamps in column {cols['timestamp']!r}")

    # The public files include a small number of malformed/ambiguous historical
    # timestamps that sort before the actual series. Anchor --max-days to the
    # first parseable source row, before sorting, so those rows cannot shift the
    # evaluation window into an empty period.
    source_start = ts.loc[ok].iloc[0]
    df = pd.DataFrame({"timestamp": ts[ok].to_numpy()})
    for ch in RAW_CHANNELS:
        df[ch] = pd.to_numeric(raw.loc[ok, cols[ch]], errors="coerce").to_numpy()
    df = df.sort_values("timestamp").drop_duplicates("timestamp")

    med = df["timestamp"].diff().dropna().median()
    if pd.notna(med) and med > pd.Timedelta(minutes=step_minutes):
        raise ValueError(
            f"{Path(path).name}: readings arrive every {med}, slower than the {step_minutes}-minute step the engine's "
            "windows assume. Coarser data needs step-aware windows (not built yet)."
        )
    if max_days:
        df = df[(df["timestamp"] >= source_start) &
                (df["timestamp"] < source_start + pd.Timedelta(days=max_days))]

    g = df.set_index("timestamp").resample(f"{step_minutes}min").mean().reset_index()
    g.insert(1, "pond_id", pond_id or Path(path).stem)
    g["is_simulated"] = False
    return g


def quality_report(df: pd.DataFrame) -> pd.DataFrame:
    """How trustworthy are the raw sensors? Missing, impossible and stuck readings per channel."""
    rows = []
    for ch in RAW_CHANNELS:
        s = df[ch]
        x = s.to_numpy(float)
        lo, hi = VALID_RANGE[ch]
        with np.errstate(invalid="ignore"):
            oor = np.isfinite(x) & ((x < lo) | (x > hi))
            same = np.r_[False, np.diff(x) == 0]
        usable = s[np.isfinite(x) & (x >= lo) & (x <= hi)]
        run = pd.Series(same.astype(int)).rolling(7, min_periods=7).sum().to_numpy()
        rows.append({"channel": ch, "pct_missing": round(100 * float((~np.isfinite(x)).mean()), 1),
                     "pct_out_of_range": round(100 * float(oor.mean()), 1),
                     "pct_stuck": round(100 * float((np.nan_to_num(run) >= 7).mean()), 1),
                     "median": round(float(usable.median()), 3) if len(usable) else np.nan,
                     "typical_spread": round(float(usable.quantile(0.75) - usable.quantile(0.25)), 3)
                         if len(usable) else np.nan})
    return pd.DataFrame(rows)


def inject_events(df: pd.DataFrame, start, rng: np.random.Generator, rate_per_day: float = 0.2, anomaly_types=None):
    """Add simulator-style anomalies to a REAL series from `start` onward. Returns (df_injected, events)."""
    types = list(anomaly_types or ANOMALY_TYPES)
    d = df.copy().reset_index(drop=True)
    pond = str(d["pond_id"].iloc[0])
    i0 = int(np.searchsorted(d["timestamp"].to_numpy(), pd.Timestamp(start).to_datetime64()))
    n = len(d)
    vals = {c: d[c].to_numpy(float).copy() for c in RAW_CHANNELS}
    occupied = np.zeros(n, dtype=bool)
    occupied[:i0] = True
    k = max(3, int(rng.poisson(rate_per_day * (n - i0) / SAMPLES_PER_DAY)))
    events = []
    for i in range(k):
        typ = str(rng.choice(types))
        dur = int(rng.integers(*_DURATION[typ]))
        s = None
        for _ in range(40):
            cand = int(rng.integers(i0, max(i0 + 1, n - dur)))
            lo, hi = max(0, cand - 24), min(n, cand + dur + 24)
            if cand + dur <= n and not occupied[lo:hi].any() and np.isfinite(vals["dissolved_oxygen"][cand:cand + dur]).mean() > 0.7:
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
        occupied[s:s + dur] = True
        events.append(dict(event_id=f"{pond}-I{i:03d}", pond_id=pond, kind="anomaly", type=typ, channel="",
                           start=d["timestamp"].iloc[s], end=d["timestamp"].iloc[s + dur - 1],
                           critical=typ in CRITICAL_TYPES and
                           float(np.nanmin(vals["dissolved_oxygen"][sl])) < 2.0))
    vals["dissolved_oxygen"] = np.where(np.isfinite(vals["dissolved_oxygen"]), np.clip(vals["dissolved_oxygen"], 0.1, None), np.nan)
    for c in RAW_CHANNELS:
        d[c] = vals[c]
    return d, pd.DataFrame(events, columns=EVENT_COLUMNS)


def select_windows(df: pd.DataFrame, history_days: int, test_days: int, min_coverage: float = 0.5):
    """Pick calibration and test windows that respect sensor outages.

    A calendar day counts as a 'valid day' if at least `min_coverage` of its bins hold a physically possible
    oxygen reading. Calibration = the first `history_days` valid days; test = the last `test_days` valid days.
    Returns (cal, test, test_start, test_end) or None if the pond has too few valid days.
    """
    d = df.reset_index(drop=True)
    day = d["timestamp"].dt.normalize()
    lo, hi = VALID_RANGE["dissolved_oxygen"]
    good = d["dissolved_oxygen"].between(lo, hi)
    cover = good.groupby(day).mean()
    ok = list(cover.index[cover >= min_coverage])
    if len(ok) < history_days + test_days:
        return None
    cal_days, test_list = ok[:history_days], ok[-test_days:]
    if test_list[0] <= cal_days[-1]:
        return None
    cal = d[(day >= cal_days[0]) & (day <= cal_days[-1])].reset_index(drop=True)
    test = d[(day >= test_list[0]) & (day <= test_list[-1])].reset_index(drop=True)
    return cal, test, test["timestamp"].min(), test["timestamp"].max()
