from datetime import timezone
from sqlalchemy import DateTime, create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.types import TypeDecorator
from .config import get_settings

class UTCDateTime(TypeDecorator):
    """Store UTC consistently on PostgreSQL and SQLite."""
    impl = DateTime(timezone=True)
    cache_ok = True
    def process_bind_param(self, value, dialect):
        if value is None: return None
        if value.tzinfo is None: value = value.replace(tzinfo=timezone.utc)
        value = value.astimezone(timezone.utc)
        return value.replace(tzinfo=None) if dialect.name == "sqlite" else value
    def process_result_value(self, value, dialect):
        if value is None: return None
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)

def _make_engine(url: str):
    kw = {}
    if url.startswith("sqlite"):
        kw["connect_args"] = {"check_same_thread": False}
        if url in ("sqlite://", "sqlite:///:memory:"): kw["poolclass"] = StaticPool
    elif url.startswith("postgresql"):
        # The alert upsert locks a pond, then queries alerts in later statements.
        # READ COMMITTED gives those statements a fresh snapshot after lock waits.
        kw["isolation_level"] = "READ COMMITTED"
    return create_engine(url, pool_pre_ping=True, **kw)

engine = _make_engine(get_settings().database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

def get_db():
    db = SessionLocal()
    try: yield db
    finally: db.close()

def init_db() -> None:
    # Schema changes are managed only by Alembic. Keep Timescale setup here after migration.
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS timescaledb"))
            conn.execute(text("SELECT create_hypertable('readings', 'ts', if_not_exists => TRUE, migrate_data => TRUE)"))
