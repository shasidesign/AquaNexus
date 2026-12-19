"""Add versioned pond risk profiles, assessments, events, recommendations and jobs."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

from app.models import Base

revision = "0006_pond_risk"
down_revision = "0005_forecasting"
branch_labels = None
depends_on = None

TABLES = (
    "pond_risk_profiles", "pond_risk_assessments", "pond_risk_factors",
    "pond_risk_events", "pond_risk_recommendations", "pond_risk_jobs",
)


def upgrade():
    bind = op.get_bind()
    if "life_stage" not in {column["name"] for column in inspect(bind).get_columns("ponds")}:
        op.add_column("ponds", sa.Column("life_stage", sa.String(length=80), nullable=True))
    for name in TABLES:
        Base.metadata.tables[name].create(bind=bind, checkfirst=True)


def downgrade():
    bind = op.get_bind()
    for name in reversed(TABLES):
        Base.metadata.tables[name].drop(bind=bind, checkfirst=True)
    if "life_stage" in {column["name"] for column in inspect(bind).get_columns("ponds")}:
        op.drop_column("ponds", "life_stage")
