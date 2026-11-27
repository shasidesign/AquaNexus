"""In-memory registry of trained per-pond engines.

Engines are rebuilt lazily from stored readings (train on what we had, score what is new).
TODO(production): persist fitted engines (joblib to object storage) and retrain on a schedule.
"""
from __future__ import annotations

import pandas as pd
from aquasentinel_ml import PondEngine
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Pond, Reading

COLS = ["temperature", "dissolved_oxygen", "ph", "ammonia_tan"]


def load_df(db: Session, pond_id: int, since=None, until=None, include_invalid=False) -> pd.DataFrame:
    q = select(Reading).where(Reading.pond_id == pond_id)
    if since is not None:
        q = q.where(Reading.ts >= since)
    if until is not None:
        q = q.where(Reading.ts < until)
    if not include_invalid:
        q = q.where(Reading.quality == "ok")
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
    def __init__(self):
        self._engines: dict[int, PondEngine] = {}

    def get(self, pond_id: int) -> PondEngine | None:
        return self._engines.get(pond_id)

    def clear(self) -> None:
        self._engines.clear()

    def fit_from_db(self, db: Session, pond: Pond, until=None) -> PondEngine | None:
        df = load_df(db, pond.id, until=until)
        if len(df) < get_settings().min_fit_samples:
            return None
        try:
            eng = PondEngine(detector=get_settings().detector).fit(df)
        except ValueError:  # e.g. too few usable rows after impossible readings are dropped
            return None
        self._engines[pond.id] = eng
        return eng

    def get_or_fit(self, db: Session, pond_id: int) -> PondEngine | None:
        """After a restart or deploy the in-memory engines are gone: rebuild from stored history on first use."""
        eng = self._engines.get(pond_id)
        if eng is None:
            pond = db.get(Pond, pond_id)
            if pond is not None:
                eng = self.fit_from_db(db, pond)
        return eng


registry = EngineRegistry()
