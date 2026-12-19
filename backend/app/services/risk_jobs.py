"""Durable, deduplicated queue helpers for bounded pond risk work."""
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from ..models import PondRiskJob


def enqueue(db: Session, organization_id: int, pond_id: int) -> PondRiskJob | None:
    dialect = db.get_bind().dialect.name
    values = dict(organization_id=organization_id, pond_id=pond_id, status="queued",
                  attempt_count=0, available_at=datetime.now(timezone.utc))
    if dialect == "postgresql":
        statement = pg_insert(PondRiskJob).values(**values).on_conflict_do_nothing(index_elements=["pond_id"],
            index_where=PondRiskJob.status.in_(["queued", "running", "retry"]))
    elif dialect == "sqlite":
        statement = sqlite_insert(PondRiskJob).values(**values).on_conflict_do_nothing(index_elements=["pond_id"],
            index_where=PondRiskJob.status.in_(["queued", "running", "retry"]))
    else:
        raise RuntimeError(f"Risk job queue unsupported for {dialect}")
    db.execute(statement)
    return db.scalar(select(PondRiskJob).where(PondRiskJob.pond_id == pond_id,
        PondRiskJob.status.in_(["queued", "running", "retry"])))
