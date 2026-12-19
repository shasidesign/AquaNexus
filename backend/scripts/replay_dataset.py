"""Replay a genuine recorded aquaculture CSV dataset into an isolated AquaNexus database.

Reuses aquasentinel_ml.realdata, process_mqtt_message, ingest, sensor_health, and PondEngine.
Defaults to an isolated SQLite database so persistent/production data is never polluted.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _num_or_none(value) -> float | None:
    if value is None or pd.isna(value):
        return None
    f = float(value)
    return f if f == f else None


def run_replay(csv_path: Path, db_url: str, max_days: float, batch_size: int) -> dict:
    # Configure isolated DB before importing app.db / app.models.
    os.environ["ENVIRONMENT"] = "test"
    os.environ["DATABASE_URL"] = db_url
    os.environ.setdefault("JWT_SECRET", "replay-validation-secret-0000000000000000")
    os.environ.setdefault("DEVICE_TOKEN_PEPPER", "replay-validation-pepper-0000000000000000")
    os.environ.setdefault("MQTT_CALLBACK_SECRET", "replay-callback-secret-0000000000000000")
    os.environ.setdefault("MQTT_WORKER_PASSWORD", "replay-worker-password-0000000000000000")
    os.environ.setdefault("MQTT_MANAGEMENT_KEY", "replay-mgmt-key")
    os.environ.setdefault("MQTT_MANAGEMENT_SECRET", "replay-mgmt-secret-000000000000000000")

    from sqlalchemy import func, select
    from aquasentinel_ml.realdata import load_sensor_csv, quality_report
    from app.config import get_settings

    get_settings.cache_clear()
    from app.db import SessionLocal, engine
    from app.models import (
        Alert, Base, Device, Farm, Organization, OrganizationMembership,
        Pond, Reading, SensorChannel, User,
    )
    from app.security import hash_password
    from app.services.engines import registry
    from app.services.mqtt_telemetry import process_mqtt_message

    Base.metadata.create_all(engine)

    df = load_sensor_csv(csv_path, pond_id=csv_path.stem, max_days=max_days)
    qreport = quality_report(df).to_dict(orient="records")

    with SessionLocal() as db:
        org = Organization(name=f"Dataset Replay — {csv_path.stem}")
        user = User(email=f"replay-{csv_path.stem.lower()}@validation.local",
                    password_hash=hash_password("ReplayValidation-2026!"), role="admin")
        db.add_all([org, user])
        db.flush()
        db.add(OrganizationMembership(organization_id=org.id, user_id=user.id, role="admin"))
        farm = Farm(organization_id=org.id, name="Udanor 2022 Public Benchmark")
        db.add(farm)
        db.flush()
        pond = Pond(farm_id=farm.id, name=csv_path.stem, species="african_catfish", operational_priority="normal")
        db.add(pond)
        db.flush()
        device = Device(
            organization_id=org.id,
            pond_id=pond.id,
            name=f"Replay Gateway {csv_path.stem}",
            serial_number=f"REPLAY-{csv_path.stem}",
            status="active",
            created_by_user_id=user.id,
        )
        db.add(device)
        db.flush()

        for param, lo, hi in (
            ("dissolved_oxygen", 0.0, 25.0),
            ("temperature", 0.0, 50.0),
            ("ph", 0.0, 14.0),
            ("ammonia", 0.0, 20.0),
        ):
            db.add(SensorChannel(
                device_id=device.id,
                parameter=param,
                sensor_serial_number=f"{param}-replay-1",
                measurement_min=lo,
                measurement_max=hi,
            ))
        db.commit()

        topic = f"aquanexus/v1/devices/{device.id}/telemetry"
        outcomes = {"processed": 0, "duplicate": 0, "rejected": 0, "retry": 0}
        seq = 0
        for start in range(0, len(df), batch_size):
            chunk = df.iloc[start:start + batch_size]
            readings = [{
                "ts": row["timestamp"].isoformat(),
                "temperature": _num_or_none(row["temperature"]),
                "dissolved_oxygen": _num_or_none(row["dissolved_oxygen"]),
                "ph": _num_or_none(row["ph"]),
                "ammonia_tan": _num_or_none(row["ammonia_tan"]),
            } for _, row in chunk.iterrows()]
            if not readings:
                continue
            payload = json.dumps({
                "message_id": str(uuid4()),
                "sent_at": datetime.now(timezone.utc).isoformat(),
                "sequence_number": seq,
                "readings": readings,
                # Mark as simulated/replay so historical benchmark data is never confused with live physical telemetry.
                "simulated": True,
            }).encode("utf-8")
            seq += 1
            out = process_mqtt_message(topic, payload, db)
            outcomes[out.status] = outcomes.get(out.status, 0) + 1

        quality_counts = dict(db.execute(
            select(Reading.quality, func.count()).where(Reading.pond_id == pond.id).group_by(Reading.quality)
        ).all())
        alert_counts = dict(db.execute(
            select(Alert.kind, func.count()).where(Alert.pond_id == pond.id).group_by(Alert.kind)
        ).all())
        total_readings = db.scalar(select(func.count()).select_from(Reading).where(Reading.pond_id == pond.id)) or 0
        eng = registry.get_or_fit(db, pond.id)

    return {
        "provenance": "Udanor et al. (2022) Data in Brief 43, 108400 (CC BY 4.0) — dataset replay",
        "csv": str(csv_path.name),
        "max_days": max_days,
        "resampled_rows": int(len(df)),
        "stored_readings": int(total_readings),
        "mqtt_batches": seq,
        "outcomes": outcomes,
        "quality_counts": quality_counts,
        "alert_counts": alert_counts,
        "engine_ready": eng is not None,
        "trained_on_samples": int(eng.n_fit_) if eng is not None else 0,
        "calibration_confidence": round(float(eng.calibrator.confidence()), 3) if eng is not None else 0.0,
        "source_quality_report": qreport,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", required=True, type=Path)
    parser.add_argument("--db", default="sqlite:///:memory:", help="Isolated SQLAlchemy DB URL (default: in-memory SQLite)")
    parser.add_argument("--max-days", type=float, default=14.0)
    parser.add_argument("--batch-size", type=int, default=96)
    args = parser.parse_args()
    result = run_replay(args.csv, args.db, args.max_days, args.batch_size)
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
