"""Reproducible virtual sensor simulator reusing AquaNexus's GatewayClient and MQTT pipeline.

Emits clearly marked virtual telemetry (simulated=True) with per-device sequence numbers
and UUID message IDs. Supports either live MQTT TLS publishing via GatewayClient or
isolated local validation (--dry-run-local) without touching persistent databases.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def build_scenario_envelopes(scenario: str, now: datetime | None = None) -> list[tuple[str, dict]]:
    ts = now or datetime.now(timezone.utc)
    if scenario == "valid":
        return [("valid", {
            "message_id": str(uuid4()),
            "sent_at": ts.isoformat(),
            "sequence_number": 1,
            "readings": [{
                "ts": ts.isoformat(),
                "temperature": 27.4,
                "dissolved_oxygen": 6.2,
                "ph": 7.4,
                "ammonia_tan": 0.25,
            }],
            "simulated": True,
        })]
    if scenario == "critical_do_with_ph_fault":
        return [("critical_do_with_ph_fault", {
            "message_id": str(uuid4()),
            "sent_at": ts.isoformat(),
            "sequence_number": 2,
            "readings": [{
                "ts": ts.isoformat(),
                "temperature": 28.1,
                "dissolved_oxygen": 1.3,
                "ph": 99.0,  # Faulty pH probe must not suppress critical DO alert.
                "ammonia_tan": 0.3,
            }],
            "simulated": True,
        })]
    if scenario == "duplicate":
        shared_id = str(uuid4())
        env = {
            "message_id": shared_id,
            "sent_at": ts.isoformat(),
            "sequence_number": 3,
            "readings": [{
                "ts": ts.isoformat(),
                "temperature": 27.0,
                "dissolved_oxygen": 6.0,
                "ph": 7.3,
                "ammonia_tan": 0.2,
            }],
            "simulated": True,
        }
        return [("first", env), ("duplicate", env)]
    if scenario == "stale":
        old = ts - timedelta(days=10)
        return [("stale", {
            "message_id": str(uuid4()),
            "sent_at": old.isoformat(),
            "sequence_number": 4,
            "readings": [{
                "ts": old.isoformat(),
                "temperature": 27.0,
                "dissolved_oxygen": 6.0,
                "ph": 7.3,
                "ammonia_tan": 0.2,
            }],
            "simulated": True,
        })]
    if scenario == "missing":
        return [("missing_do", {
            "message_id": str(uuid4()),
            "sent_at": ts.isoformat(),
            "sequence_number": 5,
            "readings": [{
                "ts": ts.isoformat(),
                "temperature": 27.0,
                "dissolved_oxygen": None,
                "ph": 7.3,
                "ammonia_tan": 0.2,
            }],
            "simulated": True,
        })]
    raise ValueError(f"Unknown scenario: {scenario}")


def run_dry_run_local(scenarios: list[str]) -> dict:
    os.environ["ENVIRONMENT"] = "test"
    os.environ["DATABASE_URL"] = "sqlite:///:memory:"
    os.environ.setdefault("JWT_SECRET", "vsim-secret-000000000000000000000000")
    os.environ.setdefault("DEVICE_TOKEN_PEPPER", "vsim-pepper-000000000000000000000000")
    os.environ.setdefault("MQTT_CALLBACK_SECRET", "vsim-callback-0000000000000000000000")
    os.environ.setdefault("MQTT_WORKER_PASSWORD", "vsim-worker-000000000000000000000000")
    os.environ.setdefault("MQTT_MANAGEMENT_KEY", "vsim-mgmt-key")
    os.environ.setdefault("MQTT_MANAGEMENT_SECRET", "vsim-mgmt-secret-0000000000000000000")

    from sqlalchemy import select
    from app.config import get_settings

    get_settings.cache_clear()
    from app.db import SessionLocal, engine
    from app.gateway_client import SQLiteOutbox
    from app.models import Alert, Base, Device, Farm, Organization, OrganizationMembership, Pond, User
    from app.security import hash_password
    from app.services.mqtt_telemetry import process_mqtt_message

    Base.metadata.create_all(engine)
    results: list[dict] = []

    with tempfile.TemporaryDirectory() as tmpdir:
        outbox = SQLiteOutbox(str(Path(tmpdir) / "vsim-outbox.sqlite3"), max_rows=100)
        try:
            with SessionLocal() as db:
                org = Organization(name="Virtual Sensor Validation")
                user = User(email="vsim@validation.local",
                            password_hash=hash_password("VirtualSimPass-2026!"), role="admin")
                db.add_all([org, user])
                db.flush()
                db.add(OrganizationMembership(organization_id=org.id, user_id=user.id, role="admin"))
                farm = Farm(organization_id=org.id, name="Virtual Farm")
                db.add(farm)
                db.flush()
                pond = Pond(farm_id=farm.id, name="Virtual Pond 1", species="nile_tilapia")
                db.add(pond)
                db.flush()
                device = Device(
                    organization_id=org.id, pond_id=pond.id, name="Virtual Gateway",
                    serial_number="VSIM-GW-001", status="active", created_by_user_id=user.id,
                )
                db.add(device)
                db.commit()

                topic = f"aquanexus/v1/devices/{device.id}/telemetry"
                base_now = datetime.now(timezone.utc)
                for idx, sc in enumerate(scenarios):
                    scenario_ts = base_now - timedelta(minutes=(len(scenarios) - 1 - idx) * 15)
                    for step, env in build_scenario_envelopes(sc, now=scenario_ts):
                        payload = json.dumps(env).encode("utf-8")
                        outbox.enqueue(uuid4(), topic, payload)
                        out = process_mqtt_message(topic, payload, db)
                        results.append({
                            "scenario": sc,
                            "step": step,
                            "status": out.status,
                            "failure_code": out.failure_code,
                        })
                critical_alerts = db.scalars(select(Alert).where(
                    Alert.pond_id == pond.id, Alert.kind == "water", Alert.severity == "critical"
                )).all()
                return {
                    "mode": "dry-run-local (isolated SQLite, virtual telemetry simulated=True)",
                    "results": results,
                    "critical_water_alerts": len(critical_alerts),
                    "outbox_buffered_count": len(outbox.pending(limit=200)),
                }
        finally:
            outbox.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run-local", action="store_true", help="Run scenarios against isolated in-memory SQLite")
    parser.add_argument("--scenarios", nargs="+",
                        default=["valid", "duplicate", "missing", "stale", "critical_do_with_ph_fault"])
    args = parser.parse_args()
    if args.dry_run_local:
        print(json.dumps(run_dry_run_local(args.scenarios), indent=2))
        return
    # Live MQTT TLS mode uses GatewayClient.from_env()
    from app.gateway_client import GatewayClient, GatewayConfig
    client = GatewayClient(GatewayConfig.from_env())
    client.start()
    try:
        seq = 0
        for sc in args.scenarios:
            for _step, env in build_scenario_envelopes(sc):
                client.enqueue_readings(env["readings"], sequence_number=seq, simulated=True)
                seq += 1
        if not client.flush(timeout=60):
            raise SystemExit("Timed out waiting for MQTT publish confirmations")
    finally:
        client.close()


if __name__ == "__main__":
    main()
