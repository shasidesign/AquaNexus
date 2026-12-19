# Disaster Recovery & Rollback

- **Target RPO**: <= 24 hours (daily automated `pg_dump -Fc` + `.sha256` checksum; tighter RPO requires WAL archiving).
- **Target RTO**: <= 30 minutes for single-VM restore.
- **Automated Backup & Verified Restore**:
  ```powershell
  .\infra\db\backup-and-verify.ps1 -VerifyRestore
  ```
  Uses `CREATE EXTENSION IF NOT EXISTS timescaledb; SELECT timescaledb_pre_restore();` before `pg_restore --exit-on-error` and `SELECT timescaledb_post_restore();` after, verifying `alembic_version` and `readings` row count in a disposable database.
- **Application Rollback**: Check out previous release tag, rebuild affected Compose images, and run `docker compose up -d` (preserving `pgdata`). Run `alembic downgrade <rev>` only when a schema change is explicitly reversible and after taking a backup.
