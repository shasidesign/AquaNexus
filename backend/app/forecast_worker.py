"""Durable, bounded model training and forecast generation worker."""
from __future__ import annotations

import logging
import signal
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from sqlalchemy import func, select, text

from .config import get_settings
from .db import SessionLocal
from .models import ForecastModel, ForecastRecord, ForecastTrainingJob
from .services.forecasting import (
    claim_training_jobs, discover_due_training_jobs, generate_active_forecasts,
    process_training_job,
)

log = logging.getLogger("aquasentinel.forecast.worker")
logging.basicConfig(level=logging.INFO, format='{"level":"%(levelname)s","logger":"%(name)s","message":"%(message)s"}')


class ForecastMetrics:
    def __init__(self):
        self.lock = threading.Lock()
        self.ready = False
        self.failures = 0
        self.training_succeeded = 0
        self.training_failed = 0
        self.forecast_ponds = 0
        self.forecast_failures = 0
        self.latency_sum = 0.0
        self.latency_count = 0
        self.last_success = 0.0
        self.values = {"active_models": 0, "forecast_records": 0,
                       "queued_training_jobs": 0, "retrying_training_jobs": 0}

    def record(self, succeeded: int, failed: int, forecast_ponds: int,
               forecast_failures: int, elapsed: float, counts: dict):
        with self.lock:
            self.training_succeeded += succeeded
            self.training_failed += failed
            self.forecast_ponds += forecast_ponds
            self.forecast_failures += forecast_failures
            self.failures += failed + forecast_failures
            self.latency_sum += elapsed
            self.latency_count += 1
            self.values.update(counts)
            self.last_success = datetime.now(timezone.utc).timestamp()
            self.ready = True

    def render(self) -> str:
        with self.lock:
            lines = []
            for key, value in sorted(self.values.items()):
                lines.extend((f"# TYPE aquanexus_forecast_{key} gauge", f"aquanexus_forecast_{key} {value}"))
            lines.extend(("# TYPE aquanexus_forecast_training_succeeded_total counter",
                          f"aquanexus_forecast_training_succeeded_total {self.training_succeeded}",
                          "# TYPE aquanexus_forecast_training_failed_total counter",
                          f"aquanexus_forecast_training_failed_total {self.training_failed}",
                          "# TYPE aquanexus_forecast_generation_failures_total counter",
                          f"aquanexus_forecast_generation_failures_total {self.forecast_failures}",
                          "# TYPE aquanexus_forecast_worker_failures_total counter",
                          f"aquanexus_forecast_worker_failures_total {self.failures}",
                          "# TYPE aquanexus_forecast_worker_latency_seconds_sum counter",
                          f"aquanexus_forecast_worker_latency_seconds_sum {self.latency_sum:.6f}",
                          "# TYPE aquanexus_forecast_worker_latency_seconds_count counter",
                          f"aquanexus_forecast_worker_latency_seconds_count {self.latency_count}",
                          "# TYPE aquanexus_forecast_last_success_timestamp_seconds gauge",
                          f"aquanexus_forecast_last_success_timestamp_seconds {self.last_success}"))
            return "\n".join(lines) + "\n"


class ForecastHealthHandler(BaseHTTPRequestHandler):
    metrics: ForecastMetrics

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
            status, body = (200, b'{"status":"ready"}') if ready else (503, b'{"status":"not_ready"}')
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


class ForecastWorker:
    def __init__(self):
        self.settings = get_settings()
        self.metrics = ForecastMetrics()
        self.stop_event = threading.Event()

    def run_once(self):
        started = time.monotonic()
        discover_due_training_jobs(self.settings.forecast_worker_batch_size * 4)
        job_ids = claim_training_jobs(self.settings.forecast_worker_batch_size)
        succeeded = failed = 0
        for job_id in job_ids:
            if process_training_job(job_id):
                succeeded += 1
            else:
                failed += 1
        forecast_ponds, forecast_failures = generate_active_forecasts(
            self.settings.forecast_worker_batch_size * 4)
        with SessionLocal() as db:
            counts = {
                "active_models": db.scalar(select(func.count()).select_from(ForecastModel).where(ForecastModel.status == "active")) or 0,
                "forecast_records": db.scalar(select(func.count()).select_from(ForecastRecord)) or 0,
                "queued_training_jobs": db.scalar(select(func.count()).select_from(ForecastTrainingJob).where(ForecastTrainingJob.status == "queued")) or 0,
                "retrying_training_jobs": db.scalar(select(func.count()).select_from(ForecastTrainingJob).where(ForecastTrainingJob.status == "retry")) or 0,
            }
        self.metrics.record(succeeded, failed, forecast_ponds, forecast_failures,
                            time.monotonic() - started, counts)

    def run(self):
        while not self.stop_event.is_set():
            try:
                self.run_once()
            except Exception:
                log.exception("Forecast worker cycle failed")
                with self.metrics.lock:
                    self.metrics.failures += 1
            self.stop_event.wait(self.settings.forecast_worker_interval_seconds)

    def stop(self):
        self.stop_event.set()


def main():
    worker = ForecastWorker()
    ForecastHealthHandler.metrics = worker.metrics
    server = ThreadingHTTPServer(("0.0.0.0", 9103), ForecastHealthHandler)
    threading.Thread(target=server.serve_forever, name="forecast-worker-health", daemon=True).start()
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
