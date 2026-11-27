from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_SECRET = "dev-secret-change-me"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = "dev"  # set to "production" on the server
    database_url: str = "sqlite:///./aquasentinel.db"
    jwt_secret: str = DEV_SECRET
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 720
    allow_bootstrap_admin: bool = False  # first registered user becomes admin; set false after setup
    min_fit_samples: int = 96  # one day at 15-minute sampling before an ML engine is trained
    detector: str = "iforest"  # iforest | autoencoder
    context_samples: int = 12  # history re-scored around each new batch (persistence/stuck checks)
    alert_merge_minutes: int = 120


@lru_cache
def get_settings() -> Settings:
    return Settings()
