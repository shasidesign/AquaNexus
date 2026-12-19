"""Add organization-scoped physical devices and keyed device credentials."""

from alembic import op
from sqlalchemy import inspect

from app.models import Base

revision = "0002_device_registry"
down_revision = "0001_multitenancy"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    # The legacy first revision creates current metadata on a fresh install.
    # This guard keeps this additive migration valid for both fresh and upgraded DBs.
    for table_name in ("devices", "device_credentials"):
        if not inspect(bind).has_table(table_name):
            Base.metadata.tables[table_name].create(bind=bind, checkfirst=True)


def downgrade():
    bind = op.get_bind()
    for table_name in ("device_credentials", "devices"):
        if inspect(bind).has_table(table_name):
            Base.metadata.tables[table_name].drop(bind=bind, checkfirst=True)
