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
def health_migration_database(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'sensor-health-migration.sqlite').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    try:
        yield cfg, url
    finally:
        get_settings.cache_clear()


def test_sensor_health_migration_fresh_upgrade_and_downgrade(health_migration_database):
    cfg, url = health_migration_database
    command.upgrade(cfg, "head")
    command.check(cfg)
    engine = create_engine(url)
    try:
        names = set(inspect(engine).get_table_names())
        assert {
            "sensor_health_configurations", "sensor_channels", "sensor_calibrations",
            "sensor_health_states", "gateway_health_states", "sensor_health_events",
        } <= names
        command.downgrade(cfg, "0003_mqtt_inbox")
        names = set(inspect(engine).get_table_names())
        assert "sensor_channels" not in names
        assert "sensor_health_events" not in names
        assert "sensor_health_configurations" not in names
        assert {"readings", "alerts", "mqtt_inbox"} <= names
    finally:
        engine.dispose()


def test_sensor_health_migration_preserves_existing_readings(health_migration_database):
    cfg, url = health_migration_database
    engine = create_engine(url)
    new_tables = {
        "sensor_health_configurations", "sensor_channels", "sensor_calibrations",
        "sensor_health_states", "gateway_health_states", "sensor_health_events",
    }
    Base.metadata.create_all(engine, tables=[table for table in Base.metadata.sorted_tables if table.name not in new_tables])
    with Session(engine) as db:
        organization = Organization(name="Migration Data Preservation Org")
        db.add(organization)
        db.flush()
        farm = Farm(organization_id=organization.id, name="Preserved Farm")
        db.add(farm)
        db.flush()
        pond = Pond(farm_id=farm.id, name="Preserved Pond")
        db.add(pond)
        db.flush()
        reading = Reading(pond_id=pond.id, ts=datetime(2026, 1, 1, tzinfo=timezone.utc),
                          temperature=24, dissolved_oxygen=6, ph=7.5, ammonia_tan=0.2,
                          is_simulated=False, quality="ok")
        db.add(reading)
        db.commit()
        pond_id = pond.id

    command.stamp(cfg, "0003_mqtt_inbox")
    command.upgrade(cfg, "head")
    with Session(engine) as db:
        preserved = db.scalar(select(Reading).where(Reading.pond_id == pond_id))
        assert preserved is not None and preserved.dissolved_oxygen == 6
        assert inspect(engine).has_table("sensor_health_events")
    command.downgrade(cfg, "0003_mqtt_inbox")
    with Session(engine) as db:
        preserved = db.scalar(select(Reading).where(Reading.pond_id == pond_id))
        assert preserved is not None and preserved.dissolved_oxygen == 6
    engine.dispose()
