"""Reference MQTT gateway with a durable SQLite publish outbox."""
from __future__ import annotations

import json
import os
import sqlite3
import ssl
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

import paho.mqtt.client as mqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

from .services.mqtt_telemetry import MAX_MQTT_PAYLOAD_BYTES


@dataclass(frozen=True)
class GatewayConfig:
    device_id: UUID
    credential: str
    host: str
    port: int
    ca_file: str
    outbox_path: str
    session_expiry_seconds: int = 604800
    max_outbox_rows: int = 10_000

    @classmethod
    def from_env(cls):
        raw_device = os.environ.get("AQUANEXUS_DEVICE_ID", "")
        credential = os.environ.get("AQUANEXUS_DEVICE_CREDENTIAL", "")
        try:
            device_id = UUID(raw_device)
        except ValueError as exc:
            raise ValueError("AQUANEXUS_DEVICE_ID must be a UUID") from exc
        if not credential.startswith("aqd_") or "." not in credential:
            raise ValueError("AQUANEXUS_DEVICE_CREDENTIAL is malformed")
        token_id, secret = credential[4:].split(".", 1)
        UUID(token_id)
        if len(secret) != 43:
            raise ValueError("AQUANEXUS_DEVICE_CREDENTIAL is malformed")
        return cls(
            device_id=device_id,
            credential=credential,
            host=os.environ.get("AQUANEXUS_MQTT_HOST", "localhost"),
            port=int(os.environ.get("AQUANEXUS_MQTT_PORT", "8883")),
            ca_file=os.environ.get("AQUANEXUS_MQTT_CA_FILE", ""),
            outbox_path=os.environ.get("AQUANEXUS_MQTT_OUTBOX", "aquanexus-outbox.sqlite3"),
            max_outbox_rows=max(1, int(os.environ.get("AQUANEXUS_MQTT_MAX_OUTBOX_ROWS", "10000"))),
        )


class SQLiteOutbox:
    def __init__(self, path: str, max_rows: int = 10_000):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._max_rows = max(1, max_rows)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS mqtt_outbox ("
            "message_id TEXT PRIMARY KEY, topic TEXT NOT NULL, payload BLOB NOT NULL, created_at TEXT NOT NULL)"
        )
        self._db.commit()

    def enqueue(self, message_id: UUID, topic: str, payload: bytes):
        with self._lock:
            count = self._db.execute("SELECT COUNT(*) FROM mqtt_outbox").fetchone()[0]
            if count >= self._max_rows:
                overflow = count - self._max_rows + 1
                self._db.execute(
                    "DELETE FROM mqtt_outbox WHERE message_id IN ("
                    "SELECT message_id FROM mqtt_outbox ORDER BY created_at ASC, rowid ASC LIMIT ?)",
                    (overflow,),
                )
            self._db.execute(
                "INSERT INTO mqtt_outbox(message_id, topic, payload, created_at) VALUES (?, ?, ?, ?)",
                (str(message_id), topic, payload, datetime.now(timezone.utc).isoformat()),
            )
            self._db.commit()

    def pending(self, limit: int = 32):
        with self._lock:
            return self._db.execute(
                "SELECT message_id, topic, payload FROM mqtt_outbox ORDER BY created_at ASC, rowid ASC LIMIT ?",
                (limit,),
            ).fetchall()

    def acknowledge(self, message_id: str):
        with self._lock:
            self._db.execute("DELETE FROM mqtt_outbox WHERE message_id=?", (message_id,))
            self._db.commit()

    def close(self):
        with self._lock:
            self._db.close()


class GatewayClient:
    def __init__(self, config: GatewayConfig):
        self.config = config
        self.outbox = SQLiteOutbox(config.outbox_path, max_rows=config.max_outbox_rows)
        self._pending_mid: dict[int, str] = {}
        self._lock = threading.Lock()
        self._confirmed = threading.Condition(self._lock)
        self._connected = threading.Event()
        self._stopping = False

        username, secret = self._parse_credential(config.credential)
        self.client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"aquanexus-device-{config.device_id}",
            protocol=mqtt.MQTTv5,
        )
        self.client.username_pw_set(username, secret)
        context = ssl.create_default_context(cafile=config.ca_file or None)
        context.verify_mode = ssl.CERT_REQUIRED
        context.check_hostname = True
        self.client.tls_set_context(context)
        self.client.reconnect_delay_set(1, 60)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_publish = self._on_publish

    @staticmethod
    def _parse_credential(value: str) -> tuple[str, str]:
        if not value.startswith("aqd_") or "." not in value:
            raise ValueError("Malformed device credential")
        credential_id, secret = value[4:].split(".", 1)
        UUID(credential_id)
        if len(secret) != 43:
            raise ValueError("Malformed device credential")
        return f"aqd_{credential_id}", secret

    def enqueue_readings(self, readings: list[dict], sequence_number: int, simulated: bool = False) -> UUID:
        if not 1 <= len(readings) <= 5000:
            raise ValueError("readings must contain 1 to 5000 entries")
        if isinstance(sequence_number, bool) or not isinstance(sequence_number, int) or sequence_number < 0:
            raise ValueError("sequence_number must be a non-negative integer")
        message_id = uuid4()
        envelope = {
            "message_id": str(message_id),
            "sent_at": datetime.now(timezone.utc).isoformat(),
            "sequence_number": sequence_number,
            "readings": readings,
            "simulated": simulated,
        }
        payload = json.dumps(envelope, separators=(",", ":"), allow_nan=False).encode("utf-8")
        if len(payload) > MAX_MQTT_PAYLOAD_BYTES:
            raise ValueError("telemetry exceeds the 1 MiB MQTT payload limit")
        topic = f"aquanexus/v1/devices/{self.config.device_id}/telemetry"
        self.outbox.enqueue(message_id, topic, payload)
        if self._connected.is_set():
            self.publish_pending()
        return message_id

    def _on_connect(self, _client, _userdata, _flags, reason_code, _properties):
        if reason_code.is_failure:
            self._connected.clear()
            return
        self._connected.set()
        self.publish_pending()

    def _on_disconnect(self, _client, _userdata, _flags, _reason_code, _properties):
        self._connected.clear()

    def _on_publish(self, _client, _userdata, mid, reason_code, _properties):
        if reason_code.is_failure:
            with self._lock:
                self._pending_mid.pop(mid, None)
            self.client.disconnect()
            return
        with self._confirmed:
            message_id = self._pending_mid.pop(mid, None)
            if message_id is not None:
                self.outbox.acknowledge(message_id)
            self._confirmed.notify_all()
        self.publish_pending()

    def publish_pending(self):
        if not self._connected.is_set() or self._stopping:
            return
        with self._lock:
            capacity = max(0, 32 - len(self._pending_mid))
        for message_id, topic, payload in self.outbox.pending(limit=capacity):
            properties = Properties(PacketTypes.PUBLISH)
            properties.MessageExpiryInterval = 604800
            with self._lock:
                info = self.client.publish(topic, payload, qos=1, retain=False, properties=properties)
                if info.rc != mqtt.MQTT_ERR_SUCCESS:
                    break
                self._pending_mid[info.mid] = message_id

    def start(self):
        properties = Properties(PacketTypes.CONNECT)
        properties.SessionExpiryInterval = self.config.session_expiry_seconds
        self.client.connect_async(
            self.config.host,
            self.config.port,
            keepalive=60,
            clean_start=mqtt.MQTT_CLEAN_START_FIRST_ONLY,
            properties=properties,
        )
        self.client.loop_start()

    def flush(self, timeout: float = 30.0) -> bool:
        deadline = datetime.now(timezone.utc).timestamp() + timeout
        with self._confirmed:
            while self.outbox.pending(limit=1):
                remaining = deadline - datetime.now(timezone.utc).timestamp()
                if remaining <= 0:
                    return False
                self._confirmed.wait(remaining)
            return True

    def close(self):
        self._stopping = True
        try:
            if self._connected.is_set():
                self.client.disconnect()
            self.client.loop_stop()
        finally:
            self.outbox.close()
