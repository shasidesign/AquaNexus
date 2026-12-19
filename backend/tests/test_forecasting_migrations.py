from datetime import datetime, timezone
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Base, Farm, Organization, Pond, Reading


@pytest.fixture
def forecast_migration_database(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'forecast-migration.sqlite').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    try:
        yield cfg, url
    finally:
        get_settings.cache_clear()


def test_forecast_migration_fresh_upgrade_and_downgrade(forecast_migration_database):
    cfg, url = forecast_migration_database
    command.upgrade(cfg, "head")
    command.check(cfg)
    engine = create_engine(url)
    try:
        names = set(inspect(engine).get_table_names())
        assert {"forecast_models", "forecast_training_jobs", "forecast_records"} <= names
        command.downgrade(cfg, "0004_sensor_health")
        names = set(inspect(engine).get_table_names())
        assert not {"forecast_models", "forecast_training_jobs", "forecast_records"} & names
        assert {"readings", "alerts", "sensor_channels", "sensor_health_events"} <= names
    finally:
        engine.dispose()


def test_forecast_migration_preserves_existing_readings(forecast_migration_database):
    cfg, url = forecast_migration_database
    engine = create_engine(url)
    forecast_tables = {"forecast_models", "forecast_training_jobs", "forecast_records"}
    Base.metadata.create_all(engine, tables=[table for table in Base.metadata.sorted_tables if table.name not in forecast_tables])
    with Session(engine) as db:
        organization = Organization(name="Forecast migration preservation org")
        db.add(organization); db.flush()
        farm = Farm(organization_id=organization.id, name="Forecast preservation farm")
        db.add(farm); db.flush()
        pond = Pond(farm_id=farm.id, name="Forecast preservation pond")
        db.add(pond); db.flush()
        db.add(Reading(pond_id=pond.id, ts=datetime(2026, 1, 1, tzinfo=timezone.utc),
            temperature=25, dissolved_oxygen=6.2, ph=7.5, ammonia_tan=0.3,
            quality="ok", is_simulated=False))
        db.commit(); pond_id = pond.id

    command.stamp(cfg, "0004_sensor_health")
    command.upgrade(cfg, "head")
    with Session(engine) as db:
        row = db.scalar(select(Reading).where(Reading.pond_id == pond_id))
        assert row is not None and row.dissolved_oxygen == 6.2
        assert inspect(engine).has_table("forecast_records")
    command.downgrade(cfg, "0004_sensor_health")
    with Session(engine) as db:
        row = db.scalar(select(Reading).where(Reading.pond_id == pond_id))
        assert row is not None and row.dissolved_oxygen == 6.2
    engine.dispose()
