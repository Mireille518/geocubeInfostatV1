<#
Demarre une instance ClickHouse locale via Docker Desktop.
Prerequis : Docker Desktop lance (service com.docker.service en cours).
#>

$ErrorActionPreference = "Stop"

$root = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $root

# Verifier que Docker repond
try {
    docker info --format "{{.ServerVersion}}" | Out-Null
} catch {
    Write-Host "Docker Desktop ne repond pas. Demarrez-le d'abord." -ForegroundColor Red
    exit 1
}

docker compose up -d clickhouse

Write-Host ""
Write-Host "ClickHouse demarre. Interfaces :" -ForegroundColor Green
Write-Host "  - HTTP   : http://127.0.0.1:8123" -ForegroundColor Cyan
Write-Host "  - Native : 127.0.0.1:9000" -ForegroundColor Cyan
Write-Host ""
Write-Host "Pour verifier :  docker compose ps" -ForegroundColor Yellow
