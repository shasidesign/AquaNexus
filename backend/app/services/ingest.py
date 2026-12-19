"""Ingestion: validate -> de-duplicate -> store -> score -> upsert alerts."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
from aquasentinel_ml.config import VALID_RANGE
from aquasentinel_ml.verification import VerificationConfig, build_alerts, confirm, sensor_fault_mask
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Alert, Farm, Pond, Reading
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


def _existing_timestamps(db: Session, pond_id: int, lo: datetime, hi: datetime) -> set[datetime]:
    return set(db.scalars(select(Reading.ts).where(
        Reading.pond_id == pond_id, Reading.ts.between(lo, hi))))


def _insert_readings_conflict_safe(db: Session, rows: list[dict]) -> set[datetime]:
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        insert = postgresql_insert
    elif dialect == "sqlite":
        insert = sqlite_insert
    else:
        raise RuntimeError(f"Conflict-safe reading insertion is unsupported for {dialect}")

    inserted: set[datetime] = set()
    # Eight bound values per row; batches of 100 also fit older SQLite builds
    # with the traditional 999-variable limit.
    for offset in range(0, len(rows), 100):
        statement = insert(Reading).values(rows[offset:offset + 100]).on_conflict_do_nothing(
            index_elements=[Reading.pond_id, Reading.ts]
        ).returning(Reading.ts)
        inserted.update(db.scalars(statement))
    return inserted


def ingest(db: Session, pond: Pond, payload: ReadingsIn, *, source_device_id=None) -> IngestResult:
    cfg = get_settings()
    items = sorted(((as_utc(r.ts), r) for r in payload.readings), key=lambda x: x[0])
    lo, hi = items[0][0], items[-1][0]
    seen = _existing_timestamps(db, pond.id, lo, hi)
    candidates = []
    dup = 0
    for ts, r in items:
        if ts in seen:
            dup += 1
            continue
        seen.add(ts)
        q = classify(r)
        candidates.append({
            "pond_id": pond.id,
            "ts": ts,
            "temperature": r.temperature,
            "dissolved_oxygen": r.dissolved_oxygen,
            "ph": r.ph,
            "ammonia_tan": r.ammonia_tan,
            "is_simulated": payload.is_simulated,
            "quality": q,
        })
    inserted = _insert_readings_conflict_safe(db, candidates)
    stored = len(inserted)
    dup += len(candidates) - stored
    invalid = sum(row["quality"] == "invalid_range" for row in candidates if row["ts"] in inserted)
    missing = sum(row["quality"] == "missing" for row in candidates if row["ts"] in inserted)
    db.commit()

    created = updated = 0
    scoring = "cold_start_rule"
    eng = registry.get(pond.id)
    if eng is None:  # train on what we had BEFORE this batch, then score the batch
        before = db.scalar(select(func.count()).select_from(Reading).where(
            Reading.pond_id == pond.id, Reading.ts < lo, Reading.quality == "ok"))
        if before and before >= cfg.min_fit_samples:
            eng = registry.fit_from_db(db, pond, until=lo)
    # Analyze the submitted window even when every reading was already present.
    # A prior request may have committed readings and then failed during scoring
    # or alert generation; retrying the same batch must retry that work.
    win = load_df(db, pond.id, since=lo - cfg.context_samples * SAMPLE, include_invalid=True)
    win = win[win["timestamp"] <= pd.Timestamp(hi).tz_convert(None)].reset_index(drop=True)
    if len(win):
        if eng is not None:
            alerts, scoring = eng.process(win).alerts, "engine"
        else:
            alerts = _cold_start_alerts(win)
        created, updated = _upsert(db, pond, alerts, win, eng, "engine" if eng else "cold_start_rule")
    if source_device_id is not None:
        # Readings and water-quality alerts are already committed. A health
        # failure can therefore be retried by resubmitting the same HTTPS batch
        # or by the durable MQTT inbox without duplicating stored readings.
        from .sensor_health import evaluate_ingested_device
        evaluate_ingested_device(db, source_device_id, reading_window=(lo, hi))
    return IngestResult(received=len(items), stored=stored, duplicates=dup, invalid=int(invalid), missing=int(missing),
                        alerts_created=created, alerts_updated=updated, engine_ready=eng is not None, scoring=scoring)


def _cold_start_alerts(win: pd.DataFrame) -> pd.DataFrame:
    """Before an engine exists, only hard safety rules fire: DO below the critical floor, plus sensor faults."""
    vc = VerificationConfig(do_critical=get_settings().critical_do_mg_l)
    fault = sensor_fault_mask(win, vc)
    return build_alerts(win, confirm(np.zeros(len(win), bool), fault, win, vc), fault, vc)


def _lock_alert_upsert(db: Session, pond_id: int) -> None:
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        db.execute(select(Pond.id).where(Pond.id == pond_id).with_for_update()).scalar_one()
    elif dialect == "sqlite":
        # SQLite has no row-level FOR UPDATE. This write acquires its database
        # writer lock before alert lookup and holds it until _upsert commits.
        db.execute(update(Pond).where(Pond.id == pond_id).values(id=Pond.id))
    else:
        raise RuntimeError(f"Alert upsert locking is unsupported for {dialect}")


def _upsert(db: Session, pond: Pond, alerts: pd.DataFrame, win: pd.DataFrame, eng, source: str) -> tuple[int, int]:
    _lock_alert_upsert(db, pond.id)
    created = updated = 0
    gap = timedelta(minutes=get_settings().alert_merge_minutes)
    for a in alerts.itertuples():
        start, end = as_utc(a.start.to_pydatetime()), as_utc(a.end.to_pydatetime())
        seg = win[(win["timestamp"] >= a.start) & (win["timestamp"] <= a.end)]
        crit = a.kind == "water" and bool(len(seg)) and seg["dissolved_oxygen"].min() < get_settings().critical_do_mg_l
        severity = "critical" if crit else ("warning" if a.kind == "water" else "info")
        if a.kind == "water":
            expl = eng.explain(seg) if eng is not None else [{"channel": "dissolved_oxygen", "rule": "below critical floor"}]
        else:
            expl = [{"rule": "missing, impossible or stuck sensor readings"}]
        existing = db.scalars(select(Alert).where(
            Alert.pond_id == pond.id, Alert.kind == a.kind, Alert.status.in_(["open", "acknowledged"]),
            Alert.end_ts >= start - gap, Alert.start_ts <= end + gap)).first()
        created_alert = False
        if existing:
            existing.start_ts, existing.end_ts = min(existing.start_ts, start), max(existing.end_ts, end)
            existing.n_samples = int((existing.end_ts - existing.start_ts) / SAMPLE) + 1
            if severity == "critical":
                existing.severity = "critical"
            existing.explanation = json.dumps(expl)
            alert_record = existing
            updated += 1
        else:
            alert_record = Alert(pond_id=pond.id, kind=a.kind, severity=severity, start_ts=start, end_ts=end,
                         n_samples=int((end - start) / SAMPLE) + 1, source=source, explanation=json.dumps(expl))
            db.add(alert_record)
            created_alert = True
            created += 1
        # autoflush is disabled for application sessions. Flush each candidate
        # so subsequent lookups in this transaction see its inserted/expanded interval.
        db.flush()
        organization_id = db.scalar(select(Farm.organization_id).join(Pond, Pond.farm_id == Farm.id).where(Pond.id == pond.id))
        if created_alert:
            from .notifications import _event
            _event(db, organization_id, alert_record.id, "created", to_status="open",
                   details={"source": source, "kind": a.kind, "severity": severity})
        from .notifications import orchestrate_alert
        orchestrate_alert(db, alert_record, organization_id, now=end)
    db.commit()
    return created, updated
