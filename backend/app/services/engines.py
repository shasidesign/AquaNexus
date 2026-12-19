"""Bounded per-process cache of engines rebuilt from persisted per-pond history."""
from __future__ import annotations

from collections import OrderedDict
from threading import RLock

import pandas as pd
from aquasentinel_ml import PondEngine
from aquasentinel_ml.verification import VerificationConfig
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Alert, Pond, Reading

COLS = ["temperature", "dissolved_oxygen", "ph", "ammonia_tan"]


def load_df(db: Session, pond_id: int, since=None, until=None, include_invalid=False, limit=None) -> pd.DataFrame:
    q = select(Reading).where(Reading.pond_id == pond_id)
    if since is not None:
        q = q.where(Reading.ts >= since)
    if until is not None:
        q = q.where(Reading.ts < until)
    if not include_invalid:
        q = q.where(Reading.quality == "ok")
    if limit is not None:
        rows = db.scalars(q.order_by(Reading.ts.desc()).limit(limit)).all()
        rows.sort(key=lambda reading: reading.ts)
    else:
        rows = db.scalars(q.order_by(Reading.ts)).all()
    df = pd.DataFrame(
        {"timestamp": [r.ts for r in rows], "pond_id": str(pond_id), **{c: [getattr(r, c) for r in rows] for c in COLS}}
    )
    if len(df):
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True).dt.tz_localize(None)
    else:
        df["timestamp"] = pd.to_datetime(df["timestamp"])
    for c in COLS:
        df[c] = pd.to_numeric(df[c], errors="coerce").astype(float)
    return df


class EngineRegistry:
    def __init__(self, max_entries: int = 256):
        if max_entries < 1:
            raise ValueError("max_entries must be positive")
        self._engines: OrderedDict[int, PondEngine] = OrderedDict()
        self.max_entries = max_entries
        self._lock = RLock()

    def get(self, pond_id: int) -> PondEngine | None:
        with self._lock:
            engine = self._engines.get(pond_id)
            if engine is not None:
                self._engines.move_to_end(pond_id)
            return engine

    def _remember(self, pond_id: int, engine: PondEngine) -> None:
        with self._lock:
            self._engines[pond_id] = engine
            self._engines.move_to_end(pond_id)
            while len(self._engines) > self.max_entries:
                self._engines.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._engines.clear()

    def fit_from_db(self, db: Session, pond: Pond, until=None) -> PondEngine | None:
        settings = get_settings()
        # False-alarm windows were scored after the model's training cutoff.
        # Exclude them from a rebuild, then replay their safe calibration
        # updates once; otherwise the same readings are learned twice after a
        # restart or retrain.
        feedback = select(Alert).where(
            Alert.pond_id == pond.id,
            Alert.kind == "water",
            Alert.status == "false_alarm",
        ).order_by(Alert.end_ts, Alert.id)
        if until is not None:
            feedback = feedback.where(Alert.end_ts < until)
        feedback_alerts = list(db.scalars(feedback))
        df = load_df(db, pond.id, until=until, limit=settings.engine_history_max_rows)
        for alert in feedback_alerts:
            start = pd.Timestamp(alert.start_ts)
            end = pd.Timestamp(alert.end_ts) + pd.Timedelta(minutes=15)
            if start.tzinfo is not None:
                start = start.tz_convert(None)
            if end.tzinfo is not None:
                end = end.tz_convert(None)
            df = df.loc[~df["timestamp"].between(start, end, inclusive="left")]
        if len(df) < settings.min_fit_samples:
            return None
        try:
            eng = PondEngine(detector=settings.detector,
                             vcfg=VerificationConfig(do_critical=settings.critical_do_mg_l)).fit(df)
        except ValueError:  # e.g. too few usable rows after impossible readings are dropped
            return None
        # Operator false-alarm decisions are durable in the alerts table. Replay
        # those decisions after rebuilding the in-memory model so a restart does
        # not silently discard learned calibration feedback.
        for alert in feedback_alerts:
            readings = load_df(db, pond.id, since=alert.start_ts, until=alert.end_ts + pd.Timedelta(minutes=15))
            if len(readings):
                eng.tune_false_alarm(readings)
        self._remember(pond.id, eng)
        return eng

    def get_or_fit(self, db: Session, pond_id: int) -> PondEngine | None:
        """After a restart or deploy the in-memory engines are gone: rebuild from stored history on first use."""
        eng = self.get(pond_id)
        if eng is None:
            pond = db.get(Pond, pond_id)
            if pond is not None:
                eng = self.fit_from_db(db, pond)
        return eng


registry = EngineRegistry()
