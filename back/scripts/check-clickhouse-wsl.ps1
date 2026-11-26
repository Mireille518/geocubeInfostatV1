<#
Teste la connectivite Windows -> ClickHouse (WSL2) sans exposer de credentials.

Procedure :
 1. Resout l'IP WSL si CH_HOST est vide ou vaut 'localhost'.
 2. TCP ping sur CH_PORT (8123 HTTP par defaut).
 3. Appel HTTP GET /ping : doit renvoyer "Ok.".
 4. Appel HTTP GET /?query=SELECT+version() pour la version serveur.

Usage :
    .\scripts\check-clickhouse-wsl.ps1
    .\scripts\check-clickhouse-wsl.ps1 -Host 172.21.1.42 -Port 8123
#>
param(
    [string]$Host = "",
    [int]$Port = 0,
    [string]$EnvPath = "$PSScriptRoot\..\.env"
)

$ErrorActionPreference = "Stop"

function Get-EnvValue($path, $key) {
    if (-not (Test-Path $path)) { return $null }
    $line = Select-String -Path $path -Pattern "^\s*$([regex]::Escape($key))\s*=" -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $line) { return $null }
    return ($line.Line -split '=', 2)[1].Trim()
}

if (-not $Host) { $Host = Get-EnvValue $EnvPath "CH_HOST" }
if (-not $Port) {
    $portStr = Get-EnvValue $EnvPath "CH_PORT"
    if ($portStr) { $Port = [int]$portStr } else { $Port = 8123 }
}

if (-not $Host -or $Host -eq "localhost") {
    Write-Host "CH_HOST vide ou 'localhost' - tentative via l'IP WSL..." -ForegroundColor Yellow
    try {
        $raw = wsl.exe hostname -I 2>$null
        $Host = ($raw -split '\s+' | Where-Object { $_ -match '^\d+\.\d+\.\d+\.\d+$' } | Select-Object -First 1)
    } catch {}
    if (-not $Host) {
        Write-Host "Impossible de resoudre une IP WSL. Lancez .\scripts\get-wsl-ip.ps1" -ForegroundColor Red
        exit 1
    }
}

Write-Host "Cible : $Host`:$Port" -ForegroundColor Cyan
Write-Host ""

# 1. TCP ping
Write-Host "[1/3] Test TCP..." -NoNewline
$tcp = Test-NetConnection -ComputerName $Host -Port $Port -InformationLevel Quiet -WarningAction SilentlyContinue
if ($tcp) {
    Write-Host " OK" -ForegroundColor Green
} else {
    Write-Host " ECHEC" -ForegroundColor Red
    Write-Host "  Diagnostic :" -ForegroundColor Yellow
    Write-Host "   - ClickHouse ne tourne peut-etre pas : `wsl sudo service clickhouse-server status`"
    Write-Host "   - Pas en ecoute sur 0.0.0.0 : verifier /etc/clickhouse-server/config.d/listen.xml"
    Write-Host "   - Pare-feu Windows : New-NetFirewallRule -DisplayName 'WSL' -Direction Inbound -Action Allow"
    exit 1
}

# 2. HTTP ping
Write-Host "[2/3] HTTP /ping..." -NoNewline
try {
    $r = Invoke-WebRequest -Uri "http://$Host`:$Port/ping" -UseBasicParsing -TimeoutSec 5
    if ($r.Content -match 'Ok') {
        Write-Host " OK ($($r.Content.Trim()))" -ForegroundColor Green
    } else {
        Write-Host " REPONSE INATTENDUE : $($r.Content)" -ForegroundColor Yellow
    }
} catch {
    Write-Host " ECHEC : $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}

# 3. Version
Write-Host "[3/3] SELECT version()..." -NoNewline
try {
    $r = Invoke-WebRequest -Uri "http://$Host`:$Port/?query=SELECT+version()" -UseBasicParsing -TimeoutSec 5
    Write-Host " OK" -ForegroundColor Green
    Write-Host ""
    Write-Host "Version ClickHouse : $($r.Content.Trim())" -ForegroundColor Cyan
} catch {
    Write-Host " ECHEC : $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}

Write-Host ""
Write-Host "Prochaine etape : dans .env, mettez :" -ForegroundColor Cyan
Write-Host "    CH_MODE=http"
Write-Host "    CH_HOST=$Host"
Write-Host "    CH_PORT=$Port"
