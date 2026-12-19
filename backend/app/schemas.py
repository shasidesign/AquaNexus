from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from .security import validate_password_strength

class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)

class UserCreate(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=8, max_length=128)
    role: Literal["admin", "operator"] = "operator"
    @field_validator("password")
    @classmethod
    def validate_password_bytes(cls, value: str, info) -> str:
        email = info.data.get("email") if hasattr(info, "data") else None
        return validate_password_strength(value, email=email)

class UserOut(BaseModel):
    id: int
    email: str
    role: str

class OrganizationCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)

class OrganizationOut(ORM):
    id: int
    name: str

class OrganizationSummary(BaseModel):
    id: int
    name: str
    role: str

class MemberCreate(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    role: Literal["admin", "operator"] = "operator"
    password: str | None = Field(default=None, min_length=8, max_length=128)
    @field_validator("password")
    @classmethod
    def validate_password_bytes(cls, value, info):
        if value is not None:
            email = info.data.get("email") if hasattr(info, "data") else None
            return validate_password_strength(value, email=email)
        return value

class MemberOut(BaseModel):
    user_id: int
    email: str
    role: str

class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    active_organization: OrganizationSummary | None = None
    organizations: list[OrganizationSummary] = Field(default_factory=list)

class FarmCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
class FarmOut(ORM):
    id: int
    name: str
class PondCreate(BaseModel):
    farm_id: int
    name: str = Field(min_length=1, max_length=120)
    species: str = "generic_warm_water_freshwater"
    life_stage: str | None = Field(default=None, max_length=80)
    operational_priority: Literal["normal", "high", "critical"] = "normal"
class PondOut(ORM):
    id: int
    farm_id: int
    name: str
    species: str
    life_stage: str | None
    operational_priority: Literal["normal", "high", "critical"] = "normal"

class PondOperationalPriorityUpdate(BaseModel):
    operational_priority: Literal["normal", "high", "critical"]

class ReadingIn(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    ts: datetime
    temperature: float | None = None
    dissolved_oxygen: float | None = None
    ph: float | None = None
    ammonia_tan: float | None = None
    @field_validator("ts")
    @classmethod
    def validate_timestamp(cls, value: datetime) -> datetime:
        timestamp = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
        if timestamp > datetime.now(timezone.utc) + timedelta(minutes=5):
            raise ValueError("Reading timestamp cannot be more than 5 minutes in the future")
        return value

class ReadingsIn(BaseModel):
    readings: list[ReadingIn] = Field(min_length=1, max_length=5000)
    is_simulated: bool = False
class ReadingOut(ORM):
    ts: datetime
    temperature: float | None
    dissolved_oxygen: float | None
    ph: float | None
    ammonia_tan: float | None
    is_simulated: bool
    quality: str
class IngestResult(BaseModel):
    received: int
    stored: int
    duplicates: int
    invalid: int
    missing: int
    alerts_created: int
    alerts_updated: int
    engine_ready: bool
    scoring: str

class DeviceCreate(BaseModel):
    pond_id: int
    name: str = Field(min_length=1, max_length=120)
    serial_number: str = Field(min_length=1, max_length=120)
    manufacturer: str | None = Field(default=None, max_length=120)
    hardware_model: str | None = Field(default=None, max_length=120)
    firmware_version: str | None = Field(default=None, max_length=80)
    @field_validator("name", "serial_number")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Value cannot be blank")
        return value

class DeviceUpdate(BaseModel):
    pond_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=120)
    manufacturer: str | None = Field(default=None, max_length=120)
    hardware_model: str | None = Field(default=None, max_length=120)
    firmware_version: str | None = Field(default=None, max_length=80)
    status: Literal["active", "suspended"] | None = None

class DeviceOut(ORM):
    id: UUID
    organization_id: int
    pond_id: int
    name: str
    serial_number: str
    manufacturer: str | None
    hardware_model: str | None
    firmware_version: str | None
    status: str
    created_by_user_id: int
    created_at: datetime
    updated_at: datetime
    last_seen_at: datetime | None
    last_successful_ingestion_at: datetime | None
    revoked_at: datetime | None

class DeviceCredentialOut(BaseModel):
    id: UUID
    status: Literal["active", "expired", "revoked"]
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None

class DeviceDetailOut(DeviceOut):
    credentials: list[DeviceCredentialOut]

class DevicePage(BaseModel):
    items: list[DeviceOut]
    limit: int
    offset: int

class DeviceProvisioned(BaseModel):
    device: DeviceOut
    credential: str

class CredentialRotateRequest(BaseModel):
    grace_minutes: int = Field(default=10, ge=0, le=1440)

class CredentialIssued(BaseModel):
    credential_id: UUID
    credential: str
    expires_at: datetime | None

class DeviceHeartbeat(BaseModel):
    device_id: UUID
    status: Literal["active"]
    server_time: datetime

class DeviceReadingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    readings: list[ReadingIn] = Field(min_length=1, max_length=5000)

class MqttTelemetryEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message_id: UUID
    sent_at: datetime
    sequence_number: StrictInt = Field(ge=0, le=9223372036854775807)
    readings: list[ReadingIn] = Field(min_length=1, max_length=5000)
    simulated: bool = False

    @field_validator("sent_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("sent_at must include a timezone")
        if value > datetime.now(timezone.utc) + timedelta(minutes=5):
            raise ValueError("sent_at cannot be more than 5 minutes in the future")
        return value

class MqttBrokerAuthIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str
    password: str
    clientid: str

class MqttBrokerAuthorizeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str
    clientid: str
    topic: str
    action: Literal["publish", "subscribe"]
    qos: int = Field(ge=0, le=2)
    retain: bool = False

class MqttBrokerAuthOut(BaseModel):
    result: Literal["allow", "deny"]
    is_superuser: bool = False

class MqttBrokerAuthorizeOut(BaseModel):
    result: Literal["allow", "deny"]

class AlertOut(ORM):
    id: int
    pond_id: int
    kind: str
    severity: str
    status: str
    start_ts: datetime
    end_ts: datetime
    n_samples: int
    source: str
    explanation: list[dict]
    priority: str = "medium"
    priority_factors: list[dict] = Field(default_factory=list)
    handled_by: int | None = None
    acknowledged_at: datetime | None = None
    acknowledgement_note: str | None = None
    resolved_at: datetime | None = None
    resolution_reason: str | None = None
    version: int = 1
    created_at: datetime
    updated_at: datetime


class SensorHealthConfigurationUpdate(BaseModel):
    evaluation_window_hours: int | None = Field(default=None, ge=1, le=720)
    minimum_samples: int | None = Field(default=None, ge=3, le=500)
    calibration_due_warning_days: int | None = Field(default=None, ge=0, le=365)
    gateway_sampling_interval_seconds: int | None = Field(default=None, ge=1, le=604800)
    gateway_stale_threshold_seconds: int | None = Field(default=None, ge=1, le=604800)
    gateway_offline_threshold_seconds: int | None = Field(default=None, ge=1, le=604800)


SensorParameter = Literal["dissolved_oxygen", "ph", "temperature", "ammonia"]


class SensorChannelCreate(BaseModel):
    device_id: UUID
    parameter: SensorParameter
    sensor_serial_number: str | None = Field(default=None, max_length=120)
    manufacturer: str | None = Field(default=None, max_length=120)
    model: str | None = Field(default=None, max_length=120)
    installed_at: datetime | None = None
    expected_sampling_interval_seconds: int = Field(default=900, ge=1, le=604800)
    stale_threshold_seconds: int = Field(default=1800, ge=1, le=604800)
    stale_grace_seconds: int = Field(default=300, ge=0, le=604800)
    measurement_min: float | None = None
    measurement_max: float | None = None
    stuck_tolerance: float | None = Field(default=None, ge=0)
    stuck_min_samples: int = Field(default=8, ge=3, le=500)
    stuck_min_duration_seconds: int = Field(default=3600, ge=60, le=2592000)
    stuck_consecutive_evaluations: int = Field(default=3, ge=1, le=20)
    max_rate_per_minute: float | None = Field(default=None, gt=0)
    rate_consecutive_evaluations: int = Field(default=2, ge=1, le=20)
    noise_mad_limit: float | None = Field(default=None, gt=0)
    noise_min_samples: int = Field(default=12, ge=3, le=500)
    noise_min_duration_seconds: int = Field(default=3600, ge=60, le=2592000)
    recovery_sample_count: int = Field(default=3, ge=1, le=100)

    @field_validator("sensor_serial_number", "manufacturer", "model")
    @classmethod
    def strip_optional_text(cls, value):
        if value is None:
            return value
        value = value.strip()
        return value or None

    @field_validator("measurement_max")
    @classmethod
    def validate_measurement_bounds(cls, value, info):
        low = info.data.get("measurement_min")
        if value is not None and low is not None and value <= low:
            raise ValueError("measurement_max must be greater than measurement_min")
        return value


class SensorChannelUpdate(BaseModel):
    sensor_serial_number: str | None = Field(default=None, max_length=120)
    manufacturer: str | None = Field(default=None, max_length=120)
    model: str | None = Field(default=None, max_length=120)
    expected_sampling_interval_seconds: int | None = Field(default=None, ge=1, le=604800)
    stale_threshold_seconds: int | None = Field(default=None, ge=1, le=604800)
    stale_grace_seconds: int | None = Field(default=None, ge=0, le=604800)
    measurement_min: float | None = None
    measurement_max: float | None = None
    stuck_tolerance: float | None = Field(default=None, ge=0)
    stuck_min_samples: int | None = Field(default=None, ge=3, le=500)
    stuck_min_duration_seconds: int | None = Field(default=None, ge=60, le=2592000)
    stuck_consecutive_evaluations: int | None = Field(default=None, ge=1, le=20)
    max_rate_per_minute: float | None = Field(default=None, gt=0)
    rate_consecutive_evaluations: int | None = Field(default=None, ge=1, le=20)
    noise_mad_limit: float | None = Field(default=None, gt=0)
    noise_min_samples: int | None = Field(default=None, ge=3, le=500)
    noise_min_duration_seconds: int | None = Field(default=None, ge=60, le=2592000)
    recovery_sample_count: int | None = Field(default=None, ge=1, le=100)

    @field_validator("sensor_serial_number", "manufacturer", "model")
    @classmethod
    def strip_optional_update_text(cls, value):
        if value is None:
            return value
        value = value.strip()
        return value or None


class SensorChannelOut(ORM):
    id: UUID
    device_id: UUID
    parameter: SensorParameter
    sensor_serial_number: str | None
    manufacturer: str | None
    model: str | None
    installed_at: datetime
    status: Literal["active", "maintenance", "retired"]
    expected_sampling_interval_seconds: int
    stale_threshold_seconds: int
    stale_grace_seconds: int
    configuration_version: int
    calibration_date: datetime | None
    calibration_due_date: datetime | None
    calibration_status: Literal["unknown", "current", "due", "overdue", "failed"]
    measurement_min: float | None
    measurement_max: float | None
    stuck_tolerance: float | None
    stuck_min_samples: int
    stuck_min_duration_seconds: int
    stuck_consecutive_evaluations: int
    max_rate_per_minute: float | None
    rate_consecutive_evaluations: int
    noise_mad_limit: float | None
    noise_min_samples: int
    noise_min_duration_seconds: int
    recovery_sample_count: int
    created_at: datetime
    updated_at: datetime


class SensorCalibrationCreate(BaseModel):
    calibration_date: datetime
    due_date: datetime | None = None
    reference_value: float | None = None
    observed_value: float | None = None
    tolerance: float | None = Field(default=None, ge=0)
    result: Literal["pass", "fail"]
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("notes")
    @classmethod
    def strip_notes(cls, value):
        if value is None:
            return value
        value = value.strip()
        return value or None

    @field_validator("due_date")
    @classmethod
    def due_date_after_calibration(cls, value, info):
        calibrated = info.data.get("calibration_date")
        if value is not None and calibrated is not None and value <= calibrated:
            raise ValueError("due_date must be after calibration_date")
        return value

    @field_validator("result")
    @classmethod
    def result_matches_reference(cls, value, info):
        reference = info.data.get("reference_value")
        observed = info.data.get("observed_value")
        tolerance = info.data.get("tolerance")
        supplied = (reference is not None, observed is not None, tolerance is not None)
        if any(supplied) and not all(supplied):
            raise ValueError("reference_value, observed_value, and tolerance must be provided together")
        if value == "pass" and reference is not None and observed is not None and tolerance is not None and abs(observed - reference) > tolerance:
            raise ValueError("passing calibration must be within the recorded tolerance")
        return value


class SensorCalibrationOut(ORM):
    id: UUID
    sensor_id: UUID
    organization_id: int
    calibration_date: datetime
    due_date: datetime | None
    result: Literal["pass", "fail"]
    reference_value: float | None
    observed_value: float | None
    tolerance: float | None
    notes: str | None
    recorded_by_user_id: int
    created_at: datetime


class SensorHealthStateOut(BaseModel):
    sensor_id: UUID
    status: Literal["unknown", "healthy", "degraded", "fault_suspected", "maintenance", "retired"]
    health_score: float | None
    confidence: float
    valid_ratio: float | None
    last_evaluated_at: datetime | None
    last_valid_sample_at: datetime | None
    last_received_sample_at: datetime | None
    consecutive_missing_samples: int
    consecutive_diagnostic_failures: int
    active_diagnostic_reasons: list[str]
    configuration_version: int


class GatewayHealthStateOut(BaseModel):
    device_id: UUID
    status: Literal["online", "stale", "offline", "unknown"]
    last_message_at: datetime | None
    last_evaluated_at: datetime | None
    expected_sampling_interval_seconds: int
    stale_threshold_seconds: int
    offline_threshold_seconds: int


class SensorHealthEventOut(BaseModel):
    id: UUID
    organization_id: int
    device_id: UUID
    sensor_id: UUID | None
    pond_id: int
    fault_type: str
    severity: Literal["info", "warning", "critical"]
    status: Literal["active", "resolved"]
    first_detected_at: datetime
    last_observed_at: datetime
    resolved_at: datetime | None
    evidence: dict
    configuration_version: int
    recovery_count: int
    resolution_information: str | None


class SensorHealthPage(BaseModel):
    items: list[SensorHealthEventOut]
    limit: int
    offset: int
    total: int


class HealthSummary(BaseModel):
    scope_type: Literal["pond", "device", "sensor"]
    scope_id: str
    gateway: GatewayHealthStateOut | None = None
    sensors: list[dict] = Field(default_factory=list)
    active_events: int = 0
    resolved_events: int = 0


ForecastParameter = Literal["dissolved_oxygen", "ph", "temperature", "ammonia"]
ForecastQuality = Literal["model_forecast", "baseline_forecast", "insufficient_data", "sensor_unhealthy", "stale_data", "validation_failed"]


class ForecastOut(BaseModel):
    id: UUID
    organization_id: int
    pond_id: int
    model_id: UUID | None
    parameter: ForecastParameter
    horizon_hours: Literal[1, 6, 24]
    forecast_origin: datetime
    target_timestamp: datetime
    predicted_value: float | None
    lower_bound: float | None
    upper_bound: float | None
    interval_level: float | None
    calibration_sample_count: int
    method: str
    quality_status: ForecastQuality
    quality_evidence: dict
    data_watermark: datetime | None
    model_version: str | None
    feature_version: str | None
    generated_at: datetime


class ForecastPage(BaseModel):
    items: list[ForecastOut]
    limit: int
    offset: int
    total: int


class ForecastModelOut(BaseModel):
    id: UUID
    pond_id: int
    parameter: ForecastParameter
    horizon_hours: Literal[1, 6, 24]
    revision: int
    algorithm: str
    model_version: str
    feature_version: str
    training_start: datetime
    training_end: datetime
    training_sample_count: int
    validation_metrics: dict
    test_metrics: dict
    interval_calibration: dict
    selection_status: str
    status: str
    artifact_checksum: str | None
    trained_at: datetime
    promoted_at: datetime | None
    promotion_reason: str | None


class ForecastModelPage(BaseModel):
    items: list[ForecastModelOut]
    limit: int
    offset: int
    total: int


class ForecastTrainingJobOut(BaseModel):
    id: UUID
    pond_id: int
    status: Literal["queued", "running", "retry", "succeeded", "failed"]
    attempt_count: int
    requested_at: datetime
    available_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error_code: str | None
