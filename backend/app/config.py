import math
from functools import lru_cache

from pydantic import field_validator
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_SECRET = "dev-secret-change-me"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = "dev"  # set to "production" on the server
    web_allowed_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:4173", "http://127.0.0.1:4173"]
    database_url: str = "sqlite:///./aquasentinel.db"
    jwt_secret: str = DEV_SECRET
    device_token_pepper: str = ""
    mqtt_callback_secret: str = ""
    mqtt_worker_username: str = "aquanexus-worker-v1"
    mqtt_worker_password: str = ""
    mqtt_broker_host: str = "broker"
    mqtt_broker_port: int = 1884
    mqtt_worker_client_id: str = "aquanexus-worker-v1"
    mqtt_worker_metrics_host: str = "0.0.0.0"
    mqtt_worker_metrics_port: int = 9101
    mqtt_session_expiry_seconds: int = 604800
    mqtt_processing_lease_seconds: int = 300
    mqtt_retry_base_seconds: int = 1
    mqtt_retry_max_seconds: int = 60
    mqtt_management_url: str = "http://broker:18083"
    mqtt_management_key: str = ""
    mqtt_management_secret: str = ""
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 720
    allow_bootstrap_admin: bool = False  # first registered user becomes admin; set false after setup
    min_fit_samples: int = 96  # one day at 15-minute sampling before an ML engine is trained
    engine_history_max_rows: int = 50000
    critical_do_mg_l: float = 2.0  # immediate fixed safety override for pond-wide DO readings
    detector: str = "iforest"  # iforest | autoencoder
    context_samples: int = 12  # history re-scored around each new batch (persistence/stuck checks)
    alert_merge_minutes: int = 120
    sensor_health_window_hours: int = 24
    sensor_health_min_samples: int = 8
    sensor_health_calibration_due_warning_days: int = 14
    sensor_health_worker_interval_seconds: int = 60
    sensor_health_worker_batch_size: int = 200
    forecast_horizons_hours: list[int] = [1, 6, 24]
    forecast_history_days: int = 30
    forecast_history_max_rows: int = 50000
    forecast_min_samples: int = 96
    forecast_min_ridge_improvement: float = 0.05
    forecast_interval_level: float = 0.9
    forecast_min_interval_coverage: float = 0.75
    forecast_worker_interval_seconds: int = 300
    forecast_worker_batch_size: int = 10
    forecast_artifact_dir: str = "data/forecast-models"
    forecast_model_retrain_after_hours: int = 24
    risk_worker_interval_seconds: int = 60
    risk_worker_batch_size: int = 25
    risk_history_hours: int = 24
    risk_history_max_rows: int = 2000
    risk_forecast_max_age_hours: int = 36
    risk_recovery_assessments: int = 3
    notification_worker_interval_seconds: int = 5
    notification_worker_batch_size: int = 50
    notification_lease_seconds: int = 120
    notification_retry_jitter_seconds: int = 5
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: SecretStr | None = None
    smtp_from_address: str = ""
    smtp_starttls: bool = True
    smtp_ssl: bool = False
    smtp_timeout_seconds: int = 10
    expo_push_url: str = "https://exp.host/--/api/v2/push/send"
    expo_receipt_url: str = "https://exp.host/--/api/v2/push/getReceipts"
    expo_access_token: SecretStr | None = None
    expo_timeout_seconds: int = 10
    enable_rate_limiting: bool = True
    auth_rate_limit_max_requests: int = 30
    auth_rate_limit_window_seconds: int = 60
    api_rate_limit_max_requests: int = 600
    api_rate_limit_window_seconds: int = 60
    max_request_body_bytes: int = 2 * 1024 * 1024
    mqtt_max_message_age_seconds: int = 7 * 24 * 3600

    @field_validator("forecast_horizons_hours")
    @classmethod
    def validate_forecast_horizons(cls, value: list[int]) -> list[int]:
        if not value or len(value) != len(set(value)) or any(horizon not in {1, 6, 24} for horizon in value):
            raise ValueError("forecast horizons must be a non-empty unique subset of 1, 6, and 24 hours")
        return value

    @field_validator("forecast_history_days", "forecast_history_max_rows", "forecast_min_samples",
                     "forecast_worker_interval_seconds", "forecast_worker_batch_size",
                     "forecast_model_retrain_after_hours", "risk_worker_interval_seconds",
                     "risk_worker_batch_size", "risk_history_hours", "risk_history_max_rows",
                     "risk_forecast_max_age_hours", "risk_recovery_assessments",
                     "notification_worker_interval_seconds", "notification_worker_batch_size",
                     "notification_lease_seconds", "smtp_timeout_seconds", "expo_timeout_seconds",
                     "engine_history_max_rows")
    @classmethod
    def validate_positive_forecast_settings(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("forecast limits and intervals must be positive")
        return value

    @field_validator("forecast_min_ridge_improvement")
    @classmethod
    def validate_ridge_improvement(cls, value: float) -> float:
        if not 0 <= value < 1:
            raise ValueError("forecast ridge improvement must be in [0, 1)")
        return value

    @field_validator("forecast_interval_level")
    @classmethod
    def validate_interval_level(cls, value: float) -> float:
        if not 0 < value < 1:
            raise ValueError("forecast interval level must be between 0 and 1")
        return value

    @field_validator("forecast_min_interval_coverage")
    @classmethod
    def validate_min_interval_coverage(cls, value: float) -> float:
        if not 0 < value < 1:
            raise ValueError("minimum forecast interval coverage must be between 0 and 1")
        return value

    @field_validator("smtp_port")
    @classmethod
    def validate_smtp_port(cls, value: int) -> int:
        if not 1 <= value <= 65535:
            raise ValueError("SMTP_PORT must be between 1 and 65535")
        return value

    @field_validator("critical_do_mg_l")
    @classmethod
    def validate_critical_do(cls, value: float) -> float:
        if not math.isfinite(value) or not 0 < value <= 25:
            raise ValueError("CRITICAL_DO_MG_L must be finite and in (0, 25]")
        return value

    @field_validator("expo_push_url", "expo_receipt_url")
    @classmethod
    def validate_expo_https(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("Expo provider URLs must use HTTPS")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
