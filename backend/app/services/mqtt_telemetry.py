"""Durable, idempotent MQTT envelope processing through the existing ingest service."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session
from pydantic import ValidationError

from ..config import get_settings
from ..models import Device, Farm, MqttInbox, Pond
from ..routers.mqtt_internal import _UNKNOWN_DEVICE
from ..schemas import MqttTelemetryEnvelope, ReadingsIn
from .ingest import ingest

log = logging.getLogger(__name__)
MAX_MQTT_PAYLOAD_BYTES = 1024 * 1024
_TOPIC_RE = re.compile(r"\Aaquanexus/v1/devices/([0-9a-fA-F-]{36})/telemetry\Z")


@dataclass(frozen=True)
class MqttOutcome:
    status: str  # processed | duplicate | rejected | retry
    failure_code: str | None = None

    @property
    def acknowledge(self) -> bool:
        return self.status in {"processed", "duplicate", "rejected"}


def _increment(metrics, name: str, amount: int = 1) -> None:
    if metrics is not None:
        metrics.increment(name, amount)


def _topic_device_id(topic: str) -> UUID | None:
    match = _TOPIC_RE.fullmatch(topic)
    if match is None:
        return None
    try:
        parsed = UUID(match.group(1))
    except ValueError:
        return None
    return parsed if str(parsed) == match.group(1).lower() else None


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _safe_message_id(decoded: object, topic: str, digest: str) -> UUID:
    if isinstance(decoded, dict):
        value = decoded.get("message_id")
        if isinstance(value, str):
            try:
                return UUID(value)
            except ValueError:
                pass
    # Stable identity for malformed messages so their rejection is idempotent.
    return uuid5(NAMESPACE_URL, f"aquanexus-mqtt-reject:{topic}:{digest}")


def _parse_envelope(payload: bytes) -> tuple[MqttTelemetryEnvelope | None, dict | None, str | None]:
    if len(payload) > MAX_MQTT_PAYLOAD_BYTES:
        return None, None, "payload_too_large"
    try:
        decoded = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None, None, "invalid_json"
    if not isinstance(decoded, dict):
        return None, decoded if isinstance(decoded, dict) else None, "invalid_envelope"
    try:
        return MqttTelemetryEnvelope.model_validate(decoded), decoded, None
    except ValidationError:
        return None, decoded, "invalid_envelope"


def _claim_inbox(
    db: Session,
    device_id: UUID,
    message_id: UUID,
    payload_hash: str,
    now: datetime,
) -> tuple[MqttInbox | None, MqttOutcome | None]:
    dialect = db.get_bind().dialect.name
    insert = pg_insert if dialect == "postgresql" else sqlite_insert if dialect == "sqlite" else None
    if insert is None:
        raise RuntimeError(f"MQTT inbox is unsupported for database dialect {dialect}")

    db.execute(
        insert(MqttInbox)
        .values(
            device_id=device_id,
            message_id=message_id,
            payload_sha256=payload_hash,
            status="retry",
            attempt_count=0,
            received_at=now,
        )
        .on_conflict_do_nothing(index_elements=[MqttInbox.device_id, MqttInbox.message_id])
    )

    if dialect == "sqlite":
        # Acquire SQLite's writer lock before reading/updating this idempotency record.
        db.execute(
            update(MqttInbox)
            .where(MqttInbox.device_id == device_id, MqttInbox.message_id == message_id)
            .values(attempt_count=MqttInbox.attempt_count)
        )
    query = select(MqttInbox).where(
        MqttInbox.device_id == device_id, MqttInbox.message_id == message_id
    )
    if dialect == "postgresql":
        query = query.with_for_update()
    row = db.scalar(query)
    if row is None:
        raise RuntimeError("MQTT inbox row was not available after insert")

    if row.payload_sha256 != payload_hash:
        row.conflict_payload_sha256 = payload_hash
        row.failure_code = "message_id_payload_conflict"
        db.commit()
        return None, MqttOutcome("rejected", "message_id_payload_conflict")
    if row.status in {"processed", "rejected"}:
        db.commit()
        return None, MqttOutcome("duplicate")
    if row.status == "processing" and row.lease_until is not None and row.lease_until > now:
        db.rollback()
        return None, MqttOutcome("retry", "processing_lease_active")
    if row.next_attempt_at is not None and row.next_attempt_at > now:
        db.rollback()
        return None, MqttOutcome("retry", "retry_backoff_active")

    row.status = "processing"
    row.attempt_count += 1
    row.lease_until = now + timedelta(seconds=get_settings().mqtt_processing_lease_seconds)
    row.next_attempt_at = None
    row.failure_code = None
    db.commit()
    return row, None


def _finish_rejection(db: Session, row: MqttInbox, code: str, metrics=None) -> MqttOutcome:
    row.status = "rejected"
    row.failure_code = code
    row.processed_at = datetime.now(timezone.utc)
    row.lease_until = None
    row.next_attempt_at = None
    db.commit()
    _increment(metrics, "invalid_messages")
    _increment(metrics, "permanent_failures")
    return MqttOutcome("rejected", code)


def _schedule_retry(db: Session, device_id: UUID, message_id: UUID, attempt: int) -> None:
    cfg = get_settings()
    delay = min(cfg.mqtt_retry_base_seconds * (2 ** max(0, attempt - 1)), cfg.mqtt_retry_max_seconds)
    row = db.scalar(select(MqttInbox).where(
        MqttInbox.device_id == device_id, MqttInbox.message_id == message_id
    ))
    if row is None or row.status != "processing":
        return
    row.status = "retry"
    row.failure_code = "processing_error"
    row.lease_until = None
    row.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
    db.commit()


def process_mqtt_message(topic: str, payload: bytes, db: Session, metrics=None) -> MqttOutcome:
    started = time.monotonic()
    _increment(metrics, "messages_received")
    payload_hash = hashlib.sha256(payload).hexdigest()
    topic_device_id = _topic_device_id(topic)
    envelope, decoded, parse_error = _parse_envelope(payload)
    device_id = topic_device_id or _UNKNOWN_DEVICE
    message_id = envelope.message_id if envelope is not None else _safe_message_id(decoded, topic, payload_hash)

    row, prior = _claim_inbox(db, device_id, message_id, payload_hash, datetime.now(timezone.utc))
    if prior is not None:
        _increment(metrics, "duplicate_messages" if prior.status == "duplicate" else "redelivery_attempts")
        if prior.status == "rejected":
            _increment(metrics, "invalid_messages")
            _increment(metrics, "permanent_failures")
        return prior
    assert row is not None
    if topic_device_id is None:
        return _finish_rejection(db, row, "invalid_topic", metrics)
    if parse_error is not None:
        return _finish_rejection(db, row, parse_error, metrics)
    assert envelope is not None
    max_age = timedelta(seconds=get_settings().mqtt_max_message_age_seconds)
    if envelope.sent_at < datetime.now(timezone.utc) - max_age:
        return _finish_rejection(db, row, "stale_message", metrics)

    found = db.execute(
        select(Device, Pond)
        .join(Pond, Device.pond_id == Pond.id)
        .join(Farm, Pond.farm_id == Farm.id)
        .where(
            Device.id == topic_device_id,
            Device.status == "active",
            Farm.organization_id == Device.organization_id,
        )
    ).first()
    if found is None:
        return _finish_rejection(db, row, "unknown_or_inactive_device", metrics)
    device, pond = found
    try:
        received_at = datetime.now(timezone.utc)
        device.last_seen_at = received_at
        device.last_successful_ingestion_at = received_at
        ingest(db, pond, ReadingsIn(readings=envelope.readings, is_simulated=envelope.simulated),
               source_device_id=device.id)
        row.status = "processed"
        row.processed_at = datetime.now(timezone.utc)
        row.lease_until = None
        row.next_attempt_at = None
        row.failure_code = None
        db.commit()
    except Exception:
        db.rollback()
        try:
            _schedule_retry(db, device_id, message_id, row.attempt_count)
        except Exception:
            db.rollback()
        # Do not log the exception object: SQL/application errors may contain input values.
        log.warning("MQTT message processing failed; will retry (device=%s, message=%s)", device_id, message_id)
        _increment(metrics, "transient_failures")
        _increment(metrics, "redelivery_attempts")
        return MqttOutcome("retry", "processing_error")

    _increment(metrics, "messages_processed")
    if metrics is not None:
        metrics.observe_latency(time.monotonic() - started)
        metrics.set_last_success(datetime.now(timezone.utc))
    return MqttOutcome("processed")
