from datetime import datetime, timedelta, timezone
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator

class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)

class UserCreate(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=8, max_length=128)
    role: Literal["admin", "operator"] = "operator"
    @field_validator("password")
    @classmethod
    def validate_password_bytes(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 72:
            raise ValueError("Password cannot exceed 72 UTF-8 bytes")
        return value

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
    def validate_password_bytes(cls, value):
        if value is not None and len(value.encode("utf-8")) > 72:
            raise ValueError("Password cannot exceed 72 UTF-8 bytes")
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
class PondOut(ORM):
    id: int
    farm_id: int
    name: str
    species: str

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
