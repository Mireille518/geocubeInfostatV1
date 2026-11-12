<#
Demarre l'application Streamlit en mode developpement sous Windows.
Prerequis : avoir execute une seule fois :
    py -3.12 -m venv .venv
    .\.venv\Scripts\Activate.ps1
    pip install -e .
#>

$ErrorActionPreference = "Stop"

$root = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $root

if (-not (Test-Path ".venv")) {
    Write-Host "Environnement virtuel .venv introuvable." -ForegroundColor Yellow
    Write-Host "Creez-le d'abord :" -ForegroundColor Yellow
    Write-Host "    py -3.12 -m venv .venv" -ForegroundColor Cyan
    Write-Host "    .\.venv\Scripts\Activate.ps1" -ForegroundColor Cyan
    Write-Host "    pip install -e ." -ForegroundColor Cyan
    exit 1
}

& ".\.venv\Scripts\Activate.ps1"

if (-not (Test-Path ".env")) {
    Write-Host "Attention : .env absent, copie depuis .env.example." -ForegroundColor Yellow
    Copy-Item ".env.example" ".env"
    Write-Host "Editez .env puis relancez." -ForegroundColor Yellow
    exit 1
}

Write-Host "Lancement de Streamlit..." -ForegroundColor Green
streamlit run app.py
