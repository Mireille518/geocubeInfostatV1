<#
Retourne l'adresse IP de la distribution Ubuntu WSL2 par defaut.

Cette IP est necessaire quand localhost-forwarding n'est pas actif
(Windows 10 par defaut). Elle change a chaque redemarrage de WSL ;
relancer ce script apres chaque `wsl --shutdown`.

Usage :
    .\scripts\get-wsl-ip.ps1
    .\scripts\get-wsl-ip.ps1 -UpdateEnv   # met a jour CH_HOST dans .env
#>
param(
    [switch]$UpdateEnv,
    [string]$EnvPath = "$PSScriptRoot\..\.env"
)

$ErrorActionPreference = "Stop"

try {
    $raw = wsl.exe hostname -I 2>$null
} catch {
    Write-Host "WSL n'est pas disponible ou aucune distribution n'est demarree." -ForegroundColor Red
    Write-Host "Essayez : wsl -d Ubuntu" -ForegroundColor Yellow
    exit 1
}

if (-not $raw) {
    Write-Host "WSL n'a renvoye aucune IP. Verifiez : wsl --status" -ForegroundColor Red
    exit 1
}

$ip = ($raw -split '\s+' | Where-Object { $_ -match '^\d+\.\d+\.\d+\.\d+$' } | Select-Object -First 1)

if (-not $ip) {
    Write-Host "Impossible d'extraire une IPv4 depuis '$raw'." -ForegroundColor Red
    exit 1
}

Write-Host "IP WSL2 : $ip" -ForegroundColor Green

if ($UpdateEnv) {
    $resolved = Resolve-Path $EnvPath -ErrorAction SilentlyContinue
    if (-not $resolved -or -not (Test-Path $resolved.Path)) {
        Write-Host "Fichier .env introuvable, rien a mettre a jour." -ForegroundColor Yellow
        exit 0
    }
    $EnvPath = $resolved.Path
    $content = Get-Content $EnvPath -Raw
    if ($content -match '(?m)^CH_HOST\s*=.*$') {
        $content = [regex]::Replace($content, '(?m)^CH_HOST\s*=.*$', "CH_HOST=$ip")
    } else {
        $content += "`nCH_HOST=$ip`n"
    }
    $content | Set-Content -Path $EnvPath -Encoding utf8 -NoNewline
    Write-Host "CH_HOST mis a jour dans $EnvPath" -ForegroundColor Green
} else {
    Write-Host ""
    Write-Host "Pour mettre a jour automatiquement .env :" -ForegroundColor Cyan
    Write-Host "    .\scripts\get-wsl-ip.ps1 -UpdateEnv" -ForegroundColor Cyan
}
