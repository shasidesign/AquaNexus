"""Bounded durable risk evaluation worker with per-pond isolation and retry."""
from __future__ import annotations

import json
import logging
import signal
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from sqlalchemy import func, or_, select, update, text

from .config import get_settings
from .db import SessionLocal
from .models import Farm, Pond, PondRiskAssessment, PondRiskJob
from .services.pond_risk import evaluate_pond
from .services.risk_jobs import enqueue

log = logging.getLogger("aquanexus.risk.worker")
logging.basicConfig(level=logging.INFO, format='{"level":"%(levelname)s","logger":"%(name)s","message":"%(message)s"}')


class RiskMetrics:
    def __init__(self):
        self.lock = threading.Lock()
        self.ready = False
        self.counts = {name: 0 for name in ("assessed", "normal", "watch", "warning", "critical", "unknown",
            "failures", "insufficient_evidence", "forecast_risk", "sensor_concerns", "backlog")}
        self.latency = 0.0
        self.last_success = 0.0

    def render(self):
        with self.lock:
            lines = []
            for name, value in sorted(self.counts.items()):
                lines.extend((f"# TYPE aquanexus_risk_{name} gauge", f"aquanexus_risk_{name} {value}"))
            lines.extend(("# TYPE aquanexus_risk_evaluation_latency_seconds gauge",
                          f"aquanexus_risk_evaluation_latency_seconds {self.latency:.6f}",
                          "# TYPE aquanexus_risk_last_success_timestamp_seconds gauge",
                          f"aquanexus_risk_last_success_timestamp_seconds {self.last_success:.3f}"))
            return "\n".join(lines) + "\n"


class RiskHealthHandler(BaseHTTPRequestHandler):
    metrics: RiskMetrics

    def do_GET(self):
        if self.path == "/health/live":
            code, body = 200, b'{"status":"ok"}'
        elif self.path == "/health/ready":
            with self.metrics.lock:
                ready = self.metrics.ready
            try:
                with SessionLocal() as db:
                    db.execute(text("SELECT 1"))
            except Exception:
                ready = False
            code, body = (200, b'{"status":"ready"}') if ready else (503, b'{"status":"not_ready"}')
        elif self.path == "/metrics":
            code, body = 200, self.metrics.render().encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        else:
            code, body = 404, b'{"detail":"Not found"}'
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        return


class RiskWorker:
    def __init__(self):
        self.settings = get_settings()
        self.metrics = RiskMetrics()
        self.stop_event = threading.Event()

    def discover(self):
        now = datetime.now(timezone.utc)
        with SessionLocal() as db:
            last_by_pond = select(PondRiskAssessment.pond_id.label("pond_id"),
                func.max(PondRiskAssessment.evaluated_at).label("evaluated_at")).group_by(PondRiskAssessment.pond_id).subquery()
            ponds = db.execute(select(Pond.id, Farm.organization_id).join(Farm, Farm.id == Pond.farm_id)
                .outerjoin(last_by_pond, last_by_pond.c.pond_id == Pond.id)
                .where(or_(last_by_pond.c.evaluated_at.is_(None),
                           last_by_pond.c.evaluated_at < now - timedelta(seconds=self.settings.risk_worker_interval_seconds)))
                .order_by(last_by_pond.c.evaluated_at.asc().nullsfirst(), Pond.id.asc())
                .limit(self.settings.risk_worker_batch_size * 4)).all()
            for pond_id, organization_id in ponds:
                try:
                    enqueue(db, organization_id, pond_id)
                    db.commit()
                except Exception:
                    db.rollback()
                    log.exception("risk job discovery failed pond_id=%s", pond_id)

    def claim(self):
        now = datetime.now(timezone.utc)
        ids = []
        with SessionLocal() as db:
            if db.get_bind().dialect.name == "sqlite":
                first_job = select(PondRiskJob.id).order_by(PondRiskJob.id).limit(1).scalar_subquery()
                db.execute(update(PondRiskJob).where(PondRiskJob.id == first_job)
                           .values(status=PondRiskJob.status))
            query = select(PondRiskJob).where(or_(
                (PondRiskJob.status.in_(["queued", "retry"]) & (PondRiskJob.available_at <= now)),
                (PondRiskJob.status == "running") & (PondRiskJob.lease_until < now)
            )).order_by(PondRiskJob.available_at, PondRiskJob.created_at).limit(self.settings.risk_worker_batch_size)
            if db.get_bind().dialect.name == "postgresql":
                query = query.with_for_update(skip_locked=True)
            jobs = db.scalars(query).all()
            for job in jobs:
                job.status = "running"
                job.attempt_count += 1
                job.lease_until = now + timedelta(minutes=5)
                ids.append(job.id)
            db.commit()
        return ids

    def process(self, job_id):
        started = time.monotonic()
        with SessionLocal() as db:
            job = db.get(PondRiskJob, job_id)
            if not job or job.status != "running":
                return False
            organization_id, pond_id, attempts = job.organization_id, job.pond_id, job.attempt_count
        try:
            with SessionLocal() as db:
                assessment = evaluate_pond(db, organization_id, pond_id)
            with SessionLocal() as db:
                job = db.get(PondRiskJob, job_id)
                if job:
                    job.status = "succeeded"
                    job.lease_until = None
                    job.error_code = None
                    db.commit()
            with self.metrics.lock:
                self.metrics.counts["assessed"] += 1
                self.metrics.counts[assessment.current_risk] += 1
                if assessment.current_risk == "unknown" or assessment.reliability == "unknown":
                    self.metrics.counts["insufficient_evidence"] += 1
                if assessment.forecast_risk in {"warning", "critical"}:
                    self.metrics.counts["forecast_risk"] += 1
                if assessment.reliability in {"degraded", "unreliable"}:
                    self.metrics.counts["sensor_concerns"] += 1
                self.metrics.latency = time.monotonic() - started
                self.metrics.last_success = datetime.now(timezone.utc).timestamp()
            return True
        except Exception as exc:
            log.exception("risk evaluation failed pond_id=%s", pond_id)
            with SessionLocal() as db:
                job = db.get(PondRiskJob, job_id)
                if job:
                    job.status = "retry" if attempts < 5 else "failed"
                    job.error_code = type(exc).__name__[:80]
                    job.lease_until = None
                    job.available_at = datetime.now(timezone.utc) + timedelta(seconds=min(300, 2 ** attempts))
                    db.commit()
            with self.metrics.lock:
                self.metrics.counts["failures"] += 1
            return False

    def run_once(self):
        self.discover()
        job_ids = self.claim()
        for job_id in job_ids:
            if self.stop_event.is_set():
                break
            self.process(job_id)
        with SessionLocal() as db:
            backlog = db.scalar(select(func.count()).select_from(PondRiskJob).where(
                PondRiskJob.status.in_(["queued", "retry", "running"]))) or 0
        with self.metrics.lock:
            self.metrics.counts["backlog"] = backlog
            self.metrics.ready = True

    def run(self):
        while not self.stop_event.is_set():
            try:
                self.run_once()
            except Exception:
                log.exception("risk worker cycle failed")
                with self.metrics.lock:
                    self.metrics.counts["failures"] += 1
            self.stop_event.wait(self.settings.risk_worker_interval_seconds)

    def stop(self):
        self.stop_event.set()


def main():
    worker = RiskWorker()
    RiskHealthHandler.metrics = worker.metrics
    server = ThreadingHTTPServer(("0.0.0.0", 9104), RiskHealthHandler)
    threading.Thread(target=server.serve_forever, name="risk-worker-health", daemon=True).start()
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
