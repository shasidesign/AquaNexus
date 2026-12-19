"""Bounded notification outbox and escalation worker with lease recovery."""
from __future__ import annotations

import logging
import random
import signal
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from sqlalchemy import func, or_, select, update, text

from .config import get_settings
from .db import SessionLocal
from .models import (Alert, AlertEscalation, InAppNotification, NotificationOutbox,
                     NotificationPolicy, NotificationWorkerState, OrganizationMembership,
                     PushToken, User)
from .services.notification_providers import DeliveryResult, ExpoPushProvider, SMTPProvider
from .services.notifications import schedule_escalation_recipients

log = logging.getLogger("aquanexus.notification.worker")
logging.basicConfig(level=logging.INFO, format='{"level":"%(levelname)s","logger":"%(name)s","message":"%(message)s"}')


class NotificationMetrics:
    def __init__(self):
        self.lock = threading.Lock()
        self.ready = False
        self.processed = self.retried = self.permanent_failures = 0
        self.escalations = 0
        self.latency_sum = 0.0
        self.latency_count = 0
        self.last_success = 0.0
        self.outbox_backlog = 0
        self.escalation_backlog = 0
        self.providers = {"in_app": 1, "email": 0, "expo_push": 0}

    def render(self):
        with self.lock:
            lines = []
            for name, value in (("processed_total", self.processed), ("retry_total", self.retried),
                ("permanent_failures_total", self.permanent_failures), ("escalations_total", self.escalations),
                ("outbox_backlog", self.outbox_backlog), ("escalation_backlog", self.escalation_backlog),
                ("latency_seconds_sum", self.latency_sum), ("latency_seconds_count", self.latency_count),
                ("last_success_timestamp_seconds", self.last_success)):
                lines.extend((f"# TYPE aquanexus_notification_{name} gauge", f"aquanexus_notification_{name} {value}"))
            for provider, available in sorted(self.providers.items()):
                lines.append(f'aquanexus_notification_provider_available{{provider="{provider}"}} {available}')
            return "\n".join(lines) + "\n"


class NotificationHealthHandler(BaseHTTPRequestHandler):
    metrics: NotificationMetrics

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
            self.end_headers(); self.wfile.write(body); return
        else:
            code, body = 404, b'{"detail":"Not found"}'
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)

    def log_message(self, *_args):
        return


def _retry(db, row: NotificationOutbox, now: datetime, code: str):
    row.lease_until = None
    row.failure_code = code[:80]
    if row.attempt_count >= row.max_attempts:
        row.status = "failed_permanent"
        return "permanent"
    delay = min(row.max_retry_seconds, row.base_retry_seconds * (2 ** max(0, row.attempt_count - 1)))
    delay += random.randint(0, get_settings().notification_retry_jitter_seconds)
    row.next_attempt_at = now + timedelta(seconds=delay)
    row.status = "failed_retryable"
    return "retry"


class NotificationWorker:
    def __init__(self, smtp=None, expo=None):
        self.settings = get_settings()
        self.smtp = smtp or SMTPProvider(self.settings)
        self.expo = expo or ExpoPushProvider(self.settings)
        self.metrics = NotificationMetrics()
        self.stop_event = threading.Event()

    def claim_outbox(self, now: datetime | None = None) -> list[int]:
        now = now or datetime.now(timezone.utc)
        with SessionLocal() as db:
            query = select(NotificationOutbox).where(or_(
                NotificationOutbox.status.in_(["pending", "deferred", "failed_retryable"]) &
                (NotificationOutbox.next_attempt_at <= now),
                (NotificationOutbox.status == "processing") & (NotificationOutbox.lease_until < now)
            )).order_by(NotificationOutbox.next_attempt_at, NotificationOutbox.created_at)
            if db.get_bind().dialect.name == "postgresql":
                query = query.with_for_update(skip_locked=True)
            elif db.get_bind().dialect.name == "sqlite":
                first = select(NotificationOutbox.id).order_by(NotificationOutbox.id).limit(1).scalar_subquery()
                db.execute(update(NotificationOutbox).where(NotificationOutbox.id == first)
                           .values(status=NotificationOutbox.status))
            else:
                raise RuntimeError("Notification outbox claiming unsupported for database")
            rows = db.scalars(query.limit(self.settings.notification_worker_batch_size)).all()
            ids = []
            for row in rows:
                row.status = "processing"
                row.attempt_count += 1
                row.lease_until = now + timedelta(seconds=self.settings.notification_lease_seconds)
                ids.append(row.id)
            db.commit()
            return ids

    def process_outbox(self, outbox_id: int, now: datetime | None = None) -> bool:
        started = time.monotonic()
        now = now or datetime.now(timezone.utc)
        with SessionLocal() as db:
            row = db.get(NotificationOutbox, outbox_id)
            if row is None or row.status != "processing":
                return False
            user = db.get(User, row.recipient_user_id)
            alert = db.get(Alert, row.alert_id)
            if user is None or not user.is_active or alert is None:
                row.status = "failed_permanent"; row.failure_code = "recipient_or_alert_unavailable"; row.lease_until = None
                db.commit(); self._record("permanent", started); return False
            if alert.status in {"resolved", "false_alarm"}:
                row.status = "cancelled"; row.failure_code = alert.status; row.lease_until = None
                db.commit(); return False
            member = db.scalar(select(OrganizationMembership.id).where(
                OrganizationMembership.organization_id == row.organization_id,
                OrganizationMembership.user_id == user.id))
            if not member:
                row.status = "failed_permanent"; row.failure_code = "recipient_membership_removed"; row.lease_until = None
                db.commit(); self._record("permanent", started); return False
            if row.stage.startswith("escalation") and alert.status != "open":
                row.status = "cancelled"; row.failure_code = "alert_acknowledged_or_closed"; row.lease_until = None
                db.commit(); return False
            channel, destination = row.channel, None
            if channel == "in_app":
                existing = db.scalar(select(InAppNotification).where(
                    InAppNotification.idempotency_key == row.idempotency_key))
                if existing is None:
                    db.add(InAppNotification(organization_id=row.organization_id, user_id=user.id,
                        alert_id=alert.id, idempotency_key=row.idempotency_key,
                        title=row.title, body=row.body))
                row.status = "delivered"; row.sent_at = now; row.failure_code = None; row.lease_until = None
                db.commit(); self._record("delivered", started); return True
            if channel == "email":
                destination = user.email if user.email and "@" in user.email else None
                if destination is None:
                    row.status = "failed_permanent"; row.failure_code = "recipient_email_missing"; row.lease_until = None
                    db.commit(); self._record("permanent", started); return False
            elif channel == "expo_push":
                token = db.get(PushToken, row.push_token_id) if row.push_token_id else None
                if token is None or not token.active or token.user_id != user.id or token.organization_id != row.organization_id:
                    row.status = "failed_permanent"; row.failure_code = "push_token_unavailable"; row.lease_until = None
                    db.commit(); self._record("permanent", started); return False
                destination = token
            else:
                row.status = "failed_permanent"; row.failure_code = "unsupported_channel"; row.lease_until = None
                db.commit(); self._record("permanent", started); return False
            # The provider call happens after the claim transaction; leases prevent duplicate sends.
            values = (channel, destination, row.title, row.body, row.alert_id)
        result = self._deliver(*values)
        with SessionLocal() as db:
            row = db.get(NotificationOutbox, outbox_id)
            if row is None or row.status != "processing":
                return False
            row.lease_until = None
            row.failure_code = result.failure_code
            if result.status in {"accepted", "delivered"}:
                row.status = "accepted" if result.status == "accepted" else "delivered"
                row.provider_reference = result.provider_reference
                row.sent_at = now
                if channel == "expo_push" and result.status == "accepted":
                    row.next_attempt_at = now + timedelta(minutes=15)
            elif result.invalid_destination and row.push_token_id:
                token = db.get(PushToken, row.push_token_id)
                if token:
                    token.active = False
                row.status = "failed_permanent"
            elif result.status == "retryable":
                outcome = _retry(db, row, now, result.failure_code or "provider_retryable_error")
                self._record(outcome, started)
                with self.metrics.lock:
                    self.metrics.providers[channel] = 0
            else:
                row.status = "failed_permanent"
                self._record("permanent", started)
                with self.metrics.lock:
                    self.metrics.providers[channel] = 0
            db.commit()
        if result.status in {"accepted", "delivered"}:
            self._record("delivered", started)
            with self.metrics.lock:
                if channel == "email": self.metrics.providers["email"] = 1
                if channel == "expo_push": self.metrics.providers["expo_push"] = 1
            return True
        return False

    def _deliver(self, channel, destination, title, body, alert_id) -> DeliveryResult:
        if channel == "email":
            return self.smtp.send(destination, title, body)
        if channel == "expo_push":
            return self.expo.send(destination.token, title, body, alert_id)
        return DeliveryResult("permanent", failure_code="unsupported_channel")

    def _record(self, outcome: str, started: float):
        with self.metrics.lock:
            self.metrics.processed += 1
            self.metrics.latency_sum += time.monotonic() - started
            self.metrics.latency_count += 1
            self.metrics.last_success = datetime.now(timezone.utc).timestamp()
            if outcome == "retry": self.metrics.retried += 1
            if outcome == "permanent": self.metrics.permanent_failures += 1

    def process_receipts(self, now: datetime | None = None):
        now = now or datetime.now(timezone.utc)
        provider_refs = []
        with SessionLocal() as db:
            if db.get_bind().dialect.name == "sqlite":
                first = select(NotificationOutbox.id).where(NotificationOutbox.status == "accepted",
                    NotificationOutbox.channel == "expo_push").order_by(NotificationOutbox.id).limit(1).scalar_subquery()
                db.execute(update(NotificationOutbox).where(NotificationOutbox.id == first)
                           .values(status=NotificationOutbox.status))
            query = select(NotificationOutbox).where(NotificationOutbox.status == "accepted",
                NotificationOutbox.channel == "expo_push", NotificationOutbox.provider_reference.is_not(None),
                NotificationOutbox.next_attempt_at <= now,
                or_(NotificationOutbox.lease_until.is_(None), NotificationOutbox.lease_until < now))
            if db.get_bind().dialect.name == "postgresql": query = query.with_for_update(skip_locked=True)
            rows = db.scalars(query.order_by(NotificationOutbox.next_attempt_at).limit(
                self.settings.notification_worker_batch_size)).all()
            for row in rows:
                row.lease_until = now + timedelta(seconds=self.settings.notification_lease_seconds)
                provider_refs.append((row.id, row.provider_reference))
            db.commit()
        if not provider_refs:
            return
        try:
            receipts = self.expo.receipts([reference for _, reference in provider_refs])
        except Exception:
            for row_id, _ in provider_refs:
                with SessionLocal() as db:
                    row = db.get(NotificationOutbox, row_id)
                    if row and row.status == "accepted":
                        row.lease_until = None; row.next_attempt_at = now + timedelta(minutes=5)
                        row.failure_code = "expo_receipt_provider_error"; db.commit()
            return
        by_ref = {reference: row_id for row_id, reference in provider_refs}
        for reference, receipt in receipts.items():
            row_id = by_ref.get(reference)
            if row_id is None: continue
            with SessionLocal() as db:
                row = db.get(NotificationOutbox, row_id)
                if not row or row.status != "accepted": continue
                status = receipt.get("status")
                details = receipt.get("details") or {}
                if status == "ok":
                    row.status = "delivered"; row.failure_code = None
                else:
                    code = str(details.get("error") or "expo_receipt_error")[:80]
                    if code == "DeviceNotRegistered":
                        token = db.get(PushToken, row.push_token_id) if row.push_token_id else None
                        if token: token.active = False
                        row.status = "failed_permanent"; row.failure_code = code
                    elif code in {"MessageRateExceeded", "ExpoServerError"}:
                        _retry(db, row, now, code)
                    else:
                        row.status = "failed_permanent"; row.failure_code = code
                row.lease_until = None
                db.commit()

    def process_escalations(self, now: datetime | None = None):
        now = now or datetime.now(timezone.utc)
        with SessionLocal() as db:
            query = select(AlertEscalation).where(or_(
                AlertEscalation.status.in_(["pending", "retry"]) & (AlertEscalation.due_at <= now),
                (AlertEscalation.status == "processing") & (AlertEscalation.lease_until < now)
            )).order_by(AlertEscalation.due_at).limit(self.settings.notification_worker_batch_size)
            if db.get_bind().dialect.name == "postgresql":
                query = query.with_for_update(skip_locked=True)
            elif db.get_bind().dialect.name == "sqlite":
                first = select(AlertEscalation.id).order_by(AlertEscalation.id).limit(1).scalar_subquery()
                db.execute(update(AlertEscalation).where(AlertEscalation.id == first)
                           .values(status=AlertEscalation.status))
            steps = db.scalars(query).all()
            ids = []
            for step in steps:
                step.status = "processing"; step.attempt_count += 1
                step.lease_until = now + timedelta(seconds=self.settings.notification_lease_seconds)
                ids.append(step.id)
            db.commit()
        completed = 0
        for step_id in ids:
            try:
                with SessionLocal() as db:
                    step = db.get(AlertEscalation, step_id)
                    if not step or step.status != "processing": continue
                    alert = db.get(Alert, step.alert_id)
                    policy = db.get(NotificationPolicy, step.policy_id)
                    if alert and policy:
                        schedule_escalation_recipients(db, step, alert, policy, now=now)
                        db.commit(); completed += 1
            except Exception:
                log.exception("Notification escalation processing failed step_id=%s", step_id)
                with SessionLocal() as db:
                    step = db.get(AlertEscalation, step_id)
                    if step:
                        step.status = "retry" if step.attempt_count < 5 else "failed"
                        step.failure_code = "escalation_processing_error"
                        step.lease_until = None
                        step.due_at = now + timedelta(seconds=min(300, 2 ** step.attempt_count))
                        db.commit()
        with self.metrics.lock:
            self.metrics.escalations += completed

    def run_once(self):
        self.process_escalations()
        self.process_receipts()
        for outbox_id in self.claim_outbox():
            if self.stop_event.is_set(): break
            try:
                self.process_outbox(outbox_id)
            except Exception:
                log.exception("Notification outbox processing failed id=%s", outbox_id)
                with SessionLocal() as db:
                    row = db.get(NotificationOutbox, outbox_id)
                    if row and row.status == "processing":
                        _retry(db, row, datetime.now(timezone.utc), "worker_processing_error")
                        db.commit()
                with self.metrics.lock: self.metrics.permanent_failures += 1
        with SessionLocal() as db:
            outbox = db.scalar(select(func.count()).select_from(NotificationOutbox).where(
                NotificationOutbox.status.in_(["pending", "processing", "deferred", "failed_retryable"]))) or 0
            escalations = db.scalar(select(func.count()).select_from(AlertEscalation).where(
                AlertEscalation.status.in_(["pending", "processing", "retry"]))) or 0
            state = db.get(NotificationWorkerState, "notification")
            if state is None:
                state = NotificationWorkerState(name="notification"); db.add(state)
            state.last_started_at = state.last_success_at = datetime.now(timezone.utc)
            state.last_error_code = None
            state.outbox_backlog = outbox; state.escalation_backlog = escalations
            db.commit()
        with self.metrics.lock:
            self.metrics.outbox_backlog = outbox
            self.metrics.escalation_backlog = escalations
            self.metrics.ready = True

    def run(self):
        while not self.stop_event.is_set():
            try:
                self.run_once()
            except Exception:
                log.exception("Notification worker cycle failed")
                with self.metrics.lock:
                    self.metrics.providers["in_app"] = 0
            self.stop_event.wait(self.settings.notification_worker_interval_seconds)

    def stop(self):
        self.stop_event.set()


def main():
    worker = NotificationWorker()
    NotificationHealthHandler.metrics = worker.metrics
    server = ThreadingHTTPServer(("0.0.0.0", 9105), NotificationHealthHandler)
    threading.Thread(target=server.serve_forever, name="notification-worker-health", daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: worker.stop())
    signal.signal(signal.SIGINT, lambda *_: worker.stop())
    try:
        worker.run()
    finally:
        worker.stop(); server.shutdown(); server.server_close()


if __name__ == "__main__":
    main()
