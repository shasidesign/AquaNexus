"""Anomaly detectors. Both expose fit(X) / score(X) / flag(X); higher score = more abnormal.

The threshold is learned from the pond's own calibration window (quantile of training scores),
so alert sensitivity is also pond-specific.
"""
from __future__ import annotations

import warnings

import numpy as np
from sklearn.ensemble import IsolationForest
from sklearn.neural_network import MLPRegressor
from sklearn.preprocessing import StandardScaler


class _Detector:
    name = "base"

    def __init__(self, quantile: float = 0.995, seed: int = 0, trim: float = 0.05):
        self.quantile = quantile
        self.seed = seed
        self.trim = trim  # fraction of highest-scoring training rows dropped before the final fit
        self.threshold_: float | None = None

    def _fit(self, X):  # pragma: no cover
        raise NotImplementedError

    def _raw_score(self, X):  # pragma: no cover
        raise NotImplementedError

    def fit(self, X):
        X = np.asarray(X, float)
        ok = np.isfinite(X).all(axis=1)
        if ok.sum() < 20:
            raise ValueError("need at least 20 finite training rows")
        Xf = X[ok]
        self._fit(Xf)
        if self.trim > 0:
            # Robust self-calibration: the calibration window is not guaranteed clean, so drop the most
            # abnormal rows and refit. Without this, long windows teach the detector that anomalies are normal.
            s = self._raw_score(Xf)
            keep = s <= np.quantile(s, 1 - self.trim)
            if keep.sum() >= 20:
                Xf = Xf[keep]
                self._fit(Xf)
        self.threshold_ = float(np.quantile(self._raw_score(Xf), self.quantile))
        return self

    def score(self, X):
        X = np.asarray(X, float)
        ok = np.isfinite(X).all(axis=1)
        s = np.full(len(X), -np.inf)  # unscoreable rows (missing data) never flag; the fault layer handles them
        if ok.any():
            s[ok] = self._raw_score(X[ok])
        return s

    def flag(self, X):
        return self.score(X) > self.threshold_


class IsolationForestDetector(_Detector):
    name = "iforest"

    def _fit(self, X):
        self.model = IsolationForest(n_estimators=200, random_state=self.seed).fit(X)

    def _raw_score(self, X):
        return -self.model.score_samples(X)


class AutoencoderDetector(_Detector):
    """Small bottleneck autoencoder (sklearn MLP). Swap for PyTorch later if the ablation justifies it."""

    name = "autoencoder"

    def _fit(self, X):
        self.scaler = StandardScaler().fit(X)
        Xs = self.scaler.transform(X)
        d = Xs.shape[1]
        self.model = MLPRegressor(
            hidden_layer_sizes=(max(8, 2 * d), max(2, d // 2), max(8, 2 * d)),
            activation="tanh", solver="adam", max_iter=300, random_state=self.seed,
        )
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            self.model.fit(Xs, Xs)

    def _raw_score(self, X):
        Xs = self.scaler.transform(X)
        return ((Xs - self.model.predict(Xs)) ** 2).mean(axis=1)


def make_detector(name: str, **kw) -> _Detector:
    return {"iforest": IsolationForestDetector, "autoencoder": AutoencoderDetector}[name](**kw)