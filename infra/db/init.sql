-- Runs once on first database start. The API also creates the hypertable idempotently on startup.
CREATE EXTENSION IF NOT EXISTS timescaledb;
