"""Add durable JWT revocation table for explicit logout and session invalidation."""
from alembic import op
from sqlalchemy import inspect

from app.models import Base

revision = "0008_security_hardening"
down_revision = "0007_alert_orchestration"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    existing = set(inspect(bind).get_table_names())
    if "revoked_tokens" not in existing:
        Base.metadata.tables["revoked_tokens"].create(bind=bind)


def downgrade() -> None:
    bind = op.get_bind()
    existing = set(inspect(bind).get_table_names())
    if "revoked_tokens" in existing:
        op.drop_table("revoked_tokens")
