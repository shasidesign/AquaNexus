"""Periodic bounded sensor and gateway health evaluator."""
from __future__ import annotations

import json
import logging
import signal
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from sqlalchemy import text

from .config import get_settings
from .db import SessionLocal
from .services.sensor_health import evaluate_batch, health_counts

log = logging.getLogger("aquasentinel.health.worker")
logging.basicConfig(level=logging.INFO, format='{"level":"%(levelname)s","logger":"%(name)s","message":"%(message)s"}')


class HealthMetrics:
    SENSOR_STATES = ("unknown", "healthy", "degraded", "fault_suspected", "stale", "maintenance", "retired")
    GATEWAY_STATES = ("online", "stale", "offline", "unknown")

    def __init__(self):
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.ready = False
        self.evaluation_failures = 0
        self.evaluation_latency_sum = 0.0
        self.evaluation_latency_count = 0
        self.last_success_timestamp = 0.0
        self.values = {}
        for status in self.SENSOR_STATES:
            self.values[f"sensors_{status}"] = 0
        for status in self.GATEWAY_STATES:
            self.values[f"gateways_{status}"] = 0
        self.values["events_active"] = 0
        self.values["events_resolved"] = 0

    def record_cycle(self, values: dict, failures: int, elapsed: float):
        with self.lock:
            self.values.update(values)
            self.evaluation_failures += failures
            self.evaluation_latency_sum += elapsed
            self.evaluation_latency_count += 1
            self.last_success_timestamp = datetime.now(timezone.utc).timestamp()
            self.ready = True

    def render(self) -> str:
        with self.lock:
            values = dict(self.values)
            failures = self.evaluation_failures
            latency_sum = self.evaluation_latency_sum
            latency_count = self.evaluation_latency_count
            last = self.last_success_timestamp
        lines = []
        for key in sorted(values):
            lines.extend((f"# TYPE aquanexus_health_{key} gauge", f"aquanexus_health_{key} {values[key]}"))
        lines.extend(("# TYPE aquanexus_health_evaluation_failures_total counter",
                      f"aquanexus_health_evaluation_failures_total {failures}"))
        lines.extend(("# TYPE aquanexus_health_evaluation_latency_seconds_sum counter",
                      f"aquanexus_health_evaluation_latency_seconds_sum {latency_sum:.6f}"))
        lines.extend(("# TYPE aquanexus_health_evaluation_latency_seconds_count counter",
                      f"aquanexus_health_evaluation_latency_seconds_count {latency_count}"))
        lines.extend(("# TYPE aquanexus_health_last_success_timestamp_seconds gauge",
                      f"aquanexus_health_last_success_timestamp_seconds {last}"))
        return "\n".join(lines) + "\n"


class HealthHandler(BaseHTTPRequestHandler):
    metrics: HealthMetrics

    def do_GET(self):
        if self.path == "/health/live":
            status, body = 200, b'{"status":"ok"}'
        elif self.path == "/health/ready":
            with self.metrics.lock:
                ready = self.metrics.ready
            try:
                with SessionLocal() as db:
                    db.execute(text("SELECT 1"))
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


class HealthWorker:
    def __init__(self):
        self.settings = get_settings()
        self.metrics = HealthMetrics()
        self.stop_event = threading.Event()
        self.sensor_cursor = None
        self.device_cursor = None

    def run_once(self):
        started = time.monotonic()
        self.sensor_cursor, self.device_cursor, _processed, failures = evaluate_batch(
            limit=self.settings.sensor_health_worker_batch_size,
            sensor_cursor=self.sensor_cursor,
            device_cursor=self.device_cursor,
        )
        with SessionLocal() as db:
            counts = health_counts(db)
        self.metrics.record_cycle(counts, failures, time.monotonic() - started)

    def run(self):
        while not self.stop_event.is_set():
            try:
                self.run_once()
            except Exception:
                log.exception("Sensor health evaluation cycle failed")
                with self.metrics.lock:
                    self.metrics.evaluation_failures += 1
            self.stop_event.wait(self.settings.sensor_health_worker_interval_seconds)

    def stop(self):
        self.stop_event.set()


def main():
    worker = HealthWorker()
    HealthHandler.metrics = worker.metrics
    server = ThreadingHTTPServer(("0.0.0.0", 9102), HealthHandler)
    threading.Thread(target=server.serve_forever, name="sensor-health-metrics", daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: worker.stop())
    signal.signal(signal.SIGINT, lambda *_: worker.stop())
    try:
        worker.run()
    finally:
        worker.stop()
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
