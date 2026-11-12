<#
Arrete l'instance ClickHouse locale sans supprimer les donnees.
#>

$ErrorActionPreference = "Stop"

$root = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $root

docker compose stop clickhouse
Write-Host "ClickHouse arrete. Les donnees sont conservees dans le volume." -ForegroundColor Green
