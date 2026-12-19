"""PondEngine: calibrator + detector + gate + verification, one object per pond."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .calibration import PondCalibrator
from .config import RAW_CHANNELS, VALID_RANGE, SpeciesProfile
from .detectors import make_detector
from .domain import add_domain_features
from .verification import VerificationConfig, build_alerts, confirm, sensor_fault_mask

_HARM = {  # channel -> direction that actually hurts fish (None = both)
    "dissolved_oxygen": "below", "do_sat_pct": "below", "nh3_unionized": "above",
    "ammonia_tan": "above", "ph": None, "temperature": None,
}
ENGINE_VERSION = "pond-engine-v1"


def harm_gate(z: pd.DataFrame, thr: float) -> np.ndarray:
    """Direction-aware domain rule: only deviations in a harmful direction can open the gate
    (e.g. unusually HIGH oxygen is not an emergency; unusually LOW oxygen is)."""
    g = np.zeros(len(z), dtype=bool)
    for ch, direction in _HARM.items():
        v = z[f"z_{ch}"].to_numpy(float)
        with np.errstate(invalid="ignore"):
            g |= (v < -thr) if direction == "below" else (v > thr) if direction == "above" else (np.abs(v) > thr)
    return g


@dataclass
class ProcessResult:
    frame: pd.DataFrame  # timestamp, score, raw_flag, gated_flag, fault, confirmed
    alerts: pd.DataFrame


class PondEngine:
    def __init__(self, *, detector="iforest", mode="calibrated", use_gate=True, quantile=0.995,
                 gate_threshold=2.5, species=None, vcfg=None, prior_strength=12.0, seed=0, trim=0.05):
        assert mode in ("calibrated", "raw")
        self.mode, self.use_gate, self.gate_threshold = mode, use_gate, gate_threshold
        self.species = species or SpeciesProfile()
        self.vcfg = vcfg or VerificationConfig(do_critical=self.species.do_critical)
        self.calibrator = PondCalibrator(self.species, prior_strength)
        self.detector = make_detector(detector, quantile=quantile, seed=seed, trim=trim)
        self.ready_ = False
        self.n_fit_ = 0

    # -- features ---------------------------------------------------------
    def _features(self, df: pd.DataFrame) -> np.ndarray:
        if self.mode == "raw":
            return df[RAW_CHANNELS].to_numpy(float)
        z = self.calibrator.transform(df)
        return np.column_stack([z.to_numpy(float), df[["do_roc_1h", "temp_roc_1h"]].to_numpy(float)])

    @staticmethod
    def _prep(df: pd.DataFrame) -> pd.DataFrame:
        return add_domain_features(df.sort_values("timestamp").reset_index(drop=True))

    @staticmethod
    def _mask_invalid(df: pd.DataFrame) -> pd.DataFrame:
        """Impossible readings (outside the physical range) are sensor faults: never train on them."""
        out = df.copy()
        for ch in RAW_CHANNELS:
            lo, hi = VALID_RANGE[ch]
            x = out[ch].to_numpy(float)
            with np.errstate(invalid="ignore"):
                out[ch] = np.where((x < lo) | (x > hi), np.nan, x)
        return out

    # -- lifecycle --------------------------------------------------------
    def fit(self, history: pd.DataFrame) -> "PondEngine":
        df = self._prep(self._mask_invalid(history))
        if self.mode == "calibrated":
            self.calibrator.fit(df)
        self.detector.fit(self._features(df))
        self.ready_, self.n_fit_ = True, len(df)
        return self

    def process(self, df: pd.DataFrame, verify: bool = True) -> ProcessResult:
        if not self.ready_:
            raise RuntimeError("engine not fitted")
        df = self._prep(df)
        score = self.detector.score(self._features(df))
        raw_flag = score > self.detector.threshold_
        gated = raw_flag
        if self.mode == "calibrated" and self.use_gate:
            gated = raw_flag & harm_gate(self.calibrator.transform(df), self.gate_threshold)
        cfg = self.vcfg if verify else VerificationConfig.off()
        fault = sensor_fault_mask(df, cfg)
        confirmed = confirm(gated, fault, df, cfg)
        frame = pd.DataFrame({"timestamp": df["timestamp"], "score": score, "raw_flag": raw_flag,
                              "gated_flag": gated, "fault": fault, "confirmed": confirmed})
        return ProcessResult(frame, build_alerts(df, confirmed, fault, cfg))

    # -- explainability + tuning -------------------------------------------
    def explain(self, df: pd.DataFrame, top: int = 3) -> list[dict]:
        """Which channels drove the alert, in sigmas relative to THIS pond's normal at that hour."""
        if self.mode != "calibrated" or len(df) == 0:
            return []
        d = self._prep(df)
        z = self.calibrator.transform(d)
        out = []
        for ch, direction in _HARM.items():
            v = z[f"z_{ch}"].to_numpy(float)
            v = v[np.isfinite(v)]
            if v.size == 0:
                continue
            peak = float(v[np.argmax(np.abs(v))])
            if direction == "below" and peak > 0 or direction == "above" and peak < 0:
                continue
            out.append({"channel": ch, "direction": "below" if peak < 0 else "above", "peak_z": round(peak, 2)})
        return sorted(out, key=lambda r: -abs(r["peak_z"]))[:top]

    def tune_false_alarm(self, df: pd.DataFrame) -> None:
        """Learn only from physically valid, non-critical readings the operator reviewed."""
        if self.mode != "calibrated" or not len(df):
            return
        clean = self._prep(df)
        valid = np.ones(len(clean), dtype=bool)
        for channel in RAW_CHANNELS:
            lo, hi = VALID_RANGE[channel]
            values = clean[channel].to_numpy(float)
            valid &= np.isfinite(values) & (values >= lo) & (values <= hi)
        # Operator feedback may be mistaken. Never absorb a safety-critical DO
        # event into the baseline, even if its alert was marked false-positive.
        valid &= clean["dissolved_oxygen"].to_numpy(float) >= self.vcfg.do_critical
        reviewed = clean.loc[valid]
        if len(reviewed):
            self.calibrator.partial_update(reviewed, alpha=0.05)
            self.gate_threshold = min(self.gate_threshold + 0.25, 4.0)
