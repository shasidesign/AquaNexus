"""Add the durable MQTT processing inbox."""

from alembic import op
from sqlalchemy import inspect

from app.models import Base

revision = "0003_mqtt_inbox"
down_revision = "0002_device_registry"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if not inspect(bind).has_table("mqtt_inbox"):
        Base.metadata.tables["mqtt_inbox"].create(bind=bind, checkfirst=True)


def downgrade():
    bind = op.get_bind()
    if inspect(bind).has_table("mqtt_inbox"):
        Base.metadata.tables["mqtt_inbox"].drop(bind=bind, checkfirst=True)
