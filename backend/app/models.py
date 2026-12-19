from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, Uuid, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .db import UTCDateTime


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Organization(Base):
    __tablename__ = "organizations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    # Legacy compatibility only. Authorization uses OrganizationMembership.role.
    role: Mapped[str] = mapped_column(String(20), default="operator")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now)


class RevokedToken(Base):
    """Explicitly revoked JWT identifiers (jti) until their natural expiry."""
    __tablename__ = "revoked_tokens"
    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True, nullable=False)
    revoked_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)


class OrganizationMembership(Base):
    __tablename__ = "organization_memberships"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(20), default="operator")  # admin | operator
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now)
    __table_args__ = (UniqueConstraint("organization_id", "user_id", name="uq_org_membership"),)


class Farm(Base):
    __tablename__ = "farms"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))


class Pond(Base):
    __tablename__ = "ponds"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    farm_id: Mapped[int] = mapped_column(ForeignKey("farms.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    species: Mapped[str] = mapped_column(String(80), default="generic_warm_water_freshwater")
    life_stage: Mapped[str | None] = mapped_column(String(80), nullable=True)
    operational_priority: Mapped[str] = mapped_column(String(12), default="normal", nullable=False)
    __table_args__ = (CheckConstraint("operational_priority IN ('normal','high','critical')",
                                      name="ck_pond_operational_priority"),)


class Device(Base):
    """An organization-owned ingestion gateway assigned to one pond."""
    __tablename__ = "devices"
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    pond_id: Mapped[int] = mapped_column(ForeignKey("ponds.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    serial_number: Mapped[str] = mapped_column(String(120), nullable=False)
    manufacturer: Mapped[str | None] = mapped_column(String(120), nullable=True)
    hardware_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    firmware_version: Mapped[str | None] = mapped_column(String(80), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    created_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, onupdate=_now, nullable=False)
    last_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_successful_ingestion_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    organization = relationship("Organization")
    pond = relationship("Pond")
    created_by = relationship("User")
    credentials = relationship("DeviceCredential", back_populates="device", cascade="all, delete-orphan")

    __table_args__ = (
        UniqueConstraint("organization_id", "serial_number", name="uq_devices_org_serial"),
        CheckConstraint("status IN ('active', 'suspended', 'revoked')", name="ck_devices_status"),
        Index("ix_devices_organization_pond", "organization_id", "pond_id"),
        Index(
            "uq_devices_active_pond", "pond_id", unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
    )


class DeviceCredential(Base):
    """Public credential identity and keyed digest; plaintext is never persisted."""
    __tablename__ = "device_credentials"
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    device_id: Mapped[UUID] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), nullable=False, index=True)
    secret_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    device = relationship("Device", back_populates="credentials")

    __table_args__ = (
        CheckConstraint("status IN ('active', 'revoked')", name="ck_device_credentials_status"),
        Index("ix_device_credentials_device_status", "device_id", "status"),
    )


class SensorHealthConfiguration(Base):
    """Organization-level evaluation defaults; individual channels may override sampling thresholds."""
    __tablename__ = "sensor_health_configurations"
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True)
    evaluation_window_hours: Mapped[int] = mapped_column(Integer, default=24, nullable=False)
    minimum_samples: Mapped[int] = mapped_column(Integer, default=8, nullable=False)
    calibration_due_warning_days: Mapped[int] = mapped_column(Integer, default=14, nullable=False)
    gateway_sampling_interval_seconds: Mapped[int] = mapped_column(Integer, default=900, nullable=False)
    gateway_stale_threshold_seconds: Mapped[int] = mapped_column(Integer, default=1800, nullable=False)
    gateway_offline_threshold_seconds: Mapped[int] = mapped_column(Integer, default=3600, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, onupdate=_now, nullable=False)

    __table_args__ = (
        CheckConstraint("evaluation_window_hours BETWEEN 1 AND 720", name="ck_sensor_health_config_window"),
        CheckConstraint("minimum_samples BETWEEN 3 AND 500", name="ck_sensor_health_config_min_samples"),
        CheckConstraint("calibration_due_warning_days BETWEEN 0 AND 365", name="ck_sensor_health_config_calibration_days"),
        CheckConstraint("gateway_sampling_interval_seconds > 0 AND gateway_stale_threshold_seconds >= gateway_sampling_interval_seconds AND gateway_offline_threshold_seconds > gateway_stale_threshold_seconds", name="ck_sensor_health_config_gateway_thresholds"),
    )


class SensorChannel(Base):
    """One physical probe channel; the readings table cannot identify redundant probes."""
    __tablename__ = "sensor_channels"
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    device_id: Mapped[UUID] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), nullable=False)
    parameter: Mapped[str] = mapped_column(String(32), nullable=False)
    sensor_serial_number: Mapped[str | None] = mapped_column(String(120), nullable=True)
    manufacturer: Mapped[str | None] = mapped_column(String(120), nullable=True)
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    installed_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)
    expected_sampling_interval_seconds: Mapped[int] = mapped_column(Integer, default=900, nullable=False)
    stale_threshold_seconds: Mapped[int] = mapped_column(Integer, default=1800, nullable=False)
    stale_grace_seconds: Mapped[int] = mapped_column(Integer, default=300, nullable=False)
    configuration_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    calibration_date: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    calibration_due_date: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    calibration_status: Mapped[str] = mapped_column(String(20), default="unknown", nullable=False)
    measurement_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    measurement_max: Mapped[float | None] = mapped_column(Float, nullable=True)
    stuck_tolerance: Mapped[float | None] = mapped_column(Float, nullable=True)
    stuck_min_samples: Mapped[int] = mapped_column(Integer, default=8, nullable=False)
    stuck_min_duration_seconds: Mapped[int] = mapped_column(Integer, default=3600, nullable=False)
    stuck_consecutive_evaluations: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    max_rate_per_minute: Mapped[float | None] = mapped_column(Float, nullable=True)
    rate_consecutive_evaluations: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    noise_mad_limit: Mapped[float | None] = mapped_column(Float, nullable=True)
    noise_min_samples: Mapped[int] = mapped_column(Integer, default=12, nullable=False)
    noise_min_duration_seconds: Mapped[int] = mapped_column(Integer, default=3600, nullable=False)
    recovery_sample_count: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, onupdate=_now, nullable=False)

    device = relationship("Device")
    __table_args__ = (
        CheckConstraint("parameter IN ('dissolved_oxygen', 'ph', 'temperature', 'ammonia')", name="ck_sensor_channels_parameter"),
        CheckConstraint("status IN ('active', 'maintenance', 'retired')", name="ck_sensor_channels_status"),
        CheckConstraint("calibration_status IN ('unknown', 'current', 'due', 'overdue', 'failed')", name="ck_sensor_channels_calibration_status"),
        CheckConstraint("measurement_min IS NULL OR measurement_max IS NULL OR measurement_min < measurement_max", name="ck_sensor_channels_measurement_bounds"),
        CheckConstraint("expected_sampling_interval_seconds > 0 AND stale_threshold_seconds > 0 AND stale_grace_seconds >= 0", name="ck_sensor_channels_sampling"),
        CheckConstraint("stuck_min_samples >= 3 AND stuck_min_duration_seconds > 0 AND stuck_consecutive_evaluations > 0", name="ck_sensor_channels_stuck_config"),
        CheckConstraint("rate_consecutive_evaluations > 0 AND noise_min_samples >= 3 AND noise_min_duration_seconds > 0 AND recovery_sample_count > 0", name="ck_sensor_channels_hysteresis"),
        Index(
            "uq_sensor_channels_device_parameter_not_retired", "device_id", "parameter", unique=True,
            postgresql_where=text("status IN ('active', 'maintenance')"),
            sqlite_where=text("status IN ('active', 'maintenance')"),
        ),
        Index("ix_sensor_channels_device_status", "device_id", "status"),
    )


class SensorCalibration(Base):
    __tablename__ = "sensor_calibrations"
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    sensor_id: Mapped[UUID] = mapped_column(ForeignKey("sensor_channels.id", ondelete="CASCADE"), nullable=False)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    calibration_date: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    due_date: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    result: Mapped[str] = mapped_column(String(12), nullable=False)
    reference_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    observed_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    tolerance: Mapped[float | None] = mapped_column(Float, nullable=True)
    notes: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    recorded_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)

    __table_args__ = (
        CheckConstraint("result IN ('pass', 'fail')", name="ck_sensor_calibrations_result"),
        CheckConstraint("due_date IS NULL OR due_date > calibration_date", name="ck_sensor_calibrations_due_after_calibration"),
        CheckConstraint("tolerance IS NULL OR tolerance >= 0", name="ck_sensor_calibrations_tolerance"),
        CheckConstraint("reference_value IS NULL OR observed_value IS NULL OR tolerance IS NOT NULL", name="ck_sensor_calibrations_comparison_tolerance"),
        Index("ix_sensor_calibrations_sensor_date", "sensor_id", "calibration_date"),
        Index("ix_sensor_calibrations_organization_date", "organization_id", "calibration_date"),
    )


class SensorHealthState(Base):
    __tablename__ = "sensor_health_states"
    sensor_id: Mapped[UUID] = mapped_column(ForeignKey("sensor_channels.id", ondelete="CASCADE"), primary_key=True)
    status: Mapped[str] = mapped_column(String(20), default="unknown", nullable=False)
    health_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    valid_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_evaluated_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_valid_sample_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_received_sample_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    consecutive_missing_samples: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    consecutive_diagnostic_failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    diagnostic_streaks: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    active_diagnostic_reasons: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    configuration_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, onupdate=_now, nullable=False)

    __table_args__ = (
        CheckConstraint("status IN ('unknown', 'healthy', 'degraded', 'fault_suspected', 'maintenance', 'retired')", name="ck_sensor_health_states_status"),
        CheckConstraint("health_score IS NULL OR health_score BETWEEN 0 AND 100", name="ck_sensor_health_states_score"),
        CheckConstraint("confidence BETWEEN 0 AND 1", name="ck_sensor_health_states_confidence"),
        CheckConstraint("valid_ratio IS NULL OR valid_ratio BETWEEN 0 AND 1", name="ck_sensor_health_states_valid_ratio"),
        Index("ix_sensor_health_states_status", "status"),
    )


class GatewayHealthState(Base):
    __tablename__ = "gateway_health_states"
    device_id: Mapped[UUID] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="unknown", nullable=False)
    expected_sampling_interval_seconds: Mapped[int] = mapped_column(Integer, default=900, nullable=False)
    stale_threshold_seconds: Mapped[int] = mapped_column(Integer, default=1800, nullable=False)
    offline_threshold_seconds: Mapped[int] = mapped_column(Integer, default=3600, nullable=False)
    last_message_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_evaluated_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    consecutive_recovery_messages: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_recovery_message_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, onupdate=_now, nullable=False)

    __table_args__ = (
        CheckConstraint("status IN ('online', 'stale', 'offline', 'unknown')", name="ck_gateway_health_states_status"),
        CheckConstraint("expected_sampling_interval_seconds > 0 AND stale_threshold_seconds > 0 AND offline_threshold_seconds > stale_threshold_seconds", name="ck_gateway_health_states_thresholds"),
        CheckConstraint("consecutive_recovery_messages >= 0", name="ck_gateway_health_states_recovery_count"),
        Index("ix_gateway_health_states_status", "status"),
    )


class SensorHealthEvent(Base):
    __tablename__ = "sensor_health_events"
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    device_id: Mapped[UUID] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), nullable=False)
    sensor_id: Mapped[UUID | None] = mapped_column(ForeignKey("sensor_channels.id", ondelete="CASCADE"), nullable=True)
    pond_id: Mapped[int] = mapped_column(ForeignKey("ponds.id", ondelete="CASCADE"), nullable=False)
    fault_type: Mapped[str] = mapped_column(String(48), nullable=False)
    severity: Mapped[str] = mapped_column(String(12), nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="active", nullable=False)
    first_detected_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    last_observed_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    evidence: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    configuration_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    recovery_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_recovery_sample_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    resolution_information: Mapped[str | None] = mapped_column(String(500), nullable=True)
    active_key: Mapped[str | None] = mapped_column(String(160), nullable=True, unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, onupdate=_now, nullable=False)

    __table_args__ = (
        CheckConstraint("severity IN ('info', 'warning', 'critical')", name="ck_sensor_health_events_severity"),
        CheckConstraint("status IN ('active', 'resolved')", name="ck_sensor_health_events_status"),
        CheckConstraint("(status = 'active' AND active_key IS NOT NULL AND resolved_at IS NULL) OR (status = 'resolved' AND active_key IS NULL AND resolved_at IS NOT NULL)", name="ck_sensor_health_events_active_key"),
        Index("ix_sensor_health_events_org_status_first", "organization_id", "status", "first_detected_at"),
        Index("ix_sensor_health_events_device_fault_status", "device_id", "fault_type", "status"),
        Index("ix_sensor_health_events_sensor_fault_status", "sensor_id", "fault_type", "status"),
        Index("ix_sensor_health_events_pond_first", "pond_id", "first_detected_at"),
    )


class MqttInbox(Base):
    """Durable processing/idempotency record; payload bytes are never stored."""
    __tablename__ = "mqtt_inbox"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # No FK: preserve auditable rejection rows for unknown/deleted device IDs.
    device_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    message_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    conflict_payload_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="processing")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    received_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    processed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    next_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    failure_code: Mapped[str | None] = mapped_column(String(80), nullable=True)

    __table_args__ = (
        UniqueConstraint("device_id", "message_id", name="uq_mqtt_inbox_device_message"),
        CheckConstraint("status IN ('processing', 'retry', 'processed', 'rejected')", name="ck_mqtt_inbox_status"),
        Index("ix_mqtt_inbox_status_retry", "status", "next_attempt_at"),
    )


class Reading(Base):
    """Time-series table. Keep (pond_id, ts) as the PK for de-duplication and Timescale."""
    __tablename__ = "readings"
    pond_id: Mapped[int] = mapped_column(ForeignKey("ponds.id"), primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, primary_key=True)
    temperature: Mapped[float | None] = mapped_column(Float, nullable=True)
    dissolved_oxygen: Mapped[float | None] = mapped_column(Float, nullable=True)
    ph: Mapped[float | None] = mapped_column(Float, nullable=True)
    ammonia_tan: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False)
    quality: Mapped[str] = mapped_column(String(20), default="ok")

    # TimescaleDB's default hypertable index (also useful for latest-reading
    # queries). Declaring it keeps ORM metadata aligned with production DDL.
    __table_args__ = (Index("readings_ts_idx", ts.desc()),)


class Alert(Base):
    __tablename__ = "alerts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    pond_id: Mapped[int] = mapped_column(ForeignKey("ponds.id"), index=True)
    kind: Mapped[str] = mapped_column(String(10))
    severity: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20), default="open")
    start_ts: Mapped[datetime] = mapped_column(UTCDateTime)
    end_ts: Mapped[datetime] = mapped_column(UTCDateTime)
    n_samples: Mapped[int] = mapped_column(Integer, default=1)
    source: Mapped[str] = mapped_column(String(20), default="engine")
    explanation: Mapped[str] = mapped_column(Text, default="[]")
    priority: Mapped[str] = mapped_column(String(16), default="medium", nullable=False)
    priority_factors: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    handled_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    acknowledgement_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    resolution_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, onupdate=_now)
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (
        CheckConstraint("priority IN ('informational','low','medium','high','critical')", name="ck_alerts_priority"),
        CheckConstraint("version > 0", name="ck_alerts_version"),
        Index("ix_alerts_pond_status", "pond_id", "status"),
    )


class AlertEvent(Base):
    """Append-only, tenant-scoped incident timeline."""
    __tablename__ = "alert_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alerts.id", ondelete="CASCADE"), nullable=False)
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    note: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    details: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    __table_args__ = (Index("ix_alert_events_tenant_alert", "organization_id", "alert_id", "created_at"),)


class NotificationPolicy(Base):
    """Immutable policy revisions; the JSON config is validated by the API."""
    __tablename__ = "notification_policies"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    farm_id: Mapped[int | None] = mapped_column(ForeignKey("farms.id", ondelete="CASCADE"), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="draft", nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    config: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    activated_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    __table_args__ = (
        CheckConstraint("status IN ('draft','active','retired')", name="ck_notification_policy_status"),
        UniqueConstraint("organization_id", "farm_id", "version", name="uq_notification_policy_version"),
        Index("ix_notification_policy_scope", "organization_id", "farm_id", "status"),
    )


class PondOperatorAssignment(Base):
    __tablename__ = "pond_operator_assignments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    pond_id: Mapped[int] = mapped_column(ForeignKey("ponds.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    assigned_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    __table_args__ = (UniqueConstraint("pond_id", "user_id", name="uq_pond_operator_assignment"),
                      Index("ix_pond_operator_org_pond", "organization_id", "pond_id", "active"))


class PushToken(Base):
    __tablename__ = "push_tokens"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    token: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    device_label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    __table_args__ = (Index("ix_push_tokens_owner", "organization_id", "user_id", "active"),)


class NotificationPreference(Base):
    __tablename__ = "notification_preferences"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    channels: Mapped[str] = mapped_column(Text, default='["in_app"]', nullable=False)
    timezone: Mapped[str] = mapped_column(String(80), default="UTC", nullable=False)
    quiet_hours: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, onupdate=_now, nullable=False)
    __table_args__ = (UniqueConstraint("organization_id", "user_id", name="uq_notification_preference_owner"),)


class InAppNotification(Base):
    __tablename__ = "in_app_notifications"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alerts.id", ondelete="CASCADE"), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    body: Mapped[str] = mapped_column(String(300), nullable=False)
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    __table_args__ = (Index("ix_in_app_user_created", "organization_id", "user_id", "created_at"),)


class NotificationOutbox(Base):
    __tablename__ = "notification_outbox"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alerts.id", ondelete="CASCADE"), nullable=False)
    recipient_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    push_token_id: Mapped[int | None] = mapped_column(ForeignKey("push_tokens.id", ondelete="SET NULL"), nullable=True)
    policy_id: Mapped[int] = mapped_column(ForeignKey("notification_policies.id", ondelete="RESTRICT"), nullable=False)
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    priority: Mapped[str] = mapped_column(String(16), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(220), nullable=False, unique=True)
    stage: Mapped[str] = mapped_column(String(24), default="initial", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="pending", nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    body: Mapped[str] = mapped_column(String(300), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    base_retry_seconds: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    max_retry_seconds: Mapped[int] = mapped_column(Integer, default=900, nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    provider_reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    failure_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    __table_args__ = (
        CheckConstraint("channel IN ('in_app','email','expo_push')", name="ck_outbox_channel"),
        CheckConstraint("priority IN ('informational','low','medium','high','critical')", name="ck_outbox_priority"),
        CheckConstraint("status IN ('pending','processing','accepted','delivered','failed_retryable','failed_permanent','cancelled','deferred')", name="ck_outbox_status"),
        CheckConstraint("attempt_count >= 0 AND max_attempts > 0 AND base_retry_seconds > 0 AND max_retry_seconds >= base_retry_seconds", name="ck_outbox_attempts"),
        Index("ix_outbox_due", "status", "next_attempt_at"),
        Index("ix_outbox_tenant_alert", "organization_id", "alert_id", "created_at"),
    )


class AlertEscalation(Base):
    __tablename__ = "alert_escalations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alerts.id", ondelete="CASCADE"), nullable=False)
    policy_id: Mapped[int] = mapped_column(ForeignKey("notification_policies.id", ondelete="RESTRICT"), nullable=False)
    step_index: Mapped[int] = mapped_column(Integer, nullable=False)
    target_role: Mapped[str | None] = mapped_column(String(20), nullable=True)
    target_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    channels: Mapped[str] = mapped_column(Text, default='["in_app"]', nullable=False)
    due_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(220), nullable=False, unique=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    failure_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    __table_args__ = (CheckConstraint("status IN ('pending','processing','complete','retry','cancelled','failed')", name="ck_alert_escalation_status"),
                      Index("ix_alert_escalation_due", "status", "due_at"),
                      UniqueConstraint("alert_id", "policy_id", "step_index", name="uq_alert_escalation_step"))


class NotificationDeferral(Base):
    __tablename__ = "notification_deferrals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    outbox_id: Mapped[int] = mapped_column(ForeignKey("notification_outbox.id", ondelete="CASCADE"), nullable=False)
    reason: Mapped[str] = mapped_column(String(80), nullable=False)
    deferred_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    resume_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)


class NotificationWorkerState(Base):
    __tablename__ = "notification_worker_state"
    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    last_started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    outbox_backlog: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    escalation_backlog: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class ForecastModel(Base):
    __tablename__ = "forecast_models"
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    pond_id: Mapped[int] = mapped_column(ForeignKey("ponds.id", ondelete="CASCADE"), nullable=False)
    parameter: Mapped[str] = mapped_column(String(32), nullable=False)
    horizon_hours: Mapped[int] = mapped_column(Integer, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    algorithm: Mapped[str] = mapped_column(String(32), nullable=False)
    model_version: Mapped[str] = mapped_column(String(80), nullable=False)
    feature_version: Mapped[str] = mapped_column(String(80), nullable=False)
    training_start: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    training_end: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    training_sample_count: Mapped[int] = mapped_column(Integer, nullable=False)
    validation_metrics: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    test_metrics: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    interval_calibration: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    selection_status: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="candidate")
    artifact_ref: Mapped[str | None] = mapped_column(String(80), nullable=True)
    artifact_checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    trained_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    promoted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    promotion_reason: Mapped[str | None] = mapped_column(String(240), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)

    __table_args__ = (
        CheckConstraint("parameter IN ('dissolved_oxygen', 'ph', 'temperature', 'ammonia')", name="ck_forecast_models_parameter"),
        CheckConstraint("horizon_hours IN (1, 6, 24)", name="ck_forecast_models_horizon"),
        CheckConstraint("revision > 0 AND training_sample_count >= 0", name="ck_forecast_models_counts"),
        CheckConstraint("selection_status IN ('qualified', 'baseline', 'insufficient_data', 'validation_failed')", name="ck_forecast_models_selection_status"),
        CheckConstraint("status IN ('candidate', 'active', 'retired', 'failed')", name="ck_forecast_models_status"),
        UniqueConstraint("organization_id", "pond_id", "parameter", "horizon_hours", "revision", name="uq_forecast_model_revision"),
        Index("uq_forecast_model_active", "pond_id", "parameter", "horizon_hours", unique=True,
              postgresql_where=text("status = 'active'"), sqlite_where=text("status = 'active'")),
        Index("ix_forecast_models_org_pond", "organization_id", "pond_id", "status"),
    )


class ForecastTrainingJob(Base):
    __tablename__ = "forecast_training_jobs"
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    pond_id: Mapped[int] = mapped_column(ForeignKey("ponds.id", ondelete="CASCADE"), nullable=False)
    requested_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    requested_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    available_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, onupdate=_now, nullable=False)

    __table_args__ = (
        CheckConstraint("status IN ('queued', 'running', 'retry', 'succeeded', 'failed')", name="ck_forecast_jobs_status"),
        CheckConstraint("attempt_count >= 0", name="ck_forecast_jobs_attempts"),
        Index("uq_forecast_jobs_active_pond", "pond_id", unique=True,
              postgresql_where=text("status IN ('queued', 'running', 'retry')"),
              sqlite_where=text("status IN ('queued', 'running', 'retry')")),
        Index("ix_forecast_jobs_claim", "status", "available_at"),
    )


class ForecastRecord(Base):
    __tablename__ = "forecast_records"
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    pond_id: Mapped[int] = mapped_column(ForeignKey("ponds.id", ondelete="CASCADE"), nullable=False)
    model_id: Mapped[UUID | None] = mapped_column(ForeignKey("forecast_models.id", ondelete="SET NULL"), nullable=True)
    parameter: Mapped[str] = mapped_column(String(32), nullable=False)
    horizon_hours: Mapped[int] = mapped_column(Integer, nullable=False)
    forecast_origin: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    target_timestamp: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    predicted_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    lower_bound: Mapped[float | None] = mapped_column(Float, nullable=True)
    upper_bound: Mapped[float | None] = mapped_column(Float, nullable=True)
    interval_level: Mapped[float | None] = mapped_column(Float, nullable=True)
    calibration_sample_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    method: Mapped[str] = mapped_column(String(32), nullable=False)
    quality_status: Mapped[str] = mapped_column(String(32), nullable=False)
    quality_evidence: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    data_watermark: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    model_version: Mapped[str | None] = mapped_column(String(80), nullable=True)
    feature_version: Mapped[str | None] = mapped_column(String(80), nullable=True)
    generated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)

    __table_args__ = (
        CheckConstraint("parameter IN ('dissolved_oxygen', 'ph', 'temperature', 'ammonia')", name="ck_forecast_records_parameter"),
        CheckConstraint("horizon_hours IN (1, 6, 24)", name="ck_forecast_records_horizon"),
        CheckConstraint("quality_status IN ('model_forecast', 'baseline_forecast', 'insufficient_data', 'sensor_unhealthy', 'stale_data', 'validation_failed')", name="ck_forecast_records_quality"),
        CheckConstraint("predicted_value IS NULL OR lower_bound IS NULL OR upper_bound IS NULL OR lower_bound <= predicted_value AND predicted_value <= upper_bound", name="ck_forecast_records_interval"),
        CheckConstraint("interval_level IS NULL OR interval_level > 0 AND interval_level < 1", name="ck_forecast_records_interval_level"),
        UniqueConstraint("organization_id", "pond_id", "parameter", "horizon_hours", "forecast_origin", "target_timestamp", name="uq_forecast_record_origin_target"),
        Index("ix_forecast_records_org_pond_target", "organization_id", "pond_id", "target_timestamp"),
        Index("ix_forecast_records_latest", "pond_id", "parameter", "horizon_hours", "forecast_origin"),
    )


class PondRiskProfile(Base):
    """Versioned, tenant supplied operating limits. No biological defaults are applied."""
    __tablename__ = "pond_risk_profiles"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    farm_id: Mapped[int | None] = mapped_column(ForeignKey("farms.id", ondelete="CASCADE"), nullable=True)
    pond_id: Mapped[int | None] = mapped_column(ForeignKey("ponds.id", ondelete="CASCADE"), nullable=True)
    species: Mapped[str] = mapped_column(String(80), nullable=False)
    life_stage: Mapped[str | None] = mapped_column(String(80), nullable=True)
    operating_conditions: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="draft", nullable=False)
    effective_from: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    effective_until: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    configuration_source: Mapped[str] = mapped_column(String(240), nullable=False)
    thresholds: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    approved_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    __table_args__ = (
        CheckConstraint("status IN ('draft','validated','active','retired')", name="ck_risk_profiles_status"),
        CheckConstraint("version > 0", name="ck_risk_profiles_version"),
        CheckConstraint("effective_until IS NULL OR effective_until > effective_from", name="ck_risk_profiles_effective"),
        UniqueConstraint("organization_id", "farm_id", "pond_id", "species", "life_stage", "version", name="uq_risk_profile_version"),
        Index("ix_risk_profile_scope", "organization_id", "farm_id", "pond_id", "status"),
    )


class PondRiskAssessment(Base):
    __tablename__ = "pond_risk_assessments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    pond_id: Mapped[int] = mapped_column(ForeignKey("ponds.id", ondelete="CASCADE"), nullable=False)
    profile_id: Mapped[int | None] = mapped_column(ForeignKey("pond_risk_profiles.id", ondelete="SET NULL"), nullable=True)
    evaluated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    current_risk: Mapped[str] = mapped_column(String(12), nullable=False)
    forecast_risk: Mapped[str] = mapped_column(String(12), nullable=False)
    reliability: Mapped[str] = mapped_column(String(12), nullable=False)
    operational_attention: Mapped[str] = mapped_column(String(32), nullable=False)
    risk_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    rule_version: Mapped[str] = mapped_column(String(32), nullable=False)
    profile_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reading_watermark: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    forecast_watermark: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    input_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_summary: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    __table_args__ = (
        CheckConstraint("current_risk IN ('normal','watch','warning','critical','unknown')", name="ck_risk_assessment_current"),
        CheckConstraint("forecast_risk IN ('normal','watch','warning','critical','unknown')", name="ck_risk_assessment_forecast"),
        CheckConstraint("reliability IN ('reliable','degraded','unreliable','unknown')", name="ck_risk_assessment_reliability"),
        UniqueConstraint("organization_id", "pond_id", "input_fingerprint", name="uq_risk_assessment_input"),
        Index("ix_risk_assessment_history", "organization_id", "pond_id", "evaluated_at"),
    )


class PondRiskFactor(Base):
    __tablename__ = "pond_risk_factors"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    assessment_id: Mapped[int] = mapped_column(ForeignKey("pond_risk_assessments.id", ondelete="CASCADE"), nullable=False)
    factor_type: Mapped[str] = mapped_column(String(40), nullable=False)
    parameter: Mapped[str | None] = mapped_column(String(32), nullable=True)
    observed_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    unit: Mapped[str | None] = mapped_column(String(24), nullable=True)
    source_timestamp: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    forecast_horizon_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    forecast_lower: Mapped[float | None] = mapped_column(Float, nullable=True)
    forecast_upper: Mapped[float | None] = mapped_column(Float, nullable=True)
    sensor_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    severity_contribution: Mapped[str] = mapped_column(String(12), nullable=False)
    evidence_quality: Mapped[str] = mapped_column(String(12), nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    __table_args__ = (Index("ix_risk_factors_assessment", "assessment_id"),)


class PondRiskEvent(Base):
    __tablename__ = "pond_risk_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    pond_id: Mapped[int] = mapped_column(ForeignKey("ponds.id", ondelete="CASCADE"), nullable=False)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    severity: Mapped[str] = mapped_column(String(12), nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="active", nullable=False)
    active_key: Mapped[str | None] = mapped_column(String(120), nullable=True, unique=True)
    alert_id: Mapped[int | None] = mapped_column(ForeignKey("alerts.id", ondelete="SET NULL"), nullable=True)
    first_observed_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    last_observed_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    recovery_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    evidence: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    __table_args__ = (
        CheckConstraint("status IN ('active','resolved')", name="ck_risk_events_status"),
        Index("ix_risk_events_org_pond", "organization_id", "pond_id", "status", "first_observed_at"),
    )


class PondRiskRecommendation(Base):
    __tablename__ = "pond_risk_recommendations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    assessment_id: Mapped[int] = mapped_column(ForeignKey("pond_risk_assessments.id", ondelete="CASCADE"), nullable=False)
    code: Mapped[str] = mapped_column(String(48), nullable=False)
    priority: Mapped[str] = mapped_column(String(12), nullable=False)
    applicability: Mapped[str] = mapped_column(String(24), nullable=False)
    confidence: Mapped[str] = mapped_column(String(12), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    suggested_action: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    __table_args__ = (UniqueConstraint("assessment_id", "code", name="uq_risk_recommendation_code"),)


class PondRiskJob(Base):
    __tablename__ = "pond_risk_jobs"
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    pond_id: Mapped[int] = mapped_column(ForeignKey("ponds.id", ondelete="CASCADE"), nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="queued", nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    available_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now, nullable=False)
    __table_args__ = (
        CheckConstraint("status IN ('queued','running','retry','succeeded','failed')", name="ck_risk_jobs_status"),
        Index("uq_risk_job_active_pond", "pond_id", unique=True,
              postgresql_where=text("status IN ('queued','running','retry')"),
              sqlite_where=text("status IN ('queued','running','retry')")),
        Index("ix_risk_job_claim", "status", "available_at"),
    )


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, default=_now)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    action: Mapped[str] = mapped_column(String(60))
    detail: Mapped[str] = mapped_column(Text, default="")
