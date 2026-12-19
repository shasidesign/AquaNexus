"""Standalone MQTT 5 consumer. Run with: python -m app.mqtt_worker"""
from __future__ import annotations

import logging
import signal
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import paho.mqtt.client as mqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties
from sqlalchemy import func, select, text

from .config import get_settings
from .db import SessionLocal
from .models import MqttInbox
from .services.mqtt_telemetry import process_mqtt_message

log = logging.getLogger("aquanexus.mqtt.worker")
logging.basicConfig(level=logging.INFO, format='{"level":"%(levelname)s","logger":"%(name)s","message":"%(message)s"}')


class WorkerMetrics:
    def __init__(self):
        self._lock = threading.Lock()
        self._counts: dict[str, int] = {}
        self._latency_sum = 0.0
        self._latency_count = 0
        self._last_success: datetime | None = None
        self.connected = False

    def increment(self, name: str, amount: int = 1):
        with self._lock:
            self._counts[name] = self._counts.get(name, 0) + amount

    def observe_latency(self, seconds: float):
        with self._lock:
            self._latency_sum += seconds
            self._latency_count += 1

    def set_last_success(self, value: datetime):
        with self._lock:
            self._last_success = value

    def render(self) -> str:
        with self._lock:
            counts = dict(self._counts)
            latency_sum, latency_count, last_success = self._latency_sum, self._latency_count, self._last_success
        lines = ["# HELP aquanexus_mqtt_worker_connected MQTT worker broker connection state", "# TYPE aquanexus_mqtt_worker_connected gauge", f"aquanexus_mqtt_worker_connected {1 if self.connected else 0}"]
        for name, value in sorted(counts.items()):
            lines.extend((f"# TYPE aquanexus_mqtt_{name} counter", f"aquanexus_mqtt_{name} {value}"))
        lines.extend(("# TYPE aquanexus_mqtt_processing_latency_seconds_sum counter", f"aquanexus_mqtt_processing_latency_seconds_sum {latency_sum:.6f}"))
        lines.extend(("# TYPE aquanexus_mqtt_processing_latency_seconds_count counter", f"aquanexus_mqtt_processing_latency_seconds_count {latency_count}"))
        lines.extend(("# TYPE aquanexus_mqtt_last_success_timestamp_seconds gauge", f"aquanexus_mqtt_last_success_timestamp_seconds {last_success.timestamp() if last_success else 0}"))
        try:
            with SessionLocal() as db:
                backlog = db.scalar(select(func.count()).select_from(MqttInbox).where(MqttInbox.status.in_(["retry", "processing"]))) or 0
            lines.extend(("# TYPE aquanexus_mqtt_inbox_backlog gauge", f"aquanexus_mqtt_inbox_backlog {backlog}"))
        except Exception:
            lines.extend(("# TYPE aquanexus_mqtt_inbox_backlog gauge", "aquanexus_mqtt_inbox_backlog -1"))
        return "\n".join(lines) + "\n"


class WorkerHealthHandler(BaseHTTPRequestHandler):
    metrics: WorkerMetrics

    def do_GET(self):
        if self.path == "/health/live":
            status, body = 200, b'{"status":"ok"}'
        elif self.path == "/health/ready":
            try:
                with SessionLocal() as db:
                    db.execute(text("SELECT 1"))
                ready = self.metrics.connected
            except Exception:
                ready = False
            status = 200 if ready else 503
            body = b'{"status":"ready"}' if ready else b'{"status":"not_ready"}'
        elif self.path == "/metrics":
            status, body = 200, self.metrics.render().encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        else:
            status, body = 404, b'{"detail":"Not found"}'
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format, *_args):
        return


class MqttWorker:
    def __init__(self):
        self.settings = get_settings()
        self.metrics = WorkerMetrics()
        self.stop_event = threading.Event()
        self.reconnect_wait = self.settings.mqtt_retry_base_seconds
        self.retry_count = 0
        self.client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=self.settings.mqtt_worker_client_id,
            protocol=mqtt.MQTTv5,
            manual_ack=True,
        )
        self.client.username_pw_set(self.settings.mqtt_worker_username, self.settings.mqtt_worker_password)
        self.client.reconnect_delay_set(min_delay=1, max_delay=self.settings.mqtt_retry_max_seconds)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self._set_connect_properties()

    def _set_connect_properties(self):
        self.connect_properties = Properties(PacketTypes.CONNECT)
        self.connect_properties.SessionExpiryInterval = self.settings.mqtt_session_expiry_seconds

    def _on_connect(self, client, _userdata, flags, reason_code, _properties):
        if reason_code.is_failure:
            self.metrics.connected = False
            log.warning("MQTT broker rejected worker connection (reason=%s)", reason_code)
            return
        self.metrics.connected = True
        self.retry_count = 0
        self.reconnect_wait = self.settings.mqtt_retry_base_seconds
        if not flags.session_present:
            result, _mid = client.subscribe("aquanexus/v1/devices/+/telemetry", qos=1)
            if result != mqtt.MQTT_ERR_SUCCESS:
                log.warning("MQTT worker subscription failed (code=%s)", result)
                client.disconnect()

    def _on_disconnect(self, _client, _userdata, _flags, _reason_code, _properties):
        self.metrics.connected = False

    def _on_message(self, client, _userdata, message):
        if message.dup:
            self.metrics.increment("redelivery_attempts")
        try:
            with SessionLocal() as db:
                outcome = process_mqtt_message(message.topic, message.payload, db, self.metrics)
        except Exception:
            # DB unavailable before a durable outcome: leave QoS 1 unacknowledged.
            self.metrics.increment("transient_failures")
            self.retry_count += 1
            self.reconnect_wait = min(
                self.settings.mqtt_retry_base_seconds * (2 ** (self.retry_count - 1)),
                self.settings.mqtt_retry_max_seconds,
            )
            log.warning("MQTT worker failed before durable outcome; reconnecting without acknowledgment")
            client.disconnect()
            return

        if outcome.acknowledge:
            rc = client.ack(message.mid, message.qos)
            if rc != mqtt.MQTT_ERR_SUCCESS:
                log.warning("MQTT acknowledgment failed; disconnecting for broker redelivery (code=%s)", rc)
                client.disconnect()
                return
            self.retry_count = 0
            self.reconnect_wait = self.settings.mqtt_retry_base_seconds
        else:
            self.retry_count += 1
            self.reconnect_wait = min(
                self.settings.mqtt_retry_base_seconds * (2 ** (self.retry_count - 1)),
                self.settings.mqtt_retry_max_seconds,
            )
            client.disconnect()

    def run(self):
        properties = self.connect_properties
        while not self.stop_event.is_set():
            try:
                self.client.connect(
                    self.settings.mqtt_broker_host,
                    self.settings.mqtt_broker_port,
                    keepalive=60,
                    # Reuse the stable worker client's broker session across process restarts.
                    # With the configured session expiry, an initial connection still creates
                    # a session when none exists; clearing it on every process start would drop
                    # QoS 1 deliveries queued while this worker was offline.
                    clean_start=False,
                    properties=properties,
                )
                self.client.loop_forever(retry_first_connection=True)
            except Exception:
                self.metrics.connected = False
                log.warning("MQTT worker connection loop failed; retrying")
            self.stop_event.wait(self.reconnect_wait)

    def stop(self):
        self.stop_event.set()
        try:
            self.client.disconnect()
        except Exception:
            pass


def main():
    worker = MqttWorker()
    WorkerHealthHandler.metrics = worker.metrics
    server = ThreadingHTTPServer((worker.settings.mqtt_worker_metrics_host, worker.settings.mqtt_worker_metrics_port), WorkerHealthHandler)
    server_thread = threading.Thread(target=server.serve_forever, name="mqtt-worker-health", daemon=True)
    server_thread.start()

    def shutdown(_signum, _frame):
        worker.stop()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        worker.run()
    finally:
        worker.stop()
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)


if __name__ == "__main__":
    main()
