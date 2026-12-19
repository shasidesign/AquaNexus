"""Persist forecast model registry, training jobs, and predictions."""

from alembic import op

from app.models import Base

revision = "0005_forecasting"
down_revision = "0004_sensor_health"
branch_labels = None
depends_on = None


UPGRADE_TABLES = ("forecast_models", "forecast_training_jobs", "forecast_records")


def upgrade():
    bind = op.get_bind()
    for table_name in UPGRADE_TABLES:
        Base.metadata.tables[table_name].create(bind=bind, checkfirst=True)


def downgrade():
    bind = op.get_bind()
    for table_name in reversed(UPGRADE_TABLES):
        Base.metadata.tables[table_name].drop(bind=bind, checkfirst=True)
