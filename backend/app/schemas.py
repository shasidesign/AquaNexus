from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class UserCreate(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=8, max_length=128)
    role: Literal["admin", "operator"] = "operator"


class UserOut(ORM):
    id: int
    email: str
    role: str


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class FarmCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class FarmOut(ORM):
    id: int
    name: str


class PondCreate(BaseModel):
    farm_id: int
    name: str = Field(min_length=1, max_length=120)
    species: str = "generic_warm_water_freshwater"


class PondOut(ORM):
    id: int
    farm_id: int
    name: str
    species: str


class ReadingIn(BaseModel):
    ts: datetime
    temperature: float | None = None
    dissolved_oxygen: float | None = None
    ph: float | None = None
    ammonia_tan: float | None = None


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
    scoring: str  # engine | cold_start_rule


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
    created_at: datetime
    updated_at: datetime
