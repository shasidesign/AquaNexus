"""Durable tenant-scoped notification, incident timeline and escalation tables."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

from app.models import Base

revision = "0007_alert_orchestration"
down_revision = "0006_pond_risk"
branch_labels = None
depends_on = None

TABLES = (
    "alert_events", "notification_policies", "pond_operator_assignments",
    "push_tokens", "notification_preferences", "in_app_notifications", "notification_outbox",
    "alert_escalations", "notification_deferrals", "notification_worker_state",
)


def _add(table: str, column: sa.Column):
    bind = op.get_bind()
    if column.name not in {item["name"] for item in inspect(bind).get_columns(table)}:
        op.add_column(table, column)


def upgrade():
    bind = op.get_bind()
    _add("users", sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()))
    _add("alerts", sa.Column("priority", sa.String(16), nullable=False, server_default="medium"))
    _add("alerts", sa.Column("priority_factors", sa.Text(), nullable=False, server_default="[]"))
    _add("alerts", sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True))
    _add("alerts", sa.Column("acknowledgement_note", sa.String(500), nullable=True))
    _add("alerts", sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True))
    _add("alerts", sa.Column("resolution_reason", sa.String(500), nullable=True))
    _add("alerts", sa.Column("version", sa.Integer(), nullable=False, server_default="1"))
    _add("ponds", sa.Column("operational_priority", sa.String(12), nullable=False, server_default="normal"))
    bind.execute(sa.text("UPDATE alerts SET priority = CASE WHEN severity = 'critical' THEN 'critical' WHEN severity = 'warning' THEN 'high' ELSE 'low' END"))
    checks = {item["name"] for item in inspect(bind).get_check_constraints("alerts") if item.get("name")}
    missing = {
        "ck_alerts_priority": "priority IN ('informational','low','medium','high','critical')",
        "ck_alerts_version": "version > 0",
    }
    missing = {name: sql for name, sql in missing.items() if name not in checks}
    if missing and bind.dialect.name == "sqlite":
        with op.batch_alter_table("alerts", recreate="always") as batch:
            for name, sql in missing.items():
                batch.create_check_constraint(name, sql)
    else:
        for name, sql in missing.items():
            op.create_check_constraint(name, "alerts", sql)
    pond_checks = {item["name"] for item in inspect(bind).get_check_constraints("ponds") if item.get("name")}
    if "ck_pond_operational_priority" not in pond_checks:
        if bind.dialect.name == "sqlite":
            with op.batch_alter_table("ponds", recreate="always") as batch:
                batch.create_check_constraint("ck_pond_operational_priority",
                    "operational_priority IN ('normal','high','critical')")
        else:
            op.create_check_constraint("ck_pond_operational_priority", "ponds",
                "operational_priority IN ('normal','high','critical')")
    for name in TABLES:
        Base.metadata.tables[name].create(bind=bind, checkfirst=True)


def downgrade():
    bind = op.get_bind()
    for name in reversed(TABLES):
        Base.metadata.tables[name].drop(bind=bind, checkfirst=True)
    existing = {column["name"] for column in inspect(bind).get_columns("alerts")}
    columns = ("version", "resolution_reason", "resolved_at", "acknowledgement_note",
               "acknowledged_at", "priority_factors", "priority")
    checks = {item["name"] for item in inspect(bind).get_check_constraints("alerts") if item.get("name")}
    alert_checks = [name for name in ("ck_alerts_version", "ck_alerts_priority") if name in checks]
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("alerts", recreate="always") as batch:
            for name in alert_checks:
                batch.drop_constraint(name, type_="check")
            for column in columns:
                if column in existing:
                    batch.drop_column(column)
    else:
        for name in alert_checks:
            op.drop_constraint(name, "alerts", type_="check")
        for column in columns:
            if column in existing:
                op.drop_column("alerts", column)
    pond_columns = {column["name"] for column in inspect(bind).get_columns("ponds")}
    pond_checks = {item["name"] for item in inspect(bind).get_check_constraints("ponds") if item.get("name")}
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("ponds", recreate="always") as batch:
            if "ck_pond_operational_priority" in pond_checks:
                batch.drop_constraint("ck_pond_operational_priority", type_="check")
            if "operational_priority" in pond_columns:
                batch.drop_column("operational_priority")
    else:
        if "ck_pond_operational_priority" in pond_checks:
            op.drop_constraint("ck_pond_operational_priority", "ponds", type_="check")
        if "operational_priority" in pond_columns:
            op.drop_column("ponds", "operational_priority")
    if "is_active" in {column["name"] for column in inspect(bind).get_columns("users")}:
        op.drop_column("users", "is_active")
