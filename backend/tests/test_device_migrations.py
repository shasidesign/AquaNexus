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
def migration_database(tmp_path, monkeypatch):
    database_path = tmp_path / "device-migration.sqlite"
    url = f"sqlite:///{database_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    alembic_ini = Path(__file__).resolve().parents[1] / "alembic.ini"
    cfg = Config(str(alembic_ini))
    try:
        yield cfg, url
    finally:
        get_settings.cache_clear()


def test_device_migration_fresh_upgrade_and_downgrade(migration_database):
    cfg, url = migration_database
    command.upgrade(cfg, "head")
    command.check(cfg)
    engine = create_engine(url)
    try:
        names = set(inspect(engine).get_table_names())
        assert {"devices", "device_credentials", "mqtt_inbox", "readings", "alerts"} <= names
        command.downgrade(cfg, "0001_multitenancy")
        names = set(inspect(engine).get_table_names())
        assert "devices" not in names and "device_credentials" not in names and "mqtt_inbox" not in names
        assert {"readings", "alerts", "ponds"} <= names
    finally:
        engine.dispose()


def test_device_migration_upgrades_existing_schema_and_preserves_readings(migration_database):
    cfg, url = migration_database
    engine = create_engine(url)
    core_tables = [
        table for table in Base.metadata.sorted_tables
        if table.name not in {"devices", "device_credentials", "mqtt_inbox"}
    ]
    Base.metadata.create_all(engine, tables=core_tables)
    with Session(engine) as db:
        organization = Organization(name="Preserved Organization")
        db.add(organization)
        db.flush()
        farm = Farm(organization_id=organization.id, name="Preserved Farm")
        db.add(farm)
        db.flush()
        pond = Pond(farm_id=farm.id, name="Preserved Pond")
        db.add(pond)
        db.flush()
        reading = Reading(
            pond_id=pond.id, ts=datetime(2026, 1, 1, tzinfo=timezone.utc),
            temperature=28, dissolved_oxygen=6, ph=7.8, ammonia_tan=0.4,
            is_simulated=False, quality="ok",
        )
        db.add(reading)
        db.commit()
        pond_id = pond.id

    command.stamp(cfg, "0001_multitenancy")
    command.upgrade(cfg, "head")
    with Session(engine) as db:
        preserved = db.scalar(select(Reading).where(Reading.pond_id == pond_id))
        assert preserved is not None and preserved.temperature == 28
        assert inspect(engine).has_table("devices")
        assert inspect(engine).has_table("device_credentials")
        assert inspect(engine).has_table("mqtt_inbox")

    command.downgrade(cfg, "0001_multitenancy")
    with Session(engine) as db:
        preserved = db.scalar(select(Reading).where(Reading.pond_id == pond_id))
        assert preserved is not None and preserved.temperature == 28
    assert not inspect(engine).has_table("devices")
    engine.dispose()
