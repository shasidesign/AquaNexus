"""Ingestion: validate -> de-duplicate -> store -> score -> upsert alerts."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
from aquasentinel_ml.config import VALID_RANGE
from aquasentinel_ml.verification import VerificationConfig, build_alerts, confirm, sensor_fault_mask
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Alert, Pond, Reading
from ..schemas import IngestResult, ReadingIn, ReadingsIn
from .engines import COLS, load_df, registry

SAMPLE = timedelta(minutes=15)


def as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def classify(r: ReadingIn) -> str:
    vals = {c: getattr(r, c) for c in COLS}
    for c, (lo, hi) in VALID_RANGE.items():
        v = vals[c]
        if v is not None and not (lo <= v <= hi):
            return "invalid_range"
    return "missing" if any(v is None for v in vals.values()) else "ok"


def ingest(db: Session, pond: Pond, payload: ReadingsIn) -> IngestResult:
    cfg = get_settings()
    items = sorted(((as_utc(r.ts), r) for r in payload.readings), key=lambda x: x[0])
    lo, hi = items[0][0], items[-1][0]
    seen = set(db.scalars(select(Reading.ts).where(Reading.pond_id == pond.id, Reading.ts.between(lo, hi))))
    stored = dup = invalid = missing = 0
    for ts, r in items:
        if ts in seen:
            dup += 1
            continue
        seen.add(ts)
        q = classify(r)
        invalid += q == "invalid_range"
        missing += q == "missing"
        db.add(Reading(pond_id=pond.id, ts=ts, temperature=r.temperature, dissolved_oxygen=r.dissolved_oxygen,
                       ph=r.ph, ammonia_tan=r.ammonia_tan, is_simulated=payload.is_simulated, quality=q))
        stored += 1
    db.commit()

    created = updated = 0
    scoring = "cold_start_rule"
    eng = registry.get(pond.id)
    if eng is None:  # train on what we had BEFORE this batch, then score the batch
        before = db.scalar(select(func.count()).select_from(Reading).where(
            Reading.pond_id == pond.id, Reading.ts < lo, Reading.quality == "ok"))
        if before and before >= cfg.min_fit_samples:
            eng = registry.fit_from_db(db, pond, until=lo)
    if stored:
        win = load_df(db, pond.id, since=lo - cfg.context_samples * SAMPLE, include_invalid=True)
        win = win[win["timestamp"] <= pd.Timestamp(hi).tz_convert(None)].reset_index(drop=True)
        if len(win):
            if eng is not None:
                alerts, scoring = eng.process(win).alerts, "engine"
            else:
                alerts = _cold_start_alerts(win)
            created, updated = _upsert(db, pond, alerts, win, eng, "engine" if eng else "cold_start_rule")
    return IngestResult(received=len(items), stored=stored, duplicates=dup, invalid=int(invalid), missing=int(missing),
                        alerts_created=created, alerts_updated=updated, engine_ready=eng is not None, scoring=scoring)


def _cold_start_alerts(win: pd.DataFrame) -> pd.DataFrame:
    """Before an engine exists, only hard safety rules fire: DO below the critical floor, plus sensor faults."""
    vc = VerificationConfig()
    fault = sensor_fault_mask(win, vc)
    return build_alerts(win, confirm(np.zeros(len(win), bool), fault, win, vc), fault, vc)


def _upsert(db: Session, pond: Pond, alerts: pd.DataFrame, win: pd.DataFrame, eng, source: str) -> tuple[int, int]:
    created = updated = 0
    gap = timedelta(minutes=get_settings().alert_merge_minutes)
    for a in alerts.itertuples():
        start, end = as_utc(a.start.to_pydatetime()), as_utc(a.end.to_pydatetime())
        seg = win[(win["timestamp"] >= a.start) & (win["timestamp"] <= a.end)]
        crit = a.kind == "water" and bool(len(seg)) and seg["dissolved_oxygen"].min() < VerificationConfig().do_critical
        severity = "critical" if crit else ("warning" if a.kind == "water" else "info")
        if a.kind == "water":
            expl = eng.explain(seg) if eng is not None else [{"channel": "dissolved_oxygen", "rule": "below critical floor"}]
        else:
            expl = [{"rule": "missing, impossible or stuck sensor readings"}]
        existing = db.scalars(select(Alert).where(
            Alert.pond_id == pond.id, Alert.kind == a.kind, Alert.status.in_(["open", "acknowledged"]),
            Alert.end_ts >= start - gap, Alert.start_ts <= end + gap)).first()
        if existing:
            existing.start_ts, existing.end_ts = min(existing.start_ts, start), max(existing.end_ts, end)
            existing.n_samples = int((existing.end_ts - existing.start_ts) / SAMPLE) + 1
            if severity == "critical":
                existing.severity = "critical"
            existing.explanation = json.dumps(expl)
            updated += 1
        else:
            db.add(Alert(pond_id=pond.id, kind=a.kind, severity=severity, start_ts=start, end_ts=end,
                         n_samples=int((end - start) / SAMPLE) + 1, source=source, explanation=json.dumps(expl)))
            created += 1
    db.commit()
    return created, updated
