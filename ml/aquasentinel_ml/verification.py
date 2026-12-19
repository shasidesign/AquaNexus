"""False-alarm verification layer.

raw flag -> sensor-fault filter -> temporal persistence (m of n) -> critical override -> dedup/cooldown

* Sensor faults (missing, impossible, stuck) never become WATER alerts; they become SENSOR alerts.
* Persistence removes one-off spikes.
* Dedup merges flags separated by short gaps into one alert (no alert storms).
* Critical override: DO below the critical floor alerts immediately, so verification can never
  suppress a genuine emergency.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .config import RAW_CHANNELS, VALID_RANGE

ALERT_COLUMNS = ["pond_id", "kind", "start", "end", "n_flagged"]


@dataclass(frozen=True)
class VerificationConfig:
    persistence_m: int = 3
    persistence_n: int = 4
    cooldown_samples: int = 8  # flags separated by < 2 h merge into one alert
    stuck_window: int = 8  # 2 h of identical readings = stuck sensor
    do_critical: float = 2.0
    critical_override: bool = True
    fault_filter: bool = True
    min_sensor_run: int = 2

    @classmethod
    def off(cls) -> "VerificationConfig":
        """No verification: every flagged sample is an alert (adjacent flags merge only)."""
        return cls(persistence_m=1, persistence_n=1, cooldown_samples=1, critical_override=False, fault_filter=False)


def sensor_fault_mask(df: pd.DataFrame, cfg: VerificationConfig) -> np.ndarray:
    mask = np.zeros(len(df), dtype=bool)
    if not cfg.fault_filter:
        return mask
    w = cfg.stuck_window - 1
    for ch in RAW_CHANNELS:
        x = df[ch].to_numpy(float)
        lo, hi = VALID_RANGE[ch]
        with np.errstate(invalid="ignore"):
            mask |= ~np.isfinite(x) | (x < lo) | (x > hi)
            same = np.r_[False, np.diff(x) == 0]
        run = pd.Series(same.astype(int)).rolling(w, min_periods=w).sum().to_numpy()
        mask |= np.nan_to_num(run, nan=0.0) >= w
    return mask


def confirm(flags: np.ndarray, fault: np.ndarray, df: pd.DataFrame, cfg: VerificationConfig) -> np.ndarray:
    water = np.asarray(flags, bool) & ~fault
    roll = pd.Series(water.astype(int)).rolling(cfg.persistence_n, min_periods=1).sum().to_numpy()
    confirmed = water & (roll >= cfg.persistence_m)
    if cfg.critical_override:
        do = df["dissolved_oxygen"].to_numpy(float)
        # A fault on another channel (for example pH) must not mask a valid
        # critical DO measurement. Only the DO reading's own validity matters
        # to this independent safety override.
        lo, hi = VALID_RANGE["dissolved_oxygen"]
        valid_do = np.isfinite(do) & (do >= lo) & (do <= hi)
        confirmed = confirmed | (valid_do & (do < cfg.do_critical))
    return confirmed


def merge_runs(mask: np.ndarray, max_gap: int):
    idx = np.flatnonzero(mask)
    runs = []
    if idx.size == 0:
        return runs
    start = prev = int(idx[0])
    for i in idx[1:]:
        i = int(i)
        if i - prev > max_gap:
            runs.append((start, prev))
            start = i
        prev = i
    runs.append((start, prev))
    return runs


def build_alerts(df: pd.DataFrame, confirmed: np.ndarray, fault: np.ndarray, cfg: VerificationConfig) -> pd.DataFrame:
    pond = str(df["pond_id"].iloc[0]) if "pond_id" in df.columns and len(df) else "pond"
    ts = df["timestamp"].to_numpy()
    rows = []
    for s, e in merge_runs(confirmed, cfg.cooldown_samples):
        rows.append((pond, "water", pd.Timestamp(ts[s]), pd.Timestamp(ts[e]), int(confirmed[s : e + 1].sum())))
    if cfg.fault_filter:
        for s, e in merge_runs(fault, 1):
            if e - s + 1 >= cfg.min_sensor_run:
                rows.append((pond, "sensor", pd.Timestamp(ts[s]), pd.Timestamp(ts[e]), int(fault[s : e + 1].sum())))
    return pd.DataFrame(rows, columns=ALERT_COLUMNS)
