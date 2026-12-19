<#
.SYNOPSIS
Automated TimescaleDB backup, integrity checksum, and optional isolated restore verification.
#>
param(
    [string]$Container = "aquasentinel-db-1",
    [string]$DbUser = "aqua",
    [string]$DbName = "aquasentinel",
    [string]$OutDir = ".\backups",
    [switch]$VerifyRestore
)

$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$dumpFile = Join-Path $OutDir "${DbName}_${stamp}.dump"
$shaFile = "${dumpFile}.sha256"

Write-Host "Creating compressed custom-format backup: $dumpFile"
docker exec $Container pg_dump -U $DbUser -d $DbName -Fc -f "/tmp/${DbName}_${stamp}.dump"
if ($LASTEXITCODE -ne 0) { throw "pg_dump failed with exit code $LASTEXITCODE" }

docker cp "${Container}:/tmp/${DbName}_${stamp}.dump" $dumpFile
docker exec $Container rm -f "/tmp/${DbName}_${stamp}.dump"

$hash = (Get-FileHash -Path $dumpFile -Algorithm SHA256).Hash.ToLowerInvariant()
"$hash  $(Split-Path -Leaf $dumpFile)" | Set-Content -Path $shaFile -Encoding Ascii
Write-Host "Backup SHA-256: $hash"

if ($VerifyRestore) {
    $verifyDb = "${DbName}_restore_verify_${stamp}"
    Write-Host "Verifying restore into disposable database: $verifyDb"
    try {
        docker exec $Container psql -U $DbUser -d postgres -c "CREATE DATABASE $verifyDb;"
        docker exec $Container psql -U $DbUser -d $verifyDb -c "CREATE EXTENSION IF NOT EXISTS timescaledb; SELECT timescaledb_pre_restore();"
        docker cp $dumpFile "${Container}:/tmp/verify_${stamp}.dump"
        docker exec $Container pg_restore -U $DbUser -d $verifyDb --no-owner --exit-on-error "/tmp/verify_${stamp}.dump"
        if ($LASTEXITCODE -ne 0) { throw "pg_restore failed with exit code $LASTEXITCODE" }
        docker exec $Container psql -U $DbUser -d $verifyDb -c "SELECT timescaledb_post_restore();"
        docker exec $Container psql -U $DbUser -d $verifyDb -c "SELECT version_num FROM alembic_version;"
        docker exec $Container psql -U $DbUser -d $verifyDb -c "SELECT count(*) AS readings_count FROM readings;"
        Write-Host "Restore verification PASSED."
    }
    finally {
        docker exec $Container rm -f "/tmp/verify_${stamp}.dump" | Out-Null
        docker exec $Container psql -U $DbUser -d postgres -c "DROP DATABASE IF EXISTS $verifyDb;" | Out-Null
    }
}
