"""Self-calibrating per-pond baseline: the core of the novelty claim.

For each hour-of-day slot and channel we keep a robust (median/MAD) estimate of what is
normal FOR THIS POND. With little history the estimate is dominated by a wide species prior;
as observations accumulate, weight shifts to the pond's own data:

    w = n / (n + k)          mu    = w * median + (1 - w) * prior_mean
                             sigma = sqrt(w * sigma_emp^2 + (1 - w) * sigma_prior^2)

Residual z-scores (reading minus this pond's expected value at this hour, in sigmas) are what
the detectors see, so the daily cycle is removed and 'unusual' is relative to the pond itself.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .config import DIEL_PHASE_H, MODEL_CHANNELS, SpeciesProfile

BASELINE_VERSION = "hourly-robust-shrunk-mad-v1"


def prior_mean_curve(channel: str, prior) -> np.ndarray:
    hours = np.arange(24) + 0.5
    phase = DIEL_PHASE_H.get(channel)
    if phase is None or prior.amp == 0:
        return np.full(24, prior.mean, dtype=float)
    return prior.mean + prior.amp * np.sin(2 * np.pi * (hours - phase) / 24)


class PondCalibrator:
    def __init__(self, species: SpeciesProfile | None = None, prior_strength: float = 12.0):
        self.species = species or SpeciesProfile()
        self.k = float(prior_strength)
        self.channels = list(MODEL_CHANNELS)
        self.n_ = np.zeros(24)
        self.mu_: dict[str, np.ndarray] = {}
        self.sigma_: dict[str, np.ndarray] = {}
        for ch in self.channels:  # cold start = prior only
            p = self.species.priors[ch]
            self.mu_[ch] = prior_mean_curve(ch, p)
            self.sigma_[ch] = np.full(24, p.sigma, dtype=float)

    def fit(self, df: pd.DataFrame) -> "PondCalibrator":
        """df needs timestamp + MODEL_CHANNELS (run domain.add_domain_features first)."""
        hours = df["timestamp"].dt.hour.to_numpy()
        for ch in self.channels:
            p = self.species.priors[ch]
            x = df[ch].to_numpy(float)
            pm = prior_mean_curve(ch, p)
            for h in range(24):
                v = x[(hours == h) & np.isfinite(x)]
                if ch == "dissolved_oxygen":
                    self.n_[h] = len(v)
                if len(v) == 0:
                    self.mu_[ch][h], self.sigma_[ch][h] = pm[h], p.sigma
                    continue
                med = float(np.median(v))
                emp = max(1.4826 * float(np.median(np.abs(v - med))), p.floor)
                w = len(v) / (len(v) + self.k)
                self.mu_[ch][h] = w * med + (1 - w) * pm[h]
                self.sigma_[ch][h] = float(np.sqrt(w * emp**2 + (1 - w) * p.sigma**2))
        return self

    def transform(self, df: pd.DataFrame) -> pd.DataFrame:
        hours = df["timestamp"].dt.hour.to_numpy()
        out = pd.DataFrame(index=df.index)
        for ch in self.channels:
            out[f"z_{ch}"] = (df[ch].to_numpy(float) - self.mu_[ch][hours]) / self.sigma_[ch][hours]
        return out

    def confidence(self) -> float:
        """0..1: how much of the baseline now comes from this pond's data rather than the prior."""
        return float(np.mean(self.n_ / (self.n_ + self.k)))

    def band(self, channel: str, k_sigma: float = 2.0) -> pd.DataFrame:
        """Learned 'normal' band per hour of day (for the app chart)."""
        mu, sg = self.mu_[channel], self.sigma_[channel]
        return pd.DataFrame({"hour": np.arange(24), "lo": mu - k_sigma * sg, "mid": mu, "hi": mu + k_sigma * sg})

    def partial_update(self, df: pd.DataFrame, alpha: float = 0.02) -> None:
        """Online update from readings judged normal (EWMA). Used for operator 'false alarm' feedback."""
        hours = df["timestamp"].dt.hour.to_numpy()
        for ch in self.channels:
            x = df[ch].to_numpy(float)
            floor = self.species.priors[ch].floor
            for h, v in zip(hours, x):
                if not np.isfinite(v):
                    continue
                d = v - self.mu_[ch][h]
                self.mu_[ch][h] += alpha * d
                var = (1 - alpha) * self.sigma_[ch][h] ** 2 + alpha * d**2
                self.sigma_[ch][h] = max(float(np.sqrt(var)), floor)
