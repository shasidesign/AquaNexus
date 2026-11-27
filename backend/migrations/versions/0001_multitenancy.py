"""Add organization tenancy and backfill existing AquaSentinel data."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from app.models import Base

revision = "0001_multitenancy"
down_revision = None
branch_labels = None
depends_on = None


def _ensure_index(bind, table_name, index_name, columns, unique=False):
    inspector = inspect(bind)
    existing = {item["name"] for item in inspector.get_indexes(table_name)}

    if index_name not in existing:
        op.create_index(
            index_name,
            table_name,
            columns,
            unique=unique,
        )


def upgrade():
    bind = op.get_bind()
    dialect = bind.dialect.name
    inspector = inspect(bind)

    # Fresh installation.
    if not inspector.has_table("users"):
        Base.metadata.create_all(bind=bind)
        return

    # Organization table.
    if not inspector.has_table("organizations"):
        op.create_table(
            "organizations",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(160), nullable=False, unique=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )

    _ensure_index(
        bind, "organizations", "ix_organizations_name",
        ["name"], unique=True
    )

    # Membership table.
    if not inspect(bind).has_table("organization_memberships"):
        op.create_table(
            "organization_memberships",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "organization_id", sa.Integer(),
                sa.ForeignKey("organizations.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "user_id", sa.Integer(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("role", sa.String(20), nullable=False, server_default="operator"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint(
                "organization_id", "user_id",
                name="uq_org_membership",
            ),
        )

    _ensure_index(
        bind, "organization_memberships",
        "ix_organization_memberships_organization_id",
        ["organization_id"],
    )
    _ensure_index(
        bind, "organization_memberships",
        "ix_organization_memberships_user_id",
        ["user_id"],
    )

    # Add tenant columns. SQLite cannot add a foreign-key constraint
    # through Alembic's normal ALTER TABLE ADD COLUMN operation.
    inspector = inspect(bind)

    farm_columns = {
        column["name"] for column in inspector.get_columns("farms")
    }
    audit_columns = {
        column["name"] for column in inspector.get_columns("audit_log")
    }

    if "organization_id" not in farm_columns:
        if dialect == "sqlite":
            op.add_column(
                "farms",
                sa.Column("organization_id", sa.Integer(), nullable=True),
            )
        else:
            op.add_column(
                "farms",
                sa.Column(
                    "organization_id",
                    sa.Integer(),
                    sa.ForeignKey("organizations.id"),
                    nullable=True,
                ),
            )

    if "organization_id" not in audit_columns:
        if dialect == "sqlite":
            op.add_column(
                "audit_log",
                sa.Column("organization_id", sa.Integer(), nullable=True),
            )
        else:
            op.add_column(
                "audit_log",
                sa.Column(
                    "organization_id",
                    sa.Integer(),
                    sa.ForeignKey("organizations.id"),
                    nullable=True,
                ),
            )

    _ensure_index(
        bind, "farms", "ix_farms_organization_id", ["organization_id"]
    )
    _ensure_index(
        bind, "audit_log", "ix_audit_log_organization_id",
        ["organization_id"]
    )

    # Backfill all existing data into the default organization.
    orgs = sa.table(
        "organizations",
        sa.column("id", sa.Integer),
        sa.column("name", sa.String),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )

    users = sa.table(
        "users",
        sa.column("id", sa.Integer),
        sa.column("role", sa.String),
    )

    farms = sa.table(
        "farms",
        sa.column("organization_id", sa.Integer),
    )

    audits = sa.table(
        "audit_log",
        sa.column("organization_id", sa.Integer),
    )

    memberships = sa.table(
        "organization_memberships",
        sa.column("organization_id", sa.Integer),
        sa.column("user_id", sa.Integer),
        sa.column("role", sa.String),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )

    now = sa.func.now()

    default_org_id = bind.execute(
        sa.select(orgs.c.id).where(
            orgs.c.name == "Default Organization"
        )
    ).scalar()

    if default_org_id is None:
        default_org_id = bind.execute(
            orgs.insert()
            .values(
                name="Default Organization",
                created_at=now,
            )
            .returning(orgs.c.id)
        ).scalar()

    for user_id, role in bind.execute(
        sa.select(users.c.id, users.c.role)
    ):
        existing = bind.execute(
            sa.select(memberships.c.user_id).where(
                memberships.c.organization_id == default_org_id,
                memberships.c.user_id == user_id,
            )
        ).first()

        if existing is None:
            bind.execute(
                memberships.insert().values(
                    organization_id=default_org_id,
                    user_id=user_id,
                    role="admin" if role == "admin" else "operator",
                    created_at=now,
                )
            )

    bind.execute(
        farms.update()
        .where(farms.c.organization_id.is_(None))
        .values(organization_id=default_org_id)
    )

    bind.execute(
        audits.update()
        .where(audits.c.organization_id.is_(None))
        .values(organization_id=default_org_id)
    )

    # PostgreSQL can enforce NOT NULL after backfilling.
    # SQLite retains nullable physical columns.
    if dialect == "postgresql":
        op.alter_column("farms", "organization_id", nullable=False)
        op.alter_column("audit_log", "organization_id", nullable=False)


def downgrade():
    raise RuntimeError(
        "This migration is forward-only. Restore a database backup to roll back."
    )
