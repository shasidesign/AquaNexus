"""Add physical sensor registry, calibration, and health state/events."""

from alembic import op

from app.models import Base

revision = "0004_sensor_health"
down_revision = "0003_mqtt_inbox"
branch_labels = None
depends_on = None


UPGRADE_TABLES = (
    "sensor_health_configurations",
    "sensor_channels",
    "sensor_calibrations",
    "sensor_health_states",
    "gateway_health_states",
    "sensor_health_events",
)


def upgrade():
    bind = op.get_bind()
    for name in UPGRADE_TABLES:
        Base.metadata.tables[name].create(bind=bind, checkfirst=True)


def downgrade():
    bind = op.get_bind()
    for name in reversed(UPGRADE_TABLES):
        Base.metadata.tables[name].drop(bind=bind, checkfirst=True)
